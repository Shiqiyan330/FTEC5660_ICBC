import json
import unittest
from dataclasses import asdict
from hashlib import sha256

from claim_verification.atomic import AtomicClaim
from claim_verification.atomic_pipeline import AtomicVerifier, NumericBinding
from scripts.evaluate_atomic_reflection import evaluate


REPORT_DIGEST = "a" * 64
ANCHOR = {"filename": "fixture.docx", "document_sha256": REPORT_DIGEST, "paragraph": 1}


def _evidence(identifier, sentence):
    return {"evidence_id": identifier, "source_file": "fixture.pdf", "location": {"page": 1}, "content": sentence}


class _FixtureSearch:
    def search(self, query, *, top_k, query_type):
        source = _evidence("support", "Initial supporting statement")
        counter = _evidence("counter", "Counter-evidence statement")
        return {query_type: [source if query_type == "supporting" else counter]}


class _FixtureModel:
    def __init__(self, relation, identifier, quote, *, scope_aligned=True, absence_coverage=False):
        self.relation, self.identifier, self.quote = relation, identifier, quote
        self.scope_aligned = scope_aligned
        self.absence_coverage = absence_coverage

    def invoke_data(self, prompt, data, *, purpose):
        return json.dumps({"relation": self.relation, "scope_aligned": self.scope_aligned,
                           "absence_coverage": self.absence_coverage,
                           "citations": {self.identifier: self.quote}, "reason": "Synthetic judgement"})


