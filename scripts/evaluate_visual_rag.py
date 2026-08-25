"""Evaluate visual asset retrieval without invoking the remote VLM."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

if __package__ in {None, ""}:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from healthdesk_agent.rag.service import HealthKnowledgeService
from healthdesk_agent.rag.visual_evaluation import (
    evaluate_curve_calibration,
    evaluate_visual_retrieval,
)


def _load_cases(path: Path) -> list[dict[str, object]]:
    text = path.read_text(encoding="utf-8")
    if path.suffix.lower() == ".jsonl":
        return [json.loads(line) for line in text.splitlines() if line.strip()]
    value = json.loads(text)
    if not isinstance(value, list):
        raise ValueError("Visual evaluation file must contain a JSON array or JSONL objects")
    return [dict(item) for item in value]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("cases", type=Path)
    parser.add_argument("--database", default="data/rag/healthdesk_knowledge.db")
    parser.add_argument("--lexical-only", action="store_true")
    parser.add_argument("--minimum-score", type=float, default=0.2)
    parser.add_argument(
        "--mode",
        choices=("retrieval", "calibration"),
        default="retrieval",
    )
    parser.add_argument("--y-tolerance", type=float, default=1.0)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()

    service = HealthKnowledgeService(args.database)
    try:
        cases = _load_cases(args.cases)
        if args.mode == "calibration":
            report = evaluate_curve_calibration(
                service,
                cases,
                y_absolute_tolerance=max(0.0, args.y_tolerance),
            )
        else:
            report = evaluate_visual_retrieval(
                service,
                cases,
                use_dense=not args.lexical_only,
                minimum_score=args.minimum_score,
            )
    finally:
        service.close()
    encoded = json.dumps(report, ensure_ascii=False, indent=2)
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(encoded + "\n", encoding="utf-8")
    print(encoded)


if __name__ == "__main__":
    main()
