from pathlib import Path
from tempfile import TemporaryDirectory

from docx import Document
import pytest

from claim_verification.atomic import AtomicClaim, report_segments
from claim_verification.pdf_transactions import PdfIdentityPassage, PdfPassage, PdfTransactionApproval
from provenance_search import load_layout_file
from scripts.run_atomic_verification import CaseManifest, run


@pytest.fixture
def transaction_case():
    pymupdf = pytest.importorskip("pymupdf")

    def make(root, *, amount="2.5", source="Parent Fund injected HK$2500 million capital into Example Ltd on 10 May 2024",
             recipient="Example Ltd", definition=None, identity=None, context_prefix="Support for"):
        claim_quote = f"the capital injection of HKD{amount} billion in 2024"
        entity = "EL" if identity else "Example Ltd"
        context = f"{context_prefix} {entity} includes {claim_quote}."
        word = Document()
        word.add_paragraph(context)
        word.save(root / "review.docx")
        segment, = report_segments((root / "review.docx").read_bytes(), "review.docx")
        with pymupdf.open() as pdf:
            page = pdf.new_page()
            page.insert_text((20, 90), source, fontsize=8)
            if definition:
                page.insert_text((20, 190), definition, fontsize=8)
            pdf.save(root / "issuer.pdf")
        evidence, *definitions = [item for item in load_layout_file(root / "issuer.pdf")
                                  if item.location["layout_type"] == "text_block"]
        company = None
        if definitions:
            alias, = definitions
            company = PdfPassage(evidence_id=alias.evidence_id, page=1, bbox=alias.location["bbox"],
                                 source_quote=alias.content)
        issuer_identity = None
        sources = ["issuer.pdf"]
        if identity:
            sources.append("identity.pdf")
            with pymupdf.open() as pdf:
                page = pdf.new_page()
                page.insert_text((20, 90), identity, fontsize=8)
                pdf.save(root / "identity.pdf")
            alias, = [item for item in load_layout_file(root / "identity.pdf")
                      if item.location["layout_type"] == "text_block"]
            issuer_identity = PdfIdentityPassage(
                source_file="identity.pdf", document_sha256=alias.location["document_id"], legal_name="Example Ltd",
                evidence_id=alias.evidence_id, page=1, bbox=alias.location["bbox"], source_quote=alias.content,
            )
        claim = AtomicClaim(atomic_claim_id="injection", parent_claim_id="ownership", anchor=segment.anchor,
                            quote=claim_quote, question="Capital injection", claim_type="financial_history",
                            entity=entity, period="2024", high_materiality=False,
                            numeric_claim=True, operator="=", threshold=amount)
        approval = PdfTransactionApproval(
            reviewer_id="synthetic-reviewer", claim_context=context, source_file="issuer.pdf",
            document_sha256=evidence.location["document_id"], evidence_id=evidence.evidence_id, page=1,
            bbox=evidence.location["bbox"], source_quote=evidence.content, payer="Parent Fund", recipient=recipient,
            company_definition=company, issuer_identity=issuer_identity,
        )
        return CaseManifest(case_id="synthetic", report="review.docx", sources=sources, claims=[claim],
                            transaction_approvals={"injection": approval})

    Path(".pytest-tmp").mkdir(exist_ok=True)
    with TemporaryDirectory(dir=Path(".pytest-tmp")) as directory:
        root = Path(directory)
        yield root, make


def _run(manifest, root):
    return run(manifest, root, approved_pdf_manifest_sha256=manifest.fingerprint())


def test_exact_reviewed_transaction_replays_currencies_and_leaves_an_auditable_trace(transaction_case):
    root, make = transaction_case
    manifest = make(root)
    with pytest.raises(ValueError, match="approved manifest SHA-256"):
        run(manifest, root)
    payload = _run(manifest, root)
    result, = payload["results"]
    assert (result["decision"], result["reason_code"]) == ("Verified", "transaction_comparison")
    assert result["calculation"]["observation"]["transaction_date"] == "2024-05-10"
    comparison = result["calculation"]["comparison"]
    assert (comparison["claim_value"], comparison["observed_value"]) == ("2500000000.0", "2500000000")
    assert result["calculation_trace_ids"] == (comparison["tool_run_id"],)
    assert result["calculation"] == _run(manifest, root)["results"][0]["calculation"]
    approval = manifest.transaction_approvals["injection"]
    assert result["citation_quotes"] == {approval.evidence_id: approval.source_quote}
    assert payload["metrics"]["usage"] == {"calls": 0}
    assert payload["calibration"]["supported"] is False
    unbound = manifest.model_copy(update={"transaction_approvals": {}})
    baseline = _run(unbound, root)
    assert baseline["results"][0]["reason_code"] == "numeric_binding_missing"
    assert baseline["calibration"]["supported"] is True
    assert baseline["pipeline_fingerprint"] != payload["pipeline_fingerprint"]


