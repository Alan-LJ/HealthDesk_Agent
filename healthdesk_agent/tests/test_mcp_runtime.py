from __future__ import annotations

from datetime import datetime, timezone

from healthdesk_agent.mcp.models import (
    ExternalWeatherArguments,
    ExternalWebSearchArguments,
)
from healthdesk_agent.mcp.errors import ExternalToolError
from healthdesk_agent.agent_planner import PlannerInvocation
from healthdesk_agent.reasoner import OpenAICompatibleReasoner
from healthdesk_agent.repository import AgentRepository
from healthdesk_agent.runtime import HealthDeskRuntime
from healthdesk_agent.schemas import PlannerDecision, ResponseDraft
from healthdesk_agent.tools import HealthDeskTools, ToolDefinition


class _Knowledge:
    ready = True

    def __init__(self, hits):
        self.hits = list(hits)
        self.calls = 0

    def search(self, query: str, **_kwargs):
        self.calls += 1
        return {"query": query, "retrieval_mode": "test", "hits": self.hits}


def _register_web(tools: HealthDeskTools, handler):
    return tools.registry.register(
        ToolDefinition(
            name="search_external_web",
            description="查询公开网页",
            handler=handler,
            arguments_model=ExternalWebSearchArguments,
            privacy="external_public",
            origin="mcp",
            capability="web_search",
            metadata={"server_id": "search", "remote_name": "bocha_web_search"},
        )
    )


def _offline_reasoner() -> OpenAICompatibleReasoner:
    reasoner = OpenAICompatibleReasoner()
    reasoner.api_key = ""
    reasoner.base_url = ""
    reasoner.model = ""
    return reasoner


def test_offline_workflow_uses_registered_weather_capability(tmp_path) -> None:
    repository = AgentRepository(tmp_path / "agent.db")
    tools = HealthDeskTools(repository)
    calls: list[dict] = []

    def weather(**arguments):
        calls.append(arguments)
        return {
            "kind": "weather",
            "data": {
                "location": "西安",
                "summary": "晴，18°C",
                "temperature": 18,
                "humidity": 42,
                "wind": "东北风 2 级",
            },
            "sources": ["https://example.com/weather"],
            "retrieved_at": datetime.now(timezone.utc).isoformat(),
            "limitations": [],
        }

    dispose = tools.registry.register(
        ToolDefinition(
            name="get_external_weather",
            description="查询室外天气",
            handler=weather,
            arguments_model=ExternalWeatherArguments,
            privacy="external_public",
            origin="mcp",
            capability="weather",
            metadata={
                "server_id": "weather",
                "remote_name": "get_weather_summary",
            },
        )
    )
    runtime = HealthDeskRuntime(
        repository,
        tools,
        reasoner=_offline_reasoner(),
    )
    try:
        result = runtime.run("今天西安什么天气呢？", thread_id="weather")
        assert calls == [{"location": "西安", "days": 1, "units": "metric"}]
        assert result.output.task_type == "weather"
        assert "晴" in result.output.summary
        assert result.output.sources == ["https://example.com/weather"]
    finally:
        runtime.close()
        dispose()
        repository.close()


def test_search_arguments_are_derived_from_current_message(tmp_path) -> None:
    repository = AgentRepository(tmp_path / "agent.db")
    tools = HealthDeskTools(repository)
    calls: list[dict] = []

    def search(**arguments):
        calls.append(arguments)
        return {
            "kind": "web_search",
            "data": {
                "results": [
                    {
                        "title": "运动资料",
                        "snippet": "公开健康资料",
                        "url": "https://example.com/public",
                    }
                ]
            },
            "sources": ["https://example.com/public"],
            "retrieved_at": datetime.now(timezone.utc).isoformat(),
            "limitations": [],
        }

    dispose = tools.registry.register(
        ToolDefinition(
            name="search_external_web",
            description="查询公开网页",
            handler=search,
            arguments_model=ExternalWebSearchArguments,
            privacy="external_public",
            origin="mcp",
            capability="web_search",
            metadata={
                "server_id": "search",
                "remote_name": "bocha_web_search",
            },
        )
    )
    runtime = HealthDeskRuntime(
        repository,
        tools,
        reasoner=_offline_reasoner(),
    )
    try:
        result = runtime.run(
            "联网搜索我的脂肪肝和心率 95 适合什么运动",
            thread_id="search",
        )
        assert len(calls) == 1
        assert "我的" not in calls[0]["query"]
        assert "95" not in calls[0]["query"]
        assert result.output.task_type == "external_information"
        assert result.output.sources == ["https://example.com/public"]
        tool_trace = [
            item
            for item in result.trace
            if item.get("node") == "tool" and item.get("origin") == "mcp"
        ]
        assert tool_trace[0]["server_id"] == "search"
        assert tool_trace[0]["remote_tool_name"] == "bocha_web_search"
        assert tool_trace[0]["evidence_ids"]
    finally:
        runtime.close()
        dispose()
        repository.close()


