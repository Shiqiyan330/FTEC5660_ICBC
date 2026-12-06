"""Verify independent mandatory counter review and exact location alignment on synthetic data."""

from copy import deepcopy
from hashlib import sha256
import json
from unittest import TestCase

from scripts.evaluate_atomic_paired import ReviewRoles
from scripts.prepare_atomic_paired_cohort import CohortError
from scripts.prepare_mandatory_counter_evidence import assemble, blank_review


def _pinned(data):
    content = json.dumps(data).encode("utf-8")
    return content, sha256(content).hexdigest()


class MandatoryCounterPreparationTests(TestCase):
    def setUp(self):
        self.source = "a" * 64
        self.cohort, self.cohort_sha256 = _pinned({
            "schema_version": 1, "case_split": "blind",
            "rows": [
                {"report_sha256": "b" * 64, "atomic_claim_id": f"claim-{number}", "issuer_id": "issuer-1",
                 "claim_sha256": str(number) * 64, "source_sha256s": [self.source],
                 "report_anchor": {"kind": "docx_paragraph", "paragraph": number}}
                for number in range(1, 4)
            ],
        })
        self.roles = ReviewRoles(reviewer_a_id="role-a", reviewer_b_id="role-b", adjudicator_id="role-c")
        self.forms = {
            role: blank_review(
                cohort=self.cohort, expected_cohort_sha256=self.cohort_sha256, role=role, reviewer_id=reviewer,
            ).model_dump(mode="json")
            for role, reviewer in (("review_a", "role-a"), ("review_b", "role-b"), ("adjudication", "role-c"))
        }
        self.positions = [
            {"source_sha256": self.source, "locator": {"kind": "pdf_region", "page": 7, "bbox": [10, y, 200, y + 5]}}
            for y in (20, 30, 40)
        ]

    def _record(self, role, row, citations):
        self.forms[role]["rows"][row - 1]["mandatory_counter_evidence"] = citations

    def _assemble(self, *, names=("review_a", "review_b"), index=None):
        return assemble(
            cohort=self.cohort, expected_cohort_sha256=self.cohort_sha256, roles=self.roles,
            reviews={role: _pinned(self.forms[role]) for role in names},
            position_index=None if index is None else _pinned(index),
        )

    def _index(self, positions):
        return {
            "schema_version": 1, "cohort_sha256": self.cohort_sha256,
            "positions": [{"evidence_id": key, "citation": citation} for key, citation in positions],
        }

    def _agree(self, citations):
        for role in ("review_a", "review_b"):
            self._record(role, 1, citations)
            self._record(role, 2, [])
            self._record(role, 3, [])

    def test_blank_is_pinned_and_distinguishes_unreviewed_from_none_required(self):
        for form in self.forms.values():
            self.assertEqual(len(form["rows"]), 3)
            self.assertEqual(form["cohort_sha256"], self.cohort_sha256)
            self.assertTrue(all(row["mandatory_counter_evidence"] is None for row in form["rows"]))
            self.assertNotIn("source_sha256", json.dumps(form))
        summary, completed, pending = self._assemble()
        self.assertIsNone(completed)
        self.assertEqual(summary["pending_review_count"], 3)
        self.assertEqual(pending[0]["reasons"], ["review_a_incomplete", "review_b_incomplete"])
        self._agree([])
        summary, completed, pending = self._assemble()
        self.assertTrue(summary["review_complete"])
        self.assertEqual(pending, [])
        self.assertEqual(completed["rows"][0]["ratings"][0]["mandatory_counter_evidence"], [])

    def test_counter_disagreement_requires_independent_resolution(self):
        self._agree(self.positions[:2])
        self._record("review_b", 1, self.positions[:2][::-1])
        self._record("review_b", 2, [self.positions[2]])
        summary, complete, pending = self._assemble()
        self.assertIsNone(complete)
        self.assertEqual(summary["agreement"], 2)
        self.assertEqual(pending[0]["reasons"], ["independent_adjudication_required"])
        self._record("adjudication", 2, [])
        summary, complete, pending = self._assemble(names=("review_a", "review_b", "adjudication"))
        self.assertEqual(pending, [])
        self.assertEqual(summary["adjudicated"], 1)
        self.assertEqual(complete["rows"][1]["adjudication"]["reviewer_id"], "role-c")
        self.assertEqual(complete["rows"][1]["adjudication"]["mandatory_counter_evidence"], [])
        self._record("adjudication", 3, [])
        with self.assertRaisesRegex(CohortError, "without_independent_disagreement"):
            self._assemble(names=("review_a", "review_b", "adjudication"))

    def test_mapping_requires_same_source_and_exact_position_and_preserves_unmapped(self):
        self._agree(self.positions)
        report, completed, _ = self._assemble()
        self.assertEqual(report["unmapped_positions"], 3)
        self.assertEqual(completed["rows"][0]["unmapped_evidence"][0]["reason"], "position_index_absent")
        near = deepcopy(self.positions[1])
        near["locator"]["bbox"][3] += 1
        index = self._index([
            ("exact", self.positions[0]), ("near", near),
            ("duplicate-a", self.positions[2]), ("duplicate-b", self.positions[2]),
        ])
        report, completed, _ = self._assemble(index=index)
        row = completed["rows"][0]
        self.assertEqual(row["mapped_evidence_ids"], ["exact"])
        self.assertEqual([item["reason"] for item in row["unmapped_evidence"]],
                         ["exact_position_absent", "ambiguous_exact_position"])
        self.assertEqual([item["citation"] for item in row["unmapped_evidence"]], self.positions[1:])
        self.assertTrue(report["review_complete"])
        self.assertFalse(report["all_positions_mapped"])
        self.assertEqual(report["position_index_sha256"], _pinned(index)[1])

    def test_strict_role_identity_scope_and_fingerprints(self):
        self._agree([])
        case = deepcopy(self.forms)
        self.forms["review_a"]["reviewer_id"] = "role-b"
        with self.assertRaisesRegex(CohortError, "review_a_counter_review_binding_mismatch"):
            self._assemble()
        self.forms = deepcopy(case)
        self.forms["review_b"]["rows"][0]["claim_sha256"] = "0" * 64
        with self.assertRaisesRegex(CohortError, "review_b_counter_review_identity_mismatch"):
            self._assemble()
        self.forms = deepcopy(case)
        for invalid in (
            [{"source_sha256": "0" * 64, "locator": self.positions[0]["locator"]}],
            [{"source_sha256": self.source, "locator": {"kind": "pdf_page", "page": 7}}],
            [self.positions[0]] * 2,
        ):
            with self.subTest(invalid=invalid), self.assertRaisesRegex(CohortError, "duplicate_imprecise_or_unapproved"):
                self._record("review_a", 1, invalid)
                self._assemble()
        self.forms = case
        index = self._index([])
        index["cohort_sha256"] = "0" * 64
        with self.assertRaisesRegex(CohortError, "position_index_cohort_mismatch"):
            self._assemble(index=index)
        with self.assertRaisesRegex(CohortError, "review_a_fingerprint_mismatch"):
            assemble(
                cohort=self.cohort, expected_cohort_sha256=self.cohort_sha256, roles=self.roles,
                reviews={"review_a": (_pinned(self.forms["review_a"])[0], "0" * 64),
                         "review_b": _pinned(self.forms["review_b"])},
            )
