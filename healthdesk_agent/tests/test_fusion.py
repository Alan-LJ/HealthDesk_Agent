from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from healthdesk_agent.activity_state import ActivityStateTracker, activity_context_feature
from healthdesk_agent.api import create_app
from healthdesk_agent.fusion import FusionWindowService
from healthdesk_agent.repository import AgentRepository
from healthdesk_agent.schemas import FeatureEnvelope, RiskForecast, UserFeedback
from healthdesk_agent.tools import HealthDeskTools


BEIJING = timezone(timedelta(hours=8))


def _feature(
    kind: str,
    observed_at: datetime,
    payload: dict,
    *,
    sensor_id: str | None = None,
) -> FeatureEnvelope:
    return FeatureEnvelope(
        sensor_id=sensor_id or f"{kind}-test",
        sensor_kind=kind,
        observed_at=observed_at,
        quality="high",
        confidence=0.9,
        payload=payload,
    )


def test_activity_snapshot_becomes_declared_context_feature(tmp_path):
    tracker = ActivityStateTracker(tmp_path)
    tracker.start("work", datetime(2026, 8, 21, 9, 0, tzinfo=BEIJING))
    tracker.switch("rest", datetime(2026, 8, 21, 10, 0, tzinfo=BEIJING))
    tracker.switch("work", datetime(2026, 8, 21, 10, 30, tzinfo=BEIJING))
    observed_at = datetime(2026, 8, 21, 11, 0, tzinfo=BEIJING)

    feature = activity_context_feature(
        tracker.snapshot(as_of=observed_at),
        observed_at=observed_at,
    )

    assert feature.sensor_kind == "activity_context"
    assert feature.payload["activity_state"] == "work"
    assert feature.payload["continuous_work_sec"] == 1800
    assert feature.payload["time_since_last_rest_sec"] == 1800
    assert feature.payload["user_declared"] is True
    assert feature.payload["state_started_at"] == "2026-08-21T02:30:00Z"


def test_fusion_window_aligns_metrics_and_preserves_missingness(tmp_path):
    repository = AgentRepository(tmp_path / "agent.db")
    start = datetime(2026, 8, 21, 4, 0, tzinfo=timezone.utc)
    repository.save_feature(
        _feature(
            "ppg_vital",
            start + timedelta(seconds=30),
            {"heart_rate_bpm": 70, "signal_quality": "high", "confidence": 0.9},
        )
    )
    repository.save_feature(
        _feature(
            "ppg_vital",
            start + timedelta(minutes=2, seconds=30),
            {"heart_rate_bpm": 80, "signal_quality": "high", "confidence": 0.9},
        )
    )
    repository.save_feature(
        _feature(
            "environment",
            start + timedelta(minutes=1),
            {"temperature_c": 24.0, "humidity_percent": 50.0},
        )
    )
    repository.save_feature(
        _feature(
            "posture",
            start + timedelta(minutes=3),
            {
                "posture_state": "attention",
                "score": 60,
                "screen_distance_cm": 45.0,
                "screen_distance_calibrated": True,
                "screen_distance_quality": "high",
                "screen_distance_confidence": 0.9,
            },
        )
    )
    repository.save_feature(
        _feature(
            "activity_context",
            start + timedelta(minutes=4),
            {
                "activity_state": "work",
                "activity_label": "工作",
                "session_id": "work-session",
                "state_started_at": start,
                "state_elapsed_sec": 240,
                "continuous_work_sec": 240,
                "work_seconds_today": 240,
            },
        )
    )

    window = FusionWindowService(repository).build(start, start + timedelta(minutes=5))

    assert window.window_minutes == 5
    assert window.missing_sensor_kinds == []
    assert window.activity_context is not None
    assert window.activity_context.activity_state == "work"
    heart_rate = window.metrics["heart_rate_bpm"]
    assert heart_rate.mean == 75
    assert heart_rate.coverage_ratio == 0.4
    assert heart_rate.slope_per_minute == pytest.approx(5.0)
    assert window.metrics["temperature_c"].latest == 24.0
    assert window.metrics["screen_distance_cm"].latest == 45.0
    assert window.coverage_ratio == pytest.approx(0.65)
    snapshot = HealthDeskTools(repository).get_health_snapshot()
    assert snapshot["activity_context"]["payload"]["activity_state"] == "work"
    assert snapshot["capabilities"]["declared_activity_context"] is True
    assert snapshot["capabilities"]["presence"] is False
    repository.close()


def test_fusion_series_carries_fresh_activity_context_only(tmp_path):
    repository = AgentRepository(tmp_path / "agent.db")
    start = datetime(2026, 8, 21, 4, 0, tzinfo=timezone.utc)
    repository.save_feature(
        _feature(
            "activity_context",
            start + timedelta(seconds=30),
            {
                "activity_state": "work",
                "activity_label": "工作",
                "session_id": "work-session",
                "state_started_at": start,
                "state_elapsed_sec": 30,
                "continuous_work_sec": 30,
            },
        )
    )

    windows = FusionWindowService(repository).series(
        start,
        start + timedelta(minutes=3),
    )

    assert len(windows) == 3
    assert windows[0].activity_context is not None
    assert windows[1].activity_context is not None
    assert windows[1].carried_forward_sensor_kinds == ["activity_context"]
    assert windows[2].activity_context is None
    assert "activity_context" in windows[2].missing_sensor_kinds
    repository.close()


