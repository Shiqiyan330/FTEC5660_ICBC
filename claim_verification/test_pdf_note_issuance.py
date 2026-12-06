from decimal import Decimal
import re

import pytest

from claim_verification.atomic import AtomicClaim, report_segments
from claim_verification.atomic_pipeline import NumericBinding
from claim_verification.pdf_note_issuance import (
    PdfNoteIssuanceApproval,
    PdfNoteReportPassage,
    PdfNoteSourcePassage,
    compare_note_issuance,
)
from provenance_search import load_layout_file
from provenance_search.models import Evidence
from provenance_search.note_evidence import supplement_note_evidence
from scripts.run_atomic_verification import CaseManifest, run


@pytest.fixture
def issuance_pdfs():
    pymupdf = pytest.importorskip("pymupdf")
    entity = "Sample Issuer Limited"
    terms_issuer = f"Issuer\n{entity}"
    font = "cour"
    size = 9
    report_row_label = "Class A1-SU Notes        Aaa (sf)"
    source_row_label = "A1-SU"

    def make(*, rating="107.00", principal="107.0", terms_currency="US$", rating_unit="$ millions",
             issuer=entity, issue_date="11 September 2024", completion_date="11 September 2024",
             completion_verb="completed", completion_total="316.5", amount_label="Amount", include_currency=True,
             intervening_unit=False, intervening_source_unit=False):
        def row_prefix(label, width):
            return label.ljust(width)

        def heading_x(label, width):
            return 90 + pymupdf.get_text_length(row_prefix(label, width), fontname=font, fontsize=size)

        report_quote = row_prefix(report_row_label, 40) + rating
        source_row = row_prefix(source_row_label, 23) + principal + "     Aaa (sf)"
        terms_issue = f"Issue Date\n{issue_date}\nIssuance Size\n{terms_currency}316.5 million\nClasses of Note\nClass\nPrincipal"
        terms_unit = f"{amount_label}\n({terms_currency} Mn)"
        certificate_text = (
            f"On {completion_date}, the Issuer, via {issuer} (a special purpose vehicle established "
            f"for the ILBS issuance), {completion_verb} a publicly rated securitisation transaction which consists "
            "of multiple classes of U.S. dollar-denominated ILBS Notes backed by the cash flows from a "
            "diversified portfolio of projects and infrastructure loans across multiple geographies and sectors, "
            f"with an issuance size of U.S.${completion_total} million."
        )
        report_currency = "Both the loans and the notes are denominated in US dollars."

        with pymupdf.open() as pdf:
            page = pdf.new_page()
            page.insert_text((90, 40), entity, fontsize=size, fontname=font)
            page.insert_text((90, 70), "Exhibit 1\nDefinitive ratings", fontsize=size, fontname=font)
            page.insert_text((heading_x(report_row_label, 40) - 21, 110),
                             f"Amount\n({rating_unit})", fontsize=size, fontname=font)
            if intervening_unit:
                page.insert_text((heading_x(report_row_label, 40) - 21, 174),
                                 "Amount (thousands)", fontsize=6, fontname=font)
            page.insert_text((30, 140), "Closing date\n11 September 2024", fontsize=size, fontname=font)
            page.insert_text((90, 193), report_quote + "      6m Term SOFR + 1.35%", fontsize=size, fontname=font)
            page.insert_text((90, 213), row_prefix("Class A1 Notes        Aaa (sf)", 40) + "209.50",
                             fontsize=size, fontname=font)
            page = pdf.new_page()
            page.insert_text((90, 40), report_currency, fontsize=size, fontname=font)
            report = pdf.tobytes()

        with pymupdf.open() as pdf:
            page = pdf.new_page()
            page.insert_text((90, 40), terms_issuer, fontsize=size, fontname=font)
            page.insert_text((90, 85), terms_issue, fontsize=size, fontname=font)
            page.insert_text((heading_x(source_row_label, 23) - 10, 190), terms_unit, fontsize=size, fontname=font)
            if intervening_source_unit:
                page.insert_text((heading_x(source_row_label, 23) - 10, 213), "Balance (HK$ thousands)",
                                 fontsize=6, fontname=font)
            page.insert_text((90, 237), source_row, fontsize=size, fontname=font)
            page.insert_text((90, 258), row_prefix("A1", 23) + "209.5     Aaa (sf)", fontsize=size, fontname=font)
            annex = pdf.tobytes()

        with pymupdf.open() as pdf:
            page = pdf.new_page()
            assert page.insert_textbox((80, 50, 520, 150), certificate_text, fontsize=size, fontname=font) >= 0
            certificate = pdf.tobytes()

        sources = {"terms.pdf": annex, "completion.pdf": certificate}
        evidence = {
            item.evidence_id: item.to_dict() for filename, document in sources.items()
            for item in load_layout_file(filename, approved_bytes=document) if item.location["layout_type"] == "text_block"
        }
        segments = report_segments(report, "rating.pdf")

        def report_passage(prefix):
            segment, = [item for item in segments if item.text.startswith(prefix)]
            return PdfNoteReportPassage(anchor=segment.anchor, source_quote=segment.text)

        def source_passage(prefix, excerpt=None):
            entry, = [item for item in evidence.values() if item["content"].startswith(prefix)]
            location = entry["location"]
            return PdfNoteSourcePassage(
                evidence_id=entry["evidence_id"], source_file=entry["source_file"], document_sha256=location["document_id"],
                page=location["page"], bbox=location["bbox"], source_quote=excerpt or entry["content"],
            )

        def bbox(data, word):
            with pymupdf.open(stream=data, filetype="pdf") as pdf:
                cell, = [item for item in pdf[0].get_text("words") if item[4] == word]
            return tuple(round(coordinate, 3) for coordinate in cell[:4])

        claim = AtomicClaim(
            atomic_claim_id="first-tranche", parent_claim_id="ratings-table", anchor=report_passage(report_quote).anchor,
            quote=report_quote, question="What was the issuance amount of Class A1-SU notes?",
            claim_type="financial_history", entity=entity, period="2024-09-11", reporting_basis="published issuance principal",
            numeric_claim=True, operator="=", threshold=rating.replace(",", ""), high_materiality=False,
        )
        approval = PdfNoteIssuanceApproval(
            reviewer_id="synthetic-reviewer", report_issuer=report_passage(entity),
            report_caption=report_passage("Exhibit 1"), report_unit=report_passage("Amount\n"),
            report_closing=report_passage("Closing date"),
            report_currency=report_passage("Both the loans") if include_currency else None,
            report_amount_bbox=bbox(report, rating), source_issuer=source_passage("Issuer", entity),
            source_issue_date=source_passage("Issue Date"), source_unit=source_passage(amount_label),
            source_issuance=source_passage(source_row_label), source_amount_bbox=bbox(annex, principal),
            source_closing=source_passage("On "),
        )
        return claim, approval, segments, evidence, {"report_bytes": report, "pdf_sources": sources}

    return make


