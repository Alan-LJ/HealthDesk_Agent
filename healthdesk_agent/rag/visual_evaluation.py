"""Offline metrics for visual retrieval and structured chart contracts."""

from __future__ import annotations

import math
import time
from statistics import mean
from typing import Any, Iterable

from .service import HealthKnowledgeService


def _percentile(values: list[float], percentile: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    index = max(0, min(math.ceil(percentile * len(ordered)) - 1, len(ordered) - 1))
    return ordered[index]


def evaluate_visual_retrieval(
    service: HealthKnowledgeService,
    cases: Iterable[dict[str, Any]],
    *,
    k_values: tuple[int, ...] = (1, 3, 5),
    use_dense: bool = True,
    minimum_score: float = 0.2,
) -> dict[str, Any]:
    """Evaluate retrieval without invoking the VLM or uploading any asset."""

    normalized_k = tuple(sorted({max(1, min(int(value), 12)) for value in k_values}))
    maximum_k = max(normalized_k, default=5)
    rows: list[dict[str, Any]] = []
    latencies: list[float] = []
    reciprocal_ranks: list[float] = []
    recalls: dict[int, list[float]] = {value: [] for value in normalized_k}
    hit_rates: dict[int, list[float]] = {value: [] for value in normalized_k}
    for raw in cases:
        query = str(raw.get("query") or "").strip()
        relevant = {
            str(value)
            for value in raw.get("relevant_asset_ids", [])
            if str(value).strip()
        }
        started = time.perf_counter()
        result = service.search_visual(
            query,
            top_k=maximum_k,
            domains=list(raw.get("domains") or []),
            audience=str(raw.get("audience") or "health"),
            use_dense=use_dense,
            minimum_score=minimum_score,
        )
        latency_ms = (time.perf_counter() - started) * 1000
        latencies.append(latency_ms)
        retrieved = [str(hit.get("asset_id")) for hit in result.get("hits", [])]
        first_rank = next(
            (index for index, asset_id in enumerate(retrieved, 1) if asset_id in relevant),
            None,
        )
        reciprocal_ranks.append(0.0 if first_rank is None else 1.0 / first_rank)
        for value in normalized_k:
            selected = set(retrieved[:value])
            matched = len(selected & relevant)
            recalls[value].append(matched / max(1, len(relevant)))
            hit_rates[value].append(1.0 if matched else 0.0)
        rows.append(
            {
                "case_id": raw.get("case_id") or query,
                "query": query,
                "relevant_asset_ids": sorted(relevant),
                "retrieved_asset_ids": retrieved,
                "first_relevant_rank": first_rank,
                "latency_ms": round(latency_ms, 3),
                "retrieval_mode": result.get("retrieval_mode"),
            }
        )
    return {
        "case_count": len(rows),
        "recall_at_k": {
            str(value): round(mean(recalls[value]), 6) if recalls[value] else 0.0
            for value in normalized_k
        },
        "hit_rate_at_k": {
            str(value): round(mean(hit_rates[value]), 6) if hit_rates[value] else 0.0
            for value in normalized_k
        },
        "mrr": round(mean(reciprocal_ranks), 6) if reciprocal_ranks else 0.0,
        "latency_ms": {
            "mean": round(mean(latencies), 3) if latencies else 0.0,
            "p50": round(_percentile(latencies, 0.5), 3),
            "p95": round(_percentile(latencies, 0.95), 3),
        },
        "remote_images_sent": 0,
        "cases": rows,
    }


def score_chart_contract(
    result: dict[str, Any],
    expected: dict[str, Any],
) -> dict[str, Any]:
    """Score fields that can be reviewed without claiming exact curve values."""

    chart = dict(result.get("chart_structure") or {})
    y_axes = list(chart.get("y_axes") or [])
    series = list(chart.get("series") or [])
    actual = {
        "title": str(chart.get("title") or "").lower(),
        "chart_type": str(chart.get("chart_type") or "").lower(),
        "x_unit": str((chart.get("x_axis") or {}).get("unit") or "").lower(),
        "y_units": {str(item.get("unit") or "").lower() for item in y_axes},
        "series_names": {
            str(item.get("name") or item.get("legend_label") or "").lower()
            for item in series
        },
        "trend_text": " ".join(
            [
                *[str(value) for value in chart.get("overall_trends") or []],
                *[
                    str(item.get("trend") or "")
                    for item in series
                ],
            ]
        ).lower(),
    }
    checks = {
        "title": str(expected.get("title_contains") or "").lower() in actual["title"],
        "chart_type": (
            not expected.get("chart_type")
            or str(expected["chart_type"]).lower() == actual["chart_type"]
        ),
        "x_unit": (
            not expected.get("x_unit")
            or str(expected["x_unit"]).lower() == actual["x_unit"]
        ),
        "y_units": {
            str(value).lower() for value in expected.get("y_units", [])
        }.issubset(actual["y_units"]),
        "series_names": {
            str(value).lower() for value in expected.get("series_names", [])
        }.issubset(actual["series_names"]),
        "trend_terms": all(
            str(value).lower() in actual["trend_text"]
            for value in expected.get("trend_terms", [])
        ),
    }
    return {
        "score": round(sum(checks.values()) / len(checks), 6),
        "checks": checks,
        "exact_curve_values_scored": False,
    }


def score_curve_calibration(
    result: dict[str, Any],
    expected_points: Iterable[dict[str, Any]],
    *,
    y_absolute_tolerance: float = 1.0,
) -> dict[str, Any]:
    """Score quality-gated numeric curve points against reviewed ground truth."""

    expected = list(expected_points)
    series = list(result.get("series") or [])
    actual_points = (
        list(series[0].get("target_points") or series[0].get("points") or [])
        if series
        else []
    )
    rows: list[dict[str, Any]] = []
    errors: list[float] = []
    for item in expected:
        target_x = float(item["x"])
        target_y = float(item["y"])
        nearest = min(
            actual_points,
            key=lambda point: abs(float(point.get("x", math.inf)) - target_x),
            default=None,
        )
        if nearest is None:
            rows.append({"x": target_x, "expected_y": target_y, "matched": False})
            continue
        error = abs(float(nearest["y"]) - target_y)
        errors.append(error)
        rows.append(
            {
                "x": target_x,
                "expected_y": target_y,
                "actual_x": float(nearest["x"]),
                "actual_y": float(nearest["y"]),
                "absolute_error": round(error, 6),
                "matched": error <= y_absolute_tolerance,
            }
        )
    matched = sum(1 for row in rows if row.get("matched"))
    return {
        "numeric_values_available": bool(result.get("numeric_values_available")),
        "case_count": len(rows),
        "within_tolerance_rate": round(matched / max(1, len(rows)), 6),
        "mean_absolute_error": round(mean(errors), 6) if errors else None,
        "y_absolute_tolerance": y_absolute_tolerance,
        "cases": rows,
    }


def evaluate_curve_calibration(
    service: HealthKnowledgeService,
    cases: Iterable[dict[str, Any]],
    *,
    y_absolute_tolerance: float = 1.0,
) -> dict[str, Any]:
    """Run local calibration cases; no VLM call or image upload is involved."""

    rows: list[dict[str, Any]] = []
    latencies: list[float] = []
    scores: list[float] = []
    completed = 0
    for raw in cases:
        expected = list(raw.get("expected_points") or [])
        targets = list(raw.get("target_x_values") or [item["x"] for item in expected])
        started = time.perf_counter()
        result = service.calibrate_chart_coordinates(
            str(raw.get("asset_id") or ""),
            question=str(raw.get("question") or ""),
            target_x_values=[float(value) for value in targets],
            max_points=int(raw.get("max_points") or 80),
        )
        latency_ms = (time.perf_counter() - started) * 1000
        latencies.append(latency_ms)
        scored = score_curve_calibration(
            result,
            expected,
            y_absolute_tolerance=y_absolute_tolerance,
        )
        if result.get("status") == "completed":
            completed += 1
        scores.append(float(scored["within_tolerance_rate"]))
        rows.append(
            {
                "case_id": raw.get("case_id") or raw.get("asset_id"),
                "asset_id": raw.get("asset_id"),
                "status": result.get("status"),
                "confidence": result.get("confidence"),
                "limitations": result.get("limitations") or [],
                "latency_ms": round(latency_ms, 3),
                "score": scored,
            }
        )
    return {
        "case_count": len(rows),
        "completed_rate": round(completed / max(1, len(rows)), 6),
        "within_tolerance_rate": round(mean(scores), 6) if scores else 0.0,
        "latency_ms": {
            "mean": round(mean(latencies), 3) if latencies else 0.0,
            "p50": round(_percentile(latencies, 0.5), 3),
            "p95": round(_percentile(latencies, 0.95), 3),
        },
        "remote_images_sent": 0,
        "cases": rows,
    }
