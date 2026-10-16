"""Evaluate verification output against the reviewed ground-truth draft."""

from __future__ import annotations

import argparse
import json
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any


STATUSES = (
    "supported",
    "partially_supported",
    "insufficient_evidence",
    "refuted",
    "conflicting_evidence",
    "needs_review",
)


def load(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def expected_part_status(labels: list[str]) -> str:
    """Aggregate query labels without hiding mixed-evidence cases."""
    unique = set(labels)
    if len(unique) == 1:
        return labels[0]
    return "needs_review"


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("ground_truth", type=Path)
    parser.add_argument("prediction", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()

    gt_entries = load(args.ground_truth)["entries"]
    prediction_payload = load(args.prediction)
    predictions = {item["claim_id"]: item for item in prediction_payload["results"]}

    labels_by_part: dict[str, list[str]] = defaultdict(list)
    expected_ids_by_query: dict[str, list[str]] = {}
    part_by_query: dict[str, str] = {}
    for entry in gt_entries:
        labels_by_part[entry["part_id"]].append(entry["ground_truth_status"])
        expected_ids_by_query[entry["query_id"]] = entry.get("expected_evidence_ids", [])
        part_by_query[entry["query_id"]] = entry["part_id"]

    expected_by_part = {
        part_id: expected_part_status(labels)
        for part_id, labels in labels_by_part.items()
    }

    confusion = Counter()
    exact = 0
    rows = []
    for part_id, expected in expected_by_part.items():
        item = predictions.get(part_id)
        predicted = item.get("status") if item else "missing_prediction"
        confusion[(expected, predicted)] += 1
        exact += predicted == expected
        rows.append({
            "part_id": part_id,
            "expected_status": expected,
            "predicted_status": predicted,
            "status_match": predicted == expected,
        })

    evidence_rows = []
    total_expected = 0
    total_hit = 0
    query_with_expected = 0
    query_with_any_hit = 0
    for query_id, expected_ids in expected_ids_by_query.items():
        if not expected_ids:
            continue
        query_with_expected += 1
        part_id = part_by_query[query_id]
        evidence_ids = {
            evidence.get("evidence_id")
            for evidence in predictions.get(part_id, {}).get("evidence", [])
        }
        hits = sorted(set(expected_ids) & evidence_ids)
        total_expected += len(set(expected_ids))
        total_hit += len(hits)
        query_with_any_hit += bool(hits)
        evidence_rows.append({
            "query_id": query_id,
            "part_id": part_id,
            "expected_evidence_ids": sorted(set(expected_ids)),
            "hit_evidence_ids": hits,
            "recall": len(hits) / len(set(expected_ids)),
        })

    question_results_available = any(
        item.get("question_results") for item in prediction_payload["results"]
    )
    query_rows = []
    for entry in gt_entries:
        questions = predictions.get(entry["part_id"], {}).get("question_results", [])
        matches = [q for q in questions if q.get("question_id") == entry["query_id"]]
        predicted = matches[0].get("status") if len(matches) == 1 else "missing_or_duplicate_prediction"
        query_rows.append({
            "query_id": entry["query_id"], "part_id": entry["part_id"],
            "expected_status": entry["ground_truth_status"], "predicted_status": predicted,
            "status_match": predicted == entry["ground_truth_status"],
        })
    query_correct = sum(row["status_match"] for row in query_rows)
    result = {
        "ground_truth": str(args.ground_truth),
        "prediction": str(args.prediction),
        "prediction_llm_enabled": prediction_payload.get("llm_enabled"),
        "query_count": len(gt_entries),
        "part_count": len(expected_by_part),
        "question_results_available": question_results_available,
        "prediction_complete": prediction_payload.get("complete"),
        "query_status_accuracy": query_correct / len(gt_entries) if gt_entries and question_results_available else None,
        "query_status_exact": {"correct": query_correct, "total": len(gt_entries)},
        "query_rows": query_rows,
        "part_status_accuracy_proxy": exact / len(expected_by_part) if expected_by_part else 0,
        "part_status_exact": {"correct": exact, "total": len(expected_by_part)},
        "confusion_matrix": [
            {"expected": expected, "predicted": predicted, "count": count}
            for (expected, predicted), count in sorted(confusion.items())
        ],
        "evidence_coverage": {
            "queries_with_expected_evidence": query_with_expected,
            "queries_with_any_expected_id_hit": query_with_any_hit,
            "query_any_hit_rate": query_with_any_hit / query_with_expected if query_with_expected else 0,
            "expected_id_count": total_expected,
            "hit_id_count": total_hit,
            "micro_recall": total_hit / total_expected if total_expected else 0,
        },
        "part_rows": rows,
        "evidence_rows": evidence_rows,
        "interpretation": (
            "Question-level results are present; part-level status remains an aggregate metric."
            if question_results_available else
            "Part-level proxy only: prediction artifacts contain empty question_results, "
            "so query-level status accuracy is unavailable."
        ),
    }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({
        "part_status_accuracy_proxy": result["part_status_accuracy_proxy"],
        "part_status_exact": result["part_status_exact"],
        "query_status_accuracy": result["query_status_accuracy"],
        "query_status_exact": result["query_status_exact"],
        "confusion_matrix": result["confusion_matrix"],
        "evidence_coverage": result["evidence_coverage"],
        "question_results_available": result["question_results_available"],
        "output": str(args.output),
    }, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
