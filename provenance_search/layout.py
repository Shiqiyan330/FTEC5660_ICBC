import hashlib
import re
from io import BytesIO
from pathlib import Path
from statistics import median

from .loaders import load_file
from .models import Evidence


_YEAR = re.compile(r"(?:FY\s*)?(?:19|20)\d{2}(?:年(?:半年度|度|1[-—~至]6月|6月30日|12月31日)?)?", re.I)
_NUMBER = re.compile(r"(?:[−-]?\(?\d[\d,]*(?:\.\d+)?\)?%?|[—–-])")
_UNIT = re.compile(
    r"(?:US\$|HK\$|RMB|USD|HKD|CNY|人民幣|人民币|港元|美元)\s*(?:millions?|billions?|thousands?|m\b|bn\b|百萬|百万|千|萬|万|億|亿)?|(?:单位[:：]\s*(?:万元|元|亿元))",
    re.I,
)
_NOTE = re.compile(r"^(?:notes?\s*[：:]|\*\s*|附註[：:]|附注[：:]|\(?\d+\)?[.、]\s+)", re.I)
_NUMBERED_HEADING = re.compile(r"^\d{1,3}\.\s+\S")
_CONTINUED = re.compile(r"(?:continued|cont[’']?d|續|续)[.)）]?$", re.I)
_SCOPE = re.compile(r"(?:consolidated|group|company|合併|集團|本公司|合并|集团|母公司)", re.I)


def has_unreadable_font_encoding(text: str) -> bool:
    """Detect broken ToUnicode CMap pages dominated by control glyphs, Jamo, or rare Ext-A characters."""
    if not text or not text.strip():
        return False
    chars = [ch for ch in text if not ch.isspace()]
    if len(chars) < 20:
        return False
    suspect = sum(
        1 for ch in chars
        if ord(ch) < 32 or "\u1100" <= ch <= "\u11ff" or "\u3400" <= ch <= "\u4dbf" or "\ue000" <= ch <= "\uf8ff"
    )
    return suspect / len(chars) >= 0.15


