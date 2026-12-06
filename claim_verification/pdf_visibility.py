"""Locate PDF text that the page's rendering instructions do not paint."""


def unpainted_pdf_text_boxes(page):
    from pymupdf import Rect

    return tuple(
        Rect(span["bbox"])
        for span in page.get_texttrace()
        if span["type"] == 3 or span["opacity"] == 0
    )
