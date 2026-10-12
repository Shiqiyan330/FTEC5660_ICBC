import numpy as np
import pytest

from provenance_search.loaders import load_file
from provenance_search.models import Evidence
from provenance_search.searcher import EvidenceSearcher


class FakeEmbedder:
    def embed_documents(self, texts):
        return [self._vector(text) for text in texts]

    def embed_query(self, text):
        return self._vector(text)

    def _vector(self, text):
        words = text.lower().split()
        return [float("financial" in words), float("debt" in words), float("rating" in words), 1.0]


def test_hybrid_search_returns_html_friendly_evidence():
    searcher = EvidenceSearcher(FakeEmbedder())
    searcher.add(
        [
            Evidence("a", "financial debt ratio is 42%", "balance.csv", "table", {"row": 2}),
            Evidence("b", "external rating is stable", "rating.txt", "txt", {"paragraph": 1}),
        ]
    )
    result = searcher.search("financial debt ratio", top_k=1)
    assert result["supporting"][0]["evidence_id"] == "a"
    assert result["supporting"][0]["location"] == {"row": 2}
    assert result["supporting"][0]["rank"] == 1


def test_search_boundaries():
    searcher = EvidenceSearcher(FakeEmbedder())
    with pytest.raises(ValueError):
        searcher.search("", 1)
    with pytest.raises(ValueError):
        searcher.search("debt", 0)
    assert searcher.search("debt")["supporting"] == []


def test_invalid_dense_weight():
    with pytest.raises(ValueError):
        EvidenceSearcher(FakeEmbedder(), dense_weight=1.1)


def test_remote_excel_ids_are_unique():
    loaded = load_file("data/0303_financials.xlsx")
    assert len({item.evidence_id for item in loaded}) == len(loaded)
    assert {item.location["sheet"] for item in loaded} == {"Income Statement", "Balance Sheet", "Cash Flow"}
    assert all(item.location["cell"] for item in loaded)
    assert any("Total Revenue" in item.content and "FY2026" in item.content for item in loaded)


def test_rrf_and_terms_keep_evidence_locations():
    searcher = EvidenceSearcher(FakeEmbedder(), fusion="rrf")
    searcher.add([
        Evidence("a", "financial revenue 2026", "x.xlsx", "table", {"cell": "B2"}),
        Evidence("b", "rating stable", "y.txt", "txt", {"paragraph": 1}),
    ])
    result = searcher.search("financial", terms=["revenue", "2026"], top_k=1)
    assert result["supporting"][0]["evidence_id"] == "a"
    assert result["supporting"][0]["location"] == {"cell": "B2"}


def test_verifier_does_not_promote_unverified_candidates():
    from provenance_search.verifier import EvidenceVerifier

    class FakeLLM:
        def bind(self, **_kwargs):
            return self

        def invoke(self, _prompt):
            return '{"status":"needs_review","evidence_ids":["a"],"reason":"period differs"}'

    result = EvidenceVerifier(FakeLLM()).verify(
        {"content": "Revenue FY2026"}, [{"evidence_id": "a", "content": "Revenue FY2025"}],
    )
    assert result["status"] == "needs_review"
    assert result["supporting"] == []


def test_reranker_uses_provider_indices(monkeypatch):
    from provenance_search.reranker import QwenReranker

    class Response:
        def raise_for_status(self):
            pass

        def json(self):
            return {"results": [{"index": 1}, {"index": 0}]}

    def post(_url, *, headers, json, timeout):
        assert json["documents"] == ["first", "second"]
        assert "Bearer " in headers["Authorization"]
        return Response()

    monkeypatch.setattr("provenance_search.reranker.httpx.post", post)
    assert QwenReranker(api_key="test", url="https://example.test/reranks").rerank(
        "revenue", ["first", "second"]
    ) == [1, 0]


def test_numeric_verification_requires_value_or_reproducible_calculation():
    from provenance_search.verifier import EvidenceVerifier

    class FakeLLM:
        def __init__(self, payload):
            self.payload = payload

        def bind(self, **_kwargs):
            return self

        def invoke(self, _messages):
            return self.payload

    candidate = [{"evidence_id": "a", "content": "Current assets 189; current liabilities 100"}]
    claim = {"content": "Current ratio 1.89", "claim": {"value": 1.89}}
    valid = '{"status":"supported","evidence_ids":["a"],"reason":"ratio","calculation":{"left":189,"operator":"/","right":100}}'
    invalid = '{"status":"supported","evidence_ids":["a"],"reason":"ratio","calculation":{"left":190,"operator":"/","right":100}}'
    assert EvidenceVerifier(FakeLLM(valid)).verify(claim, candidate)["status"] == "supported"
    assert EvidenceVerifier(FakeLLM(invalid)).verify(claim, candidate)["status"] == "needs_review"
    million = {"content": "Inventory US$402.9 million", "claim": {"value": 402.9, "unit": "US$ million"}}
    inventory = [{"evidence_id": "a", "content": "Inventory FY2026: 402900000"}]
    direct = '{"status":"supported","evidence_ids":["a"],"reason":"same amount"}'
    assert EvidenceVerifier(FakeLLM(direct)).verify(million, inventory)["status"] == "supported"


def test_remote_report_paragraphs():
    loaded = load_file("data/Simulation3031_Credit_Assessment.docx")
    assert any(item.content.startswith("Inventory rose") for item in loaded)
    assert all(item.location["paragraph"] > 0 for item in loaded)
