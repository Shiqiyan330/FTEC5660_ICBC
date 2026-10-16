import json
from typing import Any

from .llm_utils import invoke_json
from .models import ReviewDecision


class ReviewPipeline:
    def __init__(self, llm=None, *, memory=None):
        self.llm = llm
        self.memory = memory

    def invoke(self, payload: dict[str, Any]) -> dict[str, Any]:
        judgement = payload["judgement"]
        llm_error = None
        if self.llm is None:
            decision = ReviewDecision(
                status=judgement["status"], confidence=judgement.get("confidence", 0),
                required=judgement["status"] in {"conflicting_evidence", "needs_review"},
                reason="deterministic fallback; independent reviewer not configured",
            )
        else:
            prompt = (
                "独立复核核验结果。只依据已筛选证据、代码检查和原始判断进行复核；"
                "发现证据不足、冲突或判断不一致时将status降级为needs_review。输出严格JSON。\n"
                + json.dumps(self._prompt_payload(payload), ensure_ascii=False)
            )
            try:
                decision = invoke_json(self.llm, prompt, ReviewDecision)
            except Exception as exc:
                llm_error = f"{type(exc).__name__}: {exc}"
                decision = ReviewDecision(
                    status="needs_review", confidence=0.0, required=True,
                    reason="independent reviewer unavailable; manual review required",
                )
        if decision.required and decision.status not in {"needs_review", "conflicting_evidence"}:
            decision.status = "needs_review"
        result = {"review": decision.model_dump()}
        if llm_error:
            result["llm_error"] = llm_error
        return result

    @staticmethod
    def _prompt_payload(payload: dict[str, Any]) -> dict[str, Any]:
        """Keep the reviewer prompt to selected evidence instead of all candidates."""
        search = payload.get("search", {})
        question_summary = [
            {
                "question_id": item.get("question_id"),
                "candidate_count": len(item.get("candidates", [])),
                "top5_evidence_ids": [
                    evidence.get("evidence_id") for evidence in item.get("top5", [])
                ],
            }
            for item in search.get("questions", [])
        ]
        selected = payload.get("selected", {})
        return {
            "claim": payload.get("claim"),
            "question_summary": question_summary,
            "selected_evidence": selected.get("evidence", []),
            "selection": selected.get("selection", {}),
            "checks": payload.get("checks", {}),
            "judgement": payload.get("judgement", {}),
        }
