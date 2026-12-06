"""Read case-bound numeric evidence and evaluate a fixed set of financial formulas."""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from decimal import Context, Decimal, DecimalException, ROUND_HALF_UP, Subnormal, localcontext
from hashlib import sha256
from io import BytesIO
import json
from pathlib import PurePosixPath
import re
from typing import Annotated, Literal
from xml.etree import ElementTree as ET
from zipfile import BadZipFile, ZipFile
from zlib import error as BadCompression

from openpyxl.formula import Tokenizer
from openpyxl.formula.tokenizer import Token, TokenizerError
from openpyxl.styles.numbers import BUILTIN_FORMATS, is_date_format, is_timedelta_format
from openpyxl.utils.cell import column_index_from_string, get_column_letter, range_boundaries
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator


_SHEET_NS = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
_OFFICE_REL = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
_PACKAGE_REL = "{http://schemas.openxmlformats.org/package/2006/relationships}"
_CELL = re.compile(r"\$?([A-Z]{1,3})\$?([1-9][0-9]{0,6})", re.IGNORECASE | re.ASCII)
_NUMERIC_LITERAL = re.compile(r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?")
_DECIMAL = Context(prec=34, rounding=ROUND_HALF_UP, Emin=-308, Emax=308)
_DECIMAL.traps[Subnormal] = True
_MAX_INPUT_BYTES = 32 * 1024 * 1024
_MAX_EXPANDED_BYTES = 64 * 1024 * 1024
_MAX_CELLS = 1024
_MAX_DEPTH = 32
_MAX_FORMULA_LENGTH = 4096
_MAX_FORMULA_TOKENS = 512
_METRICS = {
    "current_ratio@1": {"roles": ("current_assets", "current_liabilities"), "op": "ratio", "unit": "ratio", "same_period": True},
    "debt_to_asset_ratio@1": {"roles": ("total_liabilities", "total_assets"), "op": "ratio", "unit": "ratio", "same_period": True},
    "gross_profit@1": {"roles": ("revenue", "cost_of_sales"), "op": "diff", "unit": "amount", "same_period": True},
    "available_cash@1": {"roles": ("total_cash", "restricted_cash"), "op": "diff", "unit": "amount", "same_period": True},
    "yoy_change_pct@1": {"roles": ("current_value", "prior_value"), "op": "yoy_pct", "unit": "percent", "same_period": False},
}

Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]
Fingerprint = Annotated[str, StringConstraints(pattern=r"^[a-f0-9]{64}$")]
ComparisonOperator = Literal["=", "==", "!=", "<>", ">", ">=", "<", "<="]


def _coordinate(value: str) -> str:
    match = _CELL.fullmatch(value)
    if match is None:
        raise ValueError("Expected an A1 cell address")
    column, row = match.groups()
    if column_index_from_string(column.upper()) > 16384 or int(row) > 1048576:
        raise ValueError("Cell address is outside the workbook")
    return f"{column.upper()}{row}"


