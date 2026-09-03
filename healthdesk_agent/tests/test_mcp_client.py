from __future__ import annotations

import socket
import subprocess
import sys
import time
from pathlib import Path

import pytest

from healthdesk_agent.mcp.client import McpHost
from healthdesk_agent.mcp.models import (
    McpConfigLoadResult,
    McpHostConfig,
    McpServerConfig,
    StdioTransportConfig,
    StreamableHttpTransportConfig,
)


SERVER_SCRIPT = Path(__file__).parent / "fixtures" / "mcp_test_server.py"


def _load_result(server: McpServerConfig) -> McpConfigLoadResult:
    return McpConfigLoadResult(
        path="test-mcp.json",
        exists=True,
        config=McpHostConfig(
            enabled=True,
            connect_timeout_seconds=5,
            default_call_timeout_seconds=5,
            reconnect_min_seconds=1,
            reconnect_max_seconds=2,
            servers=[server],
        ),
    )


def _callbacks(host: McpHost) -> list[str]:
    discovered_names: list[str] = []

    def connected(server, server_name, version, tools):
        assert server_name == "healthdesk-test"
        assert version == "1.0.0"
        discovered_names.extend(item.name for item in tools)
        return [item.name for item in tools]

    host.set_lifecycle_callbacks(
        on_connected=connected,
        on_disconnected=lambda _server_id: None,
    )
    return discovered_names


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _wait_for_port(port: int, timeout: float = 10.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.2):
                return
        except OSError:
            time.sleep(0.05)
    raise AssertionError("HTTP MCP test server did not start")


def test_stdio_transport_discovers_and_calls_tools() -> None:
    server = McpServerConfig(
        server_id="stdio_test",
        display_name="stdio test",
        enabled=True,
        transport=StdioTransportConfig(
            type="stdio",
            command=sys.executable,
            args=[str(SERVER_SCRIPT), "--transport", "stdio"],
        ),
    )
    host = McpHost(_load_result(server))
    discovered = _callbacks(host)
    try:
        host.start()
        assert host.wait_until_settled(10)
        assert host.status().services[0].status == "ready"
        assert host.status().services[0].server_name == "healthdesk-test"
        assert {"echo_public", "wait_tool"}.issubset(discovered)

        result = host.call_tool(
            "stdio_test",
            "echo_public",
            {"query": "西安天气", "count": 2},
            3,
        )
        assert result.server_version == "1.0.0"
        assert result.structured_content["query"] == "西安天气"
    finally:
        host.close()


def test_streamable_http_transport_discovers_and_calls_tools() -> None:
    port = _free_port()
    process = subprocess.Popen(
        [
            sys.executable,
            str(SERVER_SCRIPT),
            "--transport",
            "http",
            "--port",
            str(port),
        ],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    host = McpHost(
        _load_result(
            McpServerConfig(
                server_id="http_test",
                display_name="http test",
                enabled=True,
                transport=StreamableHttpTransportConfig(
                    type="streamable_http",
                    url=f"http://127.0.0.1:{port}/mcp",
                ),
            )
        )
    )
    _callbacks(host)
    try:
        _wait_for_port(port)
        host.start()
        assert host.wait_until_settled(10)
        assert host.status().services[0].status == "ready"
        result = host.call_tool(
            "http_test",
            "echo_public",
            {"query": "public information"},
            3,
        )
        assert result.structured_content["query"] == "public information"
    finally:
        host.close()
        process.terminate()
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            process.kill()


def test_call_timeout_cancels_request_without_hanging_host() -> None:
    server = McpServerConfig(
        server_id="timeout_test",
        display_name="timeout test",
        enabled=True,
        transport=StdioTransportConfig(
            type="stdio",
            command=sys.executable,
            args=[str(SERVER_SCRIPT), "--transport", "stdio"],
        ),
    )
    host = McpHost(_load_result(server))
    _callbacks(host)
    try:
        host.start()
        assert host.wait_until_settled(10)
        with pytest.raises(TimeoutError, match="timed out"):
            host.call_tool(
                "timeout_test",
                "wait_tool",
                {"delay_seconds": 5},
                1,
            )
    finally:
        host.close()


def test_stdio_environment_only_forwards_approved_bocha_key(monkeypatch) -> None:
    monkeypatch.setenv("BOCHA_API_KEY", "approved-secret")
    monkeypatch.setenv("UNAPPROVED_SECRET", "must-not-be-forwarded")
    transport = StdioTransportConfig(
        type="stdio",
        command="python",
        env_passthrough=["BOCHA_API_KEY"],
    )

    environment = McpHost._stdio_environment(transport)

    assert environment["BOCHA_API_KEY"] == "approved-secret"
    assert "UNAPPROVED_SECRET" not in environment


def test_stdio_environment_reads_persisted_user_key(monkeypatch) -> None:
    monkeypatch.delenv("BOCHA_API_KEY", raising=False)
    monkeypatch.setattr(
        "healthdesk_agent.mcp.client.read_environment_variable",
        lambda name: "persisted-secret" if name == "BOCHA_API_KEY" else "",
    )
    transport = StdioTransportConfig(
        type="stdio",
        command="python",
        env_passthrough=["BOCHA_API_KEY"],
    )

    environment = McpHost._stdio_environment(transport)

    assert environment["BOCHA_API_KEY"] == "persisted-secret"
