"""Optional privacy-gated multimodal embeddings for document image retrieval."""

from __future__ import annotations

import base64
import json
import mimetypes
import os
import urllib.request
from pathlib import Path
from typing import Any

import numpy as np


class OpenAICompatibleMultimodalEmbedder:
    """Small configurable adapter; disabled unless remote embedding is explicit."""

    def __init__(self) -> None:
        self.base_url = os.getenv("HDA_VISUAL_EMBEDDING_BASE_URL", "").rstrip("/")
        self.api_key = os.getenv("HDA_VISUAL_EMBEDDING_API_KEY", "")
        self.model_name = os.getenv("HDA_VISUAL_EMBEDDING_MODEL", "")
        self.remote_enabled = os.getenv(
            "HDA_VISUAL_EMBEDDING_REMOTE_ENABLED", "0"
        ).strip().lower() in {"1", "true", "yes", "on"}
        self.timeout = max(
            3.0,
            min(float(os.getenv("HDA_VISUAL_EMBEDDING_TIMEOUT_SEC", "30")), 120.0),
        )
        self.max_image_bytes = max(
            256 * 1024,
            min(
                int(os.getenv("HDA_VISUAL_EMBEDDING_MAX_IMAGE_MB", "8"))
                * 1024
                * 1024,
                24 * 1024 * 1024,
            ),
        )

    @property
    def available(self) -> bool:
        return bool(
            self.remote_enabled
            and self.base_url
            and self.api_key
            and self.model_name
        )

    def status(self) -> dict[str, Any]:
        return {
            "available": self.available,
            "remote_enabled": self.remote_enabled,
            "model": self.model_name or None,
            "base_url": self.base_url or None,
            "api_key_configured": bool(self.api_key),
        }

    def _request(self, input_value: list[dict[str, Any]]) -> np.ndarray:
        if not self.available:
            raise RuntimeError("Remote visual embedding is not configured and enabled")
        url = (
            self.base_url
            if self.base_url.endswith("/embeddings")
            else f"{self.base_url}/embeddings"
        )
        request = urllib.request.Request(
            url,
            data=json.dumps(
                {"model": self.model_name, "input": input_value},
                ensure_ascii=False,
            ).encode("utf-8"),
            method="POST",
            headers={
                "Authorization": f"Bearer {self.api_key}",
                "Content-Type": "application/json",
            },
        )
        with urllib.request.urlopen(request, timeout=self.timeout) as response:
            payload = json.loads(response.read().decode("utf-8"))
        vector = np.asarray(payload["data"][0]["embedding"], dtype=np.float32)
        if vector.ndim != 1 or vector.size == 0 or not np.isfinite(vector).all():
            raise ValueError("Visual embedding response is not a finite one-dimensional vector")
        return vector

    def query(self, text: str) -> np.ndarray:
        return self._request([{"type": "text", "text": str(text)[:4000]}])

    def images(self, paths: list[Path]) -> list[np.ndarray]:
        vectors: list[np.ndarray] = []
        for path in paths:
            payload = path.read_bytes()
            if not payload or len(payload) > self.max_image_bytes:
                raise ValueError(f"Invalid visual embedding asset size: {path.name}")
            mime = mimetypes.guess_type(path.name)[0] or "image/jpeg"
            data_url = (
                f"data:{mime};base64,{base64.b64encode(payload).decode('ascii')}"
            )
            vectors.append(
                self._request(
                    [
                        {
                            "type": "image_url",
                            "image_url": {"url": data_url},
                        }
                    ]
                )
            )
        return vectors
