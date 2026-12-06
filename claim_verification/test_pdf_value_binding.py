"""Exercise reviewed PDF disclosure bindings through the atomic runner."""

from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory

import pytest
from docx import Document

from claim_verification.atomic import AtomicClaim, report_segments
from claim_verification.atomic_pipeline import NumericBinding
from claim_verification.financial_tools import PdfTextAnchor, PdfValueRef
from provenance_search import load_layout_file
from scripts.export_atomic_verification_web import ReviewPresentation, build_web_payload
from scripts.run_atomic_verification import CaseManifest, run


@pytest.fixture
def pdf_case():
    pymupdf = pytest.importorskip("pymupdf")
    Path(".pytest-tmp").mkdir(exist_ok=True)
    with TemporaryDirectory(dir=Path(".pytest-tmp")) as directory:
        root = Path(directory)
        filename = "year-end.pdf"
        scope = "CONSOLIDATED STATEMENT OF PROFIT OR LOSS"
        with pymupdf.open() as document:
            page = document.new_page()
            page.insert_text((55, 45), scope, fontsize=14)
            page.insert_text((55, 130), "Revenue", fontsize=10)
            for x, year, amount in ((300, "2024", "1,250"), (390, "2023", "1,100")):
                for y, text in ((95, year), (110, "HK$M"), (130, amount)):
                    width = pymupdf.get_text_length(text, fontsize=10)
                    page.insert_text((x - width, y), text, fontsize=10)
            document.save(root / filename)
            words = page.get_text("words", sort=True)

        def anchor(text, *, before_x=600):
            parts = [word for word in words if word[4] in text.split() and word[2] < before_x]
            return PdfTextAnchor(bbox=(
                min(word[0] for word in parts), min(word[1] for word in parts),
                max(word[2] for word in parts), max(word[3] for word in parts),
            ), text=text)

        source = (root / filename).read_bytes()
        row, = [item for item in load_layout_file(filename, approved_bytes=source)
                if item.location["layout_type"] == "table_row"]
        value = next(cell for cell in row.location["cells"] if cell["period"] == "2024")
        ref = PdfValueRef(
            case_id="synthetic", document_id=filename, document_sha256=sha256(source).hexdigest(),
            evidence_id=row.evidence_id, page=1, coordinate_system=row.location["coordinate_system"],
            bbox=value["bbox"], raw_value="1,250", row_label=anchor("Revenue"),
            period_header=anchor("2024"), unit_header=anchor("HK$M", before_x=320), scope_header=anchor(scope),
            entity="Example Holdings", period="FY2024", reporting_basis="consolidated", statement_version="as_reported",
            metric="Revenue", unit="currency", currency="HKD", scale=1_000_000,
        )
        other = Document()
        other.add_paragraph("What did the borrower disclose? The credit application mentions an office lease.")
        other.save(root / "application.docx")
        yield root, ref


def _manifest(root, ref, *, amount=1250, period="FY2024", quoted_entity="Example Holdings"):
    report = Document()
    report.add_paragraph(f"{quoted_entity}' {period} consolidated Revenue was HKD {amount:,} million.")
    report.save(root / "report.docx")
    segment, = report_segments((root / "report.docx").read_bytes(), "report.docx")
    claim = AtomicClaim(
        atomic_claim_id="revenue", parent_claim_id="income", anchor=segment.anchor, quote=segment.text,
        question="What did the borrower disclose?", claim_type="financial_history", entity="Example Holdings",
        period=period, reporting_basis="consolidated", high_materiality=False,
        numeric_claim=True, operator="=", threshold=amount,
    )
    manifest = CaseManifest(
        case_id="synthetic", report="report.docx", sources=[ref.document_id, "application.docx"],
        data_classification="public_or_synthetic", claims=[claim], value_refs={"revenue": ref},
        bindings={"revenue": NumericBinding(
            evidence_ids=[ref.evidence_id], value_id="revenue", unit="currency", currency="HKD", scale=1_000_000,
        )},
    )
    return CaseManifest.model_validate_json(manifest.model_dump_json())


