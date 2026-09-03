"""Validate HealthDesk MCP configuration without printing secret values."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from healthdesk_agent.mcp.bridge import McpToolBridge
from healthdesk_agent.mcp.client import McpHost
from healthdesk_agent.mcp.config import McpConfigLoader
from healthdesk_agent.tools import ToolRegistry


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--config")
    parser.add_argument("--connect", action="store_true")
    parser.add_argument("--wait", type=float, default=10.0)
    args = parser.parse_args()

    loaded = McpConfigLoader(args.config).load()
    host = McpHost(loaded)
    bridge = McpToolBridge(host, ToolRegistry())
    try:
        if args.connect:
            host.start()
            host.wait_until_settled(args.wait)
        print(json.dumps(host.status().model_dump(mode="json"), ensure_ascii=False, indent=2))
    finally:
        bridge.dispose_all()
        host.close()
    return 0 if not any(item.severity == "error" for item in loaded.issues) else 1


if __name__ == "__main__":
    raise SystemExit(main())
