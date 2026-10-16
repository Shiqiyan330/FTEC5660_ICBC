from claim_verification.pipeline import VerificationPipeline


def test_flatten_caps_candidates_per_question_without_starving_later_questions() -> None:
    questions = [
        {
            "question_id": "q1",
            "candidates": [{"evidence_id": f"e{i}", "score": i} for i in range(3)],
        },
        {
            "question_id": "q2",
            "candidates": [{"evidence_id": f"e{i}", "score": i} for i in range(3, 6)],
        },
    ]

    flattened = VerificationPipeline._flatten(questions, max_candidates=2)
    by_id = {item["evidence_id"]: item for item in flattened}

    assert set(by_id) == {"e0", "e1", "e3", "e4"}
    assert by_id["e0"]["question_ids"] == ["q1"]
    assert by_id["e3"]["question_ids"] == ["q2"]
