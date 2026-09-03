"""Local embedding profiles, token accounting, and vector validation."""

from __future__ import annotations

import hashlib
import json
import math
import re
import time
import warnings
from dataclasses import asdict, dataclass, is_dataclass
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path
from typing import Any, Iterable, Literal, Mapping, Sequence

import numpy as np


RAG_DEFAULT_EMBEDDING_MODEL = "intfloat/multilingual-e5-large"
MEMORY_DEFAULT_EMBEDDING_MODEL = (
    "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2"
)
# Compatibility name used by older callers. RAG code must use RAG_E5_PROFILE.
DEFAULT_EMBEDDING_MODEL = RAG_DEFAULT_EMBEDDING_MODEL


@dataclass(frozen=True, slots=True)
class EmbeddingProfile:
    profile_id: str
    model_name: str
    expected_dimensions: int
    expected_max_tokens: int
    query_prefix: str
    passage_prefix: str
    pooling: str
    similarity: str
    backend: str = "fastembed"


RAG_E5_PROFILE = EmbeddingProfile(
    profile_id="rag-multilingual-e5-large-v1",
    model_name=RAG_DEFAULT_EMBEDDING_MODEL,
    expected_dimensions=1024,
    expected_max_tokens=512,
    query_prefix="query: ",
    passage_prefix="passage: ",
    pooling="mean",
    similarity="cosine",
)

MEMORY_MINILM_PROFILE = EmbeddingProfile(
    profile_id="memory-minilm-l12-v1",
    model_name=MEMORY_DEFAULT_EMBEDDING_MODEL,
    expected_dimensions=384,
    expected_max_tokens=128,
    query_prefix="",
    passage_prefix="",
    pooling="mean",
    similarity="cosine",
)


@dataclass(frozen=True, slots=True)
class EmbeddingCapabilities:
    model_name: str
    artifact_revision: str
    artifact_fingerprint: str
    dimensions: int
    tokenizer_name: str
    tokenizer_sha256: str
    tokenizer_max_tokens: int
    query_prefix: str
    passage_prefix: str
    pooling: str
    similarity: str
    fastembed_version: str
    onnxruntime_version: str


@dataclass(frozen=True, slots=True)
class PreparedEmbeddingInput:
    record_id: str
    input_kind: Literal["chunk", "reviewed_fact", "asset_segment", "query"]
    text: str
    token_count: int
    source_id: str = ""
    page_start: int | None = None
    page_end: int | None = None


@dataclass(slots=True)
class EmbeddingBatchResult:
    vectors: list[np.ndarray]
    input_count: int
    token_counts: list[int]
    truncation_count: int
    elapsed_seconds: float


@dataclass(frozen=True, slots=True)
class DenseCompatibility:
    available: bool
    reason: str
    expected_fingerprint: str = ""
    database_fingerprint: str = ""


class EmbeddingConfigurationError(RuntimeError):
    """The loaded model does not satisfy its declared capability contract."""


class EmbeddingInputTooLong(ValueError):
    def __init__(
        self,
        *,
        record_id: str,
        token_count: int,
        max_tokens: int,
        source_id: str = "",
        page_start: int | None = None,
        page_end: int | None = None,
    ) -> None:
        self.record_id = record_id
        self.token_count = token_count
        self.max_tokens = max_tokens
        self.source_id = source_id
        self.page_start = page_start
        self.page_end = page_end
        location = (
            f" source={source_id} pages={page_start}-{page_end}" if source_id else ""
        )
        super().__init__(
            f"embedding_input_too_long record={record_id} tokens={token_count} "
            f"limit={max_tokens}{location}"
        )


class EmbeddingValidationError(RuntimeError):
    """A prepared batch or generated vector failed a hard validation gate."""


def memory_embedding_profile(model_name: str) -> EmbeddingProfile:
    """Return the stable MiniLM profile or a permissive custom-memory profile."""

    if model_name == MEMORY_DEFAULT_EMBEDDING_MODEL:
        return MEMORY_MINILM_PROFILE
    return EmbeddingProfile(
        profile_id=f"memory-custom:{model_name}",
        model_name=model_name,
        expected_dimensions=0,
        expected_max_tokens=0,
        query_prefix="",
        passage_prefix="",
        pooling="runtime",
        similarity="cosine",
    )