def test_fusion_reuses_environment_point_measurement_without_carrying_vitals(tmp_path):
    repository = AgentRepository(tmp_path / "agent.db")
    measured_at = datetime(2026, 8, 21, 4, 0, tzinfo=timezone.utc)
    repository.save_feature(
        _feature(
            "environment",
            measured_at,
            {"temperature_c": 25.5, "humidity_percent": 48.0},
            sensor_id="ykt-point",
        )
    )
    repository.save_feature(
        _feature(
            "ppg_vital",
            measured_at,
            {"heart_rate_bpm": 72, "signal_quality": "high", "confidence": 0.9},
        )
    )

    window = FusionWindowService(repository).build(
        measured_at + timedelta(minutes=10),
        measured_at + timedelta(minutes=11),
    )

    assert "environment" in window.present_sensor_kinds
    assert "environment" not in window.missing_sensor_kinds
    assert "ppg_vital" in window.missing_sensor_kinds
    assert window.carried_forward_sensor_kinds == ["environment"]
    assert window.carried_forward_age_seconds["environment"] == 11 * 60
    assert window.source_event_counts.get("environment", 0) == 0
    assert window.source_sensor_ids["environment"] == ["ykt-point"]
    assert window.metrics["temperature_c"].latest == 25.5
    assert window.metrics["temperature_c"].coverage_ratio == 1.0
    assert window.metrics["temperature_c"].covered_minute_count == 1
    assert window.metrics["temperature_c"].latest_observed_at == measured_at
    repository.close()


def test_fusion_series_reuses_environment_until_a_new_point_arrives(tmp_path):
    repository = AgentRepository(tmp_path / "agent.db")
    start = datetime(2026, 8, 21, 4, 0, tzinfo=timezone.utc)
    repository.save_feature(
        _feature(
            "environment",
            start + timedelta(seconds=30),
            {"temperature_c": 24.0, "humidity_percent": 50.0},
        )
    )
    repository.save_feature(
        _feature(
            "environment",
            start + timedelta(minutes=2, seconds=30),
            {"temperature_c": 26.0, "humidity_percent": 55.0},
        )
    )

    windows = FusionWindowService(repository).series(
        start,
        start + timedelta(minutes=4),
    )

    assert windows[0].metrics["temperature_c"].latest == 24.0
    assert "environment" not in windows[0].carried_forward_sensor_kinds
    assert windows[1].metrics["temperature_c"].latest == 24.0
    assert "environment" in windows[1].carried_forward_sensor_kinds
    assert windows[2].metrics["temperature_c"].latest == 26.0
    assert "environment" not in windows[2].carried_forward_sensor_kinds
    assert windows[3].metrics["temperature_c"].latest == 26.0
    assert "environment" in windows[3].carried_forward_sensor_kinds
    repository.close()


def test_feedback_round_trip_and_forecast_contract(tmp_path):
    repository = AgentRepository(tmp_path / "agent.db")
    observed_at = datetime(2026, 8, 21, 4, 0, tzinfo=timezone.utc)
    feedback = UserFeedback(
        observed_at=observed_at,
        trigger="manual",
        eye_strain=4,
        break_needed=True,
    )
    repository.save_user_feedback(feedback)
    loaded = repository.feedback_range(
        observed_at - timedelta(minutes=1),
        observed_at + timedelta(minutes=1),
    )

    assert loaded[0]["feedback_id"] == feedback.feedback_id
    assert loaded[0]["eye_strain"] == 4
    assert repository.count("user_feedback") == 1
    forecast = RiskForecast(window_end=observed_at)
    assert forecast.break_priority.status == "unknown"
    assert forecast.model_version == "unimplemented"
    with pytest.raises(ValidationError):
        UserFeedback(observed_at=observed_at)
    repository.close()


def test_fusion_and_feedback_api(tmp_path):
    app = create_app(tmp_path / "agent.db")
    observed_at = datetime.now(timezone.utc) - timedelta(seconds=10)
    app.state.healthdesk.repository.save_feature(
        _feature(
            "environment",
            observed_at,
            {"temperature_c": 25.0, "humidity_percent": 55.0},
        )
    )

    with TestClient(app) as client:
        fusion = client.get("/api/v1/fusion/windows/latest?minutes=1")
        assert fusion.status_code == 200
        assert fusion.json()["metrics"]["temperature_c"]["latest"] == 25.0

        response = client.post(
            "/api/v1/feedback",
            json={"observed_at": observed_at.isoformat(), "mental_fatigue": 3},
        )
        assert response.status_code == 201
        feedback_id = response.json()["feedback_id"]
        history = client.get(
            "/api/v1/feedback",
            params={
                "started_at": (observed_at - timedelta(minutes=1)).isoformat(),
                "ended_at": (observed_at + timedelta(minutes=1)).isoformat(),
            },
        )
        assert history.status_code == 200
        assert history.json()[0]["feedback_id"] == feedback_id
