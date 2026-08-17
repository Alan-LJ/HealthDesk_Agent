"""End-to-end, reproducible corpus build pipeline."""

from __future__ import annotations

import json
import os
import hashlib
import re
from collections import Counter
from pathlib import Path
from typing import Callable

from .catalog import discover_sources
from .chunking import chunk_document, estimate_tokens, lexicalize
from .embeddings import DEFAULT_EMBEDDING_MODEL, FastEmbedder
from .models import AssetRecord, ChunkRecord, ParentRecord, ParsedPage
from .parsers import parse_source
from .store import KnowledgeStoreWriter


def build_knowledge_base(
    source_root: str | Path = "knowledge_base_sources",
    output_db: str | Path = "data/rag/healthdesk_knowledge.db",
    *,
    model_name: str = DEFAULT_EMBEDDING_MODEL,
    enable_dense: bool = True,
    enable_ocr: bool = True,
    progress: Callable[[str], None] = print,
    reuse_processed: bool = True,
) -> dict[str, object]:
    source_root = Path(source_root).resolve()
    output_db = Path(output_db).resolve()
    rag_root = output_db.parent
    processed_root = rag_root / "processed"
    asset_root = rag_root / "assets"
    report_root = rag_root / "reports"
    model_root = rag_root / "models"
    for folder in (processed_root, asset_root, report_root, model_root):
        folder.mkdir(parents=True, exist_ok=True)

    sources, audit = discover_sources(source_root)
    progress(f"Discovered {len(sources)} indexable sources")
    all_parents: list[ParentRecord] = []
    all_chunks: list[ChunkRecord] = []
    all_assets: list[AssetRecord] = []
    source_stats: list[dict[str, object]] = []
    for number, source in enumerate(sources, start=1):
        progress(f"[{number}/{len(sources)}] {source.relative_path}")
        processed_path = processed_root / f"{source.source_id}.jsonl"
        cache_reused = bool(
            reuse_processed
            and processed_path.exists()
            and processed_path.stat().st_mtime >= source.path.stat().st_mtime
        )
        if cache_reused:
            pages = []
            for line in processed_path.read_text(encoding="utf-8").splitlines():
                value = json.loads(line)
                pages.append(
                    ParsedPage(
                        source_id=value["source_id"],
                        page_number=value.get("page"),
                        text=value.get("text", ""),
                        extraction_method=value.get("extraction_method", "cached"),
                        ocr_confidence=value.get("ocr_confidence"),
                        table_count=int(value.get("tables", 0)),
                        image_count=int(value.get("images", 0)),
                        graphics_count=int(value.get("graphics", 0)),
                        warnings=list(value.get("warnings", [])),
                    )
                )
            assets = []
            folder = asset_root / source.source_id
            pattern = re.compile(r"page-(\d+)-(table|figure-page)(?:-(\d+))?\.jpg$")
            for path in sorted(folder.glob("*.jpg")) if folder.exists() else []:
                match = pattern.match(path.name)
                if not match:
                    continue
                page_number = int(match.group(1))
                kind = match.group(2)
                suffix = match.group(3) or ""
                raw = f"{source.source_id}:{page_number}:{kind}:{suffix}".encode("utf-8")
                assets.append(
                    AssetRecord(
                        asset_id=hashlib.sha1(raw).hexdigest()[:20],
                        source_id=source.source_id,
                        page_number=page_number,
                        kind=kind,
                        relative_path=path.as_posix(),
                    )
                )
            progress(f"  reused {len(pages)} processed pages")
        else:
            pages, assets = parse_source(
                source,
                asset_root,
                enable_ocr=enable_ocr,
                progress=progress,
            )
        parents, chunks = chunk_document(source, pages)
        all_parents.extend(parents)
        all_chunks.extend(chunks)
        all_assets.extend(assets)
        if not cache_reused:
            with processed_path.open("w", encoding="utf-8", newline="\n") as handle:
                for page in pages:
                    handle.write(
                        json.dumps(
                            {
                                "source_id": page.source_id,
                                "page": page.page_number,
                                "extraction_method": page.extraction_method,
                                "ocr_confidence": page.ocr_confidence,
                                "tables": page.table_count,
                                "images": page.image_count,
                                "graphics": page.graphics_count,
                                "warnings": page.warnings,
                                "text": page.text,
                            },
                            ensure_ascii=False,
                        )
                        + "\n"
                    )
        methods = Counter(page.extraction_method for page in pages)
        source_stats.append(
            {
                "source_id": source.source_id,
                "relative_path": source.relative_path,
                "pages": len(pages),
                "parents": len(parents),
                "chunks": len(chunks),
                "assets": len(assets),
                "cache_reused": cache_reused,
                "extraction_methods": dict(methods),
            }
        )
        progress(f"  -> {len(chunks)} child chunks, {len(assets)} visual assets")

    vectors = []
    reviewed_facts_path = source_root / "reviewed_facts.json"
    if reviewed_facts_path.exists():
        by_source = {item.source_id: item for item in sources}
        for fact in json.loads(reviewed_facts_path.read_text(encoding="utf-8")):
            source = by_source.get(str(fact.get("source_id")))
            if source is None:
                progress(f"Skipping reviewed fact with unknown source: {fact.get('fact_id')}")
                continue
            text = str(fact["text"]).strip()
            heading = str(fact.get("heading_path") or "审校事实卡")
            page = int(fact["page"]) if fact.get("page") is not None else None
            raw = f"{source.source_id}:reviewed:{fact['fact_id']}:{text}".encode("utf-8")
            chunk_id = hashlib.sha1(raw).hexdigest()[:24]
            parent_id = hashlib.sha1((b"parent:" + raw)).hexdigest()[:24]
            all_parents.append(
                ParentRecord(parent_id, source.source_id, heading, page, page, text)
            )
            all_chunks.append(
                ChunkRecord(
                    chunk_id=chunk_id,
                    parent_id=parent_id,
                    source_id=source.source_id,
                    ordinal=1_000_000 + len(all_chunks),
                    page_start=page,
                    page_end=page,
                    heading_path=heading,
                    content_type=str(fact.get("content_type") or "reviewed_fact"),
                    language=source.language,
                    text=text,
                    title_lexical=lexicalize(source.title),
                    heading_lexical=lexicalize(heading),
                    body_lexical=lexicalize(text),
                    token_estimate=estimate_tokens(text),
                )
            )
        progress(f"Added {len(json.loads(reviewed_facts_path.read_text(encoding='utf-8')))} reviewed fact cards")

    if enable_dense and all_chunks:
        progress(f"Loading multilingual embedding model: {model_name}")
        embedder = FastEmbedder(model_name, model_root)
        passages = [
            f"{next(item.title for item in sources if item.source_id == chunk.source_id)}\n"
            f"{chunk.heading_path}\n{chunk.text}"
            for chunk in all_chunks
        ]
        progress(f"Embedding {len(passages)} chunks locally")
        vectors = embedder.passages(passages)
        progress(f"  -> {len(vectors)} vectors, {vectors[0].size if vectors else 0} dimensions")

    temp_db = output_db.with_suffix(output_db.suffix + ".building")
    if temp_db.exists():
        temp_db.unlink()
    writer = KnowledgeStoreWriter(temp_db)
    try:
        writer.add_sources(sources)
        writer.add_parents(all_parents)
        writer.add_chunks(all_chunks)
        writer.add_assets(all_assets)
        if vectors:
            writer.add_embeddings(all_chunks, vectors, model_name)
        writer.set_metadata(
            source_root=str(source_root),
            embedding_model=model_name if vectors else "",
            embedding_dimensions=int(vectors[0].size) if vectors else 0,
            dense_enabled=bool(vectors),
            source_count=len(sources),
            chunk_count=len(all_chunks),
            asset_count=len(all_assets),
            lexical_backend="sqlite_fts5_unicode61",
            lexical_query_default="balanced",
            lexical_synonym_expansion=True,
            fts_field_weights={"title": 2.0, "heading": 1.5, "body": 1.0},
        )
        writer.finalize_metadata()
    finally:
        writer.close()
    os.replace(temp_db, output_db)

    report = {
        "database": str(output_db),
        "source_count": len(sources),
        "parent_count": len(all_parents),
        "chunk_count": len(all_chunks),
        "asset_count": len(all_assets),
        "dense_enabled": bool(vectors),
        "embedding_model": model_name if vectors else None,
        "sources": source_stats,
        "catalog_audit": audit,
    }
    (report_root / "build_report.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    progress(f"Knowledge base ready: {output_db}")
    return report
