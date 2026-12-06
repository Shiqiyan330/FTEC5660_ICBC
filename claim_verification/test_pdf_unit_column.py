"""Pin unit disclosure to its native table column during PDF replay."""

from decimal import Decimal
from hashlib import sha256

import pytest

from claim_verification.financial_tools import FinancialToolError, PdfTextAnchor, PdfValueRef
from claim_verification.pdf_values import read_pdf_value


SCOPE = "CONSOLIDATED STATEMENT OF PROFIT OR LOSS"


def _make_source(unit_headers, selected, *, currency="HKD", scale=1_000_000, selected_text=None):
    pymupdf = pytest.importorskip("pymupdf")
    with pymupdf.open() as document:
        page = document.new_page()
        page.insert_text((55, 45), SCOPE, fontsize=14)
        page.insert_text((55, 150), "Revenue", fontsize=10)
        for x, year, value in ((300, "2024", "1,250"), (390, "2023", "1,100")):
            for y, text in ((107, year), (150, value)):
                width = pymupdf.get_text_length(text, fontsize=10)
                page.insert_text((x - width, y), text, fontsize=10)
        for x, y, text in unit_headers:
            width = pymupdf.get_text_length(text, fontsize=10)
            page.insert_text((x - width, y), text, fontsize=10)
        words = page.get_text("words", sort=True)
        payload = document.tobytes()

    def word_anchor(text):
        word, = (word for word in words if word[4] == text)
        return PdfTextAnchor(text=text, bbox=word[:4])

    def span_anchor(span_words):
        return PdfTextAnchor(text=" ".join(word[4] for word in span_words), bbox=(
            min(word[0] for word in span_words), min(word[1] for word in span_words),
            max(word[2] for word in span_words), max(word[3] for word in span_words),
        ))

    unit_x, unit_y, text = unit_headers[selected]
    text = selected_text or text
    unit = span_anchor([word for word in words if word[4] in text.split()
                        and unit_y - 11 < word[1] < unit_y
                        and unit_x - 60 < word[0] and word[2] < unit_x + 0.01])
    return payload, PdfValueRef(
        case_id="synthetic", document_id="annual.pdf", document_sha256=sha256(payload).hexdigest(),
        evidence_id="annual-p1-r1", page=1, coordinate_system="pymupdf_unrotated_points_top_left",
        bbox=word_anchor("1,250").bbox, raw_value="1,250", row_label=word_anchor("Revenue"),
        period_header=word_anchor("2024"), unit_header=unit, scope_header=span_anchor(
            [word for word in words if word[4] in SCOPE.split()]
        ),
        entity="Example Holdings", period="FY2024", reporting_basis="consolidated",
        statement_version="as_reported", metric="Revenue", unit="currency", currency=currency, scale=scale,
    )


def test_replay_rejects_the_other_years_currency_header():
    raw, ref = _make_source([(300, 125, "HK$M"), (390, 125, "US$M")], selected=1, currency="USD")
    with pytest.raises(FinancialToolError, match="pdf_unit_column_mismatch"):
        read_pdf_value(ref, raw)


@pytest.mark.parametrize(("unit_headers", "selected"), [
    ([(300, 125, "HK$M"), (390, 125, "US$M")], 0),
    ([(300, 125, "HK$ M"), (390, 125, "US$ million")], 0),
    ([(85, 125, "HK$M")], 0),
    ([(359, 86, "HK$M")], 0),
])
def test_replay_accepts_own_column_or_shared_currency_header(unit_headers, selected):
    raw, ref = _make_source(unit_headers, selected=selected)
    assert read_pdf_value(ref, raw) == Decimal(1250)


def test_replay_rejects_ambiguous_units_for_the_same_column():
    raw, ref = _make_source([(300, 88, "HK$M"), (300, 125, "US$M")], selected=0)
    with pytest.raises(FinancialToolError, match="pdf_unit_column_ambiguous"):
        read_pdf_value(ref, raw)


def test_replay_rejects_shared_unit_when_column_declares_its_own():
    raw, ref = _make_source([(85, 125, "HK$M"), (300, 125, "US$M")], selected=0)
    with pytest.raises(FinancialToolError, match="pdf_unit_column_ambiguous"):
        read_pdf_value(ref, raw)


def test_replay_rejects_just_the_currency_prefix_of_a_split_unit():
    raw, ref = _make_source([(300, 125, "HK$ M")], selected=0, selected_text="HK$", scale=1)
    with pytest.raises(FinancialToolError, match="pdf_unit_column_ambiguous"):
        read_pdf_value(ref, raw)


def test_replay_rejects_a_distant_caption_as_a_shared_table_unit():
    raw, ref = _make_source([(85, 15, "HK$M")], selected=0)
    with pytest.raises(FinancialToolError, match="pdf_unit_column_mismatch"):
        read_pdf_value(ref, raw)


def test_replay_rejects_incompatible_value_unit():
    raw, ref = _make_source([(300, 125, "HK$M")], selected=0)
    with pytest.raises(FinancialToolError, match="pdf_unit_mismatch"):
        read_pdf_value(ref.model_copy(update={"unit": "percentage"}), raw)
