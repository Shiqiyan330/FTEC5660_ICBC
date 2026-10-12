"""Optional API reranker for a small retrieved candidate set."""

import httpx


class QwenReranker:
    def __init__(self, *, api_key: str, url: str, model: str = "qwen3-rerank"):
        self.api_key = api_key
        self.url = url
        self.model = model

    def rerank(self, query: str, documents: list[str]) -> list[int]:
        response = httpx.post(
            self.url,
            headers={"Authorization": f"Bearer {self.api_key}"},
            json={"model": self.model, "query": query, "documents": documents, "top_n": len(documents)},
            timeout=60,
        )
        response.raise_for_status()
        ranked = [int(item["index"]) for item in response.json()["results"]]
        return ranked + [index for index in range(len(documents)) if index not in ranked]