def test_weather_without_explicit_location_does_not_call_tool(tmp_path) -> None:
    repository = AgentRepository(tmp_path / "agent.db")
    tools = HealthDeskTools(repository)
    called = False

    def weather(**_arguments):
        nonlocal called
        called = True
        return {}

    dispose = tools.registry.register(
        ToolDefinition(
            name="get_external_weather",
            description="查询室外天气",
            handler=weather,
            arguments_model=ExternalWeatherArguments,
            privacy="external_public",
            origin="mcp",
            capability="weather",
            metadata={"server_id": "weather", "remote_name": "weather"},
        )
    )
    runtime = HealthDeskRuntime(
        repository,
        tools,
        reasoner=_offline_reasoner(),
    )
    try:
        result = runtime.run("今天天气怎么样？", thread_id="weather-clarify")
        assert called is False
        assert "明确" in result.output.summary
        assert "城市" in result.output.summary
    finally:
        runtime.close()
        dispose()
        repository.close()


def test_online_weather_fast_path_uses_one_model_call_after_tool(tmp_path) -> None:
    repository = AgentRepository(tmp_path / "agent.db")
    tools = HealthDeskTools(repository)
    calls: list[dict] = []

    def weather(**arguments):
        calls.append(arguments)
        return {
            "kind": "weather",
            "data": {"location": "西安", "summary": "晴，29°C"},
            "sources": ["mcp:weather/get_weather_summary"],
            "retrieved_at": datetime.now(timezone.utc).isoformat(),
            "limitations": [],
        }

    class AnswerPlanner:
        available = True

        def __init__(self):
            self.calls = 0

        def plan(self, *_args, **kwargs):
            self.calls += 1
            assert kwargs["observations"]
            return PlannerInvocation(
                decision=PlannerDecision(
                    action="answer",
                    response=ResponseDraft(summary="西安今天晴，适合户外活动。"),
                    confidence=0.8,
                ),
                runtime="test:model",
                input_tokens=50,
                output_tokens=20,
            )

    dispose = tools.registry.register(
        ToolDefinition(
            name="get_external_weather",
            description="查询室外天气",
            handler=weather,
            arguments_model=ExternalWeatherArguments,
            privacy="external_public",
            origin="mcp",
            capability="weather",
            metadata={"server_id": "weather", "remote_name": "get_weather_summary"},
        )
    )
    planner = AnswerPlanner()
    runtime = HealthDeskRuntime(
        repository,
        tools,
        reasoner=_offline_reasoner(),
        planner=planner,
    )
    try:
        result = runtime.run("查询西安今天天气", thread_id="weather-fast")
        assert calls == [{"location": "西安", "days": 1, "units": "metric"}]
        assert planner.calls == 1
        assert result.context.model_calls == 1
        assert result.context.recalled_memory_count == 0
        assert result.output.summary == "西安今天晴，适合户外活动。"
        assert any(
            item.get("node") == "recall_memory"
            and item.get("status") == "skipped_external_request"
            for item in result.trace
        )
        assert any(
            item.get("status") == "deterministic_external_route"
            for item in result.trace
        )
    finally:
        runtime.close()
        dispose()
        repository.close()


