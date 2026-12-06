from hashlib import sha256
import os

import pytest

from case_security import PolicyError
from case_security import restricted_pdf
from claim_verification.atomic import AtomicClaim, report_segments
from scripts.export_atomic_verification_web import build_web_payload
from scripts.run_atomic_verification import CaseManifest, CaseReplayError, run


@pytest.fixture
def restricted_case(tmp_path):
    pymupdf = pytest.importorskip("pymupdf")
    inputs, outputs, code = (tmp_path / name for name in ("inputs", "outputs", "code"))
    for folder in (inputs, outputs, code):
        folder.mkdir(mode=0o700)
    for name, text in (("report.pdf", "Example Issuer disclosed a financing facility."),
                       ("source.pdf", "An official disclosure describes the financing facility.")):
        with pymupdf.open() as document:
            page = document.new_page()
            page.insert_text((40, 85), text)
            document.save(inputs / name)
    segment, = report_segments((inputs / "report.pdf").read_bytes(), "report.pdf")
    claim = AtomicClaim(
        atomic_claim_id="facility", parent_claim_id="facility", anchor=segment.anchor, quote=segment.text,
        question="Did Example Issuer disclose a financing facility?", claim_type="borrower_fact",
    )
    manifest = CaseManifest(case_id="restricted-synthetic", report="report.pdf", sources=["source.pdf"], claims=[claim])
    (inputs / "case.json").write_text(manifest.model_dump_json(), encoding="utf-8")
    source_sha = sha256((inputs / "source.pdf").read_bytes()).hexdigest()
    return inputs, outputs, code, source_sha, manifest


def test_restricted_native_pdf_requires_opt_in_and_public_export_is_denied(restricted_case):
    inputs, _, _, _, manifest = restricted_case
    with pytest.raises(CaseReplayError, match="operator authorization in an offline worker"):
        run(manifest, inputs, approved_pdf_manifest_sha256=manifest.fingerprint())
    with pytest.raises(PolicyError, match="public_export_not_authorized"):
        build_web_payload(manifest, {}, inputs)


def test_policy_rejects_networked_process_without_opening_case(monkeypatch, tmp_path):
    monkeypatch.setattr(restricted_pdf.socket, "if_nameindex", lambda: [(1, "lo"), (2, "eth0")])
    with pytest.raises(PolicyError, match="restricted_pdf_requires_offline_worker"):
        restricted_pdf.RestrictedPdfAccess(
            manifest_path=tmp_path / "unread", source_root=tmp_path / "unread", code_root=tmp_path / "unread",
            output_root=tmp_path / "unread", source_digests=[],
        )


def test_restricted_replay_checks_exact_source_and_forbids_model_runtime(monkeypatch, restricted_case):
    inputs, outputs, code, digest, manifest = restricted_case
    monkeypatch.setattr(restricted_pdf, "_require_offline_worker", lambda: None)
    monkeypatch.setattr(restricted_pdf, "_readonly", lambda _: True)
    for approved_sha in (digest, "0" * 64):
        access = object.__new__(restricted_pdf.RestrictedPdfAccess)
        access.source_root = inputs
        access.source_digests = {"source.pdf": approved_sha}
        options = {"approved_pdf_manifest_sha256": manifest.fingerprint(), "restricted_pdf_access": access}
        for switch in ("model_for", "visual", "dense", "calibration_artifact", "rerank"):
            with pytest.raises(PolicyError, match="restricted_pdf_requires_lexical_retrieval"):
                run(manifest, inputs, **options, **{switch: object()})
        if approved_sha == digest:
            result = run(manifest, inputs, **options)
            assert result["complete"] and result["metrics"]["usage"] == {"calls": 0}
            assert result["results"][0]["anchor"]["page"] == 1
        else:
            with pytest.raises(PolicyError, match="restricted_pdf_source_digest_mismatch"):
                run(manifest, inputs, **options)


@pytest.mark.skipif(os.name != "posix", reason="restricted worker writes require POSIX directory descriptors")
def test_private_outputs_reject_escape_collision_symlink_and_replaced_directory(monkeypatch, restricted_case):
    inputs, outputs, code, digest, _ = restricted_case
    monkeypatch.setattr(restricted_pdf, "_require_offline_worker", lambda: None)
    monkeypatch.setattr(restricted_pdf, "_readonly", lambda _: True)
    access = restricted_pdf.RestrictedPdfAccess(
        manifest_path=inputs / "case.json", source_root=inputs, output_root=outputs,
        code_root=code, source_digests=[("source.pdf", digest)],
    )
    (outputs / "link.json").symlink_to(inputs / "case.json")
    for paths in ([inputs / "outside.json"], [outputs / ".." / "outside.json"],
                  [outputs / "repeat.json"] * 2, [outputs / "link.json"]):
        with pytest.raises(PolicyError, match="restricted_pdf_output_(scope_invalid|exists)"):
            access.validate_outputs(paths)
    target = outputs / "result.json"
    access.write_outputs([(target, b"{}")])
    assert target.read_bytes() == b"{}"
    assert target.stat().st_mode & 0o777 == 0o600
    with pytest.raises(PolicyError, match="restricted_pdf_output_exists"):
        access.write_outputs([(target, b"changed")])
    outputs.rename(outputs.with_name("previous"))
    outputs.mkdir(mode=0o700)
    with pytest.raises(PolicyError, match="restricted_pdf_output_scope_invalid"):
        access.write_outputs([(target, b"{}")])