@pytest.mark.parametrize(("amount", "decision"), [(1250, "Verified"), (1251, "Contradicted")])
def test_pdf_source_compares_report_amount_and_preserves_ranked_candidates(pdf_case, amount, decision):
    root, ref = pdf_case
    manifest = _manifest(root, ref, amount=amount)
    ranked = []
    payload = run(manifest, root, approved_pdf_manifest_sha256=manifest.fingerprint(), retrieval_results=ranked)

    result, = payload["results"]
    assert payload["complete"]
    assert result["decision"] == decision
    assert result["reason_code"] == "tool_comparison"
    assert result["evidence_ids"] == (ref.evidence_id,)
    assert len(result["calculation_trace_ids"]) == 1
    assert result["calculation"]["observation"]["raw_value"] == "1,250"
    comparison = result["calculation"]["comparison"]
    assert comparison["claim_value"] == str(amount)
    assert comparison["observed_value"] == "1250"
    assert comparison["tolerance"] == "0"
    location = payload["evidence"][ref.evidence_id]["location"]
    assert location["page"] == 1
    assert any(tuple(cell["bbox"]) == ref.bbox for cell in location["cells"])
    assert ranked[0]["query_id"] == "revenue"
    assert ranked[0]["candidates"] == ["application-p1"]
    assert ranked[0]["counter_candidates"] == (result["reflection"] or {}).get("counter_evidence_ids", [])
    if result["reflection"]:
        assert result["reflection"]["assessed_counter_ids"] == []


@pytest.mark.parametrize(("change", "reason"), [
    ("value", "pdf_cell_mismatch"),
    ("row", "pdf_anchor_text_mismatch"),
    ("period", "pdf_period_mismatch"),
    ("scope", "pdf_scope_mismatch"),
    ("unit", "pdf_unit_mismatch"),
    ("bbox", "pdf_cell_mismatch"),
    ("sha256", "document_fingerprint_mismatch"),
])
def test_pdf_binding_rejects_mismatched_source_or_anchors(pdf_case, change, reason):
    root, ref = pdf_case
    changes = {
        "value": {"raw_value": "1,251"},
        "row": {"row_label": ref.row_label.model_copy(update={"text": "Operating profit"})},
        "period": {"period": "FY2023"},
        "scope": {"scope_header": ref.period_header},
        "unit": {"unit_header": ref.period_header},
        "bbox": {"bbox": tuple(point + 1 for point in ref.bbox)},
        "sha256": {"document_sha256": "0" * 64},
    }
    ref = ref.model_copy(update=changes[change])
    manifest = _manifest(root, ref, period=ref.period)
    payload = run(manifest, root, approved_pdf_manifest_sha256=manifest.fingerprint())

    result, = payload["results"]
    assert (result["decision"], result["reason_code"]) == ("Abstain", reason)
    assert result["calculation"] is None
    assert payload["evidence"] == {}


def test_pdf_binding_requires_the_entity_in_the_report_quote(pdf_case):
    root, ref = pdf_case
    manifest = _manifest(root, ref, quoted_entity="Another Holdings")
    payload = run(manifest, root, approved_pdf_manifest_sha256=manifest.fingerprint())

    result, = payload["results"]
    assert (result["decision"], result["reason_code"]) == ("Abstain", "pdf_claim_scope_mismatch")
    assert result["calculation"] is None


@pytest.mark.parametrize(("source_text", "quote", "amount", "reason"), [
    ("An associate of Example Holdings reported that its FY2024 consolidated Revenue was HKD 1,250 million.",
     None, 1250, "numeric_quote_scope_mismatch"),
    ("Example Holdings 的聯營公司於2024年綜合 Revenue 為 1,251 百萬港元。",
     None, 1251, "numeric_quote_scope_mismatch"),
    ("We dispute the assertion that Example Holdings' FY2024 consolidated Revenue was HKD 1,250 million.",
     "Example Holdings' FY2024 consolidated Revenue was HKD 1,250 million.",
     1250, "numeric_quote_context_incomplete"),
])
def test_native_pdf_binding_abstains_when_quote_misstates_the_context(pdf_case, source_text, quote, amount, reason):
    pymupdf = pytest.importorskip("pymupdf")
    root, ref = pdf_case
    manifest = _manifest(root, ref, amount=amount)
    filename = "report.pdf"
    with pymupdf.open() as document:
        page = document.new_page()
        page.insert_text((40, 80), source_text, fontname="china-t" if "聯營" in source_text else "helv", fontsize=8)
        document.save(root / filename)
    segment, = report_segments((root / filename).read_bytes(), filename)
    claim, = manifest.claims
    claim = claim.model_copy(update={"anchor": segment.anchor, "quote": quote or segment.text})
    manifest = manifest.model_copy(update={"report": filename, "claims": [claim]})

    result, = run(manifest, root, approved_pdf_manifest_sha256=manifest.fingerprint())["results"]

    assert (result["decision"], result["reason_code"]) == ("Abstain", reason)
    assert result["calculation"] is None


