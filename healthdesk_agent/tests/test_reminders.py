import json
import urllib.error
from datetime import datetime, timedelta, timezone

from fastapi.testclient import TestClient

from healthdesk_agent.api import create_app
from healthdesk_agent.repository import AgentRepository
from healthdesk_agent.reasoner import OpenAICompatibleReasoner
from healthdesk_agent.reminders import (
    PostureReminderMonitor,
    compact_posture_message,
)
from healthdesk_agent.schemas import AgentThresholds, FeatureEnvelope
from healthdesk_agent.runtime import HealthDeskRuntime
from healthdesk_agent.tools import HealthDeskTools


def posture_feature(
    observed_at: datetime,
    score: int | None,
    *,
    state: str = "good",
    person_detected: bool = True,
    calibrated: bool = True,
    quality: str = "high",
    confidence: float = 0.92,
) -> FeatureEnvelope:
    return FeatureEnvelope(
        sensor_id="camera-0",
        sensor_kind="posture",
        observed_at=observed_at,
        quality=quality,
        confidence=confidence,
        payload={
            "source": "positiondetect_local",
            "camera_index": 0,
            "person_detected": person_detected,
            "calibrated": calibrated,
            "posture_state": state,
            "score": score,
            "scoring_mode": "upper_body_v2",
            "hip_landmarks_required": False,
            "signal_quality": quality,
            "confidence": confidence,
        },
    )


def test_posture_reminder_requires_continuous_minute_and_rearms_after_recovery():
    monitor = PostureReminderMonitor()
    thresholds = AgentThresholds()
    started = datetime(2026, 8, 7, 5, 0, tzinfo=timezone.utc)

    for seconds in range(0, 60, 5):
        assert monitor.observe(posture_feature(started + timedelta(seconds=seconds), 72), thresholds) is None

    trigger = monitor.observe(posture_feature(started + timedelta(seconds=60), 71), thresholds)
    assert trigger is not None
    assert trigger.reason == "posture_low_sustained"
    assert trigger.threshold == 80
    assert trigger.duration_sec == 60
    assert trigger.required_duration_sec == 60
    assert trigger.knowledge_domains == ("office_health",)

    assert monitor.observe(posture_feature(started + timedelta(seconds=65), 70), thresholds) is None
    assert monitor.observe(posture_feature(started + timedelta(seconds=70), 86), thresholds) is None
    assert monitor.observe(posture_feature(started + timedelta(seconds=75), 75), thresholds) is None
    second = monitor.observe(posture_feature(started + timedelta(seconds=135), 74), thresholds)
    # The sixty-second sample gap is not continuous, so a new window starts.
    assert second is None


def test_invalid_pose_and_long_gap_break_continuity():
    monitor = PostureReminderMonitor()
    thresholds = AgentThresholds(posture_reminder_duration_sec=20, posture_reminder_max_gap_sec=6)
    started = datetime(2026, 8, 7, 5, 0, tzinfo=timezone.utc)

    assert monitor.observe(posture_feature(started, 70), thresholds) is None
    assert monitor.observe(posture_feature(started + timedelta(seconds=5), 70), thresholds) is None
    assert monitor.observe(
        posture_feature(
            started + timedelta(seconds=10),
            None,
            state="no_pose",
            person_detected=False,
        ),
        thresholds,
    ) is None
    assert monitor.observe(posture_feature(started + timedelta(seconds=15), 70), thresholds) is None
    assert monitor.observe(posture_feature(started + timedelta(seconds=35), 70), thresholds) is None
    assert monitor.observe(posture_feature(started + timedelta(seconds=40), 70), thresholds) is None


class _FakeKnowledge:
    ready = True

    def __init__(self) -> None:
        self.calls: list[dict] = []

    def search(self, query: str, **kwargs):
        self.calls.append({"query": query, **kwargs})
        return {
            "query": query,
            "retrieval_mode": "test",
            "hits": [
                {
                    "citation": f"World Health Organization，《身体活动和久坐行为指南》，p.{48 + index}",
                    "snippet": (
                        f"原始切块 {index}：**成年人应限制久坐时间**，"
                        "并以任何强度的身体活动代替久坐时间。"
                    ),
                    "score": 1.0 - index * 0.05,
                    "chunk_id": f"who-sedentary-{index}",
                    "domain": "office_health",
                    "content_type": "paragraph",
                }
                for index in range(1, 6)
            ],
            "safety_notice": "仅用于健康教育。",
        }

    def close(self) -> None:
        return None


