"""Hybrid FTS + dense retrieval, RRF fusion and lightweight local reranking."""

from __future__ import annotations

import json
import math
import re
import sqlite3
import unicodedata
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal, cast

import numpy as np

from .chunking import lexicalize
from .embeddings import FastEmbedder
from .models import SearchHit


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
QUOTED_PHRASE_RE = re.compile(r"[\"“](.+?)[\"”]")


@dataclass(frozen=True, slots=True)
class LexicalQueryPlan:
    mode: LexicalQueryMode
    strict_match: str
    broad_match: str
    core_entities: tuple[str, ...]
    exact_phrases: tuple[str, ...]
    semantic_terms: tuple[str, ...]
    expanded_synonyms: tuple[str, ...]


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
    def __init__(self, db_path: str | Path) -> None:
        self.db_path = Path(db_path)
        self.connection = sqlite3.connect(self.db_path, check_same_thread=False)
        self.connection.row_factory = sqlite3.Row
        self.metadata = {
            row["key"]: json.loads(row["value"])
            for row in self.connection.execute("SELECT key, value FROM build_metadata")
        }
        self._embedder: FastEmbedder | None = None

    def close(self) -> None:
        self.connection.close()

    def status(self) -> dict[str, Any]:
        source_count = self.connection.execute("SELECT count(*) FROM sources WHERE indexed=1").fetchone()[0]
        chunk_count = self.connection.execute("SELECT count(*) FROM chunks").fetchone()[0]
        vector_count = self.connection.execute("SELECT count(*) FROM embeddings").fetchone()[0]
        asset_count = self.connection.execute("SELECT count(*) FROM assets").fetchone()[0]
        return {
            "ready": chunk_count > 0,
            "database": str(self.db_path),
            "sources": source_count,
            "chunks": chunk_count,
            "vectors": vector_count,
            "assets": asset_count,
            "schema_version": self.metadata.get("schema_version") or "1.0",
            "embedding_model": self.metadata.get("embedding_model") or None,
            "lexical_backend": self.metadata.get("lexical_backend")
            or "sqlite_fts5_unicode61",
            "lexical_query_default": self.metadata.get("lexical_query_default")
            or DEFAULT_LEXICAL_QUERY_MODE,
            "fts_field_weights": self.metadata.get("fts_field_weights")
            or {"title": 2.0, "heading": 1.5, "body": 1.0},
            "built_at": self.metadata.get("built_at"),
        }

    @staticmethod
    def _filter_sql(domains: list[str], audience: str, alias: str = "s") -> tuple[str, list[Any]]:
        clauses = [f"{alias}.indexed=1"]
        parameters: list[Any] = []
        if domains:
            placeholders = ",".join("?" for _ in domains)
            clauses.append(f"{alias}.domain IN ({placeholders})")
            parameters.extend(domains)
        if audience != "all":
            clauses.append(f"{alias}.audience=?")
            parameters.append(audience)
        return " AND ".join(clauses), parameters

    def _execute_fts(
        self,
        match: str,
        limit: int,
        domains: list[str],
        audience: str,
    ) -> list[str]:
        if not match:
            return []
        filters, parameters = self._filter_sql(domains, audience)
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
        )
        return _unique([*strict, *broad])[:limit]

    def _get_embedder(self) -> FastEmbedder | None:
        model = str(self.metadata.get("embedding_model") or "")
        if not model:
            return None
        if self._embedder is None:
            self._embedder = FastEmbedder(model, self.db_path.parent / "models")
        return self._embedder

    def _dense(
        self,
        query: str,
        limit: int,
        domains: list[str],
        audience: str,
    ) -> list[str]:
        embedder = self._get_embedder()
        if embedder is None:
            return []
        filters, parameters = self._filter_sql(domains, audience)
        rows = self.connection.execute(
            f"""
            SELECT e.chunk_id, e.vector, e.dimensions
            FROM embeddings e
            JOIN chunks c ON c.chunk_id=e.chunk_id
            JOIN sources s ON s.source_id=c.source_id
            WHERE {filters}
            """,
            parameters,
        ).fetchall()
        if not rows:
            return []
        query_vector = embedder.query(query)
        query_norm = float(np.linalg.norm(query_vector)) or 1.0
        scored: list[tuple[float, str]] = []
        for row in rows:
            vector = np.frombuffer(row["vector"], dtype=np.float32, count=int(row["dimensions"]))
            denominator = query_norm * (float(np.linalg.norm(vector)) or 1.0)
            scored.append((float(np.dot(query_vector, vector) / denominator), str(row["chunk_id"])))
        scored.sort(reverse=True)
        return [chunk_id for _score, chunk_id in scored[:limit]]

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

    def search(
        self,
        query: str,
        *,
        top_k: int = 5,
        domains: list[str] | None = None,
        audience: str = "health",
        use_dense: bool = True,
        lexical_mode: str = DEFAULT_LEXICAL_QUERY_MODE,
        expand_synonyms: bool = True,
    ) -> tuple[list[SearchHit], str]:
        domains = domains or []
        recall_limit = max(24, top_k * 8)
        lexical = self._lexical(
            query,
            recall_limit,
            domains,
            audience,
            lexical_mode=lexical_mode,
            expand_synonyms=expand_synonyms,
        )
        dense = self._dense(query, recall_limit, domains, audience) if use_dense else []
        fused: defaultdict[str, float] = defaultdict(float)
        lexical_ranks = {chunk_id: rank for rank, chunk_id in enumerate(lexical, start=1)}
        dense_ranks = {chunk_id: rank for rank, chunk_id in enumerate(dense, start=1)}
        for chunk_id, rank in lexical_ranks.items():
            fused[chunk_id] += 1.0 / (60 + rank)
        for chunk_id, rank in dense_ranks.items():
            fused[chunk_id] += 1.15 / (60 + rank)
        if not fused:
            return [], "none"

        rows = self._load_hits(list(fused))
        query_terms = self._query_terms(query)
        hinted_domains = self._hinted_domains(query)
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
            reviewed_bonus = 0.18 if row["content_type"] == "reviewed_fact" else 0.0
            final_score = (
                rrf * 20
                + coverage * 0.25
                + tier_bonus
                + domain_bonus
                + heading_bonus
                + table_bonus
                + reviewed_bonus
            )
            ranked.append((final_score, chunk_id))
        ranked.sort(reverse=True)

        selected: list[tuple[float, str]] = []
        selected_ids: set[str] = set()
        per_source: defaultdict[str, int] = defaultdict(int)
        for score, chunk_id in ranked:
            row = rows[chunk_id]
            source_id = str(row["source_id"])
            if per_source[source_id] >= 2:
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
        return hits, mode
