"""Evaluate retrieved evidence IDs against manually annotated relevant IDs."""

import argparse
import json
from pathlib import Path


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("results", type=Path, help="Provenance map from run_query_pipeline.py")
    parser.add_argument("gold", type=Path, help="JSON object: part_id -> relevant evidence ID list")
    args = parser.parse_args()
    results = json.loads(args.results.read_text(encoding="utf-8"))
    gold = json.loads(args.gold.read_text(encoding="utf-8"))
    matched = 0
    evaluated = 0
    for part_id, relevant_ids in gold.items():
        if not relevant_ids:
            continue
        if part_id not in results:
            raise ValueError(f"Unknown part: {part_id}")
        candidate_ids = {item["evidence_id"] for item in results[part_id]["candidates"][:5]}
        matched += bool(candidate_ids.intersection(relevant_ids))
        evaluated += 1
    if not evaluated:
        raise ValueError("Gold file has no answerable parts")
    print(f"Hit@5: {matched}/{evaluated} = {matched / evaluated:.3f}")


if __name__ == "__main__":
    main()
