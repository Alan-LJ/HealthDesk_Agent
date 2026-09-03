from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from healthdesk_agent.agent_planner import OpenAICompatiblePlanner
from healthdesk_agent.agent_policy import build_execution_budget
from healthdesk_agent.external_routing import ExternalRoutingPolicy
from healthdesk_agent.intent import parse_intent
from healthdesk_agent.mcp.models import ExternalWebSearchArguments
from healthdesk_agent.reasoner import JsonCompletionResult
from healthdesk_agent.repository import AgentRepository
from healthdesk_agent.schemas import (
    AgentInput,
    EvidenceProgress,
    IntentBundle,
    LocalEvidenceDecision,
    PlannedToolCall,
    ToolObservation,
)
from healthdesk_agent.tools import HealthDeskTools, ToolDefinition, ToolExecutor


class FakeReasoner:
    available = True

    def __init__(self, content=None, error_type=None):
        self.content = content
        self.error_type = error_type
        self.payload = None
        self.system_prompt = None

    @staticmethod
    def _estimate_tokens(value):
        return max(1, len(str(value)) // 4)

    def complete_json(self, **kwargs):
        self.payload = kwargs["payload"]
        self.system_prompt = kwargs["system_prompt"]
        return JsonCompletionResult(
            content=self.content,
            runtime="fake:model",
            input_tokens=100,
            output_tokens=20,
            error_type=self.error_type,
            error=self.error_type,
        )


def _planner_call(
    planner,
    tools,
    *,
    intent=None,
    observations=None,
    conversation_context=None,
    recalled_memories=None,
):
    return planner.plan(
        AgentInput(task="什么是健康的屏幕距离？"),
        intent=intent or IntentBundle(raw_task="q", intents=["knowledge_qa"]),
        conversation_context=conversation_context or {},
        recalled_memories=recalled_memories or [],
        evidence=EvidenceProgress(),
        observations=observations or [],
        tool_catalog=tools.planner_definitions(),
        budget=build_execution_budget("user_request"),
    )


def test_tool_executor_validates_isolates_and_fingerprints(tmp_path):
    repository = AgentRepository(tmp_path / "agent.db")
    tools = HealthDeskTools(repository)
    executor = ToolExecutor(tools.registry)
    calls = [
        PlannedToolCall(name="get_health_snapshot", purpose="current state"),
        PlannedToolCall(name="query_metric_history", arguments={}, purpose="history"),
        PlannedToolCall(name="missing_tool", purpose="invalid"),
        PlannedToolCall(
            name="set_reminder_policy",
            arguments={"enabled": False},
            purpose="must be isolated",
        ),
    ]
    results = executor.execute(calls)
    assert [item.status for item in results] == ["ok", "blocked", "blocked", "blocked"]
    assert results[1].error_type == "invalid_arguments"
    assert results[3].error_type == "side_effect_requires_authorization"
    assert ToolExecutor.fingerprint("get_health_snapshot", {}) == ToolExecutor.fingerprint(
        "get_health_snapshot", {}
    )
    tools.close()
    repository.close()


def test_tool_executor_converts_handler_exception_to_observation(tmp_path):
    repository = AgentRepository(tmp_path / "agent.db")
    tools = HealthDeskTools(repository)
    definition = tools.registry.definition("get_health_snapshot")
    assert definition is not None
    object.__setattr__(definition, "handler", lambda: (_ for _ in ()).throw(RuntimeError("boom")))
    result = ToolExecutor(tools.registry).execute(
        [PlannedToolCall(name="get_health_snapshot", purpose="test error")]
    )[0]
    assert result.status == "error"
    assert result.error_type == "RuntimeError"
    tools.close()
    repository.close()


@pytest.mark.parametrize(
    "payload,action",
    [
        (
            {
                "action": "call_tools",
                "tool_calls": [
                    {
                        "name": "search_health_knowledge",
                        "arguments": {"query": "screen distance"},
                        "purpose": "find evidence",
                    }
                ],
            },
            "call_tools",
        ),
        ({"action": "answer", "response": {"summary": "answer"}}, "answer"),
        ({"action": "clarify", "response": {"summary": "clarify"}}, "clarify"),
        ({"action": "refuse", "response": {"summary": "refuse"}}, "refuse"),
        (
            {
                "action": "notify_now",
                "response": {"summary": "stand up"},
                "effect": {
                    "effect_type": "proactive_notification",
                    "idempotency_key": "effect-notify-1",
                    "candidate_id": "candidate-1",
                },
            },
            "notify_now",
        ),
        (
            {
                "action": "defer",
                "defer_seconds": 60,
                "effect": {
                    "effect_type": "proactive_notification",
                    "idempotency_key": "effect-defer-1",
                    "candidate_id": "candidate-1",
                },
            },
            "defer",
        ),
        ({"action": "suppress"}, "suppress"),
    ],
)
def test_planner_parses_all_actions(tmp_path, payload, action):
    repository = AgentRepository(tmp_path / f"{action}.db")
    tools = HealthDeskTools(repository)
    result = _planner_call(OpenAICompatiblePlanner(FakeReasoner(payload)), tools)
    assert result.ok
    assert result.decision.action == action
    tools.close()
    repository.close()


def test_planner_reports_schema_and_model_failures(tmp_path):
    repository = AgentRepository(tmp_path / "agent.db")
    tools = HealthDeskTools(repository)
    invalid = _planner_call(
        OpenAICompatiblePlanner(FakeReasoner({"action": "call_tools"})), tools
    )
    unavailable = _planner_call(
        OpenAICompatiblePlanner(FakeReasoner(error_type="timeout")), tools
    )
    assert invalid.error_type == "planner_schema_error"
    assert unavailable.error_type == "timeout"
    tools.close()
    repository.close()


def test_planner_sends_decision_schema_and_auto_rag_policy(tmp_path):
    repository = AgentRepository(tmp_path / "agent.db")
    tools = HealthDeskTools(repository)
    reasoner = FakeReasoner({"action": "answer", "response": {"summary": "你好"}})

    result = _planner_call(OpenAICompatiblePlanner(reasoner), tools)

    assert result.ok
    assert reasoner.payload["decision_schema"]["title"] == "PlannerDecision"
    assert "search_health_knowledge" in reasoner.system_prompt
    assert "普通聊天" in reasoner.system_prompt
    tools.close()
    repository.close()


def test_planner_only_exposes_web_tool_for_authorized_health_evidence_gap(tmp_path):
    repository = AgentRepository(tmp_path / "agent.db")
    tools = HealthDeskTools(repository)
    dispose = tools.registry.register(
        ToolDefinition(
            name="search_external_web",
            description="查询公开网页",
            handler=lambda **_arguments: {},
            arguments_model=ExternalWebSearchArguments,
            privacy="external_public",
            origin="mcp",
            capability="web_search",
        )
    )
    planner = OpenAICompatiblePlanner(
        FakeReasoner({"action": "answer", "response": {"summary": "answer"}})
    )
    task = "脂肪肝适合什么运动"
    agent_input = AgentInput(task=task)
    intent = parse_intent(task)
    route = ExternalRoutingPolicy().decide(task, intent)

    def available_tools(local_evidence: LocalEvidenceDecision) -> set[str]:
        payload = planner.build_context(
            agent_input,
            intent=intent,
            conversation_context={},
            recalled_memories=[],
            evidence=EvidenceProgress(),
            observations=[],
            tool_catalog=tools.planner_definitions(),
            budget=build_execution_budget("user_request"),
            external_route=route,
            local_evidence=local_evidence,
        )
        return {item["name"] for item in payload["available_tools"]}

    assert "search_external_web" in available_tools(
        LocalEvidenceDecision(status="review", hit_count=1, citations_available=True)
    )
    assert "search_external_web" not in available_tools(
        LocalEvidenceDecision(
            status="sufficient",
            hit_count=1,
            best_score=0.8,
            citations_available=True,
        )
    )
    dispose()
    tools.close()
    repository.close()


def test_external_evidence_uses_compact_answer_prompt_and_verified_sources(tmp_path):
    repository = AgentRepository(tmp_path / "agent.db")
    tools = HealthDeskTools(repository)
    reasoner = FakeReasoner(
        {
            "summary": "西安今天晴，适合户外活动，但要注意防晒。",
            "recommendations": ["避开正午强紫外线。"],
            "sources": ["https://untrusted.example/invented"],
        }
    )
    planner = OpenAICompatiblePlanner(reasoner)
    observation = ToolObservation(
        call_id="weather-1",
        tool_name="get_external_weather",
        arguments_digest="weather-digest",
        status="ok",
        origin="mcp",
        result={
            "kind": "weather",
            "data": {"location": "西安", "summary": "晴，29°C"},
            "sources": ["mcp:weather/get_weather_summary"],
            "retrieved_at": "2026-09-03T04:00:00Z",
            "limitations": [],
        },
        evidence_ids=["weather-evidence"],
    )

    result = planner.plan(
        AgentInput(task="查询西安今天天气"),
        intent=IntentBundle(raw_task="查询西安今天天气", intents=["weather_query"]),
        conversation_context={"recent_messages": [{"content": "private history"}]},
        recalled_memories=[{"content": "private memory"}],
        evidence=EvidenceProgress(status="sufficient"),
        observations=[observation],
        tool_catalog=tools.planner_definitions(),
        budget=build_execution_budget("user_request"),
    )

    assert result.ok
    assert result.decision.action == "answer"
    assert result.decision.response.sources == ["mcp:weather/get_weather_summary"]
    assert "external_evidence" in reasoner.payload
    assert "decision_schema" not in reasoner.payload
    assert "private history" not in str(reasoner.payload)
    assert "private memory" not in str(reasoner.payload)
    tools.close()
    repository.close()


def test_external_weather_synthesis_keeps_all_requested_locations(tmp_path):
    repository = AgentRepository(tmp_path / "agent.db")
    tools = HealthDeskTools(repository)
    reasoner = FakeReasoner(
        {
            "summary": "西安较凉，深圳较暖。",
            "sources": ["mcp:weather/xian", "mcp:weather/shenzhen"],
        }
    )
    planner = OpenAICompatiblePlanner(reasoner)
    observations = [
        ToolObservation(
            call_id=f"weather-{location}",
            tool_name="get_external_weather",
            arguments_digest=f"digest-{location}",
            status="ok",
            origin="mcp",
            result={
                "kind": "weather",
                "data": {"location": location, "summary": summary},
                "sources": [source],
                "retrieved_at": "2026-09-03T04:00:00Z",
                "limitations": [],
            },
            evidence_ids=[f"evidence-{location}"],
        )
        for location, summary, source in (
            ("西安", "晴，25°C", "mcp:weather/xian"),
            ("深圳", "阵雨，31°C", "mcp:weather/shenzhen"),
        )
    ]

    result = planner.plan(
        AgentInput(task="西安和深圳未来三天的天气情况如何？"),
        intent=IntentBundle(
            raw_task="西安和深圳未来三天的天气情况如何？",
            intents=["weather_query"],
        ),
        conversation_context={},
        recalled_memories=[],
        evidence=EvidenceProgress(status="sufficient"),
        observations=observations,
        tool_catalog=tools.planner_definitions(),
        budget=build_execution_budget("user_request"),
    )

    assert result.ok
    assert len(reasoner.payload["external_evidence"]) == 2
    assert [
        item["data"]["location"]
        for item in reasoner.payload["external_evidence"]
    ] == ["西安", "深圳"]
    assert result.decision.response.sources == [
        "mcp:weather/xian",
        "mcp:weather/shenzhen",
    ]
    tools.close()
    repository.close()


def test_planner_context_omits_raw_and_unrelated_sensor_data_for_knowledge(tmp_path):
    repository = AgentRepository(tmp_path / "agent.db")
    tools = HealthDeskTools(repository)
    reasoner = FakeReasoner({"action": "answer", "response": {"summary": "answer"}})
    planner = OpenAICompatiblePlanner(reasoner)
    observation = ToolObservation(
        call_id="raw-1",
        tool_name="get_health_snapshot",
        arguments_digest="digest-raw",
        status="ok",
        result={
            "heart_rate_bpm": 72,
            "raw_payload_hex": "secret",
            "frame_path": "C:/secret/camera.jpg",
        },
        evidence_ids=["sensor-evidence"],
    )
    result = _planner_call(planner, tools, observations=[observation])
    serialized = str(reasoner.payload)
    assert result.ok
    assert reasoner.payload["observations"] == []
    assert "raw_payload_hex" not in serialized
    assert "frame_path" not in serialized
    assert all(tool["name"] != "get_health_snapshot" for tool in reasoner.payload["available_tools"])
    assert all(tool["name"] != "set_reminder_policy" for tool in reasoner.payload["available_tools"])
    tools.close()
    repository.close()


def test_planner_remote_context_switch_withholds_context_and_tools(tmp_path):
    repository = AgentRepository(tmp_path / "agent.db")
    tools = HealthDeskTools(repository)
    reasoner = FakeReasoner({"action": "clarify", "response": {"summary": "clarify"}})
    reasoner.remote_context_enabled = False
    reasoner.remote_history_enabled = False
    reasoner.remote_health_summary_enabled = False
    reasoner.remote_rag_enabled = False
    planner = OpenAICompatiblePlanner(reasoner)
    observation = ToolObservation(
        call_id="private-1",
        tool_name="query_health_summary",
        arguments_digest="digest-private",
        status="ok",
        result={"heart_rate_bpm": 72, "private_note": "sensitive"},
        evidence_ids=["private-evidence"],
    )

    result = _planner_call(
        planner,
        tools,
        observations=[observation],
        conversation_context={
            "recent_messages": [{"role": "user", "content": "sensitive history"}],
        },
        recalled_memories=[{"kind": "preference", "content": "sensitive memory"}],
    )

    assert result.ok
    assert reasoner.payload["conversation"]["recent_messages"] == []
    assert reasoner.payload["recalled_memories"] == []
    assert reasoner.payload["observations"] == []
    assert reasoner.payload["available_tools"] == []
    assert "sensitive" not in str(reasoner.payload)
    tools.close()
    repository.close()
