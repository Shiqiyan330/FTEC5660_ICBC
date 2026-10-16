import re
from decimal import Decimal, InvalidOperation
from typing import Any


def parse_financial_number(value: str | int | float) -> dict[str, Any]:
    """Parse common financial number forms without using an LLM."""
    text = str(value).strip().replace(",", "")
    negative = text.startswith("(") and text.endswith(")")
    text = text.strip("()")
    percent = text.endswith("%")
    text = text.rstrip("%")
    try:
        number = Decimal(text)
    except InvalidOperation:
        return {"ok": False, "raw": str(value), "error": "unparseable_number"}
    if negative:
        number = -number
    return {"ok": True, "raw": str(value), "value": str(number), "percent": percent}


def normalize_units(value: str | int | float, unit: str | None = None) -> dict[str, Any]:
    parsed = parse_financial_number(value)
    if not parsed["ok"]:
        return parsed
    multipliers = {"元": Decimal("1"), "千": Decimal("1000"), "千元": Decimal("1000"),
                   "百万": Decimal("1000000"), "百万元": Decimal("1000000"),
                   "亿": Decimal("100000000"), "亿元": Decimal("100000000")}
    factor = multipliers.get(unit or "元", Decimal("1"))
    normalized = Decimal(parsed["value"]) * factor
    return {**parsed, "unit": unit or "元", "normalized_value": str(normalized), "normalized_unit": "元"}


def check_numeric_consistency(expected: str | int | float, observed: str | int | float,
                              tolerance: float = 0.000001) -> dict[str, Any]:
    left = parse_financial_number(expected)
    right = parse_financial_number(observed)
    if not left["ok"] or not right["ok"]:
        return {"status": "error", "reason": "unparseable_number", "expected": left, "observed": right}
    difference = abs(Decimal(left["value"]) - Decimal(right["value"]))
    return {"status": "pass" if float(difference) <= tolerance else "fail",
            "difference": str(difference), "expected": left, "observed": right}


def check_period_consistency(expected_period: str, observed_text: str) -> dict[str, Any]:
    expected = str(expected_period).strip()
    observed = str(observed_text)
    matched = bool(expected) and expected in observed
    return {"status": "pass" if matched else "fail", "expected_period": expected,
            "observed_text": observed}


def check_value_consistency(expected: str | int | float, expected_unit: str | None,
                            observed_text: str, tolerance: float = 0.000001) -> dict[str, Any]:
    """Find and compare a claim value in evidence text using deterministic parsing."""
    expected_number = parse_financial_number(expected)
    if not expected_number["ok"]:
        return {"status": "error", "reason": "unparseable_expected_value", "expected": expected_number}
    expected_value = Decimal(expected_number["value"])
    expected_unit_key = _unit_key(expected_unit)
    observed = []
    pattern = re.compile(
        r"(?<![\w.])(?P<number>\(?-?[\d,]+(?:\.\d+)?\)?)(?P<unit>\s*(?:US\$|\$)?\s*(?:million|billion|thousand|mn|bn|k|m|亿元|百万元|万元|千元|元|%|x))?",
        re.IGNORECASE,
    )
    for match in pattern.finditer(str(observed_text)):
        parsed = parse_financial_number(match.group("number"))
        if not parsed["ok"]:
            continue
        unit = (match.group("unit") or "").strip()
        if expected_unit_key and _unit_key(unit) != expected_unit_key:
            continue
        value = Decimal(parsed["value"]) * _unit_factor(unit)
        observed.append({"value": str(value), "unit": unit or None})
        if abs(value - expected_value * _unit_factor(expected_unit)) <= Decimal(str(tolerance)):
            return {"status": "pass", "expected": {"value": str(expected_value), "unit": expected_unit},
                    "observed": observed[-1]}
    return {"status": "fail", "reason": "expected_value_not_found", "expected": {"value": str(expected_value), "unit": expected_unit},
            "observed": observed}


def _unit_key(unit: str | None) -> str:
    text = str(unit or "").strip().lower().replace(" ", "")
    aliases = {
        "us$million": "million", "$million": "million", "million": "million", "mn": "million", "m": "million",
        "us$billion": "billion", "$billion": "billion", "billion": "billion", "bn": "billion",
        "thousand": "thousand", "k": "thousand", "千元": "thousand", "万元": "ten_thousand", "百万元": "million",
        "亿元": "hundred_million", "元": "yuan", "%": "percent", "x": "ratio",
    }
    return aliases.get(text, text)


def _unit_factor(unit: str | None) -> Decimal:
    return {
        "million": Decimal("1000000"), "mn": Decimal("1000000"), "m": Decimal("1000000"),
        "billion": Decimal("1000000000"), "bn": Decimal("1000000000"),
        "thousand": Decimal("1000"), "k": Decimal("1000"), "千元": Decimal("1000"),
        "万元": Decimal("10000"), "百万元": Decimal("1000000"), "亿元": Decimal("100000000"),
    }.get(_unit_key(unit), Decimal("1"))


def check_entity_consistency(expected_entity: str, observed_text: str) -> dict[str, Any]:
    expected = str(expected_entity).strip()
    matched = bool(expected) and expected.casefold() in str(observed_text).casefold()
    return {"status": "pass" if matched else "fail", "expected_entity": expected,
            "observed_text": str(observed_text)}


def detect_conflicting_evidence(evidence: list[dict[str, Any]]) -> dict[str, Any]:
    supports = [item for item in evidence if item.get("support_relation") == "supports"]
    refutes = [item for item in evidence if item.get("support_relation") == "refutes"]
    return {"status": "conflict" if supports and refutes else "clear",
            "supporting_ids": [item.get("evidence_id") for item in supports],
            "refuting_ids": [item.get("evidence_id") for item in refutes]}


def recalculate_claim(values: list[str | int | float], operation: str) -> dict[str, Any]:
    numbers = [Decimal(str(parse_financial_number(value)["value"])) for value in values]
    if operation == "sum":
        result = sum(numbers, Decimal("0"))
    elif operation == "difference" and len(numbers) == 2:
        result = numbers[0] - numbers[1]
    elif operation == "ratio" and len(numbers) == 2 and numbers[1] != 0:
        result = numbers[0] / numbers[1]
    else:
        return {"status": "error", "reason": "unsupported_operation_or_arity"}
    return {"status": "pass", "operation": operation, "result": str(result)}
