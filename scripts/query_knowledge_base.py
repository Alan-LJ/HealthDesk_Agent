"""Query and optionally evaluate the local HealthDesk RAG database."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

if __package__ in {None, ""}:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from healthdesk_agent.rag.evaluation import evaluate_retrieval
from healthdesk_agent.rag.service import HealthKnowledgeService


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("query", nargs="?")
    parser.add_argument("--db", default="data/rag/healthdesk_knowledge.db")
    parser.add_argument("--top-k", type=int, default=5)
    parser.add_argument("--domain", action="append", default=[])
    parser.add_argument("--audience", choices=("health", "developer", "all"), default="health")
    parser.add_argument("--lexical-only", action="store_true")
    parser.add_argument("--evaluate", action="store_true")
    parser.add_argument("--queries", default="knowledge_base_sources/evaluation_queries.json")
    args = parser.parse_args()
    service = HealthKnowledgeService(args.db)
    try:
        if args.evaluate:
            result = evaluate_retrieval(service, args.queries, top_k=args.top_k)
            report_path = Path(args.db).resolve().parent / "reports" / "evaluation_report.json"
            report_path.parent.mkdir(parents=True, exist_ok=True)
            report_path.write_text(
                json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8"
            )
        elif args.query:
            result = service.search(
                args.query,
                top_k=args.top_k,
                domains=args.domain,
                audience=args.audience,
                use_dense=not args.lexical_only,
            )
        else:
            result = service.status()
        print(json.dumps(result, ensure_ascii=False, indent=2))
    finally:
        service.close()


if __name__ == "__main__":
    main()
