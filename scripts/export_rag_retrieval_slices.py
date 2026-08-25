"""Export complete retrieved slices for auditable RAG evaluation."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from healthdesk_agent.rag.evaluation import load_evaluation_cases
from healthdesk_agent.rag.retriever import HybridRetriever


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", default="data/rag/healthdesk_knowledge.db")
    parser.add_argument("--gold", required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--top-k", type=int, default=3)
    parser.add_argument("--mode", choices=("lexical", "hybrid"), default="hybrid")
    parser.add_argument("--lexical-mode", default="balanced")
    args = parser.parse_args()

    cases = load_evaluation_cases(args.gold)
    retriever = HybridRetriever(args.db)
    rows: list[dict[str, object]] = []
    try:
        for case in cases:
            result_hits, retrieval_mode = retriever.search(
                case["query"],
                top_k=max(1, min(args.top_k, 20)),
                domains=case["domains"],
                audience=case["audience"],
                use_dense=args.mode == "hybrid",
                lexical_mode=args.lexical_mode,
            )
            relevant = set(case["relevant_chunk_ids"])
            hits = []
            for rank, hit in enumerate(result_hits, 1):
                hits.append(
                    {
                        "rank": rank,
                        "relevant": hit.chunk_id in relevant,
                        "chunk_id": hit.chunk_id,
                        "source_id": hit.source_id,
                        "page_start": hit.page_start,
                        "page_end": hit.page_end,
                        "content_type": hit.content_type,
                        "heading_path": hit.heading_path,
                        "score": round(hit.score, 6),
                        "lexical_rank": hit.lexical_rank,
                        "dense_rank": hit.dense_rank,
                        "citation": hit.citation,
                        "text": hit.text,
                    }
                )
            rows.append(
                {
                    "case_id": case["id"],
                    "query": case["query"],
                    "relevant_chunk_ids": sorted(relevant),
                    "retrieval_mode": retrieval_mode,
                    "hits": hits,
                }
            )
    finally:
        retriever.close()

    payload = {
        "schema_version": "1.0",
        "mode": args.mode,
        "top_k": max(1, min(args.top_k, 20)),
        "gold": str(Path(args.gold).resolve()),
        "cases": rows,
    }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    print(args.output.resolve())


if __name__ == "__main__":
    main()
