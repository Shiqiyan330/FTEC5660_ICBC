from scripts.run_verification_pipeline import _request


def test_request_projects_claim_facts_without_statement() -> None:
    request = _request({
        "part_id": "p1",
        "content": "A claim",
        "claim": {"statement": "A claim", "value": 10, "unit": "%", "unexpected": "ignored"},
        "queries": [{"query_id": "q1", "text": "check"}],
    })
    assert request.claim == "A claim"
    assert request.claim_facts.value == 10
    assert request.claim_facts.unit == "%"
