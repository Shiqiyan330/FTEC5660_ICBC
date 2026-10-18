"""Join report text and final verification results for the fifth-step reader."""

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any
from urllib.parse import quote

from docx import Document
from docx.table import Table
from docx.text.paragraph import Paragraph

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from claim_verification.models import VerificationResult
from query_extraction.loaders import ReportChunk, load_report


def load_report_blocks(path: Path) -> list[dict[str, Any]]:
    """Preserve DOCX tables in reading order without changing extraction IDs."""
    document = Document(path)
    blocks = []
    paragraph = 0
    for element in document.element.body:
        if element.tag.endswith("}p"):
            paragraph += 1
            text = Paragraph(element, document).text.strip()
            if text:
                blocks.append({"type": "paragraph", "paragraph": paragraph})
        elif element.tag.endswith("}tbl"):
            table = Table(element, document)
            blocks.append({"type": "table", "rows": [
                [cell.text for cell in row.cells] for row in table.rows
            ]})
    return blocks


def english_display(value: Any, translations: dict[str, str]) -> Any:
    """Translate display strings only; preserve identifiers and source evidence."""
    if isinstance(value, str) and re.search(r"[\u3400-\u9fff]", value):
        translated = translations.get(value)
        if not translated or re.search(r"[\u3400-\u9fff]", translated):
            raise ValueError("Missing English display translation")
        return translated
    if isinstance(value, dict):
        return {key: english_display(item, translations) for key, item in value.items()}
    if isinstance(value, list):
        return [english_display(item, translations) for item in value]
    return value


def build_web_payload(manifest: dict[str, Any], prediction: dict[str, Any],
                      chunks: list[ReportChunk], blocks: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    if prediction.get("complete") is not True:
        raise ValueError("Only a completed verification run can be exported")
    parts = manifest["parts"]
    part_ids = [part["part_id"] for part in parts]
    results = [VerificationResult.model_validate(item) for item in prediction["results"]]
    result_ids = [item.claim_id for item in results]
    if len(part_ids) != len(set(part_ids)) or len(result_ids) != len(set(result_ids)):
        raise ValueError("Duplicate claim IDs")
    if set(result_ids) != set(part_ids):
        raise ValueError("Verification results must cover all manifest claims exactly")
    by_id = {item.claim_id: item for item in results}
    paragraphs = {chunk.location["paragraph"]: chunk.content for chunk in chunks}
    claim_ids_by_paragraph: dict[int, list[str]] = {}
    claims = []
    evidence = {}
    source_names = {manifest["report"]["file_name"]}
    for part in parts:
        result = by_id[part["part_id"]]
        paragraph = part["location"]["paragraph"]
        if part["content"] not in paragraphs.get(paragraph, ""):
            raise ValueError(f"Claim {result.claim_id} does not match its report paragraph")
        questions = part.get("review_questions") or [
            {"question_id": q["query_id"], "text": q["text"]} for q in part["queries"]
        ]
        question_text = {q["question_id"]: q["text"] for q in questions}
        returned_ids = [q.question_id for q in result.question_results]
        if len(returned_ids) != len(set(returned_ids)) or set(returned_ids) != set(question_text):
            raise ValueError(f"Question coverage mismatch for {result.claim_id}")
        selected_ids = {e.evidence_id for e in result.evidence}
        if any(not set(q.evidence_ids) <= selected_ids for q in result.question_results):
            raise ValueError(f"Unknown question evidence for {result.claim_id}")
        for item in result.evidence:
            if not item.source_file or Path(item.source_file).name != item.source_file:
                raise ValueError(f"Source must be a local file name: {item.evidence_id}")
            source_names.add(item.source_file)
            record = {
                "evidence_id": item.evidence_id, "content": item.content,
                "source_file": item.source_file, "location": item.location,
                "url": "sources/" + quote(item.source_file),
            }
            if item.location.get("page"):
                record["url"] += "#page=" + str(int(item.location["page"]))
            if item.evidence_id in evidence and evidence[item.evidence_id] != record:
                raise ValueError(f"Inconsistent source record for {item.evidence_id}")
            evidence[item.evidence_id] = record
        claim_ids_by_paragraph.setdefault(paragraph, []).append(result.claim_id)
        claims.append({
            "claim_id": result.claim_id, "content": part["content"],
            "status": result.status, "confidence": result.confidence,
            "question_results": [{**q.model_dump(), "text": question_text[q.question_id]}
                                 for q in result.question_results],
            "evidence": [{"evidence_id": e.evidence_id, "support_relation": e.support_relation}
                         for e in result.evidence],
            "review": result.review.model_dump(),
            "missing_information": result.missing_information,
            "conflicts": [c.model_dump() for c in result.conflicts],
        })
    return {
        "schema_version": "1.0",
        "report": {
            "file_name": manifest["report"]["file_name"],
            "title": chunks[0].content if chunks else manifest["report"]["file_name"],
            "download_url": "sources/" + quote(manifest["report"]["file_name"]),
        },
        "paragraphs": [{"paragraph": chunk.location["paragraph"], "content": chunk.content,
                        "claim_ids": claim_ids_by_paragraph.get(chunk.location["paragraph"], [])}
                       for chunk in chunks],
        "blocks": blocks if blocks is not None else [
            {"type": "paragraph", "paragraph": chunk.location["paragraph"]} for chunk in chunks
        ],
        "claims": claims, "evidence": evidence,
        "sources": [{"file_name": name, "url": "sources/" + quote(name)} for name in sorted(source_names)],
    }


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("manifest", type=Path)
    parser.add_argument("prediction", type=Path)
    parser.add_argument("--data-dir", type=Path, default=ROOT / "data")
    parser.add_argument("--output", type=Path, default=ROOT / "data/results/verification_web.json")
    parser.add_argument("--translations", type=Path,
                        help="Cached Chinese-to-English display translation dictionary")
    args = parser.parse_args()
    manifest = json.loads(args.manifest.read_text(encoding="utf-8"))
    filename = manifest["report"]["file_name"]
    if Path(filename).name != filename:
        raise ValueError("Report must be a local file name")
    prediction = json.loads(args.prediction.read_text(encoding="utf-8"))
    report_path = args.data_dir / filename
    blocks = load_report_blocks(report_path) if report_path.suffix.lower() == ".docx" else None
    payload = build_web_payload(manifest, prediction, load_report(report_path), blocks)
    if args.translations:
        translations = json.loads(args.translations.read_text(encoding="utf-8"))
        payload["claims"] = english_display(payload["claims"], translations)
        payload["display_language"] = "en"
    for source in payload["sources"]:
        if not (args.data_dir / source["file_name"]).is_file():
            raise ValueError(f"Missing source: {source['file_name']}")
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"Exported {len(payload['paragraphs'])} paragraphs, {len(payload['claims'])} claims, "
          f"{len(payload['evidence'])} unique evidence records: {args.output}")


if __name__ == "__main__":
    main()