class ReflectionEvaluationTests(unittest.TestCase):
    def test_same_run_pair_and_high_materiality_fallback(self):
        claim = AtomicClaim(atomic_claim_id="a1", parent_claim_id="p1", anchor=ANCHOR, quote="Synthetic claim",
                            claim_type="borrower_fact", question="Document question", high_materiality=True)
        judge = _FixtureModel("supports", "e1", "Initial supporting statement")
        critic = _FixtureModel("refutes", "e2", "Counter-evidence statement")
        result, _ = AtomicVerifier(_FixtureSearch(), judge=judge, critic=critic).verify(claim)
        self.assertEqual(result.decision, "Contradicted")
        self.assertEqual(result.evidence_ids, ("counter",))
        self.assertEqual(result.citation_quotes, {"counter": "Counter-evidence statement"})
        pair = result.reflection
        self.assertEqual(pair["first_pass"], {
            "decision": "Verified", "located_evidence_count": 1, "calculation_trace_count": 0,
        })
        self.assertEqual(pair["trigger"], "high_materiality")
        self.assertEqual(pair["new_ids"], ["counter"])
        self.assertGreaterEqual(pair["first_pass_elapsed_ns"], 0)
        self.assertGreaterEqual(pair["reflection_elapsed_ns"], 0)
        self.assertNotIn(claim.quote, json.dumps(pair))
        disabled, _ = AtomicVerifier(_FixtureSearch(), judge=judge, reflection=False).verify(claim)
        self.assertEqual(disabled.decision, "Abstain")
        self.assertEqual(disabled.reason_code, "mandatory_reflection_disabled")
        self.assertIsNone(disabled.reflection)

    def test_new_evidence_can_change_the_effect_of_the_same_relation(self):
        claim = AtomicClaim(atomic_claim_id="a1", parent_claim_id="p1", anchor=ANCHOR, quote="Synthetic claim",
                            claim_type="borrower_fact", question="Document question", high_materiality=True)
        support = _FixtureModel("supports", "e1", "Initial supporting statement")
        different_scope = _FixtureModel("supports", "e2", "Counter-evidence statement", scope_aligned=False)
        rejected, _ = AtomicVerifier(_FixtureSearch(), judge=support, critic=different_scope).verify(claim)
        self.assertEqual((rejected.reflection["first_pass"]["decision"], rejected.decision), ("Verified", "Abstain"))
        self.assertEqual(rejected.evidence_ids, ("counter",))

        coverage = _FixtureModel("supports", "e2", "Counter-evidence statement", absence_coverage=True)
        absence = claim.model_copy(update={"absence_claim": True})
        verified, _ = AtomicVerifier(_FixtureSearch(), judge=support, critic=coverage).verify(absence)
        self.assertEqual((verified.reflection["first_pass"]["decision"], verified.decision), ("Abstain", "Verified"))

    def test_new_opposite_relation_remains_auditable_when_both_abstain(self):
        claim = AtomicClaim(atomic_claim_id="a1", parent_claim_id="p1", anchor=ANCHOR, quote="Synthetic claim",
                            claim_type="borrower_fact", question="Document question", high_materiality=True)
        support = _FixtureModel("supports", "e1", "Initial supporting statement", scope_aligned=False)
        objection = _FixtureModel("refutes", "e2", "Counter-evidence statement", scope_aligned=False)
        result, _ = AtomicVerifier(_FixtureSearch(), judge=support, critic=objection).verify(claim)
        self.assertEqual((result.reflection["first_pass"]["decision"], result.decision), ("Abstain", "Abstain"))
        self.assertEqual((result.reflection["initial_relation"], result.reflection["review_relation"]),
                         ("supports", "refutes"))
        self.assertEqual(result.evidence_ids, ("counter",))

    def test_refutation_from_the_first_pool_still_reaches_the_critic(self):
        claim = AtomicClaim(atomic_claim_id="a1", parent_claim_id="p1", anchor=ANCHOR, quote="Synthetic claim",
                            claim_type="borrower_fact", question="Document question", high_materiality=True)

        class OverlapSearch(_FixtureSearch):
            def search(self, query, *, top_k, query_type):
                if query_type == "supporting":
                    return {"supporting": [
                        _evidence("support", "Initial supporting statement"),
                        _evidence("counter", "Counter-evidence statement"),
                    ]}
                return super().search(query, top_k=top_k, query_type=query_type)

        judge = _FixtureModel("supports", "e1", "Initial supporting statement")
        critic = _FixtureModel("refutes", "e2", "Counter-evidence statement")
        result, _ = AtomicVerifier(OverlapSearch(), judge=judge, critic=critic).verify(claim)
        self.assertEqual(result.decision, "Contradicted")
        self.assertTrue(result.high_materiality)
        self.assertEqual(result.reflection["new_ids"], [])
        self.assertEqual(result.reflection["review_ids"], ["counter"])
        self.assertEqual(result.reflection["review_status"], "assessed")
        self.assertEqual(result.reflection["assessed_counter_ids"], ["counter"])

    def test_recorded_tool_replay_does_not_cover_a_different_table_row(self):
        claim = AtomicClaim(atomic_claim_id="a1", parent_claim_id="p1", anchor=ANCHOR,
                            quote="Revenue was HKD 1 million", claim_type="financial_history",
                            question="Revenue", numeric_claim=True, operator="=", threshold=1,
                            high_materiality=True)

        class CounterTableSearch(_FixtureSearch):
            def search(self, query, *, top_k, query_type):
                response = super().search(query, top_k=top_k, query_type=query_type)
                response[query_type][0]["source_type"] = "table"
                return response

        class ReplayVerifier(AtomicVerifier):
            def compare_numeric_claim(self, claim, evidence):
                return {"comparison": {"status": "pass", "tool_run_id": "fixture-comparison"}}, None

        binding = NumericBinding(evidence_ids=["support"], unit="currency", currency="HKD")
        result, _ = ReplayVerifier(CounterTableSearch(), bindings={"a1": binding}).verify(claim)
        self.assertEqual(result.reflection["review_ids"], ["counter"])
        self.assertEqual(result.reflection["review_status"], "tools_replayed")
        self.assertTrue(result.reflection["tool_replay_matches"])
        self.assertEqual(result.reflection["assessed_counter_ids"], [])

    def test_configured_channel_timeout_routes_material_claim_to_review(self):
        claim = AtomicClaim(atomic_claim_id="a1", parent_claim_id="p1", anchor=ANCHOR, quote="Synthetic claim",
                            claim_type="borrower_fact", question="Document question", high_materiality=True)

        class TimeoutSearch(_FixtureSearch):
            def search(self, query, *, top_k, query_type):
                if query_type == "refuting":
                    return {"refuting": [], "channel_failures": {"visual": "timeout"}}
                return super().search(query, top_k=top_k, query_type=query_type)

        judge = _FixtureModel("supports", "e1", "Initial supporting statement")
        result, _ = AtomicVerifier(TimeoutSearch(), judge=judge).verify(claim)
        self.assertEqual((result.decision, result.reason_code), ("Abstain", "mandatory_retrieval_degraded"))
        self.assertEqual(result.reflection["first_pass"]["decision"], "Verified")
        self.assertEqual(result.reflection["review_status"], "retrieval_degraded")
        self.assertEqual(result.reflection["retrieval_failures"]["counter"], {"visual": "timeout"})
        self.assertEqual(result.reflection["assessed_counter_ids"], [])

    def _fixture(self):
        observations = [
            ("Verified", "Contradicted", "Contradicted", "high_materiality"),
            ("Verified", "Abstain", "Verified", "high_materiality"),
            ("Verified", "Abstain", "Contradicted", "anomaly"),
            ("Verified", "Abstain", "Abstain", "anomaly"),
            ("Abstain", "Verified", "Verified", "anomaly"),
            ("Verified", "Verified", "Verified", None),
        ]
        evidence = _evidence("counter", "Confidential synthetic source text")
        run = {"schema_version": "2.0", "complete": True, "pipeline_fingerprint": "b" * 64,
               "calibration": {"artifact_sha256": None}, "report": "fixture.docx",
               "document_sha256": {"fixture.docx": REPORT_DIGEST}, "evidence": {"counter": evidence}, "results": []}
        labels = []
        for index, (before, after, expected, trigger) in enumerate(observations):
            identifier = f"claim-{index}"
            pair = None if trigger is None else {
                "pair_version": 1, "round": 1, "trigger": trigger, "counter_evidence_ids": ["counter"],
                "new_ids": ["counter"], "first_pass_elapsed_ns": 1_000_000 * (index + 1),
                "reflection_elapsed_ns": 2_000_000 * (index + 1), "first_pass": {
                    "decision": before, "located_evidence_count": int(before != "Abstain"),
                    "calculation_trace_count": 0,
                },
            }
            run["results"].append({
                "atomic_claim_id": identifier, "anchor": ANCHOR, "decision": after,
                "evidence_ids": [] if after == "Abstain" else ["counter"], "calculation_trace_ids": [],
                "reason_code": "synthetic_fixture", "reflection": pair,
            })
            labels.append({
                "issuer_id": "synthetic issuer", "report_id": "fixture report", "report_sha256": REPORT_DIGEST,
                "atomic_claim_id": identifier, "split": "blind", "ratings": [
                    {"reviewer_id": f"reviewer-{reviewer}", "decision": expected, "serious_if_wrong": True}
                    for reviewer in (1, 2)
                ],
            })
        gold = json.dumps({"source": "independent_human_review", "labels": labels}).encode()
        return run, gold, sha256(gold).hexdigest()

    def test_fixed_cohort_and_evidence_metrics(self):
        run, gold, fingerprint = self._fixture()
        evaluation = evaluate([run], gold, fingerprint)
        self.assertEqual(evaluation["blind_claim_count"], 6)
        self.assertEqual(evaluation["triggered_count"], 5)
        self.assertEqual(evaluation["corrected_count"], 3)
        self.assertEqual(evaluation["regressed_count"], 1)
        self.assertEqual(evaluation["high_materiality_regressed_count"], 1)
        self.assertEqual(evaluation["wrong_explicit_to_human_count"], 1)
        self.assertEqual(evaluation["correct_explicit_to_human_count"], 1)
        self.assertEqual(evaluation["net_correction_rate"], .4)
        self.assertEqual(evaluation["first_pass"]["false_verified_count"], 3)
        self.assertEqual(evaluation["final_pass"]["false_verified_count"], 0)
        self.assertEqual(evaluation["final_pass"]["explicit_with_located_evidence_count"], 2)
        self.assertEqual(evaluation["final_explicit_citing_new_evidence_count"], 2)
        self.assertEqual(evaluation["first_pass_p95_ms"], 5)
        self.assertEqual(evaluation["reflection_added_p95_ms"], 10)
        self.assertEqual(evaluation["paired_total_p95_ms"], 15)
        self.assertNotIn(run["evidence"]["counter"]["content"], json.dumps(evaluation))

    def test_rejects_unfrozen_missing_or_calibrated_cases(self):
        run, gold, fingerprint = self._fixture()
        with self.assertRaisesRegex(ValueError, "frozen label"):
            evaluate([run], gold, "0" * 64)
        run["calibration"]["artifact_sha256"] = "c" * 64
        with self.assertRaisesRegex(ValueError, "uncalibrated"):
            evaluate([run], gold, fingerprint)
        run["calibration"]["artifact_sha256"] = None
        run["results"].pop()
        with self.assertRaisesRegex(ValueError, "coverage_missing"):
            evaluate([run], gold, fingerprint)

    def test_rejects_legacy_complete_case_with_budget_denied_claim(self):
        run, gold, fingerprint = self._fixture()
        run["results"][1]["reason_code"] = "model_budget_exhausted"
        with self.assertRaisesRegex(ValueError, "denied model reservations"):
            evaluate([run], gold, fingerprint)

    def test_materiality_denominator_includes_policy_exemptions(self):
        run, gold, fingerprint = self._fixture()
        result = run["results"][0]
        result["high_materiality"] = True
        with self.assertRaisesRegex(ValueError, "requires an audited review"):
            evaluate([run], gold, fingerprint)
        result["reflection"]["review_status"] = "assessed"
        exempt = run["results"][-1]
        exempt.update(high_materiality=True, reason_code="prospective", decision="Abstain", evidence_ids=[])
        evaluation = evaluate([run], gold, fingerprint)
        self.assertEqual(evaluation["claims_with_materiality_recorded"], 2)
        self.assertEqual(evaluation["high_materiality_count"], 2)
        self.assertEqual(evaluation["high_materiality_review_exempt_count"], 1)
        self.assertEqual(evaluation["high_materiality_review_status_counts"], {"assessed": 1})


if __name__ == "__main__":
    unittest.main()
