"""Check that the retrieval position index preserves the production PDF location contract."""

from dataclasses import replace
from hashlib import sha256
import json
from pathlib import Path
from unittest import TestCase, skipIf
from unittest.mock import patch
from uuid import uuid4

try:
    import pymupdf
except ModuleNotFoundError:  # pragma: no cover - optional layout dependency
    pymupdf = None

from provenance_search.layout import load_layout_file
from scripts.check_paired_retrieval_gold import check_gold
from scripts.export_retrieval_position_index import export_index
from scripts.prepare_atomic_paired_cohort import CohortError
from scripts.prepare_mandatory_counter_evidence import _position_ids, _resolve_positions


def _pinned(value):
    data = json.dumps(value).encode("utf-8")
    return data, sha256(data).hexdigest()


@skipIf(pymupdf is None, "pymupdf is not installed")
class RetrievalPositionIndexTests(TestCase):
    def setUp(self):
        self.directory = Path(".pytest-tmp") / f"position-index-test-{uuid4().hex}"
        self.directory.mkdir(parents=True)
        self.addCleanup(self.directory.rmdir)
        self.filename = "example-disclosure.pdf"
        self.pdf_path = self.directory / self.filename
        self.addCleanup(self.pdf_path.unlink, missing_ok=True)
        with pymupdf.open() as doc:
            doc.new_page().insert_text((72, 72), "Example audited amount is 1,234")
            doc.new_page().insert_text((72, 72), "Example security is pledged")
            self.pdf_bytes = doc.tobytes()
        self.pdf_path.write_bytes(self.pdf_bytes)
        self.digest = sha256(self.pdf_bytes).hexdigest()
        self.cohort = {
            "schema_version": 1, "case_split": "blind", "rows": [{
                "report_sha256": "a" * 64, "claim_sha256": "b" * 64, "atomic_claim_id": "claim-1",
                "issuer_id": "issuer-1", "source_sha256s": [self.digest],
                "report_anchor": {"kind": "docx_paragraph", "paragraph": 1},
            }],
        }
        self.report = {
            "report_id": "report-1", "issuer_id": "issuer-1", "split": "blind", "file_name": self.filename,
            "sha256": self.digest, "size_bytes": len(self.pdf_bytes), "pdf_pages": 2,
        }

    def _export(self, **overrides):
        cohort, cohort_sha256 = _pinned(self.cohort)
        corpus, corpus_sha256 = _pinned({"reports": [self.report]})
        return export_index(**({
            "cohort": cohort, "cohort_sha256": cohort_sha256, "corpus": corpus, "corpus_sha256": corpus_sha256,
            "source_root": self.directory, "pymupdf_version": pymupdf.__version__,
        } | overrides))

    def test_exports_exact_production_ids_on_physical_pages_without_document_text(self):
        expected = {
            entry.evidence_id: (entry.location["page"], tuple(entry.location["bbox"]))
            for entry in load_layout_file(self.filename, approved_bytes=self.pdf_bytes)
            if entry.location["layout_type"] != "page_image"
        }
        index, summary = self._export()
        self.assertEqual(summary["physical_pages"], 2)
        self.assertEqual(summary["exact_positions"], len(expected))
        self.assertEqual({row.evidence_id: (row.citation.locator.page, row.citation.locator.bbox)
                          for row in index.positions}, expected)
        payload = index.model_dump_json()
        self.assertNotIn("Example", payload)
        self.assertNotIn("page_image", payload)
        self.assertNotIn("source_file", payload)
        positions = _position_ids(payload, index.cohort_sha256, {self.digest})
        self.assertEqual(_resolve_positions([index.positions[0].citation], positions), ([index.positions[0].evidence_id], []))

    def test_excludes_invalid_geometry_but_preserves_overlaps_and_ambiguity(self):
        entries = load_layout_file(self.filename, approved_bytes=self.pdf_bytes)
        block = entries[0]
        x0, y0, x1, y1 = block.location["bbox"]
        overlap = replace(block, evidence_id="overlap", location={**block.location, "bbox": [x0 + 1, y0, x1, y1]})
        outside = replace(block, evidence_id="outside", location={**block.location, "bbox": [-1, y0, x1, y1]})
        duplicate_box = replace(block, evidence_id="same-box")
        with patch("scripts.export_retrieval_position_index.load_layout_file", return_value=[
            *entries, overlap, outside, duplicate_box,
        ]):
            index, summary = self._export()
        self.assertEqual(summary["excluded_invalid_regions"], 1)
        self.assertEqual(summary["ambiguous_exact_positions"], 1)
        positions = _position_ids(index.model_dump_json(), index.cohort_sha256, {self.digest})
        overlap_row = next(row for row in index.positions if row.evidence_id == "overlap")
        mapped, unmapped = _resolve_positions([index.positions[0].citation, overlap_row.citation], positions)
        self.assertEqual(mapped, ["overlap"])
        self.assertEqual(unmapped[0]["reason"], "ambiguous_exact_position")
        with patch("scripts.export_retrieval_position_index.load_layout_file", return_value=[*entries, block]):
            with self.assertRaisesRegex(CohortError, "duplicate_retrieval_position_id"):
                self._export()

    def test_rejects_wrong_pins_parser_and_report_relationship(self):
        for overrides, expected in (
            ({"cohort_sha256": "0" * 64}, "cohort_fingerprint_mismatch"),
            ({"corpus_sha256": "0" * 64}, "corpus_fingerprint_mismatch"),
            ({"pymupdf_version": "0"}, "pymupdf_layout_version_mismatch"),
        ):
            with self.subTest(expected=expected), self.assertRaisesRegex(CohortError, expected):
                self._export(**overrides)
        self.report["pdf_pages"] = 3
        with self.assertRaisesRegex(CohortError, "source_pdf_page_count_mismatch"):
            self._export()
        self.report["pdf_pages"] = 2
        self.pdf_path.write_bytes(self.pdf_bytes + b"\n")
        with self.assertRaisesRegex(CohortError, "source_pdf_fingerprint_mismatch"):
            self._export()
        self.report["issuer_id"] = "different-issuer"
        with self.assertRaisesRegex(CohortError, "cohort_source_or_issuer_mismatch"):
            self._export()

    def test_human_retrieval_labels_require_the_same_queries_sources_and_granularity(self):
        index, _ = self._export()
        cohort, cohort_pin = _pinned(self.cohort)
        corpus, corpus_pin = _pinned({"reports": [self.report]})
        index_bytes = index.model_dump_json().encode()
        exact_id = index.positions[0].evidence_id
        page_id = "example-disclosure-p1"
        query = {
            "query_id": "claim-1", "report_id": "report-1", "issuer_id": "issuer-1", "split": "blind",
            "relevance": {page_id: 2}, "exact_relevance": {exact_id: 3},
            "required_evidence_groups": [[exact_id]], "mandatory_counter_evidence": [exact_id],
        }

        def validate(row):
            gold, gold_pin = _pinned({"queries": [row]})
            return check_gold(
                cohort=cohort, cohort_pin=cohort_pin, corpus=corpus, corpus_pin=corpus_pin,
                position_index=index_bytes, position_index_pin=sha256(index_bytes).hexdigest(),
                gold=gold, gold_pin=gold_pin,
            )

        self.assertEqual(validate(query)["queries_with_positive_exact_labels"], 1)
        for updates, expected in (
            ({"query_id": "unrelated-query"}, "query_coverage_mismatch"),
            ({"report_id": "other-report"}, "report_identity_mismatch"),
            ({"split": "development"}, "report_identity_mismatch"),
            ({"exact_relevance": {page_id: 1}}, "unapproved_exact_id"),
            ({"mandatory_counter_evidence": [page_id]}, "unapproved_exact_id"),
            ({"relevance": {"example-disclosure-p4": 1}}, "unapproved_broad_id"),
        ):
            with self.subTest(updates=updates), self.assertRaisesRegex(CohortError, expected):
                validate(query | updates)
