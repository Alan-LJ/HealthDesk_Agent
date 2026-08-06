"""Discover the on-disk corpus and reconcile it with manifest metadata."""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Any

from .models import SourceRecord


SUPPORTED_SUFFIXES = {".pdf", ".html", ".htm", ".md", ".txt"}


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _slug(value: str) -> str:
    value = re.sub(r"[^a-zA-Z0-9\u4e00-\u9fff]+", "_", value).strip("_").lower()
    return value[:100] or "source"


def _read_json(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    return json.loads(path.read_text(encoding="utf-8"))


def discover_sources(root: str | Path) -> tuple[list[SourceRecord], dict[str, Any]]:
    root = Path(root).resolve()
    manifest = _read_json(root / "manifest.json")
    config = _read_json(root / "rag_config.json")
    manifest_items = manifest.get("sources", [])
    by_path = {str(item.get("local_path", "")).replace("\\", "/"): item for item in manifest_items}
    by_hash: dict[str, dict[str, Any]] = {}
    for item in manifest_items:
        if item.get("sha256"):
            by_hash[str(item["sha256"]).lower()] = item

    excluded = config.get("exclude", {})
    overrides = config.get("overrides", {})
    defaults = config.get("domain_defaults", {})
    force_ocr = set(config.get("force_ocr", []))
    records: list[SourceRecord] = []
    audit: dict[str, Any] = {"indexed": [], "excluded": [], "duplicates": [], "manifest_missing": []}
    seen_hashes: dict[str, str] = {}

    all_files = sorted(path for path in root.rglob("*") if path.is_file())
    for path in all_files:
        relative = path.relative_to(root).as_posix()
        suffix = path.suffix.lower()
        if relative in {"manifest.json", "rag_config.json"}:
            continue
        if relative in excluded:
            audit["excluded"].append({"path": relative, "reason": excluded[relative]})
            continue
        if suffix == ".url":
            audit["excluded"].append({"path": relative, "reason": "URL 快捷方式不含可索引正文"})
            continue
        if suffix not in SUPPORTED_SUFFIXES:
            continue

        digest = _sha256(path)
        if digest in seen_hashes:
            audit["duplicates"].append(
                {"path": relative, "duplicate_of": seen_hashes[digest], "sha256": digest}
            )
            continue

        meta = dict(by_path.get(relative) or by_hash.get(digest) or {})
        meta.update(defaults.get(path.parent.name, {}))
        meta.update(overrides.get(relative, {}))
        recommended = bool(meta.get("recommended_indexing", True))
        if not recommended:
            audit["excluded"].append(
                {"path": relative, "reason": str(meta.get("status") or "manifest 标记为不建议入库")}
            )
            continue

        domain = path.parent.name if path.parent != root else "general"
        source_id = str(meta.get("id") or _slug(path.stem))
        record = SourceRecord(
            source_id=source_id,
            path=path,
            relative_path=relative,
            sha256=digest,
            title=str(meta.get("title") or path.stem.replace("_", " ")),
            authority=str(meta.get("authority") or "Unknown"),
            domain=str(meta.get("category") or domain),
            language=str(meta.get("language") or "unknown"),
            version=str(meta.get("version") or ""),
            source_url=str(meta.get("source_url") or ""),
            status=str(meta.get("status") or "downloaded"),
            evidence_tier=int(meta.get("evidence_tier", 2)),
            audience=str(meta.get("audience") or "health"),
            rights_note=str(meta.get("rights_note") or ""),
            notes=str(meta.get("notes") or ""),
            force_ocr=relative in force_ocr,
        )
        seen_hashes[digest] = relative
        records.append(record)
        audit["indexed"].append({"path": relative, "source_id": source_id, "sha256": digest})

    actual_paths = {path.relative_to(root).as_posix() for path in all_files}
    for manifest_path in by_path:
        if manifest_path and manifest_path not in actual_paths:
            audit["manifest_missing"].append(manifest_path)
    return records, audit
