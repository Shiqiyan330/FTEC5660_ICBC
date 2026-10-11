from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class ReportChunk:
    content: str
    location: dict


def load_report(path: str | Path) -> list[ReportChunk]:
    path = Path(path)
    suffix = path.suffix.lower()
    if suffix == ".txt":
        chunks = [part.strip() for part in path.read_text(encoding="utf-8").split("\n\n") if part.strip()]
        return [ReportChunk(text, {"type": "txt", "file": path.name, "paragraph": i}) for i, text in enumerate(chunks, 1)]
    if suffix == ".docx":
        from docx import Document

        return [
            ReportChunk(p.text.strip(), {"type": "docx", "file": path.name, "paragraph": i})
            for i, p in enumerate(Document(path).paragraphs, 1)
            if p.text.strip()
        ]
    if suffix == ".pdf":
        from pypdf import PdfReader

        return [
            ReportChunk(text, {"type": "pdf", "file": path.name, "page": i})
            for i, page in enumerate(PdfReader(str(path)).pages, 1)
            if (text := (page.extract_text() or "").strip())
        ]
    raise ValueError(f"Unsupported report format: {path.suffix}")
