"""Compare an approved definitive-ratings amount with an issuer's completed note issuance."""

from collections.abc import Iterable, Mapping
from datetime import date
from decimal import Decimal, localcontext
from hashlib import sha256
import json
from pathlib import PureWindowsPath
import re

from pydantic import Field

from provenance_search.layout import _box

from .atomic import AtomicClaim, PdfReportAnchor, ReportSegment, report_segments as read_report_segments
from .financial_tools import Fingerprint, PdfBox, Text, _DECIMAL, _Record
from .pdf_transactions import PdfPassage, _MONTHS, _located
from .pdf_values import _MINOR_COLUMN_SHIFT, _adjacent_sign, _column_distance, _same_row, _same_word_bbox, _within


class PdfNoteReportPassage(_Record):
    anchor: PdfReportAnchor
    source_quote: Text = Field(max_length=600)


class PdfNoteSourcePassage(PdfPassage):
    source_file: Text
    document_sha256: Fingerprint


class PdfNoteIssuanceApproval(_Record):
    """Reviewer attestation linking ratings, official issue terms, and completion disclosure."""

    reviewer_id: Text
    report_issuer: PdfNoteReportPassage
    report_caption: PdfNoteReportPassage
    report_unit: PdfNoteReportPassage
    report_closing: PdfNoteReportPassage
    report_currency: PdfNoteReportPassage | None = None
    report_amount_bbox: PdfBox
    source_issuer: PdfNoteSourcePassage
    source_issue_date: PdfNoteSourcePassage
    source_unit: PdfNoteSourcePassage
    source_issuance: PdfNoteSourcePassage
    source_amount_bbox: PdfBox
    source_closing: PdfNoteSourcePassage

    @property
    def report_passages(self) -> tuple[PdfNoteReportPassage, ...]:
        passages = (self.report_issuer, self.report_caption, self.report_unit, self.report_closing)
        return passages if self.report_currency is None else (*passages, self.report_currency)

    @property
    def source_passages(self) -> tuple[PdfNoteSourcePassage, ...]:
        return self.source_issuer, self.source_issue_date, self.source_unit, self.source_issuance, self.source_closing


_BASIS = "published issuance principal"
_COORDINATES = "pymupdf_unrotated_points_top_left"
_NUMBER = r"(?:[0-9]{1,3}(?:,[0-9]{3}){1,5}|[0-9]{1,18})(?:\.[0-9]{1,8})?"
_NUMERIC_WORD = re.compile(_NUMBER)
_CURRENCY = r"usd|us\$|hkd|hk\$"
_CLASS = r"[a-z][a-z0-9]{0,7}(?:-[a-z0-9]{1,8})*"
_DATE = r"(?P<day>[0-9]{1,2}) (?P<month>[a-z]+) (?P<year>20[0-9]{2})"
_RATING = r"[a-z][a-z0-9]{0,3} \(sf\)"
_RATING_ROW = re.compile(rf"class (?P<class>{_CLASS}) notes {_RATING} (?P<amount>{_NUMBER})")
_CAPTION = re.compile(r"(?:exhibit [0-9]+ )?definitive ratings")
_UNIT = re.compile(rf"amount \((?P<currency>{_CURRENCY}|\$) millions\)")
_OTHER_AMOUNT_HEADER = re.compile(r"(?:principal )?amount\b|(?:principal |outstanding )?balance\b")
_CURRENCY_NAME = r"us dollars|u\.s\. dollars|hong kong dollars"
_CURRENCY_DECLARATION = re.compile(
    rf"(?:» )?(?:no currency mismatch: )?(?:both the loans and the notes|the notes) are denominated in "
    rf"(?P<currency>{_CURRENCY_NAME})\.(?: \(see [“\"]asset description[”\"]\))?"
)
_REPORT_CLOSING = re.compile(rf"closing date {_DATE}")
_SOURCE_ISSUE_DATE = re.compile(
    rf"issue date {_DATE} issuance size (?P<currency>{_CURRENCY})\s*(?P<total>{_NUMBER}) million "
    r"classes of note class principal"
)
_SOURCE_UNIT = re.compile(rf"amount \((?P<currency>{_CURRENCY}) (?:mn|million|millions)\)")
_SOURCE_ROW = re.compile(rf"(?P<class>{_CLASS}) (?P<amount>{_NUMBER}) {_RATING}")
_SOURCE_CLOSING = re.compile(
    rf"on {_DATE}, the issuer, via (?P<issuer>[^(),]+) \(a special purpose vehicle established for "
    r"(?:the ilbs issuance|the issuer[’']s infrastructure loan-backed securities \( ilbs \) issuance)\), "
    r"completed a publicly rated securitisation transaction which consists of multiple classes of "
    r"(?P<currency>u\.s\.|us|hong kong) dollar-denominated (?:senior secured notes \( ilbs notes \)|ilbs notes) "
    rf"backed by the cash flows from a diversified portfolio of projects and infrastructure loans across multiple "
    rf"geographies and sectors, with an issuance size of (?P<unit>u\.s\.\$|{_CURRENCY})\s*(?P<total>{_NUMBER}) million\."
)


