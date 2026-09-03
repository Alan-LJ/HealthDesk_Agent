from __future__ import annotations

import re
from pathlib import Path

import numpy as np
import pytest
from tokenizers import Tokenizer, models, pre_tokenizers, processors

from healthdesk_agent.rag.chunking import (
    DEFAULT_CHUNKING_CONFIG,
    ChunkDraft,
    finalize_document_chunks,
)
from healthdesk_agent.rag.embedding_alignment import TokenizerAlignedChunker
from healthdesk_agent.rag.embeddings import (
    MEMORY_MINILM_PROFILE,
    RAG_E5_PROFILE,
    EmbeddingInputTooLong,
    EmbeddingValidationError,
    FastEmbedder,
    build_embedding_fingerprint,
    check_dense_compatibility,
)
from healthdesk_agent.rag.models import AssetRecord, SourceRecord
from healthdesk_agent.rag.telemetry import PeakRssSampler, token_statistics


class _FakeBackend:
    def __init__(self, model_dir: Path, *, max_tokens: int = 512) -> None:
        tokenizer = Tokenizer(
            models.WordLevel(
                {"[UNK]": 0, "[CLS]": 1, "[SEP]": 2},
                unk_token="[UNK]",
            )
        )
        tokenizer.pre_tokenizer = pre_tokenizers.Split("", behavior="isolated")
        tokenizer.post_processor = processors.TemplateProcessing(
            single="[CLS] $A [SEP]",
            special_tokens=[("[CLS]", 1), ("[SEP]", 2)],
        )
        tokenizer.enable_truncation(max_length=max_tokens)
        model_dir.mkdir(parents=True)
        tokenizer.save(str(model_dir / "tokenizer.json"))
        self.tokenizer = tokenizer
        self._model_dir = model_dir


class _FakeTextEmbedding:
    def __init__(self, model_dir: Path, *, dimensions: int = 1024) -> None:
        self.model = _FakeBackend(model_dir)
        self.dimensions = dimensions
        self.mode = "normal"
        self.seen: list[str] = []

    def embed(self, texts, **_kwargs):
        values = list(texts)
        self.seen.extend(values)
        count = len(values) - 1 if self.mode == "short" and values else len(values)
        for _index in range(count):
            vector = np.ones(self.dimensions, dtype=np.float32)
            if self.mode == "nan":
                vector[0] = np.nan
            elif self.mode == "infinity":
                vector[0] = np.inf
            elif self.mode == "zero":
                vector[:] = 0
            elif self.mode == "wrong_dimension":
                vector = np.ones(self.dimensions - 1, dtype=np.float32)
            yield vector


def _embedder(tmp_path: Path) -> tuple[FastEmbedder, _FakeTextEmbedding]:
    fake = _FakeTextEmbedding(tmp_path / "model")
    embedder = FastEmbedder(
        RAG_E5_PROFILE,
        tmp_path / "cache",
        model_factory=lambda **_kwargs: fake,
    )
    fake.seen.clear()
    return embedder, fake


def _source(tmp_path: Path) -> SourceRecord:
    return SourceRecord(
        source_id="source-1",
        path=tmp_path / "source.md",
        relative_path="source.md",
        sha256="fixture",
        title="健康文档",
        authority="测试机构",
        domain="office_health",
        language="zh-CN",
    )


def _draft(text: str, *, content_type: str = "text") -> ChunkDraft:
    return ChunkDraft(
        source_id="source-1",
        source_ordinal=3,
        split_path=(0,),
        page_start=4,
        page_end=4,
        heading_path="章节",
        content_type=content_type,
        language="zh-CN",
        text=text,
    )


def test_rag_and_memory_profiles_are_isolated():
    assert RAG_E5_PROFILE.model_name != MEMORY_MINILM_PROFILE.model_name
    assert RAG_E5_PROFILE.expected_dimensions == 1024
    assert MEMORY_MINILM_PROFILE.expected_dimensions == 384
    assert RAG_E5_PROFILE.query_prefix == "query: "
    assert MEMORY_MINILM_PROFILE.query_prefix == ""


def test_prefixes_and_complete_token_limit_are_enforced(tmp_path):
    embedder, fake = _embedder(tmp_path)
    query = "x" * 503
    assert embedder.query_token_count(query) == 512
    prepared = embedder.prepare_query(query)
    vector = embedder.embed_query(prepared)

    assert vector.shape == (1024,)
    assert fake.seen[-1].startswith("query: ")
    with pytest.raises(EmbeddingInputTooLong) as error:
        embedder.prepare_query(query + "x")
    assert error.value.token_count == 513

    passage = embedder.prepare_passage(
        record_id="chunk-1",
        title="标题",
        heading="章节",
        body="正文",
        input_kind="chunk",
    )
    embedder.embed_prepared([passage])
    assert fake.seen[-1].startswith("passage: ")
    assert not fake.seen[-1].startswith("passage: passage: ")


