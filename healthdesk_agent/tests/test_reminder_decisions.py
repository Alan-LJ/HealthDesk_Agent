from __future__ import annotations

from datetime import datetime, timedelta, timezone

from healthdesk_agent.reminders import (
    DeferredReminderCoordinator,
    ReminderCandidateFactory,
)
from healthdesk_agent.repository import AgentRepository
from healthdesk_agent.runtime import HealthDeskRuntime
from healthdesk_agent.schemas import (
    AgentThresholds,
    FeatureEnvelope,
    ReminderPolicy,
)


def _posture(now: datetime, *, score=70, distance=42, calibrated=True):
    return FeatureEnvelope(
        sensor_id="camera-0",
        sensor_kind="posture",
        observed_at=now,
        quality="high",
        confidence=0.9,
        payload={
            "person_detected": True,
            "calibrated": calibrated,
            "posture_state": "bad",
            "score": score,
            "screen_distance_cm": distance,
            "screen_distance_calibrated": calibrated,
            "screen_distance_quality": "high",
            "screen_distance_confidence": 0.9,
            "signal_quality": "high",
            "confidence": 0.9,
        },
    )


def test_stable_posture_and_screen_distance_candidates_require_duration():
    factory = ReminderCandidateFactory()
    thresholds = AgentThresholds(
        posture_reminder_duration_sec=5,
        screen_distance_reminder_duration_sec=5,
        posture_reminder_max_gap_sec=10,
    )
    policy = ReminderPolicy()
    now = datetime.now(timezone.utc)
    first = _posture(now)
    assert factory.observe(first, thresholds, policy) == []
    second = _posture(now + timedelta(seconds=5))
    candidates = factory.observe(second, thresholds, policy)
    assert {item.kind for item in candidates} == {
        "posture_low_sustained",
        "screen_distance_too_close_sustained",
    }

    duplicate_factory = ReminderCandidateFactory()
    duplicate_factory.observe(first, thresholds, policy)
    duplicates = duplicate_factory.observe(second, thresholds, policy)
    assert [item.candidate_id for item in candidates] == [
        item.candidate_id for item in duplicates
    ]


def test_invalid_calibration_does_not_create_posture_or_distance_candidate():
    factory = ReminderCandidateFactory()
    thresholds = AgentThresholds(
        posture_reminder_duration_sec=5,
        screen_distance_reminder_duration_sec=5,
    )
    policy = ReminderPolicy()
    now = datetime.now(timezone.utc)
    factory.observe(_posture(now, calibrated=False), thresholds, policy)
    assert factory.observe(
        _posture(now + timedelta(seconds=5), calibrated=False), thresholds, policy
    ) == []


def test_heart_environment_and_continuous_work_candidates():
    factory = ReminderCandidateFactory()
    thresholds = AgentThresholds()
    policy = ReminderPolicy(interval_minutes=1)
    now = datetime.now(timezone.utc)
    ppg = FeatureEnvelope(
        sensor_id="polar-1",
        sensor_kind="ppg_vital",
        observed_at=now,
        quality="high",
        confidence=0.9,
        payload={"heart_rate_bpm": 105, "signal_quality": "high", "confidence": 0.9},
    )
    environment = FeatureEnvelope(
        sensor_id="ykt-1",
        sensor_kind="environment",
        observed_at=now,
        quality="high",
        confidence=0.9,
        payload={
            "point_measurement_complete": True,
            "temperature_c": 30,
            "humidity_percent": 50,
            "signal_quality": "high",
            "confidence": 0.9,
        },
    )
    activity = FeatureEnvelope(
        sensor_id="desktop",
        sensor_kind="activity_context",
        observed_at=now,
        quality="high",
        confidence=1,
        payload={
            "user_id": "local-user",
            "activity_state": "work",
            "activity_label": "工作",
            "session_id": "work-1",
            "state_started_at": now.isoformat(),
            "continuous_work_sec": 60,
            "user_declared": True,
        },
    )
    assert factory.observe(ppg, thresholds, policy)[0].kind == "heart_rate_attention"
    assert factory.observe(environment, thresholds, policy)[0].kind == "environment_attention"
    assert factory.observe(activity, thresholds, policy)[0].kind == "continuous_work"
    assert factory.observe(activity, thresholds, policy) == []


def test_due_candidate_is_cancelled_after_recovery(tmp_path):
    repository = AgentRepository(tmp_path / "agent.db")
    now = datetime.now(timezone.utc)
    factory = ReminderCandidateFactory()
    thresholds = AgentThresholds(posture_reminder_duration_sec=5)
    policy = ReminderPolicy()
    factory.observe(_posture(now - timedelta(seconds=10)), thresholds, policy)
    candidate = factory.observe(
        _posture(now - timedelta(seconds=5)), thresholds, policy
    )[0]
    repository.save_reminder_decision(
        candidate.candidate_id,
        "trace-defer",
        "defer",
        defer_until=now - timedelta(seconds=1),
        payload={"candidate": candidate.model_dump(mode="json")},
    )
    repository.save_feature(_posture(now, score=90, distance=70))
    assert DeferredReminderCoordinator(repository).due_candidates(now) == []
    assert repository.reminder_decisions_range(
        now - timedelta(minutes=5), now + timedelta(minutes=1)
    )[0]["status"] == "cancelled"
    repository.close()


def test_offline_candidate_notifies_once_and_mute_suppresses(tmp_path, monkeypatch):
    monkeypatch.delenv("HDA_LLM_API_KEY", raising=False)
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    repository = AgentRepository(tmp_path / "agent.db")
    now = datetime.now(timezone.utc)
    factory = ReminderCandidateFactory()
    feature = FeatureEnvelope(
        sensor_id="polar-1",
        sensor_kind="ppg_vital",
        observed_at=now,
        quality="high",
        confidence=0.9,
        payload={"heart_rate_bpm": 105, "signal_quality": "high", "confidence": 0.9},
    )
    candidate = factory.observe(feature, AgentThresholds(), ReminderPolicy())[0]
    runtime = HealthDeskRuntime(repository)
    first = runtime.run_reminder_candidate(candidate)
    duplicate = runtime.run_reminder_candidate(candidate)
    assert first.decision.action == "notify_now"
    assert first.output.runtime == "workflow_fallback:reminder"
    assert duplicate.stop_reason in {"cooldown_active", "duplicate_effect"}

    repository.set_reminder_policy(ReminderPolicy(mute_proactive=True))
    muted_feature = feature.model_copy(update={"observed_at": now + timedelta(seconds=1)})
    muted = runtime.run_reminder_candidate(
        factory.observe(muted_feature, AgentThresholds(), ReminderPolicy())[0]
    )
    assert muted.decision.action == "suppress"
    runtime.close()
    repository.close()
