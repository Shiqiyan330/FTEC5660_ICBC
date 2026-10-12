from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


class Location(BaseModel):
    model_config = ConfigDict(extra="allow")

    type: Literal["pdf", "txt", "docx"]
    file: str


class Claim(BaseModel):
    model_config = ConfigDict(extra="forbid")

    metric: str | None = None
    value: float | None = None
    unit: str | None = None
    period: str | None = None
    comparison_period: str | None = None
    statement: str | None = None


class QuerySpec(BaseModel):
    model_config = ConfigDict(extra="forbid")

    query_id: str = Field(min_length=1)
    text: str = Field(min_length=1)
    terms: list[str] = Field(default_factory=list)
    top_k: int = Field(default=5, ge=1)


class ReportPart(BaseModel):
    model_config = ConfigDict(extra="forbid")

    part_id: str = Field(min_length=1)
    type: Literal["structured", "unstructured"]
    content: str = Field(min_length=1)
    location: Location
    claim: Claim | None = None
    queries: list[QuerySpec] = Field(min_length=1)


class QueryManifest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    schema_version: str = "0.2"
    report: dict[str, Any]
    parts: list[ReportPart] = Field(min_length=1)


class ExtractedPart(BaseModel):
    """Model output before deterministic locations and IDs are attached."""

    type: Literal["structured", "unstructured"]
    content: str = Field(min_length=1)
    claim: Claim | None = None
    queries: list[QuerySpec] = Field(min_length=1)


class ExtractedParts(BaseModel):
    parts: list[ExtractedPart] = Field(default_factory=list)
