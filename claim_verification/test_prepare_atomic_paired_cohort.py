"""Exercise cohort freezing using only synthetic manifests and review slots."""

from contextlib import redirect_stderr, redirect_stdout
from copy import deepcopy
from hashlib import sha256
from io import StringIO
import json
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch
from uuid import uuid4

from scripts.evaluate_atomic_paired import Cohort, claim_fingerprint
from scripts.prepare_atomic_paired_cohort import CohortError, main, prepare_cohort


def _digest(label):
    return sha256(label.encode("utf-8")).hexdigest()


def _reports(count=1, split="blind"):
    return [
        {
            "report_id": f"annual-{index}", "issuer_id": f"issuer-{index // 2}", "split": split,
            "sha256": _digest(f"pdf-{index}"), "source_url": "https://example.invalid/annual.pdf",
        }
        for index in range(count)
    ]


def _slot(report, index):
    report_id = report["report_id"]
    report_sha256 = _digest(f"docx-{report_id}")
    return {
        "atomic_claim_id": f"{report_id}-claim-{index}", "report_id": report_id,
        "issuer_id": report["issuer_id"], "split": report["split"], "annual_report_sha256": report["sha256"],
        "report_sha256": report_sha256, "claim_document_sha256": _digest(f"markdown-{report_id}"),
        "claim_text": f"合成宣稱 {index}  Synthetic statement.",
        "anchor": {"filename": f"{report_id}.docx", "document_sha256": report_sha256, "paragraph": index},
        "decision": None, "serious_if_wrong": None, "reason": None, "evidence": [],
    }


def _jsonl(rows):
    return "\n".join(json.dumps(row, ensure_ascii=False) for row in rows).encode("utf-8")


def _options(slots, reports, split="blind"):
    frozen_slots = slots if isinstance(slots, bytes) else _jsonl(slots)
    corpus = json.dumps({"reports": reports}).encode("utf-8")
    return {
        "frozen_slots": frozen_slots, "expected_slots_sha256": sha256(frozen_slots).hexdigest(),
        "corpus": corpus, "expected_corpus_sha256": sha256(corpus).hexdigest(), "split": split,
    }


