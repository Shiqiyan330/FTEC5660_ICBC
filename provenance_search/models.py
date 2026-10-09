from dataclasses import asdict, dataclass, field
from typing import Any


@dataclass(frozen=True)
class Evidence:
    """A searchable unit with a stable location for the HTML demo."""

    evidence_id: str
    content: str
    source_file: str
    source_type: str
    location: dict[str, Any] = field(default_factory=dict)
    metadata: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class SearchResult:
    evidence: Evidence
    score: float
    dense_score: float
    sparse_score: float
    rank: int

    def to_dict(self) -> dict[str, Any]:
        item = self.evidence.to_dict()
        item.update(
            {
                "score": round(self.score, 6),
                "dense_score": round(self.dense_score, 6),
                "sparse_score": round(self.sparse_score, 6),
                "rank": self.rank,
            }
        )
        return item
