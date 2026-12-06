import hashlib
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory

from docx import Document
import pytest

from claim_verification.atomic import AtomicClaim, PdfReportAnchor, numeric_literal_matches, report_segments
from scripts.run_atomic_verification import CaseManifest, run


@pytest.fixture
def rating_pdf():
    pymupdf = pytest.importorskip("pymupdf")
    with pymupdf.open() as document:
        page = document.new_page()
        page.insert_text((240, 55), "Amount\n($ millions)")
        page.insert_text((50, 110), "Class A1-SU Notes     107.00     6m Term SOFR + 1.35%")
        page.insert_text((50, 145), "Class A1 Notes        209.50     6m Term SOFR + 1.40%")
        page = document.new_page()
        page.insert_text((50, 110), "Class A1-SU Notes     107.00     6m Term SOFR + 1.35%")
        page.set_rotation(90)
        return document.tobytes()


def _rating_claim(anchor, *, quote="107.00"):
    return AtomicClaim(
        atomic_claim_id="a1su", parent_claim_id="amounts", anchor=anchor, quote=quote,
        question="What amount appears for Class A1-SU?", claim_type="financial_history",
        entity="Example Issuer", numeric_claim=True, operator="=", threshold="107.00",
        high_materiality=False,
    )


def test_native_pdf_preserves_exact_rows_units_and_unrotated_page_anchors(rating_pdf):
    units, first, second, rotated = report_segments(rating_pdf, "rating.PDF")
    assert units.text == "Amount\n($ millions)"
    assert first.text == "Class A1-SU Notes     107.00     6m Term SOFR + 1.35%"
    assert second.text == "Class A1 Notes        209.50     6m Term SOFR + 1.40%"
    assert "$ millions" not in first.text
    assert first.anchor.document_sha256 == hashlib.sha256(rating_pdf).hexdigest()
    assert (first.anchor.page, first.anchor.block) == (1, 2)
    assert (rotated.anchor.page, rotated.anchor.block) == (2, 1)
    assert first.anchor.bbox == rotated.anchor.bbox
    assert first.anchor != rotated.anchor
    assert isinstance(PdfReportAnchor.model_validate_json(first.anchor.model_dump_json()), PdfReportAnchor)
    assert not numeric_literal_matches(_rating_claim(first.anchor), unit="currency", currency="USD", scale=1_000_000)


def test_native_pdf_requires_a_pinned_manifest_and_a_matching_exact_anchor(rating_pdf):
    units, first, second, _ = report_segments(rating_pdf, "rating.pdf")
    Path(".pytest-tmp").mkdir(exist_ok=True)
    with TemporaryDirectory(dir=Path(".pytest-tmp")) as directory:
        root = Path(directory)
        (root / "rating.pdf").write_bytes(rating_pdf)
        source = Document()
        source.add_paragraph("Sample issuer evidence")
        source.save(root / "source.docx")
        case = CaseManifest(case_id="synthetic", report="rating.pdf", sources=["source.docx"],
                            claims=[_rating_claim(first.anchor)], data_classification="public_or_synthetic")
        case = CaseManifest.model_validate_json(case.model_dump_json())
        with pytest.raises(ValueError, match="approved manifest SHA-256"):
            run(case, root)
        with pytest.raises(ValueError, match="local text case"):
            run(case, root, approved_pdf_manifest_sha256=case.fingerprint(), model_for=lambda _: pytest.fail("remote model"))
        prediction = run(case, root, approved_pdf_manifest_sha256=case.fingerprint())
        assert prediction["metrics"]["usage"] == {"calls": 0}
        result, = prediction["results"]
        assert result["anchor"] == first.anchor.model_dump(mode="json")
        assert (result["decision"], result["reason_code"]) == ("Abstain", "numeric_binding_missing")
        (root / "copy.pdf").write_bytes(rating_pdf)
        duplicate_source = case.model_copy(update={"sources": ["copy.pdf"]})
        with pytest.raises(ValueError, match="independent supporting source"):
            run(duplicate_source, root, approved_pdf_manifest_sha256=duplicate_source.fingerprint())
        for claim in (
            _rating_claim(second.anchor),
            _rating_claim(units.anchor),
            _rating_claim(first.anchor, quote="Class A1-SU Notes     107.00 ($ millions)"),
            _rating_claim(first.anchor.model_copy(update={"bbox": (30, 30, 40, 40)})),
            _rating_claim(first.anchor.model_copy(update={"document_sha256": "0" * 64})),
        ):
            mismatch = case.model_copy(update={"claims": [claim]})
            with pytest.raises(ValueError, match="does not match the reviewed source anchor"):
                run(mismatch, root, approved_pdf_manifest_sha256=mismatch.fingerprint())


def test_native_pdf_with_blank_or_image_only_page_fails_closed():
    pymupdf = pytest.importorskip("pymupdf")
    with pymupdf.open() as document:
        page = document.new_page()
        page.insert_text((20, 20), "Native reviewable text")
        document.new_page()
        with pytest.raises(ValueError, match="page 2 has no reviewable native text"):
            report_segments(document.tobytes(), "mixed.pdf")


def test_scanned_report_cannot_anchor_an_invisible_ocr_amount():
    pymupdf = pytest.importorskip("pymupdf")
    visible = "FY2024 Consolidated Revenue was HKD 1,251 million."
    hidden = "FY2024 Consolidated Revenue was HKD 1,250 million."
    with pymupdf.open() as document:
        page = document.new_page()
        page.insert_text((50, 120), visible)
        image = page.get_pixmap()
    with pymupdf.open() as document:
        page = document.new_page()
        page.insert_image(page.rect, pixmap=image)
        before = page.get_pixmap().samples
        page.insert_text((50, 120), hidden, render_mode=3)
        assert page.get_pixmap().samples == before
        assert hidden in page.get_text()
        with pytest.raises(ValueError, match="page 1 has no reviewable native text"):
            report_segments(document.tobytes(), "scanned.pdf")

        page.insert_text((50, 50), "Visible native title")
        segment, = report_segments(document.tobytes(), "mixed.pdf")
        assert segment.text == "Visible native title"


def test_docx_report_anchor_json_schema_and_mapping_are_preserved():
    document = Document()
    document.add_paragraph("Narrative")
    table = document.add_table(rows=1, cols=1)
    table.cell(0, 0).text = "Table value"
    payload = BytesIO()
    document.save(payload)
    raw = payload.getvalue()
    paragraph, cell = report_segments(raw, "report.docx")
    common = {"filename": "report.docx", "document_sha256": hashlib.sha256(raw).hexdigest()}
    assert paragraph.anchor.model_dump() == {**common, "paragraph": 1, "table": None, "row": None, "column": None}
    assert cell.anchor.model_dump() == {**common, "paragraph": None, "table": 1, "row": 1, "column": 1}
