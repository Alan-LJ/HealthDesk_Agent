"""Long-lived MCP client sessions hosted on a dedicated asyncio loop."""

from __future__ import annotations

import asyncio
import os
import re
import threading
from concurrent.futures import TimeoutError as FutureTimeoutError
from contextlib import AsyncExitStack
from dataclasses import dataclass
from datetime import timedelta
from typing import Any, Callable

import httpx
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from mcp.client.streamable_http import streamable_http_client

from ..pet_environment import read_environment_variable
from .errors import ExternalToolError, ExternalToolTimeoutError, classify_external_error
from .models import (
    McpConfigLoadResult,
    McpDiscoveredTool,
    McpHostStatus,
    McpRawResult,
    McpServerConfig,
    McpServiceStatus,
    StdioTransportConfig,
    StreamableHttpTransportConfig,
    utc_now,
)


ConnectedCallback = Callable[
    [McpServerConfig, str, str | None, list[McpDiscoveredTool]], list[str]
]
DisconnectedCallback = Callable[[str], None]

_BASE_ENVIRONMENT = {
    "APPDATA",
    "HOME",
    "HOMEDRIVE",
    "HOMEPATH",
    "LOCALAPPDATA",
    "PATH",
    "PATHEXT",
    "SYSTEMDRIVE",
    "SYSTEMROOT",
    "TEMP",
    "TMP",
    "USERPROFILE",
    "WINDIR",
}
_SECRET_ASSIGNMENT_RE = re.compile(
    r"(?i)(api[_-]?key|authorization|bearer|token|secret|password)\s*[:=]\s*\S+"
)


@dataclass(slots=True)
class _LiveConnection:
    session: ClientSession
    server_name: str
    server_version: str | None


