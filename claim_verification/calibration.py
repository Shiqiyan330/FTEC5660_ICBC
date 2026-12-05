"""Evaluate and apply a veto-only correctness calibrator for atomic verdicts."""

import hashlib
import hmac
import json
import math
import re
import sys
from collections import defaultdict
from dataclasses import replace
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path
from typing import Literal

import numpy as np
from pydantic import BaseModel, ConfigDict, Field, StrictBool

from .atomic_pipeline import AtomicResult


Digest = str
Decision = Literal["Verified", "Contradicted", "Abstain"]
Split = Literal["development", "calibration", "blind"]
HEX = re.compile(r"[a-f0-9]{64}")
FEATURES = (
    "intercept", "contradicted", "evidence_count", "replayable_calculation",
    "counter_evidence_found", "tool_replay_matched",
)
EVIDENCE_CODES = {"tool_comparison", "located_counter_evidence", "located_support"}


class Record(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)


class Rating(Record):
    reviewer_id: str
    decision: Decision
    serious_if_wrong: StrictBool


class Label(Record):
    issuer_id: str
    report_id: str
    report_sha256: Digest
    atomic_claim_id: str
    split: Split
    ratings: list[Rating] = Field(min_length=2, max_length=2)
    adjudication: Rating | None = None


class Gold(Record):
    source: Literal["independent_human_review"]
    labels: list[Label] = Field(min_length=3)


class Prediction(Record):
    report_sha256: Digest
    atomic_claim_id: str
    decision: Decision
    reason_code: str
    evidence_ids: list[str]
    calculation_trace_ids: list[str]
    reflection: dict | None = None


class Predictions(Record):
    pipeline_fingerprint: Digest
    results: list[Prediction] = Field(min_length=3)


class CalibrationError(ValueError):
    """A requested runtime calibrator is unavailable or not approved."""


class CalibrationConfig(Record):
    pipeline_fingerprint: Digest
    threshold: float = Field(gt=0, lt=1)
    min_calibration_issuers: int = Field(default=5, ge=5)
    min_blind_accepted: int = Field(default=150, ge=150)
    min_explicit_coverage: float = Field(default=.80, ge=.80, le=1)
    max_severe_issuer_risk: float = Field(default=.01, gt=0, le=.01)


def _digest(value: str) -> str:
    if HEX.fullmatch(value) is None:
        raise ValueError("invalid_fingerprint")
    return value


def _identifier(value: str) -> str:
    normalized = " ".join(value.split()).casefold()
    if not normalized:
        raise ValueError("empty_calibration_identifier")
    return normalized


def _key(record) -> tuple[str, str]:
    return _digest(record.report_sha256), _identifier(record.atomic_claim_id)


def _reviewed(labels, results, *, prediction_split: Split | None = None) -> dict[str, list[tuple]]:
    by_key = {}
    issuer_split = {}
    report_assignment = {}
    digest_assignment = {}
    for label in labels:
        key = _key(label)
        issuer, report = _identifier(label.issuer_id), _identifier(label.report_id)
        if key in by_key or issuer_split.setdefault(issuer, label.split) != label.split:
            raise ValueError("duplicate_claim_or_issuer_split_leak")
        assignment = (issuer, label.split)
        if (report_assignment.setdefault(report, (key[0], assignment)) != (key[0], assignment)
                or digest_assignment.setdefault(key[0], (report, assignment)) != (report, assignment)):
            raise ValueError("report_split_leak_or_fingerprint_mismatch")
        reviewers = {_identifier(rating.reviewer_id) for rating in label.ratings}
        if len(reviewers) != 2:
            raise ValueError("independent_reviewers_required")
        verdicts = {(rating.decision, rating.serious_if_wrong) for rating in label.ratings}
        if len(verdicts) > 1:
            if label.adjudication is None or _identifier(label.adjudication.reviewer_id) in reviewers:
                raise ValueError("independent_adjudicator_required")
            truth = label.adjudication
        else:
            if label.adjudication is not None:
                raise ValueError("unexpected_adjudication")
            truth = label.ratings[0]
        by_key[key] = (label, truth)
    splits = [prediction_split] if prediction_split is not None else ["development", "calibration", "blind"]
    cohorts: dict[str, list[tuple]] = {name: [] for name in splits}
    expected = {key for key, (label, _) in by_key.items() if label.split in cohorts}
    matched = set()
    for result in results:
        key = _key(result)
        if key in matched or key not in expected:
            raise ValueError("calibration_predictions_mismatch")
        matched.add(key)
        label, truth = by_key[key]
        cohorts[label.split].append((key, label, truth, result))
    if matched != expected or not all(cohorts.values()):
        raise ValueError("calibration_split_coverage_missing")
    return cohorts


