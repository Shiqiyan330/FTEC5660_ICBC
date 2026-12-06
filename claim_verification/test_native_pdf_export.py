import json
from decimal import Decimal
from hashlib import sha256
from pathlib import Path
from unittest import SkipTest, TestCase

from scripts.export_atomic_verification_web import (
    OverallConclusion,
    ReportOrigin,
    ReviewPresentation,
    build_web_payload,
)
from scripts.run_atomic_verification import CaseManifest

try:
    import pymupdf
except ImportError:
    pymupdf = None

from claim_verification.atomic import report_segments
from provenance_search.layout import has_unreadable_font_encoding, load_layout_file
from scripts.run_atomic_verification import CaseManifest, _case_evidence, _index_record


class NativePdfDueDiligenceTests(TestCase):
    def setUp(self) -> None:
        if pymupdf is None:
            raise SkipTest("pymupdf is not installed")
        self.tmp_dir = Path(".pytest-tmp/test_native_pdf_export")
        self.tmp_dir.mkdir(parents=True, exist_ok=True)

    def test_unreadable_font_encoding_detector(self) -> None:
        clean = "截至 2026 年 6 月 30 日，货币资金余额为 34,254.82 万元，营业收入 62,363.55 万元。"
        garbled = "".join(chr(0xE001 + (i % 40)) for i in range(60)) + "\x03\x04\x05\x06\x07\x08" * 5
        self.assertFalse(has_unreadable_font_encoding(clean))
        self.assertTrue(has_unreadable_font_encoding(garbled))

    def test_native_pdf_export_includes_rects_and_overall_conclusion(self) -> None:
        pdf_path = self.tmp_dir / "sample_dd_report.pdf"
        src_path = self.tmp_dir / "sample_source.pdf"

        doc = pymupdf.open()
        page = doc.new_page(width=595, height=842)
        quote = "HKMC recorded a capital adequacy ratio of 19.9% in 2024."
        page.insert_text((50, 120), "Credit Assessment Report", fontsize=14)
        page.insert_text((50, 160), quote, fontsize=11)
        pdf_bytes = doc.tobytes()
        doc.close()
        pdf_path.write_bytes(pdf_bytes)

        sdoc = pymupdf.open()
        spage = sdoc.new_page(width=595, height=842)
        spage.insert_text((50, 100), "Consolidated Statements 2024", fontsize=12)
        spage.insert_text((50, 130), "Unit: HKD Million  31 December 2024", fontsize=10)
        spage.insert_text((50, 160), "Revenue  12,345.67", fontsize=10)
        src_bytes = sdoc.tobytes()
        sdoc.close()
        src_path.write_bytes(src_bytes)

        segs = report_segments(pdf_bytes, "sample_dd_report.pdf")
        target_seg = next(s for s in segs if "19.9%" in s.text)

        from case_security import CasePolicy
        policy = CasePolicy("test-native-pdf", self.tmp_dir, ["sample_dd_report.pdf", "sample_source.pdf"])
        ev_items = list(_case_evidence({"sample_source.pdf": src_bytes}, policy))
        target_ev = next(item for item in ev_items if "12,345.67" in item.content or "Revenue" in item.content)

        manifest = CaseManifest(
            case_id="test-native-pdf",
            report="sample_dd_report.pdf",
            sources=["sample_source.pdf"],
            data_classification="public_or_synthetic",
            claims=[
                {
                    "atomic_claim_id": "claim-car",
                    "parent_claim_id": "capital",
                    "anchor": target_seg.anchor.model_dump(mode="json"),
                    "quote": quote,
                    "question": "Did HKMC record 19.9% CAR in 2024?",
                    "claim_type": "derived_ratio",
                    "entity": "HKMC",
                    "period": "2024",
                    "reporting_basis": "consolidated",
                    "high_materiality": True,
                }
            ],
        )

        raw_pred = {
            "schema_version": "2.0",
            "case_id": "test-native-pdf",
            "report": "sample_dd_report.pdf",
            "complete": True,
            "document_sha256": {
                "sample_dd_report.pdf": sha256(pdf_bytes).hexdigest(),
                "sample_source.pdf": sha256(src_bytes).hexdigest(),
            },
            "manifest_sha256": manifest.fingerprint(),
            "results": [
                {
                    "atomic_claim_id": "claim-car",
                    "parent_claim_id": "capital",
                    "quote": quote,
                    "anchor": target_seg.anchor.model_dump(mode="json"),
                    "decision": "Verified",
                    "reason_code": "located_support",
                    "reason": "Confirmed at p.1.",
                    "evidence_ids": [target_ev.evidence_id],
                    "calculation_trace_ids": [],
                    "calculation": None,
                    "reflection": None,
                    "high_materiality": True,
                    "citation_quotes": {target_ev.evidence_id: target_ev.content},
                }
            ],
            "evidence": {
                target_ev.evidence_id: _index_record(target_ev.to_dict()),
            },
            "metrics": {
                "evidence_index_units": len(ev_items),
                "index_channel_failures": {},
                "prepare_ms": 10.0,
                "claim_ms": [5.0],
                "usage": {
                    "calls": 1,
                    "prompt_tokens": 120,
                    "completion_tokens": 40,
                    "reserved_cny": "0.01",
                    "budget_denials": 0,
                    "reported_models": {"deepseek-flash": 1},
                },
            },
        }
        pred_path = self.tmp_dir / "pred.json"
        pred_path.write_text(json.dumps(raw_pred), encoding="utf-8")

        pres = ReviewPresentation(
            report_origin=ReportOrigin(
                kind="Credit Assessment PDF",
                title="Public Credit PDF",
                issuer_url="https://example.org/credit-report",
                date="2026-12-06",
            ),
            claim_selection="1 sampled ratio claim from synthetic credit PDF.",
            claim_pages={"claim-car": 1},
            publisher_sources={"sample_source.pdf": "https://example.org/source.pdf"},
            display_language="en",
            overall_conclusion=OverallConclusion(
                verdict="VERIFIED FOR CREDIT COMMITTEE",
                summary="All sampled capital ratios verified against consolidated filings.",
                key_findings=["CAR of 19.9% verified."],
                risk_flags=[],
                approval_recommendation="Approve with standard monitoring.",
            ),
        )

        payload = build_web_payload(
            manifest,
            raw_pred,
            self.tmp_dir,
            presentation=pres,
        )
        self.assertEqual(payload["report"]["file_type"], "pdf")
        self.assertEqual(payload["report"]["pdf_url"], "sources/sample_dd_report.pdf")
        self.assertIn("1", payload["report"]["page_sizes"])
        self.assertEqual(payload["overall_conclusion"]["verdict"], "VERIFIED FOR CREDIT COMMITTEE")
        anchor = payload["claims"][0]["report_anchor"]
        self.assertEqual(anchor["page"], target_seg.anchor.page)
        self.assertTrue(len(anchor["rects"]) >= 1)

        self.assertEqual(payload["claims"][0]["status"], "Verified")
        self.assertIn("19.9%", payload["claims"][0]["content"])
        # Also verify PDF table reader works cleanly with shared table-wide unit header
        cn_pdf = self.tmp_dir / "sample_cn_bs.pdf"
        cdoc = pymupdf.open()
        cpage = cdoc.new_page(width=595, height=842)
        cpage.insert_text((240, 80), "Consolidated Balance Sheet", fontsize=12)
        cpage.insert_text((400, 96), "Unit: HKD", fontsize=10)
        cols = [50, 290, 420, 540]
        ys = [105, 130, 155, 180]
        for x in cols:
            cpage.draw_line((x, ys[0]), (x, ys[-1]))
        for y in ys:
            cpage.draw_line((cols[0], y), (cols[-1], y))
        cpage.insert_text((60, 122), "Item", fontsize=10)
        cpage.insert_text((320, 122), "2026", fontsize=10)
        cpage.insert_text((450, 122), "2025", fontsize=10)
        cpage.insert_text((60, 147), "Cash and equivalents", fontsize=10)
        cpage.insert_text((305, 147), "342,548,168.37", fontsize=10)
        cpage.insert_text((435, 147), "290,000,000.00", fontsize=10)
        cpage.insert_text((60, 172), "Accounts receivable", fontsize=10)
        cpage.insert_text((305, 172), "120,000,000.00", fontsize=10)
        cpage.insert_text((435, 172), "105,000,000.00", fontsize=10)
        c_bytes = cdoc.tobytes()
        cdoc.close()
        cn_pdf.write_bytes(c_bytes)
        rows = [u for u in load_layout_file(cn_pdf) if u.location.get("layout_type") == "table_row"]
        self.assertGreaterEqual(len(rows), 2)
        cash_row = next(r for r in rows if "Cash" in r.content)
        cells = cash_row.location["cells"]
        c2026 = next(c for c in cells if c.get("period") == "2026")
        self.assertIn("342,548,168.37", str(c2026))
        self.assertEqual(cash_row.location.get("unit_text", "") or "Unit: HKD", "Unit: HKD")
