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
            self._batch_size = 1
        else:
            self.llm = llm.with_structured_output(ExtractedParts)
            self._parse_response = lambda response: response
            self._batch_size = 10_000

    def extract(self, path: str | Path) -> QueryManifest:
        path = Path(path)
        chunks = load_report(path)
        parts = []
        for start in range(0, len(chunks), self._batch_size):
            batch = chunks[start : start + self._batch_size]
            report_text = "\n\n".join(
                f"[{chunk.location['type']} {chunk.location.get('paragraph', chunk.location.get('page', ''))}] {chunk.content}"
                for chunk in batch
            )
            response = (REPORT_QUERY_PROMPT | self.llm).invoke(
                {
                    "report_text": report_text,
                    "json_schema": json.dumps(ExtractedParts.model_json_schema(), ensure_ascii=False),
                }
            )
            extracted = self._parse_response(response)
            parts.extend(self._attach_locations(extracted, batch, offset=len(parts)))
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

    def _attach_locations(self, extracted: ExtractedParts, chunks, *, offset: int = 0) -> list[ReportPart]:
        parts = []
        for index, item in enumerate(extracted.parts, offset + 1):
            match = next((chunk for chunk in chunks if chunk.content == item.content), None)
            if match is None:
                match = min(chunks, key=lambda chunk: _text_distance(item.content, chunk.content))
            parts.append(
                ReportPart(
                    part_id=f"part_{index:03d}",
                    type=item.type,
                    content=item.content,
                    location=match.location,
                    claim=item.claim,
                    queries=[
                        query.model_copy(update={"query_id": f"query_{index:03d}_{query.query_id}"})
                        for query in item.queries
                    ],
                )
            )
        return parts


def _text_distance(left: str, right: str) -> int:
    return abs(len(left) - len(right)) + (0 if left[:30] in right else 1000)


def extract_queries(path: str | Path, llm, output_path: str | Path | None = None) -> QueryManifest:
    manifest = ReportQueryExtractor(llm).extract(path)
    if output_path:
        Path(output_path).write_text(json.dumps(manifest.model_dump(), ensure_ascii=False, indent=2), encoding="utf-8")
    return manifest
