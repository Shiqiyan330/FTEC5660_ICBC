"""Exercise hybrid retrieval on the collaborator's VTech demo data."""

import json
import os
from pathlib import Path

from dotenv import load_dotenv

from provenance_search import EvidenceSearcher
from provenance_search.loaders import load_file
from provenance_search.searcher import QwenEmbedder


def main():
    root = Path(__file__).resolve().parents[1]
    load_dotenv(root / ".env")
    report = load_file(root / "data/Simulation3031_Credit_Assessment.docx")
    evidence = load_file(root / "data/0303_financials.xlsx") + load_file(root / "data/03031.pdf")
    assert len({item.evidence_id for item in evidence}) == len(evidence)
    searcher = EvidenceSearcher(QwenEmbedder(
        api_key=os.environ["QWEN_API_KEY"],
        base_url=os.environ["QWEN_EMBEDDING_BASE_URL"],
        model=os.environ["QWEN_EMBEDDING_MODEL"],
    ))
    searcher.add(evidence)
    cases = [
        ("Total Revenue FY2026", "Total Revenue"),
        ("Current Assets FY2026", "Current Assets"),
        ("Inventory FY2026", "Inventory"),
        ("Operating Cash Flow FY2026", "Operating Cash Flow"),
    ]
    results = []
    for query, metric in cases:
        result = searcher.search(query, top_k=5)
        hit = any(item["source_file"] == "0303_financials.xlsx"
                  and f"Unnamed: 0: {metric};" in item["content"]
                  for item in result["supporting"])
        result["expected_metric_found"] = hit
        results.append(result)
        print(f"{'PASS' if hit else 'FAIL'}: {query}")
    # Use an actual report paragraph as a query as well.
    paragraph = next(item for item in report if item.content.startswith("Inventory rose"))
    result = searcher.search(paragraph.content, top_k=5)
    result["report_location"] = paragraph.location
    results.append(result)
    assert all(item["location"] for result in results for item in result["supporting"])
    output = root / "data/results/remote_search.json"
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"Evidence: {len(evidence)}; report paragraphs: {len(report)}")
    print("Saved: data/results/remote_search.json")
    assert all(result["expected_metric_found"] for result in results[:4])


if __name__ == "__main__":
    main()