class _Record(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class CellLocator(_Record):
    case_id: Text
    document_id: Text
    document_sha256: Fingerprint
    sheet: Text
    cell: str

    @field_validator("cell")
    @classmethod
    def normalize_cell(cls, value: str) -> str:
        return _coordinate(value)


class ValueScope(_Record):
    entity: Text
    period: Text
    reporting_basis: Text
    statement_version: Text
    unit: Text
    currency: Annotated[str, StringConstraints(pattern=r"^[A-Z]{3}$")] | None = None
    scale: Decimal = Field(default=Decimal("1"), gt=0, allow_inf_nan=False)
    metric: Text | None = None


class ValueRef(ValueScope, CellLocator):
    pass


PdfBox = tuple[float, float, float, float]


class PdfTextAnchor(_Record):
    bbox: PdfBox
    text: Text


class PdfValueRef(ValueScope):
    case_id: Text
    document_id: Text
    document_sha256: Fingerprint
    evidence_id: Text
    page: int = Field(ge=1)
    coordinate_system: Literal["pymupdf_unrotated_points_top_left"]
    bbox: PdfBox
    raw_value: Text
    row_label: PdfTextAnchor
    period_header: PdfTextAnchor
    unit_header: PdfTextAnchor
    scope_header: PdfTextAnchor
    metric: Text
    unit: Literal["currency"]
    currency: Annotated[str, StringConstraints(pattern=r"^[A-Z]{3}$")]


NumericLocator = ValueRef | PdfValueRef


@dataclass(frozen=True)
class WorkbookSource:
    case_id: str
    document_id: str
    content: bytes
    sha256: str


class SourceValue(_Record):
    value_id: Text
    locator: NumericLocator
    origin: Literal["source_value", "workbook_formula"]
    raw_value: str | None = None
    value: Decimal | None = None
    formula: str | None = None
    cached_value: Decimal | None = None


class FormulaDependency(_Record):
    locator: CellLocator
    references: tuple[CellLocator, ...]
    formula: str | None = None
    raw_value: str | None = None
    value: Decimal
    cached_value: Decimal | None = None


class CalculationTrace(_Record):
    tool_run_id: Fingerprint
    case_id: Text
    origin: Literal["workbook_formula", "approved_metric_formula"]
    formula_id: Text
    expression: Text
    value_id: Text | None = None
    locator: ValueRef | None = None
    inputs: dict[str, SourceValue] = Field(default_factory=dict)
    input_calculations: dict[str, "CalculationTrace"] = Field(default_factory=dict)
    dependencies: tuple[FormulaDependency, ...] = ()
    recomputed_value: Decimal
    cached_value: Decimal | None = None
    cached_difference: Decimal | None = None
    unit: Text
    currency: str | None = None
    scale: Decimal = Decimal("1")
    precision: int = _DECIMAL.prec
    rounding: str = ROUND_HALF_UP


class ComparisonTrace(_Record):
    tool_run_id: Fingerprint
    case_id: Text
    status: Literal["pass", "fail"]
    operator: ComparisonOperator
    claim_value: Decimal
    observed_value: Decimal
    difference: Decimal
    tolerance: Decimal
    unit: Text
    currency: str | None
    claim_scale: Decimal
    observed_scale: Decimal
    locator: NumericLocator | None = None
    calculation_run_id: Fingerprint | None = None


class FinancialToolError(ValueError):
    """Stable failure code for routing to human follow-up."""

    def __init__(self, code: str, locator: CellLocator | PdfValueRef | None = None):
        super().__init__(code)
        self.code = code
        self.locator = locator


@dataclass(frozen=True)
class _StoredCell:
    kind: str
    raw_value: str | None
    formula: str | None
    formula_type: str | None


def _number(value: str | Decimal | int | None, locator: CellLocator | PdfValueRef | None = None) -> Decimal:
    if value is None:
        raise FinancialToolError("missing_value", locator)
    text = str(value).strip()
    if len(text) > 128:
        raise FinancialToolError("numeric_limit", locator)
    if _NUMERIC_LITERAL.fullmatch(text) is None:
        raise FinancialToolError("invalid_number", locator)
    try:
        result = Decimal(text)
    except DecimalException as exc:
        raise FinancialToolError("invalid_number", locator) from exc
    if not result.is_finite() or not -308 <= result.adjusted() <= 308:
        raise FinancialToolError("invalid_number", locator)
    return result


def _trace_id(record: BaseModel) -> str:
    data = record.model_dump(mode="json", exclude={"tool_run_id"})
    payload = json.dumps(data, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return sha256(payload.encode("utf-8")).hexdigest()


def _matches(token: Token, token_type: str, subtype: str | None = None) -> bool:
    return token.type == token_type and (subtype is None or token.subtype == subtype)


class _Workbook:
    def __init__(self, source: WorkbookSource):
        self.source = source
        self.sheets: dict[str, str] = {}
        self.cells: dict[str, dict[str, _StoredCell]] = {}
        try:
            with ZipFile(BytesIO(source.content)) as archive:
                members = archive.infolist()
                if (len(members) > _MAX_CELLS
                        or len({entry.filename for entry in members}) != len(members)
                        or sum(entry.file_size for entry in members) > _MAX_EXPANDED_BYTES):
                    raise FinancialToolError("workbook_package_limit")
                workbook = self._xml(archive, "xl/workbook.xml")
                relationships = self._xml(archive, "xl/_rels/workbook.xml.rels")
                date_styles = self._date_styles(archive) if "xl/styles.xml" in archive.namelist() else set()
                paths = {
                    item.attrib["Id"]: self._worksheet_path(item.attrib["Target"])
                    for item in relationships.findall(_PACKAGE_REL + "Relationship")
                    if item.get("Type") == f"{_OFFICE_REL}/worksheet"
                    and item.get("TargetMode", "Internal") == "Internal"
                }
                sheet_info = workbook.find(_SHEET_NS + "sheets")
                if sheet_info is None:
                    raise FinancialToolError("invalid_workbook")
                for sheet in sheet_info:
                    name = sheet.attrib["name"]
                    key = name.casefold()
                    if key in self.sheets:
                        raise FinancialToolError("invalid_workbook")
                    self.sheets[key] = name
                    relationship_id = sheet.attrib["{" + _OFFICE_REL + "}id"]
                    if relationship_id not in paths:
                        continue
                    root = self._xml(archive, paths[relationship_id])
                    self.cells[name] = self._read_sheet(root, date_styles)
        except FinancialToolError:
            raise
        except (BadZipFile, BadCompression, ET.ParseError, KeyError, OSError, RuntimeError, ValueError) as exc:
            raise FinancialToolError("invalid_workbook") from exc

    @staticmethod
    def _xml(archive: ZipFile, path: str) -> ET.Element:
        content = archive.read(path)
        if b"<!DOCTYPE" in content.upper() or b"\x00" in content:
            raise FinancialToolError("unsupported_workbook_xml")
        return ET.fromstring(content)

    @staticmethod
    def _worksheet_path(target: str) -> str:
        path = PurePosixPath(target.lstrip("/") if target.startswith("/") else f"xl/{target}")
        if "\\" in target or len(path.parts) != 3 or path.parts[:2] != ("xl", "worksheets"):
            raise FinancialToolError("unsupported_worksheet_path")
        return path.as_posix()

    @classmethod
    def _date_styles(cls, archive: ZipFile) -> set[int]:
        root = cls._xml(archive, "xl/styles.xml")
        formats = dict(BUILTIN_FORMATS)
        for entry in root.findall(f"{_SHEET_NS}numFmts/{_SHEET_NS}numFmt"):
            formats[int(entry.attrib["numFmtId"])] = entry.attrib["formatCode"]
        styles = root.findall(f"{_SHEET_NS}cellXfs/{_SHEET_NS}xf")
        date_style_ids = set()
        for index, style in enumerate(styles):
            format_id = int(style.get("numFmtId", "0"))
            fmt = formats.get(format_id, "")
            if is_date_format(fmt) or is_timedelta_format(fmt):
                date_style_ids.add(index)
        return date_style_ids

    @staticmethod
    def _read_sheet(root: ET.Element, date_styles: set[int]) -> dict[str, _StoredCell]:
        cells = {}
        for cell in root.iter(_SHEET_NS + "c"):
            address = _coordinate(cell.attrib["r"])
            if address in cells:
                raise FinancialToolError("invalid_workbook")
            formula = cell.find(_SHEET_NS + "f")
            value = cell.find(_SHEET_NS + "v")
            cells[address] = _StoredCell(
                "date" if int(cell.get("s", "0")) in date_styles else cell.get("t", "n"),
                value.text if value is not None else None,
                "=" + (formula.text or "") if formula is not None else None,
                formula.get("t", "normal") if formula is not None else None,
            )
        return cells

    def address(self, sheet: str, cell: str, origin: CellLocator) -> CellLocator:
        actual_name = self.sheets.get(sheet.casefold())
        if actual_name is None or actual_name not in self.cells:
            raise FinancialToolError("unknown_worksheet", origin)
        return CellLocator(case_id=self.source.case_id, document_id=self.source.document_id,
                           document_sha256=self.source.sha256, sheet=actual_name, cell=cell)

    def read(self, locator: CellLocator) -> _StoredCell:
        cell = self.cells[locator.sheet].get(locator.cell)
        if cell is None or (cell.raw_value is None and cell.formula is None):
            if cell is not None and cell.kind not in {"n", "e"}:
                raise FinancialToolError("non_numeric_cell", locator)
            raise FinancialToolError("missing_value", locator)
        if cell.formula_type not in {None, "normal"}:
            raise FinancialToolError("unsupported_formula_type", locator)
        if cell.kind != "n" and not (cell.kind == "e" and cell.formula is not None):
            raise FinancialToolError("non_numeric_cell", locator)
        return cell


class _FormulaReader:
    _precedence = {"+": 1, "-": 1, "*": 2, "/": 2}
    _functions = {"SUM", "AVERAGE", "MIN", "MAX", "ROUND"}

    def __init__(self, evaluator: "_Evaluator", locator: CellLocator, formula: str):
        self.evaluator = evaluator
        self.locator = locator
        self.references: dict[tuple[str, str], CellLocator] = {}
        self.position = 0
        if len(formula) > _MAX_FORMULA_LENGTH:
            raise FinancialToolError("formula_limit", locator)
        try:
            raw_tokens = Tokenizer(formula).items
            self.tokens = []
            for index, token in enumerate(raw_tokens):
                if token.type != "WHITE-SPACE":
                    self.tokens.append(token)
                elif (0 < index < len(raw_tokens) - 1
                      and _matches(raw_tokens[index - 1], "OPERAND", "RANGE")
                      and _matches(raw_tokens[index + 1], "OPERAND", "RANGE")):
                    raise FinancialToolError("unsupported_formula", locator)
        except TokenizerError as exc:
            raise FinancialToolError("unsupported_formula", locator) from exc
        if not self.tokens:
            raise FinancialToolError("unsupported_formula", locator)
        if len(self.tokens) > _MAX_FORMULA_TOKENS:
            raise FinancialToolError("formula_limit", locator)

    def _peek(self):
        return self.tokens[self.position] if self.position < len(self.tokens) else None

    def _take(self, token_type: str, subtype: str | None = None):
        token = self._peek()
        if token is None or not _matches(token, token_type, subtype):
            raise FinancialToolError("unsupported_formula", self.locator)
        self.position += 1
        return token

    def evaluate(self) -> Decimal:
        result = self._scalar(self._expression())
        if self._peek() is not None:
            raise FinancialToolError("unsupported_formula", self.locator)
        return result

    def _scalar(self, value: Decimal | list[Decimal]) -> Decimal:
        if isinstance(value, list):
            raise FinancialToolError("unsupported_range_context", self.locator)
        return value

    def _expression(self, precedence: int = 1, depth: int = 0) -> Decimal | list[Decimal]:
        if depth > _MAX_DEPTH:
            raise FinancialToolError("formula_limit", self.locator)
        result = self._atom(depth)
        while (token := self._peek()) is not None and token.type == "OPERATOR-INFIX":
            level = self._precedence.get(token.value, 0)
            if level < precedence:
                break
            self.position += 1
            left = self._scalar(result)
            right = self._scalar(self._expression(level + 1, depth + 1))
            if token.value == "+":
                result = left + right
            elif token.value == "-":
                result = left - right
            elif token.value == "*":
                result = left * right
            else:
                if right.is_zero():
                    raise FinancialToolError("zero_denominator", self.locator)
                result = left / right
        return result

    def _atom(self, depth: int) -> Decimal | list[Decimal]:
        token = self._peek()
        if token is None:
            raise FinancialToolError("unsupported_formula", self.locator)
        self.position += 1
        if _matches(token, "OPERATOR-PREFIX") and token.value in {"+", "-"}:
            if depth >= _MAX_DEPTH:
                raise FinancialToolError("formula_limit", self.locator)
            operand = self._scalar(self._atom(depth + 1))
            return -operand if token.value == "-" else operand
        if _matches(token, "OPERAND", "NUMBER"):
            result = _number(token.value, self.locator)
        elif _matches(token, "OPERAND", "RANGE"):
            result = self._read_references(token.value)
        elif _matches(token, "FUNC", "OPEN"):
            result = self._function(token.value[:-1].upper(), depth)
        elif _matches(token, "PAREN", "OPEN"):
            result = self._expression(depth=depth + 1)
            self._take("PAREN", "CLOSE")
        else:
            raise FinancialToolError("unsupported_formula", self.locator)
        if (suffix := self._peek()) is not None and _matches(suffix, "OPERATOR-POSTFIX"):
            if suffix.value != "%":
                raise FinancialToolError("unsupported_formula", self.locator)
            self.position += 1
            result = self._scalar(result) / Decimal("100")
        return result

    def _function(self, name: str, depth: int) -> Decimal:
        if name not in self._functions:
            raise FinancialToolError("unsupported_function", self.locator)
        args = [self._expression(depth=depth + 1)]
        while (token := self._peek()) is not None and _matches(token, "SEP", "ARG"):
            self.position += 1
            args.append(self._expression(depth=depth + 1))
        self._take("FUNC", "CLOSE")
        if name == "ROUND":
            if len(args) != 2:
                raise FinancialToolError("invalid_formula_arguments", self.locator)
            value, places = (self._scalar(arg) for arg in args)
            if places != places.to_integral_value() or abs(places) > 18:
                raise FinancialToolError("invalid_formula_arguments", self.locator)
            return value.quantize(Decimal("1").scaleb(-int(places)))
        values = [item for arg in args for item in (arg if isinstance(arg, list) else [arg])]
        if name == "MIN":
            return min(values)
        if name == "MAX":
            return max(values)
        total = sum(values, Decimal("0"))
        return total / len(values) if name == "AVERAGE" else total

    def _read_references(self, value: str) -> Decimal | list[Decimal]:
        sheet, separator, address = value.rpartition("!")
        if not separator:
            sheet = self.locator.sheet
        elif "[" in sheet or "]" in sheet:
            raise FinancialToolError("external_reference", self.locator)
        elif sheet.startswith("'") and sheet.endswith("'"):
            sheet = sheet[1:-1].replace("''", "'")
        try:
            cells = [_coordinate(item) for item in address.split(":")]
            if len(cells) > 2:
                raise ValueError("Expected a cell or fixed range")
            left, top, right, bottom = range_boundaries(":".join(cells))
        except ValueError as exc:
            raise FinancialToolError("unsupported_reference", self.locator) from exc
        if left > right or top > bottom or (right - left + 1) * (bottom - top + 1) > _MAX_CELLS:
            raise FinancialToolError("formula_limit", self.locator)
        values = []
        for row in range(top, bottom + 1):
            for column in range(left, right + 1):
                ref = self.evaluator.workbook.address(sheet, f"{get_column_letter(column)}{row}", self.locator)
                self.references[(ref.sheet, ref.cell)] = ref
                values.append(self.evaluator.evaluate(ref))
        return values[0] if len(cells) == 1 else values


class _Evaluator:
    def __init__(self, workbook: _Workbook):
        self.workbook = workbook
        self.visiting: set[tuple[str, str]] = set()
        self.nodes: dict[tuple[str, str], FormulaDependency] = {}

    def evaluate(self, locator: CellLocator) -> Decimal:
        address = (locator.sheet, locator.cell)
        if address in self.visiting:
            raise FinancialToolError("circular_reference", locator)
        if address in self.nodes:
            return self.nodes[address].value
        if len(self.visiting) >= _MAX_DEPTH or len(self.nodes) + len(self.visiting) >= _MAX_CELLS:
            raise FinancialToolError("formula_limit", locator)
        stored = self.workbook.read(locator)
        self.visiting.add(address)
        try:
            with localcontext(_DECIMAL):
                if stored.formula is None:
                    value = _number(stored.raw_value, locator)
                    references = ()
                else:
                    reader = _FormulaReader(self, locator, stored.formula)
                    value = reader.evaluate()
                    references = tuple(reader.references.values())
                cached = _number(stored.raw_value, locator) if stored.formula and stored.kind == "n" and stored.raw_value is not None else None
        except RecursionError as exc:
            raise FinancialToolError("formula_limit", locator) from exc
        except DecimalException as exc:
            raise FinancialToolError("invalid_calculation", locator) from exc
        finally:
            self.visiting.remove(address)
        self.nodes[address] = FormulaDependency(
            locator=locator, references=references, formula=stored.formula,
            raw_value=stored.raw_value, value=value, cached_value=cached,
        )
        return value


class FinancialTools:
    """Deterministic tools called by the authorized verifier, using trusted catalog IDs."""

    def __init__(self, case_id: str, workbooks: Sequence[WorkbookSource], value_refs: Mapping[str, NumericLocator],
                 *, pdf_sources: Mapping[str, bytes] | None = None):
        self.case_id = case_id
        self._value_refs = dict(value_refs)
        self._pdf_sources = dict(pdf_sources or {})
        self._workbooks: dict[str, _Workbook] = {}
        for source in workbooks:
            if source.case_id != case_id:
                raise FinancialToolError("foreign_case")
            if source.document_id in self._workbooks:
                raise FinancialToolError("duplicate_document")
            if not isinstance(source.content, bytes) or len(source.content) > _MAX_INPUT_BYTES:
                raise FinancialToolError("workbook_size_limit")
            if sha256(source.content).hexdigest() != source.sha256:
                raise FinancialToolError("document_fingerprint_mismatch")
            self._workbooks[source.document_id] = _Workbook(source)

    def _resolve(self, value_id: str) -> tuple[ValueRef, _Workbook]:
        ref = self._value_refs.get(value_id)
        if ref is None:
            raise FinancialToolError("unknown_value_ref")
        if ref.case_id != self.case_id:
            raise FinancialToolError("foreign_case", ref)
        if isinstance(ref, PdfValueRef):
            raise FinancialToolError("pdf_disclosure_only", ref)
        workbook = self._workbooks.get(ref.document_id)
        if workbook is None:
            raise FinancialToolError("unknown_document", ref)
        if ref.document_sha256 != workbook.source.sha256:
            raise FinancialToolError("document_fingerprint_mismatch", ref)
        actual = workbook.address(ref.sheet, ref.cell, ref)
        return ref.model_copy(update={"sheet": actual.sheet}), workbook

    def read_table_cells(self, value_ids: Sequence[str]) -> tuple[SourceValue, ...]:
        if len(value_ids) > _MAX_CELLS:
            raise FinancialToolError("read_limit")
        return tuple(self._read_value(value_id) for value_id in value_ids)

    def _read_value(self, value_id: str) -> SourceValue:
        ref = self._value_refs.get(value_id)
        if isinstance(ref, PdfValueRef):
            from .pdf_values import read_pdf_value

            if ref.case_id != self.case_id:
                raise FinancialToolError("foreign_case", ref)
            content = self._pdf_sources.get(ref.document_id)
            if content is None:
                raise FinancialToolError("unknown_document", ref)
            return SourceValue(value_id=value_id, locator=ref, origin="source_value", raw_value=ref.raw_value,
                               value=read_pdf_value(ref, content))
        ref, workbook = self._resolve(value_id)
        cell = workbook.read(ref)
        if cell.formula is not None:
            cached = _number(cell.raw_value, ref) if cell.raw_value is not None and cell.kind == "n" else None
            return SourceValue(value_id=value_id, locator=ref, origin="workbook_formula", raw_value=cell.raw_value,
                               formula=cell.formula, cached_value=cached)
        return SourceValue(value_id=value_id, locator=ref, origin="source_value", raw_value=cell.raw_value,
                           value=_number(cell.raw_value, ref))

    def get_formula_dependencies(self, value_id: str) -> tuple[FormulaDependency, ...]:
        return self.calculate_workbook_formula(value_id).dependencies

    def calculate_workbook_formula(self, value_id: str) -> CalculationTrace:
        ref, workbook = self._resolve(value_id)
        if workbook.read(ref).formula is None:
            raise FinancialToolError("not_workbook_formula", ref)
        evaluator = _Evaluator(workbook)
        value = evaluator.evaluate(ref)
        root = evaluator.nodes[(ref.sheet, ref.cell)]
        dependencies = tuple(node for key, node in evaluator.nodes.items() if key != (ref.sheet, ref.cell))
        with localcontext(_DECIMAL):
            try:
                difference = value - root.cached_value if root.cached_value is not None else None
            except DecimalException as exc:
                raise FinancialToolError("invalid_calculation", ref) from exc
        record = CalculationTrace(
            tool_run_id="0" * 64, case_id=self.case_id, origin="workbook_formula",
            formula_id="xlsx_allowlist@1", expression=root.formula, value_id=value_id, locator=ref,
            dependencies=(root, *dependencies), recomputed_value=value,
            cached_value=root.cached_value, cached_difference=difference,
            unit=ref.unit, currency=ref.currency, scale=ref.scale,
        )
        return record.model_copy(update={"tool_run_id": _trace_id(record)})

    def calculate_metric(self, formula_id: str, inputs: Mapping[str, str]) -> CalculationTrace:
        spec = _METRICS.get(formula_id)
        if spec is None:
            raise FinancialToolError("unknown_metric_formula")
        roles = spec["roles"]
        if inputs.keys() != set(roles) or len(set(inputs.values())) != len(roles):
            raise FinancialToolError("invalid_metric_inputs")
        sources = {role: self._read_value(inputs[role]) for role in roles}
        if any(isinstance(source.locator, PdfValueRef) for source in sources.values()):
            raise FinancialToolError("pdf_disclosure_only")
        first, second = (source.locator for source in sources.values())
        for role, source in sources.items():
            if source.locator.metric not in {None, role}:
                raise FinancialToolError("wrong_input_metric", source.locator)
        scope = ("entity", "reporting_basis", "statement_version", "unit", "currency")
        if spec["same_period"]:
            scope = ("entity", "period", "reporting_basis", "statement_version", "unit", "currency")
        if first.currency is None or any(getattr(first, key) != getattr(second, key) for key in scope):
            raise FinancialToolError("incompatible_metric_inputs")
        if (first.document_id, first.sheet, first.cell) == (second.document_id, second.sheet, second.cell):
            raise FinancialToolError("duplicate_metric_operand", second)
        calculations = {
            role: self.calculate_workbook_formula(inputs[role])
            for role, source in sources.items() if source.origin == "workbook_formula"
        }
        try:
            with localcontext(_DECIMAL):
                amounts = [
                    (calculations[role].recomputed_value if role in calculations else source.value) * source.locator.scale
                    for role, source in sources.items()
                ]
                if spec["op"] == "ratio":
                    if amounts[1].is_zero():
                        raise FinancialToolError("zero_denominator", second)
                    result = amounts[0] / amounts[1]
                    expression = " / ".join(roles)
                    currency = None
                elif spec["op"] == "diff":
                    result = amounts[0] - amounts[1]
                    expression = " - ".join(roles)
                    currency = first.currency
                elif spec["op"] == "yoy_pct":
                    if amounts[1].is_zero():
                        raise FinancialToolError("zero_denominator", second)
                    result = (amounts[0] - amounts[1]) / abs(amounts[1]) * Decimal("100")
                    expression = f"({roles[0]} - {roles[1]}) / abs({roles[1]}) * 100"
                    currency = None
                else:
                    raise FinancialToolError("unknown_metric_formula")
        except DecimalException as exc:
            raise FinancialToolError("invalid_calculation") from exc
        record = CalculationTrace(
            tool_run_id="0" * 64, case_id=self.case_id, origin="approved_metric_formula",
            formula_id=formula_id, expression=expression, inputs=sources,
            input_calculations=calculations, recomputed_value=result,
            unit=spec["unit"], currency=currency,
        )
        return record.model_copy(update={"tool_run_id": _trace_id(record)})

    def compare_values(
        self, observed: SourceValue | CalculationTrace, claim_value: str | Decimal, *,
        operator: ComparisonOperator = "=", tolerance: str | Decimal = "0",
        claim_unit: str | None = None, claim_currency: str | None = None,
        claim_scale: str | Decimal | None = None, claim_entity: str | None = None,
        claim_period: str | None = None, claim_reporting_basis: str | None = None,
        claim_statement_version: str | None = None,
    ) -> ComparisonTrace:
        locator = observed.locator
        if isinstance(observed, CalculationTrace):
            if observed.case_id != self.case_id:
                raise FinancialToolError("foreign_case", locator)
            if observed.origin == "workbook_formula":
                actual = self.calculate_workbook_formula(observed.value_id or "")
                scope = actual.locator
            else:
                actual = self.calculate_metric(observed.formula_id, {
                    role: source.value_id for role, source in observed.inputs.items()
                })
                scope = next(iter(actual.inputs.values())).locator
            if observed.tool_run_id != actual.tool_run_id or _trace_id(observed) != actual.tool_run_id:
                raise FinancialToolError("invalid_calculation_trace", locator)
            value, unit, currency, scale = observed.recomputed_value, observed.unit, observed.currency, observed.scale
            calculation_id = observed.tool_run_id
        else:
            if locator.case_id != self.case_id:
                raise FinancialToolError("foreign_case", locator)
            if self._read_value(observed.value_id) != observed:
                raise FinancialToolError("invalid_source_value", locator)
            if observed.origin == "workbook_formula":
                raise FinancialToolError("formula_requires_recomputation", locator)
            scope = locator
            value, unit, currency, scale = observed.value, locator.unit, locator.currency, locator.scale
            calculation_id = None
        for expected, actual in ((claim_unit, unit), (claim_currency, currency),
                                 (claim_entity, scope.entity), (claim_period, scope.period),
                                 (claim_reporting_basis, scope.reporting_basis),
                                 (claim_statement_version, scope.statement_version)):
            if expected is not None and expected.strip().casefold() != (actual or "").casefold():
                raise FinancialToolError("incompatible_claim_scope", locator or scope)
        claim = _number(claim_value, locator)
        value = _number(value, locator)
        claim_scale = scale if claim_scale is None else _number(claim_scale, locator)
        tolerance = _number(tolerance, locator)
        comparators = {
            "=": lambda difference, limit: abs(difference) <= limit,
            "==": lambda difference, limit: abs(difference) <= limit,
            "!=": lambda difference, limit: abs(difference) > limit,
            "<>": lambda difference, limit: abs(difference) > limit,
            ">": lambda difference, _: difference > 0,
            ">=": lambda difference, _: difference >= 0,
            "<": lambda difference, _: difference < 0,
            "<=": lambda difference, _: difference <= 0,
        }
        if operator not in comparators or tolerance < 0 or claim_scale <= 0:
            raise FinancialToolError("invalid_comparison", locator)
        if operator in {">", ">=", "<", "<="} and not tolerance.is_zero():
            raise FinancialToolError("invalid_comparison_tolerance", locator)
        try:
            with localcontext(_DECIMAL):
                difference = value * scale - claim * claim_scale
                matches = comparators[operator](difference, tolerance * claim_scale)
        except DecimalException as exc:
            raise FinancialToolError("invalid_comparison", locator) from exc
        record = ComparisonTrace(
            tool_run_id="0" * 64, case_id=self.case_id, status="pass" if matches else "fail",
            operator=operator, claim_value=claim, observed_value=value, difference=difference,
            tolerance=tolerance, unit=unit, currency=currency, claim_scale=claim_scale,
            observed_scale=scale, locator=locator, calculation_run_id=calculation_id,
        )
        return record.model_copy(update={"tool_run_id": _trace_id(record)})
