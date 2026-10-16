"""Run the fourth-step verification pipeline on a reviewed query manifest."""

import argparse
import json
import os
import sys
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from claim_verification import (
    EvidenceSelectionPipeline,
    JudgementPipeline,
    QuestionSearchPipeline,
    ReviewPipeline,
    RetrieverAdapter,
    VerificationPipeline,
    VerificationRequest,
)
from claim_verification.models import ClaimFacts


def _chat_model(env_prefix: str, *, temperature: float = 0):
    from langchain_openai import ChatOpenAI

    key = os.getenv(f"{env_prefix}_API_KEY")
    base_url = os.getenv(f"{env_prefix}_BASE_URL") or os.getenv(f"{env_prefix}_CHAT_BASE_URL")
    model = os.getenv(f"{env_prefix}_MODEL") or os.getenv(f"{env_prefix}_CHAT_MODEL")
    if not key or not base_url or not model:
        return None
    return ChatOpenAI(
        api_key=key, base_url=base_url, model=model, temperature=temperature,
        timeout=120, max_tokens=4096,
        model_kwargs={"response_format": {"type": "json_object"}},
    )


def _request(part: dict[str, Any]) -> VerificationRequest:
    claim = part.get("claim") or {}
    if isinstance(claim, dict):
        claim_text = claim.get("statement") or part["content"]
    else:
        claim_text = str(claim)
    questions = part.get("review_questions") or [
        {"question_id": query["query_id"], "type": "query", "text": query["text"]}
        for query in part["queries"]
    ]
    claim_facts = {
        key: claim.get(key)
        for key in ("metric", "value", "unit", "period", "comparison_period")
        if isinstance(claim, dict) and claim.get(key) is not None
    }
    return VerificationRequest(
        claim_id=part["part_id"], claim=claim_text,
        review_questions=questions,
        claim_facts=ClaimFacts.model_validate(claim_facts),
        source_scope=part.get("source_scope", {}),
    )


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("manifest", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--no-llm", action="store_true", help="run deterministic fallbacks without judgement models")
    parser.add_argument("--limit", type=int, default=None, help="only process the first N parts for a smoke run")
    parser.add_argument("--retrieval-json", type=Path, default=None, help="reuse a prior retrieval JSON and skip embedding calls")
    parser.add_argument("--trace", action="store_true", help="include full intermediate pipeline artifacts in each result")
    parser.add_argument("--workers", type=int, default=1, help="number of independent claims to process concurrently")
    parser.add_argument("--resume", action="store_true", help="resume incomplete output at --output")
    args = parser.parse_args()
    if args.workers < 1:
        parser.error("--workers must be positive")
    root = ROOT
    load_dotenv(root / ".env")
    from provenance_search import EvidenceSearcher
    from provenance_search.loaders import load_file
    from provenance_search.searcher import QwenEmbedder
    from query_extraction.models import QueryManifest

    manifest = QueryManifest.model_validate_json(args.manifest.read_text(encoding="utf-8"))
    evidence = load_file(root / "data/0303_financials.xlsx") + load_file(root / "data/03031.pdf")
    if args.retrieval_json:
        cached = json.loads(args.retrieval_json.read_text(encoding="utf-8"))
        by_query = {item["query"]: item.get("candidates", item.get("top5", [])) for item in cached["results"]}
        class CachedSearcher:
            def search(self, query: str, top_k: int = 20):
                items = by_query.get(query, [])[:top_k]
                return {
                    "supporting": items,
                    "refuting": items,
                    "gap": items,
                    "planned_queries": [],
                }
        adapter = RetrieverAdapter(CachedSearcher())
    else:
        searcher = EvidenceSearcher(QwenEmbedder(
            api_key=os.environ["QWEN_API_KEY"],
            base_url=os.environ["QWEN_EMBEDDING_BASE_URL"],
            model=os.getenv("QWEN_EMBEDDING_MODEL", "text-embedding-v4"),
        ))
        searcher.add(evidence)
        adapter = RetrieverAdapter(searcher)
    judge_llm = None if args.no_llm else _chat_model("DEEPSEEK")
    review_llm = None if args.no_llm else _chat_model("DEEPSEEK_REVIEW") or _chat_model("DEEPSEEK")
    pipeline = VerificationPipeline(
        QuestionSearchPipeline(adapter, top_k=20),
        EvidenceSelectionPipeline(judge_llm),
        JudgementPipeline(judge_llm),
        ReviewPipeline(review_llm),
        include_trace=args.trace,
    )
    parts = manifest.model_dump()["parts"]
    if args.limit is not None:
        parts = parts[:args.limit]
    payload = {
        "manifest": str(args.manifest), "evidence_count": len(evidence),
        "part_count": 0, "expected_part_count": len(parts), "results": [], "complete": False,
        "llm_enabled": judge_llm is not None,
        "candidate_policy": {"internal_top_k_per_question": 20, "selected_min": 5, "selected_max": 10, "display_top_k": 5},
        "trace_enabled": args.trace,
    }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    existing = {}
    if args.resume and args.output.exists():
        prior = json.loads(args.output.read_text(encoding="utf-8"))
        existing = {item["claim_id"]: item for item in prior.get("results", [])}
        payload.update(results=list(existing.values()), part_count=len(existing), complete=False)
        parts = [part for part in parts if part["part_id"] not in existing]
    completed = {}
    with ThreadPoolExecutor(max_workers=args.workers) as executor:
        pending = {executor.submit(pipeline.invoke, _request(part)): i for i, part in enumerate(parts)}
        for future in as_completed(pending):
            result = future.result().model_dump()
            completed[pending[future]] = result
            payload.update(
                results=[existing[part_id] for part_id in [p["part_id"] for p in manifest.model_dump()["parts"] if p["part_id"] in existing]
                         ] + [completed[i] for i in sorted(completed)],
                part_count=len(existing) + len(completed),
                complete=len(existing) + len(completed) == len(manifest.model_dump()["parts"]),
            )
            args.output.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
            print(f"Completed {len(completed)}/{len(parts)}: {result['claim_id']} "
                  f"status={result['status']} errors={len(result['review']['llm_errors'])}", flush=True)
    payload["complete"] = len(existing) + len(completed) == len(manifest.model_dump()["parts"])
    args.output.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"Evidence: {len(evidence)}")
    print(f"Parts: {len(existing) + len(completed)}")
    print(f"LLM enabled: {judge_llm is not None}")
    print(f"Saved: {args.output}")


if __name__ == "__main__":
    main()
