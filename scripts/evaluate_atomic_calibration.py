"""Evaluate a fixed veto calibrator on grouped, independently reviewed claims."""

import argparse
import json
import sys
from hashlib import sha256
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from claim_verification.calibration import evaluate_calibration


def load_predictions(run_paths):
    results = []
    pipeline_fingerprint = None
    for path in run_paths:
        run = json.loads(path.read_bytes())
        calibration = run.get("calibration") or {}
        if (run.get("schema_version") != "2.0" or run.get("complete") is not True
                or calibration.get("supported") is not True or calibration.get("artifact_sha256")):
            raise ValueError("A complete uncalibrated v2 local text run is required")
        fingerprint = run["pipeline_fingerprint"]
        if pipeline_fingerprint is not None and fingerprint != pipeline_fingerprint:
            raise ValueError("Calibration run fingerprints differ")
        pipeline_fingerprint = fingerprint
        report_digest = run["document_sha256"][run["report"]]
        for result in run["results"]:
            if result["anchor"]["document_sha256"] != report_digest:
                raise ValueError("Prediction anchor differs from the report fingerprint")
            if result.get("reason_code") == "calibration_veto":
                raise ValueError("Calibration already applied")
            results.append({
                "report_sha256": report_digest,
                **{key: result[key] for key in (
                    "atomic_claim_id", "decision", "reason_code", "evidence_ids",
                    "calculation_trace_ids", "reflection",
                )},
            })
    return json.dumps({"pipeline_fingerprint": pipeline_fingerprint, "results": results},
                      sort_keys=True, ensure_ascii=False).encode()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("--config-sha256", required=True,
                        help="SHA-256 of the threshold and gate configuration frozen before blind evaluation")
    parser.add_argument("--gold", type=Path, required=True)
    parser.add_argument("--run", action="append", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    inputs = [args.config, args.gold, *args.run]
    if args.output.resolve() in {item.resolve() for item in inputs}:
        parser.error("--output cannot overwrite an input")
    try:
        artifact = evaluate_calibration(
            config_bytes=args.config.read_bytes(), expected_config_sha256=args.config_sha256,
            gold_bytes=args.gold.read_bytes(), prediction_bytes=load_predictions(args.run),
        )
        data = (json.dumps(artifact, indent=2, sort_keys=True, allow_nan=False) + "\n").encode()
        args.output.parent.mkdir(parents=True, exist_ok=True)
        with args.output.open("xb") as handle:
            handle.write(data)
    except (OSError, ValueError, TypeError, KeyError) as exc:
        parser.exit(2, f"Calibration evaluation failed ({type(exc).__name__})\n")
    print(f"Eligible for release: {artifact['eligible_for_release']}; artifact SHA-256: {sha256(data).hexdigest()}")
    if not artifact["eligible_for_release"]:
        parser.exit(1, "Evaluation did not satisfy the release gates.\n")


if __name__ == "__main__":
    main()
