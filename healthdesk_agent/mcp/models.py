"""Validated contracts for MCP configuration, lifecycle and observations."""

from __future__ import annotations

import re
from datetime import datetime, timezone
from typing import Annotated, Any, Literal

from pydantic import Field, field_validator, model_validator

from ..schemas import StrictModel


_SERVER_ID_RE = re.compile(r"^[a-z][a-z0-9_-]{0,63}$")
_TOOL_NAME_RE = re.compile(r"^[a-z][a-z0-9_]{0,99}$")
_ENV_NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,127}$")
_HEADER_NAME_RE = re.compile(r"^[A-Za-z0-9!#$%&'*+.^_`|~-]{1,128}$")
_SHELL_META_RE = re.compile(r"[|;&<>\r\n]")


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


class StdioTransportConfig(StrictModel):
    type: Literal["stdio"]
    command: str = Field(min_length=1, max_length=512)
    args: list[str] = Field(default_factory=list, max_length=64)
    cwd: str | None = Field(default=None, max_length=1024)
    env_passthrough: list[str] = Field(default_factory=list, max_length=32)

    @field_validator("command")
    @classmethod
    def validate_command(cls, value: str) -> str:
        command = value.strip()
        if not command or _SHELL_META_RE.search(command):
            raise ValueError("stdio command must be a direct executable without shell syntax")
        return command

    @field_validator("args")
    @classmethod
    def validate_args(cls, values: list[str]) -> list[str]:
        normalized: list[str] = []
        for value in values:
            item = str(value)
            if len(item) > 2048 or "\x00" in item:
                raise ValueError("stdio argument is invalid or too long")
            normalized.append(item)
        return normalized

    @field_validator("env_passthrough")
    @classmethod
    def validate_env_names(cls, values: list[str]) -> list[str]:
        if len(set(values)) != len(values):
            raise ValueError("env_passthrough contains duplicate names")
        for value in values:
            if not _ENV_NAME_RE.fullmatch(value):
                raise ValueError(f"invalid environment variable name: {value}")
        return values


class StreamableHttpTransportConfig(StrictModel):
    type: Literal["streamable_http"]
    url: str = Field(min_length=8, max_length=2048)
    headers_from_env: dict[str, str] = Field(default_factory=dict, max_length=16)

    @field_validator("url")
    @classmethod
    def validate_url(cls, value: str) -> str:
        from urllib.parse import urlsplit

        candidate = value.strip()
        parsed = urlsplit(candidate)
        if parsed.scheme not in {"http", "https"} or not parsed.hostname:
            raise ValueError("streamable HTTP URL must use http or https")
        if parsed.username or parsed.password:
            raise ValueError("credentials must not be embedded in the MCP URL")
        if parsed.query or parsed.fragment:
            raise ValueError("MCP URL query strings and fragments are not allowed")
        return candidate

    @field_validator("headers_from_env")
    @classmethod
    def validate_headers(cls, values: dict[str, str]) -> dict[str, str]:
        for header, variable in values.items():
            if not _HEADER_NAME_RE.fullmatch(header):
                raise ValueError(f"invalid HTTP header name: {header}")
            if not _ENV_NAME_RE.fullmatch(variable):
                raise ValueError(f"invalid environment variable name: {variable}")
        return values


McpTransportConfig = Annotated[
    StdioTransportConfig | StreamableHttpTransportConfig,
    Field(discriminator="type"),
]


