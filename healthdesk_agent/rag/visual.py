"""Privacy-gated OpenAI-compatible vision analysis for retrieved document assets."""

from __future__ import annotations

import base64
import json
import logging
import mimetypes
import os
import re
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Literal

from .models import ChartStructure, VisualAnalysisResponse


PRIVACY_NOTICE = (
    "仅会处理知识库构建期提取的文档图片；不会读取摄像头帧。"
    "启用远程视觉处理后，选中的 1～3 张文档图片会发送到所配置的模型 API。"
)


def _enabled(name: str, default: str = "0") -> bool:
    return os.getenv(name, default).strip().lower() in {"1", "true", "yes", "on"}


class OpenAICompatibleVisionReasoner:
    """Analyze only caller-validated local document assets."""

    def __init__(self) -> None:
        self.base_url = os.getenv("HDA_VLM_BASE_URL", "").rstrip("/")
        self.api_key = os.getenv("HDA_VLM_API_KEY", "")
        self.model = os.getenv("HDA_VLM_MODEL", "qwen3-vl-2b")
        self.timeout = max(3.0, min(float(os.getenv("HDA_VLM_TIMEOUT_SEC", "30")), 120.0))
        self.remote_processing_enabled = _enabled("HDA_VISUAL_REMOTE_ENABLED")
        self.max_image_bytes = max(
            256 * 1024,
            min(int(os.getenv("HDA_VLM_MAX_IMAGE_MB", "8")) * 1024 * 1024, 24 * 1024 * 1024),
        )
        self.log = logging.getLogger(__name__)

    @property
    def available(self) -> bool:
        return bool(
            self.remote_processing_enabled
            and self.base_url
            and self.api_key
            and self.model
        )

    def status(self) -> dict[str, Any]:
        return {
            "available": self.available,
            "remote_processing_enabled": self.remote_processing_enabled,
            "model": self.model or None,
            "base_url": self.base_url or None,
            "api_key_configured": bool(self.api_key),
            "privacy_notice": PRIVACY_NOTICE,
            "camera_frames_allowed": False,
            "max_images_per_call": 3,
        }

    @staticmethod
    def _data_url(path: Path, maximum: int) -> str:
        payload = path.read_bytes()
        if not payload:
            raise ValueError(f"Empty visual asset: {path.name}")
        if len(payload) > maximum:
            raise ValueError(f"Visual asset exceeds configured byte limit: {path.name}")
        mime = mimetypes.guess_type(path.name)[0] or "image/jpeg"
        return f"data:{mime};base64,{base64.b64encode(payload).decode('ascii')}"

    @staticmethod
    def _json_content(value: str) -> dict[str, Any]:
        text = str(value or "").strip()
        fenced = re.fullmatch(r"```(?:json)?\s*(.*?)\s*```", text, flags=re.S | re.I)
        if fenced:
            text = fenced.group(1)
        result = json.loads(text)
        if not isinstance(result, dict):
            raise ValueError("Vision response must be a JSON object")
        return result

    def analyze(
        self,
        paths: list[Path],
        *,
        asset_ids: list[str],
        citations: list[str],
        question: str,
        mode: Literal["describe", "chart"],
        allow_remote_processing: bool,
    ) -> VisualAnalysisResponse:
        if not allow_remote_processing or not self.remote_processing_enabled:
            return VisualAnalysisResponse(
                status="remote_disabled",
                mode=mode,
                model=self.model or None,
                asset_ids=asset_ids,
                citations=citations,
                limitations=["remote_visual_processing_not_authorized"],
                privacy_notice=PRIVACY_NOTICE,
            )
        if not self.available:
            return VisualAnalysisResponse(
                status="model_unavailable",
                mode=mode,
                model=self.model or None,
                asset_ids=asset_ids,
                citations=citations,
                limitations=["visual_model_not_configured"],
                privacy_notice=PRIVACY_NOTICE,
            )
        started = time.perf_counter()
        try:
            image_parts = [
                {
                    "type": "image_url",
                    "image_url": {"url": self._data_url(path, self.max_image_bytes)},
                }
                for path in paths[:3]
            ]
            schema_instruction = (
                "识别标题、chart_type、x_axis(label/unit/scale/minimum/maximum)、"
                "y_axes、series(name/legend_label/color_or_style/trend/observations)、"
                "legend_items 和 overall_trends。"
                if mode == "chart"
                else "描述图片的主要对象、布局和与问题有关的可见信息。"
            )
            system = (
                "你只分析随请求提供的健康知识文档图片，不进行医疗诊断。"
                "不得把看不清的文字或曲线数值补全；不确定就写入 limitations。"
                "精确曲线数值只有在刻度和 OCR 明确可读时才可复述，否则说明需要坐标标定。"
                f"{schema_instruction}"
                "输出严格 JSON，键仅含 answer、visual_description、ocr_text、"
                "chart_structure、confidence、limitations。confidence 为 0 到 1。"
            )
            user_content: list[dict[str, Any]] = [
                {
                    "type": "text",
                    "text": question.strip() or (
                        "请解释图表中可直接观察到的结构与趋势。"
                        if mode == "chart"
                        else "请描述这张文档图片。"
                    ),
                },
                *image_parts,
            ]
            body = {
                "model": self.model,
                "temperature": 0.0,
                "response_format": {"type": "json_object"},
                "messages": [
                    {"role": "system", "content": system},
                    {"role": "user", "content": user_content},
                ],
            }
            url = (
                self.base_url
                if self.base_url.endswith("/chat/completions")
                else f"{self.base_url}/chat/completions"
            )
            request = urllib.request.Request(
                url,
                data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
                method="POST",
                headers={
                    "Authorization": f"Bearer {self.api_key}",
                    "Content-Type": "application/json",
                },
            )
            with urllib.request.urlopen(request, timeout=self.timeout) as response:
                payload = json.loads(response.read().decode("utf-8"))
            raw = self._json_content(payload["choices"][0]["message"]["content"])
            raw_usage = payload.get("usage") or {}
            usage = {
                key: max(0, int(raw_usage.get(key) or 0))
                for key in ("prompt_tokens", "completion_tokens", "total_tokens")
            }
            input_rate = max(
                0.0, float(os.getenv("HDA_VLM_INPUT_USD_PER_1M", "0") or 0)
            )
            output_rate = max(
                0.0, float(os.getenv("HDA_VLM_OUTPUT_USD_PER_1M", "0") or 0)
            )
            estimated_cost = (
                usage["prompt_tokens"] * input_rate
                + usage["completion_tokens"] * output_rate
            ) / 1_000_000
            limitations = [
                str(value)[:300]
                for value in raw.get("limitations", [])
                if str(value).strip()
            ][:20]
            if mode == "chart" and "precise_curve_values_require_coordinate_calibration" not in limitations:
                limitations.append("precise_curve_values_require_coordinate_calibration")
            return VisualAnalysisResponse(
                status="completed",
                mode=mode,
                model=self.model,
                answer=str(raw.get("answer") or "")[:2000],
                visual_description=str(raw.get("visual_description") or "")[:4000],
                ocr_text=str(raw.get("ocr_text") or "")[:4000],
                chart_structure=ChartStructure.model_validate(
                    raw.get("chart_structure") or {}
                ),
                confidence=max(0.0, min(float(raw.get("confidence") or 0.0), 1.0)),
                latency_ms=round((time.perf_counter() - started) * 1000, 3),
                usage=usage,
                estimated_cost_usd=round(estimated_cost, 8)
                if input_rate or output_rate
                else None,
                asset_ids=asset_ids,
                citations=citations,
                limitations=limitations,
                privacy_notice=PRIVACY_NOTICE,
            )
        except (
            OSError,
            KeyError,
            TypeError,
            ValueError,
            urllib.error.URLError,
        ) as exc:
            self.log.warning("Visual analysis failed: %s", exc)
            return VisualAnalysisResponse(
                status="failed",
                mode=mode,
                model=self.model or None,
                latency_ms=round((time.perf_counter() - started) * 1000, 3),
                asset_ids=asset_ids,
                citations=citations,
                limitations=[f"visual_analysis_failed:{type(exc).__name__}"],
                privacy_notice=PRIVACY_NOTICE,
            )