@pytest.mark.parametrize(("source", "reason"), [
    ("Parent Fund injected HK$2500 million capital into Subsidiary Ltd on 10 May 2024", "transaction_source_literal_mismatch"),
    ("Parent Fund injected HK$2500 million capital into Example Ltd on 10 May 2023", "transaction_period_mismatch"),
    ("Parent Fund injected HK$2500 million capital into Example Ltd on 30 February 2024", "transaction_date_invalid"),
    ("Parent Fund injected US$2500 million capital into Example Ltd on 10 May 2024", "transaction_currency_mismatch"),
    ("Parent Fund arranged HK$2500 million in new bonds for Example Ltd on 10 May 2024", "transaction_source_literal_mismatch"),
    ("Parent Fund proposed to inject HK$2500 million capital into Example Ltd on 10 May 2024", "transaction_source_literal_mismatch"),
    ("Parent Fund injected HK$2500 million capital into Example Ltd on 10 May 2024, subject to approval", "transaction_source_literal_mismatch"),
    ("Parent Fund injected HK$2501 million capital into Example Ltd on 10 May 2024", "transaction_amount_needs_review"),
])
def test_unmatched_or_nonfinal_transactions_defer_to_a_reviewer(transaction_case, source, reason):
    root, make = transaction_case
    result, = _run(make(root, source=source), root)["results"]
    assert (result["decision"], result["reason_code"]) == ("Abstain", reason)
    assert result["evidence_ids"] == () and result["citation_quotes"] == {}
    if reason == "transaction_amount_needs_review":
        assert result["calculation"]["comparison"]["status"] == "fail"
        assert result["reflection"]["review_ids"] == []


def test_transaction_approval_cannot_substitute_different_or_unanchored_source_spans(transaction_case):
    root, make = transaction_case
    manifest = make(root)
    approval = manifest.transaction_approvals["injection"]
    for field, value in (("bbox", (0, 0, 50, 50)), ("source_quote", "Parent Fund injected HK$2500 million"),
                         ("payer", "Different Fund")):
        updated = approval.model_copy(update={field: value})
        revised = manifest.model_copy(update={"transaction_approvals": {"injection": updated}})
        assert _run(revised, root)["results"][0]["decision"] == "Abstain"
    for field, value in (("claim_context", "Unanchored content"),
                         ("claim_context", approval.claim_context.removesuffix(".")),
                         ("document_sha256", "0" * 64)):
        updated = approval.model_copy(update={field: value})
        revised = manifest.model_copy(update={"transaction_approvals": {"injection": updated}})
        with pytest.raises(ValueError, match="does not match the approved source bytes"):
            _run(revised, root)


def test_reviewed_transaction_keeps_mandatory_high_materiality_reflection(transaction_case):
    root, make = transaction_case
    manifest = make(root)
    claim, = manifest.claims
    manifest = manifest.model_copy(update={"claims": [claim.model_copy(update={"high_materiality": True})]})
    payload = run(manifest, root, approved_pdf_manifest_sha256=manifest.fingerprint(), reflection=False)
    result, = payload["results"]
    assert (result["decision"], result["reason_code"]) == ("Abstain", "mandatory_reflection_disabled")


def test_reviewed_transaction_recipient_must_be_the_claim_entity_or_its_anchored_company_alias(transaction_case):
    root, make = transaction_case
    different = make(root, source="Parent Fund injected HK$2500 million capital into Subsidiary Ltd on 10 May 2024",
                     recipient="Subsidiary Ltd")
    result, = _run(different, root)["results"]
    assert (result["decision"], result["reason_code"]) == ("Abstain", "transaction_recipient_mismatch")

    source = "Parent Fund injected HK$2500 million capital into the Company on 10 May 2024"
    for name, decision in (("Subsidiary Ltd", "Abstain"), ("Example Ltd", "Verified")):
        definition = f"The consolidated financial statements of {name} ( Company )"
        manifest = make(root, source=source, recipient="the Company", definition=definition)
        payload = _run(manifest, root)
        result, = payload["results"]
        assert result["decision"] == decision
        if decision == "Verified":
            ref = manifest.transaction_approvals["injection"]
            assert result["citation_quotes"] == {ref.evidence_id: source, ref.company_definition.evidence_id: definition}


def test_reviewed_transaction_rejects_qualified_claim_and_unproven_abbreviation(transaction_case):
    root, make = transaction_case
    qualified = make(root, context_prefix="Unconfirmed support proposed for")
    result, = _run(qualified, root)["results"]
    assert (result["decision"], result["reason_code"]) == ("Abstain", "transaction_claim_scope_mismatch")
    for identity, decision in (
        ("References to \"EL\", \"Corporation\" or \"Company\" in this Annual Report mean Subsidiary Ltd.", "Abstain"),
        ("References to \"EL\", \"Corporation\" or \"Company\" in this Annual Report mean Example Ltd.", "Verified"),
    ):
        manifest = make(root, identity=identity)
        result, = _run(manifest, root)["results"]
        assert result["decision"] == decision
        if decision == "Verified":
            ref = manifest.transaction_approvals["injection"]
            assert result["citation_quotes"][ref.issuer_identity.evidence_id] == identity
