"""Opt-in retrieval of original rows within reviewed primary statement pages."""

from hashlib import sha256
from hmac import compare_digest
from math import isfinite
import re
from typing import Annotated
from unicodedata import normalize

from pydantic import BaseModel, ConfigDict, Field, StringConstraints


_TITLE = "consolidated statement of profit or loss"
_AUDIT = "independent auditor's report"
_NOTES = "notes to the financial statements"
_COORDINATES = "pymupdf_unrotated_points_top_left"
_METRICS = {"營業收入": "revenue", "銷售成本": "cost of sales", "毛利": "gross profit",
            "經營溢利": "operating profit"}
_ENGLISH = re.compile(
    rf"what (?:was|is) (.+?)(?:'s|(?<=s)') consolidated ({'|'.join(_METRICS.values())}) "
    r"(?:for|in) (?:(?:the )?year ended 31(?:st)? december |fy\s*)?(20\d{2})\?",
)
_CHINESE = re.compile(rf"(.+?)(20\d{{2}})年度的綜合({'|'.join(_METRICS)})是多少\?")
_SHA = Annotated[str, StringConstraints(pattern=r"^[a-f0-9]{64}$")]
_ISSUER_ID = Annotated[str, StringConstraints(pattern=r"^hkex:[0-9]{5}$")]
_YEAR = Annotated[str, StringConstraints(pattern=r"^20[0-9]{2}$")]
_TEXT = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=160)]
_BOX = tuple[float, float, float, float]
MAX_STATEMENT_SCOPE_BYTES = 64 * 1024


class StatementScopeError(ValueError):
    """A scope approval or original-file binding could not be validated."""


class _Record(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)


class _Period(_Record):
    year: _YEAR
    bbox: _BOX


class _Report(_Record):
    source_file: _TEXT
    document_sha256: _SHA
    issuer_id: _ISSUER_ID
    audited_name: _TEXT
    issuer_aliases: tuple[_TEXT, ...] = Field(min_length=1, max_length=8)
    fiscal_year: _YEAR
    page: int = Field(ge=1, strict=True)
    title_bbox: _BOX
    periods: tuple[_Period, ...] = Field(min_length=1, max_length=4)


class _Scope(_Record):
    case_id: _TEXT
    reports: tuple[_Report, ...] = Field(min_length=1, max_length=20)


def _normalized(text):
    return " ".join(normalize("NFKC", text).casefold().replace("’", "'").split())


def _validate_issuer_aliases(report):
    audited_name = _normalized(report.audited_name)
    names = {audited_name, re.sub(r"\s+(?:limited|ltd\.?)$", "", audited_name)}
    aliases = [_normalized(alias) for alias in report.issuer_aliases]
    if (len(set(aliases)) != len(aliases)
            or any(alias not in names and not re.fullmatch(r"[\u3400-\u9fff]{2,30}", alias) for alias in aliases)):
        raise StatementScopeError("statement_scope_issuer_alias_mismatch")


def _within(inner, outer):
    return (outer[0] <= inner[0] < inner[2] <= outer[2] and outer[1] <= inner[1] < inner[3] <= outer[3])


def _native_block(page, expected, bbox):
    # The scope stores the same rounded, unrotated point coordinates as the layout index.
    return sum(
        _normalized(block[4]) == expected and tuple(round(value, 3) for value in block[:4]) == bbox
        for block in page.get_text("blocks") if block[6] == 0
    ) == 1


def _validate_report(report, raw_pdf):
    if not compare_digest(sha256(raw_pdf).hexdigest(), report.document_sha256):
        raise StatementScopeError("statement_scope_document_fingerprint_mismatch")
    import pymupdf

    with pymupdf.open(stream=raw_pdf, filetype="pdf") as document:
        outline = [(_normalized(title), page) for _, title, page in document.get_toc()]
        audit = [page for title, page in outline if title == _AUDIT and 1 <= page <= len(document)]
        notes = [page for title, page in outline if title == _NOTES and 1 <= page <= len(document)]
        if len(audit) != 1 or len(notes) != 1 or not audit[0] < report.page < notes[0]:
            raise StatementScopeError("statement_scope_outline_mismatch")
        if [page for title, page in outline if title == _TITLE and audit[0] < page < notes[0]] != [report.page]:
            raise StatementScopeError("statement_scope_outline_mismatch")
        audit_blocks = [_normalized(block[4]) for block in document[audit[0] - 1].get_text("blocks")
                        if block[6] == 0]
        addressee = rf"to the shareholders of {re.escape(_normalized(report.audited_name))}(?: \(incorporated\b[^)]+\))?"
        if _AUDIT not in audit_blocks or sum(bool(re.fullmatch(addressee, text)) for text in audit_blocks) != 1:
            raise StatementScopeError("statement_scope_issuer_mismatch")

        page = document[report.page - 1]
        bounds = (0, 0, page.cropbox.width, page.cropbox.height)
        if not _within(report.title_bbox, bounds) or not _native_block(page, _TITLE, report.title_bbox):
            raise StatementScopeError("statement_scope_title_mismatch")
        fiscal_end = rf"\bfor the year ended 31(?:st)? december {report.fiscal_year}\b"
        years = {period.year for period in report.periods}
        if (len(years) != len(report.periods) or report.fiscal_year not in years
                or not re.search(fiscal_end, _normalized(page.get_text()))
                or any(not _within(period.bbox, bounds) or period.bbox[1] < report.title_bbox[3]
                       or not _native_block(page, f"{period.year} hk$m", period.bbox) for period in report.periods)):
            raise StatementScopeError("statement_scope_period_mismatch")


