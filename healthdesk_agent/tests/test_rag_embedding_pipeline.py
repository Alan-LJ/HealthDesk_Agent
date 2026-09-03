from __future__ import annotations

import hashlib
import json
import sqlite3
import time
from dataclasses import asdict, replace
from pathlib import Path

import numpy as np
import pytest
from fastapi.testclient import TestClient

from healthdesk_agent.api import create_app
from healthdesk_agent.rag.builder import build_knowledge_base
from healthdesk_agent.rag.chunking import DEFAULT_CHUNKING_CONFIG, chunk_document
from healthdesk_agent.rag.embeddings import (
    MEMORY_DEFAULT_EMBEDDING_MODEL,
    RAG_E5_PROFILE,
    EmbeddingBatchResult,
    EmbeddingCapabilities,
    EmbeddingInputTooLong,
    EmbeddingValidationError,
    PreparedEmbeddingInput,
    build_embedding_fingerprint,
    check_dense_compatibility,
)
from healthdesk_agent.rag.models import (
    AssetEmbeddingSegment,
    AssetRecord,
    ParsedPage,
    SourceRecord,
)
from healthdesk_agent.rag.retriever import HybridRetriever
from healthdesk_agent.rag.store import KnowledgeStoreWriter


FAKE_CAPABILITIES = EmbeddingCapabilities(
    model_name=RAG_E5_PROFILE.model_name,
    artifact_revision="fake-revision-v1",
    artifact_fingerprint="a" * 64,
    dimensions=1024,
    tokenizer_name=RAG_E5_PROFILE.model_name,
    tokenizer_sha256="b" * 64,
    tokenizer_max_tokens=512,
    query_prefix="query: ",
    passage_prefix="passage: ",
    pooling="mean",
    similarity="cosine",
    fastembed_version="test",
    onnxruntime_version="test",
)


class _PipelineEmbedder:
    def __init__(self, *, fail_batches: bool = False) -> None:
        self.profile = RAG_E5_PROFILE
        self.capabilities = FAKE_CAPABILITIES
        self.embedding_size = 1024
        self.max_tokens = 512
        self.fail_batches = fail_batches

    @staticmethod
    def format_passage(*, title: str, heading: str, body: str) -> str:
        content = "\n".join(value.strip() for value in (title, heading, body) if value.strip())
        return f"passage: {content}"

    @staticmethod
    def format_query(query: str) -> str:
        return f"query: {query.strip()}"

    def passage_token_count(self, *, title: str, heading: str, body: str) -> int:
        return len(self.format_passage(title=title, heading=heading, body=body)) + 2

    def query_token_count(self, query: str) -> int:
        return len(self.format_query(query)) + 2

    def prepare_passage(
        self,
        *,
        record_id: str,
        title: str,
        heading: str,
        body: str,
        input_kind: str,
        source_id: str = "",
        page_start: int | None = None,
        page_end: int | None = None,
    ) -> PreparedEmbeddingInput:
        text = self.format_passage(title=title, heading=heading, body=body)
        count = len(text) + 2
        if count > self.max_tokens:
            raise EmbeddingInputTooLong(
                record_id=record_id,
                token_count=count,
                max_tokens=self.max_tokens,
                source_id=source_id,
                page_start=page_start,
                page_end=page_end,
            )
        return PreparedEmbeddingInput(
            record_id=record_id,
            input_kind=input_kind,
            text=text,
            token_count=count,
            source_id=source_id,
            page_start=page_start,
            page_end=page_end,
        )

    def prepare_query(self, query: str) -> PreparedEmbeddingInput:
        text = self.format_query(query)
        count = len(text) + 2
        if count > self.max_tokens:
            raise EmbeddingInputTooLong(
                record_id="query",
                token_count=count,
                max_tokens=self.max_tokens,
            )
        return PreparedEmbeddingInput("query", "query", text, count)

    @staticmethod
    def _vector(text: str) -> np.ndarray:
        vector = np.zeros(1024, dtype=np.float32)
        index = int(hashlib.sha1(text.encode("utf-8")).hexdigest()[:8], 16) % 1023 + 1
        vector[0] = 0.25
        vector[index] = 1.0
        return vector

    def embed_prepared(
        self,
        inputs: list[PreparedEmbeddingInput],
        *,
        batch_size: int = 8,
    ) -> EmbeddingBatchResult:
        del batch_size
        if self.fail_batches:
            raise EmbeddingValidationError("embedding_vector_non_finite")
        started = time.perf_counter()
        vectors = [self._vector(item.text) for item in inputs]
        return EmbeddingBatchResult(
            vectors=vectors,
            input_count=len(inputs),
            token_counts=[item.token_count for item in inputs],
            truncation_count=0,
            elapsed_seconds=time.perf_counter() - started,
        )

    def embed_query(self, prepared: PreparedEmbeddingInput) -> np.ndarray:
        if self.fail_batches:
            raise EmbeddingValidationError("embedding_query_failed")
        return self._vector(prepared.text)


