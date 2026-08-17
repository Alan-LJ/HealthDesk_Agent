"""Download auditable public RAG component benchmarks outside the production KB."""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))


def _require_datasets() -> Any:
    try:
        import datasets
    except ImportError as exc:
        raise SystemExit(
            "缺少公开评测依赖。请先在已重建的虚拟环境中运行：\n"
            "  python -m pip install -r requirements-rag-eval.txt"
        ) from exc
    return datasets


def _save_dataset(dataset: Any, target: Path) -> dict[str, Any]:
    target.parent.mkdir(parents=True, exist_ok=True)
    dataset.save_to_disk(str(target))
    if hasattr(dataset, "keys"):
        splits = {name: len(value) for name, value in dataset.items()}
    else:
        splits = {"data": len(dataset)}
    return {"path": str(target.resolve()), "splits": splits}


def _download_repository(
    datasets: Any,
    repository: str,
    target: Path,
    *,
    revision: str,
    requested_config: str | None = None,
) -> dict[str, Any]:
    """Persist every HF config explicitly; many IR repos have corpus/query/qrels configs."""

    if requested_config:
        config_names = [requested_config]
    else:
        config_names = datasets.get_dataset_config_names(repository, revision=revision)
    configs = {}
    for config_name in config_names:
        loaded = datasets.load_dataset(repository, config_name, revision=revision)
        configs[config_name] = _save_dataset(loaded, target / config_name)
    return {"path": str(target.resolve()), "configs": configs}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", default="rag_evaluation/config/public_benchmarks.json")
    parser.add_argument("--output", default="rag_evaluation/public_data")
    parser.add_argument("--dataset", action="append", default=[])
    parser.add_argument("--revision", default="main")
    parser.add_argument("--include-disabled", action="store_true")
    args = parser.parse_args()

    datasets = _require_datasets()
    config = json.loads(Path(args.config).read_text(encoding="utf-8"))
    selected_ids = set(args.dataset)
    output = Path(args.output)
    audit = {
        "created_at": datetime.now(timezone.utc).isoformat(),
        "revision": args.revision,
        "datasets_library_version": datasets.__version__,
        "items": [],
    }
    for item in config["datasets"]:
        if selected_ids and item["id"] not in selected_ids:
            continue
        if not item.get("enabled", False) and not args.include_disabled:
            continue
        result = _download_repository(
            datasets,
            item["repository"],
            output / item["id"] / "dataset",
            revision=args.revision,
            requested_config=item.get("config"),
        )
        qrels_repository = item.get("qrels_repository")
        if qrels_repository:
            result["qrels"] = _download_repository(
                datasets,
                qrels_repository,
                output / item["id"] / "qrels",
                revision=args.revision,
            )
        audit["items"].append({**item, **result})
        print(f"Prepared {item['id']} -> {result['path']}")

    output.mkdir(parents=True, exist_ok=True)
    audit_path = output / "download_audit.json"
    audit_path.write_text(json.dumps(audit, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"Audit: {audit_path.resolve()}")


if __name__ == "__main__":
    main()