def _intent(query):
    text = _normalized(query)
    if match := _ENGLISH.fullmatch(text):
        return match[1], match[2], match[3]
    if match := _CHINESE.fullmatch(text.replace(" ", "")):
        return match[1], _METRICS[match[3]], match[2]
    return None


def _matching_row(item, report, period, metric):
    if item.source_type != "pdf" or item.source_file != report.source_file or not item.content:
        return False
    loc = item.location
    if (loc.get("document_id") != report.document_sha256 or loc.get("coordinate_system") != _COORDINATES
            or loc.get("page") != report.page or loc.get("layout_type") != "table_row"
            or loc.get("requires_visual_review")):
        return False
    label = item.content.splitlines()[-1].split(";", 1)[0]
    box = loc.get("bbox")
    if _normalized(label) != metric or not box or len(box) != 4 or not all(isfinite(value) for value in box):
        return False
    cells = [cell for cell in loc.get("cells", ()) if cell.get("period") == period.year]
    if len(cells) != 1 or cells[0].get("unit") != "HK$M" or cells[0].get("reporting_basis"):
        return False
    cell_box = cells[0].get("bbox")
    return (cell_box and len(cell_box) == 4 and all(isfinite(value) for value in cell_box)
            and _within(cell_box, box) and cell_box[1] > period.bbox[3]
            and abs(cell_box[2] - period.bbox[2]) <= 13)


class PrimaryStatementScope:
    """Approved page scope used only to propose an already indexed source row."""

    def __init__(self, scope, scope_sha256):
        self.case_id = scope.case_id
        self._reports = scope.reports
        self._scope_sha256 = scope_sha256

    @classmethod
    def load(cls, policy, scope_bytes, *, approved_sha256, approved_sources=None):
        if not 0 < len(scope_bytes) <= MAX_STATEMENT_SCOPE_BYTES:
            raise StatementScopeError("invalid_statement_scope_size")
        digest = sha256(scope_bytes).hexdigest()
        if not compare_digest(digest, approved_sha256):
            raise StatementScopeError("statement_scope_approval_fingerprint_mismatch")
        try:
            scope = _Scope.model_validate_json(scope_bytes)
        except ValueError:
            raise StatementScopeError("invalid_statement_scope_schema") from None
        if policy.case_id != scope.case_id:
            raise StatementScopeError("statement_scope_case_mismatch")
        for report in scope.reports:
            if not report.source_file.lower().endswith(".pdf"):
                raise StatementScopeError("statement_scope_requires_pdf")
            if approved_sources is None:
                source = policy.read_file(report.source_file)
            else:
                policy.resolve_file(report.source_file)
                source = approved_sources.get(report.source_file)
                if source is None:
                    raise StatementScopeError("statement_scope_source_not_indexed")
            _validate_report(report, source)
            _validate_issuer_aliases(report)
        return cls(scope, digest)

    def supplement(self, selected, evidence, query, top_k):
        if top_k < 2 or not (intent := _intent(query)):
            return selected
        issuer, metric, year = intent
        scopes = [(report, period) for report in self._reports for period in report.periods
                  if period.year == year and issuer in {_normalized(alias) for alias in report.issuer_aliases}]
        if len(scopes) != 1:
            return selected
        report, period = scopes[0]
        matches = [entry for entry in evidence if _matching_row(entry, report, period, metric)]
        if len(matches) != 1 or any(item["evidence_id"] == matches[0].evidence_id for item in selected):
            return selected
        slot = len(selected)
        if slot == top_k:
            slot = next((i for i in range(slot - 1, 0, -1) if selected[i]["source_type"] == "pdf"), None)
            if slot is None:
                return selected
        candidate = matches[0].to_dict()
        candidate.update(score=0.0, sparse_score=0.0, dense_score=0.0)
        candidate["location"]["retrieval"] = {
            "channel_ranks": {"primary_statement": 1}, "approved_scope_sha256": self._scope_sha256,
            "issuer_id": report.issuer_id,
        }
        return [*selected[:slot], candidate, *selected[slot + 1:]]
