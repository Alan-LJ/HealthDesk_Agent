"""SQLite schema and write helpers for the local knowledge base."""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterable

import numpy as np

from .chunking import lexicalize
from .models import (
    AssetEmbeddingSegment,
    AssetRecord,
    ChunkRecord,
    ParentRecord,
    SourceRecord,
)


SCHEMA = """
PRAGMA journal_mode=WAL;
PRAGMA foreign_keys=ON;

CREATE TABLE IF NOT EXISTS build_metadata (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS sources (
    source_id TEXT PRIMARY KEY,
    relative_path TEXT NOT NULL,
    sha256 TEXT NOT NULL,
    title TEXT NOT NULL,
    authority TEXT NOT NULL,
    domain TEXT NOT NULL,
    language TEXT NOT NULL,
    version TEXT NOT NULL,
    source_url TEXT NOT NULL,
    status TEXT NOT NULL,
    evidence_tier INTEGER NOT NULL,
    audience TEXT NOT NULL,
    rights_note TEXT NOT NULL,
    notes TEXT NOT NULL,
    indexed INTEGER NOT NULL DEFAULT 1
);

CREATE TABLE IF NOT EXISTS parents (
    parent_id TEXT PRIMARY KEY,
    source_id TEXT NOT NULL REFERENCES sources(source_id),
    heading_path TEXT NOT NULL,
    page_start INTEGER,
    page_end INTEGER,
    text TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS chunks (
    chunk_id TEXT PRIMARY KEY,
    parent_id TEXT NOT NULL REFERENCES parents(parent_id),
    source_id TEXT NOT NULL REFERENCES sources(source_id),
    ordinal INTEGER NOT NULL,
    page_start INTEGER,
    page_end INTEGER,
    heading_path TEXT NOT NULL,
    content_type TEXT NOT NULL,
    language TEXT NOT NULL,
    text TEXT NOT NULL,
    title_lexical TEXT NOT NULL,
    heading_lexical TEXT NOT NULL,
    body_lexical TEXT NOT NULL,
    token_estimate INTEGER NOT NULL
);

CREATE VIRTUAL TABLE IF NOT EXISTS chunk_fts USING fts5(
    chunk_id UNINDEXED,
    title,
    heading,
    body,
    tokenize='unicode61 remove_diacritics 2'
);

CREATE TABLE IF NOT EXISTS embeddings (
    chunk_id TEXT PRIMARY KEY REFERENCES chunks(chunk_id),
    model TEXT NOT NULL,
    dimensions INTEGER NOT NULL,
    token_count INTEGER NOT NULL,
    vector BLOB NOT NULL
);

CREATE TABLE IF NOT EXISTS assets (
    asset_id TEXT PRIMARY KEY,
    source_id TEXT NOT NULL REFERENCES sources(source_id),
    page_number INTEGER,
    kind TEXT NOT NULL,
    relative_path TEXT NOT NULL,
    caption TEXT NOT NULL,
    bbox_json TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS asset_analysis (
    asset_id TEXT PRIMARY KEY REFERENCES assets(asset_id) ON DELETE CASCADE,
    visual_description TEXT NOT NULL DEFAULT '',
    ocr_text TEXT NOT NULL DEFAULT '',
    chart_json TEXT NOT NULL DEFAULT '',
    adjacent_text TEXT NOT NULL DEFAULT '',
    processing_status TEXT NOT NULL DEFAULT 'metadata_only',
    analysis_model TEXT NOT NULL DEFAULT '',
    confidence REAL NOT NULL DEFAULT 0.0,
    updated_at TEXT NOT NULL
);

CREATE VIRTUAL TABLE IF NOT EXISTS asset_fts USING fts5(
    asset_id UNINDEXED,
    caption,
    description,
    ocr,
    adjacent_text,
    tokenize='unicode61 remove_diacritics 2'
);

CREATE TABLE IF NOT EXISTS asset_embeddings (
    asset_id TEXT NOT NULL REFERENCES assets(asset_id) ON DELETE CASCADE,
    embedding_type TEXT NOT NULL,
    model TEXT NOT NULL,
    dimensions INTEGER NOT NULL,
    vector BLOB NOT NULL,
    PRIMARY KEY(asset_id, embedding_type, model)
);

CREATE TABLE IF NOT EXISTS asset_embedding_segments (
    segment_id TEXT PRIMARY KEY,
    asset_id TEXT NOT NULL REFERENCES assets(asset_id) ON DELETE CASCADE,
    ordinal INTEGER NOT NULL,
    model TEXT NOT NULL,
    dimensions INTEGER NOT NULL,
    token_count INTEGER NOT NULL,
    vector BLOB NOT NULL,
    UNIQUE(asset_id, ordinal, model)
);

CREATE TABLE IF NOT EXISTS chart_calibrations (
    asset_id TEXT NOT NULL REFERENCES assets(asset_id) ON DELETE CASCADE,
    request_hash TEXT NOT NULL,
    method TEXT NOT NULL,
    status TEXT NOT NULL,
    confidence REAL NOT NULL DEFAULT 0.0,
    result_json TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    PRIMARY KEY(asset_id, request_hash)
);

CREATE INDEX IF NOT EXISTS idx_sources_domain ON sources(domain, audience);
CREATE INDEX IF NOT EXISTS idx_chunks_source ON chunks(source_id, ordinal);
CREATE INDEX IF NOT EXISTS idx_chunks_parent ON chunks(parent_id);
CREATE INDEX IF NOT EXISTS idx_assets_source_page ON assets(source_id, page_number);
CREATE INDEX IF NOT EXISTS idx_asset_embeddings_type ON asset_embeddings(embedding_type, model);
CREATE INDEX IF NOT EXISTS idx_asset_embedding_segments_asset
    ON asset_embedding_segments(asset_id, model, ordinal);
CREATE INDEX IF NOT EXISTS idx_chart_calibrations_status ON chart_calibrations(status);
"""


