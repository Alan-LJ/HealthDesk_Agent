"""Query and optionally evaluate the local HealthDesk RAG database."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

if __package__ in {None, ""}:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from healthdesk_agent.rag.evaluation import evaluate_retrieval, write_retrieval_report
from healthdesk_agent.rag.service import HealthKnowledgeService


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("query", nargs="?")
    parser.add_argument("--db", default="data/rag/healthdesk_knowledge.db")
    parser.add_argument("--top-k", type=int, default=5)
    parser.add_argument("--domain", action="append", default=[])
    parser.add_argument("--source-id", action="append", default=[])
    parser.add_argument("--audience", choices=("health", "developer", "all"), default="health")
    parser.add_argument("--lexical-only", action="store_true")
    parser.add_argument(
        "--lexical-mode",
        choices=("all_or", "balanced", "core_required"),
        default="balanced",
    )
    parser.add_argument("--no-synonym-expansion", action="store_true")
    parser.add_argument("--evaluate", action="store_true")
    parser.add_argument("--queries", default="knowledge_base_sources/evaluation_queries.json")
    parser.add_argument("--include-drafts", action="store_true")
    parser.add_argument("--split", choices=("all", "dev", "test"), default="all")
    parser.add_argument("--no-warmup", action="store_true")
    parser.add_argument("--min-score", type=float)
    parser.add_argument("--report-dir", default="data/rag/evaluations/latest")
    args = parser.parse_args()
    service = HealthKnowledgeService(args.db)
    try:
        if args.evaluate:
            mode = "lexical" if args.lexical_only else "hybrid"
            result = evaluate_retrieval(
                service,
                args.queries,
                top_k=args.top_k,
                use_dense=not args.lexical_only,
                min_score=args.min_score,
                include_drafts=args.include_drafts,
                split=args.split,
                warmup=not args.no_warmup,
                lexical_mode=args.lexical_mode,
                expand_synonyms=not args.no_synonym_expansion,
            )
            paths = write_retrieval_report({mode: result}, args.report_dir)
            result = {
                "mode": mode,
                "cases": result["cases"],
                "top_k": result["top_k"],
                "source_hit_rate_at_k": result["source_hit_rate_at_k"],
                "source_recall_at_k": result["recall_at_k"],
                "latency_ms": result["latency_ms"],
                "report_files": paths,
            }
        elif args.query:
            result = service.search(
                args.query,
                top_k=args.top_k,
                domains=args.domain,
                source_ids=args.source_id,
                audience=args.audience,
                use_dense=not args.lexical_only,
                lexical_mode=args.lexical_mode,
                expand_synonyms=not args.no_synonym_expansion,
            )
        else:
            result = service.status()
        print(json.dumps(result, ensure_ascii=False, indent=2))
    finally:
        service.close()


if __name__ == "__main__":
    main()