@pytest.mark.parametrize(
    ("mode", "message"),
    [
        ("short", "count_mismatch"),
        ("nan", "non_finite"),
        ("infinity", "non_finite"),
        ("zero", "zero_norm"),
        ("wrong_dimension", "dimension_mismatch"),
    ],
)
def test_vector_validation_rejects_invalid_batches(tmp_path, mode, message):
    embedder, fake = _embedder(tmp_path)
    prepared = embedder.prepare_query("健康问题")
    fake.mode = mode
    with pytest.raises(EmbeddingValidationError, match=message):
        embedder.embed_query(prepared)


def test_runtime_truncation_is_detected_after_preparation(tmp_path):
    embedder, _fake = _embedder(tmp_path)
    prepared = embedder.prepare_query("x" * 200)
    embedder._runtime_tokenizer.enable_truncation(max_length=100)

    with pytest.raises(EmbeddingValidationError, match="truncation_detected"):
        embedder.embed_query(prepared)


def test_fingerprint_is_deterministic_and_old_metadata_degrades(tmp_path):
    embedder, _fake = _embedder(tmp_path)
    first = build_embedding_fingerprint(
        RAG_E5_PROFILE,
        embedder.capabilities,
        DEFAULT_CHUNKING_CONFIG,
    )
    second = build_embedding_fingerprint(
        RAG_E5_PROFILE,
        embedder.capabilities,
        DEFAULT_CHUNKING_CONFIG,
    )
    assert first == second

    old = check_dense_compatibility(
        {
            "dense_enabled": True,
            "embedding_model": MEMORY_MINILM_PROFILE.model_name,
            "embedding_dimensions": 384,
        },
        RAG_E5_PROFILE,
        DEFAULT_CHUNKING_CONFIG,
    )
    assert old.available is False
    assert old.reason == "legacy_embedding_profile"


def test_long_text_is_resplit_without_content_loss(tmp_path):
    embedder, _fake = _embedder(tmp_path)
    source = _source(tmp_path)
    original = "".join(f"第{index}句用于验证稳定拆分。" for index in range(90))
    aligner = TokenizerAlignedChunker(embedder)

    first = aligner.align_document(source, [_draft(original)])
    second = aligner.align_document(source, [_draft(original)])
    normalized_original = re.sub(r"\s+", "", original)
    normalized_parts = re.sub(r"\s+", "", "".join(item.text for item in first.drafts))

    assert first.over_limit_count == 1
    assert len(first.drafts) > 1
    assert max(first.token_counts) <= 512
    assert normalized_parts == normalized_original
    assert [item.split_path for item in first.drafts] == [
        item.split_path for item in second.drafts
    ]

    parents, chunks = finalize_document_chunks(source, first.drafts)
    parents_again, chunks_again = finalize_document_chunks(source, second.drafts)
    assert [item.chunk_id for item in chunks] == [item.chunk_id for item in chunks_again]
    assert [item.parent_id for item in parents] == [item.parent_id for item in parents_again]
    assert all(chunk.parent_id for chunk in chunks)


def test_long_table_repeats_header_and_covers_rows(tmp_path):
    embedder, _fake = _embedder(tmp_path)
    source = _source(tmp_path)
    rows = [f"| 指标{index} | {'数值' * 30} |" for index in range(30)]
    table = "\n".join(["| 指标 | 建议 |", "| --- | --- |", *rows])
    result = TokenizerAlignedChunker(embedder).align_document(
        source,
        [_draft(table, content_type="table")],
    )

    assert len(result.drafts) > 1
    assert all(item.text.startswith("| 指标 | 建议 |\n| --- | --- |") for item in result.drafts)
    assert all(count <= 512 for count in result.token_counts)
    for row in rows:
        assert sum(row in item.text for item in result.drafts) == 1


def test_long_asset_text_creates_stable_segments(tmp_path):
    embedder, _fake = _embedder(tmp_path)
    source = _source(tmp_path)
    asset = AssetRecord(
        asset_id="asset-1",
        source_id=source.source_id,
        page_number=7,
        kind="figure",
        relative_path="assets/figure.jpg",
        caption="图 1 心率趋势",
        adjacent_text="相邻证据。" * 900,
    )
    aligner = TokenizerAlignedChunker(embedder)
    first = aligner.segment_asset_text(source, asset)
    second = aligner.segment_asset_text(source, asset)

    assert len(first) > 1
    assert [item.segment_id for item in first] == [item.segment_id for item in second]
    assert [item.ordinal for item in first] == list(range(len(first)))
    assert all(item.token_count <= 512 for item in first)
    assert all("asset_id: asset-1" in item.text for item in first)


def test_token_statistics_and_rss_sampler_are_observable():
    stats = token_statistics([1, 2, 3, 4, 100])
    assert stats["min"] == 1
    assert stats["mean"] == 22.0
    assert stats["p50"] == 3.0
    assert stats["max"] == 100

    sampler = PeakRssSampler(interval_seconds=0.01).start()
    allocation = bytearray(2 * 1024 * 1024)
    peak = sampler.stop()
    assert allocation
    assert peak > 0
