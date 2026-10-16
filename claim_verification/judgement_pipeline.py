import json
from typing import Any

from .checks import detect_conflicting_evidence
from .llm_utils import STATUS_POLICY, invoke_json, validate_question_results
from .models import Judgement, QuestionJudgement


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
            prompt = (
                "根据证据和代码检查判断 claim 和每个 review_question，不能改写代码检查结果。"
                "每个 question_id 必须在 question_results 中出现一次，独立回答该问题，引用已选 evidence_id。"
                'JSON 顶层字段：status, confidence, question_results, missing_information, conflicts, reason。'
                'question_results 示例：[{"question_id":"输入中的ID","status":"insufficient_evidence",'
                '"evidence_ids":[],"reason":"现有证据不足"}]。'
                + STATUS_POLICY + "\n" + json.dumps(payload, ensure_ascii=False)
            )
            try:
                judgement = invoke_json(
                    self.llm, prompt, Judgement,
                    validate=lambda result: validate_question_results(
                        result.question_results,
                        [q["question_id"] for q in payload.get("review_questions", [])],
                        {item["evidence_id"] for item in evidence},
                    ),
                )
            except Exception as exc:
                llm_error = f"{type(exc).__name__}: {exc}"
                judgement = self._fallback(payload)
        conflict = detect_conflicting_evidence(evidence)
        if conflict["status"] == "conflict" and (self.llm is None or llm_error):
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
    def _question_results(payload: dict[str, Any]) -> list[QuestionJudgement]:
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
            results.append(QuestionJudgement(
                question_id=question_id, status=status,
                evidence_ids=[item["evidence_id"] for item in items],
                reason="derived from selected evidence relations",
            ))
        return results
