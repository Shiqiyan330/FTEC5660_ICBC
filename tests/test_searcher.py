import numpy as np
import pytest

from provenance_search.loaders import load_directory, load_file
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


def test_loaders_reject_unknown_format():
    with pytest.raises(ValueError):
        load_file("README.md")
    loaded = load_directory("data/demo")
    assert any(item.source_type == "table" for item in loaded)
    assert any(item.source_type == "txt" for item in loaded)
    assert any(item.source_file == "financials.xlsx" and "18000000" in item.content for item in loaded)


def test_remote_excel_ids_are_unique():
    loaded = load_file("data/0303_financials.xlsx")
    assert len({item.evidence_id for item in loaded}) == len(loaded)
    assert {item.location["sheet"] for item in loaded} == {"Income Statement", "Balance Sheet", "Cash Flow"}


def test_remote_report_paragraphs():
    loaded = load_file("data/Simulation3031_Credit_Assessment.docx")
    assert any(item.content.startswith("Inventory rose") for item in loaded)
    assert all(item.location["paragraph"] > 0 for item in loaded)
