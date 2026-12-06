from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path
import subprocess
import sys
import unittest
from uuid import uuid4

from scripts.adapt_atomic_review_for_paired import adapt as adapt_atomic
from scripts.adapt_legacy_review_for_paired import adapt_many as adapt_legacy
from scripts.evaluate_atomic_paired import NormalizedRun, claim_fingerprint, evaluate


SOURCE = "a" * 64
ROLES = dict(reviewer_a_id="reviewer-a", reviewer_b_id="reviewer-b", adjudicator_id="adjudicator")


def _bytes(value):
    return json.dumps(value, sort_keys=True).encode()


def _hash(value):
    return sha256(value).hexdigest()


def _citation(page=1, region=False, source=SOURCE):
    locator = {"kind": "pdf_region" if region else "pdf_page", "page": page}
    if region:
        locator["bbox"] = [1, 2, 120, 19]
    return {"source_sha256": source, "locator": locator}


def _fixture():
    labels = [
        ("aaa", "1", "Verified", True),
        ("bbb", "1", "Contradicted", False),
        ("ccc", "2", "Verified", False),
        ("ddd", "2", "Abstain", False),
        ("eee", "2", "Verified", False),
        ("fff", "3", "Verified", False),
        ("future", "3", "Abstain", False),
    ]
    cohort_rows, gold_rows, audit_rows = [], [], []
    policy = {"schema_version": 1, "execution_policy_sha256": "e" * 64,
              "v1_pipeline_fingerprint": "b" * 64, "v2_pipeline_fingerprint": "c" * 64,
              "target_answers": 4, "bootstrap_samples": 1000}
    runs = {}
    decisions = {
        "v1": {"aaa": "Verified", "bbb": "Verified", "eee": "Verified", "fff": "Verified"},
        "v2": {"aaa": "Verified", "bbb": "Contradicted", "ccc": "Verified", "ddd": "Verified",
               "fff": "Verified", "future": "Verified"},
    }
    priorities = {"aaa": 60, "bbb": 50, "fff": 40, "ccc": 30, "ddd": 30, "eee": 20, "future": 0}
    for index, (claim, issuer, decision, numeric) in enumerate(labels, start=1):
        key = {"report_sha256": issuer * 64, "atomic_claim_id": claim}
        digest = claim_fingerprint(f"synthetic claim {claim}")
        cohort_rows.append({**key, "issuer_id": issuer, "claim_sha256": digest, "source_sha256s": [SOURCE]})
        finding = {"decision": decision, "objective_fact": claim != "future", "evidence_sufficient": decision != "Abstain",
                   "numeric": numeric, "recalculation_required": numeric,
                   "required_evidence_groups": [[_citation(index, region=True)]] if decision != "Abstain" else []}
        gold_rows.append({**key, "claim_sha256": digest, "ratings": [
            {"reviewer_id": reviewer, **deepcopy(finding)} for reviewer in (ROLES["reviewer_a_id"], ROLES["reviewer_b_id"])
        ]})
        for version, responses in decisions.items():
            run = runs.setdefault(version, {
                "schema_version": 1, "version": version, "complete": True, "raw_run_sha256": [("d" if version == "v1" else "f") * 64],
                "pipeline_fingerprint": policy[f"{version}_pipeline_fingerprint"],
                "execution_policy_sha256": policy["execution_policy_sha256"], "rows": [],
            })
            explicit = claim in responses
            known_bad = (version, claim) == ("v1", "bbb")
            empty = (version, claim) == ("v2", "ccc")
            cites = [] if empty or not explicit else [_citation(index if claim != "bbb" else 20)]
            trace_ids = ["formula-replay-trace"] if (version, claim) == ("v2", "aaa") else []
            run["rows"].append({
                **key, "decision": responses.get(claim, "Abstain"),
                "priority": priorities[claim] if explicit else None, "citations": cites,
                "unresolved_citation_count": int(known_bad), "calculation_trace_ids": trace_ids,
            })
            if not explicit:
                continue
            rating = {
                "locators_valid": not known_bad,
                "evidence_entails_output": decision != "Abstain" and not (
                    known_bad or empty or (version, claim) == ("v1", "aaa")
                ),
                "numeric_observation": ("matches" if version == "v2" else "mismatch") if numeric else "not_applicable",
                "calculation_replay": ("matched" if trace_ids else "missing") if numeric else "not_applicable",
            }
            audit_rows.append((version, {**key, "ratings": [
                {"reviewer_id": reviewer, **rating} for reviewer in (ROLES["reviewer_a_id"], ROLES["reviewer_b_id"])
            ]}))
    return {
        "policy": policy, "cohort": {"schema_version": 1, "case_split": "development", "rows": cohort_rows},
        "gold": {"schema_version": 1, "source": "independent_human_review", "roles": ROLES, "labels": gold_rows},
        **runs,
        "audit": {"schema_version": 1, "source": "independent_output_review", "roles": ROLES, "reviews": audit_rows},
        "signoff": {"schema_version": 1, "source": "evaluation_custodian_signoff", "custodian_id": "custodian",
                    "gold_frozen_before_outputs": True, "reviewers_blinded_to_system_identity": True},
    }


