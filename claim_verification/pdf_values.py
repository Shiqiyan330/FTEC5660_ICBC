"""Replay a manually approved direct disclosure against a PDF text layer."""

import re
from decimal import Decimal
from hashlib import sha256
from math import isfinite
from unicodedata import normalize

from .financial_tools import FinancialToolError, PdfValueRef
from .pdf_visibility import unpainted_pdf_text_boxes


_EPSILON = 0.001
_MINOR_COLUMN_SHIFT = 13
_SIGN_GAP = 4
_NUMBER = r"(?:[0-9]{1,3}(?:,[0-9]{3})+|[0-9]+)(?:\.[0-9]+)?"
_MONEY = re.compile(rf"(?:[-−+]?{_NUMBER}|\({_NUMBER}\))")
_YEAR = re.compile(r"(?:fy\s*)?((?:19|20)[0-9]{2})年?")
_CURRENCY_NAMES = {
    "HKD": ("hk$", "hkd", "港元", "港幣"),
    "USD": ("us$", "usd", "美元", "美金"),
    "CNY": ("rmb", "cny", "人民幣"),
    "EUR": ("eur", "€", "歐元"),
    "GBP": ("gbp", "£", "英鎊"),
}
_SCALE_NAMES = {
    "": 1, "k": 1000, "'000": 1000, "thousand": 1000, "thousands": 1000, "千": 1000, "千元": 1000,
    "m": 1000000, "mn": 1000000, "million": 1000000, "millions": 1000000, "百萬": 1000000, "百萬元": 1000000,
    "b": 1000000000, "bn": 1000000000, "billion": 1000000000, "billions": 1000000000, "十億": 1000000000,
    "萬": 10000, "萬元": 10000, "億": 100000000, "億元": 100000000,
}
_SCOPE_LABELS = {
    "consolidated": {"consolidated", "group", "綜合", "合併", "集團"},
    "standalone": {"standalone", "separate", "company", "the company", "本公司", "公司", "單獨"},
}
_STATEMENTS = (
    r"(?:statement of (?:profit or loss(?: and other comprehensive income)?|financial position|cash flows|"
    r"changes in equity|comprehensive income)|income statement|balance sheet)"
)
_SCOPE_CAPTIONS = {
    "consolidated": re.compile(
        rf"(?:consolidated|group) {_STATEMENTS}|(?:綜合|合併|集團)(?:損益表|財務狀況表|資產負債表|現金流量表|權益變動表|全面收益表)"
    ),
    "standalone": re.compile(
        rf"(?:company|separate|standalone) {_STATEMENTS}|(?:本公司|公司|單獨)(?:損益表|財務狀況表|資產負債表|現金流量表|權益變動表|全面收益表)"
    ),
}


def _normalized(text):
    return " ".join(normalize("NFKC", text).casefold().split())


def _within(inner, outer):
    return (outer[0] - _EPSILON <= inner[0] < inner[2] <= outer[2] + _EPSILON
            and outer[1] - _EPSILON <= inner[1] < inner[3] <= outer[3] + _EPSILON)


def _same_word_bbox(word, expected):
    return all(abs(actual - target) <= _EPSILON for actual, target in zip(word[:4], expected, strict=True))


def _text_anchor(words, anchor, ref):
    bounds = anchor.bbox
    visible = []
    for x0, y0, x1, y1, text, *_ in words:
        word_box = (x0, y0, x1, y1)
        if _within(word_box, bounds):
            visible.append(text)
        elif (min(x1, bounds[2]) - max(x0, bounds[0]) > _EPSILON
              and min(y1, bounds[3]) - max(y0, bounds[1]) > (y1 - y0) / 2):
            raise FinancialToolError("pdf_anchor_partial_word", ref)
    if not visible or " ".join(" ".join(visible).split()) != " ".join(anchor.text.split()):
        raise FinancialToolError("pdf_anchor_text_mismatch", ref)


def _column_distance(value, header):
    return min(abs(value[2] - header[2]),
               abs((value[0] + value[2] - header[0] - header[2]) / 2))


