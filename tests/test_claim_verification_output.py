from claim_verification.models import ReviewQuestion, VerificationRequest
from claim_verification.pipeline import VerificationPipeline


class Search:
    def invoke(self, request):
        return {"questions": [{"question_id": "q1", "question": "q", "candidates": [
            {"evidence_id": "e1", "content": "text", "score": 1}
        ]}], "candidate_count": 1}


class Selection:
    def invoke(self, payload):
        return {"selection": {}, "evidence": [{"evidence_id": "e1", "content": "text", "support_relation": "supports"}]}


class Judge:
    def invoke(self, payload):
        return {"judgement": {"status": "supported", "confidence": 0.9, "question_results": []}}


class Review:
    def invoke(self, payload):
        return {"review": {"status": "supported", "confidence": 0.9, "required": False}}


def request():
    return VerificationRequest(
        claim_id="p1", claim="claim",
        review_questions=[ReviewQuestion(question_id="q1", text="q")],
    )


def test_trace_is_opt_in() -> None:
    pipeline = VerificationPipeline(Search(), Selection(), Judge(), Review())
    result = pipeline.invoke(request())
    assert result.trace is None
    assert "intermediate" not in result.review

    traced = VerificationPipeline(Search(), Selection(), Judge(), Review(), include_trace=True).invoke(request())
    assert traced.trace["search"]["candidate_count"] == 1
