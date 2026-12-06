"""Synthetic regressions for location-level and historical retrieval metrics."""

import pytest

from scripts.evaluate_retrieval_ablation import evaluate_ablation


def _query(query_id, relevance, **labels):
    return {
        "query_id": query_id, "issuer_id": "issuer", "report_id": "report",
        "split": "blind", "relevance": relevance, **labels,
    }


def _run(**candidates):
    return {"results": [{"query_id": key, "candidates": values} for key, values in candidates.items()]}


def test_v2_retrieval_requires_complete_run():
    gold = {"queries": [_query("q1", {"row": 3})]}
    run = _run(q1=["row"])
    assert evaluate_ablation(gold, {"legacy": run})["runs"]["legacy"]["recall_at_20"] == 1
    run["schema_version"] = "2.0"
    for fields in ({}, {"complete": False}):
        with pytest.raises(ValueError, match="A complete v2 retrieval run is required"):
            evaluate_ablation(gold, {"modern": {**run, **fields}})
    run["complete"] = True
    assert evaluate_ablation(gold, {"modern": run})["runs"]["modern"]["recall_at_20"] == 1


def test_page_projection_cannot_supply_exact_location_credit():
    gold = {"queries": [_query("q1", {"page-1": 3}, exact_relevance={"correct-row": 3})]}
    summary = evaluate_ablation(
        gold,
        {"page": _run(q1=["page-1"]), "wrong": _run(q1=["wrong-row"]), "exact": _run(q1=["renamed-row"])},
        alignments={"wrong": {"wrong-row": "page-1"}, "exact": {"renamed-row": "page-1"}},
        exact_alignments={"exact": {"renamed-row": "correct-row"}},
    )

    assert summary["queries_with_actionable_gold"] == 1
    for label, exact_recall in (("page", 0), ("wrong", 0), ("exact", 1)):
        result = summary["runs"][label]
        assert result["recall_at_20"] == result["ndcg_at_5"] == 1
        assert result["exact_recall_at_20"] == result["exact_ndcg_at_5"] == exact_recall
        assert result["actionable_recall_at_20"] == exact_recall
    assert summary["queries_with_exact_gold"] == 1

    page_gold = {"queries": [_query("q1", {"page-1": 3})]}
    legacy = evaluate_ablation(page_gold, {"page": _run(q1=["page-1"])})["runs"]["page"]
    assert legacy["actionable_recall_at_20"] == 1
    assert legacy["exact_recall_at_20"] is None


def test_exact_requirements_apply_to_full_alternatives_and_counters_within_top20():
    gold = {"queries": [
        _query("q1", {"row-a": 2, "page-1": 1},
               required_evidence_groups=[["row-a", "row-b"], ["row-c"]],
               mandatory_counter_evidence=["counter-a", "counter-b"]),
        _query("q2", {"page-2": 3}, exact_relevance={}),
    ]}
    prefix = ["row-a", "counter-a", *(f"other-{rank}" for rank in range(17))]
    counter_prefix = ["counter-a", *(f"other-{rank}" for rank in range(18))]
    runs = {
        "inside": _run(q1=[*prefix, "row-c"], q2=["page-2"]),
        "outside": _run(q1=[*prefix, "counter-b", "row-b", "row-c"], q2=["page-2"]),
        "empty": _run(q1=["row-c", "counter-a", "counter-b"], q2=["page-2"]),
    }
    runs["inside"]["results"][0]["counter_candidates"] = [*counter_prefix, "other-18", "counter-b"]
    runs["outside"]["results"][0]["counter_candidates"] = [*counter_prefix, "counter-b"]
    runs["empty"]["results"][0]["counter_candidates"] = []
    summary = evaluate_ablation(gold, runs)
    assert summary["queries_with_gold"] == 2
    assert summary["queries_with_actionable_gold"] == 1
    assert summary["queries_with_required_evidence_groups"] == 1
    assert summary["queries_with_mandatory_counter_evidence"] == 1
    inside, outside = (summary["runs"][label] for label in ("inside", "outside"))
    assert inside["required_evidence_group_complete_at_20"] == 1
    assert inside["mandatory_counter_evidence_recall_at_20"] == 0.5
    assert inside["mandatory_counter_evidence_complete_at_20"] == 0
    assert outside["required_evidence_group_complete_at_20"] == 0
    assert outside["mandatory_counter_evidence_complete_at_20"] == 1
    assert inside["queries"][1]["actionable_recall_at_20"] is None
    assert summary["runs"]["empty"]["required_evidence_group_complete_at_20"] == 1
    assert summary["runs"]["empty"]["mandatory_counter_evidence_recall_at_20"] == 0


def test_missing_counter_ranking_cannot_inherit_support_or_inflate_aggregate():
    gold = {"queries": [
        _query("q1", {"counter": 3}, mandatory_counter_evidence=["counter"]),
        _query("q2", {"counter": 3}, mandatory_counter_evidence=["counter"]),
    ]}
    run = _run(q1=["counter"], q2=["counter"])
    run["results"][0]["counter_candidates"] = ["counter"]

    result = evaluate_ablation(gold, {"run": run})["runs"]["run"]

    assert result["recall_at_20"] == 1
    assert result["counter_queries_with_explicit_ranking"] == 1
    assert result["mandatory_counter_evidence_recall_at_20"] is None
    assert result["mandatory_counter_evidence_complete_at_20"] is None
    assert result["mandatory_counter_unassessed_at_20"] is None
    assert result["queries"][0]["mandatory_counter_evidence_complete_at_20"] is True
    assert result["queries"][1]["mandatory_counter_evidence_complete_at_20"] is None


def test_retrieved_mandatory_counter_requires_its_own_assessment_record():
    gold = {"queries": [
        _query(key, {"counter": 3}, mandatory_counter_evidence=["counter"])
        for key in ("assessed", "untouched", "empty", "skipped", "degraded")
    ]}
    cases = (
        ("assessed", ["renamed-counter"], "complete", ["renamed-counter"]),
        ("untouched", ["counter"], "complete", []),
        ("empty", [], "complete", []),
        ("skipped", [], "not_run", []),
        ("degraded", ["counter"], "degraded", []),
    )
    run = {
        "results": [{"query_id": key, "candidates": ["counter"], "counter_candidates": ranked}
                    for key, ranked, _, _ in cases],
        "counter_audit": {key: {"counter_search_status": status, "assessed_counter_ids": assessed}
                          for key, _, status, assessed in cases},
    }

    result = evaluate_ablation(
        gold, {"run": run}, exact_alignments={"run": {"renamed-counter": "counter"}},
    )["runs"]["run"]
    assert result["mandatory_counter_search_status_counts"] == {"complete": 3, "not_run": 1, "degraded": 1}
    assert result["mandatory_counter_evidence_recall_at_20"] == 3 / 5
    assert result["mandatory_counter_unassessed_at_20"] == 2
    assert result["mandatory_counter_assessment_coverage_of_retrieved_at_20"] == 1 / 3

    run["counter_audit"]["untouched"]["assessed_counter_ids"] = ["absent"]
    with pytest.raises(ValueError, match="must come from the counter ranking"):
        evaluate_ablation(gold, {"run": run})
