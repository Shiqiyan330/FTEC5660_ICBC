import json
from typing import Any

from .llm_utils import STATUS_POLICY, invoke_json, validate_question_results
from .models import QuestionJudgement, ReviewDecision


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
                question_results=judgement.get("question_results", []),
            )
        else:
            prompt = (
                "独立复核核验结果。只依据已筛选证据、代码检查和原始判断进行复核；"
                "重新检查 claim 和每个问题的事实、证据对应关系，必要时修正原判断。"
                "证据不足正常填 insufficient_evidence，只有无法解决的判断问题才需要人工复核。"
                "required 表示需要人工复核；正常 supported/refuted/partially_supported/insufficient_evidence 填 false。"
                "question_results 必须逐一覆盖 question_summary 的全部 question_id，引用已选 evidence_id。"
                'JSON 顶层字段：status, confidence, required, reason, disagreements, question_results。'
                + STATUS_POLICY + "\n"
                + json.dumps(self._prompt_payload(payload), ensure_ascii=False)
            )
            try:
                decision = invoke_json(
                    self.llm, prompt, ReviewDecision,
                    validate=lambda result: validate_question_results(
                        result.question_results,
                        [q["question_id"] for q in payload.get("search", {}).get("questions", [])],
                        {e["evidence_id"] for e in payload.get("selected", {}).get("evidence", [])},
                    ),
                )
            except Exception as exc:
                llm_error = f"{type(exc).__name__}: {exc}"
                decision = ReviewDecision(
                    status="needs_review", confidence=0.0, required=True,
                    reason="independent reviewer unavailable; manual review required",
                    question_results=[QuestionJudgement(
                        question_id=q["question_id"], status="needs_review",
                        reason="independent reviewer unavailable; manual review required",
                    ) for q in payload.get("search", {}).get("questions", [])],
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
                "question": item.get("question"),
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