def _package_version(name: str) -> str:
    try:
        return version(name)
    except PackageNotFoundError:
        return "unknown"


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _artifact_identity(model_dir: Path) -> tuple[str, str]:
    parts = list(model_dir.parts)
    revision = ""
    if "snapshots" in parts:
        index = parts.index("snapshots")
        if index + 1 < len(parts):
            revision = parts[index + 1]
    if revision:
        return revision, hashlib.sha256(f"snapshot:{revision}".encode()).hexdigest()

    digest = hashlib.sha256()
    candidates = sorted(
        path
        for path in model_dir.rglob("*")
        if path.is_file()
        and (
            path.suffix.lower() in {".json", ".onnx", ".data"}
            or path.name.startswith("model.onnx")
        )
    )
    for path in candidates:
        digest.update(path.relative_to(model_dir).as_posix().encode("utf-8"))
        digest.update(b"\x00")
        digest.update(_sha256_file(path).encode("ascii"))
        digest.update(b"\x00")
    return "", digest.hexdigest()


def _plain_mapping(value: Any) -> dict[str, Any]:
    if is_dataclass(value):
        return asdict(value)
    if isinstance(value, Mapping):
        return {str(key): item for key, item in value.items()}
    raise TypeError(f"Unsupported fingerprint value: {type(value).__name__}")


def embedding_fingerprint_payload(
    profile: EmbeddingProfile,
    capabilities: EmbeddingCapabilities,
    chunking: Any,
) -> dict[str, Any]:
    return {
        "profile": asdict(profile),
        "capabilities": asdict(capabilities),
        "chunking": _plain_mapping(chunking),
    }


