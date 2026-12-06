"""Recover a complete, locatable guarantee disclosure group from one approved PDF page."""

from decimal import Decimal
from math import isfinite
import re


_NOTE = re.compile(r"^\d{1,3}\.\s+(?:contingencies|contingent liabilities)(?:\s+\(continued\))?$", re.I)
_NUMBERED_NOTE = re.compile(r"^\d{1,3}\.\s+\S")
_SUBSECTION = re.compile(r"^\(([a-z])\)\s+", re.I)
_GUARANTEE = re.compile(r"\bguarantees?\b", re.I)
_PROVIDED = re.compile(r"\bguarantees?\s+(?:provided|issued|given)\b", re.I)
_RECOGNITION = re.compile(
    r"\b(?:un)?recogni[sz]ed\b.{0,130}\b(?:consolidated statement of financial position|consolidated balance sheet)\b",
    re.I,
)
_RECOGNITION_CLAIM = re.compile(
    r"\bguarantees?\b[^.!?]{0,150}\b(?:was|were|is|are|been) (?:not )?(?:un)?recogni[sz]ed "
    r"in (?:its |the )?(?:consolidated statement of financial position|consolidated balance sheet)\.?\s*$", re.I,
)
_BACK_REFERENCE = re.compile(r"\b(?:above|these|such) (?:financial )?guarantees\b", re.I)
_TOTAL_QUESTION = re.compile(r"\b(?:total|aggregate)(?: amount)? (?:of )?guarantees (?:provided|issued)\b", re.I)
_TOTAL_CLAIM = re.compile(r"\b(?:totalled|totaled|aggregate|total)\b", re.I)
_DISCLOSURE_QUESTION = re.compile(r"\bdisclose (?:any )?(?:financial )?guarantees?\s+in (?:its |the )?FY\d{4}\b", re.I)
_DISCLOSURE_CLAIM = re.compile(
    r"\b(?:disclosed no|did not disclose any) (?:financial )?guarantees?\s+in FY\d{4}\.?\s*$", re.I,
)
_OTHER_SCOPE = re.compile(
    r"\b(?:registered charges?|pledge[ds]?|litigation|parent.company|standalone|utility deposits?|joint ventures?)\b", re.I
)
_COMPOUND = re.compile(
    r"[;\n]|\b(?:and|or|but)\s+(?:(?:it|they|the group|the company|the guarantees)\s+)?"
    r"(?:was|were|is|are|had|has|included|disclosed|reported|recognised|recognized)\b", re.I
)
_PERIOD = re.compile(r"\bFY(?:19|20)\d{2}\b", re.I)
_AMOUNT = r"(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?"
_TOTAL = re.compile(rf"({_AMOUNT})\s+({_AMOUNT})")
_HEADER = re.compile(r"^((?:19|20)\d{2})\s+((?:HK|US)\$\s*M)$", re.I)


def guarantee_evidence_role(*, term_id, quote, question, reporting_basis, period, numeric_claim, absence_claim):
    """Use original claim metadata. Expanded counter queries contain generic guarantee terms."""
    if (term_id != "contingent_liability" or reporting_basis != "consolidated"
            or not re.fullmatch(r"FY(?:19|20)\d{2}", period or "")
            or not _GUARANTEE.search(quote) or _OTHER_SCOPE.search(f"{quote} {question}")
            or _COMPOUND.search(quote)
            or {match.upper() for match in _PERIOD.findall(f"{quote} {question}")} != {period}):
        return None
    if numeric_claim:
        numbers = re.findall(r"\d[\d,.]*", _PERIOD.sub("", quote))
        if (len(numbers) == 1 and _TOTAL_CLAIM.search(quote)
                and _TOTAL_QUESTION.search(question) and not _RECOGNITION.search(quote)):
            return "amount"
    elif _RECOGNITION_CLAIM.search(quote) and not _TOTAL_CLAIM.search(quote):
        return "recognition"
    elif absence_claim and _DISCLOSURE_CLAIM.search(quote) and _DISCLOSURE_QUESTION.search(question):
        return "disclosure"
    return None


def guarantee_page_key(source_file, location):
    return source_file, location.get("document_id"), location.get("page")


def _text(item):
    return " ".join(item.content.split())


def _valid_box(box):
    return (isinstance(box, (list, tuple)) and len(box) == 4
            and all(type(point) in (int, float) and isfinite(point) for point in box)
            and 0 <= box[0] < box[2] and 0 <= box[1] < box[3])


def _unit(value):
    return value.upper().replace(" ", "")


def _decimal(value):
    return Decimal(value.replace(",", ""))


def _consistent_row(item, headers):
    cells = item.location.get("cells") or []
    _, row_top, _, row_bottom = item.location["bbox"]
    return (
        [cell.get("period") for cell in cells] == list(headers)
        and all(_valid_box(cell.get("bbox"))
                and row_top <= cell["bbox"][1] < cell["bbox"][3] <= row_bottom
                and _unit(cell.get("unit", "")) == headers[cell["period"]][0]
                and re.fullmatch(_AMOUNT, cell.get("value", ""))
                and abs(cell["bbox"][2] - headers[cell["period"]][1].location["bbox"][2]) <= 16
                for cell in cells)
    )


