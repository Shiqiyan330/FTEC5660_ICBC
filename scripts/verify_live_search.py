"""Verify real embedding retrieval against the synthetic evidence corpus."""

import json
import os
from pathlib import Path

import numpy as np
from dotenv import load_dotenv

from provenance_search import EvidenceSearcher
from provenance_search.loaders import load_directory
from provenance_search.searcher import QwenEmbedder


def main():
    root = Path(__file__).resolve().parents[1]
    load_dotenv(root / ".env")
    embedder = QwenEmbedder(
        api_key=os.environ.get("QWEN_API_KEY") or os.environ["DASHSCOPE_API_KEY"],
        base_url=os.environ["QWEN_EMBEDDING_BASE_URL"],
        model=os.environ["QWEN_EMBEDDING_MODEL"],
    )
    evidence = [
        item for item in load_directory(root / "data/demo")
        if item.source_file != "credit_report.txt"
    ]
    searcher = EvidenceSearcher(embedder)
    searcher.add(evidence)
    assert searcher._vectors.shape[0] == len(evidence)
    assert np.isfinite(searcher._vectors).all()

    cases = [
        ("企业资产负债率为42%", "balance.csv"),
        ("短期偿债能力良好", "external_rating.txt"),
        ("原材料价格波动可能影响利润率", "external_rating.txt"),
        ("流动负债为18000000 HKD", "financials.xlsx"),
    ]
    results = []
    for query, expected_source in cases:
        result = searcher.search(query, top_k=3)
        if result["supporting"][0]["source_file"] != expected_source:
            print(json.dumps(result, ensure_ascii=False, indent=2))
        assert len(result["supporting"]) == 3
        assert result["supporting"][0]["source_file"] == expected_source, query
        assert all(item["location"] for item in result["supporting"])
        assert all(np.isfinite(item["score"]) for item in result["supporting"])
        results.append(result)
        print(f"PASS: {query} -> {result['supporting'][0]['evidence_id']}")

    output = root / "data/results/live_search.json"
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"Evidence count: {len(evidence)}; embedding dimensions: {searcher._vectors.shape[1]}")
    print("Saved: data/results/live_search.json")


if __name__ == "__main__":
    main()
