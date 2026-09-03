from __future__ import annotations

import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from healthdesk_agent.mcp.config import McpConfigLoader
from healthdesk_agent.mcp.models import McpHostConfig


def _config() -> dict:
    return {
        "version": 1,
        "enabled": True,
        "servers": [
            {
                "server_id": "weather",
                "display_name": "Weather",
                "enabled": True,
                "transport": {
                    "type": "stdio",
                    "command": "node",
                    "args": ["weather.js"],
                    "env_passthrough": ["WEATHER_TEST_TOKEN"],
                },
                "tools": [
                    {
                        "remote_name": "get_weather_summary",
                        "local_name": "get_external_weather",
                        "capability": "weather",
                        "effect": "read_only",
                        "argument_map": {"location": "city_name"},
                        "allowed_argument_keys": ["city_name"],
                        "output_profile": "weather_v1",
                        "reviewed_server_version": "1.25.14",
                    }
                ],
            }
        ],
    }


def test_missing_config_is_disabled(tmp_path):
    result = McpConfigLoader(tmp_path / "missing.json").load()

    assert result.exists is False
    assert result.usable is False
    assert result.config.enabled is False


def test_invalid_json_is_reported_without_raising(tmp_path):
    path = tmp_path / "mcp.json"
    path.write_text("{broken", encoding="utf-8")

    result = McpConfigLoader(path).load()

    assert result.exists is True
    assert result.usable is False
    assert result.issues[0].code == "invalid_mcp_config"


def test_utf8_bom_config_is_supported(tmp_path):
    path = tmp_path / "mcp.json"
    path.write_text(json.dumps(_config()), encoding="utf-8-sig")

    result = McpConfigLoader(path).load()

    assert result.exists is True
    assert result.config.enabled is True
    assert all(issue.code != "invalid_mcp_config" for issue in result.issues)


def test_validation_error_does_not_echo_unknown_secret_value(tmp_path):
    path = tmp_path / "mcp.json"
    value = _config()
    value["servers"][0]["api_key"] = "do-not-leak-this-value"
    path.write_text(json.dumps(value), encoding="utf-8")

    result = McpConfigLoader(path).load()

    assert result.usable is False
    assert "do-not-leak-this-value" not in result.model_dump_json()


def test_environment_issue_never_contains_secret(tmp_path, monkeypatch):
    path = tmp_path / "mcp.json"
    path.write_text(json.dumps(_config()), encoding="utf-8")
    monkeypatch.delenv("WEATHER_TEST_TOKEN", raising=False)

    result = McpConfigLoader(path).load()
    serialized = result.model_dump_json()

    assert result.config.enabled is True
    assert result.issues[0].code == "missing_environment_variable"
    assert "WEATHER_TEST_TOKEN" in serialized
    assert "secret-value" not in serialized


def test_http_credentials_and_non_http_urls_are_rejected():
    value = _config()
    value["servers"][0]["transport"] = {
        "type": "streamable_http",
        "url": "file:///tmp/mcp",
    }

    with pytest.raises(ValidationError):
        McpHostConfig.model_validate(value)

    value["servers"][0]["transport"] = {
        "type": "streamable_http",
        "url": "https://example.com/mcp?token=do-not-store-secrets-here",
    }
    with pytest.raises(ValidationError):
        McpHostConfig.model_validate(value)


def test_duplicate_local_tool_names_are_rejected():
    value = _config()
    duplicate = json.loads(json.dumps(value["servers"][0]))
    duplicate["server_id"] = "weather-two"
    value["servers"].append(duplicate)

    with pytest.raises(ValidationError):
        McpHostConfig.model_validate(value)


def test_shell_command_syntax_is_rejected():
    value = _config()
    value["servers"][0]["transport"]["command"] = "node | powershell"

    with pytest.raises(ValidationError):
        McpHostConfig.model_validate(value)


def test_bocha_binding_accepts_reviewed_identity_and_bounded_value_maps():
    value = _config()
    server = value["servers"][0]
    server["reviewed_server_name"] = "Bocha Search"
    binding = server["tools"][0]
    binding["argument_value_maps"] = {
        "freshness": {
            "day": "oneDay",
            "week": "oneWeek",
            "month": "oneMonth",
            "year": "oneYear",
        }
    }
    binding["error_text_prefixes"] = ["Invalid input:", "Error:"]

    config = McpHostConfig.model_validate(value)

    assert config.servers[0].reviewed_server_name == "Bocha Search"
    assert config.servers[0].tools[0].argument_value_maps["freshness"]["day"] == "oneDay"
    assert config.servers[0].tools[0].error_text_prefixes == [
        "Invalid input:",
        "Error:",
    ]


@pytest.mark.parametrize(
    "field_value",
    [
        {"freshness": {}},
        {"bad-name": {"day": "oneDay"}},
        {"freshness": {"": "oneDay"}},
        {"freshness": {"day": ""}},
        {"freshness": {str(index): str(index) for index in range(33)}},
    ],
)
def test_invalid_argument_value_maps_are_rejected(field_value):
    value = _config()
    value["servers"][0]["tools"][0]["argument_value_maps"] = field_value

    with pytest.raises(ValidationError):
        McpHostConfig.model_validate(value)


@pytest.mark.parametrize(
    "prefixes",
    [
        [""],
        ["Error:", "error:"],
        ["Error:\nsecret"],
        [f"Error: {'x' * 200}"],
        [f"Error {index}:" for index in range(17)],
    ],
)
def test_invalid_error_text_prefixes_are_rejected(prefixes):
    value = _config()
    value["servers"][0]["tools"][0]["error_text_prefixes"] = prefixes

    with pytest.raises(ValidationError):
        McpHostConfig.model_validate(value)


def test_packaged_example_uses_only_bocha_web_search():
    path = Path(__file__).parents[1] / "assets" / "mcp_servers.example.json"

    result = McpConfigLoader(path).load()

    assert result.exists is True
    assert result.issues == []
    assert result.config.enabled is False
    assert all(server.enabled is False for server in result.config.servers)
    search = result.config.servers[0]
    assert search.server_id == "bocha_search"
    assert search.reviewed_server_name == "Bocha Search"
    assert search.transport.env_passthrough == ["BOCHA_API_KEY"]
    assert [tool.remote_name for tool in search.tools] == ["bocha_web_search"]
