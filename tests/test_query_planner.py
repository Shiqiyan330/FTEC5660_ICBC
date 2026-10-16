from provenance_search.planner import QueryPlanner


def test_query_planner_adds_type_specific_hint_without_llm() -> None:
    planner = QueryPlanner()
    assert planner.plan("claim", query_type="supporting") != planner.plan("claim", query_type="refuting")
    assert planner.plan("claim", query_type="gap")[-1].startswith("缺失")
