from datetime import datetime, timedelta, timezone

from fastapi.testclient import TestClient

from healthdesk_agent.api import create_app
from healthdesk_agent.desktop_pet import HealthDeskPet
from healthdesk_agent.intent import analysis_task_type, initial_tool_plan, parse_intent
from healthdesk_agent.repository import AgentRepository
from healthdesk_agent.runtime import HealthDeskRuntime
from healthdesk_agent.schemas import FeatureEnvelope
from healthdesk_agent.tools import HealthDeskTools


class _Knowledge:
    ready = True

    def __init__(self, *, contextual_only: bool = False) -> None:
        self.contextual_only = contextual_only
        self.calls: list[dict] = []

    def search(self, query: str, **kwargs):
        self.calls.append({"query": query, **kwargs})
        hits = []
        if not self.contextual_only or "相关历史上下文" in query:
            hits = [
                {
                    "citation": "测试健康知识，p.1",
                    "snippet": "这是经过审核的非诊断性健康教育证据。",
                    "score": 0.9,
                    "chunk_id": "test-1",
                    "domain": "office_health",
                    "content_type": "paragraph",
                }
            ]
        return {"query": query, "retrieval_mode": "test", "hits": hits}


def _heart_rate(repository: AgentRepository, observed_at: datetime, value: int, sequence: int) -> None:
    repository.save_feature(
        FeatureEnvelope(
            sensor_id="intent-hr",
            sensor_kind="ppg_vital",
            observed_at=observed_at,
            sequence=sequence,
            quality="high",
            confidence=0.95,
            payload={
                "heart_rate_bpm": value,
                "signal_quality": "high",
                "confidence": 0.95,
            },
        )
    )


def test_representative_questions_produce_structured_intents():
    rest = parse_intent("我现在需要休息吗？")
    assert rest.intents == ["current_state", "wellness_forecast"]
    assert "get_wellness_forecast" in [item["name"] for item in initial_tool_plan(rest)]

    comparison = parse_intent("最近心率为什么比上午高？")
    assert {"metric_trend", "metric_comparison", "explanation"} <= set(comparison.intents)
    assert comparison.metrics == ["heart_rate_bpm"]
    assert comparison.time_ranges[0].label == "this_morning"
    assert comparison.time_ranges[0].hours == 12

    relationship = parse_intent("温度高和心率升高有没有关系？")
    assert "metric_relationship" in relationship.intents
    assert relationship.metrics == ["heart_rate_bpm", "temperature_c"]
    assert relationship.requires_knowledge is True

    contextual = parse_intent("刚才那个指标是什么意思？")
    assert contextual.context_dependent is True
    assert set(contextual.intents) == {"explanation", "knowledge_qa"}
    assert contextual.requires_current_state is False

    reminder = parse_intent("以后每工作45分钟提醒我一下。")
    assert reminder.intents == ["reminder_policy_write"]
    assert reminder.side_effect == "set_reminder_policy"
    assert reminder.reminder_change is not None
    assert reminder.reminder_change.interval_minutes == 45
    assert analysis_task_type(reminder) == "reminder_policy"


def test_evidence_report_uses_requested_comparison_window(tmp_path, monkeypatch):
    monkeypatch.setenv("HDA_MEMORY_DENSE", "0")
    repository = AgentRepository(tmp_path / "intent.db")
    now = datetime.now(timezone.utc)
    _heart_rate(repository, now - timedelta(hours=5), 68, 1)
    _heart_rate(repository, now - timedelta(minutes=5), 78, 2)
    knowledge = _Knowledge()
    runtime = HealthDeskRuntime(repository, HealthDeskTools(repository, knowledge))

    result = runtime.run("最近心率为什么比上午高？", thread_id="comparison")

    assert result.context.tool_rounds == 2
    assert "metric_comparison" in result.intent.intents
    assert any(item.intent == "metric_comparison" for item in result.requirements)
    assert result.evidence.status in {"sufficient", "limited"}
    assert any(item.startswith("history:heart_rate_bpm:2_samples") for item in result.evidence.satisfied)
    tool_traces = [item for item in result.trace if item["node"] == "tool"]
    history = next(item for item in tool_traces if item["tool"] == "query_metric_history")
    assert history["arguments"]["hours"] == 12
    assert "最近 12 小时心率共 2 个有效点" in result.output.summary

    runtime.close()
    repository.close()


