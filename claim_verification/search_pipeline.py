from typing import Any

from .models import VerificationRequest
from .retriever import RetrieverAdapter


class QuestionSearchPipeline:
    """Run support, refutation and gap searches for every supplied question."""

    def __init__(self, retriever: RetrieverAdapter, *, top_k: int = 20):
        self.retriever = retriever
        self.top_k = top_k

    def invoke(self, request: VerificationRequest) -> dict[str, Any]:
        questions = request.review_questions
        results = []
        for question in questions:
            query = question.text
            searches = {
                query_type: self.retriever.search(query, query_type=query_type, top_k=self.top_k)
                for query_type in ("supporting", "refuting", "gap")
            }
            candidates = self._merge(searches)
            results.append({
                "question_id": question.question_id,
                "question": query,
                "searches": searches,
                "candidates": candidates,
                "top5": candidates[:5],
            })
        return {"questions": results, "candidate_count": sum(len(item["candidates"]) for item in results)}

    @staticmethod
    def _merge(searches: dict[str, list[dict[str, Any]]]) -> list[dict[str, Any]]:
        merged: dict[str, dict[str, Any]] = {}
        for query_type, items in searches.items():
            for item in items:
                evidence_id = item["evidence_id"]
                existing = merged.setdefault(evidence_id, {**item, "query_types": []})
                if query_type not in existing["query_types"]:
                    existing["query_types"].append(query_type)
                existing["score"] = max(existing.get("score", 0), item.get("score", 0))
        return sorted(merged.values(), key=lambda item: item.get("score", 0), reverse=True)
