from pathlib import Path

import pytest
from langchain_core.runnables import RunnableLambda

from query_extraction import extract_queries
from query_extraction.loaders import load_report
from query_extraction.models import ExtractedParts


class FakeStructuredLLM:
    def __init__(self, *responses):
        self.responses = iter(responses)

    def with_structured_output(self, _schema):
        return RunnableLambda(lambda _input: next(self.responses))


def test_load_report_supports_real_docx():
    chunks = load_report("data/Simulation3031_Credit_Assessment.docx")
    assert chunks
    assert chunks[0].location["type"] == "docx"
    assert all(chunk.location["paragraph"] > 0 for chunk in chunks)


def test_extract_queries_adds_stable_ids_and_locations():
    response = ExtractedParts.model_validate(
        {
            "parts": [
                {
                    "type": "structured",
                    "content": "Revenue was US$2,027.5 million.",
                    "claim": {"metric": "revenue", "value": 2027.5, "unit": "USD million", "period": "FY2026"},
                    "queries": [{"query_id": "revenue", "text": "FY2026 group revenue", "terms": ["revenue", "FY2026"]}],
                }
            ]
        }
    )
    report = Path("tests/_query_extraction_report.txt")
    output = Path("tests/_query_manifest.json")
    try:
        report.write_text("Revenue was US$2,027.5 million.\n\nOther paragraph.", encoding="utf-8")
        manifest = extract_queries(report, FakeStructuredLLM(response, ExtractedParts(parts=[])), output)
        assert manifest.parts[0].part_id == "part_001"
        assert manifest.parts[0].queries[0].query_id == "query_001_revenue"
        assert manifest.parts[0].location.type == "txt"
        assert output.exists()
    finally:
        report.unlink(missing_ok=True)
        output.unlink(missing_ok=True)


def test_heading_is_skipped_and_wrong_location_is_rejected():
    report = Path("tests/_heading_report.txt")
    try:
        report.write_text("EXECUTIVE SUMMARY\n\nRevenue increased.\n\nDebt fell.", encoding="utf-8")
        valid = ExtractedParts.model_validate({"parts": [{
            "type": "unstructured", "content": "Revenue increased.",
            "queries": [{"query_id": "revenue", "text": "revenue increased"}],
        }]})
        manifest = extract_queries(report, FakeStructuredLLM(valid, ExtractedParts(parts=[])))
        assert len(manifest.parts) == 1
        assert manifest.parts[0].location.paragraph == 2
        with pytest.raises(ValueError, match="not in source"):
            extract_queries(report, FakeStructuredLLM(valid, valid))
    finally:
        report.unlink(missing_ok=True)
