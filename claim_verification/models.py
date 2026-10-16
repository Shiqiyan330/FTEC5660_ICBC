from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


Status = Literal[
    "supported",
    "refuted",
    "partially_supported",
    "insufficient_evidence",
    "conflicting_evidence",
    "needs_review",
]


class ReviewQuestion(BaseModel):
    model_config = ConfigDict(extra="allow")

    question_id: str = Field(min_length=1)
    text: str = Field(min_length=1)
    type: str | None = None


class VerificationRequest(BaseModel):
    model_config = ConfigDict(extra="allow")

    claim_id: str = Field(min_length=1)
    claim: str = Field(min_length=1)
    review_questions: list[ReviewQuestion] = Field(min_length=1)
    source_scope: dict[str, Any] = Field(default_factory=dict)


class VerificationResult(BaseModel):
    model_config = ConfigDict(extra="allow")

    claim_id: str
    status: Status
    confidence: float | None = Field(default=None, ge=0, le=1)
    question_results: list[dict[str, Any]] = Field(default_factory=list)
    evidence: list[dict[str, Any]] = Field(default_factory=list)
    missing_information: list[str] = Field(default_factory=list)
    conflicts: list[dict[str, Any]] = Field(default_factory=list)
    review: dict[str, Any] = Field(default_factory=dict)


class EvidenceDecision(BaseModel):
    evidence_id: str
    relation: Literal["supports", "refutes", "relevant_but_insufficient", "irrelevant", "conflict"]
    rationale: str = ""


class EvidenceSelection(BaseModel):
    decisions: list[EvidenceDecision] = Field(default_factory=list)
    selected_evidence_ids: list[str] = Field(default_factory=list)
    missing_information: list[str] = Field(default_factory=list)


class QuestionJudgement(BaseModel):
    question_id: str
    status: Status
    evidence_ids: list[str] = Field(default_factory=list)
    reason: str = ""


class Judgement(BaseModel):
    status: Status
    confidence: float = Field(default=0.0, ge=0, le=1)
    question_results: list[QuestionJudgement] = Field(default_factory=list)
    missing_information: list[str] = Field(default_factory=list)
    conflicts: list[dict[str, Any]] = Field(default_factory=list)
    reason: str = ""


class ReviewDecision(BaseModel):
    status: Status
    confidence: float = Field(default=0.0, ge=0, le=1)
    required: bool = False
    reason: str = ""
    disagreements: list[str] = Field(default_factory=list)
