"""Safe facade consumed by Agent tools and FastAPI endpoints."""

from __future__ import annotations

import hashlib
import json
import threading
from dataclasses import asdict
from pathlib import Path
from typing import Any

from .chart_calibration import DeterministicChartCalibrator, METHOD_VERSION
from .retriever import DEFAULT_LEXICAL_QUERY_MODE, HybridRetriever
from .models import ChartCalibrationResponse, VisualAnalysisResponse
from .visual import OpenAICompatibleVisionReasoner, PRIVACY_NOTICE


class HealthKnowledgeService:
    def __init__(
        self,
        db_path: str | Path = "data/rag/healthdesk_knowledge.db",
        *,
        vision: OpenAICompatibleVisionReasoner | None = None,
        chart_calibrator: DeterministicChartCalibrator | None = None,
    ) -> None:
        self.db_path = Path(db_path)
        self._retriever: HybridRetriever | None = None
        self.vision = vision or OpenAICompatibleVisionReasoner()
        self.chart_calibrator = chart_calibrator or DeterministicChartCalibrator()
        self._lock = threading.RLock()

    @property
    def ready(self) -> bool:
        return self.db_path.exists() and self.db_path.stat().st_size > 0

    def _get(self) -> HybridRetriever:
        if not self.ready:
            raise FileNotFoundError(f"Knowledge database not built: {self.db_path}")
        with self._lock:
            if self._retriever is None:
                self._retriever = HybridRetriever(self.db_path)
            return self._retriever

    def status(self) -> dict[str, Any]:
        if not self.ready:
            return {
                "ready": False,
                "database": str(self.db_path),
                "reason": "not_built",
                "visual": self.vision.status(),
            }
        result = self._get().status()
        result["visual"] = self.vision.status()
        return result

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
    ) -> dict[str, Any]:
        retrieval = self._get().search_with_diagnostics(
            query,
            top_k=top_k,
            domains=domains,
            source_ids=source_ids,
            audience=audience,
            use_dense=use_dense,
            lexical_mode=lexical_mode,
            expand_synonyms=expand_synonyms,
        )
        diagnostics = retrieval.diagnostics
        return {
            "query": query,
            "retrieval_mode": diagnostics.retrieval_mode,
            "lexical_mode": lexical_mode,
            "synonym_expansion": expand_synonyms,
            # Child chunks are capped during ingestion; 4096 chars preserves the
            # complete searchable unit for raw-mode inspection in normal builds.
            "hits": [hit.to_dict(max_chars=4096) for hit in retrieval.hits],
            "limitations": (
                [diagnostics.dense_limitation]
                if diagnostics.dense_limitation
                else []
            ),
            "embedding": asdict(diagnostics),
            "safety_notice": "资料用于健康教育和办公健康趋势解释，不用于医疗诊断。",
        }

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
    ) -> dict[str, Any]:
        hits, diagnostics = self._get().search_visual_with_diagnostics(
            query,
            top_k=top_k,
            domains=domains,
            source_ids=source_ids,
            audience=audience,
            use_dense=use_dense,
            minimum_score=minimum_score,
        )
        return {
            "query": query,
            "retrieval_mode": diagnostics.retrieval_mode,
            "hits": [hit.to_dict(max_chars=1600) for hit in hits],
            "limitations": (
                [diagnostics.dense_limitation]
                if diagnostics.dense_limitation
                else []
            ),
            "embedding": asdict(diagnostics),
            "vlm_ready": self.vision.available,
            "remote_processing_enabled": self.vision.remote_processing_enabled,
            "privacy_notice": PRIVACY_NOTICE,
        }

    def _asset_path(self, value: str) -> Path | None:
        root = (self.db_path.parent / "assets").resolve()
        path = Path(value)
        candidate = path.resolve() if path.is_absolute() else (self.db_path.parent / path).resolve()
        try:
            candidate.relative_to(root)
        except ValueError:
            return None
        return candidate if candidate.is_file() else None

    def analyze_visual_assets(
        self,
        asset_ids: list[str],
        *,
        question: str = "",
        mode: str = "describe",
        allow_remote_processing: bool = False,
    ) -> dict[str, Any]:
        selected_ids = list(dict.fromkeys(str(value).strip() for value in asset_ids if str(value).strip()))[:3]
        selected_mode = "chart" if mode == "chart" else "describe"
        rows: list[dict[str, Any]] = []
        paths: list[Path] = []
        citations: list[str] = []
        for asset_id in selected_ids:
            row = self._get().visual_asset(asset_id)
            if row is None:
                return VisualAnalysisResponse(
                    status="asset_unavailable",
                    mode=selected_mode,
                    asset_ids=selected_ids,
                    limitations=[f"asset_not_found:{asset_id}"],
                    privacy_notice=PRIVACY_NOTICE,
                ).model_dump(mode="json")
            if str(row.get("kind") or "") not in {"table", "figure", "figure-page"}:
                return VisualAnalysisResponse(
                    status="asset_unavailable",
                    mode=selected_mode,
                    asset_ids=selected_ids,
                    limitations=[f"unsupported_document_asset_kind:{asset_id}"],
                    privacy_notice=PRIVACY_NOTICE,
                ).model_dump(mode="json")
            path = self._asset_path(str(row.get("relative_path") or ""))
            if path is None:
                return VisualAnalysisResponse(
                    status="asset_unavailable",
                    mode=selected_mode,
                    asset_ids=selected_ids,
                    limitations=[f"asset_path_outside_knowledge_store:{asset_id}"],
                    privacy_notice=PRIVACY_NOTICE,
                ).model_dump(mode="json")
            rows.append(row)
            paths.append(path)
            location = f"p.{row['page_number']}" if row.get("page_number") is not None else "全文"
            citations.append(
                f"{row.get('authority')}，《{row.get('title')}》，{location}，{row.get('kind')}"
            )
        if not rows:
            return VisualAnalysisResponse(
                status="asset_unavailable",
                mode=selected_mode,
                limitations=["no_asset_selected"],
                privacy_notice=PRIVACY_NOTICE,
            ).model_dump(mode="json")

        result = self.vision.analyze(
            paths,
            asset_ids=selected_ids,
            citations=citations,
            question=question,
            mode=selected_mode,
            allow_remote_processing=allow_remote_processing,
        )
        if result.status == "completed":
            chart_json = json.dumps(
                result.chart_structure.model_dump(mode="json"),
                ensure_ascii=False,
                separators=(",", ":"),
            )
            for asset_id in selected_ids:
                self._get().update_visual_analysis(
                    asset_id,
                    visual_description=result.visual_description,
                    ocr_text=result.ocr_text,
                    chart_json=chart_json if selected_mode == "chart" else "",
                    processing_status="completed",
                    analysis_model=result.model or "",
                    confidence=result.confidence,
                )
        else:
            metadata = [
                str(row.get("visual_description") or row.get("caption") or "").strip()
                for row in rows
            ]
            result.answer = "；".join(value for value in metadata if value)[:2000]
            result.visual_description = result.answer
        return result.model_dump(mode="json")

    def describe_document_image(
        self,
        asset_ids: list[str],
        question: str = "",
        allow_remote_processing: bool = False,
    ) -> dict[str, Any]:
        return self.analyze_visual_assets(
            asset_ids,
            question=question,
            mode="describe",
            allow_remote_processing=allow_remote_processing,
        )

    def answer_chart_question(
        self,
        asset_ids: list[str],
        question: str,
        allow_remote_processing: bool = False,
    ) -> dict[str, Any]:
        return self.analyze_visual_assets(
            asset_ids,
            question=question,
            mode="chart",
            allow_remote_processing=allow_remote_processing,
        )

    def calibrate_chart_coordinates(
        self,
        asset_id: str,
        question: str = "",
        target_x_values: list[float] | None = None,
        max_points: int = 80,
    ) -> dict[str, Any]:
        """Run local OCR/OpenCV calibration for one indexed document chart."""

        selected_id = str(asset_id).strip()
        row = self._get().visual_asset(selected_id) if selected_id else None
        if row is None:
            return ChartCalibrationResponse(
                status="unavailable",
                asset_id=selected_id,
                limitations=[f"asset_not_found:{selected_id}" if selected_id else "no_asset_selected"],
            ).model_dump(mode="json")
        if str(row.get("kind") or "") not in {"table", "figure", "figure-page"}:
            return ChartCalibrationResponse(
                status="unavailable",
                asset_id=selected_id,
                limitations=[f"unsupported_document_asset_kind:{selected_id}"],
            ).model_dump(mode="json")
        path = self._asset_path(str(row.get("relative_path") or ""))
        if path is None:
            return ChartCalibrationResponse(
                status="unavailable",
                asset_id=selected_id,
                limitations=[f"asset_path_outside_knowledge_store:{selected_id}"],
            ).model_dump(mode="json")
        targets = [float(value) for value in (target_x_values or [])][:40]
        selected_max_points = max(10, min(int(max_points), 240))
        request_payload = json.dumps(
            {
                "method": METHOD_VERSION,
                "target_x_values": targets,
                "max_points": selected_max_points,
            },
            sort_keys=True,
            separators=(",", ":"),
        )
        request_hash = hashlib.sha256(request_payload.encode("utf-8")).hexdigest()[:24]
        cached = self._get().chart_calibration(selected_id, request_hash)
        if cached and cached.get("status") == "completed":
            cached["cache_hit"] = True
            return ChartCalibrationResponse.model_validate(cached).model_dump(mode="json")
        location = f"p.{row['page_number']}" if row.get("page_number") is not None else "全文"
        citation = f"{row.get('authority')}，《{row.get('title')}》，{location}，{row.get('kind')}"
        try:
            response = self.chart_calibrator.calibrate(
                path,
                asset_id=selected_id,
                citation=citation,
                question=question,
                target_x_values=targets,
                max_points=selected_max_points,
            )
        except Exception as exc:
            response = ChartCalibrationResponse(
                status="unavailable",
                asset_id=selected_id,
                citations=[citation],
                limitations=[f"chart_calibration_failed:{type(exc).__name__}"],
            )
        result = response.model_dump(mode="json")
        if response.status == "completed":
            self._get().update_chart_calibration(selected_id, request_hash, result)
        return result

    def close(self) -> None:
        with self._lock:
            if self._retriever is not None:
                self._retriever.close()
                self._retriever = None