class McpToolBinding(StrictModel):
    remote_name: str = Field(min_length=1, max_length=100)
    local_name: str = Field(min_length=1, max_length=100)
    capability: Literal["web_search", "weather", "generic_read_only"]
    effect: Literal["read_only"] = "read_only"
    argument_map: dict[str, str] = Field(default_factory=dict, max_length=32)
    argument_value_maps: dict[str, dict[str, str]] = Field(
        default_factory=dict,
        max_length=32,
    )
    allowed_argument_keys: list[str] = Field(default_factory=list, max_length=32)
    error_text_prefixes: list[str] = Field(default_factory=list, max_length=16)
    output_profile: Literal["web_search_v1", "weather_v1", "generic_json_v1"]
    timeout_seconds: float | None = Field(default=None, ge=1.0, le=30.0)
    reviewed_server_version: str = Field(min_length=1, max_length=64)

    @field_validator("local_name")
    @classmethod
    def validate_local_name(cls, value: str) -> str:
        if not _TOOL_NAME_RE.fullmatch(value):
            raise ValueError("local tool name must use lowercase letters, digits and underscores")
        return value

    @field_validator("remote_name")
    @classmethod
    def validate_remote_name(cls, value: str) -> str:
        candidate = value.strip()
        if not candidate or any(character in candidate for character in "\r\n\x00"):
            raise ValueError("remote tool name is invalid")
        return candidate

    @field_validator("argument_map")
    @classmethod
    def validate_argument_map(cls, values: dict[str, str]) -> dict[str, str]:
        for local_name, remote_name in values.items():
            if not _TOOL_NAME_RE.fullmatch(local_name):
                raise ValueError(f"invalid local argument name: {local_name}")
            if not _TOOL_NAME_RE.fullmatch(remote_name):
                raise ValueError(f"invalid remote argument name: {remote_name}")
        return values

    @field_validator("argument_value_maps")
    @classmethod
    def validate_argument_value_maps(
        cls,
        values: dict[str, dict[str, str]],
    ) -> dict[str, dict[str, str]]:
        normalized: dict[str, dict[str, str]] = {}
        total_values = 0
        for argument_name, value_map in values.items():
            if not _TOOL_NAME_RE.fullmatch(argument_name):
                raise ValueError(f"invalid local argument name: {argument_name}")
            if not value_map or len(value_map) > 32:
                raise ValueError("argument value maps must contain 1 to 32 entries")
            mapped_values: dict[str, str] = {}
            for source_value, target_value in value_map.items():
                source = str(source_value).strip()
                target = str(target_value).strip()
                if (
                    not source
                    or not target
                    or len(source) > 64
                    or len(target) > 64
                    or any(character in source + target for character in "\r\n\x00")
                ):
                    raise ValueError("argument value map contains an invalid value")
                if source in mapped_values:
                    raise ValueError("argument value map contains duplicate source values")
                mapped_values[source] = target
            total_values += len(mapped_values)
            normalized[argument_name] = mapped_values
        if total_values > 128:
            raise ValueError("argument value maps contain too many entries")
        return normalized

    @field_validator("allowed_argument_keys")
    @classmethod
    def validate_allowed_keys(cls, values: list[str]) -> list[str]:
        if len(set(values)) != len(values):
            raise ValueError("allowed_argument_keys contains duplicate values")
        for value in values:
            if not _TOOL_NAME_RE.fullmatch(value):
                raise ValueError(f"invalid allowed argument key: {value}")
        return values

    @field_validator("error_text_prefixes")
    @classmethod
    def validate_error_text_prefixes(cls, values: list[str]) -> list[str]:
        normalized: list[str] = []
        seen: set[str] = set()
        for value in values:
            prefix = str(value).strip()
            folded = prefix.casefold()
            if (
                len(prefix) < 3
                or len(prefix) > 200
                or any(character in prefix for character in "\r\n\x00")
            ):
                raise ValueError("error text prefix is invalid")
            if folded in seen:
                raise ValueError("error_text_prefixes contains duplicate values")
            seen.add(folded)
            normalized.append(prefix)
        return normalized

    @model_validator(mode="after")
    def validate_capability_profile(self) -> "McpToolBinding":
        expected = {
            "web_search": "web_search_v1",
            "weather": "weather_v1",
        }
        if self.capability in expected and self.output_profile != expected[self.capability]:
            raise ValueError(
                f"{self.capability} requires output_profile={expected[self.capability]}"
            )
        return self


class ExternalWebSearchArguments(StrictModel):
    query: str = Field(min_length=2, max_length=400)
    max_results: int = Field(default=5, ge=1, le=10)
    language: str = Field(default="zh", min_length=2, max_length=16)
    freshness: Literal["day", "week", "month", "year"] | None = None


class ExternalWeatherArguments(StrictModel):
    location: str = Field(min_length=1, max_length=120)
    days: int = Field(default=1, ge=1, le=7)
    units: Literal["metric", "imperial"] = "metric"


class McpServerConfig(StrictModel):
    server_id: str = Field(min_length=1, max_length=64)
    display_name: str = Field(min_length=1, max_length=100)
    enabled: bool = False
    reviewed_server_name: str | None = Field(
        default=None,
        min_length=1,
        max_length=100,
    )
    transport: McpTransportConfig
    tools: list[McpToolBinding] = Field(default_factory=list, max_length=32)

    @field_validator("server_id")
    @classmethod
    def validate_server_id(cls, value: str) -> str:
        if not _SERVER_ID_RE.fullmatch(value):
            raise ValueError("server_id must use lowercase letters, digits, hyphens or underscores")
        return value

    @field_validator("reviewed_server_name")
    @classmethod
    def validate_reviewed_server_name(cls, value: str | None) -> str | None:
        if value is None:
            return None
        candidate = value.strip()
        if not candidate or any(character in candidate for character in "\r\n\x00"):
            raise ValueError("reviewed_server_name is invalid")
        return candidate

    @model_validator(mode="after")
    def validate_tool_uniqueness(self) -> "McpServerConfig":
        remote_names = [item.remote_name for item in self.tools]
        local_names = [item.local_name for item in self.tools]
        if len(remote_names) != len(set(remote_names)):
            raise ValueError(f"server {self.server_id} contains duplicate remote tool bindings")
        if len(local_names) != len(set(local_names)):
            raise ValueError(f"server {self.server_id} contains duplicate local tool names")
        return self


