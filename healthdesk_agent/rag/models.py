"""Data contracts used by ingestion, storage, retrieval and the HTTP API."""

from __future__ import annotations

import json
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
    layout_type: str = "unknown"
    reading_order_confidence: float | None = None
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
    visual_description: str = ""
    ocr_text: str = ""
    chart_json: str = ""
    adjacent_text: str = ""
    processing_status: str = "metadata_only"
    analysis_model: str = ""
    confidence: float = 0.0


@dataclass(frozen=True, slots=True)
class AssetEmbeddingSegment:
    segment_id: str
    asset_id: str
    ordinal: int
    source_id: str
    page_number: int | None
    text: str
    token_count: int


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


@dataclass(frozen=True, slots=True)
class RetrievalDiagnostics:
    retrieval_mode: str
    dense_requested: bool
    dense_used: bool
    dense_limitation: str = ""
    query_token_count: int = 0
    embedding_model: str = ""
    embedding_dimensions: int = 0
    build_fingerprint: str = ""


@dataclass(slots=True)
class RetrievalResult:
    hits: list[SearchHit]
    diagnostics: RetrievalDiagnostics


@dataclass(slots=True)
class VisualSearchHit:
    asset_id: str
    source_id: str
    title: str
    authority: str
    domain: str
    language: str
    source_url: str
    source_relative_path: str
    page_number: int | None
    kind: str
    asset_relative_path: str
    caption: str
    visual_description: str
    ocr_text: str
    chart_json: str
    processing_status: str
    analysis_model: str
    confidence: float
    adjacent_chunk_ids: list[str]
    score: float
    lexical_rank: int | None = None
    dense_rank: int | None = None
    citation: str = ""

    def to_dict(self, *, max_chars: int = 1200) -> dict[str, Any]:
        def clipped(value: str) -> str:
            text = (value or "").strip()
            return text if len(text) <= max_chars else text[: max_chars - 1].rstrip() + "…"

        return {
            "asset_id": self.asset_id,
            "source_id": self.source_id,
            "title": self.title,
            "authority": self.authority,
            "domain": self.domain,
            "language": self.language,
            "page_number": self.page_number,
            "kind": self.kind,
            "caption": clipped(self.caption),
            "visual_description": clipped(self.visual_description),
            "ocr_text": clipped(self.ocr_text),
            "chart_structure": json_or_empty(self.chart_json),
            "processing_status": self.processing_status,
            "analysis_model": self.analysis_model,
            "confidence": round(self.confidence, 6),
            "adjacent_chunk_ids": self.adjacent_chunk_ids,
            "score": round(self.score, 6),
            "lexical_rank": self.lexical_rank,
            "dense_rank": self.dense_rank,
            "citation": self.citation,
            "source_url": self.source_url,
            "source_relative_path": self.source_relative_path,
            "asset_relative_path": self.asset_relative_path,
        }


def json_or_empty(value: str) -> dict[str, Any]:
    if not value:
        return {}
    try:
        parsed = json.loads(value)
    except (TypeError, ValueError):
        return {}
    return parsed if isinstance(parsed, dict) else {}


class KnowledgeSearchRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    query: str = Field(min_length=2, max_length=1000)
    top_k: int = Field(default=5, ge=1, le=12)
    domains: list[str] = Field(default_factory=list, max_length=5)
    source_ids: list[str] = Field(default_factory=list, max_length=20)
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
    limitations: list[str] = Field(default_factory=list)
    embedding: dict[str, Any] = Field(default_factory=dict)
    safety_notice: str = "资料用于健康教育和办公健康趋势解释，不用于医疗诊断。"


class VisualSearchRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    query: str = Field(min_length=2, max_length=1000)
    top_k: int = Field(default=5, ge=1, le=12)
    domains: list[str] = Field(default_factory=list, max_length=5)
    source_ids: list[str] = Field(default_factory=list, max_length=20)
    audience: Literal["health", "developer", "all"] = "health"
    use_dense: bool = True
    minimum_score: float = Field(default=0.2, ge=0.0, le=1.0)


class VisualSearchResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    query: str
    retrieval_mode: str
    hits: list[dict[str, Any]]
    limitations: list[str] = Field(default_factory=list)
    embedding: dict[str, Any] = Field(default_factory=dict)
    vlm_ready: bool = False
    remote_processing_enabled: bool = False
    privacy_notice: str


class VisualAssetRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    asset_ids: list[str] = Field(min_length=1, max_length=3)
    question: str = Field(default="", max_length=1000)
    allow_remote_processing: bool = False


class ChartAxis(BaseModel):
    model_config = ConfigDict(extra="forbid")

    label: str = Field(default="", max_length=200)
    unit: str = Field(default="", max_length=50)
    scale: Literal["linear", "log", "categorical", "time", "unknown"] = "unknown"
    minimum: float | None = None
    maximum: float | None = None


