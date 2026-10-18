from copy import deepcopy
from pathlib import Path

import pytest
from docx import Document

from query_extraction.loaders import ReportChunk
from scripts.export_verification_web import build_web_payload, english_display, load_report_blocks


def test_english_display_preserves_status_and_ids_and_requires_complete_translation():
    source = {"status": "refuted", "evidence_ids": ["e1"], "reason": "收入下降。"}
    translated = english_display(source, {"收入下降。": "Revenue fell."})
    assert translated == {"status": "refuted", "evidence_ids": ["e1"], "reason": "Revenue fell."}
    assert source["reason"] == "收入下降。"
    with pytest.raises(ValueError, match="Missing English"):
        english_display(source, {})


def example():
    manifest = {"report": {"file_name": "report.docx"}, "parts": [
        {"part_id": "p1", "content": "Revenue grew.", "location": {"paragraph": 1},
         "review_questions": [{"question_id": "q1", "text": "Did revenue grow?"}]}
    ]}
    result = {"complete": True, "results": [
        {"claim_id": "p1", "status": "refuted",
         "question_results": [{"question_id": "q1", "status": "refuted", "evidence_ids": ["e1"]}],
         "review": {"status": "refuted", "reason": "Revenue fell."},
         "evidence": [{"evidence_id": "e1", "source_file": "annual report.pdf", "content": "Revenue fell.",
                       "location": {"page": 14}, "support_relation": "refutes"}]}
    ]}
    chunks = [ReportChunk("Revenue grew.", {"paragraph": 1})]
    return manifest, result, chunks


def test_export_keeps_final_status_questions_and_exact_source():
    payload = build_web_payload(*example())
    claim = payload["claims"][0]
    assert claim["status"] == claim["question_results"][0]["status"] == "refuted"
    assert claim["question_results"][0]["text"] == "Did revenue grow?"
    assert payload["evidence"]["e1"]["url"] == "sources/annual%20report.pdf#page=14"
    assert "trace" not in claim


@pytest.mark.parametrize("failure", ["partial", "missing_claim", "duplicate", "question_id", "evidence_id", "paragraph", "source_path"])
def test_invalid_join_fails_instead_of_showing_misaligned_results(failure):
    manifest, result, chunks = example()
    claim = result["results"][0]
    if failure == "partial":
        result["complete"] = False
    elif failure == "missing_claim":
        result["results"] = []
    elif failure == "duplicate":
        result["results"].append(deepcopy(claim))
    elif failure == "question_id":
        claim["question_results"][0]["question_id"] = "foreign"
    elif failure == "evidence_id":
        claim["question_results"][0]["evidence_ids"] = ["foreign"]
    elif failure == "paragraph":
        manifest["parts"][0]["content"] = "Different claim."
    else:
        claim["evidence"][0]["source_file"] = "../annual.pdf"
    with pytest.raises(ValueError):
        build_web_payload(manifest, result, chunks)


def test_shared_evidence_is_deduplicated_but_relation_is_per_claim():
    manifest, result, chunks = example()
    second_part = deepcopy(manifest["parts"][0])
    second_part["part_id"] = "p2"
    manifest["parts"].append(second_part)
    second_result = deepcopy(result["results"][0])
    second_result["claim_id"] = "p2"
    second_result["evidence"][0]["support_relation"] = "supports"
    result["results"].append(second_result)
    payload = build_web_payload(manifest, result, chunks)
    assert len(payload["evidence"]) == 1
    assert payload["claims"][1]["evidence"][0]["support_relation"] == "supports"
    second_result["evidence"][0]["content"] = "Conflicting source text."
    with pytest.raises(ValueError, match="Inconsistent source"):
        build_web_payload(manifest, result, chunks)


def test_docx_tables_preserve_reading_order_and_paragraph_ids():
    # Avoid pytest tmp_path on machines with restricted temp-directory permissions.
    path = Path("data/results/web-export-test.docx")
    document = Document()
    document.add_paragraph("Before")
    table = document.add_table(rows=2, cols=1)
    table.cell(0, 0).text = "Metric"
    table.cell(1, 0).text = "30"
    document.add_paragraph("")
    document.add_paragraph("After")
    try:
        document.save(path)
        assert load_report_blocks(path) == [
            {"type": "paragraph", "paragraph": 1},
            {"type": "table", "rows": [["Metric"], ["30"]]},
            {"type": "paragraph", "paragraph": 3},
        ]
    finally:
        path.unlink(missing_ok=True)
