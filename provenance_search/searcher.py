import re

import numpy as np
from rank_bm25 import BM25Okapi

from .models import Evidence, SearchResult
from .planner import QueryPlanner


def _tokens(text: str) -> list[str]:
    return re.findall(r"[a-z0-9_]+|[\u4e00-\u9fff]", text.lower())


class EvidenceSearcher:
    """Hybrid dense/sparse search with a JSON-ready provenance response."""

    def __init__(self, embedder, *, dense_weight: float = 0.65, planner: QueryPlanner | None = None,
                 fusion: str = "weighted", reranker=None):
        if not 0 <= dense_weight <= 1:
            raise ValueError("dense_weight must be between 0 and 1")
        self.embedder = embedder
        self.dense_weight = dense_weight
        self.planner = planner or QueryPlanner()
        if fusion not in {"weighted", "rrf"}:
            raise ValueError("fusion must be weighted or rrf")
        self.fusion = fusion
        self.reranker = reranker
        self.evidence: list[Evidence] = []
        self._vectors: np.ndarray | None = None
        self._bm25: BM25Okapi | None = None

    def add(self, evidence: list[Evidence]) -> None:
        self.evidence.extend(evidence)
        corpus = [_tokens(item.content) for item in self.evidence]
        self._bm25 = BM25Okapi(corpus) if corpus else None
        if corpus:
            vectors = np.asarray(self.embedder.embed_documents([item.content for item in self.evidence]), dtype=float)
            norms = np.linalg.norm(vectors, axis=1, keepdims=True)
            self._vectors = vectors / np.maximum(norms, 1e-12)

    def search(self, query: str, top_k: int = 5, *, terms: list[str] | None = None,
               candidate_k: int = 20) -> dict:
        if not query.strip():
            raise ValueError("query must not be empty")
        if top_k < 1:
            raise ValueError("top_k must be positive")
        if candidate_k < top_k:
            raise ValueError("candidate_k must be at least top_k")
        if not self.evidence:
            return {"query": query, "supporting": []}

        planned_queries = self.planner.plan(query)
        dense = np.zeros(len(self.evidence))
        sparse = np.zeros(len(self.evidence))
        for planned in planned_queries:
            query_vector = np.asarray(self.embedder.embed_query(planned), dtype=float)
            query_vector /= max(np.linalg.norm(query_vector), 1e-12)
            dense = np.maximum(dense, (self._vectors @ query_vector + 1) / 2)
            assert self._bm25 is not None
            raw_sparse = np.asarray(self._bm25.get_scores(_tokens(planned)), dtype=float)
            max_sparse = float(raw_sparse.max()) if raw_sparse.size else 0.0
            if max_sparse > 0:
                sparse = np.maximum(sparse, raw_sparse / max_sparse)
        if terms:
            raw_sparse = np.asarray(self._bm25.get_scores(_tokens(" ".join(terms))), dtype=float)
            max_sparse = float(raw_sparse.max()) if raw_sparse.size else 0.0
            if max_sparse > 0:
                sparse = np.maximum(sparse, raw_sparse / max_sparse)
        if self.fusion == "rrf":
            scores = np.zeros(len(self.evidence))
            for values in (dense, sparse):
                if not np.any(values):
                    continue
                for rank, index in enumerate(np.argsort(-values), 1):
                    if values[index] > 0:
                        scores[index] += 1 / (60 + rank)
        else:
            scores = self.dense_weight * dense + (1 - self.dense_weight) * sparse
        order = list(np.argsort(-scores)[: min(candidate_k, len(self.evidence))])
        if self.reranker is not None:
            reranked = self.reranker.rerank(query, [self.evidence[index].content for index in order])
            if sorted(reranked) != list(range(len(order))):
                raise ValueError("reranker must return each candidate index exactly once")
            order = [order[index] for index in reranked]
        order = order[: min(top_k, len(order))]
        results = [
            SearchResult(self.evidence[index], float(scores[index]), float(dense[index]), float(sparse[index]), rank + 1)
            for rank, index in enumerate(order)
        ]
        return {"query": query, "planned_queries": planned_queries, "supporting": [item.to_dict() for item in results]}


class QwenEmbedder:
    """Qwen-compatible embedding API adapter; no local model download is used."""

    def __init__(self, *, api_key: str, base_url: str, model: str = "text-embedding-v4"):
        from openai import OpenAI

        self.client = OpenAI(api_key=api_key, base_url=base_url)
        self.model = model

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        vectors = []
        for start in range(0, len(texts), 10):
            response = self.client.embeddings.create(model=self.model, input=texts[start:start + 10])
            vectors.extend(item.embedding for item in sorted(response.data, key=lambda item: item.index))
        return vectors

    def embed_query(self, text: str) -> list[float]:
        return self.embed_documents([text])[0]
