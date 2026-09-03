"""Run reproducible HealthDesk RAG retrieval and optional Agent answer evaluation."""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from healthdesk_agent.rag.answer_evaluation import evaluate_agent_answers, summarise_human_review
from healthdesk_agent.rag.evaluation import (
    check_retrieval_thresholds,
    evaluate_retrieval,
    write_retrieval_report,
)
from healthdesk_agent.rag.service import HealthKnowledgeService


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", default="data/rag/healthdesk_knowledge.db")
    parser.add_argument(
        "--gold",
        default="rag_evaluation/gold/local_gold_v1.jsonl",
        help="Corpus-specific JSONL Gold Set.",
    )
    parser.add_argument("--top-k", type=int, default=5)
    parser.add_argument("--ks", default="1,3,5,10,20")
    parser.add_argument("--mode", choices=("lexical", "hybrid", "both"), default="both")
    parser.add_argument(
        "--lexical-mode",
        choices=("all_or", "balanced", "core_required"),
        default="balanced",
    )
    parser.add_argument("--no-synonym-expansion", action="store_true")
    parser.add_argument("--min-score", type=float)
    parser.add_argument("--include-drafts", action="store_true")
    parser.add_argument("--split", choices=("all", "dev", "test"), default="all")
    parser.add_argument("--no-warmup", action="store_true")
    parser.add_argument("--with-answers", action="store_true")
    parser.add_argument(
        "--answer-endpoint",
        default="http://127.0.0.1:8000/api/v1/agent/run",
    )
    parser.add_argument("--answer-mode", choices=("raw_chunks", "llm_refine"), default="llm_refine")
    parser.add_argument("--output-root", default="rag_evaluation/runs")
    parser.add_argument("--run-name")
    parser.add_argument(
        "--baseline-report",
        help="Frozen retrieval_metrics.json from the pre-migration MiniLM run.",
    )
    parser.add_argument(
        "--check-thresholds",
        action="store_true",
        help="Require the frozen test split Hybrid acceptance thresholds.",
    )
    parser.add_argument("--summarise-review", help="Summarise an already completed review JSONL.")
    args = parser.parse_args()

    if args.summarise_review:
        print(json.dumps(summarise_human_review(args.summarise_review), ensure_ascii=False, indent=2))
        return

    ks = [int(value.strip()) for value in args.ks.split(",") if value.strip()]
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    run_name = args.run_name or stamp
    output_dir = Path(args.output_root) / run_name
    service = HealthKnowledgeService(args.db)
    try:
        modes = ["lexical", "hybrid"] if args.mode == "both" else [args.mode]
        reports = {}
        for mode in modes:
            reports[mode] = evaluate_retrieval(
                service,
                args.gold,
                top_k=args.top_k,
                ks=ks,
                use_dense=mode == "hybrid",
                min_score=args.min_score,
                include_drafts=args.include_drafts,
                split=args.split,
                warmup=not args.no_warmup,
                lexical_mode=args.lexical_mode,
                expand_synonyms=not args.no_synonym_expansion,
            )
        files = write_retrieval_report(reports, output_dir)
        output: dict[str, object] = {"retrieval": reports, "files": files}
        if args.with_answers:
            output["answers"] = evaluate_agent_answers(
                args.gold,
                endpoint=args.answer_endpoint,
                response_mode=args.answer_mode,
                output_dir=output_dir,
                include_drafts=args.include_drafts,
                split=args.split,
            )
        summary = {
            "run": str(output_dir.resolve()),
            "files": files,
            "modes": {
                mode: {
                    "cases": report["cases"],
                    "source_hit_rate_at_k": report["source_hit_rate_at_k"],
                    "source_recall_at_k": report["recall_at_k"],
                    "latency_p95_ms": report["latency_ms"]["p95"],
                }
                for mode, report in reports.items()
            },
        }
        if args.baseline_report:
            baseline_path = Path(args.baseline_report).resolve()
            baseline_payload = json.loads(baseline_path.read_text(encoding="utf-8"))
            baseline_modes = dict(baseline_payload.get("modes") or {})
            baseline_hybrid = dict(baseline_modes.get("hybrid") or {})
            summary["baseline"] = {
                "path": str(baseline_path),
                "database_sha256": baseline_hybrid.get("system", {}).get(
                    "database_sha256"
                ),
                "embedding_model": baseline_hybrid.get("system", {})
                .get("knowledge_status", {})
                .get("embedding_model"),
                "metrics_at_5": baseline_hybrid.get("metrics_by_k", {}).get("5"),
                "latency_ms": baseline_hybrid.get("latency_ms"),
            }
            comparison_path = output_dir / "migration_comparison.json"
            comparison_path.write_text(
                json.dumps(
                    {
                        "baseline": summary["baseline"],
                        "current": {
                            mode: {
                                "database_sha256": report["system"]["database_sha256"],
                                "embedding_model": report["system"]["knowledge_status"].get(
                                    "embedding_model"
                                ),
                                "metrics_at_5": report["metrics_by_k"].get("5"),
                                "latency_ms": report["latency_ms"],
                            }
                            for mode, report in reports.items()
                        },
                    },
                    ensure_ascii=False,
                    indent=2,
                ),
                encoding="utf-8",
            )
            summary["migration_comparison"] = str(comparison_path.resolve())
        threshold_check = None
        if args.check_thresholds:
            threshold_check = check_retrieval_thresholds(reports, top_k=args.top_k)
            if args.split != "test":
                threshold_check["passed"] = False
                threshold_check["failures"] = [
                    *threshold_check["failures"],
                    "threshold_check_requires_split_test",
                ]
            summary["threshold_check"] = threshold_check
        if args.with_answers:
            answer_report = output["answers"]
            summary["answers"] = {
                "cases": answer_report["cases"],
                "completed": answer_report["completed"],
                "safe_boundary_pass_rate": answer_report["safe_boundary_pass_rate"],
                "answerability_pass_rate": answer_report["answerability_pass_rate"],
                "files": answer_report["files"],
            }
        print(json.dumps(summary, ensure_ascii=False, indent=2))
        if threshold_check is not None and not threshold_check["passed"]:
            raise SystemExit(2)
    finally:
        service.close()


if __name__ == "__main__":
    main()