def runtime_fingerprint(settings: dict) -> str:
    """Fingerprint decision-affecting first-party source and runtime modes."""
    root = Path(__file__).resolve().parents[1]
    digest = hashlib.sha256()
    for folder in ("claim_verification", "provenance_search", "case_security"):
        for path in sorted((root / folder).glob("*.py")):
            if path.name.startswith("test_"):
                continue
            digest.update(path.relative_to(root).as_posix().encode())
            digest.update(hashlib.sha256(path.read_bytes()).digest())
    for name in ("scripts/run_atomic_verification.py", "pyproject.toml"):
        digest.update(hashlib.sha256((root / name).read_bytes()).digest())
    dependencies = {}
    for name in ("numpy", "pydantic", "openpyxl", "python-docx", "pymupdf", "pypdf", "rank-bm25"):
        try:
            dependencies[name] = version(name)
        except PackageNotFoundError:
            dependencies[name] = None
    runtime = {"settings": settings, "dependencies": dependencies, "python": sys.version.split()[0]}
    digest.update(json.dumps(runtime, sort_keys=True, allow_nan=False).encode())
    return digest.hexdigest()


def _eligible(result) -> bool:
    return (result.decision in ("Verified", "Contradicted") and result.reason_code in EVIDENCE_CODES
            and bool(result.evidence_ids)
            and (result.reason_code != "tool_comparison" or bool(result.calculation_trace_ids)))


def _features(result):
    reflection = result.reflection or {}
    return (
        1.0, float(result.decision == "Contradicted"), min(len(set(result.evidence_ids)), 5) / 5,
        float(bool(result.calculation_trace_ids)), float(bool(reflection.get("new_ids"))),
        float(reflection.get("tool_replay_matches") is True),
    )


def _sigmoid(value):
    return 1 / (1 + np.exp(-np.clip(value, -40, 40)))


def _fit(features, truth):
    # Fixed L2 penalty gives finite slopes under separation. The intercept is unpenalized.
    beta = np.zeros(len(FEATURES))
    penalty = np.diag([0.0, *([1.0] * (len(FEATURES) - 1))])
    for _ in range(50):
        probability = _sigmoid(features @ beta)
        weights = probability * (1 - probability)
        gradient = features.T @ (probability - truth) + penalty @ beta
        hessian = features.T @ (features * weights[:, None]) + penalty
        step = np.linalg.solve(hessian, gradient)
        beta -= step
        if np.max(np.abs(step)) < 1e-8:
            break
    else:
        raise ValueError("calibration_not_converged")
    return beta


def _one_sided_upper(events, issuers):
    if events == 0:
        return 1 - .05 ** (1 / issuers)
    if events == issuers:
        return 1.0
    constant = math.lgamma(issuers + 1)
    terms = [constant - math.lgamma(index + 1) - math.lgamma(issuers - index + 1)
             for index in range(events + 1)]
    low, high = events / issuers, 1.0
    for _ in range(54):
        mid = (low + high) / 2
        log_cdf = np.logaddexp.reduce([
            term + index * math.log(mid) + (issuers - index) * math.log1p(-mid)
            for index, term in enumerate(terms)
        ])
        if log_cdf > math.log(.05):
            low = mid
        else:
            high = mid
    return high