def test_ingestion_triggers_grounded_posture_popup_after_configured_window(tmp_path, monkeypatch):
    monkeypatch.delenv("HDA_LLM_API_KEY", raising=False)
    app = create_app(tmp_path / "agent.db")
    service = app.state.healthdesk
    service.knowledge.close()
    fake = _FakeKnowledge()
    service.knowledge = fake
    service.tools.knowledge = fake
    service.repository.set_thresholds(
        AgentThresholds(
            posture_reminder_duration_sec=5,
            posture_reminder_max_gap_sec=10,
        )
    )
    started = datetime.now(timezone.utc)

    with TestClient(app) as client:
        first = client.post(
            "/api/v1/ingestion/features",
            json=posture_feature(started, 72).model_dump(mode="json"),
        )
        assert first.status_code == 200
        assert first.json()["proactive_action"] is None

        second = client.post(
            "/api/v1/ingestion/features",
            json=posture_feature(started + timedelta(seconds=5), 71).model_dump(mode="json"),
        )
        assert second.status_code == 200
        action = second.json()["proactive_action"]
        assert action["reason"] == "posture_low_sustained"
        assert action["animation"] == "stretch"
        assert "坐姿" in action["message"]
        assert len(action["message"]) <= 72
        assert service.repository.count("agent_runs") == 1

    assert fake.calls
    assert fake.calls[0]["domains"] == ["office_health"]


def test_compact_posture_copy_uses_short_xiao_ling_fallback():
    monitor = PostureReminderMonitor()
    thresholds = AgentThresholds(posture_reminder_duration_sec=5)
    started = datetime(2026, 8, 7, 5, 0, tzinfo=timezone.utc)
    monitor.observe(posture_feature(started, 70), thresholds)
    trigger = monitor.observe(posture_feature(started + timedelta(seconds=5), 70), thresholds)
    assert trigger is not None
    message = compact_posture_message("这是一段没有点明评分原因而且明显过长的模型话术" * 10, trigger)
    assert "坐姿评分" in message
    assert len(message) <= 72


def test_health_question_reuses_rag_and_keeps_citation(tmp_path, monkeypatch):
    monkeypatch.delenv("HDA_LLM_API_KEY", raising=False)
    repository = AgentRepository(tmp_path / "qa.db")
    fake = _FakeKnowledge()
    runtime = HealthDeskRuntime(repository, HealthDeskTools(repository, fake))

    result = runtime.run("久坐行为对健康有什么影响，应该如何减少久坐？")

    assert result.output.task_type == "knowledge_qa"
    assert result.output.runtime == "workflow_fallback:rag_raw_chunks_no_llm"
    assert "【K1｜score=" in result.output.summary
    assert "【K5｜score=" in result.output.summary
    assert "**成年人应限制久坐时间**" in result.output.summary
    assert result.output.recommendations == []
    assert any("World Health Organization" in source for source in result.output.sources)
    assert fake.calls[0]["domains"] == ["office_health"]
    repository.close()


def test_explicit_raw_mode_never_calls_llm(tmp_path, monkeypatch):
    monkeypatch.setenv("DEEPSEEK_API_KEY", "test-key")

    def unexpected_call(*_args, **_kwargs):
        raise AssertionError("raw_chunks mode must not call the LLM")

    monkeypatch.setattr("healthdesk_agent.reasoner.urllib.request.urlopen", unexpected_call)
    repository = AgentRepository(tmp_path / "raw.db")
    fake = _FakeKnowledge()
    runtime = HealthDeskRuntime(repository, HealthDeskTools(repository, fake))

    result = runtime.run(
        "久坐行为对健康有什么影响？",
        knowledge_response_mode="raw_chunks",
    )

    assert result.output.runtime == "workflow_fallback:rag_raw_chunks"
    assert result.output.pet_action.reason == "knowledge_raw_chunks"
    assert result.output.summary.count("【K") == 5
    repository.close()