def _sections(items, year):
    items = [item for item in items if item.content and _valid_box(item.location.get("bbox"))]
    blocks = sorted((item for item in items if item.location.get("layout_type") == "text_block"),
                    key=lambda item: (item.location["bbox"][1], item.location["bbox"][0]))
    texts = {item.evidence_id: _text(item) for item in blocks}
    for index, label in enumerate(blocks):
        text = texts[label.evidence_id]
        marker = _SUBSECTION.match(text)
        if not marker or not _PROVIDED.search(text):
            continue
        x, y, _, label_bottom = label.location["bbox"]
        earlier = next((item for item in reversed(blocks[:index])
                        if _NUMBERED_NOTE.match(texts[item.evidence_id]) or _SUBSECTION.match(texts[item.evidence_id])),
                       None)
        if (earlier is None or not _NOTE.fullmatch(texts[earlier.evidence_id])
                or abs(earlier.location["bbox"][0] - x) > 16):
            continue
        later = next((item for item in blocks[index + 1:]
                      if _NUMBERED_NOTE.match(texts[item.evidence_id]) or
                      (_SUBSECTION.match(texts[item.evidence_id]) and abs(item.location["bbox"][0] - x) <= 16)), None)
        boundary = _SUBSECTION.match(texts[later.evidence_id]) if later else None
        if not boundary or ord(boundary[1]) != ord(marker[1]) + 1:
            continue
        top, bottom = earlier.location["bbox"][3], later.location["bbox"][1]
        columns = [(match, item) for item in blocks
                   if top <= item.location["bbox"][1] < item.location["bbox"][3] <= y
                   and (match := _HEADER.fullmatch(texts[item.evidence_id]))]
        columns.sort(key=lambda pair: pair[1].location["bbox"][0])
        if [match[1] for match, _ in columns] != [year, str(int(year) - 1)]:
            continue
        headers = {match[1]: (_unit(match[2]), item) for match, item in columns}
        rows = sorted((item for item in items if item.location.get("layout_type") == "table_row"
                       and label_bottom <= item.location["bbox"][1] < item.location["bbox"][3] < bottom
                       and x - 8 <= item.location["bbox"][0] <= x + 70 and _consistent_row(item, headers)),
                      key=lambda item: item.location["bbox"][1])
        edge = label_bottom
        for row in rows:
            if not 0 <= row.location["bbox"][1] - edge <= 20:
                break
            edge = row.location["bbox"][3]
        else:
            if rows:
                body = [item for item in blocks if edge <= item.location["bbox"][1] < item.location["bbox"][3] < bottom]
                yield label, headers, rows, body, (top, bottom)


def _group(section, role, year):
    label, headers, rows, body, _ = section
    current = headers[year][1]
    if role == "recognition":
        passages = [item for item in body if abs(item.location["bbox"][0] - label.location["bbox"][0]) <= 16
                    and _BACK_REFERENCE.search(_text(item)) and _RECOGNITION.search(_text(item))]
        if len(passages) == 1:
            return [(passages[0], "recognition"), (label, "subsection"), (current, "period_unit")]
    elif role == "amount":
        previous = next(item for period, (_, item) in headers.items() if period != year)
        if len(rows) < 2 or len({unit for unit, _ in headers.values()}) != 1:
            return None
        sums = [sum(_decimal(row.location["cells"][column]["value"]) for row in rows) for column in range(2)]
        totals = [item for item in body if (value := _TOTAL.fullmatch(_text(item)))
                  and [_decimal(number) for number in value.groups()] == sums
                  and abs(item.location["bbox"][0] - current.location["bbox"][0]) <= 16
                  and abs(item.location["bbox"][2] - previous.location["bbox"][2]) <= 16]
        if len(totals) == 1:
            return [(totals[0], "total"), (label, "subsection"), (current, "period_unit"),
                    (previous, "comparative_period_unit")]
    elif role == "disclosure":
        positive = [row for row in rows if _decimal(row.location["cells"][0]["value"]) > 0]
        if positive:
            row = next((item for item in positive if _GUARANTEE.search(item.content)), positive[0])
            return [(row, "disclosed_row"), (label, "subsection"), (current, "period_unit")]
    return None


def supplement_guarantee_evidence(candidates, pages, *, role, year, top_k):
    """Promote the group as a unit. Existing non-PDF candidate slots retain their ranks."""
    if not candidates or not re.fullmatch(r"(?:19|20)\d{2}", year or ""):
        return candidates
    matches = [(group, section[-1]) for items in pages for section in _sections(items, year)
               if (group := _group(section, role, year))]
    if len(matches) != 1:
        return candidates
    group, (top, bottom) = matches[0]
    selected_page = guarantee_page_key(group[0][0].source_file, group[0][0].location)
    reserved = {index: item for index, item in enumerate(candidates) if item["source_type"] != "pdf"}
    selected = {item.evidence_id: kind for item, kind in group}
    existing = {item["evidence_id"]: item for item in candidates}
    promoted = [existing[item.evidence_id] if item.evidence_id in existing else item.to_dict() for item, _ in group]
    remaining = [item for item in candidates if item["source_type"] == "pdf" and item["evidence_id"] not in selected
                 and (guarantee_page_key(item["source_file"], item["location"]) != selected_page
                      or (_valid_box(item["location"].get("bbox")) and top <= item["location"]["bbox"][1] < bottom))]
    limit = min(top_k, len(reserved) + len(promoted) + len(remaining))
    if limit - len(reserved) < len(promoted) or any(index >= limit for index in reserved):
        return candidates
    pdf = iter(promoted + remaining)
    output = []
    for index in range(limit):
        item = {**(reserved[index] if index in reserved else next(pdf)), "rank": index + 1}
        if kind := selected.get(item["evidence_id"]):
            item["location"] = {**item["location"], "retrieval": {
                **item["location"].get("retrieval", {}), "guarantee_evidence_probe": kind,
            }}
        output.append(item)
    return output