class McpHost:
    """Own MCP transports without moving existing LangGraph nodes to asyncio."""

    def __init__(self, load_result: McpConfigLoadResult) -> None:
        self.load_result = load_result
        self.config = load_result.config
        self._lock = threading.RLock()
        self._thread: threading.Thread | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._stop_event: asyncio.Event | None = None
        self._ready = threading.Event()
        self._settled = threading.Event()
        self._connections: dict[str, _LiveConnection] = {}
        self._reconnect_events: dict[str, asyncio.Event] = {}
        self._settled_ids: set[str] = set()
        self._on_connected: ConnectedCallback | None = None
        self._on_disconnected: DisconnectedCallback | None = None
        self._statuses: dict[str, McpServiceStatus] = {
            server.server_id: McpServiceStatus(
                server_id=server.server_id,
                display_name=server.display_name,
                transport=server.transport.type,
                status=("disabled" if not server.enabled else "stopped"),
                configured_tools=[item.local_name for item in server.tools],
            )
            for server in self.config.servers
        }

    def set_lifecycle_callbacks(
        self,
        *,
        on_connected: ConnectedCallback,
        on_disconnected: DisconnectedCallback,
    ) -> None:
        with self._lock:
            if self._thread is not None:
                raise RuntimeError("MCP lifecycle callbacks must be set before start")
            self._on_connected = on_connected
            self._on_disconnected = on_disconnected

    def start(self) -> None:
        with self._lock:
            if self._thread is not None:
                return
            if not self.load_result.usable:
                self._settled.set()
                return
            enabled_servers = [item for item in self.config.servers if item.enabled]
            if not enabled_servers:
                self._settled.set()
                return
            for server in enabled_servers:
                self._set_status(server.server_id, status="connecting")
            self._thread = threading.Thread(
                target=self._thread_main,
                name="healthdesk-mcp-host",
                daemon=True,
            )
            self._thread.start()

    def wait_until_settled(self, timeout: float = 10.0) -> bool:
        return self._settled.wait(max(0.0, timeout))

    def call_tool(
        self,
        server_id: str,
        remote_name: str,
        arguments: dict[str, Any],
        timeout_seconds: float,
    ) -> McpRawResult:
        with self._lock:
            loop = self._loop
            thread = self._thread
        if loop is None or thread is None or not thread.is_alive():
            raise ExternalToolError("not_connected")
        future = asyncio.run_coroutine_threadsafe(
            self._call_tool_async(server_id, remote_name, arguments, timeout_seconds),
            loop,
        )
        try:
            return future.result(timeout=max(1.0, timeout_seconds + 1.0))
        except FutureTimeoutError as exc:
            future.cancel()
            raise ExternalToolTimeoutError() from exc
        except ExternalToolError:
            raise
        except Exception as exc:
            raise ExternalToolError(classify_external_error(exc)) from exc

    def status(self) -> McpHostStatus:
        with self._lock:
            services = [item.model_copy(deep=True) for item in self._statuses.values()]
            thread = self._thread
        if not self.load_result.usable:
            overall = "disabled"
        elif thread is None or not thread.is_alive():
            overall = "stopped"
        elif any(item.status == "ready" for item in services):
            overall = (
                "ready"
                if all(item.status in {"ready", "disabled"} for item in services)
                else "degraded"
            )
        elif any(item.status == "connecting" for item in services):
            overall = "connecting"
        else:
            overall = "degraded"
        return McpHostStatus(
            enabled=self.config.enabled,
            config_path=self.load_result.path,
            config_exists=self.load_result.exists,
            status=overall,
            issues=self.load_result.issues,
            services=services,
            updated_at=utc_now(),
        )

    def close(self) -> None:
        with self._lock:
            loop = self._loop
            thread = self._thread
        if loop is not None and thread is not None and thread.is_alive():
            try:
                asyncio.run_coroutine_threadsafe(self._request_stop(), loop).result(
                    timeout=5.0
                )
            except Exception:
                pass
            thread.join(timeout=10.0)
        callback = self._on_disconnected
        for server in self.config.servers:
            if callback is not None:
                callback(server.server_id)
            self._set_status(
                server.server_id,
                status=("disabled" if not server.enabled else "stopped"),
                registered_tools=[],
            )
        with self._lock:
            self._thread = None
            self._loop = None
            self._connections.clear()
        self._settled.set()

    def _thread_main(self) -> None:
        try:
            asyncio.run(self._run())
        finally:
            with self._lock:
                self._loop = None
                self._connections.clear()
            self._ready.set()

    async def _run(self) -> None:
        loop = asyncio.get_running_loop()
        stop_event = asyncio.Event()
        with self._lock:
            self._loop = loop
            self._stop_event = stop_event
            enabled = [item for item in self.config.servers if item.enabled]
            self._reconnect_events = {
                item.server_id: asyncio.Event() for item in enabled
            }
        self._ready.set()
        tasks = [asyncio.create_task(self._supervise(server)) for server in enabled]
        try:
            await asyncio.gather(*tasks, return_exceptions=True)
        finally:
            for task in tasks:
                if not task.done():
                    task.cancel()
            if tasks:
                await asyncio.gather(*tasks, return_exceptions=True)

    async def _request_stop(self) -> None:
        if self._stop_event is not None:
            self._stop_event.set()

    async def _supervise(self, server: McpServerConfig) -> None:
        delay = self.config.reconnect_min_seconds
        while self._stop_event is not None and not self._stop_event.is_set():
            self._set_status(server.server_id, status="connecting")
            try:
                await self._connection_lifetime(server)
                delay = self.config.reconnect_min_seconds
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                self._set_status(
                    server.server_id,
                    status="degraded",
                    registered_tools=[],
                    last_error_type=type(exc).__name__,
                    last_error=self._safe_error(exc, server),
                )
            finally:
                with self._lock:
                    self._connections.pop(server.server_id, None)
                callback = self._on_disconnected
                if callback is not None:
                    callback(server.server_id)
                self._mark_settled(server.server_id)
            if self._stop_event is None or self._stop_event.is_set():
                break
            try:
                await asyncio.wait_for(self._stop_event.wait(), timeout=delay)
            except TimeoutError:
                pass
            delay = min(delay * 2.0, self.config.reconnect_max_seconds)

    async def _connection_lifetime(self, server: McpServerConfig) -> None:
        reconnect = self._reconnect_events[server.server_id]
        reconnect.clear()
        async with AsyncExitStack() as stack:
            read_stream: Any
            write_stream: Any
            if isinstance(server.transport, StdioTransportConfig):
                parameters = StdioServerParameters(
                    command=server.transport.command,
                    args=list(server.transport.args),
                    cwd=server.transport.cwd,
                    env=self._stdio_environment(server.transport),
                    encoding="utf-8",
                    encoding_error_handler="replace",
                )
                streams = await asyncio.wait_for(
                    stack.enter_async_context(stdio_client(parameters)),
                    timeout=self.config.connect_timeout_seconds,
                )
                read_stream, write_stream = streams
            elif isinstance(server.transport, StreamableHttpTransportConfig):
                http_client = await stack.enter_async_context(
                    httpx.AsyncClient(
                        headers=self._http_headers(server.transport),
                        timeout=self.config.default_call_timeout_seconds,
                    )
                )
                streams = await asyncio.wait_for(
                    stack.enter_async_context(
                        streamable_http_client(
                            server.transport.url,
                            http_client=http_client,
                        )
                    ),
                    timeout=self.config.connect_timeout_seconds,
                )
                read_stream, write_stream, _ = streams
            else:  # pragma: no cover - Pydantic prevents unknown transports.
                raise ValueError("Unsupported MCP transport")

            session = await stack.enter_async_context(
                ClientSession(
                    read_stream,
                    write_stream,
                    read_timeout_seconds=timedelta(
                        seconds=self.config.default_call_timeout_seconds
                    ),
                )
            )
            initialized = await asyncio.wait_for(
                session.initialize(),
                timeout=self.config.connect_timeout_seconds,
            )
            tools = await self._list_tools(session)
            server_name = " ".join(str(initialized.serverInfo.name).split())[:100]
            if not server_name:
                server_name = "unknown"
            raw_server_version = initialized.serverInfo.version
            server_version = (
                " ".join(str(raw_server_version).split())[:64]
                if raw_server_version is not None
                else None
            )
            connection = _LiveConnection(
                session=session,
                server_name=server_name,
                server_version=server_version,
            )
            with self._lock:
                self._connections[server.server_id] = connection
            self._set_status(
                server.server_id,
                server_name=server_name,
                server_version=server_version,
            )
            registered = (
                self._on_connected(server, server_name, server_version, tools)
                if self._on_connected is not None
                else []
            )
            self._set_status(
                server.server_id,
                status="ready",
                registered_tools=registered,
                server_name=server_name,
                server_version=server_version,
                last_error_type=None,
                last_error=None,
            )
            self._mark_settled(server.server_id)
            while self._stop_event is not None and not self._stop_event.is_set():
                stop_task = asyncio.create_task(self._stop_event.wait())
                reconnect_task = asyncio.create_task(reconnect.wait())
                done, pending = await asyncio.wait(
                    {stop_task, reconnect_task},
                    timeout=20.0,
                    return_when=asyncio.FIRST_COMPLETED,
                )
                for task in pending:
                    task.cancel()
                if pending:
                    await asyncio.gather(*pending, return_exceptions=True)
                if done:
                    return
                await self._list_tools(session, limit=1)

    async def _list_tools(
        self,
        session: ClientSession,
        *,
        limit: int = 100,
    ) -> list[McpDiscoveredTool]:
        discovered: list[McpDiscoveredTool] = []
        cursor: str | None = None
        while len(discovered) < limit:
            page = await asyncio.wait_for(
                session.list_tools(cursor=cursor),
                timeout=self.config.connect_timeout_seconds,
            )
            for tool in page.tools:
                discovered.append(
                    McpDiscoveredTool(
                        name=tool.name,
                        description=tool.description or "",
                        input_schema=tool.inputSchema or {},
                        output_schema=tool.outputSchema,
                        annotations=(
                            tool.annotations.model_dump(mode="json", exclude_none=True)
                            if tool.annotations is not None
                            else {}
                        ),
                    )
                )
                if len(discovered) >= limit:
                    break
            cursor = page.nextCursor
            if not cursor:
                break
        return discovered

    async def _call_tool_async(
        self,
        server_id: str,
        remote_name: str,
        arguments: dict[str, Any],
        timeout_seconds: float,
    ) -> McpRawResult:
        with self._lock:
            connection = self._connections.get(server_id)
        if connection is None:
            raise ExternalToolError("not_connected")
        try:
            result = await asyncio.wait_for(
                connection.session.call_tool(
                    remote_name,
                    arguments=arguments,
                    read_timeout_seconds=timedelta(seconds=timeout_seconds),
                ),
                timeout=timeout_seconds,
            )
        except Exception:
            reconnect = self._reconnect_events.get(server_id)
            if reconnect is not None:
                reconnect.set()
            raise
        return McpRawResult(
            server_id=server_id,
            server_name=connection.server_name,
            server_version=connection.server_version,
            remote_tool_name=remote_name,
            structured_content=result.structuredContent,
            content=[
                item.model_dump(mode="json", by_alias=True, exclude_none=True)
                for item in result.content
            ],
            is_error=bool(result.isError),
        )

    @staticmethod
    def _stdio_environment(transport: StdioTransportConfig) -> dict[str, str]:
        allowed = {item.upper() for item in _BASE_ENVIRONMENT}
        environment = {
            key: value for key, value in os.environ.items() if key.upper() in allowed
        }
        for name in transport.env_passthrough:
            value = read_environment_variable(name)
            if value:
                environment[name] = value
        return environment

    @staticmethod
    def _http_headers(transport: StreamableHttpTransportConfig) -> dict[str, str]:
        headers: dict[str, str] = {}
        for header, variable in transport.headers_from_env.items():
            value = read_environment_variable(variable)
            if value:
                headers[header] = value
        return headers

    def _set_status(self, server_id: str, **changes: Any) -> None:
        with self._lock:
            current = self._statuses.get(server_id)
            if current is None:
                return
            self._statuses[server_id] = current.model_copy(
                update={**changes, "updated_at": utc_now()}
            )

    def _mark_settled(self, server_id: str) -> None:
        with self._lock:
            self._settled_ids.add(server_id)
            enabled_ids = {
                item.server_id for item in self.config.servers if item.enabled
            }
            if enabled_ids.issubset(self._settled_ids):
                self._settled.set()

    @staticmethod
    def _safe_error(exc: Exception, server: McpServerConfig) -> str:
        message = str(exc).replace("\r", " ").replace("\n", " ")
        for variable in (
            list(getattr(server.transport, "env_passthrough", []))
            + list(getattr(server.transport, "headers_from_env", {}).values())
        ):
            value = os.getenv(variable)
            if value:
                message = message.replace(value, "[redacted]")
        message = _SECRET_ASSIGNMENT_RE.sub(r"\1=[redacted]", message)
        return message[:500] or type(exc).__name__
