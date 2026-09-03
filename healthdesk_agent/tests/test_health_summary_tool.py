from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

from healthdesk_agent.health_summary import HealthSummaryQuery, HealthSummaryService
from healthdesk_agent.repository import AgentRepository
from healthdesk_agent.schemas import FeatureEnvelope


def _feature(kind: str, at: datetime, payload: dict, sequence: int) -> FeatureEnvelope:
    return FeatureEnvelope(
        sensor_id=f"{kind}-test",
        sensor_kind=kind,
        observed_at=at,
        sequence=sequence,
        quality="high",
        confidence=0.9,
        payload=payload,
    )


def test_health_summary_returns_bounded_day_week_and_month_aggregates(tmp_path):
    repository = AgentRepository(tmp_path / "agent.db")
    start = datetime(2026, 8, 28, 1, 0, tzinfo=timezone.utc)
    repository.save_feature(
        _feature("ppg_vital", start, {"heart_rate_bpm": 70}, 1)
    )
    repository.save_feature(
        _feature("ppg_vital", start + timedelta(hours=1), {"heart_rate_bpm": 80}, 2)
    )
    repository.save_feature(
        _feature(
            "posture",
            start + timedelta(hours=2),
            {"score": 75, "screen_distance_cm": 45},
            3,
        )
    )
    repository.save_reminder_decision(
        "candidate-summary",
        "trace-summary",
        "suppress",
        payload={"private_raw_events": [1, 2, 3]},
    )
    service = HealthSummaryService(repository)

    day = service.query(
        HealthSummaryQuery(period="day", anchor_date=date(2026, 8, 28)),
        now=start,
    )
    week = service.query(
        HealthSummaryQuery(period="week", anchor_date=date(2026, 8, 28)),
        now=start,
    )
    month = service.query(
        HealthSummaryQuery(period="month", anchor_date=date(2026, 8, 28)),
        now=start,
    )

    assert day.metrics["heart_rate_bpm"]["mean"] == 75.0
    assert day.metrics["heart_rate_bpm"]["trend"] == "up"
    assert day.metrics["posture_score"]["latest"] == 75.0
    assert day.coverage["event_count"] == 3
    assert week.period["type"] == "week"
    assert month.period["type"] == "month"
    assert "private_raw_events" not in day.model_dump_json()
    repository.close()


def test_health_summary_metric_filter_does_not_load_unrequested_values(tmp_path):
    repository = AgentRepository(tmp_path / "agent.db")
    result = HealthSummaryService(repository).query(
        HealthSummaryQuery(
            period="day",
            anchor_date=date(2026, 8, 28),
            metrics=["posture_score"],
        )
    )

    assert list(result.metrics) == ["posture_score"]
    assert result.metrics["posture_score"]["status"] == "unavailable"
    assert result.limitations == ["no_feature_data_in_period"]
    repository.close()
