"""Bridge approved MCP tools into HealthDesk's existing tool registry."""

from __future__ import annotations

import threading
from typing import Any, Callable

from jsonschema.validators import validator_for

from ..schemas import StrictModel
from ..tools import NoToolArguments, ToolDefinition, ToolRegistry
from .client import McpHost
from .errors import ExternalToolError, classify_external_error
from .models import (
    ExternalWeatherArguments,
    ExternalWebSearchArguments,
    McpDiscoveredTool,
    McpServerConfig,
    McpToolBinding,
)
from .normalization import McpResultNormalizer


class McpToolBridge:
    """Register only the intersection of configuration and server discovery."""

    def __init__(
        self,
        host: McpHost,
        registry: ToolRegistry,
        *,
        normalizer: McpResultNormalizer | None = None,
    ) -> None:
        self.host = host
        self.registry = registry
        self.normalizer = normalizer or McpResultNormalizer(
            host.config.max_result_chars
        )
        self._lock = threading.RLock()
        self._disposers: dict[str, list[Callable[[], None]]] = {}
        host.set_lifecycle_callbacks(
            on_connected=self.reconcile_server,
            on_disconnected=self.dispose_server,
        )

    def reconcile_server(
        self,
        server: McpServerConfig,
        server_name: str,
        server_version: str | None,
        discovered: list[McpDiscoveredTool],
    ) -> list[str]:
        self.dispose_server(server.server_id)
        if (
            server.reviewed_server_name is not None
            and server_name != server.reviewed_server_name
        ):
            raise RuntimeError("MCP server identity does not match the reviewed service")
        remote_tools = {item.name: item for item in discovered}
        definitions: list[ToolDefinition] = []
        version_mismatch = False
        contract_mismatch = False
        for binding in server.tools:
            remote = remote_tools.get(binding.remote_name)
            if remote is None:
                continue
            if server_version != binding.reviewed_server_version:
                version_mismatch = True
                continue
            if not self._remote_is_read_only(remote):
                continue
            if not self._remote_schema_supports_binding(binding, remote.input_schema):
                contract_mismatch = True
                continue
            definitions.append(
                self._build_definition(
                    server,
                    server_name,
                    server_version,
                    binding,
                    remote,
                )
            )
        if version_mismatch and not definitions:
            raise RuntimeError("MCP server version does not match the reviewed version")
        if contract_mismatch and not definitions:
            raise RuntimeError("MCP tool contract does not match the reviewed binding")

        disposers: list[Callable[[], None]] = []
        try:
            for definition in definitions:
                disposers.append(self.registry.register(definition))
        except Exception:
            for dispose in reversed(disposers):
                dispose()
            raise
        with self._lock:
            self._disposers[server.server_id] = disposers
        return [item.name for item in definitions]

    def dispose_server(self, server_id: str) -> None:
        with self._lock:
            disposers = self._disposers.pop(server_id, [])
        for dispose in reversed(disposers):
            dispose()

    def dispose_all(self) -> None:
        with self._lock:
            server_ids = list(self._disposers)
        for server_id in server_ids:
            self.dispose_server(server_id)

    def _build_definition(
        self,
        server: McpServerConfig,
        server_name: str,
        server_version: str | None,
        binding: McpToolBinding,
        remote: McpDiscoveredTool,
    ) -> ToolDefinition:
        arguments_model: type[StrictModel]
        arguments_schema: dict[str, Any]
        argument_validator: Callable[[dict[str, Any]], dict[str, Any]] | None = None
        if binding.capability == "web_search":
            arguments_model = ExternalWebSearchArguments
            arguments_schema = arguments_model.model_json_schema()
        elif binding.capability == "weather":
            arguments_model = ExternalWeatherArguments
            arguments_schema = arguments_model.model_json_schema()
        else:
            arguments_model = NoToolArguments
            arguments_schema = self._generic_local_schema(
                remote.input_schema,
                binding.allowed_argument_keys,
            )
            argument_validator = self._json_schema_validator(arguments_schema)

        remote_validator = self._json_schema_validator(remote.input_schema or {})
        timeout_seconds = (
            binding.timeout_seconds or self.host.config.default_call_timeout_seconds
        )

        def handler(**arguments: Any) -> dict[str, Any]:
            remote_arguments = self._map_arguments(
                arguments,
                binding,
                remote.input_schema,
            )
            remote_validator(remote_arguments)
            raw = self.host.call_tool(
                server.server_id,
                binding.remote_name,
                remote_arguments,
                timeout_seconds,
            )
            declared_error = self._declared_text_error(
                raw.content, binding.error_text_prefixes
            )
            if raw.is_error or declared_error:
                raise ExternalToolError(
                    classify_external_error(declared_error or raw.content)
                )
            return self.normalizer.normalize(raw, binding).model_dump(mode="json")

        description = remote.description.strip() or (
            "读取经本机配置批准的外部公开信息。"
        )
        return ToolDefinition(
            name=binding.local_name,
            description=description[:1000],
            handler=handler,
            arguments_model=arguments_model,
            effect="read_only",
            timeout_seconds=timeout_seconds,
            privacy="external_public",
            planner_enabled=True,
            origin="mcp",
            capability=binding.capability,
            arguments_schema=arguments_schema,
            argument_validator=argument_validator,
            metadata={
                "server_id": server.server_id,
                "server_name": server_name,
                "remote_name": binding.remote_name,
                "server_version": server_version or "unknown",
            },
        )

    @staticmethod
    def _remote_schema_supports_binding(
        binding: McpToolBinding,
        remote_schema: dict[str, Any],
    ) -> bool:
        if not binding.allowed_argument_keys:
            return True
        properties = remote_schema.get("properties") or {}
        if not isinstance(properties, dict):
            return False
        required = set(remote_schema.get("required") or [])
        expected_types = {
            "web_search": {
                "query": "string",
                "max_results": "integer",
                "language": "string",
                "freshness": "string",
            },
            "weather": {
                "location": "string",
                "days": "integer",
                "units": "string",
            },
        }.get(binding.capability, {})
        for local_name in binding.allowed_argument_keys:
            remote_name = binding.argument_map.get(local_name, local_name)
            if remote_name not in properties:
                return False
            expected_type = expected_types.get(local_name)
            if expected_type and expected_type not in McpToolBridge._schema_types(
                properties[remote_name]
            ):
                return False
        if binding.capability == "web_search":
            query_name = binding.argument_map.get("query", "query")
            if "query" in binding.allowed_argument_keys and query_name not in required:
                return False
        return True

    @staticmethod
    def _schema_types(schema: Any) -> set[str]:
        if not isinstance(schema, dict):
            return set()
        declared = schema.get("type")
        if isinstance(declared, str):
            return {declared}
        if isinstance(declared, list):
            return {str(item) for item in declared}
        types: set[str] = set()
        for keyword in ("anyOf", "oneOf"):
            for option in schema.get(keyword) or []:
                types.update(McpToolBridge._schema_types(option))
        return types

    @staticmethod
    def _has_declared_text_error(
        content: list[Any],
        prefixes: list[str],
    ) -> bool:
        return bool(McpToolBridge._declared_text_error(content, prefixes))

    @staticmethod
    def _declared_text_error(
        content: list[Any],
        prefixes: list[str],
    ) -> str:
        if not prefixes:
            return ""
        folded_prefixes = tuple(prefix.casefold() for prefix in prefixes)
        for item in content[:200]:
            value = (
                item.model_dump(mode="json")
                if hasattr(item, "model_dump")
                else item
            )
            if (
                not isinstance(value, dict)
                or str(value.get("type") or "").lower() != "text"
            ):
                continue
            text = str(value.get("text") or "").lstrip()[:1000].casefold()
            if text.startswith(folded_prefixes):
                return text
        return ""

    @staticmethod
    def _remote_is_read_only(tool: McpDiscoveredTool) -> bool:
        annotations = tool.annotations
        if annotations.get("destructiveHint") is True:
            return False
        if annotations.get("readOnlyHint") is False:
            return False
        return True

    @staticmethod
    def _generic_local_schema(
        remote_schema: dict[str, Any],
        allowed_keys: list[str],
    ) -> dict[str, Any]:
        properties = dict(remote_schema.get("properties") or {})
        approved = set(allowed_keys)
        selected = {
            key: value for key, value in properties.items() if key in approved
        }
        required = [
            key
            for key in remote_schema.get("required") or []
            if key in selected
        ]
        return {
            "type": "object",
            "properties": selected,
            "required": required,
            "additionalProperties": False,
        }

    @staticmethod
    def _json_schema_validator(
        schema: dict[str, Any],
    ) -> Callable[[dict[str, Any]], dict[str, Any]]:
        effective_schema = schema or {"type": "object"}
        validator_class = validator_for(effective_schema)
        validator_class.check_schema(effective_schema)
        validator = validator_class(effective_schema)

        def validate(arguments: dict[str, Any]) -> dict[str, Any]:
            validator.validate(arguments)
            return dict(arguments)

        return validate

    @staticmethod
    def _map_arguments(
        arguments: dict[str, Any],
        binding: McpToolBinding,
        remote_schema: dict[str, Any],
    ) -> dict[str, Any]:
        properties = set((remote_schema.get("properties") or {}).keys())
        allowed = set(binding.allowed_argument_keys)
        remote_arguments: dict[str, Any] = {}
        for local_name, value in arguments.items():
            if allowed and local_name not in allowed:
                continue
            remote_name = binding.argument_map.get(local_name, local_name)
            if properties and remote_name not in properties:
                continue
            value_map = binding.argument_value_maps.get(local_name)
            if value_map is not None:
                value_key = str(value)
                if value_key not in value_map:
                    raise ValueError("MCP argument value is not approved")
                value = value_map[value_key]
            elif binding.capability == "web_search" and remote_name == "freshness":
                value = {
                    "day": "pd",
                    "week": "pw",
                    "month": "pm",
                    "year": "py",
                }.get(str(value), value)
            if (
                binding.capability == "web_search"
                and remote_name == "search_lang"
                and value == "zh"
            ):
                value = "zh-hans"
            remote_arguments[remote_name] = value
        return remote_arguments
