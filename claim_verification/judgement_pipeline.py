import json
from typing import Any

from .checks import detect_conflicting_evidence
from .llm_utils import invoke_json
from .models import Judgement


class JudgementPipeline:
    def __init__(self, llm=None):
        self.llm = llm

    def invoke(self, payload: dict[str, Any]) -> dict[str, Any]:
        evidence = payload.get("evidence", [])
        checks = payload.get("checks", {})
        llm_error = None
        if self.llm is None:
            judgement = self._fallback(payload)
        else:
            prompt = "根据证据和代码检查结果判断声明，输出严格JSON。模型只解释并填写status，不能改写代码检查结果。\n" + json.dumps(payload, ensure_ascii=False)
            try:
                judgement = invoke_json(self.llm, prompt, Judgement)
            except Exception as exc:
                llm_error = f"{type(exc).__name__}: {exc}"
                judgement = self._fallback(payload)
        if not judgement.question_results:
            judgement.question_results = self._question_results(payload)
        conflict = detect_conflicting_evidence(evidence)
        if conflict["status"] == "conflict":
            judgement.status = "conflicting_evidence"
            judgement.conflicts = [conflict]
        result = {"judgement": judgement.model_dump(), "checks": checks}
        if llm_error:
            result["llm_error"] = llm_error
        return result

    def _fallback(self, payload: dict[str, Any]) -> Judgement:
        evidence = payload.get("evidence", [])
        if not evidence:
            return Judgement(
                status="insufficient_evidence", confidence=0.0,
                question_results=self._question_results(payload),
                reason="no_selected_evidence",
            )
        relations = {item.get("support_relation") for item in evidence}
        if "refutes" in relations and "supports" in relations:
            status = "conflicting_evidence"
        elif "refutes" in relations:
            status = "refuted"
        elif "supports" in relations:
            status = "supported"
        else:
            status = "insufficient_evidence"
        return Judgement(
            status=status, confidence=0.55,
            question_results=self._question_results(payload),
            reason="deterministic fallback; LLM not configured",
        )

    @staticmethod
    def _question_results(payload: dict[str, Any]) -> list:
        evidence = payload.get("evidence", [])
        results = []
        for question in payload.get("review_questions", []):
            question_id = question.get("question_id") if isinstance(question, dict) else question.question_id
            items = [item for item in evidence if question_id in item.get("question_ids", [])]
            relations = {item.get("support_relation") for item in items}
            if "supports" in relations and "refutes" in relations:
                status = "conflicting_evidence"
            elif "refutes" in relations:
                status = "refuted"
            elif "supports" in relations:
                status = "supported"
            else:
                status = "insufficient_evidence"
            results.append({
                "question_id": question_id,
                "status": status,
                "evidence_ids": [item.get("evidence_id") for item in items],
                "reason": "derived from selected evidence relations",
            })
        return results
