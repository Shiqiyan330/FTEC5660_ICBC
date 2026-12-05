import json
import re
from typing import Any, Callable, TypeVar

from pydantic import BaseModel

T = TypeVar("T", bound=BaseModel)


class EmptyModelOutput(ValueError):
    """The provider did not emit any content for the JSON contract."""


STATUS_ALIASES = {
    "not_supported": "insufficient_evidence",
    "unsupported": "insufficient_evidence",
    "not_enough_evidence": "insufficient_evidence",
    "not_found": "insufficient_evidence",
    "no_evidence": "insufficient_evidence",
    "no_support": "insufficient_evidence",
    "partially supported": "partially_supported",
    "partial_support": "partially_supported",
    "conflict": "conflicting_evidence",
    "review": "needs_review",
}
RELATION_ALIASES = {
    "support": "supports", "refute": "refutes", "insufficient": "relevant_but_insufficient",
    "relevant": "relevant_but_insufficient", "irrelevant": "irrelevant",
}


def _normalize(value: Any) -> Any:
    if isinstance(value, dict):
        normalized = {}
        for key, item in value.items():
            if key in {"status", "relation"} and isinstance(item, str):
                aliases = STATUS_ALIASES if key == "status" else RELATION_ALIASES
                item = aliases.get(item.strip().lower(), item)
            else:
                item = _normalize(item)
            normalized[key] = item
        return normalized
    if isinstance(value, list):
        return [_normalize(item) for item in value]
    return value


def invoke_json(llm: Any, prompt: str, schema: type[T], *,
                validate: Callable[[T], None] | None = None, max_attempts: int = 2,
                data: dict[str, Any] | None = None, purpose: str = "verification") -> T:
    """Call providers that do not implement OpenAI response_format JSON schema."""
    contract = (
        "\n输出协议：只返回一个符合以下 JSON Schema 的 JSON 对象。"
        "不要复制输入对象，不要输出 Markdown、候选全文或额外解释。reason/rationale 简短。\n"
        + json.dumps(schema.model_json_schema(), ensure_ascii=False)
    )
    base_prompt = prompt + contract
    current_prompt = base_prompt
    for attempt in range(max_attempts):
        if data is None:
            response = llm.invoke(current_prompt)
        elif hasattr(llm, "invoke_data"):
            response = llm.invoke_data(current_prompt, data, purpose=purpose)
        else:
            response = llm.invoke(current_prompt + "\n" + json.dumps(data, ensure_ascii=False))
        content = getattr(response, "content", response)
        if isinstance(content, list):
            content = "".join(str(item.get("text", item)) if isinstance(item, dict) else str(item) for item in content)
        text = str(content).strip()
        if text.startswith("```"):
            text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text, flags=re.IGNORECASE | re.DOTALL).strip()
        try:
            if not text:
                raise EmptyModelOutput("The response was blank")
            parsed = json.loads(text)
            result = schema.model_validate(_normalize(parsed) if data is None else parsed)
            if validate:
                validate(result)
            return result
        except (json.JSONDecodeError, ValueError) as exc:
            if attempt + 1 == max_attempts:
                raise
            current_prompt = base_prompt + "\n上次输出未通过校验，请按协议重新生成。"
            if data is None:
                current_prompt += "校验错误：" + str(exc)[:1500]
    raise ValueError("max_attempts must be positive")


STATUS_POLICY = (
    "status 规则：supported=所有实质事实有证据；refuted=有明确相反证据；"
    "partially_supported=部分实质事实有支持，但因果解释、条件或建议等仍缺证据；"
    "insufficient_evidence=现有来源不足以判断；conflicting_evidence=同一事实在同期间同口径下证据冲突；"
    "needs_review=调用异常或无法消解的判断问题。正常的证据不足应填 insufficient_evidence。"
    "按实际证据判断，不要因为表述不同或未逐字出现而否定已证实的事实。"
    "检查 fail 表示代码未直接找到预期值或文本，需要解释原因，不自动等于反驳。"
)


def validate_question_results(rows: list, question_ids: list[str], evidence_ids: set[str]) -> None:
    returned = [row.question_id for row in rows]
    if len(returned) != len(set(returned)) or set(returned) != set(question_ids):
        raise ValueError(f"question_results must contain each question_id exactly once: {question_ids}")
    for row in rows:
        if not set(row.evidence_ids) <= evidence_ids:
            raise ValueError(f"unknown evidence_id in question {row.question_id}")
        if row.status in {"supported", "refuted", "partially_supported", "conflicting_evidence"} and not row.evidence_ids:
            raise ValueError(f"question {row.question_id} needs cited evidence_ids for {row.status}")
