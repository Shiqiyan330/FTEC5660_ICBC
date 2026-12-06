"""Test the custodian's paired Gold assembly with synthetic review returns."""

from contextlib import redirect_stderr, redirect_stdout
from copy import deepcopy
from hashlib import sha256
from io import BytesIO, StringIO
import json
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch
from uuid import uuid4

from scripts.evaluate_atomic_paired import Gold, _parse, _resolve
from scripts.prepare_atomic_paired_cohort import CohortError, prepare_cohort
from scripts.prepare_atomic_paired_gold import main, prepare_paired_gold
from scripts.prepare_atomic_paired_gold_supplement import SUPPLEMENT_FIELDS, blank_supplement, extended_blank_slots


def _sha(data):
    return sha256(data).hexdigest()


def _jsonl(rows):
    return "\n".join(json.dumps(row) for row in rows).encode("utf-8")


class PairedGoldPreparationTests(TestCase):
    def setUp(self):
        self.docs = {"frozen.docx": b"synthetic report bytes", "origin.pdf": b"synthetic PDF bytes"}
        source_hash = _sha(self.docs["origin.pdf"])
        doc_hash = _sha(self.docs["frozen.docx"])
        self.corpus = json.dumps({"reports": [{
            "report_id": "synthetic-report", "issuer_id": "synthetic-issuer", "split": "blind",
            "sha256": source_hash, "fiscal_year_end": "2024-12-31", "file_name": "origin.pdf",
        }]}).encode("utf-8")
        self.frozen_rows = [{
            "report_id": "synthetic-report", "issuer_id": "synthetic-issuer", "split": "blind",
            "fiscal_year_end": "2024-12-31", "reviewer_id": "reviewer_a", "report_sha256": doc_hash,
            "claim_document_sha256": _sha(b"synthetic markdown"), "annual_report_sha256": source_hash,
            "claim_text": f"Private synthetic statement {index}", "atomic_claim_id": f"claim-{index}",
            "anchor": {"filename": "frozen.docx", "document_sha256": doc_hash, "paragraph": index},
            "decision": None, "evidence": [],
        } for index in range(1, 4)]
        self.frozen = _jsonl(self.frozen_rows)
        cohort, _ = prepare_cohort(
            frozen_slots=self.frozen, expected_slots_sha256=_sha(self.frozen), corpus=self.corpus,
            expected_corpus_sha256=_sha(self.corpus), split="blind",
        )
        self.cohort = cohort.model_dump_json().encode("utf-8")
        citations = [self.citation(source_hash, page) for page in (19, 20, 21)]
        self.a = [self.finding(row, [[citations[0], citations[1]], [citations[2]]]) for row in self.frozen_rows]
        self.b = [{**deepcopy(row), "reviewer_id": "reviewer_b"} for row in self.a]
        self.b[0]["required_evidence_groups"] = [[citations[2]], [citations[1], citations[0]]]
        self.b[1]["required_evidence_groups"] = [[citations[1]]]
        self.b[2].update(recalculation_required=False)
        self.third = [self.adjudicate(self.a[index]) for index in (1, 2)]

    @staticmethod
    def citation(digest, page):
        return {
            "source_sha256": digest, "locator": {"kind": "pdf_region", "page": page, "bbox": [10, 12, 20, 22]},
        }

    @staticmethod
    def finding(row, groups):
        return {
            **row, "decision": "Verified", "evidence": [{"quote": "Private synthetic quote"}],
            "reason": "Private synthetic rationale", "objective_fact": True, "evidence_sufficient": True,
            "numeric": True, "recalculation_required": True, "required_evidence_groups": groups,
        }

    @staticmethod
    def adjudicate(row):
        converted = {**deepcopy(row), "adjudicator_id": "pseudonym-c"}
        del converted["reviewer_id"]
        return converted

    def options(self, *, a=None, b=None, third=None, docs=None):
        a = _jsonl(self.a if a is None else a)
        b = _jsonl(self.b if b is None else b)
        third = _jsonl(third) if third is not None else None
        return {
            "cohort": self.cohort, "expected_cohort_sha256": _sha(self.cohort), "frozen_slots": self.frozen,
            "expected_slots_sha256": _sha(self.frozen), "corpus": self.corpus, "expected_corpus_sha256": _sha(self.corpus),
            "documents": [(name, BytesIO(data)) for name, data in (self.docs if docs is None else docs).items()],
            "review_a": a, "expected_review_a_sha256": _sha(a), "reviewer_a_id": "pseudonym-a",
            "review_b": b, "expected_review_b_sha256": _sha(b), "reviewer_b_id": "pseudonym-b",
            "adjudication": third, "expected_adjudication_sha256": _sha(third) if third is not None else None,
            "adjudicator_id": "pseudonym-c",
        }

    def test_disputed_evidence_and_flags_require_independent_adjudication(self):
        summary, gold, pending = prepare_paired_gold(**self.options())
        self.assertEqual(summary["agreement_count"], 1)
        self.assertEqual(summary["pending_adjudication_count"], 2)
        self.assertIsNone(gold)
        self.assertEqual([row["disputed_fields"] for row in pending], [
            ["required_evidence_groups"], ["recalculation_required"],
        ])
        self.assertNotIn("Private", json.dumps([summary, pending]))

        blank = {key: value for key, value in self.frozen_rows[2].items() if key != "reviewer_id"}
        blank["adjudicator_id"] = None
        summary, gold, pending = prepare_paired_gold(**self.options(third=[self.third[0], blank]))
        self.assertIsNone(gold)
        self.assertEqual(summary["adjudicated_count"], 1)
        self.assertEqual([row["atomic_claim_id"] for row in pending], ["claim-3"])

        summary, gold, pending = prepare_paired_gold(**self.options(third=self.third))
        self.assertEqual(pending, [])
        self.assertTrue(summary["ready_for_gold"])
        self.assertEqual(summary["approved_document_sha256s"], sorted(_sha(data) for data in self.docs.values()))
        payload = gold.model_dump_json()
        self.assertNotIn("Private", payload)
        self.assertNotIn("reviewer_a\"", payload)
        self.assertEqual(_parse(Gold, payload), gold)
        self.assertIsNone(gold.labels[0].adjudication)
        self.assertEqual(_resolve(gold.labels[1], gold.roles).reviewer_id, "pseudonym-c")
        self.assertEqual(len(gold.labels[1].ratings[0].required_evidence_groups), 2)
        self.assertEqual(gold.labels[1].ratings[1].required_evidence_groups[0][0].locator.page, 20)

    def test_missing_and_invalid_supplemental_fields_fail_closed(self):
        missing = deepcopy(self.a)
        del missing[0]["objective_fact"]
        with self.assertRaisesRegex(CohortError, "review_a_missing_explicit_finding_fields"):
            prepare_paired_gold(**self.options(a=missing))
        for overrides in (
            {"evidence_sufficient": None},
            {"numeric": "true"},
            {"numeric": False, "recalculation_required": True},
            {"required_evidence_groups": []},
            {"required_evidence_groups": [[self.citation("0" * 64, 19)]]},
            {"required_evidence_groups": [[{
                "source_sha256": _sha(self.docs["origin.pdf"]), "locator": {"kind": "pdf_page", "page": 19},
            }]]},
            {"required_evidence_groups": [[{
                "source_sha256": _sha(self.docs["origin.pdf"]), "locator": {"kind": "xlsx_cell", "sheet": "S", "cell": "A1"},
            }]]},
        ):
            a = [{**self.a[0], **overrides}, *self.a[1:]]
            with self.subTest(overrides=overrides), self.assertRaisesRegex(CohortError, "review_a_invalid_finding_or_locator"):
                prepare_paired_gold(**self.options(a=a))

    def test_pins_identity_roles_and_document_inventory(self):
        for field in ("cohort", "slots", "corpus", "review_a", "review_b", "adjudication"):
            with self.subTest(field=field), self.assertRaisesRegex(CohortError, "fingerprint_mismatch"):
                prepare_paired_gold(**{**self.options(third=self.third), f"expected_{field}_sha256": "0" * 64})
        for field, value in (
            ("claim_text", self.a[0]["claim_text"] + " "),
            ("atomic_claim_id", "CLAIM-1"),
            ("claim_document_sha256", "0" * 64),
            ("anchor", {**self.a[0]["anchor"], "paragraph": True}),
        ):
            with self.subTest(field=field), self.assertRaisesRegex(CohortError, "review_a_frozen_identity_mismatch"):
                prepare_paired_gold(**self.options(a=[{**self.a[0], field: value}, *self.a[1:]]))
        with self.assertRaisesRegex(CohortError, "review_a_cohort_coverage_mismatch"):
            prepare_paired_gold(**self.options(a=self.a[:-1]))
        with self.assertRaisesRegex(CohortError, "review_a_invalid_or_duplicate_row"):
            prepare_paired_gold(**self.options(a=[*self.a, self.a[0]]))
        with self.assertRaisesRegex(CohortError, "review_b_reviewer_role_mismatch"):
            prepare_paired_gold(**self.options(b=[{**self.b[0], "reviewer_id": "reviewer_a"}, *self.b[1:]]))
        with self.assertRaisesRegex(CohortError, "nonindependent_roles"):
            prepare_paired_gold(**{**self.options(), "adjudicator_id": " PSEUDONYM-A "})
        with self.assertRaisesRegex(CohortError, "adjudication_on_agreed_finding"):
            prepare_paired_gold(**self.options(third=[self.adjudicate(self.a[0]), *self.third]))
        with self.assertRaisesRegex(CohortError, "adjudication_reviewer_role_mismatch"):
            prepare_paired_gold(**self.options(third=[{**self.third[0], "adjudicator_id": "pseudonym-b"}]))
        with self.assertRaisesRegex(CohortError, "unapproved_or_duplicate_document"):
            prepare_paired_gold(**self.options(docs={**self.docs, "origin.pdf": b"changed"}))
        with self.assertRaisesRegex(CohortError, "approved_document_coverage_mismatch"):
            prepare_paired_gold(**self.options(docs={"frozen.docx": self.docs["frozen.docx"]}))
        with self.assertRaisesRegex(CohortError, "unapproved_or_duplicate_document"):
            prepare_paired_gold(**self.options(docs={"frozen.docx": self.docs["frozen.docx"],
                                                    "origin.xlsx": self.docs["origin.pdf"]}))

    def test_role_supplement_preserves_existing_original_returns_and_carries_false_flags(self):
        original_rows = [[{key: value for key, value in row.items() if key not in SUPPLEMENT_FIELDS} for row in review]
                         for review in (self.a, self.b)]
        approved = self.options(a=original_rows[0], b=original_rows[1])
        forms = {}
        for role, review in (("review_a", self.a), ("review_b", self.b)):
            blank = blank_supplement(cohort=self.cohort, expected_cohort_sha256=_sha(self.cohort), role=role,
                                     review_return_sha256=approved[f"expected_{role}_sha256"])
            self.assertNotIn("Private", blank.model_dump_json())
            form = blank.model_dump(mode="json")
            for row, source in zip(form["rows"], review):
                self.assertTrue(all(row[field] is None for field in SUPPLEMENT_FIELDS))
                row.update({field: source[field] for field in SUPPLEMENT_FIELDS})
            forms[role] = form

        def pinned_forms():
            payloads = {role: json.dumps(form).encode() for role, form in forms.items()}
            return {role: (data, _sha(data)) for role, data in payloads.items()}

        summary, gold, pending = prepare_paired_gold(**approved, supplements=pinned_forms())
        self.assertIsNone(gold)
        self.assertEqual([item["disputed_fields"] for item in pending],
                         [["required_evidence_groups"], ["recalculation_required"]])
        self.assertEqual(summary["input_sha256"]["review_b"], _sha(approved["review_b"]))
        self.assertEqual(summary["input_sha256"]["review_b_supplement"], pinned_forms()["review_b"][1])
        self.assertFalse(any(field in approved["review_a"].decode() for field in SUPPLEMENT_FIELDS))
        forms["review_b"]["review_return_sha256"] = _sha(approved["review_a"])
        with self.assertRaisesRegex(CohortError, "review_b_supplement_binding_mismatch"):
            prepare_paired_gold(**self.options(a=original_rows[0], b=original_rows[1]), supplements=pinned_forms())
        forms["review_b"]["review_return_sha256"] = _sha(approved["review_b"])
        forms["review_a"]["rows"][0]["claim_sha256"] = "0" * 64
        with self.assertRaisesRegex(CohortError, "review_a_supplement_claim_mismatch"):
            prepare_paired_gold(**self.options(a=original_rows[0], b=original_rows[1]), supplements=pinned_forms())
        forms["review_a"]["rows"][0]["claim_sha256"] = json.loads(self.cohort)["rows"][0]["claim_sha256"]
        forms["review_a"]["review_return_sha256"] = _sha(_jsonl(self.a))
        forms["review_a"]["rows"][0]["objective_fact"] = False
        with self.assertRaisesRegex(CohortError, "review_a_supplement_conflicts_with_original_finding"):
            prepare_paired_gold(**self.options(a=self.a, b=original_rows[1]), supplements=pinned_forms())

    def test_new_role_sheet_keeps_frozen_identity_and_adds_only_blank_fields(self):
        base = {
            "cohort": self.cohort, "expected_cohort_sha256": _sha(self.cohort), "corpus": self.corpus,
            "expected_corpus_sha256": _sha(self.corpus),
        }
        templates = {
            "review_a": self.frozen_rows,
            "review_b": [{**row, "reviewer_id": "reviewer_b"} for row in self.frozen_rows],
            "adjudication": [{**{key: value for key, value in row.items() if key != "reviewer_id"}, "adjudicator_id": None}
                             for row in self.frozen_rows],
        }
        for role, rows in templates.items():
            payload = _jsonl(rows)
            with self.subTest(role=role):
                extended, count = extended_blank_slots(
                    **base, role=role, blank_slots=payload, expected_slots_sha256=_sha(payload),
                )
                self.assertEqual(count, 3)
                self.assertEqual([json.loads(line) for line in extended.splitlines()],
                                 [row | dict.fromkeys(SUPPLEMENT_FIELDS) for row in rows])
        with self.assertRaisesRegex(CohortError, "blank_template_role_mismatch"):
            extended_blank_slots(**base, role="review_b", blank_slots=self.frozen, expected_slots_sha256=_sha(self.frozen))
        filled = _jsonl([self.a[0], *self.frozen_rows[1:]])
        with self.assertRaisesRegex(CohortError, "nonblank_review_slot"):
            extended_blank_slots(**base, role="review_a", blank_slots=filled, expected_slots_sha256=_sha(filled))

    def test_cli_publishes_only_complete_gold_and_excludes_quote_from_pending_file(self):
        root = Path(__file__).resolve().parents[1] / ".pytest-tmp" / f"paired-gold-{uuid4().hex}"
        root.mkdir(parents=True)
        options = self.options(third=self.third)
        command = [
            "prepare_atomic_paired_gold.py", "--reviewer-a-id", "pseudonym-a",
            "--reviewer-b-id", "pseudonym-b", "--adjudicator-id", "pseudonym-c",
        ]
        adjudication = []
        gold_path, pending_path = root / "gold.json", root / "pending.json"
        paths = []
        try:
            for arg in ("cohort", "frozen-slots", "corpus", "review-a", "review-b", "adjudication"):
                content = options[arg.replace("-", "_")]
                path = root / arg
                paths.append(path)
                path.write_bytes(content)
                target = adjudication if arg == "adjudication" else command
                target.extend([f"--{arg}", str(path), f"--{arg}-sha256", _sha(content)])
            for name, data in self.docs.items():
                path = root / name
                paths.append(path)
                path.write_bytes(data)
                command.extend(["--document", str(path)])
            with (patch("sys.argv", [*command, "--gold-output", str(gold_path)]), redirect_stdout(StringIO()),
                  redirect_stderr(StringIO()), self.assertRaises(SystemExit) as exit_code):
                main()
            self.assertEqual(exit_code.exception.code, 1)
            self.assertFalse(gold_path.exists())
            with patch("sys.argv", [*command, "--pending-output", str(pending_path)]), redirect_stdout(StringIO()):
                main()
            self.assertNotIn("Private", pending_path.read_text(encoding="utf-8"))
            stdout = StringIO()
            with patch("sys.argv", [*command, *adjudication, "--gold-output", str(gold_path)]), redirect_stdout(stdout):
                main()
            gold_payload = gold_path.read_bytes()
            self.assertEqual(json.loads(stdout.getvalue())["gold_sha256"], _sha(gold_payload))
            self.assertEqual(len(_parse(Gold, gold_payload).labels), 3)
            with (patch("sys.argv", [*command, *adjudication, "--gold-output", str(gold_path)]),
                  redirect_stdout(StringIO()), redirect_stderr(StringIO()), self.assertRaises(SystemExit) as reused):
                main()
            self.assertEqual(reused.exception.code, 2)
            self.assertEqual(gold_path.read_bytes(), gold_payload)
        finally:
            for path in (*paths, gold_path, pending_path):
                path.unlink(missing_ok=True)
            root.rmdir()
