import json
from types import SimpleNamespace

import pytest
from pydantic import ValidationError

from claim_verification.llm_utils import invoke_json
from claim_verification.models import Judgement, ReviewDecision
from claim_verification.judgement_pipeline import JudgementPipeline
from claim_verification.review_pipeline import ReviewPipeline
from claim_verification.selection_pipeline import EvidenceSelectionPipeline


class Responses:
    def __init__(self, *values):
        self.values = iter(values)
        self.prompts = []

    def invoke(self, prompt):
        self.prompts.append(prompt)
        value = next(self.values)
        return SimpleNamespace(content=value if isinstance(value, str) else json.dumps(value))


def question(status="supported"):
    return {"question_id": "q1", "status": status, "evidence_ids": ["e1"], "reason": "review"}


def test_schema_is_sent_and_missing_status_is_retried():
    llm = Responses({"claim": "copied input"}, {"status": "insufficient_evidence", "reason": "review"})
    result = invoke_json(llm, "check", ReviewDecision)
    assert result.status == "insufficient_evidence"
    assert result.reason == "review"  # Alias normalization must not rewrite explanations.
    assert '"required": ["status"]' in llm.prompts[0]
    assert len(llm.prompts) == 2
    assert "上次输出未通过校验" in llm.prompts[1]


def test_malformed_json_is_retried_and_unknown_status_is_rejected():
    llm = Responses('{"status":', {"status": "invented_status"})
    with pytest.raises(ValidationError):
        invoke_json(llm, "check", Judgement)
    assert len(llm.prompts) == 2


def test_selection_retries_silent_empty_shape_and_hallucinated_ids():
    payload = {"candidates": [{"evidence_id": "e1", "content": "text"}]}
    llm = Responses({}, {"selected_evidence_ids": ["e1"], "decisions": [
        {"evidence_id": "e1", "relation": "supports"}
    ]})
    result = EvidenceSelectionPipeline(llm).invoke(payload)
    assert result["evidence"][0]["support_relation"] == "supports"
    assert "llm_error" not in result
    invalid = Responses(*[{"selected_evidence_ids": ["fake"], "decisions": []}] * 2)
    assert "llm_error" in EvidenceSelectionPipeline(invalid).invoke(payload)


def test_explicit_no_relevant_evidence_is_not_padded():
    result = EvidenceSelectionPipeline(Responses({"selected_evidence_ids": [], "decisions": []})).invoke(
        {"candidates": [{"evidence_id": "e1", "content": "unrelated"}]}
    )
    assert result["evidence"] == []


def test_judge_retries_missing_questions_instead_of_deriving_successful_output():
    llm = Responses({"status": "supported"}, {"status": "supported", "question_results": [question()]})
    result = JudgementPipeline(llm).invoke({
        "review_questions": [{"question_id": "q1", "text": "fact?"}],
        "evidence": [{"evidence_id": "e1", "support_relation": "relevant_but_insufficient"}],
    })
    assert len(llm.prompts) == 2
    assert result["judgement"]["question_results"][0]["status"] == "supported"
    assert "llm_error" not in result


def test_review_preserves_normal_insufficient_evidence_and_checks_ids():
    llm = Responses(
        {"status": "supported", "question_results": [{**question(), "evidence_ids": ["fake"]}]},
        {"status": "insufficient_evidence", "required": False,
         "question_results": [question("insufficient_evidence")]},
    )
    result = ReviewPipeline(llm).invoke({
        "claim": "fact", "judgement": {"status": "supported"},
        "search": {"questions": [{"question_id": "q1", "question": "fact?"}]},
        "selected": {"evidence": [{"evidence_id": "e1"}]},
    })
    assert len(llm.prompts) == 2
    assert result["review"]["status"] == "insufficient_evidence"
    assert not result["review"]["required"]
    assert "fact?" in llm.prompts[0]