def test_llm_failure_falls_back_to_raw_top_five(tmp_path, monkeypatch):
    monkeypatch.setenv("DEEPSEEK_API_KEY", "test-key")

    def fail_call(*_args, **_kwargs):
        raise urllib.error.URLError("offline")

    monkeypatch.setattr("healthdesk_agent.reasoner.urllib.request.urlopen", fail_call)
    repository = AgentRepository(tmp_path / "fallback.db")
    fake = _FakeKnowledge()
    runtime = HealthDeskRuntime(repository, HealthDeskTools(repository, fake))

    result = runtime.run(
        "久坐行为对健康有什么影响？",
        knowledge_response_mode="llm_refine",
    )

    assert result.output.runtime == "workflow_fallback:rag_raw_chunks_after_llm_error"
    assert result.output.summary.count("【K") == 5
    repository.close()


def test_llm_mode_sends_top_five_evidence_for_refinement(tmp_path, monkeypatch):
    monkeypatch.setenv("HDA_LLM_API_KEY", "test-key")
    monkeypatch.setenv("HDA_LLM_BASE_URL", "https://llm.example/v1")
    monkeypatch.setenv("HDA_LLM_MODEL", "test-model")
    monkeypatch.setenv("HDA_LLM_THINKING_MODE", "disabled")
    captured: dict = {}

    class _Response:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def read(self):
            content = json.dumps(
                {
                    "summary": "久坐时间过长与多种健康风险相关[K1]，可逐步增加日常活动。",
                    "recommendations": ["每隔一段时间起身活动。"],
                    "pet_message": "坐久啦，陪小灵起来活动一下吧～",
                },
                ensure_ascii=False,
            )
            return json.dumps(
                {"choices": [{"message": {"content": content}}]},
                ensure_ascii=False,
            ).encode("utf-8")

    def fake_call(request, **_kwargs):
        captured.update(json.loads(request.data.decode("utf-8")))
        return _Response()

    monkeypatch.setattr("healthdesk_agent.reasoner.urllib.request.urlopen", fake_call)
    repository = AgentRepository(tmp_path / "llm.db")
    fake = _FakeKnowledge()
    runtime = HealthDeskRuntime(repository, HealthDeskTools(repository, fake))

    result = runtime.run(
        "久坐行为对健康有什么影响？",
        knowledge_response_mode="llm_refine",
    )

    evidence = json.loads(captured["messages"][1]["content"])["knowledge_evidence"]
    assert len(evidence) == 5
    assert [item["id"] for item in evidence] == ["K1", "K2", "K3", "K4", "K5"]
    assert captured["thinking"] == {"type": "disabled"}
    assert captured["max_tokens"] == 1200
    assert result.output.runtime == "workflow_fallback:openai_compatible:test-model"
    assert result.output.summary.startswith("久坐时间过长")
    assert "原始切块 1" not in result.output.summary
    repository.close()


def test_reasoner_accepts_standard_deepseek_environment(monkeypatch):
    monkeypatch.setenv("DEEPSEEK_API_KEY", "test-key")
    reasoner = OpenAICompatibleReasoner()

    assert reasoner.available is True
    assert reasoner.base_url == "https://api.deepseek.com"
    assert reasoner.model == "deepseek-v4-flash"
    assert reasoner.status()["mode"] == "llm_refinement"
    assert reasoner.status()["thinking_mode"] == "disabled"


def test_reasoner_accepts_persisted_windows_environment(monkeypatch):
    values = {
        "HDA_LLM_API_KEY": "persisted-key",
        "HDA_LLM_BASE_URL": "https://llm.example/v1",
        "HDA_LLM_MODEL": "persisted-model",
    }

    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    monkeypatch.delenv("HDA_LLM_API_KEY", raising=False)
    monkeypatch.delenv("HDA_LLM_BASE_URL", raising=False)
    monkeypatch.delenv("HDA_LLM_MODEL", raising=False)
    monkeypatch.setattr(
        "healthdesk_agent.pet_environment.read_environment_variable",
        lambda name: values.get(name, ""),
    )
    monkeypatch.setattr(
        "healthdesk_agent.reasoner.read_environment_variable",
        lambda name: values.get(name, ""),
    )

    reasoner = OpenAICompatibleReasoner()

    assert reasoner.available is True
    assert reasoner.api_key == "persisted-key"
    assert reasoner.base_url == "https://llm.example/v1"
    assert reasoner.model == "persisted-model"


def test_reasoner_reports_raw_fallback_without_credentials(monkeypatch):
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    reasoner = OpenAICompatibleReasoner()

    assert reasoner.available is False
    assert reasoner.status()["mode"] == "raw_chunks_fallback"
