from datetime import datetime, timedelta, timezone

from fastapi.testclient import TestClient

from healthdesk_agent.api import create_app
from healthdesk_agent.memory import ContextBudget, ConversationMemoryManager
from healthdesk_agent.repository import AgentRepository
from healthdesk_agent.runtime import HealthDeskRuntime
from healthdesk_agent.schemas import FeatureEnvelope


def test_thread_messages_checkpoint_and_cross_session_memory(tmp_path, monkeypatch):
    monkeypatch.setenv("HDA_MEMORY_DENSE", "0")
    repository = AgentRepository(tmp_path / "agent.db")
    runtime = HealthDeskRuntime(repository)

    first = runtime.run(
        "请记住我偏好每 45 分钟提醒一次休息。",
        user_id="user-a",
        thread_id="thread-a",
    )
    second = runtime.run(
        "我的休息提醒偏好是什么？",
        user_id="user-a",
        thread_id="thread-b",
    )

    assert first.thread_id == "thread-a"
    assert second.thread_id == "thread-b"
    assert second.context.recalled_memory_count >= 1
    assert repository.count("conversation_threads") == 2
    assert repository.count("conversation_messages") == 4
    assert repository.count("memory_items") == 1
    state = runtime.graph.get_state(
        {"configurable": {"thread_id": "user-a\x1fthread-a"}}
    )
    assert state.values["thread_id"] == "thread-a"
    assert state.values["output"]["trace_id"] == first.output.trace_id

    runtime.close()
    repository.close()


def test_token_budget_compacts_old_messages_without_deleting_history(tmp_path, monkeypatch):
    monkeypatch.setenv("HDA_MEMORY_DENSE", "0")
    repository = AgentRepository(tmp_path / "agent.db")
    runtime = HealthDeskRuntime(repository)
    runtime.memory = ConversationMemoryManager(
        repository,
        budget=ContextBudget(
            total_input=4000,
            current_request=500,
            recent_messages=60,
            thread_summary=300,
            recalled_memories=300,
            tool_observations=400,
            rag_visual_evidence=1000,
            fixed_and_margin=1000,
        ),
    )

    result = runtime.run(
        "请记住我的设备是 Polar Verity Sense；后续讨论都以办公健康趋势为背景。"
        * 3,
        user_id="user-b",
        thread_id="long-thread",
    )

    summary = repository.get_thread_summary("user-b", "long-thread")
    assert result.context.compressed is True
    assert summary is not None
    assert summary["through_row_id"] > 0
    assert repository.count("conversation_messages") == 2

    runtime.close()
    repository.close()


def test_trend_question_uses_bounded_second_tool_round(tmp_path, monkeypatch):
    monkeypatch.setenv("HDA_MEMORY_DENSE", "0")
    repository = AgentRepository(tmp_path / "agent.db")
    now = datetime.now(timezone.utc)
    for sequence, (minutes, value) in enumerate(((40, 70), (20, 74), (0, 78)), start=1):
        repository.save_feature(
            FeatureEnvelope(
                sensor_id="verity-test",
                sensor_kind="ppg_vital",
                observed_at=now - timedelta(minutes=minutes),
                sequence=sequence,
                quality="high",
                confidence=0.95,
                payload={
                    "source": "polar_verity_sense",
                    "heart_rate_bpm": value,
                    "signal_quality": "high",
                    "confidence": 0.95,
                },
            )
        )
    runtime = HealthDeskRuntime(repository)

    result = runtime.run("过去一小时心率有什么变化？", thread_id="trend-thread")

    assert result.context.tool_rounds == 2
    assert "query_metric_history" in result.output.tools_used
    assert "最近 1 小时心率共 3 个有效点" in result.output.summary
    assessments = [item for item in result.trace if item["node"] == "assess_evidence"]
    assert [item["sufficient"] for item in assessments] == [False, True]

    runtime.close()
    repository.close()


def test_conversation_and_memory_api(tmp_path, monkeypatch):
    monkeypatch.setenv("HDA_MEMORY_DENSE", "0")
    app = create_app(tmp_path / "agent.db")
    with TestClient(app) as client:
        response = client.post(
            "/api/v1/agent/run",
            json={
                "task": "请记住我喜欢简短提醒。",
                "user_id": "api-user",
                "thread_id": "api-thread",
            },
        )
        assert response.status_code == 200
        assert response.json()["thread_id"] == "api-thread"
        assert response.json()["context"]["tool_rounds"] >= 1

        threads = client.get(
            "/api/v1/conversations/threads", params={"user_id": "api-user"}
        ).json()
        messages = client.get(
            "/api/v1/conversations/threads/api-thread/messages",
            params={"user_id": "api-user"},
        ).json()
        memories = client.get(
            "/api/v1/memories", params={"user_id": "api-user"}
        ).json()

        assert [item["thread_id"] for item in threads] == ["api-thread"]
        assert [item["role"] for item in messages] == ["user", "assistant"]
        assert len(memories) == 1

        deleted = client.delete(
            f"/api/v1/memories/{memories[0]['memory_id']}",
            params={"user_id": "api-user"},
        )
        assert deleted.status_code == 200
