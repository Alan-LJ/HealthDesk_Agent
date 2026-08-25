"""End-to-end, reproducible corpus build pipeline."""

from __future__ import annotations

import json
import os
import hashlib
import re
import sqlite3
from collections import Counter
from dataclasses import asdict
from pathlib import Path
from typing import Callable

from .catalog import discover_sources
from .chunking import chunk_document, estimate_tokens, lexicalize
from .embeddings import DEFAULT_EMBEDDING_MODEL, FastEmbedder
from .models import AssetRecord, ChunkRecord, ParentRecord, ParsedPage
from .parsers import PARSER_CACHE_VERSION, _caption_from_text, parse_source
from .store import KnowledgeStoreWriter
from .visual_embeddings import OpenAICompatibleMultimodalEmbedder


def _activate_database(temp_db: Path, output_db: Path) -> str:
    """Activate a completed build, including when Windows readers hold the file.

    ``os.replace`` remains the preferred atomic path.  Windows refuses it while
    another HealthDesk process has SQLite open, so the fallback uses SQLite's
    online backup transaction instead of asking the service to release readers.
    """

    try:
        os.replace(temp_db, output_db)
        return "atomic_replace"
    except PermissionError:
        source_connection = sqlite3.connect(temp_db)
        target_connection = sqlite3.connect(output_db, timeout=60.0)
        try:
            source_connection.backup(target_connection)
        finally:
            target_connection.close()
            source_connection.close()
        del target_connection, source_connection
        try:
            temp_db.unlink()
        except PermissionError:
            # The writer object can keep a closed Windows handle alive until the
            # build function returns.  The next build removes this stale file.
            pass
        return "sqlite_online_backup"


