from claim_verification.retriever import RetrieverAdapter


class TypedSearcher:
    def search(self, query: str, top_k: int = 20):
        return {
            "supporting": [{"evidence_id": "support"}],
            "refuting": [{"evidence_id": "refute"}],
            "gap": [{"evidence_id": "gap"}],
        }


class QueryTypeSearcher:
    def __init__(self):
        self.query_types = []

    def search(self, query: str, top_k: int = 20, *, query_type: str = "supporting"):
        self.query_types.append(query_type)
        return {"supporting": [{"evidence_id": query_type}]}


def test_retriever_adapter_preserves_search_type() -> None:
    adapter = RetrieverAdapter(TypedSearcher())

    assert adapter.search("claim", query_type="supporting")[0]["evidence_id"] == "support"
    assert adapter.search("claim", query_type="refuting")[0]["evidence_id"] == "refute"
    assert adapter.search("claim", query_type="gap")[0]["evidence_id"] == "gap"


def test_retriever_adapter_passes_search_type_to_capable_searcher() -> None:
    searcher = QueryTypeSearcher()
    adapter = RetrieverAdapter(searcher)

    adapter.search("claim", query_type="refuting")
    assert searcher.query_types == ["refuting"]
