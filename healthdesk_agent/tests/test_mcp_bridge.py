from __future__ import annotations

from typing import Any

import pytest

from healthdesk_agent.mcp.bridge import McpToolBridge
from healthdesk_agent.mcp.models import (
    McpConfigLoadResult,
    McpDiscoveredTool,
    McpHostConfig,
    McpRawResult,
    McpServerConfig,
    McpToolBinding,
    StdioTransportConfig,
)
from healthdesk_agent.tools import ToolRegistry


class FakeHost:
    def __init__(self) -> None:
        self.config = McpHostConfig(enabled=True)
        self.connected = None
        self.disconnected = None
        self.calls: list[tuple[str, str, dict[str, Any], float]] = []
        self.raw_result: McpRawResult | None = None

    def set_lifecycle_callbacks(self, *, on_connected, on_disconnected) -> None:
        self.connected = on_connected
        self.disconnected = on_disconnected

    def call_tool(
        self,
        server_id: str,
        remote_name: str,
        arguments: dict[str, Any],
        timeout_seconds: float,
    ) -> McpRawResult:
        self.calls.append((server_id, remote_name, arguments, timeout_seconds))
        if self.raw_result is not None:
            return self.raw_result
        return McpRawResult(
            server_id=server_id,
            server_name="fake-search",
            server_version="1.0.0",
            remote_tool_name=remote_name,
            structured_content={
                "results": [
                    {
                        "title": "西安天气",
                        "description": "今日天气信息",
                        "url": "https://example.com/weather",
                    }
                ]
            },
        )


def _server(version: str = "1.0.0") -> McpServerConfig:
    return McpServerConfig(
        server_id="search",
        display_name="Search",
        enabled=True,
        transport=StdioTransportConfig(type="stdio", command="node"),
        tools=[
            McpToolBinding(
                remote_name="remote_search",
                local_name="search_external_web",
                capability="web_search",
                argument_map={
                    "max_results": "count",
                    "language": "search_lang",
                },
                output_profile="web_search_v1",
                reviewed_server_version=version,
            )
        ],
    )


def _remote(*, destructive: bool = False) -> McpDiscoveredTool:
    return McpDiscoveredTool(
        name="remote_search",
        description="Search public web pages.",
        input_schema={
            "type": "object",
            "properties": {
                "query": {"type": "string"},
                "count": {"type": "integer"},
                "search_lang": {"type": "string"},
            },
            "required": ["query"],
            "additionalProperties": False,
        },
        annotations={
            "readOnlyHint": not destructive,
            "destructiveHint": destructive,
        },
    )


def _bocha_server() -> McpServerConfig:
    return McpServerConfig(
        server_id="bocha_search",
        display_name="Bocha Search MCP",
        reviewed_server_name="Bocha Search",
        enabled=True,
        transport=StdioTransportConfig(type="stdio", command="python"),
        tools=[
            McpToolBinding(
                remote_name="bocha_web_search",
                local_name="search_external_web",
                capability="web_search",
                argument_map={"max_results": "count"},
                argument_value_maps={
                    "freshness": {
                        "day": "oneDay",
                        "week": "oneWeek",
                        "month": "oneMonth",
                        "year": "oneYear",
                    }
                },
                allowed_argument_keys=["query", "max_results", "freshness"],
                error_text_prefixes=[
                    "Invalid input:",
                    "Error:",
                    "Bocha Web Search API HTTP error occurred:",
                    "Error communicating with Bocha Web Search API:",
                    "Unexpected error:",
                ],
                output_profile="web_search_v1",
                reviewed_server_version="1.6.0",
            )
        ],
    )


def _bocha_remote() -> McpDiscoveredTool:
    return McpDiscoveredTool(
        name="bocha_web_search",
        description="Search public web pages.",
        input_schema={
            "type": "object",
            "properties": {
                "query": {"type": "string"},
                "freshness": {"type": "string", "default": "noLimit"},
                "count": {"type": "integer", "default": 10},
            },
            "required": ["query"],
        },
    )