def _factory(*, fail_batches: bool = False, calls: list[int] | None = None):
    def create(*_args, **_kwargs):
        if calls is not None:
            calls.append(1)
        return _PipelineEmbedder(fail_batches=fail_batches)

    return create


def _source(tmp_path: Path, source_id: str = "office-guide") -> SourceRecord:
    path = tmp_path / f"{source_id}.md"
    path.write_text("fixture", encoding="utf-8")
    return SourceRecord(
        source_id=source_id,
        path=path,
        relative_path=path.name,
        sha256="fixture",
        title="办公健康指南",
        authority="测试健康机构",
        domain="office_health",
        language="zh-CN",
        evidence_tier=1,
    )


def _metadata() -> dict[str, object]:
    return {
        "dense_enabled": True,
        "embedding_model": RAG_E5_PROFILE.model_name,
        "embedding_dimensions": 1024,
        "embedding_profile_id": RAG_E5_PROFILE.profile_id,
        "embedding_max_tokens": 512,
        "embedding_query_prefix": "query: ",
        "embedding_passage_prefix": "passage: ",
        "embedding_pooling": "mean",
        "embedding_similarity": "cosine",
        "embedding_capabilities": asdict(FAKE_CAPABILITIES),
        "embedding_fingerprint": build_embedding_fingerprint(
            RAG_E5_PROFILE,
            FAKE_CAPABILITIES,
            DEFAULT_CHUNKING_CONFIG,
        ),
        "chunking_config": asdict(DEFAULT_CHUNKING_CONFIG),
    }


def _write_source_tree(root: Path, *, sentinel: str = "") -> None:
    root.mkdir(parents=True)
    text = (
        "# 久坐健康\n\n"
        "连续久坐会增加身体不适风险，建议工作期间定时起身活动。\n\n"
        "# 视距与坐姿\n\n"
        "保持合适离屏视距，并在坐姿下降时及时调整。"
    )
    (root / "office_health.md").write_text(text + sentinel, encoding="utf-8")


def test_stored_and_runtime_fingerprint_tampering_disables_dense():
    metadata = _metadata()
    tampered = json.loads(json.dumps(metadata))
    tampered["embedding_capabilities"]["tokenizer_sha256"] = "c" * 64

    stored_result = check_dense_compatibility(
        tampered,
        RAG_E5_PROFILE,
        DEFAULT_CHUNKING_CONFIG,
    )
    runtime_result = check_dense_compatibility(
        metadata,
        RAG_E5_PROFILE,
        DEFAULT_CHUNKING_CONFIG,
        replace(FAKE_CAPABILITIES, artifact_revision="different-runtime"),
    )

    assert stored_result.available is False
    assert stored_result.reason == "embedding_metadata_fingerprint_mismatch"
    assert runtime_result.available is False
    assert runtime_result.reason == "embedding_fingerprint_mismatch"


