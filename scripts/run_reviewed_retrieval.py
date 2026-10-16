"""Run step-four retrieval on the reviewed step-two manifest."""

import argparse
import json
import os
from pathlib import Path

from dotenv import load_dotenv

from provenance_search import EvidenceSearcher
from provenance_search.loaders import load_file
from provenance_search.searcher import QwenEmbedder


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("manifest", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[1]
    load_dotenv(root / ".env")
    manifest = json.loads(args.manifest.read_text(encoding="utf-8"))
    evidence = load_file(root / "data/0303_financials.xlsx") + load_file(root / "data/03031.pdf")
    if len({item.evidence_id for item in evidence}) != len(evidence):
        raise RuntimeError("evidence IDs are not unique")
    searcher = EvidenceSearcher(QwenEmbedder(
        api_key=os.environ["QWEN_API_KEY"],
        base_url=os.environ["QWEN_EMBEDDING_BASE_URL"],
        model=os.environ["QWEN_EMBEDDING_MODEL"],
    ))
    searcher.add(evidence)
    results = []
    for part in manifest["parts"]:
        for query in part["queries"]:
            hits = searcher.search(query["text"], top_k=int(query.get("top_k", 20)))
            supporting = hits.get("supporting", [])
            results.append({
                "part_id": part["part_id"],
                "query_id": query["query_id"],
                "query": query["text"],
                "terms": query.get("terms", []),
                "claim": part.get("claim"),
                "top5": supporting[:5],
                "candidates": supporting,
                "planned_queries": hits.get("planned_queries", []),
            })
    payload = {
        "manifest": str(args.manifest),
        "evidence_count": len(evidence),
        "part_count": len(manifest["parts"]),
        "query_count": len(results),
        "results": results,
    }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"Evidence: {len(evidence)}")
    print(f"Parts: {len(manifest['parts'])}")
    print(f"Queries: {len(results)}")
    print(f"Saved: {args.output}")


if __name__ == "__main__":
    main()