def test_bridge_registers_only_bound_read_only_tool_and_maps_arguments() -> None:
    host = FakeHost()
    registry = ToolRegistry()
    bridge = McpToolBridge(host, registry)

    registered = bridge.reconcile_server(
        _server(),
        "fake-search",
        "1.0.0",
        [_remote(), McpDiscoveredTool(name="unapproved", input_schema={})],
    )

    assert registered == ["search_external_web"]
    definition = registry.definition("search_external_web")
    assert definition is not None
    assert definition.origin == "mcp"
    assert definition.privacy == "external_public"
    result = registry.call(
        "search_external_web",
        query="西安天气",
        max_results=3,
        language="zh",
    )
    assert host.calls[0][2] == {
        "query": "西安天气",
        "count": 3,
        "search_lang": "zh-hans",
    }
    assert result["kind"] == "web_search"
    assert result["sources"] == ["https://example.com/weather"]


def test_bridge_rejects_unreviewed_server_version() -> None:
    bridge = McpToolBridge(FakeHost(), ToolRegistry())

    with pytest.raises(RuntimeError, match="reviewed version"):
        bridge.reconcile_server(
            _server("1.0.0"),
            "fake-search",
            "2.0.0",
            [_remote()],
        )


def test_bridge_does_not_register_destructive_remote_tool() -> None:
    registry = ToolRegistry()
    bridge = McpToolBridge(FakeHost(), registry)

    assert bridge.reconcile_server(
        _server(),
        "fake-search",
        "1.0.0",
        [_remote(destructive=True)],
    ) == []
    assert registry.definition("search_external_web") is None


def test_bridge_unregisters_tools_when_server_disconnects() -> None:
    registry = ToolRegistry()
    bridge = McpToolBridge(FakeHost(), registry)
    bridge.reconcile_server(_server(), "fake-search", "1.0.0", [_remote()])

    bridge.dispose_server("search")

    assert registry.definition("search_external_web") is None


def test_bridge_rejects_unreviewed_server_identity() -> None:
    bridge = McpToolBridge(FakeHost(), ToolRegistry())

    with pytest.raises(RuntimeError, match="reviewed service"):
        bridge.reconcile_server(
            _bocha_server(),
            "Different Search",
            "1.6.0",
            [_bocha_remote()],
        )


@pytest.mark.parametrize(
    ("freshness", "expected"),
    [
        ("day", "oneDay"),
        ("week", "oneWeek"),
        ("month", "oneMonth"),
        ("year", "oneYear"),
    ],
)
def test_bocha_binding_maps_approved_arguments_only(
    freshness: str,
    expected: str,
) -> None:
    host = FakeHost()
    registry = ToolRegistry()
    bridge = McpToolBridge(host, registry)

    registered = bridge.reconcile_server(
        _bocha_server(),
        "Bocha Search",
        "1.6.0",
        [
            _bocha_remote(),
            McpDiscoveredTool(name="bocha_ai_search", input_schema={}),
        ],
    )
    registry.call(
        "search_external_web",
        query="西安公开新闻",
        max_results=4,
        language="zh",
        freshness=freshness,
    )

    assert registered == ["search_external_web"]
    assert host.calls[-1][1] == "bocha_web_search"
    assert host.calls[-1][2] == {
        "query": "西安公开新闻",
        "count": 4,
        "freshness": expected,
    }
    assert registry.definition("bocha_ai_search") is None


def test_bocha_binding_rejects_remote_contract_drift() -> None:
    bridge = McpToolBridge(FakeHost(), ToolRegistry())
    remote = _bocha_remote().model_copy(
        update={
            "input_schema": {
                "type": "object",
                "properties": {
                    "query": {"type": "string"},
                    "freshness": {"type": "string"},
                    "count": {"type": "string"},
                },
                "required": ["query"],
            }
        }
    )

    with pytest.raises(RuntimeError, match="reviewed binding"):
        bridge.reconcile_server(
            _bocha_server(),
            "Bocha Search",
            "1.6.0",
            [remote],
        )


