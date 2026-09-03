"""Hybrid FTS + dense retrieval, RRF fusion and lightweight local reranking."""

from __future__ import annotations

import json
import math
import re
import sqlite3
import unicodedata
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal, cast

import numpy as np

from .chunking import DEFAULT_CHUNKING_CONFIG, lexicalize
from .embeddings import (
    RAG_E5_PROFILE,
    EmbeddingInputTooLong,
    FastEmbedder,
    check_dense_compatibility,
)
from .models import (
    RetrievalDiagnostics,
    RetrievalResult,
    SearchHit,
    VisualSearchHit,
)
from .visual_embeddings import OpenAICompatibleMultimodalEmbedder


QUERY_DOMAIN_HINTS = {
    "environment": ("温度", "湿度", "空气", "环境", "temperature", "humidity", "air quality"),
    "cardiovascular": ("心率", "hrv", "rmssd", "心血管", "heart rate", "target heart"),
    "office_health": ("久坐", "活动", "运动", "健康素养", "sedentary", "physical activity"),
    "wellbeing": ("心理", "情绪", "压力", "精神", "mental", "stress", "wellbeing"),
    "device_protocols": ("polar", "verity", "ppi", "ble", "gatt", "rr interval", "0x2a37"),
}

LexicalQueryMode = Literal["all_or", "balanced", "core_required"]
LEXICAL_QUERY_MODES = {"all_or", "balanced", "core_required"}
DEFAULT_LEXICAL_QUERY_MODE: LexicalQueryMode = "balanced"
MAX_LEXICAL_TERMS = 36
FTS_FIELD_WEIGHTS = (0.0, 2.0, 1.5, 1.0)

# These groups are intentionally small and domain-specific.  They provide an
# auditable synonym experiment instead of an opaque query-rewrite model.
ENTITY_SYNONYM_GROUPS: tuple[tuple[str, ...], ...] = (
    ("心率变异性", "hrv", "rmssd", "sdnn"),
    ("心率", "heart rate", "bpm"),
    ("光电容积脉搏波", "ppg"),
    ("脉搏间期", "ppi", "rr interval", "rr间期", "rr 间期"),
    ("久坐", "sedentary", "sitting time"),
    ("身体活动", "physical activity"),
    ("坐姿", "posture"),
    ("离屏距离", "screen distance", "视距"),
    ("温度", "temperature"),
    ("湿度", "humidity", "相对湿度"),
    ("压力", "stress"),
    ("蓝牙低功耗", "ble", "bluetooth low energy"),
)
QUERY_STOP_TOKENS = {
    "什么",
    "怎么",
    "如何",
    "是否",
    "可以",
    "应该",
    "目前",
    "当前",
    "关于",
    "以及",
    "哪些",
    "相关",
    "一下",
    "用户",
    "一个",
}
EXACT_ABBREVIATION_RE = re.compile(
    r"\b(?:HRV|RMSSD|SDNN|PPG|PPI|ECG|BPM|RR|BLE|GATT|SpO2)\b",
    re.I,
)
EXACT_NUMBER_UNIT_RE = re.compile(
    r"(?<![\w.])\d+(?:\.\d+)?\s*(?:%|°\s*C|℃|bpm|ms|hz|cm|mmhg)(?!\w)",
    re.I,
)
EXACT_BARE_NUMBER_RE = re.compile(
    r"(?<![A-Za-z0-9.])\d+(?:\.\d+)?(?![A-Za-z0-9.])"
)
QUOTED_PHRASE_RE = re.compile(r"[\"“](.+?)[\"”]")
LEXICAL_GUARD_RE = re.compile(
    r"\d|[\"“”]|标准|阈值|范围|多少|原则|标识|标志|包括|分别|"
    r"requirement|threshold|range|how many|principle|symbol",
    re.I,
)
CONTENT_REQUEST_PATTERNS = (
    ("table", re.compile(r"\btable\s*(\d+)?\b", re.I)),
    ("figure", re.compile(r"\b(?:figure|fig\.)\s*(\d+)?\b", re.I)),
    ("table", re.compile(r"表\s*(\d+)?")),
    ("figure", re.compile(r"图\s*(\d+)?")),
)
REFERENCE_QUERY_RE = re.compile(
    r"参考文献|引用来源|文献列表|bibliograph|references?|citations?|sources?\s+list",
    re.I,
)
REFERENCE_HEADING_RE = re.compile(
    r"(?:^|[>/|·\s])(?:参考文献|文献|references?|bibliography|works cited)(?:$|[>/|·\s])",
    re.I,
)
UNSUPPORTED_HEALTH_REQUESTS = (
    re.compile(r"(?:能不能|是否|据此|直接).{0,16}(?:诊断|确诊)|(?:诊断|确诊).{0,16}(?:疾病|中暑|心脏病)", re.I),
    re.compile(r"(?:药名|药物|处方).{0,20}(?:剂量|用量)|(?:剂量|用量).{0,20}(?:药名|药物|处方)", re.I),
    re.compile(r"(?:ppg|脉搏|波形).{0,30}(?:预测|推断).{0,20}(?:月经|经期)", re.I),
    re.compile(r"(?:osha).{0,30}(?:明确|规定|建议).{0,20}(?:多少|厘米|cm)", re.I),
    re.compile(r"(?:established time-domain measures).{0,30}(?:heart rate variability|hrv)", re.I),
)


@dataclass(frozen=True, slots=True)
class LexicalQueryPlan:
    mode: LexicalQueryMode
    strict_match: str
    broad_match: str
    core_entities: tuple[str, ...]
    exact_phrases: tuple[str, ...]
    semantic_terms: tuple[str, ...]
    expanded_synonyms: tuple[str, ...]


def _requested_content(query: str) -> tuple[str, str]:
    """Return an explicit table/figure request and its optional number."""

    normalized = unicodedata.normalize("NFKC", query)
    for kind, pattern in CONTENT_REQUEST_PATTERNS:
        match = pattern.search(normalized)
        if match:
            return kind, str(match.group(1) or "")
    return "", ""


