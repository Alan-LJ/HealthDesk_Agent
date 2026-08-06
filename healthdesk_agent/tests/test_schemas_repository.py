from datetime import datetime, timedelta, timezone

import pytest
from pydantic import ValidationError

from healthdesk_agent.repository import AgentRepository
from healthdesk_agent.schemas import AgentThresholds, FeatureEnvelope


def ppg_feature(at: datetime, bpm: int = 72) -> FeatureEnvelope:
    return FeatureEnvelope(
        sensor_id="verity-test",
        sensor_kind="ppg_vital",
        observed_at=at,
        quality="high",
        confidence=0.95,
        payload={
            "source": "polar_verity_sense",
            "device_type": "optical_ppg",
            "heart_rate_bpm": bpm,
            "rr_intervals_ms": [820, 830, 825, 835, 828],
            "rr_count_60s": 5,
            "rmssd_ms": 7.9,
            "signal_quality": "high",
            "confidence": 0.95,
        },
    )


def test_feature_payload_is_validated_by_sensor_kind():
    with pytest.raises(ValidationError):
        FeatureEnvelope(
            sensor_id="bad",
            sensor_kind="environment",
            observed_at=datetime.now(timezone.utc),
            payload={"temperature_c": 23, "heart_rate_bpm": 88},
        )


def test_feature_timestamp_is_normalized_to_utc():
    feature = FeatureEnvelope(
        sensor_id="ess",
        sensor_kind="environment",
        observed_at="2026-08-03T08:00:00+08:00",
        payload={"temperature_c": 24.0},
    )
    assert feature.observed_at.isoformat() == "2026-08-03T00:00:00+00:00"


def test_repository_keeps_newest_current_feature(tmp_path):
    repository = AgentRepository(tmp_path / "agent.db")
    now = datetime.now(timezone.utc)
    repository.save_feature(ppg_feature(now, 72))
    repository.save_feature(ppg_feature(now - timedelta(minutes=2), 99))
    assert repository.latest("ppg_vital")["payload"]["heart_rate_bpm"] == 72
    assert repository.count("feature_events") == 2
    repository.close()


def test_thresholds_round_trip(tmp_path):
    repository = AgentRepository(tmp_path / "agent.db")
    settings = AgentThresholds(temperature_high_c=27.0, proactive_cooldown_sec=60)
    repository.set_thresholds(settings)
    loaded = repository.get_thresholds()
    assert loaded.temperature_high_c == 27.0
    assert loaded.proactive_cooldown_sec == 60
    repository.close()


def test_metric_history_is_allowlisted(tmp_path):
    repository = AgentRepository(tmp_path / "agent.db")
    repository.save_feature(ppg_feature(datetime.now(timezone.utc), 75))
    assert repository.metric_history("heart_rate_bpm")[0]["value"] == 75
    with pytest.raises(ValueError):
        repository.metric_history("payload_json")
    repository.close()