class KnowledgeStoreWriter:
    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.connection = sqlite3.connect(self.path)
        self.connection.executescript(SCHEMA)

    def close(self) -> None:
        self.connection.commit()
        self.connection.close()

    def set_metadata(self, **values: object) -> None:
        rows = [(key, json.dumps(value, ensure_ascii=False)) for key, value in values.items()]
        self.connection.executemany(
            "INSERT OR REPLACE INTO build_metadata(key, value) VALUES (?, ?)", rows
        )

    def add_sources(self, sources: Iterable[SourceRecord]) -> None:
        self.connection.executemany(
            """
            INSERT INTO sources VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            [
                (
                    item.source_id,
                    item.relative_path,
                    item.sha256,
                    item.title,
                    item.authority,
                    item.domain,
                    item.language,
                    item.version,
                    item.source_url,
                    item.status,
                    item.evidence_tier,
                    item.audience,
                    item.rights_note,
                    item.notes,
                    int(item.indexed),
                )
                for item in sources
            ],
        )

    def add_parents(self, parents: Iterable[ParentRecord]) -> None:
        self.connection.executemany(
            "INSERT INTO parents VALUES (?, ?, ?, ?, ?, ?)",
            [
                (
                    item.parent_id,
                    item.source_id,
                    item.heading_path,
                    item.page_start,
                    item.page_end,
                    item.text,
                )
                for item in parents
            ],
        )

    def add_chunks(self, chunks: Iterable[ChunkRecord]) -> None:
        values = list(chunks)
        self.connection.executemany(
            """
            INSERT INTO chunks(
                chunk_id, parent_id, source_id, ordinal, page_start, page_end,
                heading_path, content_type, language, text,
                title_lexical, heading_lexical, body_lexical, token_estimate
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            [
                (
                    item.chunk_id,
                    item.parent_id,
                    item.source_id,
                    item.ordinal,
                    item.page_start,
                    item.page_end,
                    item.heading_path,
                    item.content_type,
                    item.language,
                    item.text,
                    item.title_lexical,
                    item.heading_lexical,
                    item.body_lexical,
                    item.token_estimate,
                )
                for item in values
            ],
        )
        self.connection.executemany(
            "INSERT INTO chunk_fts(chunk_id, title, heading, body) VALUES (?, ?, ?, ?)",
            [
                (
                    item.chunk_id,
                    item.title_lexical,
                    item.heading_lexical,
                    item.body_lexical,
                )
                for item in values
            ],
        )

    def add_assets(self, assets: Iterable[AssetRecord]) -> None:
        values = list(assets)
        self.connection.executemany(
            """INSERT INTO assets(
                   asset_id, source_id, page_number, kind, relative_path, caption, bbox_json
               ) VALUES (?, ?, ?, ?, ?, ?, ?)""",
            [
                (
                    item.asset_id,
                    item.source_id,
                    item.page_number,
                    item.kind,
                    item.relative_path,
                    item.caption,
                    item.bbox_json,
                )
                for item in values
            ],
        )
        now = datetime.now(timezone.utc).isoformat()
        self.connection.executemany(
            """INSERT INTO asset_analysis(
                   asset_id, visual_description, ocr_text, chart_json, adjacent_text,
                   processing_status, analysis_model, confidence, updated_at
               ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            [
                (
                    item.asset_id,
                    item.visual_description,
                    item.ocr_text,
                    item.chart_json,
                    item.adjacent_text,
                    item.processing_status,
                    item.analysis_model,
                    max(0.0, min(float(item.confidence), 1.0)),
                    now,
                )
                for item in values
            ],
        )
        self.connection.executemany(
            """INSERT INTO asset_fts(asset_id, caption, description, ocr, adjacent_text)
               VALUES (?, ?, ?, ?, ?)""",
            [
                (
                    item.asset_id,
                    lexicalize(item.caption),
                    lexicalize(item.visual_description),
                    lexicalize(item.ocr_text),
                    lexicalize(item.adjacent_text),
                )
                for item in values
            ],
        )

    def add_embeddings(
        self,
        chunks: list[ChunkRecord],
        vectors: list[np.ndarray],
        model_name: str,
        token_counts: list[int] | None = None,
    ) -> None:
        if len(chunks) != len(vectors):
            raise ValueError("Chunk/vector count mismatch")
        counts = token_counts or [max(1, int(chunk.token_estimate)) for chunk in chunks]
        if len(chunks) != len(counts):
            raise ValueError("Chunk/token count mismatch")
        dimensions = {int(np.asarray(vector).size) for vector in vectors}
        if len(dimensions) > 1:
            raise ValueError("Embedding dimensions are inconsistent")
        if any(not np.all(np.isfinite(np.asarray(vector))) for vector in vectors):
            raise ValueError("Embedding vectors must be finite")
        self.connection.executemany(
            "INSERT INTO embeddings VALUES (?, ?, ?, ?, ?)",
            [
                (
                    chunk.chunk_id,
                    model_name,
                    int(vector.size),
                    int(token_count),
                    np.asarray(vector, dtype=np.float32).tobytes(),
                )
                for chunk, vector, token_count in zip(
                    chunks,
                    vectors,
                    counts,
                    strict=True,
                )
            ],
        )

    def add_asset_embedding_segments(
        self,
        segments: list[AssetEmbeddingSegment],
        vectors: list[np.ndarray],
        model_name: str,
    ) -> None:
        if len(segments) != len(vectors):
            raise ValueError("Asset segment/vector count mismatch")
        dimensions = {int(np.asarray(vector).size) for vector in vectors}
        if len(dimensions) > 1:
            raise ValueError("Asset segment dimensions are inconsistent")
        if any(not np.all(np.isfinite(np.asarray(vector))) for vector in vectors):
            raise ValueError("Asset segment vectors must be finite")
        self.connection.executemany(
            """INSERT INTO asset_embedding_segments(
                   segment_id, asset_id, ordinal, model, dimensions,
                   token_count, vector
               ) VALUES (?, ?, ?, ?, ?, ?, ?)""",
            [
                (
                    segment.segment_id,
                    segment.asset_id,
                    segment.ordinal,
                    model_name,
                    int(vector.size),
                    int(segment.token_count),
                    np.asarray(vector, dtype=np.float32).tobytes(),
                )
                for segment, vector in zip(segments, vectors, strict=True)
            ],
        )

    def add_asset_embeddings(
        self,
        assets: list[AssetRecord],
        vectors: list[np.ndarray],
        model_name: str,
        *,
        embedding_type: str = "description",
    ) -> None:
        if len(assets) != len(vectors):
            raise ValueError("Asset/vector count mismatch")
        self.connection.executemany(
            """INSERT INTO asset_embeddings(
                   asset_id, embedding_type, model, dimensions, vector
               ) VALUES (?, ?, ?, ?, ?)""",
            [
                (
                    asset.asset_id,
                    embedding_type,
                    model_name,
                    int(vector.size),
                    np.asarray(vector, dtype=np.float32).tobytes(),
                )
                for asset, vector in zip(assets, vectors, strict=True)
            ],
        )

    def finalize_metadata(self) -> None:
        self.set_metadata(built_at=datetime.now(timezone.utc).isoformat(), schema_version="3.3")


def validate_candidate_database(
    path: str | Path,
    *,
    expected_model: str,
    expected_dimensions: int,
    max_tokens: int,
    expected_chunk_vectors: int,
    expected_asset_segment_vectors: int,
) -> dict[str, int | str]:
    connection = sqlite3.connect(Path(path))
    try:
        integrity = str(connection.execute("PRAGMA integrity_check").fetchone()[0])
        if integrity.lower() != "ok":
            raise ValueError(f"SQLite integrity check failed: {integrity}")
        chunk_rows = connection.execute(
            "SELECT model, dimensions, token_count, vector FROM embeddings"
        ).fetchall()
        asset_rows = connection.execute(
            """SELECT model, dimensions, token_count, vector
               FROM asset_embedding_segments"""
        ).fetchall()
        if len(chunk_rows) != expected_chunk_vectors:
            raise ValueError("Candidate chunk vector count mismatch")
        if len(asset_rows) != expected_asset_segment_vectors:
            raise ValueError("Candidate asset segment vector count mismatch")
        for model, dimensions, token_count, blob in [*chunk_rows, *asset_rows]:
            if str(model) != expected_model:
                raise ValueError("Candidate embedding model mismatch")
            if int(dimensions) != expected_dimensions:
                raise ValueError("Candidate embedding dimension mismatch")
            if int(token_count) <= 0 or int(token_count) > max_tokens:
                raise ValueError("Candidate embedding token count out of range")
            if len(blob) != int(dimensions) * np.dtype(np.float32).itemsize:
                raise ValueError("Candidate embedding vector byte length is invalid")
            vector = np.frombuffer(blob, dtype=np.float32, count=int(dimensions))
            if vector.size != expected_dimensions or not np.all(np.isfinite(vector)):
                raise ValueError("Candidate embedding vector is invalid")
        return {
            "integrity": integrity,
            "chunk_vectors": len(chunk_rows),
            "asset_segment_vectors": len(asset_rows),
        }
    finally:
        connection.close()
