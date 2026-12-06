import json
import sys
from hashlib import sha256
from io import BytesIO

import pytest
from docx import Document

from claim_verification.atomic import AtomicClaim, report_segments
from claim_verification.atomic_pipeline import NumericBinding
from query_extraction.models import QueryManifest
from scripts.adapt_legacy_review_for_paired import AdapterError, ApprovedMapping, adapt
from scripts.evaluate_atomic_paired import claim_fingerprint, report_anchor_locator
from scripts.project_legacy_queries_for_paired import main, project
from scripts.run_atomic_verification import CaseManifest
from scripts.run_verification_pipeline import _request


def _json(value):
    return json.dumps(value).encode("utf-8")


def _digest(payload):
    return sha256(payload).hexdigest()


def _case(root, report_name, document_bytes):
    (root / report_name).write_bytes(document_bytes)
    source = Document()
    source.add_paragraph("Independent synthetic disclosure")
    source.save(root / "source.docx")
    source_digest = _digest((root / "source.docx").read_bytes())
    claims = [
        AtomicClaim(
            atomic_claim_id=f"a{index}", parent_claim_id=f"p{index}", anchor=segment.anchor, quote=segment.text,
            question=f"What does synthetic disclosure {index} say?", claim_type="borrower_fact",
        )
        for index, segment in enumerate(report_segments(document_bytes, report_name))
    ]
    case = CaseManifest(case_id="synthetic", report=report_name, sources=["source.docx"],
                        claims=claims, data_classification="public_or_synthetic")
    cohort = {
        "schema_version": 1, "case_split": "blind", "rows": [
            {"report_sha256": _digest(document_bytes), "atomic_claim_id": claim.atomic_claim_id,
             "issuer_id": "synthetic issuer", "claim_sha256": claim_fingerprint(claim.quote),
             "source_sha256s": [source_digest], "report_anchor": report_anchor_locator(
                 claim.anchor.model_dump(mode="json", exclude_none=True),
             )}
            for claim in claims
        ],
    }
    return case, cohort


@pytest.fixture
def docx_case(tmp_path):
    report = Document()
    report.add_paragraph("Synthetic company operates in Hong Kong.")
    table = report.add_table(rows=1, cols=1)
    table.cell(0, 0).text = "Synthetic company disclosed a FY2024 result."
    document = BytesIO()
    report.save(document)
    return _case(tmp_path, "report.docx", document.getvalue())


def _options(case, cohort, root):
    case_bytes = case.model_dump_json().encode()
    cohort_bytes = _json(cohort)
    return {
        "case_manifest_bytes": case_bytes, "expected_case_manifest_sha256": _digest(case_bytes),
        "cohort_bytes": cohort_bytes, "expected_cohort_sha256": _digest(cohort_bytes), "source_root": root,
    }


def test_projection_is_deterministic_and_has_one_literal_legacy_question_per_claim(docx_case, tmp_path):
    case, cohort = docx_case
    options = _options(case, cohort, tmp_path)
    manifest_bytes, mapping_bytes = project(**options)
    assert project(**options) == (manifest_bytes, mapping_bytes)
    manifest = QueryManifest.model_validate_json(manifest_bytes)
    mapping = ApprovedMapping.model_validate_json(mapping_bytes)
    assert manifest.report["reviewed"] is True
    assert mapping.manifest_sha256 == _digest(manifest_bytes)
    assert mapping.cohort_sha256 == options["expected_cohort_sha256"]
    assert mapping.source_document_sha256 == {"source.docx": cohort["rows"][0]["source_sha256s"][0]}
    for part, mapped, claim in zip(manifest.parts, mapping.mappings, case.claims, strict=True):
        request = _request(part.model_dump())
        query, = request.review_questions
        assert (mapped.part_id, mapped.question_id, mapped.atomic_claim_id) == (
            part.part_id, query.question_id, claim.atomic_claim_id,
        )
        assert query.text == claim.question and request.claim == claim.quote
        location = part.location.model_dump()
        assert report_anchor_locator(location) == report_anchor_locator(claim.anchor.model_dump())
        assert part.queries[0].top_k == 20


def test_cli_writes_new_projection_and_reports_exact_pins(docx_case, tmp_path, monkeypatch, capsys):
    case, cohort = docx_case
    options = _options(case, cohort, tmp_path)
    case_path = tmp_path / "case.json"
    cohort_path = tmp_path / "cohort.json"
    output = tmp_path / "projection"
    case_path.write_bytes(options["case_manifest_bytes"])
    cohort_path.write_bytes(options["cohort_bytes"])
    monkeypatch.setattr(sys, "argv", [
        "project_legacy_queries_for_paired.py", "--case-manifest", str(case_path), "--case-manifest-sha256",
        options["expected_case_manifest_sha256"], "--cohort", str(cohort_path), "--cohort-sha256",
        options["expected_cohort_sha256"], "--source-root", str(tmp_path), "--output-dir", str(output),
    ])
    main()
    provenance = json.loads(capsys.readouterr().out)
    manifest, mapping = project(**options)
    assert provenance == {
        "case_manifest_sha256": _digest(case_path.read_bytes()), "cohort_sha256": _digest(cohort_path.read_bytes()),
        "manifest_sha256": _digest(manifest), "mapping_sha256": _digest(mapping),
    }
    with pytest.raises(SystemExit) as rejected:
        main()
    assert rejected.value.code == 2
    assert (output / "query-manifest.json").read_bytes() == manifest
    assert (output / "query-mapping.json").read_bytes() == mapping