class PreparePairedCohortTests(TestCase):
    def setUp(self):
        self.reports = _reports()
        self.first = _slot(self.reports[0], 1)
        self.second = _slot(self.reports[0], 2)

    def test_exact_anchors_and_metadata_only_output(self):
        self.first["anchor"].update(table=None, row=None, column=None)
        self.second["anchor"].update(paragraph=None, table=2, row=5, column=8)
        self.second.update(calculation=None, ratings=[], adjudication={}, quote=None)
        cohort, summary = prepare_cohort(**_options([self.first, self.second], self.reports))
        rows = cohort.model_dump(mode="json")["rows"]
        self.assertEqual(rows[0], {
            "atomic_claim_id": self.first["atomic_claim_id"],
            "report_sha256": self.first["report_sha256"], "issuer_id": self.reports[0]["issuer_id"],
            "claim_sha256": claim_fingerprint("合成宣稱 1 Synthetic statement."),
            "source_sha256s": [self.reports[0]["sha256"]],
            "report_anchor": {"kind": "docx_paragraph", "paragraph": 1},
        })
        self.assertEqual(rows[1]["report_anchor"], {"kind": "docx_cell", "table": 2, "row": 5, "column": 8})
        output = cohort.model_dump_json() + json.dumps(summary)
        for private in ("Synthetic statement", "example.invalid", ".docx", "adjudication", "decision", "reason"):
            self.assertNotIn(private, output)
        self.assertTrue(summary["covers_corpus_split"])
        self.assertFalse(summary["blind_sample_size_met"])
        self.assertFalse(summary["sample_ready"])

    def test_requires_external_hashes_and_rejects_duplicate_fields(self):
        options = _options([self.first], self.reports)
        for name, kind in (("expected_slots_sha256", "frozen_slots"), ("expected_corpus_sha256", "corpus")):
            with self.subTest(name=name), self.assertRaisesRegex(CohortError, f"{kind}_fingerprint_mismatch"):
                prepare_cohort(**{**options, name: "0" * 64})
        duplicate = options["frozen_slots"].replace(b'"decision": null', b'"decision": "Verified", "decision": null')
        with self.assertRaisesRegex(CohortError, "invalid_frozen_slot at line 1"):
            prepare_cohort(**_options(duplicate, self.reports))
        corpus = options["corpus"].replace(b'{"reports":', b'{"reports": [], "reports":')
        with self.assertRaisesRegex(CohortError, "invalid_corpus_manifest"):
            prepare_cohort(**{**options, "corpus": corpus, "expected_corpus_sha256": sha256(corpus).hexdigest()})

    def test_blank_role_template_metadata_requires_pinned_financial_period_and_known_role(self):
        self.reports[0]["fiscal_year_end"] = "2025-12-31"
        role_slot = {
            **self.first, "fiscal_year_end": "2025-12-31", "reviewer_id": "reviewer_a", "verifiability": None,
            "matched_entity": None, "matched_period": None, "matched_reporting_basis": None,
            "source_coverage": None, "calculation": None,
        }
        for role in ("reviewer_a", "reviewer_b"):
            with self.subTest(role=role):
                cohort, summary = prepare_cohort(**_options([{**role_slot, "reviewer_id": role}], self.reports))
                output = cohort.model_dump_json() + json.dumps(summary)
                for metadata in (role, "2025-12-31", "fiscal_year_end", "reviewer_id"):
                    self.assertNotIn(metadata, output)
        with self.assertRaisesRegex(CohortError, "nonblank_review_slot"):
            prepare_cohort(**_options([{**role_slot, "reviewer_id": "submitted-reviewer"}], self.reports))
        with self.assertRaisesRegex(CohortError, "frozen_slot_report_mismatch"):
            prepare_cohort(**_options([{**role_slot, "fiscal_year_end": "2024-12-31"}], self.reports))
        del self.reports[0]["fiscal_year_end"]
        with self.assertRaisesRegex(CohortError, "frozen_slot_report_mismatch"):
            prepare_cohort(**_options([role_slot], self.reports))

    def test_rejects_any_filled_review_or_answer_hint(self):
        for field, value in (
            ("decision", "Verified"), ("serious_if_wrong", False), ("reason", "private"),
            ("evidence", [{"page": 19}]), ("calculation", {"result": 3}), ("ratings", [{"vote": "agree"}]),
            ("adjudication", {"reviewer": "third"}), ("source_page", 19), ("expected_answer", "3"),
        ):
            with self.subTest(field=field), self.assertRaisesRegex(CohortError, "nonblank_review_slot at line 1"):
                prepare_cohort(**_options([{**self.first, field: value}], self.reports))

    def test_rejects_split_source_document_and_anchor_mismatches(self):
        variants = [
            ({"annual_report_sha256": "0" * 64}, "frozen_slot_report_mismatch"),
            ({"split": "development"}, "frozen_slot_report_mismatch"),
            ({"issuer_id": "other"}, "frozen_slot_report_mismatch"),
            ({"anchor": {**self.second["anchor"], "document_sha256": "0" * 64}}, "invalid_frozen_slot"),
            ({"anchor": {**self.second["anchor"], "paragraph": True}}, "invalid_frozen_slot"),
            ({"anchor": {**self.second["anchor"], "table": 1, "row": 1, "column": 1}}, "invalid_frozen_slot"),
            ({"anchor": {**self.second["anchor"], "paragraph": None, "table": 1}}, "invalid_frozen_slot"),
            ({"claim_document_sha256": "0" * 64}, "frozen_slot_document_mismatch"),
            ({"atomic_claim_id": self.first["atomic_claim_id"].upper()}, "duplicate_frozen_claim"),
        ]
        for fields, error in variants:
            with self.subTest(fields=fields), self.assertRaisesRegex(CohortError, f"{error} at line 2"):
                prepare_cohort(**_options([self.first, {**self.second, **fields}], self.reports))
        reports = _reports(3)
        other = _slot(reports[1], 1)
        other.update(report_sha256=self.first["report_sha256"], anchor=deepcopy(self.first["anchor"]))
        with self.assertRaisesRegex(CohortError, "frozen_slot_document_mismatch at line 2"):
            prepare_cohort(**_options([self.first, other], reports))
        reports[2]["split"] = "calibration"
        with self.assertRaisesRegex(CohortError, "frozen_slot_report_mismatch at line 2"):
            prepare_cohort(**_options([self.first, _slot(reports[2], 1)], reports))
        reports[1]["split"] = "calibration"
        with self.assertRaisesRegex(CohortError, "invalid_corpus_manifest"):
            prepare_cohort(**_options([self.first], reports))

    def test_blind_sample_size_requires_coverage_and_each_report_minimum(self):
        reports = _reports(10)
        slots = [_slot(report, index) for report in reports for index in range(1, 16)]
        _, summary = prepare_cohort(**_options(slots, reports))
        self.assertEqual((summary["claim_count"], summary["report_count"], summary["issuer_count"]), (150, 10, 5))
        self.assertEqual(summary["claim_counts_per_report"], [15] * 10)
        self.assertTrue(summary["sample_ready"])

        uneven = [*slots[:-1], _slot(reports[0], 16)]
        _, summary = prepare_cohort(**_options(uneven, reports))
        self.assertEqual(summary["claim_count"], 150)
        self.assertTrue(summary["covers_corpus_split"])
        self.assertFalse(summary["sample_ready"])

        _, summary = prepare_cohort(**_options(slots, _reports(11)))
        self.assertTrue(summary["blind_sample_size_met"])
        self.assertFalse(summary["covers_corpus_split"])
        self.assertFalse(summary["sample_ready"])

    def test_cli_exclusively_writes_scorer_compatible_output(self):
        root = Path(__file__).resolve().parents[1] / ".pytest-tmp" / f"paired-cohort-{uuid4().hex}"
        root.mkdir(parents=True)
        options = _options([self.first], self.reports)
        slots, corpus, output = (root / name for name in ("slots.jsonl", "corpus.json", "cohort.json"))
        command = [
            "prepare_atomic_paired_cohort.py", "--frozen-slots", str(slots),
            "--frozen-slots-sha256", options["expected_slots_sha256"], "--corpus", str(corpus),
            "--corpus-sha256", options["expected_corpus_sha256"], "--split", "blind", "--output", str(output),
        ]
        try:
            slots.write_bytes(options["frozen_slots"])
            corpus.write_bytes(options["corpus"])
            stdout = StringIO()
            with patch("sys.argv", command), redirect_stdout(stdout):
                main()
            content = output.read_bytes()
            status = json.loads(stdout.getvalue())
            self.assertTrue(status["cohort_frozen"])
            self.assertEqual(status["cohort_sha256"], sha256(content).hexdigest())
            self.assertEqual(len(Cohort.model_validate_json(content).rows), 1)
            stderr = StringIO()
            with patch("sys.argv", command), redirect_stderr(stderr), self.assertRaises(SystemExit) as exit_code:
                main()
            self.assertEqual(exit_code.exception.code, 2)
            self.assertEqual(stderr.getvalue(), "cohort_output_exists\n")
            self.assertEqual(output.read_bytes(), content)
        finally:
            for path in (slots, corpus, output):
                path.unlink(missing_ok=True)
            root.rmdir()