def test_bocha_binding_does_not_register_unlisted_ai_search() -> None:
    registry = ToolRegistry()
    bridge = McpToolBridge(FakeHost(), registry)

    registered = bridge.reconcile_server(
        _bocha_server(),
        "Bocha Search",
        "1.6.0",
        [McpDiscoveredTool(name="bocha_ai_search", input_schema={})],
    )

    assert registered == []
    assert registry.definition("search_external_web") is None
    with pytest.raises(ValueError, match="Unknown tool"):
        registry.call("bocha_ai_search", query="公开新闻")


def test_bocha_binding_omits_optional_freshness_and_language() -> None:
    host = FakeHost()
    registry = ToolRegistry()
    bridge = McpToolBridge(host, registry)
    bridge.reconcile_server(
        _bocha_server(),
        "Bocha Search",
        "1.6.0",
        [_bocha_remote()],
    )

    registry.call(
        "search_external_web",
        query="西安公开新闻",
        max_results=10,
        language="zh",
    )

    assert host.calls[-1][2] == {"query": "西安公开新闻", "count": 10}


def test_bocha_binding_rejects_unmapped_freshness_value_before_call() -> None:
    binding = _bocha_server().tools[0].model_copy(
        update={"argument_value_maps": {"freshness": {"day": "oneDay"}}}
    )

    with pytest.raises(ValueError, match="not approved"):
        McpToolBridge._map_arguments(
            {"query": "公开新闻", "freshness": "week"},
            binding,
            _bocha_remote().input_schema,
        )


@pytest.mark.parametrize(
    "error_text,expected_kind",
    [
        ("Invalid input: bad freshness", "provider_error"),
        ("Error: BOCHA_API_KEY=do-not-leak", "provider_error"),
        ("Bocha Web Search API HTTP error occurred: 400 log_id=secret-log", "provider_error"),
        ("Bocha Web Search API HTTP error occurred: 401 log_id=secret-log", "not_configured"),
        ("Bocha Web Search API HTTP error occurred: 403 log_id=secret-log", "quota_exhausted"),
        ("Bocha Web Search API HTTP error occurred: 429 log_id=secret-log", "rate_limited"),
        ("Error communicating with Bocha Web Search API: timed out", "timeout"),
        ("Unexpected error: authorization=Bearer-secret", "provider_error"),
    ],
)
def test_bocha_text_errors_are_rejected_without_echoing_upstream_body(
    error_text: str,
    expected_kind: str,
) -> None:
    host = FakeHost()
    host.raw_result = McpRawResult(
        server_id="bocha_search",
        server_name="Bocha Search",
        server_version="1.6.0",
        remote_tool_name="bocha_web_search",
        content=[{"type": "text", "text": error_text}],
    )
    registry = ToolRegistry()
    bridge = McpToolBridge(host, registry)
    bridge.reconcile_server(
        _bocha_server(),
        "Bocha Search",
        "1.6.0",
        [_bocha_remote()],
    )

    with pytest.raises(RuntimeError) as exc_info:
        registry.call("search_external_web", query="公开新闻")

    message = str(exc_info.value)
    assert message == f"external_tool_failed:{expected_kind}"
    assert "do-not-leak" not in message
    assert "secret-log" not in message
    assert "Bearer-secret" not in message


def test_error_word_inside_normal_search_result_is_not_rejected() -> None:
    host = FakeHost()
    host.raw_result = McpRawResult(
        server_id="bocha_search",
        server_name="Bocha Search",
        server_version="1.6.0",
        remote_tool_name="bocha_web_search",
        content=[
            {
                "type": "text",
                "text": (
                    "Title: Error handling guide\n"
                    "URL: https://example.com/error-guide\n"
                    "Description: A public guide.\n"
                    "Published date: 2026-09-01\n"
                    "Site name: Example"
                ),
            }
        ],
    )
    registry = ToolRegistry()
    bridge = McpToolBridge(host, registry)
    bridge.reconcile_server(
        _bocha_server(),
        "Bocha Search",
        "1.6.0",
        [_bocha_remote()],
    )

    result = registry.call("search_external_web", query="错误处理公开资料")

    assert result["data"]["results"][0]["title"] == "Error handling guide"
