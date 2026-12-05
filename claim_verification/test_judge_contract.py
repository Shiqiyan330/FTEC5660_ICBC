import json
from types import SimpleNamespace

import pytest

from claim_verification.atomic import AtomicClaim
from claim_verification.atomic_pipeline import _quoted_judgement


CLAIM = AtomicClaim(
    atomic_claim_id="a1", parent_claim_id="p1", quote="The auditor issued a qualified opinion.",
    claim_type="borrower_fact", question="What type of audit opinion was issued?",
    anchor={"filename": "claim.docx", "document_sha256": "a" * 64, "paragraph": 1},
)
SOURCE = {
    "evidence_id": "opinion", "source_file": "source.pdf", "location": {"page": 1},
    "content": "The statements give a true\nand fair view of the Group.",
}


def _model(output):
    return SimpleNamespace(invoke_data=lambda prompt, data, *, purpose: output)


def _response(quote, identifier="e1"):
    return json.dumps({
        "scope_aligned": True, "relation": "refutes", "reason": "Unmodified opinion",
        "citations": {identifier: quote},
    })


def test_citation_can_flatten_whitespace_and_resolves_to_the_original_span():
    def review(prompt, data, *, purpose):
        assert purpose == "review"
        assert "Independently recheck" in prompt
        return _response("give a true and fair view")

    outcome = _quoted_judgement(SimpleNamespace(invoke_data=review), CLAIM, [SOURCE], review=True)
    assert outcome.error is None
    assert outcome.assessment.citations == {"opinion": "give a true\nand fair view"}


@pytest.mark.parametrize(("response", "code"), [
    (" \n", "model_output_blank"),
    ("{", "model_json_invalid"),
    ("{}", "model_schema_invalid"),
    (_response("give a true … view"), "model_citation_unmatched"),
    (_response("give a true", "unknown"), "model_citation_unknown"),
    ('{"relation":"refutes","reason":"Missing citation"}', "model_citation_missing"),
])
def test_response_failures_have_bounded_reasons_and_an_insufficient_assessment(response, code):
    outcome = _quoted_judgement(_model(response), CLAIM, [SOURCE])
    assert outcome.error == code
    assert outcome.assessment.relation == "insufficient"
    assert not outcome.assessment.citations
