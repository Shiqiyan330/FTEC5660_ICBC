import hashlib
import json
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path

from claim_verification.atomic_pipeline import AtomicResult
from claim_verification.calibration import CalibrationRouter, _one_sided_upper, evaluate_calibration


FINGERPRINT = "a" * 64


def _bytes(data):
    return json.dumps(data, sort_keys=True).encode()


def fixture(blind_count=5):
    config = _bytes({"threshold": .65, "pipeline_fingerprint": FINGERPRINT})
    labels = {"source": "independent_human_review", "labels": []}
    predictions = {"pipeline_fingerprint": FINGERPRINT, "results": []}
    for split, count in (("development", 1), ("calibration", 70), ("blind", blind_count)):
        for index in range(count):
            tag = f"{split}-{index}"
            digest = hashlib.sha256(tag.encode()).hexdigest()
            correct = index % 7 != 6
            rating = {"decision": "Verified" if correct else "Abstain", "serious_if_wrong": True}
            labels["labels"].append({
                "issuer_id": tag, "report_id": tag, "report_sha256": digest, "atomic_claim_id": "item",
                "split": split, "ratings": [{"reviewer_id": person, **rating} for person in ("human-a", "human-b")],
            })
            predictions["results"].append({
                "report_sha256": digest, "atomic_claim_id": "item", "decision": "Verified",
                "reason_code": "tool_comparison" if correct else "located_support",
                "calculation_trace_ids": ["tool"] if correct else [],
                "reflection": {"tool_replay_matches": True} if correct else None,
                "evidence_ids": ["ev1", "ev2", "ev3"] if correct else ["ev1"],
            })
    return config, labels, predictions


def evaluate(config, labels, predictions):
    return evaluate_calibration(config_bytes=config, expected_config_sha256=hashlib.sha256(config).hexdigest(),
                                gold_bytes=_bytes(labels), prediction_bytes=_bytes(predictions))


class CalibrationTest(unittest.TestCase):
    def load(self, artifact, sha=None, fingerprint=FINGERPRINT):
        with tempfile.NamedTemporaryFile(delete=False) as handle:
            content = _bytes(artifact)
            handle.write(content)
            path = Path(handle.name)
        try:
            return CalibrationRouter.load(path, expected_sha256=sha or hashlib.sha256(content).hexdigest(),
                                          pipeline_fingerprint=fingerprint)
        finally:
            path.unlink()

    def test_issuer_and_report_hash_do_not_cross_splits(self):
        for field in ("issuer_id", "report_sha256"):
            with self.subTest(field=field):
                config, labels, predictions = fixture()
                labels["labels"][-1][field] = labels["labels"][0][field]
                if field == "report_sha256":
                    labels["labels"][-1]["atomic_claim_id"] = "other"
                with self.assertRaisesRegex(ValueError, "split_leak"):
                    evaluate(config, labels, predictions)

    def test_label_disagreement_requires_independent_adjudication(self):
        config, labels, predictions = fixture()
        ratings = labels["labels"][0]["ratings"]
        ratings[1]["decision"] = "Abstain"
        with self.assertRaisesRegex(ValueError, "independent_adjudicator_required"):
            evaluate(config, labels, predictions)
        labels["labels"][0]["adjudication"] = {
            "reviewer_id": "human-c", "decision": "Verified", "serious_if_wrong": True,
        }
        self.assertFalse(evaluate(config, labels, predictions)["eligible_for_release"])

    def test_configs_and_run_fingerprints_are_required(self):
        config, labels, predictions = fixture()
        with self.assertRaisesRegex(ValueError, "unapproved_calibration_config"):
            evaluate_calibration(config_bytes=config, expected_config_sha256="c" * 64,
                                 gold_bytes=_bytes(labels), prediction_bytes=_bytes(predictions))
        predictions["pipeline_fingerprint"] = "b" * 64
        with self.assertRaisesRegex(ValueError, "calibration_pipeline_mismatch"):
            evaluate(config, labels, predictions)

    def test_zero_errors_in_small_holdout_cannot_release_artifact(self):
        artifact = evaluate(*fixture())
        self.assertEqual(artifact["report"]["blind_severe_errors"], 0)
        self.assertFalse(artifact["eligible_for_release"])
        self.assertFalse(artifact["gates"]["issuer_severe_risk"])
        with self.assertRaisesRegex(ValueError, "release_gates_not_met"):
            self.load(artifact)
        self.assertGreater(_one_sided_upper(0, 298), .01)
        self.assertLess(_one_sided_upper(0, 299), .01)

    def test_approved_synthetic_artifact_only_vetoes_explicit_decisions(self):
        artifact = evaluate(*fixture(350))
        self.assertTrue(artifact["eligible_for_release"])
        with self.assertRaisesRegex(ValueError, "unapproved_calibration_artifact"):
            self.load(artifact, sha="b" * 64)
        with self.assertRaisesRegex(ValueError, "calibration_pipeline_mismatch"):
            self.load(artifact, fingerprint="b" * 64)
        router = self.load(artifact)
        result = AtomicResult("item", "parent", "Verified", "located_support", "reason", ("evidence",))
        veto = router.apply(result)
        self.assertEqual((veto.decision, veto.reason_code, veto.evidence_ids),
                         ("Abstain", "calibration_veto", ("evidence",)))
        accepted = replace(result, reason_code="tool_comparison", evidence_ids=("ev1", "ev2", "ev3"),
                           calculation_trace_ids=("tool",), reflection={"tool_replay_matches": True})
        self.assertIs(router.apply(accepted), accepted)
        abstained = replace(accepted, decision="Abstain")
        self.assertIs(router.apply(abstained), abstained)


if __name__ == "__main__":
    unittest.main()
