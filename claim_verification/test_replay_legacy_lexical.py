import json
import socket
import sys
from hashlib import sha256

import pytest
from openpyxl import Workbook

from claim_verification.atomic import AtomicClaim, report_segments
from provenance_search.loaders import load_file
from scripts import run_verification_pipeline
from scripts.adapt_legacy_review_for_paired import AdapterError, adapt
from scripts.evaluate_atomic_paired import claim_fingerprint, report_anchor_locator
from scripts.project_legacy_queries_for_paired import project
from scripts.replay_legacy_lexical_for_paired import MODE, main, replay
from scripts.run_atomic_verification import CaseManifest


def _json(value):
    return json.dumps(value, ensure_ascii=False).encode("utf-8")


def _digest(value):
    return sha256(value).hexdigest()


@pytest.fixture
def projected_case(tmp_path):
    pymupdf = pytest.importorskip("pymupdf")
    with pymupdf.open() as document:
        page = document.new_page()
        page.insert_text((50, 110), "Synthetic FY2024 revenue was 1250 million.")
        report = document.tobytes()
    with pymupdf.open() as document:
        document.new_page()
        page = document.new_page()
        page.insert_text((50, 110), "Synthetic consolidated revenue FY2024 1250 million.")
        source = document.tobytes()
    (tmp_path / "report.pdf").write_bytes(report)
    (tmp_path / "issuer.pdf").write_bytes(source)
    workbook = Workbook()
    workbook.active.title = "Financials"
    workbook.active.append(["Metric", "FY2024"])
    workbook.active.append(["Revenue", 1250])
    workbook.active.append(["Assets", 5000])
    workbook.save(tmp_path / "financials.xlsx")

    name_list = ["financials.xlsx", "issuer.pdf"]
    segment, = report_segments(report, "report.pdf")
    claim = AtomicClaim(
        atomic_claim_id="a1", parent_claim_id="p1", quote=segment.text, anchor=segment.anchor,
        question="What was synthetic consolidated revenue in FY2024?", claim_type="financial_history",
    )
    case = CaseManifest(case_id="synthetic", report="report.pdf", sources=name_list,
                        claims=[claim], data_classification="public_or_synthetic")
    case_bytes = case.model_dump_json().encode()
    cohort_bytes = _json({
        "schema_version": 1, "case_split": "blind", "rows": [{
            "report_sha256": _digest(report), "atomic_claim_id": claim.atomic_claim_id, "issuer_id": "synthetic issuer",
            "claim_sha256": claim_fingerprint(claim.quote), "source_sha256s": [
                _digest((tmp_path / name).read_bytes()) for name in name_list
            ], "report_anchor": report_anchor_locator(claim.anchor.model_dump(mode="json")),
        }],
    })
    manifest, mapping = project(
        case_manifest_bytes=case_bytes, expected_case_manifest_sha256=_digest(case_bytes),
        cohort_bytes=cohort_bytes, expected_cohort_sha256=_digest(cohort_bytes), source_root=tmp_path,
    )
    return {
        "manifest_bytes": manifest, "mapping_bytes": mapping, "expected_mapping_sha256": _digest(mapping),
        "source_root": tmp_path, "report": "report.pdf", "sources": name_list, "trace": True,
    }, cohort_bytes


