from copy import deepcopy
from hashlib import sha256
import json

import pytest

from scripts.adapt_atomic_review_for_paired import adapt, claim_fingerprint


REPORT = "a" * 64
PDF = "b" * 64
WORKBOOK = "c" * 64
PIPELINE = "d" * 64
EXECUTION_POLICY = "e" * 64
TRACE = "f" * 64
QUOTE = "Cash and cash equivalents were HKD 34 million."


def encoded(value):
    payload = json.dumps(value).encode()
    return payload, sha256(payload).hexdigest()


@pytest.fixture
def paired_input():
    cohort = {"schema_version": 1, "case_split": "development", "rows": [{
        "report_sha256": REPORT, "atomic_claim_id": "cash", "issuer_id": "issuer-a",
        "claim_sha256": claim_fingerprint(QUOTE), "source_sha256s": [PDF, WORKBOOK],
    }]}
    run = {
        "schema_version": "2.0", "complete": True, "extraction_errors": [],
        "metrics": {"usage": {"calls": 0}}, "pipeline_fingerprint": PIPELINE,
        "report": "report.docx",
        "document_sha256": {"report.docx": REPORT, "financials.pdf": PDF, "review.xlsx": WORKBOOK},
        "results": [{
            "atomic_claim_id": "cash", "anchor": {"filename": "report.docx", "document_sha256": REPORT},
            "quote": QUOTE.replace("were ", "were\n"), "decision": "Verified", "reason_code": "tool_comparison",
            "evidence_ids": ["pdf-row", "excel-row"], "calculation_trace_ids": [TRACE],
            "calculation": {"observation": {"locator": {
                "document_id": "review.xlsx", "document_sha256": WORKBOOK, "sheet": "Cash Flow", "cell": "B5",
            }}, "comparison": {"tool_run_id": TRACE}},
        }],
        "evidence": {
            "pdf-row": {
                "evidence_id": "pdf-row", "source_file": "financials.pdf", "content": QUOTE,
                "location": {"document_id": PDF, "page": 42, "bbox": [20, 30, 70, 46],
                             "coordinate_system": "pymupdf_unrotated_points_top_left"},
            },
            "excel-row": {
                "evidence_id": "excel-row", "source_file": "review.xlsx", "content": "Cash | 34",
                "location": {"document_id": WORKBOOK, "sheet": "Cash Flow", "row": 5},
            },
        },
    }
    return cohort, run


def normalized(cohort, *runs):
    cohort_bytes, cohort_digest = encoded(cohort)
    return adapt(cohort_bytes, [encoded(run) for run in runs],
                 cohort_sha256=cohort_digest, execution_policy_sha256=EXECUTION_POLICY)


def test_keeps_final_native_locations_and_the_traced_excel_cell(paired_input):
    cohort, run = paired_input
    result = normalized(cohort, run).rows[0]
    assert result.decision == "Verified" and result.priority is None
    assert result.calculation_trace_ids == [TRACE]
    assert result.unresolved_citation_count == 0
    assert [entry.locator.model_dump() for entry in result.citations] == [
        {"kind": "pdf_region", "page": 42, "bbox": (20, 30, 70, 46)},
        {"kind": "xlsx_row", "sheet": "Cash Flow", "row": 5},
    ]
    assert [entry.locator.model_dump() for entry in result.calculation_input_citations] == [
        {"kind": "xlsx_cell", "sheet": "Cash Flow", "cell": "B5"},
    ]


def test_unresolved_citations_remain_visible_to_the_auditor(paired_input):
    cohort, run = paired_input
    run["evidence"]["pdf-row"]["location"]["coordinate_system"] = "unapproved"
    run["evidence"]["excel-row"]["location"]["document_id"] = REPORT
    result = normalized(cohort, run).rows[0]
    assert result.decision == "Verified"
    assert result.citations == []
    assert result.unresolved_citation_count == 2


def test_excludes_cells_in_a_different_row_and_unreferenced_candidates(paired_input):
    cohort, run = paired_input
    run["evidence"]["unused"] = deepcopy(run["evidence"]["pdf-row"])
    run["results"][0]["calculation"]["observation"]["locator"]["cell"] = "B6"
    result = normalized(cohort, run).rows[0]
    assert [entry.locator.kind for entry in result.citations] == ["pdf_region", "xlsx_row"]
    assert result.calculation_input_citations == []


def test_same_quote_at_a_different_anchor_is_rejected(paired_input):
    cohort, run = paired_input
    cohort["rows"][0]["report_anchor"] = {"kind": "docx_paragraph", "paragraph": 4}
    anchor = run["results"][0]["anchor"]
    anchor["paragraph"] = 4
    assert normalized(cohort, run).rows[0].decision == "Verified"
    anchor["paragraph"] = 5
    with pytest.raises(ValueError, match="claim_anchor_does_not_match_frozen_cohort"):
        normalized(cohort, run)


@pytest.mark.parametrize(("mismatch", "message"), [
    ("partial", "complete_v2_run_required"),
    ("budget", "complete_v2_run_required"),
    ("quote", "claim_does_not_match_frozen_cohort"),
    ("extra_source", "source_set_does_not_match_frozen_cohort"),
    ("trace", "calculation_trace_reference_mismatch"),
    ("missing_claim", "complete_cohort"),
    ("duplicate_claim", "duplicate_prediction"),
    ("duplicate_run", "duplicate_raw_run"),
])
def test_rejects_results_that_do_not_match_approved_inputs(paired_input, mismatch, message):
    cohort, run = paired_input
    result = run["results"][0]
    runs = [run]
    if mismatch == "partial":
        run["complete"] = False
    elif mismatch == "budget":
        run["metrics"]["usage"]["budget_denials"] = 1
    elif mismatch == "quote":
        result["quote"] = QUOTE.replace("34", "43")
    elif mismatch == "extra_source":
        run["document_sha256"]["unreviewed.pdf"] = "1" * 64
    elif mismatch == "trace":
        result["calculation_trace_ids"] = ["0" * 64]
    elif mismatch == "missing_claim":
        run["results"] = []
    elif mismatch == "duplicate_claim":
        run["results"].append(deepcopy(result))
    elif mismatch == "duplicate_run":
        runs.append(run)
    with pytest.raises(ValueError, match=message):
        normalized(cohort, *runs)


def test_refuses_result_changed_after_approval(paired_input):
    cohort, run = paired_input
    cohort_bytes, cohort_digest = encoded(cohort)
    _, pinned = encoded(run)
    run["results"][0]["decision"] = "Contradicted"
    changed, _ = encoded(run)
    with pytest.raises(ValueError, match="input_sha256_mismatch"):
        adapt(cohort_bytes, [(changed, pinned)], cohort_sha256=cohort_digest,
              execution_policy_sha256=EXECUTION_POLICY)
