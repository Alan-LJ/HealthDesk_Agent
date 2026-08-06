"""Small multilingual ONNX embeddings with no cloud data transfer."""

from __future__ import annotations

from pathlib import Path
from typing import Iterable
import warnings

import numpy as np


DEFAULT_EMBEDDING_MODEL = "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2"


class FastEmbedder:
    def __init__(
        self,
        model_name: str = DEFAULT_EMBEDDING_MODEL,
        cache_dir: str | Path = "data/rag/models",
        *,
        threads: int | None = None,
    ) -> None:
        from fastembed import TextEmbedding

        self.model_name = model_name
        self.cache_dir = str(Path(cache_dir))
        with warnings.catch_warnings():
            warnings.filterwarnings(
                "ignore",
                message=r"The model .* now uses mean pooling instead of CLS embedding.*",
            )
            self._model = TextEmbedding(
                model_name=model_name,
                cache_dir=self.cache_dir,
                threads=threads,
            )

    def passages(self, texts: Iterable[str], *, batch_size: int = 32) -> list[np.ndarray]:
        return [
            np.asarray(vector, dtype=np.float32)
            for vector in self._model.passage_embed(texts, batch_size=batch_size)
        ]

    def query(self, text: str) -> np.ndarray:
        return np.asarray(next(iter(self._model.query_embed(text))), dtype=np.float32)
