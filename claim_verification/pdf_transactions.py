"""Replay an independently approved capital injection in an issuer disclosure."""

from datetime import date
from decimal import Decimal, localcontext
from hashlib import sha256
import json
import re

from pydantic import Field

from .atomic import AtomicClaim
from .financial_tools import Fingerprint, PdfBox, Text, _DECIMAL, _Record


class PdfPassage(_Record):
    evidence_id: Text
    page: int = Field(ge=1)
    bbox: PdfBox
    source_quote: Text = Field(max_length=600)


class PdfIdentityPassage(PdfPassage):
    source_file: Text
    document_sha256: Fingerprint
    legal_name: Text


class PdfTransactionApproval(PdfPassage):
    """Reviewer attestation that the anchored passages identify the same completed investment."""

    reviewer_id: Text
    claim_context: Text = Field(max_length=1000)
    source_file: Text
    document_sha256: Fingerprint
    payer: Text = Field(max_length=150)
    recipient: Text = Field(max_length=150)
    company_definition: PdfPassage | None = None
    issuer_identity: PdfIdentityPassage | None = None


_MONEY = r"(?P<currency>HKD|HK\$|USD|US\$)\s*(?P<value>\d{1,12}(?:\.\d{1,8})?)\s*(?P<unit>million|billion)"
_CLAIM = re.compile(rf"(?:the )?capital injection of {_MONEY} in (?P<year>20\d{{2}})", re.I)
_SOURCE = re.compile(
    rf"(?P<payer>.+?) injected {_MONEY} capital into (?P<recipient>.+?) on "
    r"(?P<day>\d{1,2}) (?P<month>[a-z]+) (?P<year>20\d{2})", re.I,
)
_QUALIFIED_TAIL = re.compile(r"\b(?:not|never|subject to|conditional|propos\w*|cancel\w*|revers\w*)\b")
_MONTHS = (
    "january", "february", "march", "april", "may", "june", "july", "august", "september",
    "october", "november", "december",
)
_CURRENCIES = {"hkd": "HKD", "hk$": "HKD", "usd": "USD", "us$": "USD"}
_UNITS = {"million": Decimal(1_000_000), "billion": Decimal(1_000_000_000)}


def _normalized(text: str) -> str:
    return " ".join(text.casefold().split())


def _amount(match: re.Match) -> tuple[str, Decimal]:
    currency = _CURRENCIES[match["currency"].casefold()]
    amount = Decimal(match["value"]) * _UNITS[match["unit"].casefold()]
    return currency, amount


def _located(passage: PdfPassage, evidence: dict, *, source_file: str, document_sha256: str) -> bool:
    location = evidence.get("location", {})
    return (
        evidence.get("evidence_id") == passage.evidence_id and evidence.get("source_file") == source_file
        and evidence.get("source_type") == "pdf" and location.get("document_id") == document_sha256
        and location.get("page") == passage.page and location.get("layout_type") == "text_block"
        and tuple(location.get("bbox", ())) == passage.bbox
        and location.get("coordinate_system") == "pymupdf_unrotated_points_top_left"
        and passage.source_quote in evidence.get("content", "")
    )


