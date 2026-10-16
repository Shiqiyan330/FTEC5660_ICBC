from typing import Any


class RetrieverAdapter:
    """Adapt the existing EvidenceSearcher to verification-specific tools."""

    def __init__(self, searcher):
        self.searcher = searcher

    def search(self, query: str, *, query_type: str, top_k: int = 20) -> list[dict[str, Any]]:
        try:
            result = self.searcher.search(query, top_k=top_k, query_type=query_type)
        except TypeError as exc:
            if "query_type" not in str(exc):
                raise
            result = self.searcher.search(query, top_k=top_k)
        items = result.get(query_type)
        if items is None:
            items = result.get("supporting", [])
        return [
            {**item, "query_type": query_type}
            for item in items
        ]

    def search_bundle(self, query: str, *, top_k: int = 20) -> dict[str, list[dict[str, Any]]]:
        return {
            query_type: self.search(query, query_type=query_type, top_k=top_k)
            for query_type in ("supporting", "refuting", "gap")
        }
