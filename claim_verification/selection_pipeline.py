import json
from typing import Any

from .llm_utils import invoke_json
from .models import EvidenceSelection


class EvidenceSelectionPipeline:
    def __init__(self, llm=None, *, min_selected: int = 5, max_selected: int = 10):
        self.llm = llm
        self.min_selected = min_selected
        self.max_selected = max_selected

    def invoke(self, payload: dict[str, Any]) -> dict[str, Any]:
        candidates = payload.get("candidates", [])
        llm_error = None
        if self.llm is None:
            selection = self._fallback(candidates)
        else:
            try:
                selection = self._call_llm(payload)
            except Exception as exc:
                llm_error = f"{type(exc).__name__}: {exc}"
                selection = self._fallback(candidates)
        ids = list(dict.fromkeys(selection.selected_evidence_ids))[: self.max_selected]
        by_id = {item["evidence_id"]: item for item in candidates}
        selected = [{**by_id[evidence_id], "support_relation": self._relation(selection, evidence_id)}
                    for evidence_id in ids]
        result = {"selection": selection.model_dump(), "evidence": selected}
        if llm_error:
            result["llm_error"] = llm_error
        return result

    def _call_llm(self, payload: dict[str, Any]) -> EvidenceSelection:
        prompt = (
            "选择真正能支持、反驳或解释缺口的证据。只能使用候选中的 evidence_id，"
            f"保留支持、反驳和冲突证据，通常选 {self.min_selected}–{self.max_selected} 条，"
            "没有相关证据时可少选或留空。decisions 只评价选中证据，每条一个 relation 和简短 rationale。"
            "relation 表示对完整 claim 的关系，部分事实支持但其他事实缺证据时用 relevant_but_insufficient。"
            'JSON 示例：{"selected_evidence_ids":[],"decisions":[],"missing_information":["缺口说明"]}。\n' +
            json.dumps(self._prompt_payload(payload), ensure_ascii=False)
        )
        valid = {item["evidence_id"] for item in payload.get("candidates", [])}
        def validate(selection):
            ids = selection.selected_evidence_ids
            decisions = [item.evidence_id for item in selection.decisions]
            if len(ids) != len(set(ids)) or len(ids) > self.max_selected or not set(ids) <= valid:
                raise ValueError("selected_evidence_ids must be unique candidate IDs within the selection limit")
            if len(decisions) != len(set(decisions)) or set(decisions) != set(ids):
                raise ValueError("decisions must contain exactly one entry per selected_evidence_id")
        return invoke_json(self.llm, prompt, EvidenceSelection, validate=validate)

    @staticmethod
    def _prompt_payload(payload: dict[str, Any]) -> dict[str, Any]:
        candidates = payload.get("candidates", [])
        compact_candidates = [
            {
                "evidence_id": item.get("evidence_id"),
                "content": item.get("content", ""),
                "source_file": item.get("source_file"),
                "location": item.get("location", {}),
                "score": item.get("score", 0),
                "query_types": item.get("query_types", [item.get("query_type")] if item.get("query_type") else []),
                "question_ids": item.get("question_ids", []),
            }
            for item in candidates
        ]
        return {
            "claim": payload.get("claim"),
            "questions": [
                {"question_id": item.get("question_id"), "question": item.get("question")}
                for item in payload.get("questions", [])
            ],
            "candidates": compact_candidates,
        }

    def _fallback(self, candidates: list[dict[str, Any]]) -> EvidenceSelection:
        ids = [item["evidence_id"] for item in candidates[: self.max_selected]]
        return EvidenceSelection(
            selected_evidence_ids=ids,
            decisions=[],
            missing_information=[] if ids else ["no_candidate_evidence"],
        )

    @staticmethod
    def _relation(selection: EvidenceSelection, evidence_id: str) -> str:
        for decision in selection.decisions:
            if decision.evidence_id == evidence_id:
                return decision.relation
        return "relevant_but_insufficient"
