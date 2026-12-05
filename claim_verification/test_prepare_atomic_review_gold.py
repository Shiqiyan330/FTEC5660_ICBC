"""Validate review-to-gold assembly without opening the blinded corpus."""

from contextlib import redirect_stderr, redirect_stdout
from hashlib import sha256
from io import StringIO
import json
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch
from uuid import uuid4

from claim_verification.calibration import Gold
from scripts.prepare_atomic_review_gold import main, prepare_gold


def _jsonl(rows):
    return "\n".join(json.dumps(row) for row in rows).encode()


def _rating(slot, decision, serious=True, reviewer="a"):
    relation = {"Verified": "supports", "Contradicted": "refutes"}.get(decision)
    return {
        **slot, "decision": decision, "serious_if_wrong": serious, "reason": f"Private review note {reviewer}",
        "evidence": [{"file_name": "annual.pdf", "page": 1, "quote": "Private excerpt", "relation": relation}]
        if relation else [],
    }


class PrepareReviewGoldTests(TestCase):
    def setUp(self):
        self.slots = [
            {
                "atomic_claim_id": f"synthetic-{index}", "report_id": "example-fy2025",
                "claim_document_sha256": "a" * 64, "report_sha256": "b" * 64, "annual_report_sha256": "c" * 64,
                "claim_text": f"Confidential synthetic claim {index}",
                "anchor": {"filename": "report.docx", "document_sha256": "b" * 64, "paragraph": index},
                "decision": None, "serious_if_wrong": None, "reason": None, "evidence": [],
            } for index in range(1, 4)
        ]
        self.a = [_rating(slot, "Verified") for slot in self.slots]
        self.b = [
            _rating(self.slots[0], "Verified", reviewer="b"),
            _rating(self.slots[1], "Contradicted", reviewer="b"),
            _rating(self.slots[2], "Verified", serious=False, reviewer="b"),
        ]
        frozen = _jsonl(self.slots)
        self.options = {
            "frozen_slots": frozen, "expected_slots_sha256": sha256(frozen).hexdigest(), "review_a": _jsonl(self.a),
            "review_b": _jsonl(self.b), "reviewer_a_id": "reviewer-a", "reviewer_b_id": "reviewer-b",
            "corpus": json.dumps({"reports": [{
                "report_id": "example-fy2025", "issuer_id": "issuer-1", "split": "blind", "sha256": "c" * 64,
            }]}).encode(),
        }

    def test_both_decision_and_seriousness_disputes_need_adjudication(self):
        report, gold, pending = prepare_gold(**self.options)
        self.assertIsNone(gold)
        self.assertEqual(pending, ["synthetic-2", "synthetic-3"])
        self.assertEqual(report["pending_adjudication_count"], 2)
        self.assertEqual(report["agreement_count"], 1)
        self.assertEqual(report["input_sha256"]["review_a"], sha256(self.options["review_a"]).hexdigest())

        third = [
            self.slots[0],
            _rating(self.slots[1], "Abstain", reviewer="c"),
            _rating(self.slots[2], "Verified", serious=False, reviewer="c"),
        ]
        report, gold, pending = prepare_gold(**self.options, adjudication=_jsonl(third), adjudicator_id="reviewer-c")
        self.assertEqual(pending, [])
        self.assertTrue(report["ready_for_gold"])
        self.assertEqual(report["adjudicated_count"], 2)
        self.assertIsNone(gold.labels[0].adjudication)
        self.assertEqual(gold.labels[1].adjudication.decision, "Abstain")
        self.assertFalse(gold.labels[2].adjudication.serious_if_wrong)
        self.assertNotIn("Private", gold.model_dump_json())
        self.assertNotIn("Confidential", gold.model_dump_json())

    def test_rejects_changed_claim_identity_and_incomplete_coverage(self):
        variants = [
            ([{**self.b[0], "claim_text": "edited"}, *self.b[1:]], "frozen_identity_mismatch"),
            ([{**self.b[0], "anchor": {**self.b[0]["anchor"], "paragraph": True}}, *self.b[1:]],
             "frozen_identity_mismatch"),
            (self.b[:2], "claim_set_mismatch"),
            ([*self.b, self.b[-1]], "duplicate_claim"),
            ([{**self.b[0], "serious_if_wrong": "true"}, *self.b[1:]], "incomplete_rating"),
            ([{**self.b[0], "evidence": []}, *self.b[1:]], "missing_evidence_for_decision"),
        ]
        for rows, error in variants:
            with self.subTest(error=error), self.assertRaisesRegex(ValueError, error):
                prepare_gold(**{**self.options, "review_b": _jsonl(rows)})
        with self.assertRaisesRegex(ValueError, "frozen_slots_fingerprint_mismatch"):
            prepare_gold(**{**self.options, "expected_slots_sha256": "d" * 64})

    def test_rejects_duplicate_role_or_adjudication_of_agreement(self):
        with self.assertRaisesRegex(ValueError, "independent_review_files_required"):
            prepare_gold(**{**self.options, "review_b": self.options["review_a"]})
        with self.assertRaisesRegex(ValueError, "independent_role_ids_required"):
            prepare_gold(**{**self.options, "reviewer_b_id": " Reviewer-A "})
        third = _jsonl([_rating(self.slots[1], "Abstain", reviewer="c")])
        with self.assertRaisesRegex(ValueError, "independent_role_ids_required"):
            prepare_gold(**self.options, adjudication=third, adjudicator_id="REVIEWER-B")
        third = _jsonl([_rating(self.slots[0], "Abstain", reviewer="c")])
        with self.assertRaisesRegex(ValueError, "adjudication_on_agreed_claim"):
            prepare_gold(**self.options, adjudication=third, adjudicator_id="reviewer-c")

    def test_cli_preflight_only_and_freeze_after_independent_agreement(self):
        root = Path(__file__).resolve().parents[1] / ".pytest-tmp" / f"review-gold-{uuid4().hex}"
        root.mkdir(parents=True)
        paths = {name: root / f"{name}.json" for name in ("corpus", "frozen_slots", "review_a", "review_b")}
        output = root / "gold.json"
        try:
            for name, path in paths.items():
                path.write_bytes(self.options[name])
            command = [
                "prepare_atomic_review_gold.py", "--frozen-slots", str(paths["frozen_slots"]),
                "--frozen-slots-sha256", self.options["expected_slots_sha256"], "--corpus", str(paths["corpus"]),
                "--review-a", str(paths["review_a"]), "--reviewer-a-id", "reviewer-a",
                "--review-b", str(paths["review_b"]), "--reviewer-b-id", "reviewer-b",
            ]
            report = StringIO()
            with patch("sys.argv", command), redirect_stdout(report):
                main()
            self.assertEqual(json.loads(report.getvalue())["pending_adjudication_count"], 2)
            self.assertFalse(output.exists())
            with (patch("sys.argv", [*command, "--gold-output", str(output)]), redirect_stdout(StringIO()),
                  redirect_stderr(StringIO()), self.assertRaises(SystemExit) as blocked):
                main()
            self.assertEqual(blocked.exception.code, 1)
            self.assertFalse(output.exists())

            paths["review_b"].write_bytes(_jsonl([_rating(row, "Verified", reviewer="b") for row in self.slots]))
            report = StringIO()
            with patch("sys.argv", [*command, "--gold-output", str(output)]), redirect_stdout(report):
                main()
            content = output.read_bytes()
            self.assertEqual(json.loads(report.getvalue())["gold_sha256"], sha256(content).hexdigest())
            self.assertEqual(len(Gold.model_validate_json(content).labels), 3)
            with (patch("sys.argv", [*command, "--gold-output", str(output)]), redirect_stdout(StringIO()),
                  redirect_stderr(StringIO()), self.assertRaises(SystemExit) as exists):
                main()
            self.assertEqual(exists.exception.code, 2)
            self.assertEqual(output.read_bytes(), content)
        finally:
            for path in (*paths.values(), output):
                path.unlink(missing_ok=True)
            root.rmdir()
