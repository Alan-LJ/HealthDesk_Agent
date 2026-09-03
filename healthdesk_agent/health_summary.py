"""Bounded health-history summaries exposed to the Agent as semantic evidence."""

from __future__ import annotations

from collections import Counter, defaultdict
from datetime import date, datetime, time, timedelta, timezone
from typing import Literal

from pydantic import Field

from .health_archive import numeric_stats
from .repository import AgentRepository
from .schemas import MetricName, StrictModel


BEIJING = timezone(timedelta(hours=8), name="Asia/Shanghai")
METRIC_FIELDS: dict[MetricName, tuple[str, str, str]] = {
    "heart_rate_bpm": ("ppg_vital", "heart_rate_bpm", "BPM"),
    "rmssd_ms": ("ppg_vital", "rmssd_ms", "ms"),
    "temperature_c": ("environment", "temperature_c", "degC"),
    "humidity_percent": ("environment", "humidity_percent", "%RH"),
    "posture_score": ("posture", "score", "score"),
    "screen_distance_cm": ("posture", "screen_distance_cm", "cm"),
}


class HealthSummaryQuery(StrictModel):
    period: Literal["day", "week", "month"] = "day"
    anchor_date: date | None = None
    metrics: list[MetricName] = Field(default_factory=list, max_length=6)


class HealthSummaryResult(StrictModel):
    period: dict[str, object]
    coverage: dict[str, object]
    metrics: dict[str, dict[str, object]]
    quality: dict[str, int]
    reminders: dict[str, object]
    limitations: list[str] = Field(default_factory=list, max_length=20)


def _period_bounds(query: HealthSummaryQuery, now: datetime | None = None) -> tuple[datetime, datetime]:
    current = (now or datetime.now(timezone.utc)).astimezone(BEIJING)
    anchor = query.anchor_date or current.date()
    if query.period == "day":
        first = anchor
        last_exclusive = first + timedelta(days=1)
    elif query.period == "week":
        first = anchor - timedelta(days=anchor.weekday())
        last_exclusive = first + timedelta(days=7)
    else:
        first = anchor.replace(day=1)
        last_exclusive = (
            first.replace(year=first.year + 1, month=1)
            if first.month == 12
            else first.replace(month=first.month + 1)
        )
    local_start = datetime.combine(first, time.min, tzinfo=BEIJING)
    local_end = datetime.combine(last_exclusive, time.min, tzinfo=BEIJING)
    return local_start.astimezone(timezone.utc), local_end.astimezone(timezone.utc)


class HealthSummaryService:
    """Aggregate local derived features without exposing complete raw events."""

    def __init__(self, repository: AgentRepository) -> None:
        self.repository = repository

    def query(
        self,
        query: HealthSummaryQuery,
        *,
        now: datetime | None = None,
    ) -> HealthSummaryResult:
        start, end = _period_bounds(query, now)
        requested = query.metrics or list(METRIC_FIELDS)
        kinds = sorted({METRIC_FIELDS[metric][0] for metric in requested})
        events = self.repository.feature_range(start, end, kinds, limit=100000)
        values: dict[str, list[tuple[datetime, float]]] = defaultdict(list)
        quality: Counter[str] = Counter()
        present_kinds: set[str] = set()
        for event in events:
            present_kinds.add(str(event["sensor_kind"]))
            quality[str(event.get("quality") or "unknown")] += 1
            payload = event.get("payload") or {}
            observed = datetime.fromisoformat(str(event["observed_at"]).replace("Z", "+00:00"))
            for metric in requested:
                sensor_kind, field, _unit = METRIC_FIELDS[metric]
                value = payload.get(field) if event["sensor_kind"] == sensor_kind else None
                if isinstance(value, (int, float)) and not isinstance(value, bool):
                    values[metric].append((observed, float(value)))

        metrics: dict[str, dict[str, object]] = {}
        for metric in requested:
            rows = sorted(values.get(metric, []), key=lambda item: item[0])
            unit = METRIC_FIELDS[metric][2]
            if not rows:
                metrics[metric] = {"unit": unit, "sample_count": 0, "status": "unavailable"}
                continue
            numbers = [item[1] for item in rows]
            stats = numeric_stats(numbers)
            change = numbers[-1] - numbers[0] if len(numbers) > 1 else 0.0
            direction = "stable" if abs(change) < 0.01 else "up" if change > 0 else "down"
            metrics[metric] = {
                "unit": unit,
                "sample_count": len(numbers),
                "minimum": stats["min"],
                "maximum": stats["max"],
                "mean": stats["mean"],
                "latest": round(numbers[-1], 2),
                "latest_observed_at": rows[-1][0].astimezone(BEIJING).isoformat(),
                "trend": direction,
                "change": round(change, 2),
                "status": "available",
            }

        decisions = self.repository.reminder_decisions_range(start, end)
        actions = Counter(str(item["action"]) for item in decisions)
        calendar_days = max(1, (end.astimezone(BEIJING).date() - start.astimezone(BEIJING).date()).days)
        days_with_data = len(
            {
                datetime.fromisoformat(str(item["observed_at"]).replace("Z", "+00:00"))
                .astimezone(BEIJING)
                .date()
                for item in events
            }
        )
        limitations = []
        if not events:
            limitations.append("no_feature_data_in_period")
        if len(events) >= 100000:
            limitations.append("feature_limit_reached")
        return HealthSummaryResult(
            period={
                "type": query.period,
                "start": start.astimezone(BEIJING).isoformat(),
                "end_exclusive": end.astimezone(BEIJING).isoformat(),
                "timezone": "Asia/Shanghai",
            },
            coverage={
                "event_count": len(events),
                "calendar_days": calendar_days,
                "days_with_data": days_with_data,
                "day_coverage_ratio": round(days_with_data / calendar_days, 4),
                "sensor_kinds": sorted(present_kinds),
            },
            metrics=metrics,
            quality=dict(quality),
            reminders={
                "decision_count": len(decisions),
                "actions": dict(actions),
            },
            limitations=limitations,
        )
