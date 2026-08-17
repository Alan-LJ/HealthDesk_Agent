"""Run public retrieval benchmarks for model screening, not product acceptance."""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path


DEFAULT_TASKS = ("CmedqaRetrieval", "MedicalRetrieval", "CMedQAv2-reranking")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--model",
        default="sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2",
    )
    parser.add_argument("--task", action="append", default=[])
    parser.add_argument("--output", default="rag_evaluation/public_runs")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()

    tasks = args.task or list(DEFAULT_TASKS)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    output = Path(args.output) / stamp
    output.mkdir(parents=True, exist_ok=True)
    command = [
        sys.executable,
        "-m",
        "mteb",
        "run",
        "-m",
        args.model,
        "-t",
        *tasks,
        "--output_folder",
        str(output),
    ]
    audit = {
        "created_at": datetime.now(timezone.utc).isoformat(),
        "purpose": "embedding component screening; not HealthDesk acceptance",
        "model": args.model,
        "tasks": tasks,
        "command": command,
        "output": str(output.resolve()),
    }
    (output / "run_audit.json").write_text(
        json.dumps(audit, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(json.dumps(audit, ensure_ascii=False, indent=2))
    if not args.dry_run:
        subprocess.run(command, check=True)


if __name__ == "__main__":
    main()
