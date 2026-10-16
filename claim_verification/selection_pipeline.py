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
        valid = {item["evidence_id"] for item in candidates}
        ids = [item for item in selection.selected_evidence_ids if item in valid]
        if not ids:
            ids = [item["evidence_id"] for item in candidates[: self.max_selected]]
        else:
            for item in candidates:
                if len(ids) >= self.min_selected or len(ids) >= self.max_selected:
                    break
                if item["evidence_id"] not in ids:
                    ids.append(item["evidence_id"])
        ids = ids[: self.max_selected]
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
            "保留支持、反驳和冲突证据，最多选择10条。输出JSON。\n" +
            json.dumps(self._prompt_payload(payload), ensure_ascii=False)
        )
        return invoke_json(self.llm, prompt, EvidenceSelection)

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
