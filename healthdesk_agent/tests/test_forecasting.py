from datetime import datetime, timedelta, timezone

from fastapi.testclient import TestClient

from healthdesk_agent.api import create_app
from healthdesk_agent.fusion import WellnessForecastService
from healthdesk_agent.repository import AgentRepository
from healthdesk_agent.schemas import FeatureEnvelope
from healthdesk_agent.tools import HealthDeskTools


def _feature(kind: str, observed_at: datetime, payload: dict) -> FeatureEnvelope:
    return FeatureEnvelope(
        sensor_id=f"{kind}-sim",
        sensor_kind=kind,
        observed_at=observed_at,
        quality="high",
        confidence=0.9,
        payload=payload,
    )


def _minute(
    repository: AgentRepository,
    observed_at: datetime,
    *,
    index: int,
    activity_state: str = "work",
    continuous_work_min: float = 30,
    posture_score: int = 90,
    distance_cm: float = 60.0,
    distance_confidence: float = 0.9,
    heart_rate_bpm: int = 72,
    session_id: str | None = None,
) -> None:
    repository.save_feature(
        _feature(
            "activity_context",
            observed_at,
            {
                "activity_state": activity_state,
                "activity_label": {
                    "work": "工作",
                    "rest": "休息",
                    "exercise": "运动",
                    "meal": "吃饭",
                }[activity_state],
                "session_id": session_id or f"{activity_state}-sim",
                "state_started_at": observed_at - timedelta(minutes=continuous_work_min),
                "state_elapsed_sec": continuous_work_min * 60,
                "continuous_work_sec": continuous_work_min * 60 if activity_state == "work" else 0,
                "work_seconds_today": max(0, continuous_work_min * 60),
            },
        )
    )
    repository.save_feature(
        _feature(
            "posture",
            observed_at + timedelta(seconds=1),
            {
                "person_detected": True,
                "calibrated": True,
                "posture_state": "good" if posture_score >= 70 else "bad",
                "score": posture_score,
                "signal_quality": "high",
                "confidence": 0.9,
                "screen_distance_cm": distance_cm,
                "screen_distance_calibrated": True,
                "screen_distance_quality": "high",
                "screen_distance_confidence": distance_confidence,
                "screen_distance_sample_count": 10,
            },
        )
    )
    repository.save_feature(
        _feature(
            "ppg_vital",
            observed_at + timedelta(seconds=2),
            {
                "heart_rate_bpm": heart_rate_bpm,
                "signal_quality": "high",
                "confidence": 0.9,
                "ppg_stream_mode": "heart_rate",
            },
        )
    )


def _seed_minutes(
    repository: AgentRepository,
    start: datetime,
    count: int,
    **values,
) -> datetime:
    continuous_work_start = float(values.pop("continuous_work_start", 30))
    for index in range(count):
        _minute(
            repository,
            start + timedelta(minutes=index, seconds=5),
            index=index,
            continuous_work_min=continuous_work_start + index,
            **values,
        )
    return start + timedelta(minutes=count)


def _environment(
    repository: AgentRepository,
    observed_at: datetime,
    temperature_c: float = 24.0,
    humidity_percent: float = 50.0,
) -> None:
    repository.save_feature(
        _feature(
            "environment",
            observed_at,
            {
                "temperature_c": temperature_c,
                "humidity_percent": humidity_percent,
                "point_measurement_complete": True,
                "signal_quality": "high",
                "confidence": 0.9,
            },
        )
    )


def test_forecast_returns_unknown_instead_of_guessing_without_data(tmp_path):
    repository = AgentRepository(tmp_path / "agent.db")
    end = datetime(2026, 8, 23, 4, 0, tzinfo=timezone.utc)

    result = WellnessForecastService(repository).latest(15, end=end)

    assert result.model_version == "wellness-rules-v1"
    assert result.musculoskeletal.status == "unknown"
    assert result.visual.status == "unknown"
    assert result.thermal.status == "unknown"
    assert result.physiological.status == "unknown"
    assert result.break_priority.status == "unknown"
    assert result.break_priority.probability is None
    assert result.alert_eligible is False
    repository.close()


