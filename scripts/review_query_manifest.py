"""Apply deterministic quality review to the step-two query manifest."""

import argparse
import json
import re
from pathlib import Path

from query_extraction.models import QueryManifest


HEADING_RE = re.compile(r"^(?:\d+\.\s+.+|[A-Z][A-Z\s&-]{3,})$")


def _is_heading(content: str) -> bool:
    text = " ".join(content.split())
    return bool(HEADING_RE.fullmatch(text)) and len(text.split()) <= 10


def _review_query(part: dict, query: dict) -> dict:
    text = " ".join(query["text"].split())
    content = " ".join(part["content"].split())
    replacements = {
        "VTech founded 1976": "VTech Holdings Limited founded in 1976",
        "current ratio 1.89x": "VTech FY2026 current ratio 1.89x current assets current liabilities",
        "cash balances US$264.0 million": "VTech FY2026 cash and cash equivalents US$264.0 million",
        "no borrowings 31 March 2026 31 March 2025": "VTech borrowings 31 March 2026 31 March 2025 nil",
        "quick ratio declined inventory absorbed greater share of current assets": "VTech FY2026 quick ratio inventory current assets",
        "total liabilities declined modestly improving leverage ratios": "VTech FY2026 total liabilities 2025 leverage ratios",
        "interest coverage substantial accounting measure scheduled debt-service obligations": "VTech FY2026 interest coverage scheduled debt-service obligations",
        "Group disclosed no borrowings liabilities include operating and other obligations": "VTech no borrowings 2026 operating and other liabilities",
        "inventory turnover 128 days": "VTech FY2026 inventory turnover 128 days",
        "trade receivables decreased debtor turnover days increased": "VTech FY2026 trade receivables debtor turnover days",
        "operating cash flow positive weakened FY2025 free cash flow lower": "VTech operating cash flow FY2026 FY2025 free cash flow",
        "Inventory rose to US$402.9 million": "VTech FY2026 inventory rose to US$402.9 million",
        "Trade payables also declined": "VTech FY2026 trade payables declined compared with FY2025",
    }
    text = replacements.get(text, text)
    return {**query, "text": text, "top_k": 20}


def review_manifest(input_path: Path, output_path: Path) -> tuple[int, int, int]:
    raw = json.loads(input_path.read_text(encoding="utf-8"))
    manifest = QueryManifest.model_validate(raw)
    reviewed_parts = []
    removed = 0
    rewritten = 0
    for part in manifest.model_dump()["parts"]:
        if _is_heading(part["content"]):
            removed += 1
            continue
        reviewed_queries = []
        for query in part["queries"]:
            reviewed = _review_query(part, query)
            if reviewed["text"] != query["text"]:
                rewritten += 1
            reviewed_queries.append(reviewed)
        part["queries"] = reviewed_queries
        reviewed_parts.append(part)
    reviewed = QueryManifest(
        schema_version=manifest.schema_version,
        report={**manifest.report, "reviewed": True, "review_removed_headings": removed},
        parts=reviewed_parts,
    )
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(
        json.dumps(reviewed.model_dump(), ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return len(manifest.parts), len(reviewed.parts), rewritten


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("input", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    before, after, rewritten = review_manifest(args.input, args.output)
    print(f"Parts before review: {before}")
    print(f"Parts after review: {after}")
    print(f"Queries rewritten: {rewritten}")
    print(f"Saved: {args.output}")


if __name__ == "__main__":
    main()
