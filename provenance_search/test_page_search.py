from types import SimpleNamespace

import pytest

from provenance_search.hybrid import LayoutEvidenceSearcher
from provenance_search.layout import load_layout_file
from provenance_search.models import Evidence


@pytest.mark.parametrize(("source", "expected"), [
    ("audit.XLSX", "row"),
    ("audit.xls", "row"),
    ("audit.csv", "pdf"),
])
def test_visual_fusion_can_preserve_the_text_rank_of_a_workbook_row(source, expected):
    class Dense:
        def embed_documents(self, texts):
            return [[0.0, 1.0], [1.0, 0.0]]

        def embed_query(self, query):
            return [1.0, 0.0]

    pdf = Evidence("pdf", "facility", "annual.pdf", "pdf", {
        "document_id": "annual", "page": 1, "layout_type": "text_block",
    })
    row = Evidence("row", "liquidity maturity facility", source, "table", {"sheet": "Debt", "row": 2})
    searcher = LayoutEvidenceSearcher(embedder=Dense(), pdf_page_bm25=True, preserve_workbook_ranks=True)
    searcher.add([pdf, row])
    query = "liquidity maturity facility"
    baseline, = searcher.search(query, top_k=1)["supporting"]
    assert baseline["evidence_id"] == "row"

    scores = {("annual", 1): 2.0}
    searcher.visual = SimpleNamespace(pages=scores, scores=lambda _: scores)
    guarded, = searcher.search(query, top_k=1)["supporting"]
    assert guarded["evidence_id"] == expected
    if expected == "row":
        assert guarded == baseline

    searcher.preserve_workbook_ranks = False
    unguarded, = searcher.search(query, top_k=1)["supporting"]
    assert unguarded["evidence_id"] == "pdf"
    assert unguarded["location"]["retrieval"]["channel_ranks"]["visual"] == 1


def test_pdf_page_context_orders_original_blocks_and_preserves_non_pdf_quota():
    source = "annual.pdf"
    first = Evidence("first", "liquidity", source, "pdf", {
        "page": 1, "document_id": "annual", "layout_type": "text_block", "bbox": [10, 20, 30, 40],
    })
    context = Evidence("context", "maturity facility", source, "pdf", {
        "page": 1, "document_id": "annual", "layout_type": "text_block", "bbox": [40, 50, 60, 70],
    })
    other = Evidence("other", "facility facility", source, "pdf", {
        "page": 2, "document_id": "annual", "layout_type": "text_block", "bbox": [10, 20, 30, 40],
    })
    row = Evidence("row", "liquidity maturity facility", "audit.xlsx", "table", {
        "sheet": "Debt", "row": 2,
    })
    searcher = LayoutEvidenceSearcher(pdf_page_bm25=True)
    searcher.add([first, context, other])
    searcher.add([row])

    candidates = searcher.search("liquidity maturity facility", top_k=3)["supporting"]
    assert {candidate["evidence_id"] for candidate in candidates} == {"context", "other", "row"}
    assert next(item for item in candidates if item["location"].get("page") == 1)["location"]["retrieval"][
        "channel_ranks"
    ]["bm25"] == 1
    selected = next(item for item in candidates if item["evidence_id"] == "context")
    assert selected["content"] == context.content
    assert selected["location"]["bbox"] == context.location["bbox"]

    backfilled = searcher.search("liquidity maturity facility", top_k=4)["supporting"]
    assert {candidate["evidence_id"] for candidate in backfilled} == {"first", "context", "other", "row"}


def test_pdf_page_bm25_keeps_table_rows_and_inherited_headings_as_fallbacks():
    source = "annual.pdf"
    native = Evidence("native", "Liquidity by facility", source, "pdf", {
        "page": 1, "layout_type": "text_block", "bbox": [10, 20, 30, 40],
    })
    table_only = Evidence("table-only", "Liquidity facility; 2024 10", source, "pdf", {
        "page": 2, "layout_type": "table_row", "bbox": [10, 20, 30, 40],
    })
    carried_heading = Evidence("carried-heading", "Total 10 18", source, "pdf", {
        "page": 3, "layout_type": "text_block", "heading": "Liquidity by facility", "bbox": [40, 50, 60, 70],
    })
    searcher = LayoutEvidenceSearcher(pdf_page_bm25=True)
    searcher.add([table_only, carried_heading, native])

    candidates = searcher.search("liquidity facility", top_k=3)["supporting"]
    assert candidates[0]["evidence_id"] == "native"
    assert {item["evidence_id"] for item in candidates[1:]} == {"table-only", "carried-heading"}
    assert candidates[0]["location"]["retrieval"]["channel_ranks"]["bm25"] == 1
    assert all(item["location"]["retrieval"]["channel_ranks"]["bm25"] > 1 for item in candidates[1:])


def test_pdf_table_rows_follow_a_printed_numbered_bookmark_on_the_same_page():
    pymupdf = pytest.importorskip("pymupdf")
    with pymupdf.open() as document:
        first = document.new_page()
        first.insert_text((50, 110), "29. Debt securities issued", fontsize=16)
        first.insert_text((50, 150), "Amounts at nominal value and proceeds", fontsize=10)
        page = document.new_page()
        page.insert_text((50, 245), "30. Share capital", fontsize=16)
        page.insert_text((50, 410), "31. Unbookmarked numbered text", fontsize=16)
        for y, label in ((125, "Bonds issued"), (305, "Capital injection"), (470, "Ending share capital")):
            for x, text in ((50, label), (415, "12,000"), (515, "2,500")):
                page.insert_text((x, y), text, fontsize=10)
            for x in (425, 525):
                page.insert_text((x, y - 40), "2024" if x == 425 else "2023", fontsize=10)
        document.set_toc([[1, "29. Debt securities issued", 1], [1, "30. Share capital", 2]])
        data = document.tobytes()

    rows = [item for item in load_layout_file("annual.pdf", approved_bytes=data)
            if item.location["layout_type"] == "table_row"]
    assert [row.location["heading"] for row in rows] == [
        "29. Debt securities issued", "30. Share capital", "30. Share capital",
    ]
    assert rows[1].content.startswith("30. Share capital\nCapital injection;")
    assert [cell["value"] for cell in rows[1].location["cells"]] == ["12,000", "2,500"]