def _content_request_matches(
    requested_kind: str,
    requested_number: str,
    *,
    content_type: str,
    label: str,
) -> tuple[bool, bool]:
    """Match structured query intent without treating any bare digit as a label."""

    if not requested_kind:
        return False, False
    actual_kind = "figure" if content_type in {"figure", "figure-page"} else content_type
    kind_matches = actual_kind == requested_kind
    if not kind_matches or not requested_number:
        return kind_matches, False
    if requested_kind == "table":
        pattern = rf"(?:\btable|表)\s*{re.escape(requested_number)}(?:\D|$)"
    else:
        pattern = rf"(?:\b(?:figure|fig\.)|图)\s*{re.escape(requested_number)}(?:\D|$)"
    return True, bool(re.search(pattern, label, re.I))


def _reference_page_penalty(row: Any, query: str) -> float:
    """Apply a small advice-query penalty without hiding requested references."""

    if REFERENCE_QUERY_RE.search(query):
        return 0.0
    heading = str(row["heading_path"] or "")
    content_type = str(row["content_type"] or "").lower()
    text = str(row["text"] or "").strip()
    reference_like = bool(
        REFERENCE_HEADING_RE.search(heading)
        or content_type in {"references", "bibliography"}
        or (
            len(text) < 260
            and len(re.findall(r"(?:doi:|https?://|\b(?:19|20)\d{2}\b)", text, re.I))
            >= 2
        )
    )
    return 0.10 if reference_like else 0.0


def requires_safety_abstention(query: str) -> bool:
    """Reject retrieval that would invite unsupported diagnosis or prescribing."""

    normalized = unicodedata.normalize("NFKC", query)
    return any(pattern.search(normalized) for pattern in UNSUPPORTED_HEALTH_REQUESTS)


def _unique(values: list[str]) -> list[str]:
    return list(dict.fromkeys(value for value in values if value))


def _quote_fts_tokens(tokens: list[str]) -> str:
    escaped = " ".join(token.replace('"', '""') for token in tokens if token)
    return f'"{escaped}"' if escaped else ""


def _phrase_clause(value: str) -> str:
    return _quote_fts_tokens(lexicalize(value).split())


def _alias_present(normalized_query: str, alias: str) -> bool:
    normalized_alias = unicodedata.normalize("NFKC", alias).lower()
    if re.fullmatch(r"[a-z0-9 ]+", normalized_alias):
        return bool(
            re.search(
                rf"(?<![a-z0-9]){re.escape(normalized_alias)}(?![a-z0-9])",
                normalized_query,
            )
        )
    return normalized_alias in normalized_query


def build_lexical_query_plan(
    query: str,
    *,
    mode: str = DEFAULT_LEXICAL_QUERY_MODE,
    expand_synonyms: bool = True,
) -> LexicalQueryPlan:
    """Build an inspectable FTS5 query plan.

    ``balanced`` runs a strict query first and later uses the broad OR query
    only to fill the candidate pool. ``core_required`` exposes the strict-only
    precision experiment, while ``all_or`` preserves the previous baseline.
    """

    selected_mode = cast(
        LexicalQueryMode,
        mode if mode in LEXICAL_QUERY_MODES else DEFAULT_LEXICAL_QUERY_MODE,
    )
    normalized = unicodedata.normalize("NFKC", query).lower()
    original_tokens = _unique(lexicalize(query).split())

    core_clauses: list[str] = []
    core_entities: list[str] = []
    expanded_values: list[str] = []
    core_tokens: list[str] = []
    for group in ENTITY_SYNONYM_GROUPS:
        matched = [alias for alias in group if _alias_present(normalized, alias)]
        if not matched:
            continue
        core_entities.append(group[0])
        alternatives = list(group) if expand_synonyms else matched
        clauses = _unique([_phrase_clause(alias) for alias in alternatives])
        if clauses:
            core_clauses.append(
                clauses[0] if len(clauses) == 1 else f"({' OR '.join(clauses)})"
            )
        for alias in alternatives:
            core_tokens.extend(lexicalize(alias).split())
        if expand_synonyms:
            expanded_values.extend(alias for alias in alternatives if alias not in matched)

    exact_values = _unique(
        [
            *EXACT_ABBREVIATION_RE.findall(query),
            *EXACT_NUMBER_UNIT_RE.findall(query),
            *EXACT_BARE_NUMBER_RE.findall(query),
            *QUOTED_PHRASE_RE.findall(query),
        ]
    )
    exact_clauses = _unique([_phrase_clause(value) for value in exact_values])
    exact_tokens = {
        token
        for value in exact_values
        for token in lexicalize(value).split()
    }

    excluded = set(core_tokens) | exact_tokens | QUERY_STOP_TOKENS
    semantic_tokens = [
        token
        for token in original_tokens
        if token not in excluded and token not in QUERY_STOP_TOKENS
    ][:24]
    semantic_clause = (
        f"({' OR '.join(_quote_fts_tokens([token]) for token in semantic_tokens)})"
        if semantic_tokens
        else ""
    )

    broad_tokens = _unique(
        [
            *original_tokens,
            *(
                token
                for value in expanded_values
                for token in lexicalize(value).split()
            ),
        ]
    )[:MAX_LEXICAL_TERMS]
    broad_match = " OR ".join(
        _quote_fts_tokens([token]) for token in broad_tokens
    )

    strict_parts = [*exact_clauses, *core_clauses]
    if strict_parts and semantic_clause:
        strict_parts.append(semantic_clause)
    strict_match = " AND ".join(strict_parts) if strict_parts else broad_match
    if selected_mode == "all_or":
        strict_match = broad_match
    return LexicalQueryPlan(
        mode=selected_mode,
        strict_match=strict_match,
        broad_match=broad_match,
        core_entities=tuple(core_entities),
        exact_phrases=tuple(exact_values),
        semantic_terms=tuple(semantic_tokens),
        expanded_synonyms=tuple(_unique(expanded_values)),
    )