def build_knowledge_base(
    source_root: str | Path = "knowledge_base_sources",
    output_db: str | Path = "data/rag/healthdesk_knowledge.db",
    *,
    model_name: str = DEFAULT_EMBEDDING_MODEL,
    enable_dense: bool = True,
    enable_ocr: bool = True,
    enable_visual_embeddings: bool | None = None,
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
        asset_cache_path = processed_root / f"{source.source_id}.assets.json"
        cache_version = ""
        cached_extraction_method = ""
        if reuse_processed and processed_path.exists():
            first_line = next(
                (line for line in processed_path.read_text(encoding="utf-8").splitlines() if line),
                "",
            )
            if first_line:
                try:
                    first_record = json.loads(first_line)
                    cache_version = str(first_record.get("cache_version") or "")
                    cached_extraction_method = str(
                        first_record.get("extraction_method") or ""
                    )
                except (json.JSONDecodeError, AttributeError):
                    cache_version = ""
                    cached_extraction_method = ""
        compatible_cache = cache_version == PARSER_CACHE_VERSION or (
            source.force_ocr and cached_extraction_method == "rapidocr"
        )
        cache_reused = bool(
            reuse_processed
            and processed_path.exists()
            and processed_path.stat().st_mtime >= source.path.stat().st_mtime
            and compatible_cache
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
                        layout_type=str(value.get("layout_type") or "unknown"),
                        reading_order_confidence=value.get("reading_order_confidence"),
                        warnings=list(value.get("warnings", [])),
                    )
                )
            assets = []
            page_text = {page.page_number: page.text for page in pages}
            if asset_cache_path.exists():
                assets = [
                    AssetRecord(**value)
                    for value in json.loads(asset_cache_path.read_text(encoding="utf-8"))
                ]
            else:
                folder = asset_root / source.source_id
                pattern = re.compile(r"page-(\d+)-(table|figure|figure-page)(?:-(\d+))?\.jpg$")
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
                            caption=_caption_from_text(page_text.get(page_number, "")),
                            adjacent_text=page_text.get(page_number, "")[:4000],
                        )
                    )
            progress(f"  reused {len(pages)} processed pages")
        else:
            source_asset_folder = asset_root / source.source_id
            if source_asset_folder.exists():
                for stale_asset in source_asset_folder.glob("page-*.jpg"):
                    stale_asset.unlink()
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
                                "cache_version": PARSER_CACHE_VERSION,
                                "page": page.page_number,
                                "extraction_method": page.extraction_method,
                                "ocr_confidence": page.ocr_confidence,
                                "tables": page.table_count,
                                "images": page.image_count,
                                "graphics": page.graphics_count,
                                "layout_type": page.layout_type,
                                "reading_order_confidence": page.reading_order_confidence,
                                "warnings": page.warnings,
                                "text": page.text,
                            },
                            ensure_ascii=False,
                        )
                        + "\n"
                    )
            asset_cache_path.write_text(
                json.dumps(
                    [asdict(asset) for asset in assets],
                    ensure_ascii=False,
                    indent=2,
                )
                + "\n",
                encoding="utf-8",
            )
        methods = Counter(page.extraction_method for page in pages)
        layouts = Counter(page.layout_type for page in pages)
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
                "layout_types": dict(layouts),
            }
        )
        progress(f"  -> {len(chunks)} child chunks, {len(assets)} visual assets")

    vectors = []
    asset_vectors = []
    image_vectors = []
    visual_embedding_model = ""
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

    if enable_dense and (all_chunks or all_assets):
        progress(f"Loading multilingual embedding model: {model_name}")
        embedder = FastEmbedder(model_name, model_root)
        source_titles = {item.source_id: item.title for item in sources}
        if all_chunks:
            passages = [
                f"{source_titles.get(chunk.source_id, '')}\n"
                f"{chunk.heading_path}\n{chunk.text}"
                for chunk in all_chunks
            ]
            progress(f"Embedding {len(passages)} chunks locally")
            vectors = embedder.passages(passages)
            progress(
                f"  -> {len(vectors)} vectors, "
                f"{vectors[0].size if vectors else 0} dimensions"
            )
        if all_assets:
            asset_passages = [
                "\n".join(
                    value
                    for value in (
                        source_titles.get(asset.source_id, ""),
                        asset.caption,
                        asset.visual_description,
                        asset.ocr_text,
                        asset.adjacent_text,
                    )
                    if value
                )
                for asset in all_assets
            ]
            progress(f"Embedding {len(asset_passages)} visual asset descriptions locally")
            asset_vectors = embedder.passages(asset_passages)
            progress(f"  -> {len(asset_vectors)} visual description vectors")

    if enable_visual_embeddings is None:
        enable_visual_embeddings = os.getenv(
            "HDA_VISUAL_EMBEDDING_REMOTE_ENABLED", "0"
        ).strip().lower() in {"1", "true", "yes", "on"}
    if enable_visual_embeddings and all_assets:
        visual_embedder = OpenAICompatibleMultimodalEmbedder()
        if visual_embedder.available:
            progress(
                "Remote visual embedding is enabled; uploading extracted document "
                "assets only (camera frames are not in scope)"
            )
            try:
                image_vectors = visual_embedder.images(
                    [Path(asset.relative_path) for asset in all_assets]
                )
                visual_embedding_model = visual_embedder.model_name
                progress(f"  -> {len(image_vectors)} image vectors")
            except Exception as exc:
                progress(f"  visual image embedding unavailable; continuing locally: {exc}")
                image_vectors = []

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
        if asset_vectors:
            writer.add_asset_embeddings(
                all_assets,
                asset_vectors,
                model_name,
                embedding_type="description",
            )
        if image_vectors:
            writer.add_asset_embeddings(
                all_assets,
                image_vectors,
                visual_embedding_model,
                embedding_type="image",
            )
        writer.set_metadata(
            source_root=str(source_root),
            embedding_model=model_name if vectors else "",
            embedding_dimensions=int(vectors[0].size) if vectors else 0,
            dense_enabled=bool(vectors),
            source_count=len(sources),
            chunk_count=len(all_chunks),
            asset_count=len(all_assets),
            asset_vector_count=len(asset_vectors),
            visual_description_embedding_model=model_name if asset_vectors else "",
            visual_embedding_model=visual_embedding_model,
            visual_image_vector_count=len(image_vectors),
            lexical_backend="sqlite_fts5_unicode61",
            lexical_query_default="balanced",
            lexical_synonym_expansion=True,
            parser_cache_version=PARSER_CACHE_VERSION,
            fts_field_weights={"title": 2.0, "heading": 1.5, "body": 1.0},
        )
        writer.finalize_metadata()
    finally:
        writer.close()
    activation_mode = _activate_database(temp_db, output_db)

    report = {
        "database": str(output_db),
        "source_count": len(sources),
        "parent_count": len(all_parents),
        "chunk_count": len(all_chunks),
        "asset_count": len(all_assets),
        "asset_vector_count": len(asset_vectors),
        "visual_image_vector_count": len(image_vectors),
        "visual_embedding_model": visual_embedding_model or None,
        "activation_mode": activation_mode,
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
