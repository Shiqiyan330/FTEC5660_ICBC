from provenance_search.hybrid import LayoutEvidenceSearcher
from provenance_search.models import Evidence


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