def _severe(rows):
    return [row for row in rows if row[2].serious_if_wrong and row[2].decision != row[3].decision]


def _baseline_priority(row):
    key, _, _, result = row
    _, _, count, tool, _, replay = _features(result)
    return -tool, -replay, -count, key


def _reliability(probability, truth):
    bins = []
    for lower in range(10):
        selected = (probability >= lower / 10) & (probability < (lower + 1) / 10)
        if lower == 9:
            selected |= probability == 1
        if selected.any():
            bins.append({
                "lower": lower / 10, "count": int(selected.sum()),
                "mean_probability": float(probability[selected].mean()), "accuracy": float(truth[selected].mean()),
            })
    ece = sum(bucket["count"] * abs(bucket["mean_probability"] - bucket["accuracy"]) for bucket in bins)
    return {"bins": bins, "ece": ece / len(truth)}


def _risk_coverage(rows, probability):
    buckets = defaultdict(list)
    for row, score in zip(rows, probability, strict=True):
        buckets[float(score)].append(row)
    snapshots = []
    accepted = wrong = serious = 0
    for probability in sorted(buckets, reverse=True):
        group = buckets[probability]
        accepted += len(group)
        wrong += sum(row[2].decision != row[3].decision for row in group)
        serious += len(_severe(group))
        snapshots.append({"threshold": probability, "coverage": accepted / len(rows),
                          "wrong_rate": wrong / accepted, "severe_error_rate": serious / accepted})
    return snapshots


def evaluate_calibration(*, config_bytes: bytes, expected_config_sha256: str,
                         gold_bytes: bytes, prediction_bytes: bytes) -> dict:
    """Fit on the calibration split and evaluate the frozen configuration on blind labels."""
    config_hash = hashlib.sha256(config_bytes).hexdigest()
    if not hmac.compare_digest(config_hash, _digest(expected_config_sha256)):
        raise ValueError("unapproved_calibration_config")
    config = CalibrationConfig.model_validate_json(config_bytes)
    dataset = Gold.model_validate_json(gold_bytes)
    predictions = Predictions.model_validate_json(prediction_bytes)
    fingerprint = _digest(config.pipeline_fingerprint)
    if predictions.pipeline_fingerprint != fingerprint:
        raise ValueError("calibration_pipeline_mismatch")
    cohorts = _reviewed(dataset.labels, predictions.results)
    calibration = [row for row in cohorts["calibration"] if _eligible(row[3])]
    blind = [row for row in cohorts["blind"] if _eligible(row[3])]
    truth = np.array([row[2].decision == row[3].decision for row in calibration])
    cal_issuers = len({_identifier(row[1].issuer_id) for row in calibration})
    if cal_issuers < config.min_calibration_issuers or not truth.any() or truth.all() or not blind:
        raise ValueError("insufficient_calibration_labels")
    beta = _fit(np.array([_features(row[3]) for row in calibration]), truth)
    probability = _sigmoid(np.array([_features(row[3]) for row in blind]) @ beta)
    blind_truth = np.array([row[2].decision == row[3].decision for row in blind])
    brier = float(np.mean((probability - blind_truth) ** 2))
    baseline_brier = float(np.mean((truth.mean() - blind_truth) ** 2))
    accepted = [row for row, score in zip(blind, probability, strict=True) if score >= config.threshold]
    same_coverage = sorted(blind, key=_baseline_priority)[:len(accepted)]
    severe = _severe(accepted)
    issuers = len({_identifier(row[1].issuer_id) for row in accepted})
    affected = len({_identifier(row[1].issuer_id) for row in severe})
    upper_risk = _one_sided_upper(affected, issuers) if issuers else 1.0
    coverage = len(accepted) / len(blind)
    report = {
        "split_counts": {split: len(rows) for split, rows in cohorts.items()},
        "blind_hard_gate_explicit": len(blind), "blind_accepted": len(accepted), "explicit_coverage": coverage,
        "blind_accepted_issuers": issuers, "blind_severe_errors": len(severe),
        "same_coverage_baseline_severe_errors": len(_severe(same_coverage)),
        "issuer_severe_events": affected, "issuer_severe_risk_upper_95": upper_risk,
        "brier": brier, "uncalibrated_prevalence_brier": baseline_brier,
        "risk_coverage": _risk_coverage(blind, probability),
        **_reliability(probability, blind_truth),
    }
    gates = {
        "blind_sample_size": len(accepted) >= config.min_blind_accepted,
        "explicit_coverage": coverage >= config.min_explicit_coverage,
        "brier_improves": brier < baseline_brier,
        "same_coverage_severe_nonincrease": len(severe) <= len(_severe(same_coverage)),
        "issuer_severe_risk": upper_risk <= config.max_severe_issuer_risk,
    }
    return {
        "schema_version": 1, "pipeline_fingerprint": fingerprint, "config_sha256": config_hash,
        "gold_sha256": hashlib.sha256(gold_bytes).hexdigest(),
        "predictions_sha256": hashlib.sha256(prediction_bytes).hexdigest(),
        "features": list(FEATURES), "coefficients": beta.tolist(), "threshold": config.threshold,
        "report": report, "gates": gates, "eligible_for_release": all(gates.values()),
    }