def test_fake_dense_build_schema_metadata_and_current_request_fallback(tmp_path):
    source_root = tmp_path / "sources"
    _write_source_tree(source_root)
    db = tmp_path / "rag" / "knowledge.db"
    model_root = db.parent / "models"
    model_root.mkdir(parents=True)
    (model_root / "multilingual-e5-large.cached").write_text("fixture", encoding="ascii")

    report = build_knowledge_base(
        source_root,
        db,
        enable_ocr=False,
        progress=lambda _message: None,
        embedder_factory=_factory(),
    )

    assert report["dense_enabled"] is True
    assert report["embedding_dimensions"] == 1024
    assert report["embedding_metrics"]["final_truncation_count"] == 0
    assert report["candidate_validation"]["integrity"] == "ok"
    with sqlite3.connect(db) as connection:
        connection.row_factory = sqlite3.Row
        metadata = {
            row["key"]: json.loads(row["value"])
            for row in connection.execute("SELECT key, value FROM build_metadata")
        }
        chunk_count = connection.execute("SELECT count(*) FROM chunks").fetchone()[0]
        vector_count = connection.execute("SELECT count(*) FROM embeddings").fetchone()[0]
        max_tokens = connection.execute("SELECT max(token_count) FROM embeddings").fetchone()[0]
        dimensions = {
            row[0] for row in connection.execute("SELECT DISTINCT dimensions FROM embeddings")
        }
    assert metadata["schema_version"] == "3.3"
    assert metadata["embedding_model"] == RAG_E5_PROFILE.model_name
    assert metadata["embedding_fingerprint"] == report["embedding_fingerprint"]
    assert chunk_count == vector_count > 0
    assert dimensions == {1024}
    assert max_tokens <= 512

    calls: list[int] = []
    retriever = HybridRetriever(db, embedder_factory=_factory(calls=calls))
    first = retriever.search_with_diagnostics("连续久坐健康风险")
    assert retriever._embedder is not None
    retriever._embedder.fail_batches = True
    inference_fallback = retriever.search_with_diagnostics("连续久坐健康风险")
    retriever._embedder.fail_batches = False
    long_query = "久坐 " + "x" * 510
    fallback = retriever.search_with_diagnostics(long_query)
    recovered = retriever.search_with_diagnostics("调整坐姿和离屏视距")

    assert first.diagnostics.retrieval_mode == "hybrid_rrf"
    assert first.diagnostics.dense_used is True
    assert inference_fallback.diagnostics.retrieval_mode == "fts5"
    assert inference_fallback.diagnostics.dense_limitation == "dense_query_embedding_failed"
    assert fallback.diagnostics.retrieval_mode == "fts5"
    assert fallback.diagnostics.dense_limitation == "query_token_limit_exceeded"
    assert fallback.hits
    assert recovered.diagnostics.retrieval_mode == "hybrid_rrf"
    assert len(calls) == 1
    retriever.close()


def test_legacy_minilm_database_does_not_load_e5_and_keeps_fts(tmp_path, monkeypatch):
    source = _source(tmp_path)
    parents, chunks = chunk_document(
        source,
        [
            ParsedPage(
                source.source_id,
                3,
                "# Sedentary work\n\nReduce continuous sitting and take regular activity breaks.",
                "test",
            )
        ],
    )
    db = tmp_path / "legacy.db"
    writer = KnowledgeStoreWriter(db)
    writer.add_sources([source])
    writer.add_parents(parents)
    writer.add_chunks(chunks)
    writer.add_embeddings(
        chunks,
        [np.ones(384, dtype=np.float32) for _chunk in chunks],
        MEMORY_DEFAULT_EMBEDDING_MODEL,
        [32 for _chunk in chunks],
    )
    writer.set_metadata(
        dense_enabled=True,
        embedding_model=MEMORY_DEFAULT_EMBEDDING_MODEL,
        embedding_dimensions=384,
    )
    writer.finalize_metadata()
    writer.close()

    calls: list[int] = []
    retriever = HybridRetriever(db, embedder_factory=_factory(calls=calls))
    result = retriever.search_with_diagnostics("continuous sitting")

    assert retriever.status()["dense_reason"] == "legacy_embedding_profile"
    assert result.diagnostics.retrieval_mode == "fts5"
    assert result.diagnostics.dense_limitation == "legacy_embedding_profile"
    assert result.hits and "p.3" in result.hits[0].citation
    assert calls == []
    retriever.close()

    monkeypatch.setenv("HDA_RAG_DB", str(db))
    monkeypatch.setenv("HDA_MEMORY_DENSE", "0")
    app = create_app(tmp_path / "agent.db")
    with TestClient(app) as client:
        status = client.get("/api/v1/knowledge/status")
        response = client.post(
            "/api/v1/knowledge/search",
            json={"query": "continuous sitting", "use_dense": True},
        )

        assert status.status_code == 200
        assert status.json()["dense_available"] is False
        assert status.json()["dense_reason"] == "legacy_embedding_profile"
        assert response.status_code == 200
        body = response.json()
        assert body["retrieval_mode"] == "fts5"
        assert body["limitations"] == ["legacy_embedding_profile"]
        assert body["embedding"]["dense_used"] is False
        assert body["hits"][0]["source_id"] == source.source_id