def test_online_multi_city_weather_calls_each_location_with_requested_days(tmp_path) -> None:
    repository = AgentRepository(tmp_path / "agent.db")
    tools = HealthDeskTools(repository)
    calls: list[dict] = []

    def weather(**arguments):
        calls.append(arguments)
        location = arguments["location"]
        return {
            "kind": "weather",
            "data": {"location": location, "summary": f"{location}三日天气"},
            "sources": [f"mcp:weather/{location}"],
            "retrieved_at": datetime.now(timezone.utc).isoformat(),
            "limitations": [],
        }

    class MultiCityPlanner:
        available = True

        def __init__(self):
            self.calls = 0

        def plan(self, *_args, **kwargs):
            self.calls += 1
            observations = kwargs["observations"]
            assert [item.result["data"]["location"] for item in observations] == [
                "西安",
                "深圳",
            ]
            return PlannerInvocation(
                decision=PlannerDecision(
                    action="answer",
                    response=ResponseDraft(summary="已比较西安和深圳未来三天天气。"),
                    confidence=0.8,
                ),
                runtime="test:model",
                input_tokens=80,
                output_tokens=25,
            )

    dispose = tools.registry.register(
        ToolDefinition(
            name="get_external_weather",
            description="查询室外天气",
            handler=weather,
            arguments_model=ExternalWeatherArguments,
            privacy="external_public",
            origin="mcp",
            capability="weather",
            metadata={"server_id": "weather", "remote_name": "get_weather_summary"},
        )
    )
    planner = MultiCityPlanner()
    runtime = HealthDeskRuntime(
        repository,
        tools,
        reasoner=_offline_reasoner(),
        planner=planner,
    )
    try:
        result = runtime.run(
            "西安和深圳未来三天的天气情况如何？",
            thread_id="multi-city-weather",
        )
        assert calls == [
            {"location": "西安", "days": 3, "units": "metric"},
            {"location": "深圳", "days": 3, "units": "metric"},
        ]
        assert planner.calls == 1
        assert result.context.tool_calls == 2
        assert result.output.summary == "已比较西安和深圳未来三天天气。"
    finally:
        runtime.close()
        dispose()
        repository.close()


def test_weather_synthesis_failure_does_not_repeat_external_call(tmp_path) -> None:
    repository = AgentRepository(tmp_path / "agent.db")
    tools = HealthDeskTools(repository)
    calls: list[dict] = []

    def weather(**arguments):
        calls.append(arguments)
        return {
            "kind": "weather",
            "data": {
                "location": "西安",
                "summary": "晴；当前温度 29°C；降水概率 0%",
            },
            "sources": ["mcp:weather/get_weather_summary"],
            "retrieved_at": datetime.now(timezone.utc).isoformat(),
            "limitations": [],
        }

    class FailingPlanner:
        available = True

        def plan(self, *_args, **_kwargs):
            return PlannerInvocation(
                decision=None,
                runtime="test:model",
                error_type="timeout",
                error="timed out",
            )

    dispose = tools.registry.register(
        ToolDefinition(
            name="get_external_weather",
            description="查询室外天气",
            handler=weather,
            arguments_model=ExternalWeatherArguments,
            privacy="external_public",
            origin="mcp",
            capability="weather",
            metadata={"server_id": "weather", "remote_name": "get_weather_summary"},
        )
    )
    runtime = HealthDeskRuntime(
        repository,
        tools,
        reasoner=_offline_reasoner(),
        planner=FailingPlanner(),
    )
    try:
        result = runtime.run("查询西安今天天气", thread_id="weather-fallback")
        assert len(calls) == 1
        assert result.output.runtime == "mcp_external"
        assert "当前温度 29°C" in result.output.summary
        assert "# Weather Summary" not in result.output.summary
        assert result.stop_reason == "external_synthesis_failed"
    finally:
        runtime.close()
        dispose()
        repository.close()


def test_current_public_fact_uses_direct_web_route(tmp_path) -> None:
    repository = AgentRepository(tmp_path / "agent.db")
    knowledge = _Knowledge([])
    tools = HealthDeskTools(repository, knowledge)
    web_calls: list[dict] = []

    def search(**arguments):
        web_calls.append(arguments)
        return {
            "kind": "web_search",
            "data": {
                "results": [
                    {
                        "title": "金价",
                        "snippet": "当前公开报价",
                        "url": "https://example.com/gold",
                    }
                ]
            },
            "sources": ["https://example.com/gold"],
            "retrieved_at": datetime.now(timezone.utc).isoformat(),
            "limitations": [],
        }

    class AnswerPlanner:
        available = True
        calls = 0

        def plan(self, *_args, **kwargs):
            self.calls += 1
            assert any(item.origin == "mcp" for item in kwargs["observations"])
            return PlannerInvocation(
                decision=PlannerDecision(
                    action="answer",
                    response=ResponseDraft(
                        summary="已根据公开报价整理。",
                        sources=["https://example.com/gold"],
                    ),
                    confidence=0.8,
                ),
                runtime="test:model",
            )

    dispose = _register_web(tools, search)
    planner = AnswerPlanner()
    runtime = HealthDeskRuntime(repository, tools, planner=planner)
    try:
        result = runtime.run("国际金价目前多少", thread_id="gold")

        assert len(web_calls) == 1
        assert web_calls[0]["freshness"] == "day"
        assert knowledge.calls == 0
        assert planner.calls == 1
        assert result.output.task_type == "external_information"
        assert result.context.automatic_web_batches == 1
        assert any(
            item.get("node") == "external_route"
            and item.get("status") == "direct_web"
            for item in result.trace
        )
    finally:
        runtime.close()
        dispose()
        repository.close()


