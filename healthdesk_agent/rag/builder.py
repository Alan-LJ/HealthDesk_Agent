"""End-to-end, reproducible corpus build pipeline."""

from __future__ import annotations

import json
import os
import hashlib
import re
import shutil
import sqlite3
import time
from collections import Counter
from dataclasses import asdict
from pathlib import Path
from typing import Callable

from .catalog import discover_sources
from .chunking import (
    DEFAULT_CHUNKING_CONFIG,
    finalize_document_chunks,
    structure_document,
    estimate_tokens,
    lexicalize,
)
from .embedding_alignment import (
    EmbeddingAlignmentError,
    TokenizerAlignedChunker,
    asset_embedding_heading,
)
from .embeddings import (
    RAG_DEFAULT_EMBEDDING_MODEL,
    RAG_E5_PROFILE,
    EmbeddingConfigurationError,
    EmbeddingInputTooLong,
    EmbeddingValidationError,
    FastEmbedder,
    build_embedding_fingerprint,
)
from .models import AssetEmbeddingSegment, AssetRecord, ChunkRecord, ParentRecord, ParsedPage
from .parsers import PARSER_CACHE_VERSION, _caption_from_text, parse_source
from .store import KnowledgeStoreWriter, validate_candidate_database
from .telemetry import BuildEmbeddingMetrics, PeakRssSampler, Timer
from .visual_embeddings import OpenAICompatibleMultimodalEmbedder


def _sha256_path(path: Path) -> str:
    if not path.is_file():
        return ""
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _safe_failure_details(exc: BaseException) -> dict[str, object]:
    if isinstance(exc, (EmbeddingConfigurationError, OSError)):
        stage = "model_preflight"
    elif isinstance(exc, (EmbeddingAlignmentError, EmbeddingInputTooLong)):
        stage = "token_alignment"
    elif isinstance(exc, EmbeddingValidationError):
        stage = "embedding_validation"
    elif isinstance(exc, (sqlite3.DatabaseError, ValueError)):
        stage = "candidate_validation"
    else:
        stage = "build"

    details: dict[str, object] = {
        "stage": stage,
        "exception_type": type(exc).__name__,
    }
    message = str(exc)
    code = re.match(r"([a-z][a-z0-9_]+)", message)
    if code:
        details["reason_code"] = code.group(1)
    for attribute in (
        "record_id",
        "source_id",
        "page_start",
        "page_end",
        "token_count",
        "max_tokens",
    ):
        value = getattr(exc, attribute, None)
        if value not in (None, ""):
            details[attribute] = value
    return details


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


