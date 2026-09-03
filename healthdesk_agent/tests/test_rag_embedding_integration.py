from __future__ import annotations

import os
from pathlib import Path

import numpy as np
import pytest

from healthdesk_agent.rag.embeddings import FastEmbedder, RAG_E5_PROFILE


pytestmark = pytest.mark.real_embedding


@pytest.mark.skipif(
    os.getenv("HDA_RUN_REAL_E5_TESTS", "").strip().lower() not in {"1", "true", "yes"},
    reason="Set HDA_RUN_REAL_E5_TESTS=1 to load the real E5 ONNX model.",
)
def test_real_multilingual_e5_large_capabilities_and_vectors():
    cache_dir = Path(os.getenv("HDA_E5_CACHE_DIR", "data/rag/models"))
    embedder = FastEmbedder(RAG_E5_PROFILE, cache_dir)

    query = embedder.prepare_query("长期久坐对健康有什么影响？")
    passage = embedder.prepare_passage(
        record_id="real-e5-passage",
        title="办公健康指南",
        heading="久坐与活动",
        body="工作期间应减少连续久坐，并根据自身情况定时起身活动。",
        input_kind="chunk",
    )
    result = embedder.embed_prepared([passage], batch_size=1)
    query_vector = embedder.embed_query(query)

    assert embedder.capabilities.model_name == "intfloat/multilingual-e5-large"
    assert embedder.capabilities.dimensions == 1024
    assert embedder.capabilities.tokenizer_max_tokens == 512
    assert embedder.capabilities.tokenizer_sha256
    assert embedder.capabilities.artifact_revision or embedder.capabilities.artifact_fingerprint
    assert passage.text.startswith("passage: ")
    assert query.text.startswith("query: ")
    assert result.vectors[0].shape == (1024,)
    assert query_vector.shape == (1024,)
    assert result.vectors[0].dtype == np.float32
    assert np.all(np.isfinite(result.vectors[0]))
    assert np.all(np.isfinite(query_vector))
    assert result.truncation_count == 0