def test_contextual_knowledge_question_retries_with_thread_context(tmp_path, monkeypatch):
    monkeypatch.setenv("HDA_MEMORY_DENSE", "0")
    repository = AgentRepository(tmp_path / "context.db")
    repository.ensure_conversation_thread("local-user", "context", title="context")
    repository.save_conversation_message(
        "local-user",
        "context",
        "user",
        "刚才讨论的是 RMSSD 指标。",
    )
    knowledge = _Knowledge(contextual_only=True)
    runtime = HealthDeskRuntime(repository, HealthDeskTools(repository, knowledge))

    result = runtime.run("刚才那个指标是什么意思？", thread_id="context")

    assert result.context.tool_rounds == 2
    assert result.intent.context_dependent is True
    assert result.evidence.status == "sufficient"
    assert len(knowledge.calls) == 2
    assert "RMSSD" in knowledge.calls[1]["query"]

    runtime.close()
    repository.close()


def test_natural_language_reminder_policy_is_persisted_and_exposed(tmp_path, monkeypatch):
    monkeypatch.setenv("HDA_MEMORY_DENSE", "0")
    app = create_app(tmp_path / "policy.db")
    with TestClient(app) as client:
        response = client.post(
            "/api/v1/agent/run",
            json={"task": "以后每工作45分钟提醒我一下。", "thread_id": "policy"},
        )
        assert response.status_code == 200
        body = response.json()
        assert body["intent"]["side_effect"] == "set_reminder_policy"
        assert body["evidence"]["status"] == "sufficient"
        assert body["output"]["task_type"] == "reminder_policy"
        assert body["output"]["tools_used"] == ["set_reminder_policy"]

        policy = client.get("/api/v1/config/reminder-policy").json()
        assert policy["enabled"] is True
        assert policy["interval_minutes"] == 45
        assert policy["source"] == "agent"


def test_single_snapshot_is_reused_by_deterministic_analysis(tmp_path, monkeypatch):
    monkeypatch.setenv("HDA_MEMORY_DENSE", "0")
    repository = AgentRepository(tmp_path / "snapshot.db")
    calls: list[str] = []
    original = repository.latest

    def counted(sensor_kind: str):
        calls.append(sensor_kind)
        return original(sensor_kind)

    monkeypatch.setattr(repository, "latest", counted)
    runtime = HealthDeskRuntime(repository)

    result = runtime.run("分析当前状态")

    assert result.output.task_type == "health_snapshot"
    assert calls == ["ppg_vital", "environment", "posture", "activity_context"]
    assert result.evidence.status == "limited"
    assert "shared_health_snapshot_loaded" in result.evidence.satisfied

    runtime.close()
    repository.close()


def test_desktop_pet_applies_live_reminder_policy(monkeypatch):
    saved: list[dict] = []
    scheduled: list[bool] = []
    monkeypatch.setattr("healthdesk_agent.desktop_pet.save_config", lambda value: saved.append(value))
    pet = HealthDeskPet.__new__(HealthDeskPet)
    pet.config = {"reminder_interval_minutes": 30}
    pet.agent_muted = False
    pet._schedule_next_reminder = lambda: scheduled.append(True)

    pet._apply_reminder_policy_response(
        {
            "enabled": True,
            "interval_minutes": 45,
            "grace_seconds": 90,
            "mute_proactive": True,
        },
        None,
    )

    assert pet.config["reminder_enabled"] is True
    assert pet.config["reminder_interval_minutes"] == 45
    assert pet.config["reminder_grace_seconds"] == 90
    assert pet.agent_muted is True
    assert saved and scheduled == [True]