def test_offline_replay_preserves_legacy_locations_planner_and_fallback(projected_case, monkeypatch):
    options, cohort = projected_case

    def unexpected_external_call(*args, **kwargs):
        pytest.fail("unexpected dependency on a provider, environment, or network")

    monkeypatch.setattr(run_verification_pipeline, "_chat_model", unexpected_external_call)
    monkeypatch.setattr(run_verification_pipeline, "load_dotenv", unexpected_external_call)
    monkeypatch.setattr(socket.socket, "connect", unexpected_external_call)
    outcome = replay(**options)
    assert outcome == replay(**{**options, "sources": reversed(options["sources"])})
    assert outcome["complete"] and not outcome["llm_enabled"]
    assert outcome["run_provenance"]["mode"] == MODE
    assert outcome["run_provenance"]["report_sha256"] == _digest((options["source_root"] / "report.pdf").read_bytes())
    assert outcome["run_provenance"]["query_mapping_sha256"] == options["expected_mapping_sha256"]
    assert outcome["run_provenance"]["query_manifest_sha256"] == _digest(options["manifest_bytes"])
    result, = outcome["results"]
    question, = result["question_results"]
    assert question["status"] == "insufficient_evidence"
    assert not result["review"]["llm_errors"]
    question_trace, = result["trace"]["search"]["questions"]
    assert question_trace["searches"].keys() == {"supporting", "refuting", "gap"}
    assert all(item["dense_score"] == 0 and item["score"] == item["sparse_score"]
               for items in question_trace["searches"].values() for item in items)
    old_evidence = {item.evidence_id: item.to_dict() for name in options["sources"]
                    for item in load_file(options["source_root"] / name)}
    assert {item["evidence_id"] for item in result["evidence"]} == old_evidence.keys()
    for item in result["evidence"]:
        expected = old_evidence[item["evidence_id"]]
        assert {key: item[key] for key in expected} == expected

    policy = _json({
        "schema_version": 1, "cohort_sha256": _digest(cohort), "execution_policy_sha256": "a" * 64,
        "v1_pipeline_fingerprint": "b" * 64, "v2_pipeline_fingerprint": "c" * 64, "target_answers": 1,
    })
    normalized = adapt(
        **{key: options[key] for key in ("manifest_bytes", "mapping_bytes", "expected_mapping_sha256")},
        legacy_run_bytes=_json(outcome), expected_legacy_run_sha256=_digest(_json(outcome)),
        policy_bytes=policy, expected_policy_sha256=_digest(policy), cohort_bytes=cohort,
    )
    row, = normalized["rows"]
    assert row["decision"] == "Abstain"
    assert {"kind": "pdf_page", "page": 2} in [item["locator"] for item in row["citations"]]
    assert {"kind": "xlsx_row", "sheet": "Financials", "row": 2} in [item["locator"] for item in row["citations"]]


@pytest.mark.parametrize("name", ["report.pdf", "issuer.pdf", "financials.xlsx"])
def test_rejects_changed_originals(projected_case, name):
    options, _ = projected_case
    path = options["source_root"] / name
    path.write_bytes(path.read_bytes() + b"\n")
    mismatch = "legacy_report_sha256_mismatch" if name == "report.pdf" else "legacy_source_sha256_mismatch"
    with pytest.raises(AdapterError, match=mismatch):
        replay(**options)


@pytest.mark.parametrize("name", ["manifest", "mapping"])
def test_rejects_changed_projection_bytes(projected_case, name):
    options, _ = projected_case
    options[f"{name}_bytes"] += b" "
    with pytest.raises(AdapterError, match=f"{name}_sha256_mismatch"):
        replay(**options)


def test_rejects_unapproved_or_missing_sources(projected_case):
    options, _ = projected_case
    options["sources"] = ["financials.xlsx", "elsewhere.pdf"]
    with pytest.raises(AdapterError, match="legacy_source_inventory_mismatch"):
        replay(**options)


def test_cli_reports_output_hash_and_declines_overwrite(projected_case, tmp_path, monkeypatch, capsys):
    options, _ = projected_case
    manifest, mapping, output = (tmp_path / name for name in ("query-manifest.json", "query-mapping.json", "run.json"))
    manifest.write_bytes(options["manifest_bytes"])
    mapping.write_bytes(options["mapping_bytes"])
    monkeypatch.setattr(sys, "argv", [
        "replay_legacy_lexical_for_paired.py", "--manifest", str(manifest), "--mapping", str(mapping),
        "--mapping-sha256", options["expected_mapping_sha256"], "--source-root", str(tmp_path),
        "--report", options["report"], "--source", "financials.xlsx", "--source", "issuer.pdf", "--output", str(output),
    ])
    main()
    record = json.loads(capsys.readouterr().out)
    assert record == {"mode": MODE, "raw_run_sha256": _digest(output.read_bytes()), "part_count": 1}
    with pytest.raises(SystemExit) as rejected:
        main()
    assert rejected.value.code == 2
    assert record["raw_run_sha256"] == _digest(output.read_bytes())