def _build_knowledge_base_impl(
    source_root: str | Path = "knowledge_base_sources",
    output_db: str | Path = "data/rag/healthdesk_knowledge.db",
    *,
    model_name: str = RAG_DEFAULT_EMBEDDING_MODEL,
    enable_dense: bool = True,
    enable_ocr: bool = True,
    enable_visual_embeddings: bool | None = None,
    progress: Callable[[str], None] = print,
    reuse_processed: bool = True,
    local_files_only: bool = False,
    report_dir: str | Path | None = None,
    embedding_batch_size: int = 8,
    embedder_factory: Callable[..., FastEmbedder] = FastEmbedder,
    _sampler: PeakRssSampler | None = None,
) -> dict[str, object]:
    if enable_dense and model_name != RAG_E5_PROFILE.model_name:
        raise ValueError(
            f"Unsupported RAG embedding model: {model_name}; "
            f"expected {RAG_E5_PROFILE.model_name}"
        )
    build_timer = Timer()
    sampler = _sampler or PeakRssSampler().start()
    metrics = BuildEmbeddingMetrics(
        embedding_batch_size=max(1, int(embedding_batch_size))
    )
    source_root = Path(source_root).resolve()
    output_db = Path(output_db).resolve()
    rag_root = output_db.parent
    processed_root = rag_root / "processed"
    asset_root = rag_root / "assets"
    report_root = Path(report_dir).resolve() if report_dir else rag_root / "reports"
    model_root = rag_root / "models"
    for folder in (processed_root, asset_root, report_root, model_root):
        folder.mkdir(parents=True, exist_ok=True)

    embedder: FastEmbedder | None = None
    aligner: TokenizerAlignedChunker | None = None
    if enable_dense:
        cached = any(model_root.rglob("*multilingual-e5-large*"))
        if not cached:
            free_bytes = shutil.disk_usage(model_root).free
            required_bytes = 5 * 1024**3
            if free_bytes < required_bytes:
                sampler.stop()
                raise OSError(
                    f"embedding_model_disk_space_insufficient free={free_bytes} "
                    f"required={required_bytes}"
                )
        progress(f"Loading multilingual embedding model: {model_name}")
        model_started = time.perf_counter()
        try:
            embedder = embedder_factory(
                RAG_E5_PROFILE,
                model_root,
                local_files_only=local_files_only,
            )
        except Exception:
            sampler.stop()
            raise
        metrics.model_load_seconds = time.perf_counter() - model_started
        aligner = TokenizerAlignedChunker(embedder, DEFAULT_CHUNKING_CONFIG)

    sources, audit = discover_sources(source_root)
    sources_by_id = {source.source_id: source for source in sources}
    progress(f"Discovered {len(sources)} indexable sources")
    all_parents: list[ParentRecord] = []
    all_chunks: list[ChunkRecord] = []
    all_assets: list[AssetRecord] = []
    all_asset_segments: list[AssetEmbeddingSegment] = []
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
        drafts = structure_document(source, pages, config=DEFAULT_CHUNKING_CONFIG)
        original_chunk_count = len(drafts)
        over_limit_count = 0
        resplit_count = 0
        if aligner is not None:
            alignment = aligner.align_document(source, drafts)
            drafts = alignment.drafts
            over_limit_count = alignment.over_limit_count
            resplit_count = alignment.resplit_count
            metrics.original_chunk_count += alignment.original_count
            metrics.final_chunk_count += len(alignment.drafts)
            metrics.over_limit_input_count += alignment.over_limit_count
            metrics.resplit_chunk_count += alignment.resplit_count
        parents, chunks = finalize_document_chunks(
            source,
            drafts,
            config=DEFAULT_CHUNKING_CONFIG,
        )
        all_parents.extend(parents)
        all_chunks.extend(chunks)
        all_assets.extend(assets)
        if aligner is not None:
            for asset in assets:
                all_asset_segments.extend(aligner.segment_asset_text(source, asset))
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
                "original_chunks": original_chunk_count,
                "chunks": len(chunks),
                "over_limit_chunks": over_limit_count,
                "resplit_chunks": resplit_count,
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
        reviewed_facts = json.loads(reviewed_facts_path.read_text(encoding="utf-8"))
        for fact in reviewed_facts:
            source = sources_by_id.get(str(fact.get("source_id")))
            if source is None:
                progress(f"Skipping reviewed fact with unknown source: {fact.get('fact_id')}")
                continue
            text = str(fact["text"]).strip()
            heading = str(fact.get("heading_path") or "审校事实卡")
            page = int(fact["page"]) if fact.get("page") is not None else None
            if aligner is not None:
                alignment = aligner.align_reviewed_fact(
                    source,
                    str(fact["fact_id"]),
                    heading,
                    text,
                    page,
                )
                parents, chunks = finalize_document_chunks(
                    source,
                    alignment.drafts,
                    config=DEFAULT_CHUNKING_CONFIG,
                )
                metrics.original_chunk_count += alignment.original_count
                metrics.final_chunk_count += len(alignment.drafts)
                metrics.over_limit_input_count += alignment.over_limit_count
                metrics.resplit_chunk_count += alignment.resplit_count
                all_parents.extend(parents)
                all_chunks.extend(chunks)
            else:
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
        progress(f"Added {len(reviewed_facts)} reviewed fact cards")

    chunk_inputs = []
    asset_inputs = []
    if embedder is not None and (all_chunks or all_asset_segments):
        if all_chunks:
            chunk_inputs = [
                embedder.prepare_passage(
                    record_id=chunk.chunk_id,
                    title=sources_by_id[chunk.source_id].title,
                    heading=chunk.heading_path,
                    body=chunk.text,
                    input_kind=(
                        "reviewed_fact"
                        if chunk.content_type == "reviewed_fact"
                        else "chunk"
                    ),
                    source_id=chunk.source_id,
                    page_start=chunk.page_start,
                    page_end=chunk.page_end,
                )
                for chunk in all_chunks
            ]
            progress(f"Embedding {len(chunk_inputs)} chunks locally")
            batch = embedder.embed_prepared(
                chunk_inputs,
                batch_size=metrics.embedding_batch_size,
            )
            vectors = batch.vectors
            metrics.embedding_seconds += batch.elapsed_seconds
            metrics.final_truncation_count += batch.truncation_count
            progress(
                f"  -> {len(vectors)} vectors, "
                f"{vectors[0].size if vectors else 0} dimensions"
            )
        if all_asset_segments:
            assets_by_id = {asset.asset_id: asset for asset in all_assets}
            asset_inputs = [
                embedder.prepare_passage(
                    record_id=segment.segment_id,
                    title=sources_by_id[segment.source_id].title,
                    heading=asset_embedding_heading(assets_by_id[segment.asset_id]),
                    body=segment.text,
                    input_kind="asset_segment",
                    source_id=segment.source_id,
                    page_start=segment.page_number,
                    page_end=segment.page_number,
                )
                for segment in all_asset_segments
            ]
            progress(
                f"Embedding {len(asset_inputs)} visual asset description segments locally"
            )
            batch = embedder.embed_prepared(
                asset_inputs,
                batch_size=metrics.embedding_batch_size,
            )
            asset_vectors = batch.vectors
            metrics.embedding_seconds += batch.elapsed_seconds
            metrics.final_truncation_count += batch.truncation_count
            progress(f"  -> {len(asset_vectors)} visual description segment vectors")

    all_token_counts = [
        *[item.token_count for item in chunk_inputs],
        *[item.token_count for item in asset_inputs],
    ]
    metrics.set_token_counts(all_token_counts)
    metrics.vector_bytes = sum(
        int(vector.nbytes) for vector in [*vectors, *asset_vectors]
    )
    if metrics.embedding_seconds > 0:
        metrics.encoded_inputs_per_second = (
            len(all_token_counts) / metrics.embedding_seconds
        )
    if not enable_dense:
        metrics.original_chunk_count = len(all_chunks)
        metrics.final_chunk_count = len(all_chunks)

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
            writer.add_embeddings(
                all_chunks,
                vectors,
                model_name,
                [item.token_count for item in chunk_inputs],
            )
        if asset_vectors:
            writer.add_asset_embedding_segments(
                all_asset_segments,
                asset_vectors,
                model_name,
            )
        if image_vectors:
            writer.add_asset_embeddings(
                all_assets,
                image_vectors,
                visual_embedding_model,
                embedding_type="image",
            )
        capabilities = embedder.capabilities if embedder is not None and vectors else None
        embedding_fingerprint = (
            build_embedding_fingerprint(
                RAG_E5_PROFILE,
                capabilities,
                DEFAULT_CHUNKING_CONFIG,
            )
            if capabilities is not None
            else ""
        )
        writer.set_metadata(
            source_root=str(source_root),
            embedding_model=model_name if vectors else "",
            embedding_dimensions=int(vectors[0].size) if vectors else 0,
            embedding_profile_id=RAG_E5_PROFILE.profile_id if vectors else "",
            embedding_max_tokens=(capabilities.tokenizer_max_tokens if capabilities else 0),
            embedding_query_prefix=RAG_E5_PROFILE.query_prefix if vectors else "",
            embedding_passage_prefix=RAG_E5_PROFILE.passage_prefix if vectors else "",
            embedding_pooling=RAG_E5_PROFILE.pooling if vectors else "",
            embedding_similarity=RAG_E5_PROFILE.similarity if vectors else "",
            embedding_capabilities=asdict(capabilities) if capabilities else {},
            embedding_fingerprint=embedding_fingerprint,
            chunking_config=asdict(DEFAULT_CHUNKING_CONFIG),
            dense_enabled=bool(vectors),
            source_count=len(sources),
            chunk_count=len(all_chunks),
            asset_count=len(all_assets),
            asset_vector_count=len(all_asset_segments),
            asset_segment_vector_count=len(asset_vectors),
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

    try:
        candidate_validation = validate_candidate_database(
            temp_db,
            expected_model=model_name,
            expected_dimensions=(embedder.embedding_size if embedder is not None else 0),
            max_tokens=(embedder.max_tokens if embedder is not None else 0),
            expected_chunk_vectors=len(vectors),
            expected_asset_segment_vectors=len(asset_vectors),
        )
        activation_mode = _activate_database(temp_db, output_db)
    finally:
        metrics.peak_rss_bytes = sampler.stop()

    metrics.database_bytes = output_db.stat().st_size
    metrics.total_build_seconds = build_timer.elapsed

    report = {
        "database": str(output_db),
        "source_count": len(sources),
        "parent_count": len(all_parents),
        "chunk_count": len(all_chunks),
        "asset_count": len(all_assets),
        "asset_vector_count": len(asset_vectors),
        "asset_segment_count": len(all_asset_segments),
        "visual_image_vector_count": len(image_vectors),
        "visual_embedding_model": visual_embedding_model or None,
        "activation_mode": activation_mode,
        "dense_enabled": bool(vectors),
        "embedding_model": model_name if vectors else None,
        "embedding_dimensions": int(vectors[0].size) if vectors else 0,
        "embedding_profile_id": RAG_E5_PROFILE.profile_id if vectors else None,
        "embedding_fingerprint": embedding_fingerprint or None,
        "embedding_capabilities": asdict(capabilities) if capabilities else None,
        "chunking_config": asdict(DEFAULT_CHUNKING_CONFIG),
        "candidate_validation": candidate_validation,
        "embedding_metrics": metrics.to_dict(),
        "sources": source_stats,
        "catalog_audit": audit,
    }
    (report_root / "build_report.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    progress(f"Knowledge base ready: {output_db}")
    return report


def build_knowledge_base(
    source_root: str | Path = "knowledge_base_sources",
    output_db: str | Path = "data/rag/healthdesk_knowledge.db",
    *,
    model_name: str = RAG_DEFAULT_EMBEDDING_MODEL,
    enable_dense: bool = True,
    enable_ocr: bool = True,
    enable_visual_embeddings: bool | None = None,
    progress: Callable[[str], None] = print,
    reuse_processed: bool = True,
    local_files_only: bool = False,
    report_dir: str | Path | None = None,
    embedding_batch_size: int = 8,
    embedder_factory: Callable[..., FastEmbedder] = FastEmbedder,
) -> dict[str, object]:
    sampler = PeakRssSampler().start()
    output_path = Path(output_db).resolve()
    active_sha256_before = _sha256_path(output_path)
    report_root = (
        Path(report_dir).resolve()
        if report_dir
        else output_path.parent / "reports"
    )
    try:
        return _build_knowledge_base_impl(
            source_root,
            output_db,
            model_name=model_name,
            enable_dense=enable_dense,
            enable_ocr=enable_ocr,
            enable_visual_embeddings=enable_visual_embeddings,
            progress=progress,
            reuse_processed=reuse_processed,
            local_files_only=local_files_only,
            report_dir=report_dir,
            embedding_batch_size=embedding_batch_size,
            embedder_factory=embedder_factory,
            _sampler=sampler,
        )
    except BaseException as exc:
        peak_rss_bytes = sampler.stop()
        active_sha256_after = _sha256_path(output_path)
        failure = {
            "status": "failed",
            "database": str(output_path),
            "active_sha256_before": active_sha256_before or None,
            "active_sha256_after": active_sha256_after or None,
            "active_database_preserved": (
                active_sha256_before == active_sha256_after
                if active_sha256_before
                else not output_path.exists()
            ),
            "peak_rss_bytes": peak_rss_bytes,
            "failure": _safe_failure_details(exc),
        }
        try:
            report_root.mkdir(parents=True, exist_ok=True)
            (report_root / "build_failure_report.json").write_text(
                json.dumps(failure, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
        finally:
            candidate = output_path.with_suffix(output_path.suffix + ".building")
            try:
                candidate.unlink(missing_ok=True)
            except PermissionError:
                pass
        raise
    finally:
        sampler.stop()
