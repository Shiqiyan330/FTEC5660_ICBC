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
    model_config = ConfigDict(extra="forbid")

    question_id: str = Field(min_length=1)
    text: str = Field(min_length=1)
    type: str | None = None


class ClaimFacts(BaseModel):
    model_config = ConfigDict(extra="forbid")

    metric: str | None = None
    value: float | None = None
    unit: str | None = None
    period: str | None = None
    comparison_period: str | None = None


class SourceScope(BaseModel):
    model_config = ConfigDict(extra="forbid")

    files: list[str] = Field(default_factory=list)
    entity: str | None = None
    period: str | None = None


class VerificationRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    claim_id: str = Field(min_length=1)
    claim: str = Field(min_length=1)
    review_questions: list[ReviewQuestion] = Field(min_length=1)
    claim_facts: ClaimFacts = Field(default_factory=ClaimFacts)
    source_scope: SourceScope = Field(default_factory=SourceScope)


class EvidenceRecord(BaseModel):
    model_config = ConfigDict(extra="forbid")

    evidence_id: str
    content: str = ""
    source_file: str | None = None
    source_type: str | None = None
    location: dict[str, Any] = Field(default_factory=dict)
    score: float | None = None
    dense_score: float | None = None
    sparse_score: float | None = None
    rank: int | None = None
    query_type: str | None = None
    query_types: list[str] = Field(default_factory=list)
    question_ids: list[str] = Field(default_factory=list)
    support_relation: str | None = None


class QuestionJudgement(BaseModel):
    question_id: str
    status: Status
    evidence_ids: list[str] = Field(default_factory=list)
    reason: str = ""


class ConflictRecord(BaseModel):
    status: str
    supporting_ids: list[str] = Field(default_factory=list)
    refuting_ids: list[str] = Field(default_factory=list)


class ReviewRecord(BaseModel):
    status: Status = "needs_review"
    confidence: float = Field(default=0.0, ge=0, le=1)
    required: bool = False
    reason: str = ""
    disagreements: list[str] = Field(default_factory=list)
    llm_errors: list[str] = Field(default_factory=list)


class VerificationResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    claim_id: str
    status: Status
    confidence: float | None = Field(default=None, ge=0, le=1)
    question_results: list[QuestionJudgement] = Field(default_factory=list)
    evidence: list[EvidenceRecord] = Field(default_factory=list)
    missing_information: list[str] = Field(default_factory=list)
    conflicts: list[ConflictRecord] = Field(default_factory=list)
    review: ReviewRecord = Field(default_factory=ReviewRecord)
    trace: dict[str, Any] | None = None


class EvidenceDecision(BaseModel):
    evidence_id: str
    relation: Literal["supports", "refutes", "relevant_but_insufficient", "irrelevant", "conflict"]
    rationale: str = ""


class EvidenceSelection(BaseModel):
    decisions: list[EvidenceDecision]
    selected_evidence_ids: list[str]
    missing_information: list[str] = Field(default_factory=list)


class Judgement(BaseModel):
    status: Status
    confidence: float = Field(default=0.0, ge=0, le=1)
    question_results: list[QuestionJudgement] = Field(default_factory=list)
    missing_information: list[str] = Field(default_factory=list)
    conflicts: list[ConflictRecord] = Field(default_factory=list)
    reason: str = ""


class ReviewDecision(BaseModel):
    status: Status
    confidence: float = Field(default=0.0, ge=0, le=1)
    required: bool = False
    reason: str = ""
    disagreements: list[str] = Field(default_factory=list)
    question_results: list[QuestionJudgement] = Field(default_factory=list)