def document_fingerprint(path: str | Path) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as source:
        for block in iter(lambda: source.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def load_layout_file(path: str | Path, *, approved_bytes: bytes | None = None) -> list[Evidence]:
    path = Path(path)
    fingerprint = hashlib.sha256(approved_bytes).hexdigest() if approved_bytes is not None else document_fingerprint(path)
    if path.suffix.lower() == ".pdf":
        return _load_pdf(path, fingerprint, approved_bytes)
    if path.suffix.lower() == ".xlsx":
        return _load_xlsx(path, fingerprint, approved_bytes)
    if approved_bytes is not None:
        return _load_approved_text(path, fingerprint, approved_bytes)
    return [
        Evidence(item.evidence_id, item.content, item.source_file, item.source_type,
                 {**item.location, "document_id": fingerprint})
        for item in load_file(path)
    ]


def _load_approved_text(path, fingerprint, content):
    extension = path.suffix.lower()
    if extension == ".docx":
        from docx import Document

        paragraphs = (paragraph.text for paragraph in Document(BytesIO(content)).paragraphs)
    elif extension == ".txt":
        paragraphs = iter(content.decode("utf-8").split("\n\n"))
    else:
        raise ValueError(f"Unsupported type for approved evidence bytes: {extension}")
    return [
        Evidence(f"{path.stem}-p{index}", text.strip(), path.name, extension[1:],
                 {"paragraph": index, "document_id": fingerprint})
        for index, text in enumerate(paragraphs, 1) if text.strip()
    ]


def _load_xlsx(path, fingerprint, approved_bytes):
    from openpyxl import load_workbook
    from openpyxl.utils import get_column_letter

    def open_workbook(*, data_only):
        data = BytesIO(approved_bytes) if approved_bytes is not None else path
        return load_workbook(data, read_only=True, data_only=data_only, keep_links=False)

    workbook = open_workbook(data_only=True)
    formulas = None
    try:
        formulas = open_workbook(data_only=False)
        evidence = []
        for sheet in workbook:
            rows = sheet.values
            formula_rows = formulas[sheet.title].iter_rows()
            headers = next(rows, ())
            next(formula_rows, ())
            for row_number, (values, formulas_in_row) in enumerate(zip(rows, formula_rows, strict=True), 2):
                cells = []
                texts = []
                for index, (value, formula_cell) in enumerate(zip(values, formulas_in_row, strict=True)):
                    is_formula = formula_cell.data_type == "f"
                    if not is_formula and (value is None or value == ""):
                        continue
                    cell = {
                        "cell": f"{get_column_letter(index + 1)}{row_number}",
                        "header": str(headers[index] or "") if index < len(headers) else "",
                        "value": None if value is None else str(value),
                    }
                    label = f"{cell['header']}: " if cell["header"] else ""
                    if is_formula:
                        formula = getattr(formula_cell.value, "text", formula_cell.value)
                        cell["formula"] = formula if isinstance(formula, str) else "workbook formula"
                        display = "Workbook formula [not yet recalculated]"
                    else:
                        display = cell["value"]
                    texts.append(f"{label}{display}")
                    cells.append(cell)
                if cells:
                    evidence.append(Evidence(
                        f"{path.stem}-{sheet.title}-r{row_number}",
                        f"{sheet.title}\n" + "; ".join(texts), path.name, "table",
                        {"document_id": fingerprint, "sheet": sheet.title, "row": row_number,
                         "layout_type": "table_row", "cells": cells},
                    ))
        return evidence
    finally:
        workbook.close()
        if formulas is not None:
            formulas.close()


def _box(boxes):
    return [
        round(min(box[0] for box in boxes), 3), round(min(box[1] for box in boxes), 3),
        round(max(box[2] for box in boxes), 3), round(max(box[3] for box in boxes), 3),
    ]


def _grid_rows(words):
    """Group native words into rows by vertical centre, preserving decimal/negative glyphs."""
    rows = []
    for word in sorted(words, key=lambda item: ((item[1] + item[3]) / 2, item[0])):
        midpoint = (word[1] + word[3]) / 2
        if not rows or abs(midpoint - rows[-1][0]) > 2.5:
            rows.append((midpoint, []))
        rows[-1][1].append(word)
    return [sorted(row, key=lambda item: item[0]) for _, row in rows]


def _merge_period_words(row):
    """Merge split Chinese date-header tokens like '2026' + '年半年度' or '2026' + '年6' + '月30' + '日'."""
    merged = []
    i = 0
    while i < len(row):
        word = row[i]
        if re.fullmatch(r"(?:FY\s*)?(?:19|20)\d{2}", word[4], re.I) and i + 1 < len(row):
            x0, y0, x1, y1, text = word[0], word[1], word[2], word[3], word[4]
            j = i + 1
            while j < len(row) and row[j][0] - x1 <= 8.0 and re.fullmatch(r"(?:年(?:半年度|度|\d{1,2})?|月\d{1,2}|日|半年度|1[-—~至到]6月|年1[-—~至到]6|月)", row[j][4]):
                nxt = row[j]
                x1 = max(x1, nxt[2])
                y0 = min(y0, nxt[1])
                y1 = max(y1, nxt[3])
                text += nxt[4]
                j += 1
            if j > i + 1 and _YEAR.fullmatch(text):
                merged.append((x0, y0, x1, y1, text, *word[5:]))
                i = j
                continue
        merged.append(word)
        i += 1
    return merged


def _table_rows(rows, previous_table, continued):
    """Read year-aligned tables with conservative matching of numeric columns."""
    result = []
    header, active_unit, section, scopes, column_units = previous_table if continued else ([], "", "", [], {})
    for row_number, row in enumerate(rows):
        row = _merge_period_words(row)
        text = " ".join(word[4] for word in row)
        year_words = [word for word in row if _YEAR.fullmatch(word[4])]
        if len(year_words) >= 2 and len(year_words) >= len(row) - 2:
            header = [
                (
                    word[2], word[4],
                    min(scopes, key=lambda scope: abs(word[2] - scope[0]))[1] if scopes else "",
                )
                for word in year_words
            ]
            active_unit = ""
            section = ""
            column_units = {}
            continue
        if len(row) <= 6:
            scope_words = [word for word in row if _SCOPE.fullmatch(word[4])]
            if len(scope_words) >= 2:
                scopes = [(word[2], word[4]) for word in scope_words]
        if not header:
            continue
        units = list(dict.fromkeys(_UNIT.findall(text)))
        if units and all(not _NUMBER.fullmatch(word[4]) for word in row):
            active_unit = units[0] if len(units) == 1 else ""
            currency_words = [word for word in row if _UNIT.fullmatch(word[4])]
            if len(currency_words) == len(header):
                by_position = zip(header, currency_words, strict=True)
                column_units = {}
                for (_, period, scope), word in by_position:
                    next_index = row.index(word) + 1
                    suffix = row[next_index][4] if next_index < len(row) else ""
                    scale = suffix if re.fullmatch(r"millions?|billions?|thousands?|百萬|千|億", suffix, re.I) else ""
                    column_units[(period, scope)] = " ".join(item for item in (word[4], scale) if item)
            continue
        cells = {}
        for word in row:
            if not _NUMBER.fullmatch(word[4]):
                continue
            edge, period, scope = min(
                header, key=lambda column: min(abs(word[2] - column[0]), abs((word[0] + word[2]) / 2 - column[0])),
            )
            if min(abs(word[2] - edge), abs((word[0] + word[2]) / 2 - edge)) <= 13:
                key = (period, scope)
                if key in cells:
                    cells.clear()
                    break
                cell_unit = column_units.get(key, active_unit)
                cells[key] = {
                    "period": period, "value": word[4], "bbox": _box([word]),
                    **({"unit": cell_unit} if cell_unit else {}),
                    **({"reporting_basis": scope} if scope else {}),
                }
        first_column = header[0][0]
        description = " ".join(word[4] for word in row
                               if word[2] < first_column - 30 and not _NUMBER.fullmatch(word[4]))
        if not cells and description and len(row) <= 5:
            section = description
        if not cells or not (description or section):
            continue
        label = description or section
        content = f"{label}; " + "; ".join(
            " ".join(value for value in (scope, period, cell["value"], cell.get("unit") if not active_unit else "") if value)
            for (period, scope), cell in cells.items()
        )
        if active_unit:
            content += f"; {active_unit}"
        result.append((row_number, _box(row), content, list(cells.values()), section))
    return result, (header, active_unit, section, scopes, column_units)


def _heading_at(page_heading, sections, top):
    return next((title for y, title in reversed(sections) if y <= top), page_heading)


def _load_pdf(path, fingerprint, approved_bytes):
    try:
        import pymupdf
    except ImportError as exc:
        raise RuntimeError("PDF layout extraction requires the layout dependency group (PyMuPDF)") from exc

    evidence = []
    heading = ""
    previous_page = None
    previous_bbox = None
    previous_table = ([], "", "", [], {})
    source = pymupdf.open(stream=approved_bytes, filetype="pdf") if approved_bytes is not None else pymupdf.open(path)
    with source as document:
        bookmarks = {}
        for _, title, page_number in document.get_toc():
            title = " ".join(title.split())
            if _NUMBERED_HEADING.match(title):
                bookmarks.setdefault(page_number, set()).add(title)
        for page in document:
            page_number = page.number + 1
            flags = pymupdf.TEXTFLAGS_DICT & ~pymupdf.TEXT_PRESERVE_IMAGES
            blocks = page.get_text("dict", flags=flags, sort=True)["blocks"]
            spans = [span for block in blocks for line in block.get("lines", []) for span in line["spans"]]
            font_size = median([span["size"] for span in spans]) if spans else 0
            location = {
                "page": page_number, "document_id": fingerprint,
                "coordinate_system": "pymupdf_unrotated_points_top_left",
                "rotation": page.rotation, "page_width": page.cropbox.width,
                "page_height": page.cropbox.height,
                "display_transform": list(page.rotation_matrix),
            }
            headings = [(span["bbox"][1], span["text"].strip()) for span in spans
                        if len(span["text"].strip()) >= 8 and span["size"] >= font_size + 1.5]
            page_bookmarks = bookmarks.get(page_number, ())
            sections = sorted((round(y, 3), " ".join(title.split())) for y, title in headings
                              if " ".join(title.split()) in page_bookmarks)
            page_heading = next(
                (title for y, title in headings
                 if y < page.cropbox.height * 0.22 and " ".join(title.split()) not in page_bookmarks),
                "",
            )
            continued = bool(_CONTINUED.search(page_heading))
            if page_heading:
                heading = page_heading
            related_page = (
                {"previous_page": previous_page, "previous_bbox": previous_bbox}
                if continued and previous_bbox else {}
            )
            footnotes = []
            first_bbox = None
            page_unreadable = False
            for index, block in enumerate(blocks, 1):
                text = "\n".join(" ".join(span["text"].strip() for span in line["spans"])
                                 for line in block.get("lines", [])).strip()
                if not text:
                    continue
                if not page_unreadable and has_unreadable_font_encoding(text):
                    page_unreadable = True
                bbox = _box([block["bbox"]])
                block_type = "footnote" if _NOTE.match(text) and bbox[1] > page.cropbox.height * 0.62 else "text_block"
                evidence_id = f"{path.stem}-p{page_number}-b{index}"
                if block_type == "footnote":
                    footnotes.append(evidence_id)
                block_heading = _heading_at(heading, sections, bbox[1])
                evidence.append(Evidence(
                    evidence_id, text, path.name, "pdf",
                    {**location, "bbox": bbox, "layout_type": block_type, "heading": block_heading, **related_page},
                ))
                first_bbox = first_bbox or bbox
            rows = _grid_rows(page.get_text("words"))
            table_rows, previous_table = _table_rows(rows, previous_table, continued)
            for row_number, bbox, text, cells, section in table_rows:
                row_heading = _heading_at(heading, sections, bbox[1])
                evidence.append(Evidence(
                    f"{path.stem}-p{page_number}-r{row_number}", f"{row_heading}\n{text}".strip(), path.name, "pdf",
                    {**location, "bbox": bbox, "layout_type": "table_row",
                     "heading": row_heading, "section": section, "cells": cells,
                     "page_footnote_ids": footnotes, **related_page},
                ))
            if sections:
                heading = sections[-1][1]
            evidence.append(Evidence(
                f"{path.stem}-p{page_number}-image", "", path.name, "pdf",
                {**location, "bbox": _box([(0, 0, page.cropbox.width, page.cropbox.height)]),
                 "layout_type": "page_image", "requires_visual_review": True,
                 **({"unreadable_encoding": True} if page_unreadable else {})},
            ))
            previous_page = page_number
            previous_bbox = first_bbox
    return evidence