def _same_row(first, second):
    overlap = min(first[3], second[3]) - max(first[1], second[1])
    return overlap > min(first[3] - first[1], second[3] - second[1]) / 2


def _monetary_unit(text):
    text = _normalized(text).removeprefix("in ").replace("’", "'").replace(" ", "")
    for currency, names in _CURRENCY_NAMES.items():
        for name in names:
            if text.startswith(name) and (scale := _SCALE_NAMES.get(text[len(name):])) is not None:
                return currency, scale
    return None


def _check_unit_column(ref, words, own_unit):
    unit, period, value, row = ref.unit_header.bbox, ref.period_header.bbox, ref.bbox, ref.row_label.bbox
    siblings = [word[:4] for word in words if not _within(word[:4], period)
                and _same_row(word[:4], period) and word[0] > row[2]
                and _YEAR.fullmatch(_normalized(word[4]))]
    distance = _column_distance(unit, period)
    header_band = 3 * (period[3] - period[1])
    nearby = abs(unit[1] - period[1]) <= header_band
    column_unit = (nearby and distance <= _MINOR_COLUMN_SHIFT
                   and _column_distance(unit, value) <= _MINOR_COLUMN_SHIFT
                   and all(_column_distance(unit, other) > distance + _EPSILON for other in siblings))
    # Shared units may sit by the row labels or centered above the period headings.
    columns = [period, *siblings]
    center = (min(box[0] for box in columns) + max(box[2] for box in columns)) / 2
    shared_unit = (nearby and all(_column_distance(unit, box) > _MINOR_COLUMN_SHIFT for box in columns)
                   and ((unit[0] >= row[0] - _MINOR_COLUMN_SHIFT and unit[2] <= row[2] + _MINOR_COLUMN_SHIFT)
                        or (siblings and unit[3] <= period[1] + _EPSILON
                            and abs((unit[0] + unit[2]) / 2 - center) <= _MINOR_COLUMN_SHIFT)))
    if not (column_unit or shared_unit):
        raise FinancialToolError("pdf_unit_column_mismatch", ref)

    first_y = period[1] - header_band
    last_y = min(value[1] + _EPSILON, period[3] + header_band)
    header_words = [word for word in words if first_y <= word[1] and word[3] <= last_y]
    for word in header_words:
        other_unit = _monetary_unit(word[4])
        if other_unit is None:
            continue
        box = word[:4]
        # PyMuPDF may separate a currency name from its adjacent scale.
        if other_unit[1] == 1:
            for follower in header_words:
                if 0 <= follower[0] - box[2] <= _SIGN_GAP and _same_row(follower[:4], box):
                    compound = _monetary_unit(f"{word[4]} {follower[4]}")
                    if compound is not None:
                        other_unit = compound
                        box = (box[0], box[1], follower[2], box[3])
                        break
        if _within(word[:4], unit):
            if other_unit != own_unit and not _within(box, unit):
                raise FinancialToolError("pdf_unit_column_ambiguous", ref)
            continue
        if (other_unit != own_unit and _column_distance(box, period) <= _MINOR_COLUMN_SHIFT
                and _column_distance(box, value) <= _MINOR_COLUMN_SHIFT):
            raise FinancialToolError("pdf_unit_column_ambiguous", ref)


def _adjacent_sign(value, words):
    signs = {"-", "−", "–", "—", "+"}
    for x0, y0, x1, y1, text, *_ in words:
        if not _same_row(value, (x0, y0, x1, y1)):
            continue
        symbol = normalize("NFKC", text)
        if ((symbol in signs or symbol == "(") and -1 <= value[0] - x1 <= _SIGN_GAP
                or (symbol in signs or symbol == ")") and -1 <= x0 - value[2] <= _SIGN_GAP):
            return True
    return False


