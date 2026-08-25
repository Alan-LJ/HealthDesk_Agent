"""Deterministic numeric extraction from simple linear line charts.

The pipeline deliberately keeps semantic VLM output out of numeric calibration:
OCR boxes locate tick labels, OpenCV locates axes and coloured curves, and a
quality gate decides whether pixel-to-data values may be exposed.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Callable

import numpy as np

from .models import (
    CalibratedCurvePoint,
    CalibratedSeries,
    ChartCalibrationResponse,
    ChartTick,
    OcrTextBox,
    PixelDataTransform,
    PlotBounds,
)


METHOD_VERSION = "opencv-linear-axis-v1"
NUMBER_RE = re.compile(r"[-+]?\d+(?:[.,]\d+)?")


class RapidOcrBoxReader:
    """Lazy RapidOCR adapter which preserves bounding boxes."""

    def __init__(self) -> None:
        self._engine: Any | None = None

    def _load(self) -> Any:
        if self._engine is None:
            from rapidocr_onnxruntime import RapidOCR

            self._engine = RapidOCR()
        return self._engine

    def __call__(self, image: np.ndarray) -> list[OcrTextBox]:
        result, _elapsed = self._load()(image)
        boxes: list[OcrTextBox] = []
        for box, text, confidence in result or []:
            value = str(text).strip()
            if not value:
                continue
            xs = [max(0.0, float(point[0])) for point in box]
            ys = [max(0.0, float(point[1])) for point in box]
            boxes.append(
                OcrTextBox(
                    text=value,
                    confidence=max(0.0, min(float(confidence), 1.0)),
                    x_min=min(xs),
                    y_min=min(ys),
                    x_max=max(xs),
                    y_max=max(ys),
                )
            )
        return boxes


class DeterministicChartCalibrator:
    """Calibrate linear numeric axes and coloured line series with hard gates."""

    def __init__(
        self,
        *,
        ocr_reader: Callable[[np.ndarray], list[OcrTextBox | dict[str, Any]]] | None = None,
        minimum_ocr_confidence: float = 0.65,
        minimum_fit_r_squared: float = 0.96,
        minimum_series_coverage: float = 0.15,
        minimum_output_confidence: float = 0.72,
    ) -> None:
        self.ocr_reader = ocr_reader or RapidOcrBoxReader()
        self.minimum_ocr_confidence = minimum_ocr_confidence
        self.minimum_fit_r_squared = minimum_fit_r_squared
        self.minimum_series_coverage = minimum_series_coverage
        self.minimum_output_confidence = minimum_output_confidence

    @staticmethod
    def _load_image(path: Path) -> np.ndarray | None:
        try:
            import cv2

            payload = np.fromfile(path, dtype=np.uint8)
            return cv2.imdecode(payload, cv2.IMREAD_COLOR)
        except Exception:
            return None

    @staticmethod
    def _axis_bounds(image: np.ndarray) -> PlotBounds | None:
        import cv2

        height, width = image.shape[:2]
        gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
        _threshold, binary = cv2.threshold(
            gray, 0, 255, cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU
        )
        horizontal_kernel = cv2.getStructuringElement(
            cv2.MORPH_RECT, (max(20, width // 8), 1)
        )
        vertical_kernel = cv2.getStructuringElement(
            cv2.MORPH_RECT, (1, max(20, height // 8))
        )
        horizontal = cv2.morphologyEx(binary, cv2.MORPH_OPEN, horizontal_kernel)
        vertical = cv2.morphologyEx(binary, cv2.MORPH_OPEN, vertical_kernel)

        def rectangles(mask: np.ndarray) -> list[tuple[int, int, int, int]]:
            contours, _hierarchy = cv2.findContours(
                mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE
            )
            return [cv2.boundingRect(contour) for contour in contours]

        horizontal_lines = [
            item
            for item in rectangles(horizontal)
            if item[2] >= width * 0.28 and item[1] >= height * 0.25
        ]
        vertical_lines = [
            item
            for item in rectangles(vertical)
            if item[3] >= height * 0.28 and item[0] <= width * 0.72
        ]
        candidates: list[tuple[float, PlotBounds]] = []
        for hx, hy, hw, hh in horizontal_lines:
            bottom = int(round(hy + (hh - 1) / 2))
            for vx, vy, vw, vh in vertical_lines:
                left = int(round(vx + (vw - 1) / 2))
                if not (hx - 10 <= left <= hx + hw + 10):
                    continue
                if not (vy - 10 <= bottom <= vy + vh + 10):
                    continue
                right = min(width - 1, hx + hw - 1)
                top = max(0, vy)
                if right - left < width * 0.25 or bottom - top < height * 0.25:
                    continue
                score = (
                    hw / width
                    + vh / height
                    + 0.30 * bottom / height
                    + 0.15 * (1.0 - left / width)
                )
                candidates.append(
                    (score, PlotBounds(left=left, top=top, right=right, bottom=bottom))
                )
        return max(candidates, key=lambda item: item[0])[1] if candidates else None

    @staticmethod
    def _number(text: str) -> float | None:
        normalized = (
            str(text)
            .strip()
            .replace("−", "-")
            .replace("—", "-")
            .replace("，", ".")
        )
        matches = NUMBER_RE.findall(normalized)
        if len(matches) != 1:
            return None
        try:
            return float(matches[0].replace(",", "."))
        except ValueError:
            return None

    def _ticks(
        self,
        boxes: list[OcrTextBox],
        bounds: PlotBounds,
    ) -> tuple[list[ChartTick], list[ChartTick]]:
        plot_width = max(1, bounds.right - bounds.left)
        plot_height = max(1, bounds.bottom - bounds.top)
        x_ticks: list[ChartTick] = []
        y_ticks: list[ChartTick] = []
        for box in boxes:
            value = self._number(box.text)
            if value is None or box.confidence < self.minimum_ocr_confidence:
                continue
            center_x = (box.x_min + box.x_max) / 2
            center_y = (box.y_min + box.y_max) / 2
            if (
                bounds.left - plot_width * 0.04 <= center_x <= bounds.right + plot_width * 0.04
                and center_y >= bounds.bottom - 3
                and center_y <= bounds.bottom + plot_height * 0.18
            ):
                x_ticks.append(
                    ChartTick(
                        axis="x",
                        text=box.text,
                        value=value,
                        pixel=max(0.0, center_x),
                        confidence=box.confidence,
                    )
                )
            if (
                center_x <= bounds.left + 3
                and center_x >= bounds.left - plot_width * 0.22
                and bounds.top - plot_height * 0.03 <= center_y <= bounds.bottom + plot_height * 0.03
            ):
                y_ticks.append(
                    ChartTick(
                        axis="y",
                        text=box.text,
                        value=value,
                        pixel=max(0.0, center_y),
                        confidence=box.confidence,
                    )
                )
        return self._deduplicate_ticks(x_ticks), self._deduplicate_ticks(y_ticks)

    @staticmethod
    def _deduplicate_ticks(ticks: list[ChartTick]) -> list[ChartTick]:
        selected: list[ChartTick] = []
        for tick in sorted(ticks, key=lambda item: (item.pixel, -item.confidence)):
            existing = next(
                (item for item in selected if abs(item.pixel - tick.pixel) <= 4.0),
                None,
            )
            if existing is None:
                selected.append(tick)
            elif tick.confidence > existing.confidence:
                selected[selected.index(existing)] = tick
        return sorted(selected, key=lambda item: item.pixel)

    @staticmethod
    def _fit(ticks: list[ChartTick], *, expected_slope: int) -> PixelDataTransform | None:
        # Three labels are the minimum needed to reject a log/non-linear axis;
        # two points would always produce a deceptively perfect linear fit.
        if len(ticks) < 3:
            return None
        pixels = np.asarray([item.pixel for item in ticks], dtype=np.float64)
        values = np.asarray([item.value for item in ticks], dtype=np.float64)
        if float(np.ptp(pixels)) < 10.0 or float(np.ptp(values)) == 0.0:
            return None
        slope, intercept = np.polyfit(pixels, values, 1)
        if not np.isfinite(slope) or abs(float(slope)) < 1e-12:
            return None
        if expected_slope > 0 and slope <= 0:
            return None
        if expected_slope < 0 and slope >= 0:
            return None
        predicted = slope * pixels + intercept
        residual = float(np.sum((values - predicted) ** 2))
        total = float(np.sum((values - np.mean(values)) ** 2))
        r_squared = 1.0 if total <= 1e-12 else max(0.0, min(1.0, 1.0 - residual / total))
        return PixelDataTransform(
            slope=float(slope),
            intercept=float(intercept),
            r_squared=r_squared,
            ticks_used=len(ticks),
        )

    def _series_pixels(
        self,
        image: np.ndarray,
        bounds: PlotBounds,
        *,
        max_points: int,
    ) -> list[tuple[str, float, list[tuple[float, float]]]]:
        import cv2

        top = min(bounds.bottom - 1, bounds.top + 2)
        bottom = max(top + 1, bounds.bottom - 1)
        left = min(bounds.right - 1, bounds.left + 2)
        right = max(left + 1, bounds.right - 1)
        crop = image[top : bottom + 1, left : right + 1]
        hsv = cv2.cvtColor(crop, cv2.COLOR_BGR2HSV)
        saturation = hsv[:, :, 1]
        value = hsv[:, :, 2]
        mask = (saturation >= 55) & (value >= 45)
        if not np.any(mask):
            return []
        hue_groups = ((hsv[:, :, 0].astype(np.int16) + 7) // 15) % 12
        plot_width = max(1, right - left + 1)
        plot_height = max(1, bottom - top + 1)
        candidates: list[tuple[str, float, list[tuple[float, float]]]] = []
        for group in range(12):
            ys, xs = np.nonzero(mask & (hue_groups == group))
            if xs.size < 30:
                continue
            coverage = len(np.unique(xs)) / plot_width
            if coverage < self.minimum_series_coverage:
                continue
            column_counts = np.asarray(
                [np.count_nonzero(xs == x_value) for x_value in np.unique(xs)]
            )
            if float(np.median(column_counts)) > max(12.0, plot_height * 0.08):
                # A filled coloured band or panel is not a safely identifiable line.
                continue
            points: list[tuple[float, float]] = []
            for x_value in np.unique(xs):
                column_y = ys[xs == x_value]
                points.append((float(left + x_value), float(top + np.median(column_y))))
            if len(points) > max_points:
                indices = np.unique(
                    np.linspace(0, len(points) - 1, max_points).round().astype(int)
                )
                points = [points[int(index)] for index in indices]
            selected = mask & (hue_groups == group)
            median_bgr = np.median(crop[selected], axis=0).round().astype(int)
            color_hex = "#{:02X}{:02X}{:02X}".format(
                int(median_bgr[2]), int(median_bgr[1]), int(median_bgr[0])
            )
            candidates.append((color_hex, min(1.0, coverage), points))
        candidates.sort(key=lambda item: item[1], reverse=True)
        return candidates[:4]

    @staticmethod
    def _transform_series(
        candidates: list[tuple[str, float, list[tuple[float, float]]]],
        x_transform: PixelDataTransform,
        y_transform: PixelDataTransform,
        target_x_values: list[float],
    ) -> list[CalibratedSeries]:
        result: list[CalibratedSeries] = []
        for index, (color, coverage, pixels) in enumerate(candidates, start=1):
            points = [
                CalibratedCurvePoint(
                    pixel_x=pixel_x,
                    pixel_y=pixel_y,
                    x=x_transform.slope * pixel_x + x_transform.intercept,
                    y=y_transform.slope * pixel_y + y_transform.intercept,
                )
                for pixel_x, pixel_y in pixels
            ]
            x_values = np.asarray([point.x for point in points], dtype=np.float64)
            y_values = np.asarray([point.y for point in points], dtype=np.float64)
            targets: list[CalibratedCurvePoint] = []
            for target in target_x_values:
                if not points or target < x_values[0] or target > x_values[-1]:
                    continue
                target_y = float(np.interp(target, x_values, y_values))
                targets.append(
                    CalibratedCurvePoint(
                        pixel_x=(target - x_transform.intercept) / x_transform.slope,
                        pixel_y=(target_y - y_transform.intercept) / y_transform.slope,
                        x=float(target),
                        y=target_y,
                    )
                )
            result.append(
                CalibratedSeries(
                    name=f"series-{index}",
                    color_hex=color,
                    coverage=coverage,
                    points=points,
                    target_points=targets,
                )
            )
        return result

    def calibrate(
        self,
        image_path: str | Path,
        *,
        asset_id: str = "",
        citation: str = "",
        question: str = "",
        target_x_values: list[float] | None = None,
        max_points: int = 80,
    ) -> ChartCalibrationResponse:
        del question  # Numeric calibration is intentionally question-independent.
        path = Path(image_path)
        image = self._load_image(path)
        citations = [citation] if citation else []
        if image is None:
            return ChartCalibrationResponse(
                status="unavailable",
                method=METHOD_VERSION,
                asset_id=asset_id,
                citations=citations,
                limitations=["image_decode_failed_or_opencv_unavailable"],
            )
        height, width = image.shape[:2]
        limitations: list[str] = []
        try:
            raw_boxes = self.ocr_reader(image)
            boxes = [
                item if isinstance(item, OcrTextBox) else OcrTextBox.model_validate(item)
                for item in raw_boxes
            ][:300]
        except Exception as exc:
            boxes = []
            limitations.append(f"boxed_ocr_unavailable:{type(exc).__name__}")
        bounds = self._axis_bounds(image)
        if bounds is None:
            return ChartCalibrationResponse(
                status="unavailable",
                method=METHOD_VERSION,
                asset_id=asset_id,
                image_width=width,
                image_height=height,
                ocr_boxes=boxes,
                citations=citations,
                limitations=[*limitations, "plot_axes_not_detected"],
            )
        x_ticks, y_ticks = self._ticks(boxes, bounds)
        x_transform = self._fit(x_ticks, expected_slope=1)
        y_transform = self._fit(y_ticks, expected_slope=-1)
        if x_transform is None:
            limitations.append("x_axis_requires_three_reliable_numeric_ticks")
        if y_transform is None:
            limitations.append("y_axis_requires_three_reliable_numeric_ticks")
        if x_transform is None or y_transform is None:
            return ChartCalibrationResponse(
                status="unavailable",
                method=METHOD_VERSION,
                asset_id=asset_id,
                image_width=width,
                image_height=height,
                plot_bounds=bounds,
                ocr_boxes=boxes,
                x_ticks=x_ticks,
                y_ticks=y_ticks,
                x_transform=x_transform,
                y_transform=y_transform,
                citations=citations,
                limitations=limitations,
            )
        if x_transform.r_squared < self.minimum_fit_r_squared:
            limitations.append("x_axis_fit_quality_insufficient")
        if y_transform.r_squared < self.minimum_fit_r_squared:
            limitations.append("y_axis_fit_quality_insufficient")
        candidates = self._series_pixels(
            image, bounds, max_points=max(10, min(int(max_points), 240))
        )
        if not candidates:
            limitations.append("colored_curve_not_detected")
        ocr_confidence = float(
            np.mean([item.confidence for item in [*x_ticks, *y_ticks]])
        )
        coverage_quality = min(1.0, (candidates[0][1] / 0.75)) if candidates else 0.0
        confidence = (
            0.15 * 0.95
            + 0.30 * (0.70 * x_transform.r_squared + 0.30 * ocr_confidence)
            + 0.30 * (0.70 * y_transform.r_squared + 0.30 * ocr_confidence)
            + 0.25 * coverage_quality
        )
        confidence = max(0.0, min(float(confidence), 1.0))
        fit_ok = (
            x_transform.r_squared >= self.minimum_fit_r_squared
            and y_transform.r_squared >= self.minimum_fit_r_squared
        )
        output_ok = bool(candidates) and fit_ok and confidence >= self.minimum_output_confidence
        series = (
            self._transform_series(
                candidates,
                x_transform,
                y_transform,
                list(target_x_values or [])[:40],
            )
            if output_ok
            else []
        )
        if not output_ok and "numeric_output_blocked_by_quality_gate" not in limitations:
            limitations.append("numeric_output_blocked_by_quality_gate")
        return ChartCalibrationResponse(
            status="completed" if output_ok else "limited",
            method=METHOD_VERSION,
            asset_id=asset_id,
            image_width=width,
            image_height=height,
            plot_bounds=bounds,
            ocr_boxes=boxes,
            x_ticks=x_ticks,
            y_ticks=y_ticks,
            x_transform=x_transform,
            y_transform=y_transform,
            series=series,
            confidence=confidence,
            citations=citations,
            limitations=list(dict.fromkeys(limitations)),
            numeric_values_available=output_ok,
        )
