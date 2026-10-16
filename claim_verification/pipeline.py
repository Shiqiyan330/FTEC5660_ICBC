from typing import Any

from .checks import check_entity_consistency, check_period_consistency, check_value_consistency
from .models import VerificationRequest, VerificationResult
from .review_pipeline import ReviewPipeline
from .search_pipeline import QuestionSearchPipeline
from .selection_pipeline import EvidenceSelectionPipeline
from .judgement_pipeline import JudgementPipeline


class VerificationPipeline:
    """Sequential fourth-step pipeline with explicit intermediate artifacts."""

    def __init__(self, search_pipeline: QuestionSearchPipeline,
                 selector: EvidenceSelectionPipeline,
                 judge: JudgementPipeline,
                 reviewer: ReviewPipeline,
                 *, max_candidates: int = 20, include_trace: bool = False):
        self.search_pipeline = search_pipeline
        self.selector = selector
        self.judge = judge
        self.reviewer = reviewer
        self.max_candidates = max_candidates
        self.include_trace = include_trace

    def invoke(self, request: VerificationRequest) -> VerificationResult:
        search = self.search_pipeline.invoke(request)
        candidates = search["questions"]
        flat = self._flatten(candidates, max_candidates=self.max_candidates)
        selected = self.selector.invoke({"claim": request.claim, "questions": candidates, "candidates": flat})
        checks = self._checks(request, selected["evidence"])
        judgement = self.judge.invoke({"claim": request.claim, "review_questions": [q.model_dump() for q in request.review_questions], "evidence": selected["evidence"], "checks": checks})
        reviewed = self.reviewer.invoke({"claim": request.claim, "search": search, "selected": selected, "checks": checks, "judgement": judgement["judgement"]})
        final = reviewed["review"]
        errors = [stage.get("llm_error") for stage in (selected, judgement, reviewed) if stage.get("llm_error")]
        trace = {"search": search, "selection": selected, "checks": checks, "judgement": judgement["judgement"]}
        review_payload = {key: value for key, value in final.items() if key != "question_results"}
        if errors:
            review_payload["llm_errors"] = errors
        return VerificationResult(
            claim_id=request.claim_id, status=final["status"], confidence=final.get("confidence"),
            question_results=final.get("question_results", judgement["judgement"].get("question_results", [])),
            evidence=selected["evidence"], missing_information=judgement["judgement"].get("missing_information", []),
            conflicts=judgement["judgement"].get("conflicts", []),
            review=review_payload, trace=trace if self.include_trace else None,
        )

    @staticmethod
    def _flatten(question_results: list[dict[str, Any]], *, max_candidates: int | None = None) -> list[dict[str, Any]]:
        by_id = {}
        for question in question_results:
            question_id = question["question_id"]
            items = question["candidates"] if max_candidates is None else question["candidates"][:max_candidates]
            for item in items:
                evidence_id = item["evidence_id"]
                existing = by_id.setdefault(evidence_id, {**item, "question_ids": []})
                if question_id not in existing["question_ids"]:
                    existing["question_ids"].append(question_id)
        flattened = sorted(by_id.values(), key=lambda item: item.get("score", 0), reverse=True)
        return flattened

    @staticmethod
    def _checks(request: VerificationRequest, evidence: list[dict[str, Any]]) -> dict[str, Any]:
        text = "\n".join(item.get("content", "") for item in evidence)
        scope = {
            **request.claim_facts.model_dump(exclude_none=True),
            **request.source_scope.model_dump(exclude_none=True),
        }
        checks = {}
        if scope.get("entity"):
            checks["entity"] = check_entity_consistency(scope["entity"], text)
        if scope.get("period"):
            checks["period"] = check_period_consistency(scope["period"], text)
        if scope.get("value") is not None:
            checks["value"] = check_value_consistency(scope["value"], scope.get("unit"), text)
        if scope.get("unit") and "value" not in checks:
            checks["unit"] = {"status": "not_applicable", "reason": "no_expected_value"}
        return checks
