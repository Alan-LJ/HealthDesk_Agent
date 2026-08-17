"""Data contracts used by ingestion, storage, retrieval and the HTTP API."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


@dataclass(slots=True)
class SourceRecord:
    source_id: str
    path: Path
    relative_path: str
    sha256: str
    title: str
    authority: str
    domain: str
    language: str
    version: str = ""
    source_url: str = ""
    status: str = "downloaded"
    evidence_tier: int = 2
    audience: str = "health"
    rights_note: str = ""
    notes: str = ""
    indexed: bool = True
    exclusion_reason: str = ""
    duplicate_of: str = ""
    force_ocr: bool = False


@dataclass(slots=True)
class ParsedPage:
    source_id: str
    page_number: int | None
    text: str
    extraction_method: str
    ocr_confidence: float | None = None
    table_count: int = 0
    image_count: int = 0
    graphics_count: int = 0
    warnings: list[str] = field(default_factory=list)


@dataclass(slots=True)
class AssetRecord:
    asset_id: str
    source_id: str
    page_number: int | None
    kind: str
    relative_path: str
    caption: str = ""
    bbox_json: str = ""


@dataclass(slots=True)
class ParentRecord:
    parent_id: str
    source_id: str
    heading_path: str
    page_start: int | None
    page_end: int | None
    text: str


@dataclass(slots=True)
class ChunkRecord:
    chunk_id: str
    parent_id: str
    source_id: str
    ordinal: int
    page_start: int | None
    page_end: int | None
    heading_path: str
    content_type: str
    language: str
    text: str
    title_lexical: str
    heading_lexical: str
    body_lexical: str
    token_estimate: int


@dataclass(slots=True)
class SearchHit:
    chunk_id: str
    source_id: str
    title: str
    authority: str
    domain: str
    language: str
    source_url: str
    relative_path: str
    page_start: int | None
    page_end: int | None
    heading_path: str
    content_type: str
    text: str
    score: float
    lexical_rank: int | None = None
    dense_rank: int | None = None
    citation: str = ""

    def to_dict(self, *, max_chars: int = 1200) -> dict[str, Any]:
        snippet = self.text.strip()
        if len(snippet) > max_chars:
            snippet = snippet[: max_chars - 1].rstrip() + "…"
        return {
            "chunk_id": self.chunk_id,
            "source_id": self.source_id,
            "title": self.title,
            "authority": self.authority,
            "domain": self.domain,
            "language": self.language,
            "page_start": self.page_start,
            "page_end": self.page_end,
            "heading_path": self.heading_path,
            "content_type": self.content_type,
            "snippet": snippet,
            "score": round(self.score, 6),
            "lexical_rank": self.lexical_rank,
            "dense_rank": self.dense_rank,
            "citation": self.citation,
            "source_url": self.source_url,
            "relative_path": self.relative_path,
        }


class KnowledgeSearchRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    query: str = Field(min_length=2, max_length=1000)
    top_k: int = Field(default=5, ge=1, le=12)
    domains: list[str] = Field(default_factory=list, max_length=5)
    audience: Literal["health", "developer", "all"] = "health"
    use_dense: bool = True
    lexical_mode: Literal["all_or", "balanced", "core_required"] = "balanced"
    expand_synonyms: bool = True


class KnowledgeSearchResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    query: str
    retrieval_mode: str
    lexical_mode: Literal["all_or", "balanced", "core_required"] = "balanced"
    synonym_expansion: bool = True
    hits: list[dict[str, Any]]
    safety_notice: str = "资料用于健康教育和办公健康趋势解释，不用于医疗诊断。"