def test_normal_multimodal_window_is_low_and_explainable(tmp_path):
    repository = AgentRepository(tmp_path / "agent.db")
    start = datetime(2026, 8, 23, 4, 0, tzinfo=timezone.utc)
    end = _seed_minutes(repository, start, 5)
    _environment(repository, start + timedelta(seconds=3))

    result = WellnessForecastService(repository).latest(5, end=end)

    assert result.musculoskeletal.status == "low"
    assert result.visual.status == "low"
    assert result.thermal.status == "low"
    assert result.physiological.status == "low"
    assert result.break_priority.status == "low"
    assert result.break_priority.probability is None
    assert result.source_sensor_ids["posture"] == ["posture-sim"]
    assert "无需打断" in result.recommendation
    repository.close()


def test_sustained_multimodal_risk_becomes_high_and_starts_cooldown(tmp_path):
    repository = AgentRepository(tmp_path / "agent.db")
    start = datetime(2026, 8, 23, 4, 0, tzinfo=timezone.utc)
    for index in range(5):
        _minute(
            repository,
            start + timedelta(minutes=index, seconds=5),
            index=index,
            continuous_work_min=100 + index,
            posture_score=40,
            distance_cm=30.0,
            heart_rate_bpm=125,
        )
    _environment(repository, start + timedelta(seconds=3), 31.0, 82.0)
    end = start + timedelta(minutes=5)
    service = WellnessForecastService(repository)

    first = service.latest(5, end=end, consume_alert=True)
    second = service.latest(5, end=end, consume_alert=True)

    assert first.musculoskeletal.status == "high"
    assert first.visual.status == "high"
    assert first.thermal.status == "high"
    assert first.physiological.status == "high"
    assert first.break_priority.status == "high"
    assert first.alert_eligible is True
    assert first.cooldown_active is False
    assert second.alert_eligible is False
    assert second.cooldown_active is True
    assert second.cooldown_remaining_sec > 0
    assert repository.count("wellness_alerts") == 1
    repository.close()


def test_visual_risk_requires_continuous_evidence(tmp_path):
    repository = AgentRepository(tmp_path / "agent.db")
    start = datetime(2026, 8, 23, 4, 0, tzinfo=timezone.utc)
    for index in range(3):
        _minute(
            repository,
            start + timedelta(minutes=index, seconds=5),
            index=index,
            distance_cm=60.0,
        )
    _minute(
        repository,
        start + timedelta(minutes=3, seconds=5),
        index=3,
        distance_cm=30.0,
    )
    _environment(repository, start + timedelta(seconds=3))

    result = WellnessForecastService(repository).latest(
        4,
        end=start + timedelta(minutes=4),
    )

    assert result.visual.status == "low"
    assert "continuity_pending" in result.visual.factors
    assert result.visual.evidence_minutes == 1
    assert result.visual.required_minutes == 2
    repository.close()


def test_visual_hysteresis_needs_two_recovery_minutes(tmp_path):
    repository = AgentRepository(tmp_path / "agent.db")
    start = datetime(2026, 8, 23, 4, 0, tzinfo=timezone.utc)
    for index in range(2):
        _minute(
            repository,
            start + timedelta(minutes=index, seconds=5),
            index=index,
            distance_cm=30.0,
        )
    _minute(repository, start + timedelta(minutes=2, seconds=5), index=2, distance_cm=60.0)
    _environment(repository, start + timedelta(seconds=3))
    service = WellnessForecastService(repository)

    held = service.latest(3, end=start + timedelta(minutes=3))
    _minute(repository, start + timedelta(minutes=3, seconds=5), index=3, distance_cm=60.0)
    recovered = service.latest(4, end=start + timedelta(minutes=4))

    assert held.visual.status == "high"
    assert "hysteresis_hold" in held.visual.factors
    assert recovered.visual.status == "low"
    repository.close()


