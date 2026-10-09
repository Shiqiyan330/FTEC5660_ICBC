from pathlib import Path
from typing import Iterable

from .models import Evidence


SUPPORTED_SUFFIXES = {".csv", ".xlsx", ".xls", ".pdf", ".txt", ".docx"}


def load_directory(directory: str | Path) -> list[Evidence]:
    root = Path(directory)
    if not root.exists():
        raise FileNotFoundError(root)
    files = sorted(path for path in root.rglob("*") if path.is_file())
    return [item for path in files if path.suffix.lower() in SUPPORTED_SUFFIXES for item in load_file(path)]


def load_file(path: str | Path) -> list[Evidence]:
    path = Path(path)
    suffix = path.suffix.lower()
    if suffix == ".txt":
        return _text_evidence(path, path.read_text(encoding="utf-8"))
    if suffix == ".csv":
        return _table_evidence(path, _read_csv(path))
    if suffix in {".xlsx", ".xls"}:
        return _excel_evidence(path)
    if suffix == ".pdf":
        return _pdf_evidence(path)
    if suffix == ".docx":
        from docx import Document

        return [
            Evidence(f"{path.stem}-p{index}", paragraph.text.strip(), path.name,
                     "docx", {"paragraph": index})
            for index, paragraph in enumerate(Document(path).paragraphs, 1)
            if paragraph.text.strip()
        ]
    raise ValueError(f"Unsupported file type: {path.suffix}")


def _text_evidence(path: Path, text: str) -> list[Evidence]:
    chunks = [chunk.strip() for chunk in text.split("\n\n") if chunk.strip()]
    return [
        Evidence(f"{path.stem}-p{index}", chunk, path.name, "txt", {"paragraph": index})
        for index, chunk in enumerate(chunks, 1)
    ]


def _read_csv(path: Path) -> list[dict[str, object]]:
    import csv

    with path.open(newline="", encoding="utf-8-sig") as handle:
        return list(csv.DictReader(handle))


def _table_evidence(path: Path, rows: Iterable[dict[str, object]], sheet: str | None = None) -> list[Evidence]:
    result = []
    for index, row in enumerate(rows, 2):
        values = "; ".join(f"{key}: {value}" for key, value in row.items() if value not in (None, ""))
        evidence_id = f"{path.stem}-{sheet}-r{index}" if sheet else f"{path.stem}-r{index}"
        result.append(Evidence(evidence_id, values, path.name, "table", {"sheet": sheet, "row": index}))
    return result


def _excel_evidence(path: Path) -> list[Evidence]:
    import pandas as pd

    result = []
    for sheet, frame in pd.read_excel(path, sheet_name=None).items():
        result.extend(_table_evidence(path, frame.fillna("").to_dict("records"), sheet))
    return result


def _pdf_evidence(path: Path) -> list[Evidence]:
    from pypdf import PdfReader

    result = []
    for page_number, page in enumerate(PdfReader(str(path)).pages, 1):
        text = (page.extract_text() or "").strip()
        if text:
            result.append(Evidence(f"{path.stem}-p{page_number}", text, path.name, "pdf", {"page": page_number}))
    return result