def _text(value: str) -> str:
    return " ".join(value.casefold().split())


def note_evidence_query(claim: AtomicClaim) -> dict[str, str] | None:
    """Build search inputs from the anchored statement, with no approval metadata."""
    if (not isinstance(claim.anchor, PdfReportAnchor) or not claim.entity or not claim.period
            or claim.claim_type != "financial_history" or not claim.numeric_claim or claim.operator != "="
            or claim.prospective or claim.absence_claim or claim.reporting_basis != _BASIS):
        return None
    row = _RATING_ROW.fullmatch(_text(claim.quote))
    if not row or Decimal(row["amount"].replace(",", "")) != claim.threshold:
        return None
    try:
        issue = date.fromisoformat(claim.period)
    except ValueError:
        return None
    if issue.isoformat() != claim.period:
        return None
    return {
        "issuer": claim.entity,
        "issue_date": f"{issue.day} {_MONTHS[issue.month - 1]} {issue.year}",
        "note_class": row["class"],
    }


def _date(match: re.Match) -> date | None:
    try:
        return date(int(match["year"]), _MONTHS.index(match["month"]) + 1, int(match["day"]))
    except ValueError:
        return None


def _currency(value: str) -> str:
    return "USD" if value in {"usd", "us$", "us dollars", "u.s. dollars", "u.s.$", "u.s.", "us"} else "HKD"


def _located_source(passage: PdfNoteSourcePassage, evidence: Mapping[str, dict]) -> bool:
    return _located(passage, evidence.get(passage.evidence_id, {}), source_file=passage.source_file,
                    document_sha256=passage.document_sha256)


def _native_source_blocks(document, pages: set[int], flags: int) -> dict:
    return {
        page: [
            (_box([block["bbox"]]), "\n".join(" ".join(span["text"].strip() for span in line["spans"])
                                             for line in block.get("lines", [])).strip())
            for block in document[page - 1].get_text("dict", flags=flags, sort=True)["blocks"]
        ]
        for page in pages if page <= document.page_count
    }


def _native_source_passages(blocks_by_page, passages: Iterable[PdfNoteSourcePassage]) -> dict:
    texts = {}
    for passage in passages:
        stem = PureWindowsPath(passage.source_file).stem
        for index, (box, text) in enumerate(blocks_by_page.get(passage.page, []), 1):
            if f"{stem}-p{passage.page}-b{index}" != passage.evidence_id:
                continue
            if tuple(box) == passage.bbox and passage.source_quote in text:
                texts[passage.evidence_id] = text
            break
    return texts


def _amount_geometry(words, amount_box, bounds, header, row, label) -> bool:
    matches = [word for word in words if _same_word_bbox(word, amount_box)]
    if len(matches) != 1 or matches[0][4] != row["amount"]:
        return False
    value = matches[0][:4]
    if (not _within(value, bounds) or _adjacent_sign(value, words) or _same_row(value, header)
            or header[3] >= (value[1] + value[3]) / 2
            or _column_distance(value, header) > _MINOR_COLUMN_SHIFT):
        return False
    aligned_amounts = [
        word for word in words if _same_row(word[:4], value) and _within(word[:4], bounds)
        and _NUMERIC_WORD.fullmatch(word[4]) and _column_distance(word[:4], header) <= _MINOR_COLUMN_SHIFT
    ]
    if aligned_amounts != matches:
        return False
    labels = sorted((word for word in words if word[2] <= value[0] and _within(word[:4], bounds)
                     and _same_row(word[:4], value)), key=lambda word: word[0])
    label_text = _text(" ".join(word[4] for word in labels))
    return label_text == label or label_text.startswith(label + " ")