def test_activity_session_change_resets_continuous_risk_evidence(tmp_path):
    repository = AgentRepository(tmp_path / "agent.db")
    start = datetime(2026, 8, 23, 4, 0, tzinfo=timezone.utc)
    for index in range(5):
        _minute(
            repository,
            start + timedelta(minutes=index, seconds=5),
            index=index,
            continuous_work_min=100 + index,
            posture_score=40,
            distance_cm=30.0,
            session_id="work-session-a",
        )
    for index in range(3):
        _minute(
            repository,
            start + timedelta(minutes=5 + index, seconds=5),
            index=5 + index,
            continuous_work_min=1 + index,
            posture_score=40,
            distance_cm=30.0,
            session_id="work-session-b",
        )
    _environment(repository, start + timedelta(seconds=3))

    result = WellnessForecastService(repository).latest(
        8,
        end=start + timedelta(minutes=8),
    )

    assert result.musculoskeletal.status == "high"
    assert result.musculoskeletal.evidence_minutes == 3
    assert result.visual.status == "high"
    assert result.visual.evidence_minutes == 3
    repository.close()


def test_old_environment_point_and_exercise_hr_are_unknown(tmp_path):
    repository = AgentRepository(tmp_path / "agent.db")
    end = datetime(2026, 8, 23, 13, 0, tzinfo=timezone.utc)
    _environment(repository, end - timedelta(hours=9), 31.0, 82.0)
    for index in range(3):
        _minute(
            repository,
            end - timedelta(minutes=3 - index) + timedelta(seconds=5),
            index=index,
            activity_state="exercise",
            heart_rate_bpm=145,
        )

    result = WellnessForecastService(repository).latest(3, end=end)

    assert result.thermal.status == "unknown"
    assert "environment_point_too_old" in result.thermal.unknown_reasons
    assert result.physiological.status == "unknown"
    assert "activity_context_not_suitable_for_resting_hr" in result.physiological.unknown_reasons
    repository.close()


def test_forecast_tool_and_api_are_exposed(tmp_path):
    repository = AgentRepository(tmp_path / "tools.db")
    tools = HealthDeskTools(repository)
    names = {item["name"] for item in tools.definitions()}
    assert "get_wellness_forecast" in names
    assert "get_wellness_forecast" in tools.registry.names()
    tools.close()
    repository.close()

    app = create_app(tmp_path / "api.db")
    with TestClient(app) as client:
        response = client.get("/api/v1/wellness/forecast/latest?minutes=15")
        assert response.status_code == 200
        assert response.json()["model_version"] == "wellness-rules-v1"
        assert response.json()["break_priority"]["status"] == "unknown"
        definitions = client.get("/api/v1/tools").json()
        assert "get_wellness_forecast" in {item["name"] for item in definitions}


def test_runtime_routes_forecast_questions_to_semantic_tool(tmp_path, monkeypatch):
    monkeypatch.delenv("HDA_LLM_API_KEY", raising=False)
    repository = AgentRepository(tmp_path / "agent.db")
    tools = HealthDeskTools(repository)
    from healthdesk_agent.runtime import HealthDeskRuntime

    runtime = HealthDeskRuntime(repository, tools)
    selected = runtime._route_tools("请做健康预测并告诉我是否该休息")
    result = runtime.run("请做健康预测并告诉我是否该休息")

    assert "get_wellness_forecast" in selected
    assert "analyze_current_health" in selected
    assert result.output.task_type == "wellness_forecast"
    assert "get_wellness_forecast" in result.output.tools_used
    assert "wellness_forecast_unknown" in result.output.risk_tags
    assert "我先不猜" in result.output.pet_action.message
    tools.close()
    repository.close()
