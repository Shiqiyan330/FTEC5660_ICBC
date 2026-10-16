from dataclasses import dataclass, field
from typing import Any, Callable

from langchain_core.tools import StructuredTool

from .checks import (
    check_entity_consistency,
    check_numeric_consistency,
    check_period_consistency,
    detect_conflicting_evidence,
    normalize_units,
    parse_financial_number,
    recalculate_claim,
)
from .memory import MemoryStore
from .retriever import RetrieverAdapter


@dataclass
class ToolPolicy:
    allowed: set[str] = field(default_factory=set)

    def permits(self, name: str) -> bool:
        return not self.allowed or name in self.allowed


class ToolRegistry:
    """Build LangChain tools with explicit pipeline permissions."""

    def __init__(self, retriever: RetrieverAdapter, *, memory: MemoryStore | None = None,
                 source_loader: Callable[[str], dict[str, Any]] | None = None):
        self.retriever = retriever
        self.memory = memory or MemoryStore()
        self.source_loader = source_loader

    def _tool(self, name: str, description: str, func: Callable[..., Any]) -> StructuredTool:
        return StructuredTool.from_function(func=func, name=name, description=description)

    def retrieval_tools(self) -> list[StructuredTool]:
        def search_supporting_evidence(query: str, top_k: int = 20) -> list[dict[str, Any]]:
            return self.retriever.search(query, query_type="supporting", top_k=top_k)

        def search_refuting_evidence(query: str, top_k: int = 20) -> list[dict[str, Any]]:
            return self.retriever.search(query, query_type="refuting", top_k=top_k)

        def search_evidence_gaps(query: str, top_k: int = 20) -> list[dict[str, Any]]:
            return self.retriever.search(query, query_type="gap", top_k=top_k)

        def retrieve_document(evidence_id: str) -> dict[str, Any]:
            if self.source_loader is None:
                return {"evidence_id": evidence_id, "status": "unavailable"}
            return self.source_loader(evidence_id)

        def retrieve_adjacent_context(evidence_id: str) -> dict[str, Any]:
            return retrieve_document(evidence_id)

        return [
            self._tool("search_supporting_evidence", "Search evidence that supports a claim.", search_supporting_evidence),
            self._tool("search_refuting_evidence", "Search evidence that refutes a claim.", search_refuting_evidence),
            self._tool("search_evidence_gaps", "Search evidence for missing context or conditions.", search_evidence_gaps),
            self._tool("retrieve_document", "Read the source location for an evidence ID.", retrieve_document),
            self._tool("retrieve_adjacent_context", "Read surrounding source context.", retrieve_adjacent_context),
        ]

    def deterministic_tools(self) -> list[StructuredTool]:
        return [
            self._tool("parse_financial_number", "Parse a financial number.", parse_financial_number),
            self._tool("normalize_units", "Normalize a financial amount to yuan.", normalize_units),
            self._tool("check_numeric_consistency", "Compare two numeric values.", check_numeric_consistency),
            self._tool("check_period_consistency", "Check whether a period occurs in source text.", check_period_consistency),
            self._tool("check_entity_consistency", "Check whether an entity occurs in source text.", check_entity_consistency),
            self._tool("detect_conflicting_evidence", "Detect supporting and refuting evidence together.", detect_conflicting_evidence),
            self._tool("recalculate_claim", "Recalculate a simple financial operation.", recalculate_claim),
        ]

    def review_tools(self) -> list[StructuredTool]:
        def lookup_memory(entity: str | None = None, metric: str | None = None,
                          period: str | None = None) -> list[dict[str, Any]]:
            return self.memory.lookup(entity=entity, metric=metric, period=period)

        def search_counterexample(query: str, top_k: int = 20) -> list[dict[str, Any]]:
            return self.retriever.search(query, query_type="counterexample", top_k=top_k)

        def request_human_review(reason: str, evidence_ids: list[str] | None = None) -> dict[str, Any]:
            return {"required": True, "reason": reason, "evidence_ids": evidence_ids or []}

        return [
            self._tool("lookup_memory", "Look up confirmed facts and prior review results.", lookup_memory),
            self._tool("search_counterexample", "Search for evidence that challenges the current judgement.", search_counterexample),
            self._tool("request_human_review", "Create a human review request.", request_human_review),
        ]

    def for_pipeline(self, pipeline: str) -> list[StructuredTool]:
        if pipeline == "search":
            return self.retrieval_tools()
        if pipeline == "judgement":
            return self.deterministic_tools()
        if pipeline == "review":
            return self.deterministic_tools() + self.review_tools()
        raise ValueError(f"unknown pipeline: {pipeline}")

    def all_tools(self) -> list[StructuredTool]:
        return self.retrieval_tools() + self.deterministic_tools() + self.review_tools()
