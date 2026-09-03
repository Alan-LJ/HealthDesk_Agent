"""Build model-ready windows from trusted FeatureEnvelope history."""

from __future__ import annotations

import math
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from statistics import fmean
from typing import Any, Iterable

from ..environment_policy import describe_environment_freshness
from ..repository import AgentRepository
from ..schemas import (
    ActivityContextPayload,
    FusionMetricSummary,
    FusionWindow,
    QualityLevel,
    SensorKind,
)


CORE_SENSOR_KINDS: tuple[SensorKind, ...] = (
    "ppg_vital",
    "environment",
    "posture",
    "activity_context",
)

METRIC_FIELDS: dict[str, dict[str, str]] = {
    "ppg_vital": {
        "heart_rate_bpm": "BPM",
        "avg_hr_30s": "BPM",
        "avg_hr_60s": "BPM",
        "rmssd_ms": "ms",
        "rr_count_60s": "count",
    },
    "environment": {
        "temperature_c": "°C",
        "humidity_percent": "%RH",
    },
    "posture": {
        "score": "score",
        "neck_inclination_deg": "deg",
        "head_tilt_deg": "deg",
        "shoulder_tilt_deg": "deg",
        "head_angle_deg": "deg",
        "spine_angle_deg": "deg",
        "shoulder_angle_deg": "deg",
        "screen_distance_cm": "cm",
        "screen_distance_confidence": "ratio",
        "head_yaw_deg": "deg",
        "head_pitch_deg": "deg",
        "head_roll_deg": "deg",
    },
    "activity_context": {
        "state_elapsed_sec": "s",
        "continuous_work_sec": "s",
        "time_since_last_rest_sec": "s",
        "work_seconds_today": "s",
        "rest_seconds_today": "s",
        "exercise_seconds_today": "s",
        "meal_seconds_today": "s",
    },
}

QUALITY_WEIGHTS: dict[str, float] = {
    "unknown": 0.0,
    "low": 0.35,
    "medium": 0.7,
    "high": 1.0,
}


def _aware_utc(value: datetime | None) -> datetime:
    current = value or datetime.now(timezone.utc)
    if current.tzinfo is None:
        return current.replace(tzinfo=timezone.utc)
    return current.astimezone(timezone.utc)


def _parse_timestamp(value: Any) -> datetime:
    parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    return _aware_utc(parsed)


