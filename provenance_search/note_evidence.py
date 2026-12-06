"""Recover located note terms from an issuance page already found by retrieval."""

from collections import defaultdict
import re


_AMOUNT_HEADER = re.compile(r"(?:principal )?amount \((?:us\$|usd|hk\$|hkd) (?:mn|millions?)\)")
_OTHER_AMOUNT_HEADER = re.compile(r"(?:principal )?amount\b|(?:principal |outstanding )?balance\b")
_AMOUNT = r"(?:[0-9]{1,3}(?:,[0-9]{3}){1,5}|[0-9]{1,18})(?:\.[0-9]{1,8})?"
_RATING = r"[a-z][a-z0-9]{0,3} \(sf\)"


def _normalized(text):
    return " ".join(text.casefold().split())


def _page_key(item):
    return item.source_file, item.location["document_id"], item.location["page"]


def _terms_pages(evidence):
    pages = defaultdict(list)
    for item in evidence:
        location = item.location
        if (item.source_type == "pdf" and location.get("layout_type") == "text_block"
                and location.get("document_id") and location.get("page") and location.get("bbox")):
            pages[_page_key(item)].append(item)
    return pages


def _amount_on_page(items, *, issuer, issue_date, note_class):
    issuer_pattern = re.compile(
        rf"issuer {re.escape(_normalized(issuer))}(?=$|, an spv incorporated in )"
    )
    day, month_year = issue_date.casefold().split(" ", 1)
    day_pattern = f"0?{day}" if len(day) == 1 else day
    date_pattern = re.compile(rf"issue date {day_pattern} {re.escape(month_year)}(?: |$)")
    row = re.compile(rf"(?:class )?{re.escape(note_class.casefold())} {_AMOUNT} {_RATING}")
    context = [item for item in items if date_pattern.match(_normalized(item.content))
               and "classes of note class principal" in _normalized(item.content)]
    issuers = [item for item in items if issuer_pattern.match(_normalized(item.content))]
    headers = [item for item in items if _AMOUNT_HEADER.fullmatch(_normalized(item.content))]
    if len(context) != 1 or len(issuers) != 1 or len(headers) != 1:
        return None
    amount_header = headers[0]
    header = amount_header.location["bbox"]
    if not issuers[0].location["bbox"][1] < context[0].location["bbox"][1] < header[1]:
        return None
    matches = []
    for item in items:
        lines = [_normalized(line) for line in item.content.splitlines() if line.strip()]
        for index in range(len(lines)):
            if any(row.fullmatch(" ".join(lines[index:index + length]))
                   for length in (1, 2, 3) if index + length <= len(lines)):
                matches.append(item)
    if len(matches) != 1:
        return None
    principal = matches[0]
    box = principal.location["bbox"]
    if box[1] <= header[1] or not box[0] < header[0] < box[2]:
        return None
    for item in items:
        scope = item.location["bbox"]
        if (header[1] < scope[1] < box[1] and scope[0] < header[2] and scope[2] > header[0]
                and _OTHER_AMOUNT_HEADER.match(_normalized(item.content))):
            return None
    return (principal, amount_header), {item.evidence_id for item in (*issuers, *context, principal, amount_header)}


def supplement_note_evidence(candidates, evidence, *, issuer, issue_date, note_class, top_k):
    """Keep the original search prefix and look up a matching row and unit on one found page."""
    if not candidates or top_k <= 5:
        return candidates
    found_pages = {
        (item["source_file"], item["location"].get("document_id"), item["location"].get("page"))
        for item in candidates if item["source_type"] == "pdf"
    }
    pages = _terms_pages(item for item in evidence if item.source_type == "pdf"
                         and item.location.get("document_id") and item.location.get("page")
                         and _page_key(item) in found_pages)
    matched = [match for items in pages.values()
               if (match := _amount_on_page(items, issuer=issuer, issue_date=issue_date, note_class=note_class))]
    if len(matched) != 1:
        return candidates
    pair, protected = matched[0]
    used = {item["evidence_id"] for item in candidates}
    roles = {item.evidence_id: role for item, role in zip(pair, ("principal", "amount_unit"), strict=True)}
    additions = [item.to_dict() for item in pair if item.evidence_id not in used]
    room = top_k - len(candidates)
    replaceable = [index for index in range(len(candidates) - 1, 4, -1)
                   if candidates[index]["source_type"] == "pdf" and candidates[index]["evidence_id"] not in protected]
    if not additions or len(additions) > room + len(replaceable):
        return candidates
    removed = set(replaceable[:max(0, len(additions) - room)])
    selected = [item for index, item in enumerate(candidates) if index not in removed]
    result = []
    for rank, item in enumerate([*selected, *additions], 1):
        located = {**item, "rank": rank}
        if role := roles.get(item["evidence_id"]):
            location = item["location"]
            located["location"] = {**location, "retrieval": {
                **location.get("retrieval", {}), "note_evidence_probe": role,
            }}
        result.append(located)
    return result
