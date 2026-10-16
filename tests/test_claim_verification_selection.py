from claim_verification.selection_pipeline import EvidenceSelectionPipeline


def test_selection_prompt_does_not_duplicate_raw_searches() -> None:
    payload = {
        "claim": "claim",
        "questions": [{"question_id": "q1", "question": "question", "searches": {"supporting": ["large"]}}],
        "candidates": [{"evidence_id": "e1", "content": "evidence", "score": 1, "question_ids": ["q1"]}],
    }
    compact = EvidenceSelectionPipeline._prompt_payload(payload)
    assert "searches" not in compact["questions"][0]
    assert compact["candidates"][0]["evidence_id"] == "e1"