def test_preserves_native_pdf_page_block_and_bbox(tmp_path):
    pymupdf = pytest.importorskip("pymupdf")
    with pymupdf.open() as document:
        page = document.new_page()
        page.insert_text((50, 110), "Synthetic rating report disclosure")
        case, cohort = _case(tmp_path, "rating.pdf", document.tobytes())
    manifest_bytes, _ = project(**_options(case, cohort, tmp_path))
    part, = QueryManifest.model_validate_json(manifest_bytes).parts
    anchor = report_anchor_locator(part.location.model_dump(mode="json"))
    assert anchor == cohort["rows"][0]["report_anchor"]
    assert (part.location.type, anchor["page"], anchor["block"]) == ("pdf", 1, 1)


@pytest.mark.parametrize("field", ["case_manifest", "cohort"])
def test_rejects_input_pin_mismatch(docx_case, tmp_path, field):
    case, cohort = docx_case
    options = _options(case, cohort, tmp_path)
    options[f"{field}_bytes"] += b" "
    with pytest.raises(AdapterError, match=f"{field}_sha256_mismatch"):
        project(**options)


@pytest.mark.parametrize(("change", "error"), [
    (lambda rows: rows.pop(), "case_cohort_claim_inventory_mismatch"),
    (lambda rows: rows[0].update(source_sha256s=["0" * 64]), "case_cohort_source_inventory_mismatch"),
    (lambda rows: rows[0].update(claim_sha256="0" * 64), "case_cohort_statement_fingerprint_mismatch"),
    (lambda rows: rows[0]["report_anchor"].update(paragraph=2), "case_cohort_anchor_mismatch"),
])
def test_rejects_changed_frozen_claim_source_or_report_anchor(docx_case, tmp_path, change, error):
    case, cohort = docx_case
    change(cohort["rows"])
    with pytest.raises(AdapterError, match=error):
        project(**_options(case, cohort, tmp_path))


def test_rejects_quote_at_the_wrong_original_anchor(docx_case, tmp_path):
    case, cohort = docx_case
    claim = case.claims[0]
    case.claims[0] = claim.model_copy(update={"anchor": case.claims[1].anchor})
    with pytest.raises(AdapterError, match="case_claim_quote_or_anchor_mismatch"):
        project(**_options(case, cohort, tmp_path))


def test_blind_projection_excludes_review_assisted_cases(docx_case, tmp_path):
    case, cohort = docx_case
    claim = case.claims[0]
    case.bindings[claim.atomic_claim_id] = NumericBinding(evidence_ids=["synthetic reviewed evidence"], unit="count")
    with pytest.raises(AdapterError, match="blind_projection_requires_unassisted_case_manifest"):
        project(**_options(case, cohort, tmp_path))
    cohort["case_split"] = "development"
    manifest, _ = project(**_options(case, cohort, tmp_path))
    assert json.loads(manifest)["report"]["case_manifest_has_review_assistance"] is True
    assert b"synthetic reviewed evidence" not in manifest


@pytest.mark.parametrize("tamper", [None, "anchor", "statement"])
def test_paired_adapter_checks_projected_legacy_statement_and_anchor(docx_case, tmp_path, tamper):
    case, cohort = docx_case
    options = _options(case, cohort, tmp_path)
    manifest_bytes, mapping_bytes = project(**options)
    manifest = json.loads(manifest_bytes)
    mapping = json.loads(mapping_bytes)
    if tamper == "anchor":
        manifest["parts"][0]["location"]["paragraph"] = 2
    if tamper == "statement":
        manifest["parts"][0]["claim"]["statement"] += " Changed."
    manifest_bytes = _json(manifest)
    mapping["manifest_sha256"] = _digest(manifest_bytes)
    mapping_bytes = _json(mapping)
    run_bytes = _json({
        "complete": True, "part_count": len(manifest["parts"]), "expected_part_count": len(manifest["parts"]),
        "results": [
            {"claim_id": part["part_id"], "status": "insufficient_evidence", "review": {"llm_errors": []},
             "question_results": [{"question_id": part["queries"][0]["query_id"], "status": "insufficient_evidence"}],
             "evidence": []}
            for part in manifest["parts"]
        ],
    })
    policy_bytes = _json({
        "schema_version": 1, "cohort_sha256": options["expected_cohort_sha256"], "execution_policy_sha256": "d" * 64,
        "v1_pipeline_fingerprint": "e" * 64, "v2_pipeline_fingerprint": "f" * 64, "target_answers": 1,
    })
    arguments = {
        "mapping_bytes": mapping_bytes, "expected_mapping_sha256": _digest(mapping_bytes),
        "manifest_bytes": manifest_bytes, "legacy_run_bytes": run_bytes, "expected_legacy_run_sha256": _digest(run_bytes),
        "cohort_bytes": options["cohort_bytes"], "policy_bytes": policy_bytes,
        "expected_policy_sha256": _digest(policy_bytes),
    }
    if tamper:
        with pytest.raises(AdapterError, match=f"legacy_manifest_cohort_{tamper}_mismatch"):
            adapt(**arguments)
    else:
        result = adapt(**arguments)
        assert [row["atomic_claim_id"] for row in result["rows"]] == [claim.atomic_claim_id for claim in case.claims]