def _compare(case):
    claim, approval, segments, evidence, originals = case
    return compare_note_issuance(claim, approval, iter(segments), evidence, **originals)


def test_same_issuance_produces_a_trace_with_independent_source_locators(issuance_pdfs):
    case = issuance_pdfs()
    trace, failure = _compare(case)
    assert failure is None
    assert trace["operation"] == "note_issuance_amount_comparison"
    assert trace["observation"]["note_class"] == "Class A1-SU"
    assert trace["observation"]["closing_date"] == "2024-09-11"
    assert trace["comparison"]["status"] == "pass"
    assert trace["comparison"]["matches"] is True
    assert Decimal(trace["comparison"]["observed_value"]) == Decimal("107000000")
    assert re.fullmatch("[a-f0-9]{64}", trace["comparison"]["tool_run_id"])
    assert {entry["source_file"] for entry in trace["source_locators"]} == {"terms.pdf", "completion.pdf"}
    assert _compare(case) == (trace, None)

    mismatch, failure = _compare(issuance_pdfs(principal="106.9"))
    assert failure is None
    assert mismatch["comparison"]["status"] == "fail"
    assert mismatch["comparison"]["matches"] is False
    assert Decimal(mismatch["comparison"]["difference"]) == Decimal("-100000")


@pytest.mark.parametrize(("changes", "reason"), [
    ({"include_currency": False}, "note_issuance_report_currency_missing"),
    ({"rating_unit": "$ thousands"}, "note_issuance_report_unit_mismatch"),
    ({"intervening_unit": True}, "note_issuance_report_unit_ambiguous"),
    ({"intervening_source_unit": True}, "note_issuance_source_unit_ambiguous"),
    ({"terms_currency": "HK$"}, "note_issuance_source_currency_mismatch"),
    ({"issue_date": "10 September 2024"}, "note_issuance_source_issue_date_mismatch"),
    ({"completion_date": "10 September 2024"}, "note_issuance_source_closing_mismatch"),
    ({"completion_verb": "proposed to complete"}, "note_issuance_source_closing_missing"),
    ({"issuer": "Other Issuer Limited"}, "note_issuance_issuer_mismatch"),
    ({"completion_total": "315.5"}, "note_issuance_source_total_mismatch"),
    ({"amount_label": "Balance at 31 December"}, "note_issuance_source_unit_mismatch"),
])
def test_unproven_scope_never_produces_an_amount_mismatch(issuance_pdfs, changes, reason):
    assert _compare(issuance_pdfs(**changes)) == (None, reason)


