import json
import sys
from copy import deepcopy
from hashlib import sha256

import pytest

from scripts.adapt_legacy_review_for_paired import AdapterError, adapt, adapt_many, main
from scripts.evaluate_atomic_paired import NormalizedRun


def _json(value):
    return json.dumps(value, ensure_ascii=False).encode("utf-8")


def _digest(payload):
    return sha256(payload).hexdigest()


@pytest.fixture
def artifacts():
    statuses = ("supported", "refuted", "partially_supported", "insufficient_evidence",
                "conflicting_evidence", "needs_review")
    report_sha256 = "a" * 64
    sources = {"accounts.pdf": "b" * 64, "values.xlsx": "c" * 64}
    manifest = {
        "report": {"reviewed": True},
        "parts": [{
            "part_id": "p1", "type": "unstructured", "content": "Synthetic statement",
            "location": {"type": "docx", "file": "draft.docx"},
            "queries": [{"query_id": f"q{i}", "text": "Synthetic question"} for i, _ in enumerate(statuses)],
        }],
    }
    cohort = {
        "schema_version": 1, "case_split": "development", "rows": [
            {"report_sha256": report_sha256, "atomic_claim_id": f"a{i}", "issuer_id": "test issuer",
             "claim_sha256": _digest(str(i).encode()), "source_sha256s": list(sources.values())}
            for i, _ in enumerate(statuses)
        ],
    }
    return {
        "manifest": manifest,
        "cohort": cohort,
        "policy": {"schema_version": 1, "cohort_sha256": _digest(_json(cohort)), "target_answers": 2,
                   "execution_policy_sha256": "d" * 64, "v1_pipeline_fingerprint": "e" * 64,
                   "v2_pipeline_fingerprint": "f" * 64},
        "mapping": {
            "schema_version": "1.0", "report_sha256": report_sha256,
            "manifest_sha256": _digest(_json(manifest)), "cohort_sha256": _digest(_json(cohort)),
            "source_document_sha256": sources,
            "mappings": [{"part_id": "p1", "question_id": f"q{i}", "atomic_claim_id": f"a{i}"}
                         for i, _ in enumerate(statuses)],
        },
        "legacy_run": {
            "complete": True, "part_count": 1, "expected_part_count": 1, "results": [{
                "claim_id": "p1", "status": "needs_review", "review": {"llm_errors": []},
                "question_results": [
                    {"question_id": f"q{i}", "status": status,
                     "evidence_ids": ["page-7"] if i == 0 else ["row-12"] if i == 1 else []}
                    for i, status in enumerate(statuses)
                ],
                "evidence": [
                    {"evidence_id": "page-7", "source_file": "accounts.pdf", "source_type": "pdf",
                     "location": {"page": 7}, "content": "PDF evidence"},
                    {"evidence_id": "row-12", "source_file": "values.xlsx", "source_type": "table",
                     "location": {"sheet": "資產負債表", "row": 12}, "content": "Workbook evidence"},
                ],
            }],
        },
    }


def _options(artifacts):
    payloads = {f"{name}_bytes": _json(value) for name, value in artifacts.items()}
    return {
        **payloads,
        **{f"expected_{name}_sha256": _digest(payloads[f"{name}_bytes"])
           for name in ("mapping", "legacy_run", "policy")},
    }


def test_normalizes_question_decisions_and_native_locators(artifacts):
    output = NormalizedRun.model_validate(adapt(**_options(artifacts)))
    assert output.complete and output.version == "v1"
    assert output.raw_run_sha256 == [_digest(_json(artifacts["legacy_run"]))]
    assert output.pipeline_fingerprint == artifacts["policy"]["v1_pipeline_fingerprint"]
    assert [row.decision for row in output.rows] == ["Verified", "Contradicted"] + ["Abstain"] * 4
    assert [row.atomic_claim_id for row in output.rows] == [f"a{i}" for i in range(6)]
    assert all(row.priority is None and not row.calculation_trace_ids for row in output.rows)
    assert output.rows[0].citations[0].model_dump() == {
        "source_sha256": "b" * 64, "locator": {"kind": "pdf_page", "page": 7},
    }
    assert output.rows[1].citations[0].model_dump() == {
        "source_sha256": "c" * 64, "locator": {"kind": "xlsx_row", "sheet": "資產負債表", "row": 12},
    }
    assert all(not row.citations for row in output.rows[2:])


@pytest.mark.parametrize("name", ["mapping", "manifest", "policy", "cohort", "legacy_run"])
def test_rejects_unapproved_bytes(artifacts, name):
    options = _options(artifacts)
    options[f"{name}_bytes"] += b" "
    with pytest.raises(AdapterError, match=f"{name}_sha256_mismatch"):
        adapt(**options)


@pytest.mark.parametrize(("change", "error"), [
    ({"complete": False}, "incomplete_legacy_run"),
    ({"expected_part_count": 2}, "incomplete_legacy_run"),
    ({"part_count": 2, "expected_part_count": 2}, "incomplete_legacy_run"),
    ({"results": []}, "legacy_part_inventory_mismatch"),
])
def test_rejects_partial_legacy_artifact(artifacts, change, error):
    artifacts["legacy_run"].update(change)
    with pytest.raises(AdapterError, match=error):
        adapt(**_options(artifacts))


def test_rejects_legacy_pipeline_error(artifacts):
    artifacts["legacy_run"]["results"][0]["review"]["llm_errors"] = ["Synthetic timeout"]
    with pytest.raises(AdapterError, match="legacy_run_contains_pipeline_errors"):
        adapt(**_options(artifacts))


