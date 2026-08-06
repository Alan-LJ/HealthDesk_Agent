"""Uvicorn entry point for the local HealthDesk Agent service."""

from __future__ import annotations

import os

import uvicorn


def main() -> None:
    uvicorn.run(
        "healthdesk_agent.api:create_app",
        factory=True,
        host=os.getenv("HDA_HOST", "127.0.0.1"),
        port=int(os.getenv("HDA_PORT", "8000")),
        reload=False,
    )


if __name__ == "__main__":
    main()