def test_original_pdf_word_and_quote_checks_reject_rebinding(issuance_pdfs):
    claim, approval, segments, evidence, originals = issuance_pdfs()
    clause = approval.source_issuance
    original = evidence[clause.evidence_id]
    replacement = {**original, "content": original["content"].replace("107.0", "107.7")}
    tampered = clause.model_copy(update={"source_quote": replacement["content"]})
    changed = approval.model_copy(update={"source_issuance": tampered})
    assert _compare((claim, changed, segments, {**evidence, clause.evidence_id: replacement}, originals)) == (
        None, "note_issuance_source_locator_mismatch",
    )

    adjacent, = [item for item in evidence.values() if item["content"].startswith("A1 ")]
    next_row = clause.model_copy(update={
        "evidence_id": adjacent["evidence_id"], "source_quote": adjacent["content"],
        "bbox": tuple(adjacent["location"]["bbox"]),
    })
    changed = approval.model_copy(update={"source_issuance": next_row})
    assert _compare((claim, changed, segments, evidence, originals)) == (None, "note_issuance_source_class_mismatch")

    changed = approval.model_copy(update={"report_amount_bbox": approval.report_amount_bbox[:2] + (409, 440)})
    assert _compare((claim, changed, segments, evidence, originals)) == (None, "note_issuance_report_amount_mismatch")

    altered = claim.model_copy(update={"quote": claim.quote.replace("107.00", "1.35%"), "threshold": Decimal("1.35")})
    assert _compare((altered, approval, segments, evidence, originals)) == (None, "note_issuance_claim_literal_mismatch")

    wrong_bytes = {**originals, "pdf_sources": {**originals["pdf_sources"], "terms.pdf": b"tampered"}}
    assert _compare((claim, approval, segments, evidence, wrong_bytes)) == (None, "note_issuance_document_mismatch")


def test_local_runner_keeps_approval_and_high_materiality_gates(issuance_pdfs, tmp_path):
    claim, approval, _, _, originals = issuance_pdfs()
    (tmp_path / "rating.pdf").write_bytes(originals["report_bytes"])
    for name, payload in originals["pdf_sources"].items():
        (tmp_path / name).write_bytes(payload)
    claim = claim.model_copy(update={"high_materiality": True})
    manifest = CaseManifest(
        case_id="synthetic-onboarded-issuance", report="rating.pdf", sources=list(originals["pdf_sources"]),
        data_classification="public_or_synthetic", claims=[claim], note_issuance_approvals={claim.atomic_claim_id: approval},
    )
    with pytest.raises(ValueError, match="approved manifest SHA-256"):
        run(manifest, tmp_path)
    digest = manifest.fingerprint()
    retrieval = []
    result = run(manifest, tmp_path, approved_pdf_manifest_sha256=digest, reflection=False, retrieval_results=retrieval)
    [outcome] = result["results"]
    assert result["metrics"]["usage"] == {"calls": 0}
    assert (outcome["decision"], outcome["reason_code"]) == ("Abstain", "mandatory_reflection_disabled")
    assert retrieval[0]["candidates"]

    incompatible = manifest.model_copy(update={"bindings": {
        claim.atomic_claim_id: NumericBinding(evidence_ids=[approval.source_issuance.evidence_id], unit="currency"),
    }})
    with pytest.raises(ValueError, match="exclusively"):
        run(incompatible, tmp_path, approved_pdf_manifest_sha256=incompatible.fingerprint())


def test_note_probe_keeps_the_row_and_unit_together_under_a_candidate_cap():
    def entry(identifier, content, bbox, source_type="pdf"):
        return Evidence(identifier, content, "terms.pdf", source_type, {
            "document_id": "sample", "page": 1, "layout_type": "text_block", "bbox": bbox,
        })

    issuer = entry("issuer", "Issuer\nSample Issuer Limited", (20, 20, 30, 30))
    context = entry("date", "Issue Date\n01 September 2024\nClasses of Note\nClass Principal", (20, 40, 30, 50))
    unit = entry("unit", "Amount (US$ Mn)", (120, 80, 150, 100))
    principal = entry("principal", "A1-SU\n107.0\nAaa (sf)\nA1\n209.5\nAaa (sf)", (70, 130, 220, 180))
    filler = [entry(f"t{index}", "workbook row", (20, 20, 30, 30), source_type="table") for index in range(5)]
    evidence = [issuer, context, unit, principal, *filler]
    query = {"issuer": "Sample Issuer Limited", "issue_date": "1 September 2024", "note_class": "A1"}

    def recover(candidates, *, indexed=evidence, top_k=7):
        return supplement_note_evidence([item.to_dict() for item in candidates], indexed, **query, top_k=top_k)

    original = [context, *filler]
    assert recover(original) == [item.to_dict() for item in original]
    assert [item["evidence_id"] for item in recover([context])] == ["date", "principal", "unit"]
    recovered = recover([context, *filler[:4], principal, filler[4]], top_k=8)
    assert [item["evidence_id"] for item in recovered] == ["date", "t0", "t1", "t2", "t3", "principal", "t4", "unit"]
    assert recovered[5]["location"]["retrieval"]["note_evidence_probe"] == "principal"
    assert recovered[7]["location"]["retrieval"]["note_evidence_probe"] == "amount_unit"
    assert "retrieval" not in principal.location

    intervening = entry("other-unit", "Amount (HK$ thousands)", (117, 105, 165, 122))
    assert recover([context], indexed=[*evidence, intervening]) == [context.to_dict()]
    assert recover([context], indexed=[issuer, context, unit, entry(
        "other-class", "A1-SU\n107.0\nAaa (sf)", principal.location["bbox"],
    )]) == [context.to_dict()]
