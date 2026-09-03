from __future__ import annotations

from healthdesk_agent.mcp.privacy import ExternalToolPrivacyGuard
from healthdesk_agent.schemas import AgentInput, IntentBundle


def _input(task: str) -> AgentInput:
    return AgentInput(task=task)


def _intent(task: str, value: str) -> IntentBundle:
    return IntentBundle(
        raw_task=task,
        intents=[value],
        requires_current_state=False,
    )


def test_weather_only_allows_location_from_current_request():
    guard = ExternalToolPrivacyGuard()
    task = "今天西安天气怎么样"

    allowed = guard.authorize(
        capability="weather",
        arguments={"location": "西安", "days": 1, "profile": "脂肪肝"},
        agent_input=_input(task),
        intent=_intent(task, "general_chat"),
    )
    blocked = guard.authorize(
        capability="weather",
        arguments={"location": "北京", "days": 1},
        agent_input=_input(task),
        intent=_intent(task, "general_chat"),
    )

    assert allowed.allowed is False
    assert allowed.reason == "external_private_argument_blocked"
    assert blocked.allowed is False
    assert blocked.reason == "external_weather_location_not_in_current_request"


def test_weather_strips_non_weather_arguments():
    guard = ExternalToolPrivacyGuard()
    task = "今天西安天气怎么样"

    result = guard.authorize(
        capability="weather",
        arguments={"location": "西安", "days": 1, "units": "metric", "note": "打羽毛球"},
        agent_input=_input(task),
        intent=_intent(task, "general_chat"),
    )

    assert result.allowed is True
    assert result.arguments == {"location": "西安", "days": 1, "units": "metric"}


def test_weather_allows_each_location_explicitly_named_in_current_request():
    guard = ExternalToolPrivacyGuard()
    task = "西安和深圳未来三天的天气情况如何？"

    xian = guard.authorize(
        capability="weather",
        arguments={"location": "西安", "days": 3, "units": "metric"},
        agent_input=_input(task),
        intent=_intent(task, "weather_query"),
    )
    shenzhen = guard.authorize(
        capability="weather",
        arguments={"location": "深圳", "days": 3, "units": "metric"},
        agent_input=_input(task),
        intent=_intent(task, "weather_query"),
    )

    assert xian.allowed is True
    assert shenzhen.allowed is True
    assert xian.arguments["location"] == "西安"
    assert shenzhen.arguments["location"] == "深圳"


def test_personal_health_search_is_generalized():
    guard = ExternalToolPrivacyGuard()
    task = "联网搜索我的脂肪肝和心率 95 适合什么运动"

    result = guard.authorize(
        capability="web_search",
        arguments={"query": "我的脂肪肝和心率 95 适合什么运动", "max_results": 5},
        agent_input=_input(task),
        intent=_intent(task, "general_chat"),
    )

    assert result.allowed is True
    assert "我的" not in result.arguments["query"]
    assert "95" not in result.arguments["query"]
    assert "personal_health_query_generalized" in result.audit_tags


def test_current_vital_value_is_removed_from_external_search():
    guard = ExternalToolPrivacyGuard()
    task = "联网搜索我的心率 95 是否正常"

    result = guard.authorize(
        capability="web_search",
        arguments={"query": task, "max_results": 5},
        agent_input=_input(task),
        intent=_intent(task, "external_search"),
    )

    assert result.allowed is True
    assert "我的" not in result.arguments["query"]
    assert "95" not in result.arguments["query"]
    assert "心率" not in result.arguments["query"]


def test_generic_private_payload_is_blocked():
    guard = ExternalToolPrivacyGuard()
    task = "查询公开资料"

    result = guard.authorize(
        capability="generic_read_only",
        arguments={"query": "公开资料", "camera_path": "C:\\private\\frame.png"},
        agent_input=_input(task),
        intent=_intent(task, "general_chat"),
    )

    assert result.allowed is False
    assert result.reason == "external_private_argument_blocked"