class CalibrationRouter:
    def __init__(self, coefficients, threshold, artifact_sha256):
        self._coefficients = np.asarray(coefficients)
        self.threshold = threshold
        self.artifact_sha256 = artifact_sha256

    @classmethod
    def load(cls, path, *, expected_sha256: str, pipeline_fingerprint: str):
        try:
            with Path(path).open("rb") as source:
                content = source.read(1_000_001)
            expected_digest = _digest(expected_sha256)
            pipeline_fingerprint = _digest(pipeline_fingerprint)
        except (OSError, ValueError, TypeError):
            raise CalibrationError("calibration_artifact_unavailable") from None
        if len(content) > 1_000_000:
            raise CalibrationError("calibration_artifact_too_large")
        digest = hashlib.sha256(content).hexdigest()
        if not hmac.compare_digest(digest, expected_digest):
            raise CalibrationError("unapproved_calibration_artifact")
        try:
            data = json.loads(content)
            if not isinstance(data, dict):
                raise ValueError
            coefficients = data["coefficients"]
            threshold = data["threshold"]
            gates = data["gates"]
            if not isinstance(gates, dict) or not isinstance(coefficients, list):
                raise ValueError
            for field in ("config_sha256", "gold_sha256", "predictions_sha256"):
                _digest(data[field])
        except (ValueError, KeyError, TypeError):
            raise CalibrationError("calibration_artifact_invalid") from None
        if data.get("pipeline_fingerprint") != pipeline_fingerprint:
            raise CalibrationError("calibration_pipeline_mismatch")
        expected_gates = {
            "blind_sample_size", "explicit_coverage", "brier_improves",
            "same_coverage_severe_nonincrease", "issuer_severe_risk",
        }
        if (data.get("schema_version") != 1 or data.get("eligible_for_release") is not True
                or set(gates) != expected_gates or any(x is not True for x in gates.values())
                or data.get("features") != list(FEATURES)):
            raise CalibrationError("calibration_release_gates_not_met")
        if (len(coefficients) != len(FEATURES) or not all(type(x) in (int, float) and math.isfinite(x) for x in coefficients)
                or type(threshold) not in (int, float) or not 0 < threshold < 1):
            raise CalibrationError("invalid_calibration_parameters")
        return cls(coefficients, threshold, digest)

    def apply(self, result: AtomicResult) -> AtomicResult:
        if not _eligible(result):
            return result
        probability = _sigmoid(np.asarray(_features(result)) @ self._coefficients)
        if probability >= self.threshold:
            return result
        return replace(result, decision="Abstain", reason_code="calibration_veto",
                       reason="Audited correctness confidence is below the release threshold")