@pytest.mark.parametrize(("field", "duplicate", "error"), [
    ("question_results", False, "legacy_question_inventory_mismatch"),
    ("question_results", True, "duplicate_legacy_question"),
    ("evidence", True, "duplicate_legacy_evidence"),
])
def test_rejects_incomplete_or_duplicate_nested_records(artifacts, field, duplicate, error):
    rows = artifacts["legacy_run"]["results"][0][field]
    if duplicate:
        rows.append(rows[0])
    else:
        rows.pop()
    with pytest.raises(AdapterError, match=error):
        adapt(**_options(artifacts))


@pytest.mark.parametrize(("changes", "error"), [
    ({"question_id": "q0"}, "duplicate_mapped_question"),
    ({"question_id": "absent"}, "mapping_question_inventory_mismatch"),
    ({"atomic_claim_id": " A0 "}, "duplicate_mapped_atomic_claim"),
    ({"atomic_claim_id": "absent"}, "mapping_cohort_claim_inventory_mismatch"),
])
def test_rejects_non_bijective_or_incomplete_atom_mapping(artifacts, changes, error):
    artifacts["mapping"]["mappings"][-1].update(changes)
    with pytest.raises(AdapterError, match=error):
        adapt(**_options(artifacts))


@pytest.mark.parametrize(("evidence_ids", "unresolved", "resolved"), [
    ([], 0, 0),
    (["absent"], 1, 0),
    (["page-7", "absent"], 1, 1),
])
def test_preserves_absent_or_unresolvable_citations(artifacts, evidence_ids, unresolved, resolved):
    artifacts["legacy_run"]["results"][0]["question_results"][0]["evidence_ids"] = evidence_ids
    output = NormalizedRun.model_validate(adapt(**_options(artifacts)))
    row = output.rows[0]
    assert row.decision == "Verified"
    assert row.unresolved_citation_count == unresolved
    assert len(row.citations) == resolved


def test_rejects_duplicate_citation_reference(artifacts):
    artifacts["legacy_run"]["results"][0]["question_results"][0]["evidence_ids"] = ["page-7", "page-7"]
    with pytest.raises(AdapterError, match="duplicate_legacy_citation"):
        adapt(**_options(artifacts))


@pytest.mark.parametrize("changes", [
    {"location": {"page": True}},
    {"location": {"page": 0}},
    {"location": {"page": 7, "bbox": [0, 0, 1, 1]}},
    {"source_file": "unlisted.pdf"},
    {"content": " "},
])
def test_preserves_malformed_legacy_locators_as_unresolved(artifacts, changes):
    artifacts["legacy_run"]["results"][0]["evidence"][0].update(changes)
    output = NormalizedRun.model_validate(adapt(**_options(artifacts)))
    assert output.rows[0].decision == "Verified"
    assert output.rows[0].unresolved_citation_count == 1
    assert output.rows[0].citations == []


def test_combines_every_report_and_rejects_missing_or_duplicate_cases(artifacts):
    by_report = [deepcopy(artifacts) for _ in range(10)]
    rows = []
    for index, case in enumerate(by_report):
        report = _digest(f"report {index}".encode())
        for row in case["cohort"]["rows"]:
            row["report_sha256"] = report
            rows.append(row)
        case["mapping"]["report_sha256"] = report
        case["legacy_run"]["manifest"] = f"report-{index}.json"
    cohort_bytes = _json({**artifacts["cohort"], "rows": rows})
    cohort_digest = _digest(cohort_bytes)
    policy_bytes = _json({**artifacts["policy"], "cohort_sha256": cohort_digest})
    cases = []
    for case in by_report:
        case["mapping"]["cohort_sha256"] = cohort_digest
        cases.append({key: value for key, value in _options(case).items()
                      if key not in {"policy_bytes", "cohort_bytes", "expected_policy_sha256"}})
    common = {"policy_bytes": policy_bytes, "expected_policy_sha256": _digest(policy_bytes),
              "cohort_bytes": cohort_bytes}
    output = adapt_many(cases=cases, **common)
    assert len(output["raw_run_sha256"]) == 10 and len(output["rows"]) == 60
    assert output == adapt_many(cases=reversed(cases), **common)
    with pytest.raises(AdapterError, match="legacy_report_inventory_mismatch"):
        adapt_many(cases=cases[:-1], **common)
    with pytest.raises(AdapterError, match="duplicate_legacy_report"):
        adapt_many(cases=[*cases, cases[0]], **common)


def test_cli_attests_inputs_and_never_replaces_output(artifacts, tmp_path, monkeypatch, capsys):
    arguments = ["adapt_legacy_review_for_paired.py"]
    for name, value in artifacts.items():
        path = tmp_path / f"{name}.json"
        payload = _json(value)
        path.write_bytes(payload)
        flag = name.replace("_", "-")
        arguments.extend([f"--{flag}", str(path)])
        if name in {"mapping", "legacy_run", "policy"}:
            arguments.extend([f"--{flag}-sha256", _digest(payload)])
    output = tmp_path / "normalized.json"
    monkeypatch.setattr(sys, "argv", [*arguments, "--output", str(output)])
    main()
    provenance = json.loads(capsys.readouterr().out)
    assert provenance["cases"][0]["manifest_sha256"] == _digest(_json(artifacts["manifest"]))
    assert provenance["cases"][0]["mapping_sha256"] == _digest(_json(artifacts["mapping"]))
    assert provenance["normalized_run_sha256"] == _digest(output.read_bytes())
    with pytest.raises(SystemExit) as rejected:
        main()
    assert rejected.value.code == 2
    assert provenance["normalized_run_sha256"] == _digest(output.read_bytes())
