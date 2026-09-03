"""Shared freshness semantics for point-in-time and continuous environment data."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from .schemas import AgentThresholds


def _utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _timestamp(value: Any) -> datetime | None:
    if isinstance(value, datetime):
        return _utc(value)
    if not value:
        return None
    try:
        return _utc(datetime.fromisoformat(str(value).replace("Z", "+00:00")))
    except ValueError:
        return None


def is_point_measurement(feature: dict[str, Any] | None) -> bool:
    if not feature:
        return False
    payload = feature.get("payload") or {}
    if payload.get("measurement_mode") == "periodic_snapshot":
        return False
    return bool(
        payload.get("point_measurement_complete")
        or str(feature.get("sensor_id") or "").lower().endswith("-point")
    )


def describe_environment_freshness(
    feature: dict[str, Any] | None,
    thresholds: AgentThresholds,
    *,
    now: datetime | None = None,
) -> dict[str, Any] | None:
    """Decorate one environment feature with the single project-wide policy."""

    if not feature:
        return None
    measured_at = _timestamp(feature.get("observed_at"))
    current = _utc(now or datetime.now(timezone.utc))
    age = max(0.0, (current - measured_at).total_seconds()) if measured_at else None
    payload = feature.get("payload") or {}
    measurement_mode = str(payload.get("measurement_mode") or "")
    point = is_point_measurement(feature)
    if measurement_mode == "periodic_snapshot":
        refresh_interval = int(payload.get("refresh_interval_sec") or 600)
        valid_for = max(thresholds.environment_stale_after_sec, refresh_interval * 2)
    else:
        valid_for = (
            thresholds.environment_point_valid_sec
            if point
            else thresholds.environment_stale_after_sec
        )
    usable = age is not None and age <= valid_for
    value = dict(feature)
    value.update(
        {
            "age_seconds": age,
            "stale": not usable,
            "measurement_mode": (
                "periodic_snapshot"
                if measurement_mode == "periodic_snapshot"
                else ("point_measurement" if point else "continuous")
            ),
            "measured_at": measured_at.isoformat() if measured_at else None,
            "valid_for_context": usable,
            "valid_for_seconds": valid_for,
            "real_time": bool(not point and measurement_mode != "periodic_snapshot" and usable),
        }
    )
    return value