def build_embedding_fingerprint(
    profile: EmbeddingProfile,
    capabilities: EmbeddingCapabilities,
    chunking: Any,
) -> str:
    encoded = json.dumps(
        embedding_fingerprint_payload(profile, capabilities, chunking),
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def check_dense_compatibility(
    metadata: Mapping[str, Any],
    expected_profile: EmbeddingProfile,
    expected_chunking: Any,
    runtime_capabilities: EmbeddingCapabilities | None = None,
) -> DenseCompatibility:
    database_fingerprint = str(metadata.get("embedding_fingerprint") or "")
    if not bool(metadata.get("dense_enabled")):
        return DenseCompatibility(False, "dense_disabled", "", database_fingerprint)

    model = str(metadata.get("embedding_model") or "")
    dimensions = int(metadata.get("embedding_dimensions") or 0)
    profile_id = str(metadata.get("embedding_profile_id") or "")
    if model != expected_profile.model_name:
        reason = "legacy_embedding_profile" if dimensions == 384 else "model_mismatch"
        return DenseCompatibility(False, reason, "", database_fingerprint)
    if profile_id != expected_profile.profile_id:
        return DenseCompatibility(False, "embedding_profile_mismatch", "", database_fingerprint)
    if dimensions != expected_profile.expected_dimensions:
        return DenseCompatibility(False, "embedding_dimension_mismatch", "", database_fingerprint)
    if int(metadata.get("embedding_max_tokens") or 0) != expected_profile.expected_max_tokens:
        return DenseCompatibility(False, "embedding_token_limit_mismatch", "", database_fingerprint)
    if str(metadata.get("embedding_query_prefix") or "") != expected_profile.query_prefix:
        return DenseCompatibility(False, "embedding_query_prefix_mismatch", "", database_fingerprint)
    if str(metadata.get("embedding_passage_prefix") or "") != expected_profile.passage_prefix:
        return DenseCompatibility(False, "embedding_passage_prefix_mismatch", "", database_fingerprint)
    if str(metadata.get("embedding_pooling") or "") != expected_profile.pooling:
        return DenseCompatibility(False, "embedding_pooling_mismatch", "", database_fingerprint)
    if str(metadata.get("embedding_similarity") or "") != expected_profile.similarity:
        return DenseCompatibility(False, "embedding_similarity_mismatch", "", database_fingerprint)
    if _plain_mapping(metadata.get("chunking_config") or {}) != _plain_mapping(expected_chunking):
        return DenseCompatibility(False, "embedding_chunking_mismatch", "", database_fingerprint)
    if not database_fingerprint:
        return DenseCompatibility(False, "embedding_fingerprint_missing")
    if not re.fullmatch(r"[0-9a-f]{64}", database_fingerprint):
        return DenseCompatibility(False, "embedding_fingerprint_invalid")

    stored_capabilities = metadata.get("embedding_capabilities")
    if not isinstance(stored_capabilities, Mapping):
        return DenseCompatibility(False, "embedding_capabilities_missing", "", database_fingerprint)
    required_capabilities = set(EmbeddingCapabilities.__dataclass_fields__)
    if not required_capabilities.issubset(stored_capabilities):
        return DenseCompatibility(False, "embedding_capabilities_incomplete", "", database_fingerprint)
    if (
        str(stored_capabilities.get("model_name") or "") != expected_profile.model_name
        or int(stored_capabilities.get("dimensions") or 0)
        != expected_profile.expected_dimensions
        or int(stored_capabilities.get("tokenizer_max_tokens") or 0)
        != expected_profile.expected_max_tokens
        or str(stored_capabilities.get("query_prefix") or "")
        != expected_profile.query_prefix
        or str(stored_capabilities.get("passage_prefix") or "")
        != expected_profile.passage_prefix
        or str(stored_capabilities.get("pooling") or "") != expected_profile.pooling
        or str(stored_capabilities.get("similarity") or "")
        != expected_profile.similarity
    ):
        return DenseCompatibility(False, "embedding_capabilities_mismatch", "", database_fingerprint)
    try:
        stored_fingerprint = build_embedding_fingerprint(
            expected_profile,
            EmbeddingCapabilities(
                **{
                    name: stored_capabilities[name]
                    for name in EmbeddingCapabilities.__dataclass_fields__
                }
            ),
            expected_chunking,
        )
    except (KeyError, TypeError, ValueError):
        return DenseCompatibility(False, "embedding_capabilities_invalid", "", database_fingerprint)
    if stored_fingerprint != database_fingerprint:
        return DenseCompatibility(
            False,
            "embedding_metadata_fingerprint_mismatch",
            stored_fingerprint,
            database_fingerprint,
        )
    if runtime_capabilities is None:
        return DenseCompatibility(True, "metadata_compatible", "", database_fingerprint)

    expected_fingerprint = build_embedding_fingerprint(
        expected_profile,
        runtime_capabilities,
        expected_chunking,
    )
    if expected_fingerprint != database_fingerprint:
        return DenseCompatibility(
            False,
            "embedding_fingerprint_mismatch",
            expected_fingerprint,
            database_fingerprint,
        )
    return DenseCompatibility(
        True,
        "compatible",
        expected_fingerprint,
        database_fingerprint,
    )


class FastEmbedder:
    def __init__(
        self,
        profile: EmbeddingProfile | str = RAG_E5_PROFILE,
        cache_dir: str | Path = "data/rag/models",
        *,
        threads: int | None = None,
        local_files_only: bool = False,
        model_factory: Any | None = None,
    ) -> None:
        if isinstance(profile, str):
            profile = memory_embedding_profile(profile)
        self.profile = profile
        self.model_name = profile.model_name
        self.cache_dir = str(Path(cache_dir))

        if model_factory is None:
            from fastembed import TextEmbedding

            model_factory = TextEmbedding
        with warnings.catch_warnings():
            warnings.filterwarnings(
                "ignore",
                message=r"The model .* now uses mean pooling instead of CLS embedding.*",
            )
            self._model = model_factory(
                model_name=self.model_name,
                cache_dir=self.cache_dir,
                threads=threads,
                local_files_only=local_files_only,
            )

        backend = getattr(self._model, "model", self._model)
        runtime_tokenizer = getattr(backend, "tokenizer", None)
        if runtime_tokenizer is None:
            loader = getattr(backend, "load_onnx_model", None)
            if callable(loader):
                loader()
                runtime_tokenizer = getattr(backend, "tokenizer", None)
        if runtime_tokenizer is None:
            raise EmbeddingConfigurationError("embedding_tokenizer_unavailable")
        self._runtime_tokenizer = runtime_tokenizer
        try:
            from tokenizers import Tokenizer

            self._counting_tokenizer = Tokenizer.from_str(runtime_tokenizer.to_str())
            self._counting_tokenizer.no_truncation()
        except Exception as exc:
            raise EmbeddingConfigurationError("embedding_tokenizer_clone_failed") from exc

        truncation = getattr(runtime_tokenizer, "truncation", None) or {}
        tokenizer_max_tokens = int(truncation.get("max_length") or 0)
        if tokenizer_max_tokens <= 0:
            raise EmbeddingConfigurationError("embedding_tokenizer_limit_unavailable")

        probe_text = f"{profile.passage_prefix}HealthDesk capability probe"
        try:
            probe = self._validated_vector(next(iter(self._model.embed([probe_text]))))
        except Exception as exc:
            if isinstance(exc, EmbeddingValidationError):
                raise EmbeddingConfigurationError(str(exc)) from exc
            raise EmbeddingConfigurationError("embedding_dimension_probe_failed") from exc
        dimensions = int(probe.size)

        model_dir = Path(getattr(backend, "_model_dir", self.cache_dir)).resolve()
        tokenizer_path = model_dir / "tokenizer.json"
        if not tokenizer_path.exists():
            raise EmbeddingConfigurationError("embedding_tokenizer_artifact_missing")
        revision, artifact_fingerprint = _artifact_identity(model_dir)
        self._capabilities = EmbeddingCapabilities(
            model_name=self.model_name,
            artifact_revision=revision,
            artifact_fingerprint=artifact_fingerprint,
            dimensions=dimensions,
            tokenizer_name=self.model_name,
            tokenizer_sha256=_sha256_file(tokenizer_path),
            tokenizer_max_tokens=tokenizer_max_tokens,
            query_prefix=profile.query_prefix,
            passage_prefix=profile.passage_prefix,
            pooling=profile.pooling,
            similarity=profile.similarity,
            fastembed_version=_package_version("fastembed"),
            onnxruntime_version=_package_version("onnxruntime"),
        )
        if profile.expected_dimensions and dimensions != profile.expected_dimensions:
            raise EmbeddingConfigurationError(
                f"embedding_dimension_mismatch actual={dimensions} "
                f"expected={profile.expected_dimensions}"
            )
        if (
            profile.expected_max_tokens
            and tokenizer_max_tokens != profile.expected_max_tokens
        ):
            raise EmbeddingConfigurationError(
                f"embedding_token_limit_mismatch actual={tokenizer_max_tokens} "
                f"expected={profile.expected_max_tokens}"
            )

    @property
    def capabilities(self) -> EmbeddingCapabilities:
        return self._capabilities

    @property
    def embedding_size(self) -> int:
        return self._capabilities.dimensions

    @property
    def max_tokens(self) -> int:
        return self._capabilities.tokenizer_max_tokens

    def format_passage(self, *, title: str, heading: str, body: str) -> str:
        content = "\n".join(value.strip() for value in (title, heading, body) if value.strip())
        return f"{self.profile.passage_prefix}{content}"

    def format_query(self, query: str) -> str:
        return f"{self.profile.query_prefix}{query.strip()}"

    def count_complete_tokens(self, formatted_text: str) -> int:
        return len(self._counting_tokenizer.encode(formatted_text).ids)

    def _runtime_token_count(self, formatted_text: str) -> int:
        return sum(self._runtime_tokenizer.encode(formatted_text).attention_mask)

    def passage_token_count(self, *, title: str, heading: str, body: str) -> int:
        return self.count_complete_tokens(
            self.format_passage(title=title, heading=heading, body=body)
        )

    def query_token_count(self, query: str) -> int:
        return self.count_complete_tokens(self.format_query(query))

    def _prepare(
        self,
        *,
        record_id: str,
        input_kind: Literal["chunk", "reviewed_fact", "asset_segment", "query"],
        text: str,
        source_id: str = "",
        page_start: int | None = None,
        page_end: int | None = None,
    ) -> PreparedEmbeddingInput:
        token_count = self.count_complete_tokens(text)
        if token_count > self.max_tokens:
            raise EmbeddingInputTooLong(
                record_id=record_id,
                token_count=token_count,
                max_tokens=self.max_tokens,
                source_id=source_id,
                page_start=page_start,
                page_end=page_end,
            )
        return PreparedEmbeddingInput(
            record_id=record_id,
            input_kind=input_kind,
            text=text,
            token_count=token_count,
            source_id=source_id,
            page_start=page_start,
            page_end=page_end,
        )

    def prepare_passage(
        self,
        *,
        record_id: str,
        title: str,
        heading: str,
        body: str,
        input_kind: Literal["chunk", "reviewed_fact", "asset_segment"],
        source_id: str = "",
        page_start: int | None = None,
        page_end: int | None = None,
    ) -> PreparedEmbeddingInput:
        return self._prepare(
            record_id=record_id,
            input_kind=input_kind,
            text=self.format_passage(title=title, heading=heading, body=body),
            source_id=source_id,
            page_start=page_start,
            page_end=page_end,
        )

    def prepare_query(self, query: str) -> PreparedEmbeddingInput:
        return self._prepare(
            record_id="query",
            input_kind="query",
            text=self.format_query(query),
        )

    def _validated_vector(self, value: Any) -> np.ndarray:
        vector = np.asarray(value, dtype=np.float32)
        if vector.ndim != 1:
            raise EmbeddingValidationError("embedding_vector_not_one_dimensional")
        if not np.all(np.isfinite(vector)):
            raise EmbeddingValidationError("embedding_vector_non_finite")
        if math.isclose(float(np.linalg.norm(vector)), 0.0, abs_tol=1e-12):
            raise EmbeddingValidationError("embedding_vector_zero_norm")
        return vector

    def embed_prepared(
        self,
        inputs: Sequence[PreparedEmbeddingInput],
        *,
        batch_size: int = 8,
    ) -> EmbeddingBatchResult:
        values = list(inputs)
        truncation_count = 0
        for item in values:
            complete = self.count_complete_tokens(item.text)
            runtime = self._runtime_token_count(item.text)
            if complete != item.token_count:
                raise EmbeddingValidationError(
                    f"embedding_token_count_changed record={item.record_id}"
                )
            if complete > self.max_tokens or runtime != complete:
                truncation_count += 1
        if truncation_count:
            raise EmbeddingValidationError(
                f"embedding_truncation_detected count={truncation_count}"
            )

        started = time.perf_counter()
        vectors = [
            self._validated_vector(vector)
            for vector in self._model.embed(
                [item.text for item in values],
                batch_size=max(1, int(batch_size)),
            )
        ]
        elapsed = time.perf_counter() - started
        if len(vectors) != len(values):
            raise EmbeddingValidationError(
                f"embedding_vector_count_mismatch inputs={len(values)} vectors={len(vectors)}"
            )
        for item, vector in zip(values, vectors, strict=True):
            if vector.size != self.embedding_size:
                raise EmbeddingValidationError(
                    f"embedding_dimension_mismatch record={item.record_id} "
                    f"actual={vector.size} expected={self.embedding_size}"
                )
        return EmbeddingBatchResult(
            vectors=vectors,
            input_count=len(values),
            token_counts=[item.token_count for item in values],
            truncation_count=0,
            elapsed_seconds=elapsed,
        )

    def embed_query(self, prepared: PreparedEmbeddingInput) -> np.ndarray:
        if prepared.input_kind != "query":
            raise EmbeddingValidationError("embedding_query_input_kind_required")
        return self.embed_prepared([prepared], batch_size=1).vectors[0]

    def passages(self, texts: Iterable[str], *, batch_size: int = 8) -> list[np.ndarray]:
        prepared = [
            self.prepare_passage(
                record_id=f"passage-{index}",
                title="",
                heading="",
                body=text,
                input_kind="chunk",
            )
            for index, text in enumerate(texts)
        ]
        return self.embed_prepared(prepared, batch_size=batch_size).vectors

    def query(self, text: str) -> np.ndarray:
        return self.embed_query(self.prepare_query(text))