def test_embedding_failure_preserves_active_database_and_writes_safe_report(tmp_path):
    active_source = _source(tmp_path, "active-source")
    parents, chunks = chunk_document(
        active_source,
        [ParsedPage(active_source.source_id, 1, "# 已有知识\n\n已有活动知识库内容。", "test")],
    )
    db = tmp_path / "rag" / "knowledge.db"
    writer = KnowledgeStoreWriter(db)
    writer.add_sources([active_source])
    writer.add_parents(parents)
    writer.add_chunks(chunks)
    writer.set_metadata(dense_enabled=False, embedding_model="")
    writer.finalize_metadata()
    writer.close()
    before = hashlib.sha256(db.read_bytes()).hexdigest()

    source_root = tmp_path / "failing-sources"
    sentinel = "SENSITIVE_DOCUMENT_SENTINEL"
    _write_source_tree(source_root, sentinel=sentinel)
    model_root = db.parent / "models"
    model_root.mkdir(parents=True)
    (model_root / "multilingual-e5-large.cached").write_text("fixture", encoding="ascii")

    with pytest.raises(EmbeddingValidationError, match="non_finite"):
        build_knowledge_base(
            source_root,
            db,
            enable_ocr=False,
            progress=lambda _message: None,
            embedder_factory=_factory(fail_batches=True),
        )

    after = hashlib.sha256(db.read_bytes()).hexdigest()
    failure_report = json.loads(
        (db.parent / "reports" / "build_failure_report.json").read_text(encoding="utf-8")
    )
    assert after == before
    assert not db.with_suffix(db.suffix + ".building").exists()
    assert failure_report["active_database_preserved"] is True
    assert failure_report["failure"]["stage"] == "embedding_validation"
    assert sentinel not in json.dumps(failure_report, ensure_ascii=False)


def test_visual_dense_segments_are_aggregated_once_per_asset(tmp_path):
    source = _source(tmp_path)
    parents, chunks = chunk_document(
        source,
        [ParsedPage(source.source_id, 2, "# 图表\n\n图表背景文本。", "test")],
    )
    assets = [
        AssetRecord("asset-a", source.source_id, 2, "figure", "assets/a.jpg", "无匹配甲"),
        AssetRecord("asset-b", source.source_id, 2, "figure", "assets/b.jpg", "无匹配乙"),
    ]
    segments = [
        AssetEmbeddingSegment("a-0", "asset-a", 0, source.source_id, 2, "甲一", 20),
        AssetEmbeddingSegment("a-1", "asset-a", 1, source.source_id, 2, "甲二", 20),
        AssetEmbeddingSegment("a-2", "asset-a", 2, source.source_id, 2, "甲三", 20),
        AssetEmbeddingSegment("b-0", "asset-b", 0, source.source_id, 2, "乙一", 20),
    ]
    vectors = []
    for first, second in ((1.0, 0.0), (0.4, 0.9), (0.2, 0.8), (0.3, 0.95)):
        vector = np.zeros(1024, dtype=np.float32)
        vector[0] = first
        vector[1] = second
        vectors.append(vector)
    db = tmp_path / "visual-segments.db"
    writer = KnowledgeStoreWriter(db)
    writer.add_sources([source])
    writer.add_parents(parents)
    writer.add_chunks(chunks)
    writer.add_assets(assets)
    writer.add_asset_embedding_segments(segments, vectors, RAG_E5_PROFILE.model_name)
    writer.set_metadata(**_metadata())
    writer.finalize_metadata()
    writer.close()

    class _AxisQueryEmbedder(_PipelineEmbedder):
        def embed_query(self, prepared: PreparedEmbeddingInput) -> np.ndarray:
            vector = np.zeros(1024, dtype=np.float32)
            vector[0] = 1.0
            return vector

    retriever = HybridRetriever(db, embedder_factory=lambda *_args, **_kwargs: _AxisQueryEmbedder())
    hits, diagnostics = retriever.search_visual_with_diagnostics(
        "完全未登录的视觉查询",
        top_k=5,
        minimum_score=0.0,
    )

    assert diagnostics.retrieval_mode == "visual_dense"
    assert [hit.asset_id for hit in hits].count("asset-a") == 1
    assert hits[0].asset_id == "asset-a"
    retriever.close()