def test_sufficient_local_health_evidence_does_not_use_web(tmp_path) -> None:
    repository = AgentRepository(tmp_path / "agent.db")
    knowledge = _Knowledge(
        [{"score": 0.82, "citation": "本地资料，p.1", "snippet": "坐姿资料"}]
    )
    tools = HealthDeskTools(repository, knowledge)
    web_calls: list[dict] = []

    class AnswerPlanner:
        available = True

        @staticmethod
        def plan(*_args, **kwargs):
            assert all(item.origin != "mcp" for item in kwargs["observations"])
            return PlannerInvocation(
                decision=PlannerDecision(
                    action="answer",
                    response=ResponseDraft(
                        summary="本地资料足以回答。",
                        sources=["本地资料，p.1"],
                    ),
                    confidence=0.8,
                ),
                runtime="test:model",
            )

    dispose = _register_web(tools, lambda **arguments: web_calls.append(arguments))
    runtime = HealthDeskRuntime(repository, tools, planner=AnswerPlanner())
    try:
        result = runtime.run("什么是健康的屏幕距离", thread_id="local-enough")

        assert knowledge.calls == 1
        assert web_calls == []
        assert result.context.automatic_web_attempted is False
        assert any(
            item.get("node") == "local_evidence_gate"
            and item.get("status") == "sufficient"
            for item in result.trace
        )
    finally:
        runtime.close()
        dispose()
        repository.close()


def test_insufficient_local_health_evidence_uses_web_once(tmp_path) -> None:
    repository = AgentRepository(tmp_path / "agent.db")
    knowledge = _Knowledge([])
    tools = HealthDeskTools(repository, knowledge)
    web_calls: list[dict] = []

    def search(**arguments):
        web_calls.append(arguments)
        return {
            "kind": "web_search",
            "data": {
                "results": [
                    {
                        "title": "公开健康资料",
                        "snippet": "空气污染与办公健康",
                        "url": "https://example.com/health",
                    }
                ]
            },
            "sources": ["https://example.com/health"],
            "retrieved_at": datetime.now(timezone.utc).isoformat(),
            "limitations": [],
        }

    class AnswerPlanner:
        available = True
        calls = 0

        def plan(self, *_args, **kwargs):
            self.calls += 1
            assert any(item.origin == "mcp" for item in kwargs["observations"])
            return PlannerInvocation(
                decision=PlannerDecision(
                    action="answer",
                    response=ResponseDraft(
                        summary="已用公开资料补充回答。",
                        sources=["https://example.com/health"],
                    ),
                    confidence=0.8,
                ),
                runtime="test:model",
            )

    dispose = _register_web(tools, search)
    planner = AnswerPlanner()
    runtime = HealthDeskRuntime(repository, tools, planner=planner)
    try:
        result = runtime.run(
            "空气污染对办公健康有什么影响",
            thread_id="local-fallback",
        )

        assert knowledge.calls == 1
        assert len(web_calls) == 1
        assert planner.calls == 1
        assert result.context.automatic_web_attempted is True
        assert result.context.automatic_web_batches == 1
        assert result.output.sources == ["https://example.com/health"]
        assert any(
            item.get("node") == "automatic_web_fallback"
            and item.get("status") == "authorized"
            for item in result.trace
        )
    finally:
        runtime.close()
        dispose()
        repository.close()


def test_external_quota_failure_is_classified_and_not_retried(tmp_path) -> None:
    repository = AgentRepository(tmp_path / "agent.db")
    tools = HealthDeskTools(repository)
    calls = 0

    def search(**_arguments):
        nonlocal calls
        calls += 1
        raise ExternalToolError("quota_exhausted")

    dispose = _register_web(tools, search)
    runtime = HealthDeskRuntime(repository, tools, reasoner=_offline_reasoner())
    try:
        result = runtime.run("国际金价目前多少", thread_id="quota")

        assert calls == 1
        assert result.context.automatic_web_batches == 1
        assert "额度不足" in result.output.summary
        assert any(
            item.get("error_type") == "quota_exhausted"
            for item in result.trace
            if item.get("origin") == "mcp"
        )
    finally:
        runtime.close()
        dispose()
        repository.close()
