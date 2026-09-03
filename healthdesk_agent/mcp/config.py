"""Local MCP configuration loading with secret-safe diagnostics."""

from __future__ import annotations

import json
import os
from pathlib import Path

from pydantic import ValidationError

from ..pet_environment import read_environment_variable
from .models import McpConfigIssue, McpConfigLoadResult, McpHostConfig


def default_mcp_config_path() -> Path:
    override = os.getenv("HDA_MCP_CONFIG", "").strip()
    if override:
        return Path(override).expanduser()
    local_app_data = os.getenv("LOCALAPPDATA", "").strip()
    if local_app_data:
        return Path(local_app_data) / "HealthDeskAgent" / "mcp_servers.json"
    return Path.home() / ".healthdesk_agent" / "mcp_servers.json"


class McpConfigLoader:
    def __init__(self, path: str | Path | None = None) -> None:
        self.path = Path(path).expanduser() if path is not None else default_mcp_config_path()

    def describe_path(self) -> str:
        return str(self.path.resolve())

    def load(self) -> McpConfigLoadResult:
        path = self.path.resolve()
        if not path.exists():
            return McpConfigLoadResult(path=str(path), exists=False)
        try:
            raw = json.loads(path.read_text(encoding="utf-8-sig"))
            config = McpHostConfig.model_validate(raw)
        except (OSError, json.JSONDecodeError, ValidationError, TypeError, ValueError) as exc:
            return McpConfigLoadResult(
                path=str(path),
                exists=True,
                issues=[
                    McpConfigIssue(
                        severity="error",
                        code="invalid_mcp_config",
                        message=self._safe_error(exc),
                    )
                ],
            )
        issues = self.validate_environment(config)
        return McpConfigLoadResult(
            path=str(path),
            exists=True,
            config=config,
            issues=issues,
        )

    @staticmethod
    def validate_environment(config: McpHostConfig) -> list[McpConfigIssue]:
        issues: list[McpConfigIssue] = []
        for server in config.servers:
            if not server.enabled:
                continue
            transport = server.transport
            names = (
                transport.env_passthrough
                if transport.type == "stdio"
                else list(transport.headers_from_env.values())
            )
            for name in names:
                if not read_environment_variable(name):
                    issues.append(
                        McpConfigIssue(
                            severity="warning",
                            code="missing_environment_variable",
                            message=f"Required environment variable is not configured: {name}",
                            server_id=server.server_id,
                        )
                    )
        return issues

    @staticmethod
    def _safe_error(exc: Exception) -> str:
        if isinstance(exc, ValidationError):
            details = []
            for item in exc.errors(include_input=False, include_url=False):
                location = ".".join(str(value) for value in item.get("loc") or ())
                error_type = str(item.get("type") or "validation_error")
                details.append(f"{location or 'config'}: {error_type}")
            return "; ".join(details)[:500] or "invalid_mcp_config"
        message = " ".join(str(exc).split())
        return message[:500] or type(exc).__name__