def compare_note_issuance(
    claim: AtomicClaim,
    approval: PdfNoteIssuanceApproval,
    report_segments: Iterable[ReportSegment],
    evidence: Mapping[str, dict],
    *,
    report_bytes: bytes,
    pdf_sources: Mapping[str, bytes],
) -> tuple[dict | None, str | None]:
    """Reread both originals and compare only the same issuer, note class, and completed closing."""
    if (not isinstance(claim.anchor, PdfReportAnchor) or not claim.entity
            or claim.claim_type != "financial_history" or not claim.numeric_claim or claim.operator != "="
            or claim.prospective or claim.absence_claim or claim.reporting_basis != _BASIS):
        return None, "note_issuance_claim_scope_mismatch"
    report_anchor = claim.anchor
    row = _RATING_ROW.fullmatch(_text(claim.quote))
    if not row or Decimal(row["amount"].replace(",", "")) != claim.threshold:
        return None, "note_issuance_claim_literal_mismatch"

    issuer, issue_date, source_unit, issuance, closing = approval.source_passages
    terms_bytes = pdf_sources.get(issuance.source_file)
    closing_bytes = pdf_sources.get(closing.source_file)
    originals = (
        (report_anchor.filename, report_anchor.document_sha256, report_bytes),
        (issuance.source_file, issuance.document_sha256, terms_bytes),
        (closing.source_file, closing.document_sha256, closing_bytes),
    )
    if (len({fingerprint for _, fingerprint, _ in originals}) != 3
            or any(PureWindowsPath(filename).suffix.casefold() != ".pdf" or not isinstance(contents, bytes)
                   or sha256(contents).hexdigest() != fingerprint for filename, fingerprint, contents in originals)):
        return None, "note_issuance_document_mismatch"

    reviewed = {segment.anchor: segment.text for segment in report_segments}
    if (claim.quote not in reviewed.get(report_anchor, "")
            or any(passage.anchor.filename != report_anchor.filename
                   or passage.anchor.document_sha256 != report_anchor.document_sha256
                   or passage.source_quote not in reviewed.get(passage.anchor, "")
                   for passage in approval.report_passages)):
        return None, "note_issuance_report_locator_mismatch"
    terms_passages = (issuer, issue_date, source_unit, issuance)
    if (len({passage.evidence_id for passage in approval.source_passages}) != len(approval.source_passages)
            or any(passage.source_file != issuance.source_file or passage.document_sha256 != issuance.document_sha256
                   or passage.page != issuance.page for passage in terms_passages)
            or any(not _located_source(passage, evidence) for passage in approval.source_passages)):
        return None, "note_issuance_source_locator_mismatch"

    try:
        import pymupdf

        original_report = {segment.anchor: segment.text
                           for segment in read_report_segments(report_bytes, report_anchor.filename)}
        flags = pymupdf.TEXTFLAGS_DICT & ~pymupdf.TEXT_PRESERVE_IMAGES
        with (pymupdf.open(stream=report_bytes, filetype="pdf") as rating_pdf,
              pymupdf.open(stream=terms_bytes, filetype="pdf") as terms_pdf,
              pymupdf.open(stream=closing_bytes, filetype="pdf") as closing_pdf):
            if report_anchor not in original_report:
                return None, "note_issuance_report_locator_mismatch"
            if any(document.is_encrypted or document.is_repaired for document in (terms_pdf, closing_pdf)):
                return None, "note_issuance_pdf_unavailable"
            terms_blocks = _native_source_blocks(terms_pdf, {issuance.page}, flags)
            original_evidence = {
                **_native_source_passages(terms_blocks, terms_passages),
                **_native_source_passages(_native_source_blocks(closing_pdf, {closing.page}, flags), (closing,)),
            }
            rating_words = rating_pdf[report_anchor.page - 1].get_text("words")
            terms_words = terms_pdf[issuance.page - 1].get_text("words") if issuance.page <= len(terms_pdf) else []
    except (AttributeError, ImportError, RuntimeError, TypeError, ValueError):
        return None, "note_issuance_pdf_unavailable"
    original_row = original_report.get(report_anchor, "")
    if (not original_row.lstrip().startswith(claim.quote)
            or any(passage.source_quote not in original_report.get(passage.anchor, "")
                   for passage in approval.report_passages)):
        return None, "note_issuance_report_locator_mismatch"
    if any(passage.evidence_id not in original_evidence for passage in approval.source_passages):
        return None, "note_issuance_source_locator_mismatch"

    report_issuer = approval.report_issuer.anchor
    caption = approval.report_caption.anchor
    unit = approval.report_unit.anchor
    report_closing = approval.report_closing.anchor
    if (any(anchor.page != report_anchor.page for anchor in (report_issuer, caption, unit, report_closing))
            or not (report_issuer.bbox[3] < caption.bbox[1] < caption.bbox[3] < unit.bbox[1])
            or abs(report_issuer.bbox[0] - caption.bbox[0]) > _MINOR_COLUMN_SHIFT
            or report_closing.bbox[1] >= report_anchor.bbox[3]
            or not _CAPTION.fullmatch(_text(original_report[caption]))
            or _text(approval.report_caption.source_quote) != _text(original_report[caption])):
        return None, "note_issuance_report_scope_mismatch"
    entity = _text(claim.entity)
    source_identity = _text(original_evidence[issuer.evidence_id])
    if (_text(original_report[report_issuer].splitlines()[0]) != entity
            or _text(approval.report_issuer.source_quote) != entity
            or not (source_identity == "issuer " + entity
                    or source_identity.startswith("issuer " + entity + ", an spv incorporated in "))
            or _text(issuer.source_quote) != entity):
        return None, "note_issuance_issuer_mismatch"
    normalized_header = _text(original_report[unit])
    header = _UNIT.fullmatch(normalized_header)
    if not header or _text(approval.report_unit.source_quote) != normalized_header:
        return None, "note_issuance_report_unit_mismatch"
    currency = None if header["currency"] == "$" else _currency(header["currency"])
    if passage := approval.report_currency:
        documented_currency = _CURRENCY_DECLARATION.fullmatch(_text(original_report[passage.anchor]))
        if (not documented_currency or _text(passage.source_quote) != _text(original_report[passage.anchor])
                or currency is not None and currency != _currency(documented_currency["currency"])):
            return None, "note_issuance_report_currency_mismatch"
        currency = _currency(documented_currency["currency"])
    if currency is None:
        return None, "note_issuance_report_currency_missing"

    closing_text = _text(original_report[report_closing])
    closing_match = _REPORT_CLOSING.fullmatch(closing_text)
    closing_date = _date(closing_match) if closing_match else None
    if (closing_date is None or _text(approval.report_closing.source_quote) != closing_text
            or claim.period != closing_date.isoformat()):
        return None, "note_issuance_report_closing_mismatch"
    if any(anchor.page == report_anchor.page
           and unit.bbox[1] < anchor.bbox[1] < report_anchor.bbox[1]
           and _OTHER_AMOUNT_HEADER.match(_text(text))
           and _column_distance(approval.report_amount_bbox, anchor.bbox) <= _MINOR_COLUMN_SHIFT
           for anchor, text in original_report.items()):
        return None, "note_issuance_report_unit_ambiguous"
    if not _amount_geometry(rating_words, approval.report_amount_bbox, report_anchor.bbox, unit.bbox, row,
                            "class " + row["class"] + " notes"):
        return None, "note_issuance_report_amount_mismatch"

    terms_date_text = _text(original_evidence[issue_date.evidence_id])
    terms = _SOURCE_ISSUE_DATE.fullmatch(terms_date_text)
    if (not terms or _text(issue_date.source_quote) != terms_date_text
            or not issuer.bbox[1] < issue_date.bbox[1] < source_unit.bbox[1] < issuance.bbox[1]
            or _date(terms) != closing_date):
        return None, "note_issuance_source_issue_date_mismatch"
    terms_unit_text = _text(original_evidence[source_unit.evidence_id])
    terms_unit = _SOURCE_UNIT.fullmatch(terms_unit_text)
    if not terms_unit or _text(source_unit.source_quote) != terms_unit_text:
        return None, "note_issuance_source_unit_mismatch"
    if any(source_unit.bbox[1] < box[1] < issuance.bbox[1] and _OTHER_AMOUNT_HEADER.match(_text(text))
           and box[0] < approval.source_amount_bbox[2] and box[2] > approval.source_amount_bbox[0]
           for box, text in terms_blocks[issuance.page]):
        return None, "note_issuance_source_unit_ambiguous"
    if _currency(terms_unit["currency"]) != currency or _currency(terms["currency"]) != currency:
        return None, "note_issuance_source_currency_mismatch"

    closing_block = original_evidence[closing.evidence_id]
    actual = _SOURCE_CLOSING.fullmatch(_text(closing.source_quote))
    if not actual or not closing_block.startswith(closing.source_quote):
        return None, "note_issuance_source_closing_missing"
    if _date(actual) != closing_date:
        return None, "note_issuance_source_closing_mismatch"
    if actual["issuer"] != entity:
        return None, "note_issuance_issuer_mismatch"
    if _currency(actual["currency"]) != currency or _currency(actual["unit"]) != currency:
        return None, "note_issuance_source_currency_mismatch"
    if Decimal(actual["total"].replace(",", "")) != Decimal(terms["total"].replace(",", "")):
        return None, "note_issuance_source_total_mismatch"

    observed = _SOURCE_ROW.fullmatch(_text(issuance.source_quote))
    if not observed or observed["class"] != row["class"]:
        return None, "note_issuance_source_class_mismatch"
    line_class = re.compile(rf"^\s*{re.escape(observed['class'])}(?=\s|$)", re.I)
    class_lines = sum(bool(line_class.match(line)) for line in original_evidence[issuance.evidence_id].splitlines())
    if class_lines != 1 or not _amount_geometry(terms_words, approval.source_amount_bbox, issuance.bbox,
                                               source_unit.bbox, observed, observed["class"]):
        return None, "note_issuance_source_amount_mismatch"
    with localcontext(_DECIMAL):
        claim_value = Decimal(row["amount"].replace(",", "")) * 1_000_000
        observed_value = Decimal(observed["amount"].replace(",", "")) * 1_000_000
        difference = observed_value - claim_value
    if claim_value <= 0 or observed_value <= 0:
        return None, "note_issuance_amount_invalid"

    source_locators = [
        {**passage.model_dump(mode="json"), "coordinate_system": _COORDINATES}
        for passage in approval.source_passages
    ]
    observation = {
        "origin": "reviewed_pdf_note_issuance",
        "reviewer_id": approval.reviewer_id,
        "claim_anchor": report_anchor.model_dump(mode="json"),
        "claim_quote": claim.quote,
        "report_amount_bbox": approval.report_amount_bbox,
        "source_amount_bbox": approval.source_amount_bbox,
        "coordinate_system": _COORDINATES,
        "report_passages": [passage.model_dump(mode="json") for passage in approval.report_passages],
        "entity": claim.entity,
        "note_class": "Class " + row["class"].upper(),
        "closing_date": closing_date.isoformat(),
        "claim_raw_value": row["amount"],
        "claim_multiplier": "1000000",
        "observed_raw_value": observed["amount"],
        "observed_multiplier": "1000000",
    }
    comparison = {
        "status": "pass" if difference == 0 else "fail",
        "matches": difference == 0,
        "currency": currency,
        "claim_value": str(claim_value),
        "observed_value": str(observed_value),
        "difference": str(difference),
        "tolerance": "0",
    }
    trace = {"operation": "note_issuance_amount_comparison", "observation": observation,
             "comparison": comparison, "source_locators": source_locators}
    payload = json.dumps(trace, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    comparison["tool_run_id"] = sha256(payload.encode("utf-8")).hexdigest()
    return trace, None
