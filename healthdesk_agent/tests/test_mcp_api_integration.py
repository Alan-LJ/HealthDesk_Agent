from __future__ import annotations

import json
import sys
import time
from pathlib import Path

from fastapi.testclient import TestClient

from healthdesk_agent.api import create_app


SERVER_SCRIPT = Path(__file__).parent / "fixtures" / "mcp_test_server.py"


def _write_config(path: Path, *, search_remote_name: str = "echo_public") -> None:
    path.write_text(
        json.dumps(
            {
                "version": 1,
                "enabled": True,
                "connect_timeout_seconds": 5,
                "default_call_timeout_seconds": 5,
                "reconnect_min_seconds": 1,
                "reconnect_max_seconds": 2,
                "servers": [
                    {
                        "server_id": "public_test",
                        "display_name": "Public test MCP",
                        "reviewed_server_name": "healthdesk-test",
                        "enabled": True,
                        "transport": {
                            "type": "stdio",
                            "command": sys.executable,
                            "args": [str(SERVER_SCRIPT), "--transport", "stdio"],
                            "env_passthrough": [],
                        },
                        "tools": [
                            {
                                "remote_name": search_remote_name,
                                "local_name": "search_external_web",
                                "capability": "web_search",
                                "argument_map": {"max_results": "count"},
                                "allowed_argument_keys": [],
                                "error_text_prefixes": ["Error:"],
                                "output_profile": "web_search_v1",
                                "reviewed_server_version": "1.0.0",
                            },
                            {
                                "remote_name": "weather_public",
                                "local_name": "get_external_weather",
                                "capability": "weather",
                                "argument_map": {},
                                "allowed_argument_keys": [],
                                "output_profile": "weather_v1",
                                "reviewed_server_version": "1.0.0",
                            },
                        ],
                    }
                ],
            }
        ),
        encoding="utf-8",
    )


def _wait_ready(client: TestClient) -> dict:
    deadline = time.monotonic() + 10
    latest = {}
    while time.monotonic() < deadline:
        latest = client.get("/api/v1/mcp/status").json()
        if latest.get("status") == "ready":
            return latest
        time.sleep(0.05)
    raise AssertionError(f"MCP API did not become ready: {latest}")


def test_agent_api_routes_weather_and_search_through_mcp(tmp_path, monkeypatch) -> None:
    config_path = tmp_path / "mcp.json"
    _write_config(config_path)
    monkeypatch.setenv("HDA_MCP_CONFIG", str(config_path))
    monkeypatch.setenv("HDA_RAG_DB", str(tmp_path / "rag.db"))
    app = create_app(tmp_path / "agent.db")
    app.state.healthdesk.runtime.reasoner.api_key = ""
    app.state.healthdesk.runtime.reasoner.base_url = ""
    app.state.healthdesk.runtime.reasoner.model = ""

    with TestClient(app) as client:
        status = _wait_ready(client)
        assert status["services"][0]["server_name"] == "healthdesk-test"
        assert status["services"][0]["registered_tools"] == [
            "search_external_web",
            "get_external_weather",
        ]

        weather = client.post(
            "/api/v1/agent/run",
            json={"task": "今天西安什么天气呢？", "thread_id": "mcp-weather"},
        )
        assert weather.status_code == 200
        weather_body = weather.json()
        assert weather_body["output"]["task_type"] == "weather"
        assert "西安" in weather_body["output"]["summary"]
        assert "https://example.com/weather" in weather_body["output"]["sources"]
        weather_trace = [
            item
            for item in weather_body["trace"]
            if item.get("node") == "tool" and item.get("origin") == "mcp"
        ]
        assert weather_trace[0]["server_id"] == "public_test"
        assert weather_trace[0]["evidence_ids"]

        search = client.post(
            "/api/v1/agent/run",
            json={
                "task": "联网搜索近期公开发布的 HealthDesk 信息",
                "thread_id": "mcp-search",
            },
        )
        assert search.status_code == 200
        search_body = search.json()
        assert search_body["output"]["task_type"] == "external_information"
        assert "https://example.com/test" in search_body["output"]["sources"]



def test_mcp_text_error_isolated_from_api_and_local_capabilities(
    tmp_path,
    monkeypatch,
) -> None:
    config_path = tmp_path / "mcp-error.json"
    _write_config(config_path, search_remote_name="provider_error")
    monkeypatch.setenv("HDA_MCP_CONFIG", str(config_path))
    monkeypatch.setenv("HDA_RAG_DB", str(tmp_path / "rag.db"))
    app = create_app(tmp_path / "agent.db")
    app.state.healthdesk.runtime.reasoner.api_key = ""
    app.state.healthdesk.runtime.reasoner.base_url = ""
    app.state.healthdesk.runtime.reasoner.model = ""

    with TestClient(app) as client:
        _wait_ready(client)
        failed = client.post(
            "/api/v1/agent/run",
            json={
                "task": "联网搜索公开信息",
                "thread_id": "mcp-search-error",
            },
        )
        assert failed.status_code == 200
        failed_body = failed.json()
        assert "外部天气或搜索服务本次调用失败" in failed_body["output"]["summary"]
        assert "must-not-leak" not in json.dumps(failed_body, ensure_ascii=False)
        assert client.get("/health").status_code == 200

        for task in ("当前心率是多少？", "你记得我喜欢什么运动吗？"):
            local = client.post(
                "/api/v1/agent/run",
                json={"task": task, "thread_id": "mcp-local-recovery"},
            )
            assert local.status_code == 200
            assert not any(
                item.get("origin") == "mcp" for item in local.json()["trace"]
            )

        health = client.post(
            "/api/v1/agent/run",
            json={
                "task": "久坐后如何放松颈肩？",
                "thread_id": "mcp-health-recovery",
            },
        )
        assert health.status_code == 200
        assert health.json()["context"]["automatic_web_batches"] <= 1
