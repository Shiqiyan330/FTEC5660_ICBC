"""Run step four on a step-two query manifest and source files."""

import argparse
import json
import os
from pathlib import Path

from dotenv import load_dotenv
from langchain_openai import ChatOpenAI

from provenance_search.loaders import load_file
from provenance_search.reranker import QwenReranker
from provenance_search.searcher import EvidenceSearcher, QwenEmbedder
from provenance_search.verifier import EvidenceVerifier
from query_extraction.models import QueryManifest


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("manifest", type=Path)
    parser.add_argument("sources", nargs="+", type=Path)
    parser.add_argument("--output", type=Path, default=Path("data/results/provenance_map.json"))
    parser.add_argument("--fusion", choices=("weighted", "rrf"), default="weighted")
    parser.add_argument("--resume", action="store_true", help="Continue from existing output")
    args = parser.parse_args()
    load_dotenv(Path(__file__).resolve().parents[1] / ".env")
    manifest = QueryManifest.model_validate_json(args.manifest.read_text(encoding="utf-8"))
    evidence = [item for source in args.sources for item in load_file(source)]
    if len({item.evidence_id for item in evidence}) != len(evidence):
        raise ValueError("Duplicate evidence IDs across source files")
    reranker = None
    if os.getenv("QWEN_RERANK_URL"):
        reranker = QwenReranker(
            api_key=os.environ["QWEN_API_KEY"], url=os.environ["QWEN_RERANK_URL"],
            model=os.getenv("QWEN_RERANK_MODEL", "qwen3-rerank"),
        )
    searcher = EvidenceSearcher(QwenEmbedder(
        api_key=os.environ["QWEN_API_KEY"], base_url=os.environ["QWEN_EMBEDDING_BASE_URL"],
        model=os.getenv("QWEN_EMBEDDING_MODEL", "text-embedding-v4"),
    ), fusion=args.fusion, reranker=reranker)
    searcher.add(evidence)
    verifier = EvidenceVerifier(ChatOpenAI(
        api_key=os.environ["DEEPSEEK_API_KEY"],
        base_url=os.getenv("DEEPSEEK_CHAT_BASE_URL", "https://api.deepseek.com"),
        model=os.getenv("DEEPSEEK_CHAT_MODEL", "deepseek-chat"), temperature=0,
        max_tokens=1024,
    ))
    output = json.loads(args.output.read_text(encoding="utf-8")) if args.resume and args.output.exists() else {}
    for part in manifest.parts:
        if part.part_id in output:
            continue
        candidates = {}
        for query in part.queries:
            result = searcher.search(query.text, query.top_k, terms=query.terms,
                                     candidate_k=max(20, query.top_k))
            for item in result["supporting"]:
                previous = candidates.get(item["evidence_id"])
                if previous is None or item["rank"] < previous["rank"]:
                    candidates[item["evidence_id"]] = item
        ranked = sorted(candidates.values(), key=lambda item: (item["rank"], -item["score"]))[:10]
        verdict = verifier.verify({"content": part.content, "claim": part.claim.model_dump() if part.claim else None}, ranked)
        output[part.part_id] = {
            "text": part.content, "location": part.location.model_dump(),
            "queries": [query.model_dump() for query in part.queries],
            **verdict, "candidates": ranked,
        }
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(output, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"{part.part_id}: {verdict['status']}")
    print(f"Saved: {args.output}")


if __name__ == "__main__":
    main()