def _percentile(values: list[float], quantile: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    if len(ordered) == 1:
        return ordered[0]
    position = (len(ordered) - 1) * quantile
    lower = math.floor(position)
    upper = math.ceil(position)
    if lower == upper:
        return ordered[lower]
    weight = position - lower
    return ordered[lower] * (1.0 - weight) + ordered[upper] * weight


def _slope_per_minute(points: list[tuple[datetime, float]]) -> float | None:
    if len(points) < 2:
        return None
    origin = points[0][0]
    xs = [(timestamp - origin).total_seconds() / 60.0 for timestamp, _ in points]
    ys = [value for _, value in points]
    x_mean = fmean(xs)
    y_mean = fmean(ys)
    denominator = sum((value - x_mean) ** 2 for value in xs)
    if denominator <= 0:
        return None
    return sum(
        (x_value - x_mean) * (y_value - y_mean)
        for x_value, y_value in zip(xs, ys)
    ) / denominator


def _quality_from_confidence(confidence: float) -> QualityLevel:
    if confidence >= 0.8:
        return "high"
    if confidence >= 0.55:
        return "medium"
    if confidence > 0:
        return "low"
    return "unknown"


def _effective_confidence(event: dict[str, Any]) -> float:
    confidence = max(0.0, min(float(event.get("confidence") or 0.0), 1.0))
    return confidence * QUALITY_WEIGHTS.get(str(event.get("quality")), 0.0)


class FusionWindowService:
    """Align heterogeneous events without interpreting them as health risk."""

    def __init__(
        self,
        repository: AgentRepository,
        *,
        required_sensor_kinds: Iterable[SensorKind] = CORE_SENSOR_KINDS,
    ) -> None:
        self.repository = repository
        self.required_sensor_kinds = tuple(dict.fromkeys(required_sensor_kinds))

    def latest(self, minutes: int = 1, *, end: datetime | None = None) -> FusionWindow:
        safe_minutes = self._safe_window_minutes(minutes)
        window_end = _aware_utc(end)
        return self.build(window_end - timedelta(minutes=safe_minutes), window_end)

    def build(self, started_at: datetime, ended_at: datetime) -> FusionWindow:
        start = _aware_utc(started_at)
        end = _aware_utc(ended_at)
        minutes = self._window_minutes(start, end)
        events = self.repository.feature_range(start, end, self.required_sensor_kinds)
        activity_before = self.repository.latest_before("activity_context", start)
        environment_before = self.repository.latest_before("environment", start)
        return self._from_events(
            start,
            end,
            minutes,
            events,
            activity_before,
            environment_before,
        )

    def series(
        self,
        started_at: datetime,
        ended_at: datetime,
        *,
        window_minutes: int = 1,
    ) -> list[FusionWindow]:
        start = _aware_utc(started_at)
        end = _aware_utc(ended_at)
        if end <= start:
            raise ValueError("ended_at must be after started_at")
        step_minutes = self._safe_window_minutes(window_minutes)
        step = timedelta(minutes=step_minutes)
        window_count = math.ceil((end - start).total_seconds() / step.total_seconds())
        if window_count > 1440:
            raise ValueError("Fusion series is limited to 1440 windows")

        events = self.repository.feature_range(start, end, self.required_sensor_kinds)
        latest_activity = self.repository.latest_before("activity_context", start)
        latest_environment = self.repository.latest_before("environment", start)
        windows: list[FusionWindow] = []
        event_index = 0
        cursor = start
        while cursor < end:
            window_end = min(end, cursor + step)
            chunk: list[dict[str, Any]] = []
            while event_index < len(events):
                event = events[event_index]
                observed_at = _parse_timestamp(event["observed_at"])
                if observed_at >= window_end:
                    break
                chunk.append(event)
                event_index += 1
                if event["sensor_kind"] == "activity_context":
                    latest_activity = event
                elif event["sensor_kind"] == "environment":
                    latest_environment = event
            windows.append(
                self._from_events(
                    cursor,
                    window_end,
                    self._window_minutes(cursor, window_end),
                    chunk,
                    latest_activity,
                    latest_environment,
                )
            )
            cursor = window_end
        return windows

    def _from_events(
        self,
        start: datetime,
        end: datetime,
        minutes: int,
        events: list[dict[str, Any]],
        activity_fallback: dict[str, Any] | None,
        environment_fallback: dict[str, Any] | None,
    ) -> FusionWindow:
        events_by_kind: dict[str, list[dict[str, Any]]] = defaultdict(list)
        source_sensor_ids: dict[str, set[str]] = defaultdict(set)
        for event in events:
            kind = str(event["sensor_kind"])
            events_by_kind[kind].append(event)
            source_sensor_ids[kind].add(str(event["sensor_id"]))

        activity_event = (
            events_by_kind.get("activity_context", [])[-1]
            if events_by_kind.get("activity_context")
            else activity_fallback
        )
        activity_context: ActivityContextPayload | None = None
        if activity_event is not None:
            age = (end - _parse_timestamp(activity_event["observed_at"])).total_seconds()
            stale_after = self.repository.get_thresholds().activity_stale_after_sec
            if 0 <= age <= stale_after:
                activity_context = ActivityContextPayload.model_validate(
                    activity_event["payload"]
                )
                source_sensor_ids["activity_context"].add(
                    str(activity_event["sensor_id"])
                )

        environment_events = events_by_kind.get("environment", [])
        raw_environment_event = (
            environment_events[-1] if environment_events else environment_fallback
        )
        environment_freshness = describe_environment_freshness(
            raw_environment_event,
            self.repository.get_thresholds(),
            now=end,
        )
        environment_event = (
            raw_environment_event
            if environment_freshness
            and environment_freshness["valid_for_context"]
            else None
        )
        environment_is_point = bool(
            environment_freshness
            and environment_freshness["measurement_mode"] == "point_measurement"
        )
        environment_carried_forward = (
            environment_event is not None and not environment_events
        )
        if environment_event is not None:
            source_sensor_ids["environment"].add(
                str(environment_event["sensor_id"])
            )

        metric_points: dict[
            str, list[tuple[datetime, float, dict[str, Any]]]
        ] = defaultdict(list)
        for event in events:
            kind = str(event["sensor_kind"])
            # Environment is a point measurement. Use only the selected snapshot
            # below instead of treating repeated GATT polls as a continuous signal.
            if kind == "environment":
                continue
            payload = event.get("payload") or {}
            observed_at = _parse_timestamp(event["observed_at"])
            for field in METRIC_FIELDS.get(kind, {}):
                raw = payload.get(field)
                if isinstance(raw, bool) or not isinstance(raw, (int, float)):
                    continue
                value = float(raw)
                if math.isfinite(value):
                    metric_points[field].append((observed_at, value, event))

        if environment_event is not None:
            point_event = dict(environment_event)
            point_event["_point_measurement"] = environment_is_point
            point_event["_carried_forward"] = environment_carried_forward
            observed_at = _parse_timestamp(point_event["observed_at"])
            payload = point_event.get("payload") or {}
            for field in METRIC_FIELDS["environment"]:
                raw = payload.get(field)
                if isinstance(raw, bool) or not isinstance(raw, (int, float)):
                    continue
                value = float(raw)
                if math.isfinite(value):
                    metric_points[field].append((observed_at, value, point_event))

        # A carried activity context is still useful in an empty minute window.
        if activity_context is not None and not events_by_kind.get("activity_context"):
            synthetic = activity_event or {}
            observed_at = _parse_timestamp(synthetic["observed_at"])
            payload = synthetic.get("payload") or {}
            for field in METRIC_FIELDS["activity_context"]:
                raw = payload.get(field)
                if isinstance(raw, bool) or not isinstance(raw, (int, float)):
                    continue
                value = float(raw)
                if math.isfinite(value):
                    metric_points[field].append((observed_at, value, synthetic))

        metric_summaries: dict[str, FusionMetricSummary] = {}
        for metric, points in metric_points.items():
            points.sort(key=lambda item: item[0])
            values = [point[1] for point in points]
            minute_buckets = {
                point[0].replace(second=0, microsecond=0) for point in points
            }
            point_measurement = all(
                bool(point[2].get("_point_measurement")) for point in points
            )
            covered_minute_count = minutes if point_measurement else len(minute_buckets)
            coverage = (
                1.0
                if point_measurement
                else min(1.0, len(minute_buckets) / max(1, minutes))
            )
            effective = fmean(_effective_confidence(point[2]) for point in points)
            confidence = max(0.0, min(effective * coverage, 1.0))
            unit = next(
                (
                    fields[metric]
                    for fields in METRIC_FIELDS.values()
                    if metric in fields
                ),
                "",
            )
            metric_summaries[metric] = FusionMetricSummary(
                metric=metric,
                unit=unit,
                latest=values[-1],
                mean=fmean(values),
                minimum=min(values),
                maximum=max(values),
                p10=_percentile(values, 0.1),
                p90=_percentile(values, 0.9),
                slope_per_minute=_slope_per_minute(
                    [(point[0], point[1]) for point in points]
                ),
                sample_count=len(values),
                covered_minute_count=covered_minute_count,
                coverage_ratio=coverage,
                quality=_quality_from_confidence(confidence),
                confidence=confidence,
                latest_observed_at=points[-1][0],
            )

        kind_coverages: list[float] = []
        kind_confidences: list[float] = []
        present: list[SensorKind] = []
        for kind in self.required_sensor_kinds:
            kind_events = events_by_kind.get(kind, [])
            if kind == "activity_context" and activity_context is not None:
                kind_coverage = 1.0
                confidence_event = kind_events[-1] if kind_events else activity_event
                kind_confidence = _effective_confidence(confidence_event or {})
                present.append(kind)
            elif kind == "environment":
                if environment_event is not None:
                    kind_coverage = 1.0
                    kind_confidence = _effective_confidence(environment_event)
                    present.append(kind)
                else:
                    kind_coverage = 0.0
                    kind_confidence = 0.0
            elif kind_events:
                buckets = {
                    _parse_timestamp(event["observed_at"]).replace(
                        second=0, microsecond=0
                    )
                    for event in kind_events
                }
                kind_coverage = min(1.0, len(buckets) / max(1, minutes))
                kind_confidence = fmean(
                    _effective_confidence(event) for event in kind_events
                )
                present.append(kind)
            else:
                kind_coverage = 0.0
                kind_confidence = 0.0
            kind_coverages.append(kind_coverage)
            kind_confidences.append(kind_confidence * kind_coverage)

        coverage_ratio = fmean(kind_coverages) if kind_coverages else 0.0
        confidence = fmean(kind_confidences) if kind_confidences else 0.0
        missing = [kind for kind in self.required_sensor_kinds if kind not in present]
        carried_forward: list[SensorKind] = []
        carried_forward_age_seconds: dict[str, float] = {}
        if activity_context is not None and not events_by_kind.get("activity_context"):
            carried_forward.append("activity_context")
            carried_forward_age_seconds["activity_context"] = max(
                0.0,
                (end - _parse_timestamp(activity_event["observed_at"])).total_seconds(),
            )
        if environment_carried_forward:
            carried_forward.append("environment")
            carried_forward_age_seconds["environment"] = max(
                0.0,
                (end - _parse_timestamp(environment_event["observed_at"])).total_seconds(),
            )
        elif environment_freshness and not environment_freshness["valid_for_context"]:
            carried_forward_age_seconds["environment"] = float(
                environment_freshness.get("age_seconds") or 0.0
            )
        context_metadata: dict[str, dict[str, Any]] = {}
        if environment_freshness:
            context_metadata["environment"] = {
                key: environment_freshness.get(key)
                for key in (
                    "measurement_mode",
                    "measured_at",
                    "age_seconds",
                    "valid_for_context",
                    "valid_for_seconds",
                    "real_time",
                )
            }
        return FusionWindow(
            window_start=start,
            window_end=end,
            window_minutes=minutes,
            required_sensor_kinds=list(self.required_sensor_kinds),
            present_sensor_kinds=present,
            missing_sensor_kinds=missing,
            carried_forward_sensor_kinds=carried_forward,
            carried_forward_age_seconds=carried_forward_age_seconds,
            context_metadata=context_metadata,
            source_event_counts={
                kind: len(kind_events) for kind, kind_events in events_by_kind.items()
            },
            source_sensor_ids={
                kind: sorted(sensor_ids)
                for kind, sensor_ids in source_sensor_ids.items()
            },
            metrics=metric_summaries,
            activity_context=activity_context,
            coverage_ratio=coverage_ratio,
            quality=_quality_from_confidence(confidence),
            confidence=confidence,
        )

    @staticmethod
    def _safe_window_minutes(value: int) -> int:
        minutes = int(value)
        if not 1 <= minutes <= 1440:
            raise ValueError("window_minutes must be between 1 and 1440")
        return minutes

    @staticmethod
    def _window_minutes(start: datetime, end: datetime) -> int:
        if end <= start:
            raise ValueError("ended_at must be after started_at")
        minutes = math.ceil((end - start).total_seconds() / 60.0)
        if not 1 <= minutes <= 1440:
            raise ValueError("Fusion window must be between 1 minute and 24 hours")
        return minutes