class ChartSeries(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(default="", max_length=200)
    legend_label: str = Field(default="", max_length=200)
    color_or_style: str = Field(default="", max_length=100)
    trend: Literal["increasing", "decreasing", "stable", "variable", "unknown"] = "unknown"
    observations: list[str] = Field(default_factory=list, max_length=12)


class ChartStructure(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: str = Field(default="", max_length=300)
    chart_type: str = Field(default="unknown", max_length=100)
    x_axis: ChartAxis = Field(default_factory=ChartAxis)
    y_axes: list[ChartAxis] = Field(default_factory=list, max_length=4)
    series: list[ChartSeries] = Field(default_factory=list, max_length=20)
    legend_items: list[str] = Field(default_factory=list, max_length=30)
    overall_trends: list[str] = Field(default_factory=list, max_length=20)


class VisualAnalysisResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: Literal[
        "completed",
        "metadata_only",
        "remote_disabled",
        "model_unavailable",
        "asset_unavailable",
        "failed",
    ]
    mode: Literal["describe", "chart"]
    model: str | None = None
    answer: str = Field(default="", max_length=2000)
    visual_description: str = Field(default="", max_length=4000)
    ocr_text: str = Field(default="", max_length=4000)
    chart_structure: ChartStructure = Field(default_factory=ChartStructure)
    confidence: float = Field(default=0.0, ge=0.0, le=1.0)
    latency_ms: float = Field(default=0.0, ge=0.0)
    usage: dict[str, int] = Field(default_factory=dict)
    estimated_cost_usd: float | None = Field(default=None, ge=0.0)
    asset_ids: list[str] = Field(default_factory=list, max_length=3)
    citations: list[str] = Field(default_factory=list, max_length=12)
    limitations: list[str] = Field(default_factory=list, max_length=20)
    privacy_notice: str


class OcrTextBox(BaseModel):
    """OCR text plus image-space coordinates retained for deterministic calibration."""

    model_config = ConfigDict(extra="forbid")

    text: str = Field(min_length=1, max_length=100)
    confidence: float = Field(default=0.0, ge=0.0, le=1.0)
    x_min: float = Field(ge=0.0)
    y_min: float = Field(ge=0.0)
    x_max: float = Field(ge=0.0)
    y_max: float = Field(ge=0.0)


class ChartTick(BaseModel):
    model_config = ConfigDict(extra="forbid")

    axis: Literal["x", "y"]
    text: str = Field(max_length=100)
    value: float
    pixel: float = Field(ge=0.0)
    confidence: float = Field(default=0.0, ge=0.0, le=1.0)


class PixelDataTransform(BaseModel):
    model_config = ConfigDict(extra="forbid")

    slope: float
    intercept: float
    r_squared: float = Field(ge=0.0, le=1.0)
    ticks_used: int = Field(ge=2, le=100)


class PlotBounds(BaseModel):
    model_config = ConfigDict(extra="forbid")

    left: int = Field(ge=0)
    top: int = Field(ge=0)
    right: int = Field(ge=0)
    bottom: int = Field(ge=0)


class CalibratedCurvePoint(BaseModel):
    model_config = ConfigDict(extra="forbid")

    pixel_x: float = Field(ge=0.0)
    pixel_y: float = Field(ge=0.0)
    x: float
    y: float


class CalibratedSeries(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(default="series-1", max_length=100)
    color_hex: str = Field(default="", max_length=16)
    coverage: float = Field(default=0.0, ge=0.0, le=1.0)
    points: list[CalibratedCurvePoint] = Field(default_factory=list, max_length=240)
    target_points: list[CalibratedCurvePoint] = Field(default_factory=list, max_length=40)


class ChartCalibrationRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    asset_id: str = Field(min_length=1, max_length=200)
    question: str = Field(default="", max_length=1000)
    target_x_values: list[float] = Field(default_factory=list, max_length=40)
    max_points: int = Field(default=80, ge=10, le=240)


class ChartCalibrationResponse(BaseModel):
    """Quality-gated numeric evidence produced without an LLM."""

    model_config = ConfigDict(extra="forbid")

    status: Literal["completed", "limited", "unavailable"]
    mode: Literal["coordinate_calibration"] = "coordinate_calibration"
    method: str = "opencv-linear-axis-v1"
    asset_id: str = Field(default="", max_length=200)
    image_width: int = Field(default=0, ge=0)
    image_height: int = Field(default=0, ge=0)
    plot_bounds: PlotBounds | None = None
    ocr_boxes: list[OcrTextBox] = Field(default_factory=list, max_length=300)
    x_ticks: list[ChartTick] = Field(default_factory=list, max_length=100)
    y_ticks: list[ChartTick] = Field(default_factory=list, max_length=100)
    x_transform: PixelDataTransform | None = None
    y_transform: PixelDataTransform | None = None
    series: list[CalibratedSeries] = Field(default_factory=list, max_length=4)
    confidence: float = Field(default=0.0, ge=0.0, le=1.0)
    citations: list[str] = Field(default_factory=list, max_length=12)
    limitations: list[str] = Field(default_factory=list, max_length=30)
    cache_hit: bool = False
    numeric_values_available: bool = False