def test_pdf_source_binding_abstains_when_value_is_unpainted(pdf_case):
    pymupdf = pytest.importorskip("pymupdf")
    root, ref = pdf_case
    path = root / ref.document_id
    with pymupdf.open(path) as document:
        page = document[0]
        raster = page.get_pixmap()
    with pymupdf.open() as document:
        page = document.new_page()
        page.insert_image(page.rect, pixmap=raster)
        page.insert_text((55, 45), ref.scope_header.text, fontsize=14)
        page.insert_text((55, 130), "Revenue", fontsize=10)
        for x, year, amount in ((300, "2024", "1,250"), (390, "2023", "1,100")):
            for y, text in ((95, year), (110, "HK$M"), (130, amount)):
                width = pymupdf.get_text_length(text, fontsize=10)
                page.insert_text((x - width, y), text, fontsize=10, render_mode=3 if text == "1,250" else 0)
        payload = document.tobytes()
    path.write_bytes(payload)
    ref = ref.model_copy(update={"document_sha256": sha256(payload).hexdigest()})
    manifest = _manifest(root, ref)

    result, = run(manifest, root, approved_pdf_manifest_sha256=manifest.fingerprint())["results"]

    assert (result["decision"], result["reason_code"]) == ("Abstain", "pdf_anchor_text_not_visible")
    assert result["calculation"] is None


def test_pdf_bindings_require_the_approved_manifest_digest(pdf_case):
    root, ref = pdf_case
    manifest = _manifest(root, ref)
    with pytest.raises(ValueError, match="approved manifest SHA-256"):
        run(manifest, root)
    with pytest.raises(ValueError, match="approved manifest SHA-256"):
        run(manifest, root, approved_pdf_manifest_sha256="0" * 64)


def test_static_export_replays_the_disclosed_value(pdf_case):
    root, ref = pdf_case
    manifest = _manifest(root, ref)
    prediction = run(manifest, root, approved_pdf_manifest_sha256=manifest.fingerprint())
    exported = build_web_payload(manifest, prediction, root)
    claim, = exported["claims"]
    assert claim["evidence"] == [{"evidence_id": ref.evidence_id, "support_relation": "disclosed_value"}]
    assert exported["evidence"][ref.evidence_id]["url"] == "sources/year-end.pdf#page=1"

    prediction["results"][0]["calculation"]["comparison"]["observed_value"] = "1251"
    with pytest.raises(ValueError, match="PDF comparison must replay"):
        build_web_payload(manifest, prediction, root)


def test_static_export_links_reviewed_claims_and_evidence_to_separate_originals(pdf_case):
    root, ref = pdf_case
    manifest = _manifest(root, ref).model_copy(update={"sources": [ref.document_id]})
    prediction = run(manifest, root, approved_pdf_manifest_sha256=manifest.fingerprint())
    rating_url = "https://rating.example/report.pdf"
    issuer_url = "https://issuer.example/disclosures.pdf"
    presentation = ReviewPresentation.model_validate({
        "report_origin": {
            "kind": "Issuer credit rating report", "title": "Example Holdings",
            "issuer_url": rating_url, "date": "2025-10-17",
        },
        "claim_selection": "One selected statement",
        "claim_pages": {"revenue": 2},
        "publisher_sources": {ref.document_id: issuer_url},
    })

    exported = build_web_payload(manifest, prediction, root, presentation=presentation)

    assert exported["display_language"] == "en"
    assert exported["report"]["download_url"] == rating_url
    assert exported["workflow"]["claim_anchors"] == {"revenue": {"page": 2, "url": rating_url + "#page=2"}}
    assert exported["workflow"]["reviewed_claims"] == 1
    assert exported["evidence"][ref.evidence_id]["url"] == issuer_url + "#page=1"
    assert exported["sources"] == [{
        "file_name": ref.document_id, "url": issuer_url, "sha256": ref.document_sha256,
    }]
    with pytest.raises(ValueError, match="publisher page for each selected claim"):
        build_web_payload(manifest, prediction, root, presentation=presentation.model_copy(update={"claim_pages": {}}))


def test_review_handoff_keeps_screened_candidates_out_of_citations(pdf_case):
    root, ref = pdf_case
    manifest = _manifest(root, ref).model_copy(update={"value_refs": {}, "bindings": {}})
    application = Document(root / "application.docx")
    application.paragraphs[0].add_run(" Reviewer email finance-person@example.test.")
    application.save(root / "application.docx")
    handoffs = []

    prediction = run(manifest, root, review_handoffs=handoffs)

    result, = prediction["results"]
    assert result["decision"] == "Abstain"
    assert result["evidence_ids"] == ()
    assert prediction["evidence"] == {}
    handoff, = handoffs
    assert handoff["claim_id"] == "revenue"
    assert handoff["reason_code"] == "numeric_binding_missing"
    assert handoff["claim_anchor"] == result["anchor"]
    candidate, = handoff["candidates_for_review"]
    assert candidate["rank"] == 1
    assert candidate["source_file"] == "application.docx"
    assert candidate["location"] == {"paragraph": 1}
    assert "[EMAIL]" in candidate["excerpt"]
    assert "finance-person@example.test" not in candidate["excerpt"]
