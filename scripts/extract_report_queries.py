"""Extract query_manifest.json from a PDF, TXT, or DOCX credit report."""

import argparse
import os
from pathlib import Path

from dotenv import load_dotenv
from langchain_openai import ChatOpenAI

from query_extraction import extract_queries


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("report", type=Path)
    parser.add_argument("--output", type=Path, default=Path("data/results/query_manifest.json"))
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[1]
    load_dotenv(root / ".env")
    llm = ChatOpenAI(
        api_key=os.environ["DEEPSEEK_API_KEY"],
        base_url=os.getenv("DEEPSEEK_CHAT_BASE_URL", "https://api.deepseek.com"),
        model=os.getenv("DEEPSEEK_CHAT_MODEL", "deepseek-chat"),
        temperature=0,
        max_tokens=4096,
    )
    manifest = extract_queries(args.report, llm, args.output)
    print(f"Parts: {len(manifest.parts)}")
    print(f"Queries: {sum(len(part.queries) for part in manifest.parts)}")
    print(f"Saved: {args.output}")


if __name__ == "__main__":
    main()
