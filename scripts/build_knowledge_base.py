"""Build the local HealthDesk RAG database."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

if __package__ in {None, ""}:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from healthdesk_agent.rag.builder import build_knowledge_base


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sources", default="knowledge_base_sources")
    parser.add_argument("--output", default="data/rag/healthdesk_knowledge.db")
    parser.add_argument("--lexical-only", action="store_true")
    parser.add_argument("--no-ocr", action="store_true")
    parser.add_argument(
        "--visual-embeddings",
        action="store_true",
        default=None,
        help="Use the explicitly enabled remote multimodal embedding API for extracted document images.",
    )
    args = parser.parse_args()
    report = build_knowledge_base(
        args.sources,
        args.output,
        enable_dense=not args.lexical_only,
        enable_ocr=not args.no_ocr,
        enable_visual_embeddings=args.visual_embeddings,
    )
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