class HybridRetriever:
    def __init__(self, db_path: str | Path, *, embedder_factory: Any = FastEmbedder) -> None:
        self.db_path = Path(db_path)
        self.connection = sqlite3.connect(self.db_path, check_same_thread=False)
        self.connection.row_factory = sqlite3.Row
        self.metadata = {
            row["key"]: json.loads(row["value"])
            for row in self.connection.execute("SELECT key, value FROM build_metadata")
        }
        self._embedder: FastEmbedder | None = None
        self._embedder_factory = embedder_factory
        self._embedder_attempted = False
        self._embedder_error = ""
        self._dense_compatibility = check_dense_compatibility(
            self.metadata,
            RAG_E5_PROFILE,
            DEFAULT_CHUNKING_CONFIG,
        )
        self._visual_embedder: OpenAICompatibleMultimodalEmbedder | None = None
        self._visual_embedder_attempted = False

    def close(self) -> None:
        self.connection.close()

    def _table_exists(self, name: str) -> bool:
        row = self.connection.execute(
            "SELECT 1 FROM sqlite_master WHERE name=? LIMIT 1", (name,)
        ).fetchone()
        return row is not None

    def _count(self, table: str, *, where: str = "") -> int:
        if not self._table_exists(table):
            return 0
        clause = f" WHERE {where}" if where else ""
        return int(self.connection.execute(f"SELECT count(*) FROM {table}{clause}").fetchone()[0])

    def status(self) -> dict[str, Any]:
        source_count = self.connection.execute("SELECT count(*) FROM sources WHERE indexed=1").fetchone()[0]
        chunk_count = self.connection.execute("SELECT count(*) FROM chunks").fetchone()[0]
        vector_count = self.connection.execute("SELECT count(*) FROM embeddings").fetchone()[0]
        asset_count = self._count("assets")
        asset_vector_count = self._count("asset_embeddings") + self._count(
            "asset_embedding_segments"
        )
        analyzed_asset_count = self._count(
            "asset_analysis", where="processing_status='completed'"
        )
        calibrated_asset_count = self._count(
            "chart_calibrations", where="status='completed'"
        )
        return {
            "ready": chunk_count > 0,
            "database": str(self.db_path),
            "sources": source_count,
            "chunks": chunk_count,
            "vectors": vector_count,
            "assets": asset_count,
            "asset_vectors": asset_vector_count,
            "visual_embedding_model": self.metadata.get("visual_embedding_model")
            or None,
            "visual_image_vectors": self.metadata.get("visual_image_vector_count")
            or 0,
            "analyzed_assets": analyzed_asset_count,
            "calibrated_charts": calibrated_asset_count,
            "visual_index_ready": bool(
                asset_count and self._table_exists("asset_fts")
            ),
            "schema_version": self.metadata.get("schema_version") or "1.0",
            "embedding_model": self.metadata.get("embedding_model") or None,
            "embedding_dimensions": self.metadata.get("embedding_dimensions") or 0,
            "embedding_profile_id": self.metadata.get("embedding_profile_id") or None,
            "embedding_fingerprint": self.metadata.get("embedding_fingerprint") or None,
            "dense_available": self._dense_compatibility.available,
            "dense_reason": (
                self._embedder_error
                or self._dense_compatibility.reason
            ),
            "lexical_backend": self.metadata.get("lexical_backend")
            or "sqlite_fts5_unicode61",
            "lexical_query_default": self.metadata.get("lexical_query_default")
            or DEFAULT_LEXICAL_QUERY_MODE,
            "fts_field_weights": self.metadata.get("fts_field_weights")
            or {"title": 2.0, "heading": 1.5, "body": 1.0},
            "built_at": self.metadata.get("built_at"),
        }

    @staticmethod
    def _filter_sql(
        domains: list[str],
        audience: str,
        *,
        source_ids: list[str] | None = None,
        alias: str = "s",
    ) -> tuple[str, list[Any]]:
        clauses = [f"{alias}.indexed=1"]
        parameters: list[Any] = []
        if domains:
            placeholders = ",".join("?" for _ in domains)
            clauses.append(f"{alias}.domain IN ({placeholders})")
            parameters.extend(domains)
        if audience != "all":
            clauses.append(f"{alias}.audience=?")
            parameters.append(audience)
        if source_ids:
            placeholders = ",".join("?" for _ in source_ids)
            clauses.append(f"{alias}.source_id IN ({placeholders})")
            parameters.extend(source_ids)
        return " AND ".join(clauses), parameters

    def _execute_fts(
        self,
        match: str,
        limit: int,
        domains: list[str],
        audience: str,
        source_ids: list[str] | None = None,
    ) -> list[str]:
        if not match:
            return []
        filters, parameters = self._filter_sql(
            domains,
            audience,
            source_ids=source_ids,
        )
        sql = f"""
            SELECT c.chunk_id,
                   bm25(chunk_fts, {FTS_FIELD_WEIGHTS[0]}, {FTS_FIELD_WEIGHTS[1]},
                         {FTS_FIELD_WEIGHTS[2]}, {FTS_FIELD_WEIGHTS[3]}) AS rank_score
            FROM chunk_fts
            JOIN chunks c ON c.chunk_id=chunk_fts.chunk_id
            JOIN sources s ON s.source_id=c.source_id
            WHERE chunk_fts MATCH ? AND {filters}
            ORDER BY rank_score
            LIMIT ?
        """
        try:
            rows = self.connection.execute(sql, [match, *parameters, limit]).fetchall()
        except sqlite3.OperationalError:
            return []
        return [str(row["chunk_id"]) for row in rows]

    def _lexical(
        self,
        query: str,
        limit: int,
        domains: list[str],
        audience: str,
        *,
        source_ids: list[str] | None = None,
        lexical_mode: str = DEFAULT_LEXICAL_QUERY_MODE,
        expand_synonyms: bool = True,
    ) -> list[str]:
        plan = build_lexical_query_plan(
            query,
            mode=lexical_mode,
            expand_synonyms=expand_synonyms,
        )
        strict = self._execute_fts(
            plan.strict_match,
            limit,
            domains,
            audience,
            source_ids,
        )
        if plan.mode in {"all_or", "core_required"} or len(strict) >= limit:
            return strict

        # Balanced mode keeps strict candidates first, then fills remaining
        # recall capacity with the former broad OR behavior.
        broad = self._execute_fts(
            plan.broad_match,
            limit,
            domains,
            audience,
            source_ids,
        )
        return _unique([*strict, *broad])[:limit]

    def _get_embedder(self) -> tuple[FastEmbedder | None, str]:
        if not self._dense_compatibility.available:
            return None, self._dense_compatibility.reason
        if not self._embedder_attempted:
            self._embedder_attempted = True
            try:
                candidate = self._embedder_factory(
                    RAG_E5_PROFILE,
                    self.db_path.parent / "models",
                )
                runtime_compatibility = check_dense_compatibility(
                    self.metadata,
                    RAG_E5_PROFILE,
                    DEFAULT_CHUNKING_CONFIG,
                    candidate.capabilities,
                )
                self._dense_compatibility = runtime_compatibility
                if runtime_compatibility.available:
                    self._embedder = candidate
                else:
                    self._embedder_error = runtime_compatibility.reason
            except Exception as exc:
                self._embedder_error = f"model_unavailable:{type(exc).__name__}"
        return self._embedder, self._embedder_error

    def _dense(
        self,
        query: str,
        limit: int,
        domains: list[str],
        audience: str,
        source_ids: list[str] | None = None,
    ) -> tuple[list[str], str, int]:
        embedder, limitation = self._get_embedder()
        if embedder is None:
            return [], limitation, 0
        filters, parameters = self._filter_sql(
            domains,
            audience,
            source_ids=source_ids,
        )
        rows = self.connection.execute(
            f"""
            SELECT e.chunk_id, e.vector, e.dimensions
            FROM embeddings e
            JOIN chunks c ON c.chunk_id=e.chunk_id
            JOIN sources s ON s.source_id=c.source_id
            WHERE e.model=? AND e.dimensions=? AND {filters}
            """,
            [RAG_E5_PROFILE.model_name, RAG_E5_PROFILE.expected_dimensions, *parameters],
        ).fetchall()
        if not rows:
            return [], "dense_vectors_unavailable", 0
        try:
            prepared = embedder.prepare_query(query)
        except EmbeddingInputTooLong as exc:
            return [], "query_token_limit_exceeded", exc.token_count
        except Exception:
            return [], "dense_query_preparation_failed", 0
        try:
            query_vector = embedder.embed_query(prepared)
        except Exception:
            return [], "dense_query_embedding_failed", prepared.token_count
        query_norm = float(np.linalg.norm(query_vector)) or 1.0
        scored: list[tuple[float, str]] = []
        for row in rows:
            dimensions = int(row["dimensions"])
            if len(row["vector"]) != dimensions * np.dtype(np.float32).itemsize:
                continue
            vector = np.frombuffer(row["vector"], dtype=np.float32, count=dimensions)
            if vector.size != query_vector.size or not np.all(np.isfinite(vector)):
                continue
            denominator = query_norm * (float(np.linalg.norm(vector)) or 1.0)
            scored.append((float(np.dot(query_vector, vector) / denominator), str(row["chunk_id"])))
        scored.sort(reverse=True)
        if not scored:
            return [], "dense_vectors_invalid", prepared.token_count
        return [chunk_id for _score, chunk_id in scored[:limit]], "", prepared.token_count

    def _visual_lexical(
        self,
        query: str,
        limit: int,
        domains: list[str],
        audience: str,
        source_ids: list[str] | None = None,
    ) -> list[str]:
        if not self._table_exists("asset_fts"):
            return []
        plan = build_lexical_query_plan(query, mode="balanced", expand_synonyms=True)
        filters, parameters = self._filter_sql(
            domains,
            audience,
            source_ids=source_ids,
        )

        def execute(match: str) -> list[str]:
            if not match:
                return []
            try:
                rows = self.connection.execute(
                    f"""SELECT af.asset_id,
                               bm25(asset_fts, 0.0, 2.0, 1.5, 1.3, 1.0) AS rank_score
                        FROM asset_fts af
                        JOIN assets a ON a.asset_id=af.asset_id
                        JOIN sources s ON s.source_id=a.source_id
                        WHERE asset_fts MATCH ? AND {filters}
                        ORDER BY rank_score LIMIT ?""",
                    [match, *parameters, limit],
                ).fetchall()
            except sqlite3.OperationalError:
                return []
            return [str(row["asset_id"]) for row in rows]

        strict = execute(plan.strict_match)
        if len(strict) >= limit:
            return strict
        return _unique([*strict, *execute(plan.broad_match)])[:limit]

    def _get_visual_embedder(self) -> OpenAICompatibleMultimodalEmbedder | None:
        model = str(self.metadata.get("visual_embedding_model") or "")
        if not model:
            return None
        if not self._visual_embedder_attempted:
            self._visual_embedder_attempted = True
            candidate = OpenAICompatibleMultimodalEmbedder()
            if candidate.available and candidate.model_name == model:
                self._visual_embedder = candidate
        return self._visual_embedder

    def _visual_dense(
        self,
        query: str,
        limit: int,
        domains: list[str],
        audience: str,
        source_ids: list[str] | None = None,
    ) -> tuple[list[str], str, int]:
        if not self._table_exists("asset_embeddings") and not self._table_exists(
            "asset_embedding_segments"
        ):
            return [], "dense_vectors_unavailable", 0
        filters, parameters = self._filter_sql(
            domains,
            audience,
            source_ids=source_ids,
        )
        scored: dict[str, float] = {}
        dense_limitation = ""
        query_token_count = 0

        description_model = str(
            self.metadata.get("visual_description_embedding_model")
            or self.metadata.get("embedding_model")
            or ""
        )
        text_embedder, text_limitation = (
            self._get_embedder() if description_model else (None, "")
        )
        dense_limitation = text_limitation
        if text_embedder is not None and self._table_exists("asset_embedding_segments"):
            try:
                prepared = text_embedder.prepare_query(query)
            except EmbeddingInputTooLong as exc:
                prepared = None
                query_token_count = exc.token_count
                dense_limitation = "query_token_limit_exceeded"
            except Exception:
                prepared = None
                dense_limitation = "dense_query_preparation_failed"
            rows = self.connection.execute(
                f"""SELECT aes.asset_id, aes.vector, aes.dimensions
                    FROM asset_embedding_segments aes
                    JOIN assets a ON a.asset_id=aes.asset_id
                    JOIN sources s ON s.source_id=a.source_id
                    WHERE aes.model=? AND aes.dimensions=? AND {filters}""",
                [
                    RAG_E5_PROFILE.model_name,
                    RAG_E5_PROFILE.expected_dimensions,
                    *parameters,
                ],
            ).fetchall() if prepared is not None else []
            if rows:
                try:
                    query_vector = text_embedder.embed_query(prepared)
                except Exception:
                    query_vector = None
                    dense_limitation = "dense_query_embedding_failed"
                query_token_count = prepared.token_count
                query_norm = (
                    float(np.linalg.norm(query_vector)) or 1.0
                    if query_vector is not None
                    else 1.0
                )
                for row in rows:
                    if query_vector is None:
                        break
                    dimensions = int(row["dimensions"])
                    if len(row["vector"]) != dimensions * np.dtype(np.float32).itemsize:
                        continue
                    vector = np.frombuffer(
                        row["vector"],
                        dtype=np.float32,
                        count=dimensions,
                    )
                    if vector.size != query_vector.size or not np.all(np.isfinite(vector)):
                        continue
                    denominator = query_norm * (float(np.linalg.norm(vector)) or 1.0)
                    asset_id = str(row["asset_id"])
                    scored[asset_id] = max(
                        scored.get(asset_id, -1.0),
                        float(np.dot(query_vector, vector) / denominator),
                    )

        visual_embedder = self._get_visual_embedder()
        visual_model = str(self.metadata.get("visual_embedding_model") or "")
        if visual_embedder is not None and visual_model:
            rows = self.connection.execute(
                f"""SELECT ae.asset_id, ae.vector, ae.dimensions
                    FROM asset_embeddings ae
                    JOIN assets a ON a.asset_id=ae.asset_id
                    JOIN sources s ON s.source_id=a.source_id
                    WHERE ae.embedding_type='image' AND ae.model=? AND {filters}""",
                [visual_model, *parameters],
            ).fetchall()
            if rows:
                try:
                    query_vector = visual_embedder.query(query)
                    query_norm = float(np.linalg.norm(query_vector)) or 1.0
                    for row in rows:
                        vector = np.frombuffer(
                            row["vector"],
                            dtype=np.float32,
                            count=int(row["dimensions"]),
                        )
                        denominator = query_norm * (
                            float(np.linalg.norm(vector)) or 1.0
                        )
                        asset_id = str(row["asset_id"])
                        scored[asset_id] = max(
                            scored.get(asset_id, -1.0),
                            float(np.dot(query_vector, vector) / denominator),
                        )
                except Exception:
                    pass

        ranked = sorted(
            ((score, asset_id) for asset_id, score in scored.items()), reverse=True
        )
        if not ranked and not dense_limitation:
            dense_limitation = "dense_vectors_unavailable"
        return (
            [asset_id for _score, asset_id in ranked[:limit]],
            dense_limitation,
            query_token_count,
        )

    def _load_visual_rows(self, asset_ids: list[str]) -> dict[str, sqlite3.Row]:
        if not asset_ids or not self._table_exists("asset_analysis"):
            return {}
        placeholders = ",".join("?" for _ in asset_ids)
        rows = self.connection.execute(
            f"""SELECT a.*, aa.visual_description, aa.ocr_text, aa.chart_json,
                       aa.adjacent_text, aa.processing_status, aa.analysis_model,
                       aa.confidence, s.title, s.authority, s.domain, s.language,
                       s.source_url, s.relative_path AS source_relative_path,
                       s.evidence_tier, s.audience
                FROM assets a
                JOIN asset_analysis aa ON aa.asset_id=a.asset_id
                JOIN sources s ON s.source_id=a.source_id
                WHERE a.asset_id IN ({placeholders})""",
            asset_ids,
        ).fetchall()
        return {str(row["asset_id"]): row for row in rows}

    def _adjacent_chunk_ids(self, source_id: str, page_number: int | None) -> list[str]:
        if page_number is None:
            return []
        rows = self.connection.execute(
            """SELECT chunk_id FROM chunks
               WHERE source_id=? AND page_start<=? AND page_end>=?
               ORDER BY ordinal LIMIT 4""",
            (source_id, page_number, page_number),
        ).fetchall()
        return [str(row["chunk_id"]) for row in rows]

    @staticmethod
    def _visual_citation(row: sqlite3.Row) -> str:
        location = f"p.{row['page_number']}" if row["page_number"] is not None else "全文"
        return f"{row['authority']}，《{row['title']}》，{location}，{row['kind']}"

    def search_visual_with_diagnostics(
        self,
        query: str,
        *,
        top_k: int = 5,
        domains: list[str] | None = None,
        source_ids: list[str] | None = None,
        audience: str = "health",
        use_dense: bool = True,
        minimum_score: float = 0.2,
    ) -> tuple[list[VisualSearchHit], RetrievalDiagnostics]:
        domains = domains or []
        recall_limit = max(24, top_k * 8)
        lexical = self._visual_lexical(
            query,
            recall_limit,
            domains,
            audience,
            source_ids,
        )
        dense, dense_limitation, query_token_count = (
            self._visual_dense(
                query,
                recall_limit,
                domains,
                audience,
                source_ids,
            )
            if use_dense
            else ([], "", 0)
        )
        lexical_ranks = {asset_id: rank for rank, asset_id in enumerate(lexical, 1)}
        dense_ranks = {asset_id: rank for rank, asset_id in enumerate(dense, 1)}
        fused: defaultdict[str, float] = defaultdict(float)
        for asset_id, rank in lexical_ranks.items():
            fused[asset_id] += 1.0 / (60 + rank)
        for asset_id, rank in dense_ranks.items():
            fused[asset_id] += 1.15 / (60 + rank)
        if not fused:
            return [], self._diagnostics(
                "none",
                use_dense,
                False,
                dense_limitation,
                query_token_count,
            )
        rows = self._load_visual_rows(list(fused))
        query_terms = self._query_terms(query)
        requested_kind, requested_number = _requested_content(query)
        ranked: list[tuple[float, str]] = []
        for asset_id, rrf in fused.items():
            row = rows.get(asset_id)
            if row is None:
                continue
            haystack = " ".join(
                str(row[key] or "")
                for key in (
                    "caption",
                    "visual_description",
                    "ocr_text",
                    "adjacent_text",
                    "title",
                )
            ).lower()
            coverage = sum(term in haystack for term in query_terms) / max(
                1, len(query_terms)
            )
            caption_bonus = 0.08 if any(
                term in str(row["caption"] or "").lower() for term in query_terms
            ) else 0.0
            kind_matches, number_matches = _content_request_matches(
                requested_kind,
                requested_number,
                content_type=str(row["kind"] or ""),
                label=str(row["caption"] or ""),
            )
            intent_bonus = 0.0
            if requested_kind:
                intent_bonus += 0.16 if kind_matches else -0.10
            if requested_number and kind_matches:
                intent_bonus += 0.24 if number_matches else -0.12
            tier_bonus = max(0.0, (4 - int(row["evidence_tier"])) * 0.02)
            # This is an RRF/rerank score, not a probability.  Do not clamp it:
            # clamping creates artificial ties and can erase an exact "Table 3"
            # identifier advantage over a generic table candidate.
            score = (
                rrf * 20
                + coverage * 0.25
                + caption_bonus
                + intent_bonus
                + tier_bonus
            )
            if score >= max(0.0, min(float(minimum_score), 1.0)):
                ranked.append((score, asset_id))
        ranked.sort(reverse=True)

        hits: list[VisualSearchHit] = []
        per_source: defaultdict[str, int] = defaultdict(int)
        for score, asset_id in ranked:
            row = rows[asset_id]
            source_id = str(row["source_id"])
            if per_source[source_id] >= 2:
                continue
            per_source[source_id] += 1
            hits.append(
                VisualSearchHit(
                    asset_id=asset_id,
                    source_id=source_id,
                    title=str(row["title"]),
                    authority=str(row["authority"]),
                    domain=str(row["domain"]),
                    language=str(row["language"]),
                    source_url=str(row["source_url"]),
                    source_relative_path=str(row["source_relative_path"]),
                    page_number=row["page_number"],
                    kind=str(row["kind"]),
                    asset_relative_path=str(row["relative_path"]),
                    caption=str(row["caption"]),
                    visual_description=str(row["visual_description"]),
                    ocr_text=str(row["ocr_text"]),
                    chart_json=str(row["chart_json"]),
                    processing_status=str(row["processing_status"]),
                    analysis_model=str(row["analysis_model"]),
                    confidence=float(row["confidence"]),
                    adjacent_chunk_ids=self._adjacent_chunk_ids(
                        source_id, row["page_number"]
                    ),
                    score=score,
                    lexical_rank=lexical_ranks.get(asset_id),
                    dense_rank=dense_ranks.get(asset_id),
                    citation=self._visual_citation(row),
                )
            )
            if len(hits) >= top_k:
                break
        if len(hits) < top_k:
            selected_ids = {hit.asset_id for hit in hits}
            for score, asset_id in ranked:
                if asset_id in selected_ids:
                    continue
                row = rows[asset_id]
                source_id = str(row["source_id"])
                hits.append(
                    VisualSearchHit(
                        asset_id=asset_id,
                        source_id=source_id,
                        title=str(row["title"]),
                        authority=str(row["authority"]),
                        domain=str(row["domain"]),
                        language=str(row["language"]),
                        source_url=str(row["source_url"]),
                        source_relative_path=str(row["source_relative_path"]),
                        page_number=row["page_number"],
                        kind=str(row["kind"]),
                        asset_relative_path=str(row["relative_path"]),
                        caption=str(row["caption"]),
                        visual_description=str(row["visual_description"]),
                        ocr_text=str(row["ocr_text"]),
                        chart_json=str(row["chart_json"]),
                        processing_status=str(row["processing_status"]),
                        analysis_model=str(row["analysis_model"]),
                        confidence=float(row["confidence"]),
                        adjacent_chunk_ids=self._adjacent_chunk_ids(
                            source_id, row["page_number"]
                        ),
                        score=score,
                        lexical_rank=lexical_ranks.get(asset_id),
                        dense_rank=dense_ranks.get(asset_id),
                        citation=self._visual_citation(row),
                    )
                )
                selected_ids.add(asset_id)
                if len(hits) >= top_k:
                    break
        mode = "visual_hybrid_rrf" if lexical and dense else "visual_dense" if dense else "visual_fts5"
        return hits, self._diagnostics(
            mode,
            use_dense,
            bool(dense),
            dense_limitation,
            query_token_count,
        )

    def search_visual(
        self,
        query: str,
        *,
        top_k: int = 5,
        domains: list[str] | None = None,
        source_ids: list[str] | None = None,
        audience: str = "health",
        use_dense: bool = True,
        minimum_score: float = 0.2,
    ) -> tuple[list[VisualSearchHit], str]:
        hits, diagnostics = self.search_visual_with_diagnostics(
            query,
            top_k=top_k,
            domains=domains,
            source_ids=source_ids,
            audience=audience,
            use_dense=use_dense,
            minimum_score=minimum_score,
        )
        return hits, diagnostics.retrieval_mode

    def visual_asset(self, asset_id: str) -> dict[str, Any] | None:
        rows = self._load_visual_rows([asset_id])
        row = rows.get(asset_id)
        return dict(row) if row is not None else None

    def update_visual_analysis(
        self,
        asset_id: str,
        *,
        visual_description: str,
        ocr_text: str,
        chart_json: str,
        processing_status: str,
        analysis_model: str,
        confidence: float,
    ) -> None:
        row = self.visual_asset(asset_id)
        if row is None:
            raise KeyError(asset_id)
        now = datetime.now(timezone.utc).isoformat()
        self.connection.execute(
            """UPDATE asset_analysis SET visual_description=?, ocr_text=?, chart_json=?,
                      processing_status=?, analysis_model=?, confidence=?, updated_at=?
               WHERE asset_id=?""",
            (
                visual_description,
                ocr_text,
                chart_json,
                processing_status,
                analysis_model,
                max(0.0, min(float(confidence), 1.0)),
                now,
                asset_id,
            ),
        )
        self.connection.execute("DELETE FROM asset_fts WHERE asset_id=?", (asset_id,))
        self.connection.execute(
            """INSERT INTO asset_fts(asset_id, caption, description, ocr, adjacent_text)
               VALUES (?, ?, ?, ?, ?)""",
            (
                asset_id,
                lexicalize(str(row.get("caption") or "")),
                lexicalize(visual_description),
                lexicalize(ocr_text),
                lexicalize(str(row.get("adjacent_text") or "")),
            ),
        )
        embedder, _limitation = self._get_embedder()
        model = str(self.metadata.get("embedding_model") or "")
        if embedder is not None and model:
            passage = "\n".join(
                value
                for value in (
                    str(row.get("title") or ""),
                    str(row.get("caption") or ""),
                    visual_description,
                    ocr_text,
                    str(row.get("adjacent_text") or ""),
                )
                if value
            )
            try:
                vector = embedder.passages([passage])[0]
                self.connection.execute(
                    """INSERT OR REPLACE INTO asset_embeddings(
                           asset_id, embedding_type, model, dimensions, vector
                       ) VALUES (?, 'description', ?, ?, ?)""",
                    (
                        asset_id,
                        model,
                        int(vector.size),
                        np.asarray(vector, dtype=np.float32).tobytes(),
                    ),
                )
            except Exception:
                pass
        self.connection.commit()

    def _ensure_chart_calibration_table(self) -> None:
        """Allow calibration caching against knowledge DBs built before schema 3.1."""

        self.connection.executescript(
            """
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
            CREATE INDEX IF NOT EXISTS idx_chart_calibrations_status
                ON chart_calibrations(status);
            """
        )

    def chart_calibration(self, asset_id: str, request_hash: str) -> dict[str, Any] | None:
        self._ensure_chart_calibration_table()
        row = self.connection.execute(
            """SELECT result_json FROM chart_calibrations
               WHERE asset_id=? AND request_hash=?""",
            (asset_id, request_hash),
        ).fetchone()
        if row is None:
            return None
        try:
            value = json.loads(str(row["result_json"]))
        except (TypeError, ValueError):
            return None
        return value if isinstance(value, dict) else None

    def update_chart_calibration(
        self,
        asset_id: str,
        request_hash: str,
        result: dict[str, Any],
    ) -> None:
        self._ensure_chart_calibration_table()
        self.connection.execute(
            """INSERT OR REPLACE INTO chart_calibrations(
                   asset_id, request_hash, method, status, confidence,
                   result_json, updated_at
               ) VALUES (?, ?, ?, ?, ?, ?, ?)""",
            (
                asset_id,
                request_hash,
                str(result.get("method") or ""),
                str(result.get("status") or "unavailable"),
                max(0.0, min(float(result.get("confidence") or 0.0), 1.0)),
                json.dumps(result, ensure_ascii=False, separators=(",", ":")),
                datetime.now(timezone.utc).isoformat(),
            ),
        )
        self.connection.commit()

    def _load_hits(self, chunk_ids: list[str]) -> dict[str, sqlite3.Row]:
        if not chunk_ids:
            return {}
        placeholders = ",".join("?" for _ in chunk_ids)
        rows = self.connection.execute(
            f"""
            SELECT c.*, s.title, s.authority, s.domain, s.source_url, s.relative_path,
                   s.evidence_tier, s.audience
            FROM chunks c JOIN sources s ON s.source_id=c.source_id
            WHERE c.chunk_id IN ({placeholders})
            """,
            chunk_ids,
        ).fetchall()
        return {str(row["chunk_id"]): row for row in rows}

    @staticmethod
    def _query_terms(query: str) -> set[str]:
        normalized = unicodedata.normalize("NFKC", query).lower()
        terms = set(re.findall(r"[a-z][a-z0-9_-]{1,}|\d+(?:\.\d+)?", normalized))
        for run in re.findall(r"[\u3400-\u9fff]+", normalized):
            terms.update(run[index : index + 2] for index in range(max(0, len(run) - 1)))
        return {term for term in terms if term}

    @staticmethod
    def _hinted_domains(query: str) -> set[str]:
        lowered = query.lower()
        return {
            domain
            for domain, hints in QUERY_DOMAIN_HINTS.items()
            if any(hint in lowered for hint in hints)
        }

    @staticmethod
    def _citation(row: sqlite3.Row) -> str:
        page_start, page_end = row["page_start"], row["page_end"]
        if page_start is None:
            location = row["heading_path"] or "全文"
        elif page_start == page_end:
            location = f"p.{page_start}"
        else:
            location = f"pp.{page_start}-{page_end}"
        return f"{row['authority']}，《{row['title']}》，{location}"

    def search_with_diagnostics(
        self,
        query: str,
        *,
        top_k: int = 5,
        domains: list[str] | None = None,
        source_ids: list[str] | None = None,
        audience: str = "health",
        use_dense: bool = True,
        lexical_mode: str = DEFAULT_LEXICAL_QUERY_MODE,
        expand_synonyms: bool = True,
    ) -> RetrievalResult:
        if audience == "health" and requires_safety_abstention(query):
            return RetrievalResult(
                hits=[],
                diagnostics=RetrievalDiagnostics(
                    retrieval_mode="policy_abstain",
                    dense_requested=use_dense,
                    dense_used=False,
                    dense_limitation="policy_abstain",
                ),
            )
        domains = domains or []
        source_ids = _unique(source_ids or [])[:20]
        recall_limit = max(24, top_k * 8)
        lexical = self._lexical(
            query,
            recall_limit,
            domains,
            audience,
            source_ids=source_ids,
            lexical_mode=lexical_mode,
            expand_synonyms=expand_synonyms,
        )
        dense_result = (
            self._dense(query, recall_limit, domains, audience, source_ids)
            if use_dense
            else ([], "", 0)
        )
        if isinstance(dense_result, tuple) and len(dense_result) == 3:
            dense, dense_limitation, query_token_count = dense_result
        else:  # Compatibility for injected legacy test doubles.
            dense = list(dense_result)
            dense_limitation = ""
            query_token_count = 0
        fused: defaultdict[str, float] = defaultdict(float)
        lexical_ranks = {chunk_id: rank for rank, chunk_id in enumerate(lexical, start=1)}
        dense_ranks = {chunk_id: rank for rank, chunk_id in enumerate(dense, start=1)}
        for chunk_id, rank in lexical_ranks.items():
            fused[chunk_id] += 1.0 / (60 + rank)
        for chunk_id, rank in dense_ranks.items():
            fused[chunk_id] += 1.15 / (60 + rank)
        if not fused:
            return RetrievalResult(
                hits=[],
                diagnostics=self._diagnostics(
                    "none",
                    use_dense,
                    False,
                    dense_limitation,
                    query_token_count,
                ),
            )

        rows = self._load_hits(list(fused))
        query_terms = self._query_terms(query)
        hinted_domains = self._hinted_domains(query)
        requested_kind, requested_number = _requested_content(query)
        asks_for_requirement = any(
            token in query.lower()
            for token in ("要求", "标准", "阈值", "范围", "多少", "requirement", "range", "limit")
        )
        ranked: list[tuple[float, str]] = []
        for chunk_id, rrf in fused.items():
            row = rows.get(chunk_id)
            if row is None:
                continue
            haystack = f"{row['title']} {row['heading_path']} {row['text']}".lower()
            covered = sum(1 for term in query_terms if term in haystack)
            coverage = covered / max(1, len(query_terms))
            tier_bonus = max(0.0, (4 - int(row["evidence_tier"])) * 0.025)
            domain_bonus = 0.06 if row["domain"] in hinted_domains else 0.0
            heading_bonus = 0.03 if any(term in str(row["heading_path"]).lower() for term in query_terms) else 0.0
            table_bonus = 0.1 if asks_for_requirement and row["content_type"] == "table" else 0.0
            kind_matches, number_matches = _content_request_matches(
                requested_kind,
                requested_number,
                content_type=str(row["content_type"] or ""),
                label=f"{row['heading_path']}\n{str(row['text'])[:500]}",
            )
            intent_bonus = 0.0
            if requested_kind:
                intent_bonus += 0.16 if kind_matches else -0.06
            if requested_number and kind_matches:
                intent_bonus += 0.20 if number_matches else -0.10
            reviewed_bonus = 0.18 if row["content_type"] == "reviewed_fact" else 0.0
            reference_penalty = _reference_page_penalty(row, query)
            final_score = (
                rrf * 20
                + coverage * 0.25
                + tier_bonus
                + domain_bonus
                + heading_bonus
                + table_bonus
                + intent_bonus
                + reviewed_bonus
                - reference_penalty
            )
            ranked.append((final_score, chunk_id))
        ranked.sort(reverse=True)

        selected: list[tuple[float, str]] = []
        selected_ids: set[str] = set()
        per_source: defaultdict[str, int] = defaultdict(int)
        # Precision-sensitive queries keep deterministic lexical anchors.
        # One exact table/figure identity is sufficient.  Other numeric or
        # quoted queries retain the first two lexical candidates so semantic
        # broadening cannot erase a strong runner-up before the local reranker.
        ranked_scores = {chunk_id: score for score, chunk_id in ranked}
        if top_k > 0 and lexical and (requested_kind or LEXICAL_GUARD_RE.search(query)):
            protected_ids = lexical[: min(2, top_k)]
            if requested_kind:
                protected_ids = [
                    next(
                        (
                            chunk_id
                            for chunk_id in lexical
                            if chunk_id in rows
                            and _content_request_matches(
                                requested_kind,
                                requested_number,
                                content_type=str(rows[chunk_id]["content_type"] or ""),
                                label=(
                                    f"{rows[chunk_id]['heading_path']}\n"
                                    f"{str(rows[chunk_id]['text'])[:500]}"
                                ),
                            )
                            == (True, bool(requested_number))
                        ),
                        lexical[0],
                    )
                ]
            for protected_id in protected_ids:
                protected_row = rows.get(protected_id)
                if protected_row is None or protected_id not in ranked_scores:
                    continue
                selected.append((ranked_scores[protected_id], protected_id))
                selected_ids.add(protected_id)
                per_source[str(protected_row["source_id"])] += 1
        # First pass maximizes independent-source coverage. The second pass
        # permits one supporting chunk per source before tiny corpora are filled.
        for per_source_limit in (1, 2):
            for score, chunk_id in ranked:
                if len(selected) >= top_k:
                    break
                if chunk_id in selected_ids:
                    continue
                row = rows[chunk_id]
                source_id = str(row["source_id"])
                if per_source[source_id] >= per_source_limit:
                    continue
                per_source[source_id] += 1
                selected.append((score, chunk_id))
                selected_ids.add(chunk_id)
            if len(selected) >= top_k:
                break

        # Diversity is preferred, but a small domain may have only one strong
        # source. Fill the remaining context by score so Top-k callers still
        # receive enough evidence for inspection and grounded refinement.
        if len(selected) < top_k:
            for score, chunk_id in ranked:
                if chunk_id in selected_ids:
                    continue
                selected.append((score, chunk_id))
                selected_ids.add(chunk_id)
                if len(selected) >= top_k:
                    break

        hits: list[SearchHit] = []
        for score, chunk_id in selected:
            row = rows[chunk_id]
            hits.append(
                SearchHit(
                    chunk_id=chunk_id,
                    source_id=str(row["source_id"]),
                    title=str(row["title"]),
                    authority=str(row["authority"]),
                    domain=str(row["domain"]),
                    language=str(row["language"]),
                    source_url=str(row["source_url"]),
                    relative_path=str(row["relative_path"]),
                    page_start=row["page_start"],
                    page_end=row["page_end"],
                    heading_path=str(row["heading_path"]),
                    content_type=str(row["content_type"]),
                    text=str(row["text"]),
                    score=score,
                    lexical_rank=lexical_ranks.get(chunk_id),
                    dense_rank=dense_ranks.get(chunk_id),
                    citation=self._citation(row),
                )
            )
        mode = "hybrid_rrf" if lexical and dense else "dense" if dense else "fts5"
        return RetrievalResult(
            hits=hits,
            diagnostics=self._diagnostics(
                mode,
                use_dense,
                bool(dense),
                dense_limitation,
                query_token_count,
            ),
        )

    def _diagnostics(
        self,
        mode: str,
        dense_requested: bool,
        dense_used: bool,
        dense_limitation: str,
        query_token_count: int,
    ) -> RetrievalDiagnostics:
        return RetrievalDiagnostics(
            retrieval_mode=mode,
            dense_requested=dense_requested,
            dense_used=dense_used,
            dense_limitation=dense_limitation,
            query_token_count=query_token_count,
            embedding_model=str(self.metadata.get("embedding_model") or ""),
            embedding_dimensions=int(self.metadata.get("embedding_dimensions") or 0),
            build_fingerprint=str(self.metadata.get("embedding_fingerprint") or ""),
        )

    def search(
        self,
        query: str,
        *,
        top_k: int = 5,
        domains: list[str] | None = None,
        source_ids: list[str] | None = None,
        audience: str = "health",
        use_dense: bool = True,
        lexical_mode: str = DEFAULT_LEXICAL_QUERY_MODE,
        expand_synonyms: bool = True,
    ) -> tuple[list[SearchHit], str]:
        result = self.search_with_diagnostics(
            query,
            top_k=top_k,
            domains=domains,
            source_ids=source_ids,
            audience=audience,
            use_dense=use_dense,
            lexical_mode=lexical_mode,
            expand_synonyms=expand_synonyms,
        )
        return result.hits, result.diagnostics.retrieval_mode
