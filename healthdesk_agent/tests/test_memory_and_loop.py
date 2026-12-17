from datetime import datetime, timedelta, timezone

import numpy as np
from fastapi.testclient import TestClient

from healthdesk_agent.api import create_app
from healthdesk_agent.memory import ContextBudget, ConversationMemoryManager
from healthdesk_agent.rag.embeddings import MEMORY_DEFAULT_EMBEDDING_MODEL
from healthdesk_agent.repository import AgentRepository
from healthdesk_agent.runtime import HealthDeskRuntime
from healthdesk_agent.schemas import FeatureEnvelope


def test_environment_context_budget_is_a_hard_partition(monkeypatch):
    monkeypatch.setenv("HDA_CONTEXT_TOKEN_BUDGET", "4000")

    budget = ContextBudget.from_environment()

    allocated = (
        budget.current_request
        + budget.recent_messages
        + budget.thread_summary
        + budget.recalled_memories
        + budget.tool_observations
        + budget.rag_visual_evidence
        + budget.fixed_and_margin
    )
    assert budget.total_input == 4000
    assert allocated == budget.total_input


def test_memory_dense_requires_exact_model_and_dimensions_without_rewriting(tmp_path, monkeypatch):
    # Exercise dense retrieval with the in-memory embedder below.
    monkeypatch.setenv("HDA_MEMORY_DENSE", "1")
    repository = AgentRepository(tmp_path / "agent.db")
    records = []
    for key, content in (
        ("compatible", "蓝色主题设置"),
        ("wrong-model", "与查询无关的另一条记录"),
        ("wrong-dimension", "请查看记忆中的设备偏好"),
    ):
        records.append(
            repository.upsert_memory(
                user_id="memory-user",
                memory_type="semantic",
                canonical_key=key,
                content=content,
                importance=1.0,
                confidence=1.0,
                source_thread_id="thread",
                source_message_id=f"message-{key}",
            )
        )
    compatible = np.zeros(384, dtype=np.float32)
    compatible[0] = 1.0
    wrong_model = compatible.copy()
    wrong_dimension = np.zeros(1024, dtype=np.float32)
    wrong_dimension[0] = 1.0
    repository.save_memory_embedding(
        records[0]["memory_id"], MEMORY_DEFAULT_EMBEDDING_MODEL, compatible
    )
    repository.save_memory_embedding(
        records[1]["memory_id"], "different-memory-model", wrong_model
    )
    repository.save_memory_embedding(
        records[2]["memory_id"], MEMORY_DEFAULT_EMBEDDING_MODEL, wrong_dimension
    )
    before = [
        tuple(row)
        for row in repository._connection.execute(
            "SELECT memory_id, model, dimensions, hex(vector) FROM memory_embeddings ORDER BY memory_id"
        ).fetchall()
    ]

    class _MemoryEmbedder:
        model_name = MEMORY_DEFAULT_EMBEDDING_MODEL

        @staticmethod
        def query(_text):
            return compatible.copy()

    memory = ConversationMemoryManager(repository, embedder=_MemoryEmbedder())
    result = memory.search_memories(
        "memory-user", "请查看记忆中的设备偏好", limit=5
    )
    after = [
        tuple(row)
        for row in repository._connection.execute(
            "SELECT memory_id, model, dimensions, hex(vector) FROM memory_embeddings ORDER BY memory_id"
        ).fetchall()
    ]
    by_key = {item["canonical_key"]: item for item in result}

    assert set(by_key) == {"compatible", "wrong-model", "wrong-dimension"}
    assert by_key["compatible"]["score"] - by_key["wrong-model"]["score"] >= 0.4
    assert by_key["wrong-dimension"]["score"] > 0.18
    assert after == before
    repository.close()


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


def test_recent_context_uses_cursor_pages_and_keeps_chronological_order(
    tmp_path, monkeypatch
):
    monkeypatch.setenv("HDA_CONTEXT_PAGE_SIZE", "50")
    monkeypatch.setenv("HDA_CONTEXT_MAX_RECENT_MESSAGES", "500")
    repository = AgentRepository(tmp_path / "agent.db")
    for index in range(200):
        repository.save_conversation_message(
            "page-user",
            "page-thread",
            "user",
            f"message-{index:03d}",
            token_count=1,
        )
    memory = ConversationMemoryManager(
        repository,
        budget=ContextBudget(recent_messages=55),
    )

    context = memory.recent_context("page-user", "page-thread")

    assert len(context["recent_messages"]) == 55
    assert context["recent_message_tokens"] == 55
    assert context["recent_message_pages_loaded"] == 2
    assert context["recent_message_rows_loaded"] == 100
    assert context["recent_message_scan_limit_reached"] is False
    assert context["recent_messages"][0]["content"] == "message-145"
    assert context["recent_messages"][-1]["content"] == "message-199"

    repository.close()


def test_recent_context_stops_after_first_page_for_typical_message_cost(
    tmp_path, monkeypatch
):
    monkeypatch.setenv("HDA_CONTEXT_PAGE_SIZE", "50")
    repository = AgentRepository(tmp_path / "agent.db")
    for index in range(120):
        repository.save_conversation_message(
            "bounded-user",
            "bounded-thread",
            "user",
            f"message-{index:03d}",
            token_count=100,
        )
    memory = ConversationMemoryManager(
        repository,
        budget=ContextBudget(recent_messages=250),
    )

    context = memory.recent_context("bounded-user", "bounded-thread")

    assert [item["content"] for item in context["recent_messages"]] == [
        "message-118",
        "message-119",
    ]
    assert context["recent_message_tokens"] == 200
    assert context["recent_message_pages_loaded"] == 1
    assert context["recent_message_rows_loaded"] == 50

    repository.close()


def test_compaction_processes_bounded_incremental_batches(tmp_path, monkeypatch):
    monkeypatch.setenv("HDA_CONTEXT_PAGE_SIZE", "10")
    monkeypatch.setenv("HDA_CONTEXT_COMPACTION_BATCH_MESSAGES", "25")
    monkeypatch.setenv("HDA_CONTEXT_COMPACTION_BATCH_TOKENS", "1000")
    repository = AgentRepository(tmp_path / "agent.db")
    for index in range(100):
        repository.save_conversation_message(
            "compact-user",
            "compact-thread",
            "user",
            f"message-{index:03d}",
            token_count=50,
        )
    memory = ConversationMemoryManager(
        repository,
        budget=ContextBudget(recent_messages=100),
    )
    summarized_batches: list[list[str]] = []

    def summarizer(previous, messages):
        summarized_batches.append([str(item["content"]) for item in messages])
        return memory._local_summary(previous, messages)

    first = memory.compact_thread(
        "compact-user", "compact-thread", summarizer=summarizer
    )
    second = memory.compact_thread(
        "compact-user", "compact-thread", summarizer=summarizer
    )

    assert len(summarized_batches) == 2
    assert summarized_batches[0] == [f"message-{index:03d}" for index in range(20)]
    assert summarized_batches[1] == [f"message-{index:03d}" for index in range(20, 40)]
    assert first["_compaction"] == {
        "messages": 20,
        "tokens": 1000,
        "pages_loaded": 3,
        "remaining_backlog": True,
    }
    assert second["through_row_id"] > first["through_row_id"]
    assert repository.count("conversation_messages") == 100

    repository.close()