def _signed(inputs):
    inputs = deepcopy(inputs)
    serialized = {"cohort": _bytes(inputs["cohort"])}
    for key in ("policy", "gold", "audit", "v1", "v2"):
        inputs[key]["cohort_sha256"] = _hash(serialized["cohort"])
    for key in ("policy", "gold", "v1", "v2"):
        serialized[key] = _bytes(inputs[key])
    inputs["audit"]["gold_sha256"] = _hash(serialized["gold"])
    inputs["audit"]["reviews"] = [
        {**review, "run_sha256": _hash(serialized[version])} for version, review in inputs["audit"]["reviews"]
    ]
    serialized["audit"] = _bytes(inputs["audit"])
    inputs["signoff"].update({f"{key}_sha256": _hash(payload) for key, payload in serialized.items()})
    serialized["signoff"] = _bytes(inputs["signoff"])
    return {**{f"{key}_bytes": payload for key, payload in serialized.items()},
            "expected_policy_sha256": _hash(serialized["policy"]), "expected_signoff_sha256": _hash(serialized["signoff"])}


class PairedEvaluationTest(unittest.TestCase):
    def setUp(self):
        self.inputs = _fixture()

    def _score(self):
        return evaluate(**_signed(self.inputs))

    def _row(self, version, claim):
        return next(row for row in self.inputs[version]["rows"] if row["atomic_claim_id"] == claim)

    def _audit(self, version, claim):
        return next(row for owner, row in self.inputs["audit"]["reviews"]
                    if (owner, row["atomic_claim_id"]) == (version, claim))

    def _correct_matched(self):
        self._row("v1", "bbb").update(decision="Contradicted", unresolved_citation_count=0)
        self._row("v2", "ccc")["citations"] = [_citation(3)]
        for version, claim, observation in (
            ("v1", "aaa", "matches"), ("v1", "bbb", "not_applicable"), ("v2", "ccc", "not_applicable")
        ):
            for rating in self._audit(version, claim)["ratings"]:
                rating.update(locators_valid=True, evidence_entails_output=True, numeric_observation=observation)

    def test_pairs_same_count_and_counts_each_fact_once(self):
        report = self._score()
        v1, v2 = (report["variants"][version] for version in ("v1", "v2"))
        self.assertEqual((v1["natural"]["answered"], v2["natural"]["answered"]), (4, 5))
        self.assertEqual((v1["matched"]["answered"], v2["matched"]["answered"]), (4, 4))
        self.assertEqual((v1["matched"]["errors"], v2["matched"]["errors"]), (2, 1))
        self.assertEqual(v1["matched"]["categories"], {"fabricated_or_wrong_locator": 1,
                         "non_entailing_or_incomplete_evidence": 1, "numeric_mismatch": 1, "wrong_decision": 1})
        self.assertEqual(v2["matched"]["categories"], {"missing_evidence": 1})
        self.assertEqual(v2["natural"]["categories"]["wrong_decision"], 1)
        self.assertEqual(v2["non_objective_explicit"], 1)
        self.assertEqual(v2["correct_abstentions"], 0)
        self.assertEqual(report["comparison"]["relative_error_reduction"], .5)
        self.assertTrue(report["gates"]["same_coverage_fact_error_reduction"])
        self.assertTrue(report["gates"]["verified_numeric_provenance"])
        self.assertTrue(report["gates"]["evidence_sufficient_coverage"])
        self.assertFalse(report["comparison_gates_met"])

    def test_formal_policy_requires_provider_semantic_baseline(self):
        self.inputs["policy"]["require_provider_v1"] = True
        execution = {"mode": "v1_bm25_semantic", "transport": "injected"}
        self.inputs["v1"]["v1_execution"] = execution
        with self.assertRaisesRegex(ValueError, "requires provider-backed v1 semantic replay"):
            self._score()
        execution["transport"] = "provider"
        self.assertEqual(self._score()["v1_execution"], execution)

    def test_reports_reproducible_paired_issuer_uncertainty(self):
        report = self._score()
        uncertainty = report["comparison"]["issuer_cluster_uncertainty"]
        self.assertEqual(uncertainty["issuers"], 3)
        self.assertEqual(uncertainty["samples"], 1000)
        self.assertLess(uncertainty["relative_samples"], uncertainty["samples"])
        lo, hi = uncertainty["absolute_error_rate_reduction_95"]
        self.assertLess(lo, hi)
        self.assertLess(lo, report["comparison"]["absolute_error_rate_reduction"])
        self.assertGreater(hi, report["comparison"]["absolute_error_rate_reduction"])
        self.inputs["v2"]["rows"].reverse()
        self.assertEqual(self._score()["comparison"]["issuer_cluster_uncertainty"], uncertainty)

    def test_frozen_target_cannot_be_replaced_with_common_answer_subset(self):
        self.inputs["policy"]["target_answers"] = 5
        report = self._score()
        self.assertEqual(report["comparison"], {"status": "insufficient_explicit_answers"})
        self.assertFalse(report["gates"]["same_coverage_fact_error_reduction"])

    def test_zero_baseline_requires_zero_errors_and_no_relative_claim(self):
        self._correct_matched()
        report = self._score()
        self.assertIsNone(report["comparison"]["relative_error_reduction"])
        self.assertIsNone(report["comparison"]["issuer_cluster_uncertainty"]["relative_error_reduction_95"])
        self.assertTrue(report["gates"]["same_coverage_fact_error_reduction"])
        for rating in self._audit("v2", "ccc")["ratings"]:
            rating["evidence_entails_output"] = False
        self.assertFalse(self._score()["gates"]["same_coverage_fact_error_reduction"])

    def test_full_synthetic_cohort_meets_only_the_offline_comparison_gates(self):
        self.inputs["cohort"]["case_split"] = "blind"
        templates = {
            "cohort": self.inputs["cohort"]["rows"][0],
            "gold": self.inputs["gold"]["labels"][0],
            "v1": self._row("v1", "aaa"),
            "v2": self._row("v2", "aaa"),
            "audit_v1": self._audit("v1", "aaa"),
            "audit_v2": self._audit("v2", "aaa"),
        }
        collections = {
            "cohort": self.inputs["cohort"]["rows"],
            "gold": self.inputs["gold"]["labels"],
            "v1": self.inputs["v1"]["rows"],
            "v2": self.inputs["v2"]["rows"],
        }
        for collection in (*collections.values(), self.inputs["audit"]["reviews"]):
            collection.clear()
        for index in range(150):
            report = index // 15
            key = {"report_sha256": _hash(f"synthetic report {report}".encode()), "atomic_claim_id": f"claim-{index}"}
            digest = claim_fingerprint(f"synthetic fact {index}")
            for name, collection in collections.items():
                row = {**deepcopy(templates[name]), **key}
                if name in {"cohort", "gold"}:
                    row["claim_sha256"] = digest
                if name == "cohort":
                    row["issuer_id"] = f"issuer-{report // 2}"
                    row["report_anchor"] = {"kind": "docx_paragraph", "paragraph": 1 + index % 15}
                collection.append(row)
            for version in ("v1", "v2"):
                audit = {**deepcopy(templates[f"audit_{version}"]), **key}
                self.inputs["audit"]["reviews"].append((version, audit))
        self.inputs["policy"]["target_answers"] = 150
        result = self._score()
        self.assertEqual((result["claim_count"], result["report_count"], result["issuer_count"]), (150, 10, 5))
        self.assertTrue(result["comparison_gates_met"])

    def test_recalculation_provenance_is_a_separate_gate(self):
        self._row("v2", "aaa")["calculation_trace_ids"] = []
        for rating in self._audit("v2", "aaa")["ratings"]:
            rating["calculation_replay"] = "missing"
        report = self._score()
        v1, v2 = (report["variants"][version] for version in ("v1", "v2"))
        self.assertEqual(v1["required_calculation_replay"], {"missing": 1})
        self.assertNotIn("required_calculation_replay_missing", v1["matched"]["categories"])
        self.assertEqual(v2["matched"]["categories"]["required_calculation_replay_missing"], 1)
        self.assertFalse(report["gates"]["same_coverage_fact_error_reduction"])
        self.assertFalse(report["gates"]["verified_numeric_provenance"])

    def test_failed_calculation_is_an_error_even_with_a_matching_verdict(self):
        for rating in self._audit("v2", "aaa")["ratings"]:
            rating["calculation_replay"] = "failed"
        report = self._score()
        self.assertEqual(report["variants"]["v2"]["matched"]["categories"]["calculation_replay_failed"], 1)
        self.assertFalse(report["gates"]["verified_numeric_provenance"])

    def test_audit_must_account_for_required_replay(self):
        for rating in self._audit("v2", "aaa")["ratings"]:
            rating["calculation_replay"] = "not_applicable"
        with self.assertRaisesRegex(ValueError, "required calculation replay"):
            self._score()

    def test_raw_artifacts_from_both_adapters_preserve_scoring_failures(self):
        inputs = self.inputs
        keep = {"aaa", "bbb", "ddd"}
        inputs["policy"]["target_answers"] = 2
        for rows in (inputs["cohort"]["rows"], inputs["gold"]["labels"]):
            rows[:] = [row for row in rows if row["atomic_claim_id"] in keep]
        inputs["audit"]["reviews"] = [
            (version, row) for version, row in inputs["audit"]["reviews"]
            if row["atomic_claim_id"] in {"aaa", "bbb"}
        ]
        for rating in self._audit("v1", "aaa")["ratings"]:
            rating.update(evidence_entails_output=True, numeric_observation="matches")
        for rating in self._audit("v2", "aaa")["ratings"]:
            rating["calculation_replay"] = "failed"

        cohort = _bytes(inputs["cohort"])
        pin = _hash(cohort)
        policy = inputs["policy"]
        policy["cohort_sha256"] = pin
        legacy_cases, atomic_runs = [], []
        for report_id in ("1", "2"):
            report_sha = report_id * 64
            rows = [row for row in inputs["cohort"]["rows"] if row["report_sha256"] == report_sha]
            document = "report.docx"
            evidence_source = "original.pdf"
            trace_id = "f" * 64
            label = {"aaa": "supported", "bbb": "refuted", "ddd": "insufficient_evidence"}
            ids = [row["atomic_claim_id"] for row in rows]
            queries = [{"query_id": claim, "text": f"synthetic claim {claim}"} for claim in ids]
            manifest = _bytes({"report": {"reviewed": True}, "parts": [{
                "part_id": "p1", "type": "unstructured", "content": f"Synthetic report {report_id}",
                "location": {"type": "docx", "file": document}, "queries": queries,
            }]})
            mapping = _bytes({"schema_version": "1.0", "manifest_sha256": _hash(manifest),
                              "cohort_sha256": pin, "report_sha256": report_sha,
                              "source_document_sha256": {evidence_source: SOURCE},
                              "mappings": [{"part_id": "p1", "question_id": claim, "atomic_claim_id": claim}
                                           for claim in ids]})
            legacy = _bytes({"complete": True, "part_count": 1, "expected_part_count": 1, "results": [{
                "claim_id": "p1", "status": "needs_review", "review": {"llm_errors": []},
                "question_results": [{"question_id": claim, "status": label[claim],
                                      "evidence_ids": [claim] if claim != "ddd" else []} for claim in ids],
                "evidence": [{"evidence_id": "aaa", "source_file": evidence_source, "source_type": "pdf",
                              "location": {"page": 1}, "content": "Original evidence"}] if "aaa" in ids else [],
            }]})
            legacy_cases.append({"manifest_bytes": manifest, "legacy_run_bytes": legacy,
                                 "expected_legacy_run_sha256": _hash(legacy),
                                 "mapping_bytes": mapping, "expected_mapping_sha256": _hash(mapping)})
            decisions = {"aaa": "Verified", "bbb": "Contradicted", "ddd": "Abstain"}
            atomic = _bytes({
                "schema_version": "2.0", "complete": True, "extraction_errors": [],
                "metrics": {"usage": {"calls": 0}}, "pipeline_fingerprint": policy["v2_pipeline_fingerprint"],
                "report": document, "document_sha256": {document: report_sha, evidence_source: SOURCE},
                "results": [{
                    "atomic_claim_id": claim, "quote": f"synthetic claim {claim}",
                    "anchor": {"filename": document, "document_sha256": report_sha},
                    "decision": decisions[claim], "reason_code": "synthetic",
                    "evidence_ids": [claim] if claim != "ddd" else [],
                    "calculation_trace_ids": [trace_id] if claim == "aaa" else [],
                    "calculation": {"comparison": {"tool_run_id": trace_id}} if claim == "aaa" else None,
                } for claim in ids],
                "evidence": {claim: {"evidence_id": claim, "source_file": evidence_source, "content": "Original evidence",
                                     "location": {"document_id": SOURCE, "page": 1 if claim == "aaa" else 2}}
                             for claim in ids if claim != "ddd"},
            })
            atomic_runs.append((atomic, _hash(atomic)))
        inputs["v1"] = adapt_legacy(cases=legacy_cases, policy_bytes=_bytes(policy),
                                    expected_policy_sha256=_hash(_bytes(policy)), cohort_bytes=cohort)
        inputs["v2"] = adapt_atomic(cohort, atomic_runs, cohort_sha256=pin,
                                    execution_policy_sha256=policy["execution_policy_sha256"]).model_dump(mode="json")
        report = self._score()
        self.assertEqual(report["variants"]["v1"]["matched"]["categories"], {"fabricated_or_wrong_locator": 1})
        self.assertEqual(report["variants"]["v2"]["matched"]["categories"], {"calculation_replay_failed": 1})
        self.assertEqual(report["variants"]["v2"]["correct_abstentions"], 1)
        policy["target_answers"] = 3
        self.assertEqual(self._score()["comparison"]["status"], "insufficient_explicit_answers")

    def test_arbitrates_evidence_disagreement_even_when_verdict_matched(self):
        gold = self.inputs["gold"]["labels"][0]
        gold["ratings"][1]["required_evidence_groups"][0][0]["locator"]["page"] = 2
        with self.assertRaisesRegex(ValueError, "disputed findings"):
            self._score()
        gold["adjudication"] = deepcopy(gold["ratings"][0])
        gold["adjudication"]["reviewer_id"] = ROLES["adjudicator_id"]
        audit = self._audit("v2", "bbb")
        audit["ratings"][1]["evidence_entails_output"] = False
        with self.assertRaisesRegex(ValueError, "disputed findings"):
            self._score()
        audit["adjudication"] = deepcopy(audit["ratings"][0])
        audit["adjudication"]["reviewer_id"] = ROLES["adjudicator_id"]
        self.assertEqual(self._score()["variants"]["v2"]["matched"]["errors"], 1)

    def test_custodian_is_independent_and_pins_exact_run(self):
        signed = _signed(self.inputs)
        signed["v2_bytes"] += b" "
        with self.assertRaisesRegex(ValueError, "does not bind"):
            evaluate(**signed)
        signed = _signed(self.inputs)
        signed["expected_policy_sha256"] = "0" * 64
        with self.assertRaisesRegex(ValueError, "fingerprint mismatch"):
            evaluate(**signed)
        self.inputs["signoff"]["custodian_id"] = "REVIEWER-A"
        with self.assertRaisesRegex(ValueError, "custodian must be independent"):
            self._score()

    def test_wrong_source_cannot_be_audited_as_valid_locator(self):
        self._row("v2", "bbb")["citations"][0]["source_sha256"] = "e" * 64
        with self.assertRaisesRegex(ValueError, "submitted citation locations"):
            self._score()

    def test_rejects_missing_claim_missing_audit_and_duplicate_claim(self):
        rows = self.inputs["v1"]["rows"]
        last = rows.pop()
        with self.assertRaisesRegex(ValueError, "exactly the frozen cohort"):
            self._score()
        rows.extend((last, last))
        with self.assertRaisesRegex(ValueError, "duplicate row"):
            self._score()
        rows.pop()
        self.inputs["audit"]["reviews"].pop()
        with self.assertRaisesRegex(ValueError, "exactly every explicit verdict"):
            self._score()

    def test_run_uses_strict_numbers_and_optional_priority(self):
        raw = json.loads(_signed(self.inputs)["v2_bytes"])
        raw["rows"][0].pop("priority")
        self.assertIsNone(NormalizedRun.model_validate_json(_bytes(raw)).rows[0].priority)
        raw["complete"] = 1
        with self.assertRaises(ValueError):
            NormalizedRun.model_validate_json(_bytes(raw))
        self.assertEqual(claim_fingerprint(" A  B\t。 "), claim_fingerprint("A B 。"))
        self.assertNotEqual(claim_fingerprint("A B 。"), claim_fingerprint("a b 。"))

    def test_cli_emits_diagnostic_and_will_not_overwrite(self):
        signed = _signed(self.inputs)
        root = Path(__file__).resolve().parents[1]
        work = root / ".pytest-tmp" / f"paired-evaluation-{uuid4().hex}"
        work.mkdir(parents=True)
        try:
            args = [sys.executable, "-B", str(root / "scripts/evaluate_atomic_paired.py")]
            for key in ("cohort", "policy", "gold", "v1", "v2", "audit", "signoff"):
                input_path = work / f"{key}.json"
                input_path.write_bytes(signed[f"{key}_bytes"])
                args.extend((f"--{key}", str(input_path)))
            result_path = work / "result.json"
            args.extend(("--output", str(result_path), "--policy-sha256", signed["expected_policy_sha256"],
                         "--signoff-sha256", signed["expected_signoff_sha256"]))
            result = subprocess.run(args, cwd=work, capture_output=True)
            self.assertEqual(result.returncode, 1, result.stderr)
            self.assertEqual(json.loads(result_path.read_bytes())["case_split"], "development")
            self.assertEqual(subprocess.run(args, cwd=work, capture_output=True).returncode, 2)
        finally:
            for path in work.iterdir():
                path.unlink()
            work.rmdir()


if __name__ == "__main__":
    unittest.main()