def compare_transaction(claim: AtomicClaim, approval: PdfTransactionApproval, evidence: dict[str, dict]):
    claim_span = _CLAIM.fullmatch(_normalized(claim.quote))
    context = _normalized(approval.claim_context)
    if (not claim_span or not claim.entity or claim.claim_type not in {"financial_history", "cash_flow"}
            or claim.prospective or claim.absence_claim or claim.operator != "="
            or claim.reporting_basis is not None
            or claim.threshold != Decimal(claim_span["value"]) or claim.period != claim_span["year"]
            or context.count(_normalized(claim.quote)) != 1
            or _QUALIFIED_TAIL.search(context)
            or not re.search(rf"(?<!\w){re.escape(_normalized(claim.entity))}(?!\w)", context)):
        return None, "transaction_claim_scope_mismatch"

    source_evidence = evidence.get(approval.evidence_id, {})
    source = {"source_file": approval.source_file, "document_sha256": approval.document_sha256}
    if not _located(approval, source_evidence, **source):
        return None, "transaction_source_locator_mismatch"
    recipient = _normalized(approval.recipient)
    legal_name = _normalized(claim.entity)
    if identity := approval.issuer_identity:
        legal_name = _normalized(identity.legal_name)
        alias = re.escape(_normalized(claim.entity))
        definition = _normalized(identity.source_quote).replace("“", '"').replace("”", '"').removesuffix(".")
        quoted_alias = rf'"{alias}"'
        name = re.escape(legal_name)
        identity_evidence = evidence.get(identity.evidence_id, {})
        identity_text = re.sub(r"^\d+\s+", "", _normalized(identity_evidence.get("content", "")))
        if (not _located(identity, identity_evidence,
                         source_file=identity.source_file, document_sha256=identity.document_sha256)
                or not identity_text.startswith(_normalized(identity.source_quote))
                or not re.fullmatch(
                    rf'{name} \(\s*{alias}\s*\)|references to {quoted_alias}(?:, "[^"]+")*'
                    rf'(?: or "[^"]+")? in this annual report mean {name}', definition,
                )):
            return None, "transaction_issuer_identity_mismatch"
    company = approval.company_definition
    if company is None:
        if recipient != legal_name:
            return None, "transaction_recipient_mismatch"
    else:
        company_definition = (
            rf"the consolidated financial statements of {re.escape(legal_name)} "
            r"\(\s*(?:the )?[\"“”'‘’]?\s*company\s*[\"“”'‘’]?\s*\)"
        )
        definition_evidence = evidence.get(company.evidence_id, {})
        if (recipient != "the company" or company.evidence_id == approval.evidence_id
                or not _located(company, definition_evidence, **source)
                or not re.fullmatch(company_definition, _normalized(company.source_quote))
                or not _normalized(definition_evidence["content"]).startswith(_normalized(company.source_quote))):
            return None, "transaction_recipient_mismatch"
    # The full opening clause must match. A substring of a negation or another transaction cannot qualify.
    source = _normalized(source_evidence["content"])
    source = re.sub(r"^\([a-z0-9]+\)\s+", "", source)
    quote = _normalized(approval.source_quote)
    remainder = source.removeprefix(quote)
    source_span = _SOURCE.fullmatch(quote)
    if (remainder == source or remainder and not remainder.startswith((",", "."))
            or _QUALIFIED_TAIL.search(remainder)
            or not source_span or source_span["payer"] != _normalized(approval.payer)
            or source_span["recipient"] != recipient):
        return None, "transaction_source_literal_mismatch"
    try:
        transaction_date = date(int(source_span["year"]), _MONTHS.index(source_span["month"]) + 1,
                                int(source_span["day"]))
    except ValueError:
        return None, "transaction_date_invalid"
    if transaction_date.year != int(claim_span["year"]):
        return None, "transaction_period_mismatch"

    with localcontext(_DECIMAL):
        currency, claim_value = _amount(claim_span)
        source_currency, observed_value = _amount(source_span)
        difference = observed_value - claim_value
    if currency != source_currency:
        return None, "transaction_currency_mismatch"
    if claim_value <= 0 or observed_value <= 0:
        return None, "transaction_amount_invalid"
    observation = {
        "origin": "reviewed_pdf_transaction", "locator": approval.model_dump(mode="json"),
        "claim_anchor": claim.anchor.model_dump(mode="json"), "claim_quote": claim.quote,
        "entity": claim.entity, "transaction_date": transaction_date.isoformat(),
    }
    comparison = {
        "status": "pass" if claim_value == observed_value else "fail",
        "currency": currency, "claim_value": str(claim_value), "observed_value": str(observed_value),
        "difference": str(difference), "tolerance": "0",
    }
    payload = json.dumps([observation, comparison], sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    comparison["tool_run_id"] = sha256(payload.encode("utf-8")).hexdigest()
    return {"observation": observation, "comparison": comparison}, None
