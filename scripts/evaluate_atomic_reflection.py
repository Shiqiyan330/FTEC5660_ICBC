"""Measure reflection against the first pass from the same blind evaluation runs."""

import argparse
import json
import sys
from collections import Counter
from hashlib import sha256
from math import ceil
from pathlib import Path
from typing import Literal

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from pydantic import Field

from claim_verification.atomic_pipeline import _locatable
from claim_verification.calibration import Decision, Gold, Record, _digest, _reviewed


class Pass(Record):
    decision: Decision
    located_evidence_count: int = Field(ge=0, strict=True)
    calculation_trace_count: int = Field(ge=0, strict=True)


class Pair(Record):
    pair_version: Literal[1]
    round: Literal[1]
    trigger: Literal["anomaly", "high_materiality"]
    first_pass: Pass
    counter_evidence_ids: list[str]
    new_ids: list[str]
    review_ids: list[str] | None = None
    review_status: Literal[
        "retrieval_degraded", "no_additional_evidence", "model_unavailable", "assessment_failed", "assessed",
        "tools_replayed",
    ] | None = None
    first_pass_elapsed_ns: int = Field(ge=0, strict=True)
    reflection_elapsed_ns: int = Field(ge=0, strict=True)


class Prediction(Record):
    report_sha256: str
    atomic_claim_id: str
    final: Pass
    reflection: Pair | None
    final_cites_new_evidence: bool
    final_cites_review_evidence: bool = False
    high_materiality: bool | None = None
    review_exempt: bool = False


def _predictions(runs):
    predictions = []
    fingerprint = None
    for run in runs:
        if (run.get("schema_version") != "2.0" or run.get("complete") is not True
                or (run.get("calibration") or {}).get("artifact_sha256")):
            raise ValueError("A complete uncalibrated v2 run is required")
        current = _digest(run["pipeline_fingerprint"])
        if fingerprint is not None and fingerprint != current:
            raise ValueError("Reflection run fingerprints differ")
        fingerprint = current
        report_digest = run["document_sha256"][run["report"]]
        for result in run["results"]:
            if result["anchor"]["document_sha256"] != report_digest:
                raise ValueError("Prediction anchor differs from the report fingerprint")
            if result["reason_code"] == "model_budget_exhausted":
                raise ValueError("Reflection evaluation requires a run without denied model reservations")
            if result["reason_code"] in {"calibration_veto", "mandatory_reflection_disabled"}:
                raise ValueError("Reflection-only evaluation requires enabled reflection and no calibration")
            pair = result["reflection"]
            parsed = None if pair is None else Pair.model_validate(
                {key: pair[key] for key in Pair.model_fields if key in pair}
            )
            if parsed and not set([*parsed.new_ids, *(parsed.review_ids or [])]) <= set(parsed.counter_evidence_ids):
                raise ValueError("Reviewed evidence must come from counter-evidence retrieval")
            high_materiality = result.get("high_materiality")
            exempt = result["reason_code"] in {"prospective", "framework_or_term_unmapped"}
            if high_materiality is True and not exempt and (not parsed or parsed.trigger != "high_materiality"
                                                            or parsed.review_status is None):
                raise ValueError("Applicable high materiality requires an audited review")
            cited = set(result["evidence_ids"])
            located = {identifier for identifier in cited if _locatable(run["evidence"].get(identifier, {}))}
            if located != cited:
                raise ValueError("A cited source is absent from the case evidence")
            predictions.append(Prediction(
                report_sha256=report_digest, atomic_claim_id=result["atomic_claim_id"], reflection=parsed,
                final=Pass(decision=result["decision"], located_evidence_count=len(located),
                           calculation_trace_count=len(set(result["calculation_trace_ids"]))),
                final_cites_new_evidence=bool(parsed and located.intersection(parsed.new_ids)),
                final_cites_review_evidence=bool(parsed and located.intersection(parsed.review_ids or [])),
                high_materiality=high_materiality, review_exempt=exempt,
            ))
    return fingerprint, predictions


def _rate(numerator, denominator):
    return numerator / denominator if denominator else None


def _stage(rows, stage):
    decisions = [(truth.decision, result.final if stage == "final" else result.reflection.first_pass)
                 for _, _, truth, result in rows]
    covered = [(gold, predicted) for gold, predicted in decisions if predicted.decision != "Abstain"]
    eligible = sum(gold != "Abstain" for gold, _ in decisions)
    eligible_covered = sum(gold != "Abstain" for gold, _ in covered)
    verified = [(gold, predicted) for gold, predicted in covered if predicted.decision == "Verified"]
    false_verified = sum(gold != "Verified" for gold, _ in verified)
    correct = sum(gold == predicted.decision for gold, predicted in decisions)
    return {
        "decision_counts": dict(Counter(predicted.decision for _, predicted in decisions)),
        "correct": correct,
        "accuracy": _rate(correct, len(decisions)),
        "eligible_count": eligible,
        "explicit_count": len(covered),
        "coverage_all": _rate(len(covered), len(decisions)),
        "eligible_covered_count": eligible_covered,
        "coverage_when_gold_explicit": _rate(eligible_covered, eligible),
        "explicit_precision": _rate(sum(gold == predicted.decision for gold, predicted in covered), len(covered)),
        "false_verified_count": false_verified,
        "false_verified_rate_among_verified": _rate(false_verified, len(verified)),
        "correct_abstain_count": sum(gold == predicted.decision == "Abstain" for gold, predicted in decisions),
        "explicit_with_located_evidence_count": sum(predicted.located_evidence_count > 0 for _, predicted in covered),
        "explicit_with_calculation_trace_count": sum(predicted.calculation_trace_count > 0 for _, predicted in covered),
    }


