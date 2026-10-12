import re
import json
from pathlib import Path

from .loaders import load_report
from .models import ExtractedParts, QueryManifest, ReportPart
from .prompts import REPORT_QUERY_PROMPT


class ReportQueryExtractor:
    def __init__(self, llm):
        if hasattr(llm, "bind"):
            self.llm = llm.bind(response_format={"type": "json_object"})
            self._parse_response = self._parse_json_response
        else:
            self.llm = llm.with_structured_output(ExtractedParts)
            self._parse_response = lambda response: response

    def extract(self, path: str | Path) -> QueryManifest:
        path = Path(path)
        chunks = load_report(path)
        parts = []
        heading = ""
        for index, chunk in enumerate(chunks):
            if _is_heading(chunk.content):
                heading = chunk.content
                continue
            response = (REPORT_QUERY_PROMPT | self.llm).invoke(
                {
                    "heading": heading,
                    "previous": chunks[index - 1].content if index else "",
                    "report_text": chunk.content,
                    "following": chunks[index + 1].content if index + 1 < len(chunks) else "",
                    "json_schema": json.dumps(ExtractedParts.model_json_schema(), ensure_ascii=False),
                }
            )
            extracted = self._parse_response(response)
            parts.extend(self._attach_locations(extracted, chunk, offset=len(parts)))
        return QueryManifest(
            report={
                "report_id": re.sub(r"[^a-z0-9]+", "_", path.stem.lower()).strip("_") or "report",
                "file_name": path.name,
                "file_type": path.suffix.lower().lstrip("."),
                "chunk_count": len(chunks),
            },
            parts=parts,
        )

    @staticmethod
    def _parse_json_response(response) -> ExtractedParts:
        content = response.content if hasattr(response, "content") else response
        if isinstance(content, list):
            content = "".join(item.get("text", "") if isinstance(item, dict) else str(item) for item in content)
        return ExtractedParts.model_validate(json.loads(content))

    def _attach_locations(self, extracted: ExtractedParts, chunk, *, offset: int = 0) -> list[ReportPart]:
        parts = []
        for index, item in enumerate(extracted.parts, offset + 1):
            if item.content not in chunk.content:
                raise ValueError(f"Extracted content is not in source {chunk.location}: {item.content!r}")
            parts.append(
                ReportPart(
                    part_id=f"part_{index:03d}",
                    type=item.type,
                    content=item.content,
                    location=chunk.location,
                    claim=item.claim,
                    queries=[
                        query.model_copy(update={"query_id": f"query_{index:03d}_{query.query_id}"})
                        for query in item.queries
                    ],
                )
            )
        return parts


def _is_heading(text: str) -> bool:
    return len(text) < 100 and (bool(re.match(r"^\d+(?:\.\d+)*\.?\s+[A-Z]", text)) or text.isupper())


def extract_queries(path: str | Path, llm, output_path: str | Path | None = None) -> QueryManifest:
    manifest = ReportQueryExtractor(llm).extract(path)
    if output_path:
        Path(output_path).write_text(json.dumps(manifest.model_dump(), ensure_ascii=False, indent=2), encoding="utf-8")
    return manifest
