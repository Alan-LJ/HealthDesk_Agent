"""Stable, redacted failure categories for external MCP calls."""

from __future__ import annotations

import re

from ..schemas import ExternalFailureKind


class ExternalToolError(RuntimeError):
    def __init__(self, kind: ExternalFailureKind) -> None:
        self.kind = kind
        super().__init__(f"external_tool_failed:{kind}")


class ExternalToolTimeoutError(TimeoutError):
    kind: ExternalFailureKind = "timeout"

    def __init__(self) -> None:
        super().__init__("MCP tool call timed out")


def classify_external_error(
    value: object,
    *,
    default: ExternalFailureKind = "provider_error",
) -> ExternalFailureKind:
    text = " ".join(str(value or "").casefold().split())
    if any(
        cue in text
        for cue in (
            "quota",
            "balance",
            "insufficient credit",
            "insufficient funds",
            "package exhausted",
            "额度",
            "余额",
            "套餐不足",
        )
    ) or re.search(r"\b403\b", text):
        return "quota_exhausted"
    if any(cue in text for cue in ("rate limit", "too many requests", "频率")) or re.search(
        r"\b429\b", text
    ):
        return "rate_limited"
    if any(cue in text for cue in ("timed out", "timeout", "超时")):
        return "timeout"
    if any(
        cue in text
        for cue in (
            "api key missing",
            "missing api key",
            "not configured",
            "unauthorized",
            "authentication",
            "invalid api key",
        )
    ) or re.search(r"\b401\b", text):
        return "not_configured"
    if any(
        cue in text
        for cue in ("not connected", "not running", "connection closed", "disconnected")
    ):
        return "not_connected"
    return default
