from claim_verification.judgement_pipeline import JudgementPipeline


def test_fallback_judgement_populates_question_results() -> None:
    result = JudgementPipeline().invoke({
        "review_questions": [
            {"question_id": "q1", "text": "support?"},
            {"question_id": "q2", "text": "missing?"},
        ],
        "evidence": [
            {"evidence_id": "e1", "question_ids": ["q1"], "support_relation": "supports"},
        ],
        "checks": {},
    })

    rows = {item["question_id"]: item for item in result["judgement"]["question_results"]}
    assert rows["q1"]["status"] == "supported"
    assert rows["q1"]["evidence_ids"] == ["e1"]
    assert rows["q2"]["status"] == "insufficient_evidence"