def _check_context(ref, words):
    value, row = ref.bbox, ref.row_label.bbox
    headers = (ref.period_header, ref.unit_header, ref.scope_header)
    period = ref.period_header.bbox
    period_distance = _column_distance(value, period)
    if (row[2] >= value[0]
            or not _same_row(row, value)
            or period_distance > _MINOR_COLUMN_SHIFT
            or any(anchor.bbox[3] > value[1] + _EPSILON for anchor in headers)):
        raise FinancialToolError("pdf_anchor_geometry_mismatch", ref)
    if any(not _within(word[:4], period)
           and period[1] <= (word[1] + word[3]) / 2 <= period[3]
           and _YEAR.fullmatch(_normalized(word[4]))
           and _column_distance(value, word[:4]) <= period_distance + _EPSILON for word in words):
        raise FinancialToolError("pdf_period_column_ambiguous", ref)

    declared_year = _YEAR.fullmatch(_normalized(ref.period))
    observed_year = _YEAR.fullmatch(_normalized(ref.period_header.text))
    if not declared_year or not observed_year or declared_year[1] != observed_year[1]:
        raise FinancialToolError("pdf_period_mismatch", ref)

    basis = _normalized(ref.reporting_basis)
    scope = _normalized(ref.scope_header.text)
    category = next((key for key, labels in _SCOPE_LABELS.items() if basis in labels), None)
    if category is None or not (_SCOPE_CAPTIONS[category].fullmatch(scope) or (
        scope in _SCOPE_LABELS[category] and _column_distance(value, ref.scope_header.bbox) <= _MINOR_COLUMN_SHIFT
    )):
        raise FinancialToolError("pdf_scope_mismatch", ref)

    units = _monetary_unit(ref.unit_header.text)
    if (units != (ref.currency, ref.scale)
            or _normalized(ref.unit) not in {"currency", "amount", "money", ref.currency.casefold()}):
        raise FinancialToolError("pdf_unit_mismatch", ref)
    _check_unit_column(ref, words, units)


def read_pdf_value(ref: PdfValueRef, approved_bytes: bytes) -> Decimal:
    """Validate a source value and its approved row and column context without OCR."""
    if not isinstance(approved_bytes, bytes) or sha256(approved_bytes).hexdigest() != ref.document_sha256:
        raise FinancialToolError("document_fingerprint_mismatch", ref)
    try:
        import pymupdf
    except ImportError as exc:
        raise FinancialToolError("pdf_text_reader_unavailable", ref) from exc

    anchors = (ref.row_label, ref.period_header, ref.unit_header, ref.scope_header)
    try:
        with pymupdf.open(stream=approved_bytes, filetype="pdf") as document:
            if document.needs_pass or not 1 <= ref.page <= len(document):
                raise FinancialToolError("pdf_page_unavailable", ref)
            page = document[ref.page - 1]
            limits = (0, 0, page.cropbox.width, page.cropbox.height)
            boxes = (ref.bbox, *(anchor.bbox for anchor in anchors))
            if any(not all(isfinite(x) for x in box) or not _within(box, limits)
                   for box in boxes):
                raise FinancialToolError("pdf_anchor_out_of_bounds", ref)
            if any(pymupdf.Rect(box).intersects(unpainted)
                   for unpainted in unpainted_pdf_text_boxes(page) for box in boxes):
                raise FinancialToolError("pdf_anchor_text_not_visible", ref)
            words = page.get_text("words", sort=True)
    except FinancialToolError:
        raise
    except (AttributeError, RuntimeError, TypeError, ValueError):
        raise FinancialToolError("pdf_text_unavailable", ref) from None

    matches = [word for word in words if _same_word_bbox(word, ref.bbox)]
    if len(matches) != 1 or matches[0][4] != ref.raw_value:
        raise FinancialToolError("pdf_cell_mismatch", ref)
    if _adjacent_sign(matches[0][:4], words):
        raise FinancialToolError("pdf_cell_ambiguous_sign", ref)
    for anchor in anchors:
        _text_anchor(words, anchor, ref)
    _check_context(ref, words)

    raw = ref.raw_value
    if len(raw) > 32 or not _MONEY.fullmatch(raw):
        raise FinancialToolError("pdf_cell_is_not_monetary_decimal", ref)
    raw = raw.replace(",", "").replace("−", "-")
    if raw.startswith("("):
        raw = "-" + raw[1:-1]
    if sum(character.isdigit() for character in raw) > 24:
        raise FinancialToolError("pdf_cell_is_not_monetary_decimal", ref)
    return Decimal(raw)