def _p95_ms(nanoseconds):
    ordered = sorted(nanoseconds)
    return ordered[ceil(.95 * len(ordered)) - 1] / 1_000_000 if ordered else None


def evaluate(runs, gold_bytes, expected_gold_sha256):
    gold_digest = sha256(gold_bytes).hexdigest()
    if gold_digest != _digest(expected_gold_sha256):
        raise ValueError("Gold fingerprint differs from the frozen label set")
    gold = Gold.model_validate_json(gold_bytes)
    fingerprint, predictions = _predictions(runs)
    blind = _reviewed(gold.labels, predictions, prediction_split="blind")["blind"]
    cohort = [row for row in blind if row[3].reflection is not None]
    if not cohort:
        raise ValueError("No paired reflection records are available")
    changes = Counter()
    triggers = Counter()
    for _, _, truth, result in cohort:
        pair = result.reflection
        triggers[pair.trigger] += 1
        before, after = pair.first_pass.decision, result.final.decision
        if before != truth.decision and after == truth.decision:
            changes["corrected"] += 1
        if before == truth.decision and after != truth.decision:
            changes["regressed"] += 1
            changes["high_materiality_regressed"] += pair.trigger == "high_materiality"
        if before != truth.decision and after == "Abstain" and truth.decision != "Abstain" and before != after:
            changes["wrong_explicit_to_human"] += 1
        if before == truth.decision and after == "Abstain" and before != after:
            changes["correct_explicit_to_human"] += 1
        if after != "Abstain" and result.final_cites_new_evidence:
            changes["final_explicit_citing_new_evidence"] += 1
        if after != "Abstain" and result.final_cites_review_evidence:
            changes["final_explicit_citing_review_evidence"] += 1
        changes["triggered_with_new_evidence"] += bool(pair.new_ids)
    first, final = _stage(cohort, "first"), _stage(cohort, "final")
    material = [result for _, _, _, result in blind if result.high_materiality is True]
    return {
        "schema_version": 1,
        "pipeline_fingerprint": fingerprint,
        "gold_sha256": gold_digest,
        "blind_claim_count": len(blind),
        "blind_final": _stage(blind, "final"),
        "triggered_count": len(cohort),
        "trigger_rate": _rate(len(cohort), len(blind)),
        "trigger_counts": dict(triggers),
        "claims_with_materiality_recorded": sum(result.high_materiality is not None for _, _, _, result in blind),
        "high_materiality_count": len(material),
        "high_materiality_review_exempt_count": sum(result.review_exempt for result in material),
        "high_materiality_review_status_counts": dict(Counter(
            result.reflection.review_status for result in material if not result.review_exempt
        )),
        "first_pass": first,
        "final_pass": final,
        "corrected_count": changes["corrected"],
        "regressed_count": changes["regressed"],
        "high_materiality_regressed_count": changes["high_materiality_regressed"],
        "wrong_explicit_to_human_count": changes["wrong_explicit_to_human"],
        "correct_explicit_to_human_count": changes["correct_explicit_to_human"],
        "net_correction_rate": _rate(changes["corrected"] - changes["regressed"], len(cohort)),
        "initially_wrong_recovery_rate": _rate(changes["corrected"], len(cohort) - first["correct"]),
        "initially_correct_regression_rate": _rate(changes["regressed"], first["correct"]),
        "triggered_with_new_evidence_count": changes["triggered_with_new_evidence"],
        "final_explicit_citing_new_evidence_count": changes["final_explicit_citing_new_evidence"],
        "final_explicit_citing_review_evidence_count": changes["final_explicit_citing_review_evidence"],
        "first_pass_p95_ms": _p95_ms(row[3].reflection.first_pass_elapsed_ns for row in cohort),
        "reflection_added_p95_ms": _p95_ms(row[3].reflection.reflection_elapsed_ns for row in cohort),
        "paired_total_p95_ms": _p95_ms(
            row[3].reflection.first_pass_elapsed_ns + row[3].reflection.reflection_elapsed_ns for row in cohort
        ),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--gold", type=Path, required=True)
    parser.add_argument("--gold-sha256", required=True)
    parser.add_argument("--run", action="append", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if args.output.resolve() in {path.resolve() for path in [args.gold, *args.run]}:
        parser.error("--output cannot overwrite an input")
    try:
        report = evaluate([json.loads(path.read_bytes()) for path in args.run],
                          args.gold.read_bytes(), args.gold_sha256)
        data = (json.dumps(report, indent=2, sort_keys=True, allow_nan=False) + "\n").encode()
        args.output.parent.mkdir(parents=True, exist_ok=True)
        with args.output.open("xb") as handle:
            handle.write(data)
    except (OSError, ValueError, TypeError, KeyError, AttributeError) as exc:
        parser.exit(2, f"Reflection evaluation failed ({type(exc).__name__})\n")
    print(f"Evaluated {report['triggered_count']} triggered claims from {report['blind_claim_count']} blind claims")


if __name__ == "__main__":
    main()