class McpHostConfig(StrictModel):
    version: Literal[1] = 1
    enabled: bool = False
    connect_timeout_seconds: float = Field(default=5.0, ge=1.0, le=30.0)
    default_call_timeout_seconds: float = Field(default=15.0, ge=1.0, le=30.0)
    max_result_chars: int = Field(default=12_000, ge=1_000, le=30_000)
    reconnect_min_seconds: float = Field(default=5.0, ge=1.0, le=60.0)
    reconnect_max_seconds: float = Field(default=60.0, ge=1.0, le=300.0)
    servers: list[McpServerConfig] = Field(default_factory=list, max_length=8)

    @model_validator(mode="after")
    def validate_host(self) -> "McpHostConfig":
        if self.reconnect_max_seconds < self.reconnect_min_seconds:
            raise ValueError("reconnect_max_seconds must be >= reconnect_min_seconds")
        server_ids = [item.server_id for item in self.servers]
        local_names = [tool.local_name for server in self.servers for tool in server.tools]
        if len(server_ids) != len(set(server_ids)):
            raise ValueError("MCP server IDs must be globally unique")
        if len(local_names) != len(set(local_names)):
            raise ValueError("MCP local tool names must be globally unique")
        return self


class McpConfigIssue(StrictModel):
    severity: Literal["warning", "error"]
    code: str = Field(min_length=1, max_length=100)
    message: str = Field(min_length=1, max_length=500)
    server_id: str | None = Field(default=None, max_length=64)


class McpConfigLoadResult(StrictModel):
    path: str = Field(min_length=1, max_length=2048)
    exists: bool = False
    config: McpHostConfig = Field(default_factory=McpHostConfig)
    issues: list[McpConfigIssue] = Field(default_factory=list, max_length=100)

    @property
    def usable(self) -> bool:
        return self.config.enabled and not any(item.severity == "error" for item in self.issues)


class McpDiscoveredTool(StrictModel):
    name: str = Field(min_length=1, max_length=100)
    description: str = Field(default="", max_length=2000)
    input_schema: dict[str, Any] = Field(default_factory=dict)
    output_schema: dict[str, Any] | None = None
    annotations: dict[str, Any] = Field(default_factory=dict)


class McpRawResult(StrictModel):
    server_id: str = Field(min_length=1, max_length=64)
    server_name: str = Field(min_length=1, max_length=100)
    server_version: str | None = Field(default=None, max_length=64)
    remote_tool_name: str = Field(min_length=1, max_length=100)
    structured_content: Any = None
    content: list[Any] = Field(default_factory=list, max_length=200)
    is_error: bool = False


class NormalizedExternalResult(StrictModel):
    kind: Literal["web_search", "weather", "generic"]
    data: dict[str, Any] = Field(default_factory=dict)
    sources: list[str] = Field(default_factory=list, max_length=20)
    retrieved_at: datetime = Field(default_factory=utc_now)
    limitations: list[str] = Field(default_factory=list, max_length=20)


class ExternalCallDecision(StrictModel):
    allowed: bool
    arguments: dict[str, Any] = Field(default_factory=dict)
    reason: str | None = Field(default=None, max_length=100)
    audit_tags: list[str] = Field(default_factory=list, max_length=20)


class McpServiceStatus(StrictModel):
    server_id: str = Field(min_length=1, max_length=64)
    display_name: str = Field(min_length=1, max_length=100)
    transport: Literal["stdio", "streamable_http"]
    status: Literal["disabled", "connecting", "ready", "degraded", "stopped"]
    configured_tools: list[str] = Field(default_factory=list, max_length=32)
    registered_tools: list[str] = Field(default_factory=list, max_length=32)
    server_name: str | None = Field(default=None, max_length=100)
    server_version: str | None = Field(default=None, max_length=64)
    last_error_type: str | None = Field(default=None, max_length=100)
    last_error: str | None = Field(default=None, max_length=500)
    updated_at: datetime = Field(default_factory=utc_now)


class McpHostStatus(StrictModel):
    enabled: bool = False
    config_path: str = Field(default="", max_length=2048)
    config_exists: bool = False
    status: Literal["disabled", "connecting", "ready", "degraded", "stopped"] = "disabled"
    issues: list[McpConfigIssue] = Field(default_factory=list, max_length=100)
    services: list[McpServiceStatus] = Field(default_factory=list, max_length=8)
    updated_at: datetime = Field(default_factory=utc_now)
