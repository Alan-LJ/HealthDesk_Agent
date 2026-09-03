from __future__ import annotations

from datetime import datetime, timedelta, timezone

from healthdesk_agent.environment_policy import (
    describe_environment_freshness,
    is_point_measurement,
)
from healthdesk_agent.schemas import AgentThresholds


NOW = datetime(2026, 8, 29, 3, 0, tzinfo=timezone.utc)


def _environment(age_seconds: int, *, point: bool = True, complete: bool = True):
    return {
        "sensor_kind": "environment",
        "sensor_id": "ykt-test",
        "observed_at": (NOW - timedelta(seconds=age_seconds)).isoformat(),
        "quality": "high",
        "confidence": 0.95,
        "payload": {
            "point_measurement_complete": complete if point else False,
            "temperature_c": 24.0,
            "humidity_percent": 50.0,
        },
    }


def test_point_measurement_remains_context_not_realtime_after_five_minutes():
    result = describe_environment_freshness(
        _environment(301), AgentThresholds(), now=NOW
    )

    assert result is not None
    assert result["measurement_mode"] == "point_measurement"
    assert result["valid_for_context"] is True
    assert result["stale"] is False
    assert result["real_time"] is False
    assert result["measured_at"] == (NOW - timedelta(seconds=301)).isoformat()


def test_point_measurement_expires_after_eight_hours():
    thresholds = AgentThresholds()
    boundary = describe_environment_freshness(
        _environment(8 * 60 * 60), thresholds, now=NOW
    )
    expired = describe_environment_freshness(
        _environment(8 * 60 * 60 + 1), thresholds, now=NOW
    )

    assert boundary is not None and boundary["valid_for_context"] is True
    assert expired is not None and expired["valid_for_context"] is False
    assert expired["stale"] is True


def test_continuous_environment_keeps_short_freshness_window():
    thresholds = AgentThresholds(environment_stale_after_sec=300)
    fresh = describe_environment_freshness(
        _environment(300, point=False), thresholds, now=NOW
    )
    stale = describe_environment_freshness(
        _environment(301, point=False), thresholds, now=NOW
    )

    assert fresh is not None and fresh["real_time"] is True
    assert stale is not None and stale["valid_for_context"] is False


def test_periodic_environment_uses_twice_the_refresh_interval():
    feature = _environment(1199)
    feature["payload"].update(
        {
            "measurement_mode": "periodic_snapshot",
            "refresh_interval_sec": 600,
        }
    )
    fresh = describe_environment_freshness(feature, AgentThresholds(), now=NOW)
    feature["observed_at"] = (NOW - timedelta(seconds=1201)).isoformat()
    stale = describe_environment_freshness(feature, AgentThresholds(), now=NOW)

    assert fresh is not None
    assert fresh["measurement_mode"] == "periodic_snapshot"
    assert fresh["valid_for_seconds"] == 1200
    assert fresh["valid_for_context"] is True
    assert fresh["real_time"] is False
    assert stale is not None and stale["valid_for_context"] is False
    assert is_point_measurement(feature) is False


def test_incomplete_measurement_uses_continuous_freshness_semantics():
    result = describe_environment_freshness(
        _environment(301, point=True, complete=False), AgentThresholds(), now=NOW
    )

    assert result is not None
    assert result["measurement_mode"] == "continuous"
    assert result["valid_for_context"] is False


def test_legacy_point_sensor_suffix_is_explicitly_supported():
    feature = _environment(600, point=False)
    feature["sensor_id"] = "legacy-ykt-point"
    assert is_point_measurement(feature) is True
