"""Small read-only MCP server used by transport integration tests."""

from __future__ import annotations

import argparse
import asyncio

from mcp.server.fastmcp import FastMCP
from mcp.types import ToolAnnotations


def create_server(host: str, port: int) -> FastMCP:
    server = FastMCP(
        "healthdesk-test",
        host=host,
        port=port,
        streamable_http_path="/mcp",
        stateless_http=True,
        json_response=True,
        log_level="ERROR",
    )
    server._mcp_server.version = "1.0.0"

    @server.tool(
        annotations=ToolAnnotations(
            readOnlyHint=True,
            destructiveHint=False,
            idempotentHint=True,
            openWorldHint=False,
        )
    )
    def echo_public(query: str, count: int = 1) -> dict[str, object]:
        """Return bounded public test data."""

        return {
            "query": query,
            "count": count,
            "results": [
                {
                    "title": "Test result",
                    "description": query,
                    "url": "https://example.com/test",
                }
            ],
        }

    @server.tool(
        annotations=ToolAnnotations(
            readOnlyHint=True,
            destructiveHint=False,
            idempotentHint=True,
            openWorldHint=True,
        )
    )
    def provider_error(query: str, count: int = 1) -> str:
        """Return a provider-style text error for fallback tests."""

        del query, count
        return "Error: upstream failure log_id=must-not-leak"

    @server.tool(
        annotations=ToolAnnotations(
            readOnlyHint=True,
            destructiveHint=False,
            idempotentHint=True,
            openWorldHint=False,
        )
    )
    async def wait_tool(delay_seconds: float) -> dict[str, float]:
        """Wait so the client can verify real timeout cancellation."""

        await asyncio.sleep(delay_seconds)
        return {"waited": delay_seconds}

    @server.tool(
        annotations=ToolAnnotations(
            readOnlyHint=True,
            destructiveHint=False,
            idempotentHint=True,
            openWorldHint=True,
        )
    )
    def weather_public(
        location: str,
        days: int = 1,
        units: str = "metric",
    ) -> dict[str, object]:
        """Return public outdoor weather test data."""

        return {
            "location": location,
            "condition": "晴",
            "temperature_c": 18,
            "humidity_percent": 42,
            "wind": "东北风 2 级",
            "days": days,
            "units": units,
            "source": "https://example.com/weather",
        }

    return server


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--transport", choices=("stdio", "http"), default="stdio")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8765)
    args = parser.parse_args()
    server = create_server(args.host, args.port)
    server.run(transport="stdio" if args.transport == "stdio" else "streamable-http")


if __name__ == "__main__":
    main()
