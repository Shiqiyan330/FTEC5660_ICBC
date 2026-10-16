import json
import re
from typing import Any, TypeVar

from pydantic import BaseModel

T = TypeVar("T", bound=BaseModel)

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
        allowed_status = {"supported", "refuted", "partially_supported", "insufficient_evidence", "conflicting_evidence", "needs_review"}
        for key, item in value.items():
            item = _normalize(item)
            if key == "status" and isinstance(item, str) and item not in allowed_status:
                item = "needs_review"
            normalized[key] = item
        return normalized
    if isinstance(value, list):
        return [_normalize(item) for item in value]
    if isinstance(value, str):
        lowered = value.strip().lower()
        return STATUS_ALIASES.get(lowered, RELATION_ALIASES.get(lowered, value))
    return value


def invoke_json(llm: Any, prompt: str, schema: type[T]) -> T:
    """Call providers that do not implement OpenAI response_format JSON schema."""
    response = llm.invoke(prompt)
    content = getattr(response, "content", response)
    if isinstance(content, list):
        content = "".join(str(item.get("text", item)) if isinstance(item, dict) else str(item) for item in content)
    text = str(content).strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text, flags=re.IGNORECASE | re.DOTALL).strip()
    try:
        return schema.model_validate(_normalize(json.loads(text)))
    except (json.JSONDecodeError, ValueError) as exc:
        match = re.search(r"\{.*\}", text, flags=re.DOTALL)
        if not match:
            raise ValueError(f"LLM did not return a JSON object: {text[:300]}") from exc
        return schema.model_validate(_normalize(json.loads(match.group(0))))
