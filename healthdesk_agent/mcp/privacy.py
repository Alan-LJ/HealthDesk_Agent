"""Deterministic privacy gate for arguments leaving the local Agent."""

from __future__ import annotations

import re
from typing import Any

from ..intent import extract_weather_locations
from ..schemas import AgentInput, IntentBundle
from .models import ExternalCallDecision


_PRIVATE_KEYS = {
    "ambient",
    "api_key",
    "authorization",
    "camera_path",
    "channels",
    "conversation_history",
    "database_path",
    "frame",
    "frame_path",
    "health_snapshot",
    "image_path",
    "memory",
    "profile",
    "raw_bytes",
    "raw_payload_hex",
    "raw_ppg",
    "rmssd_ms",
    "rr_intervals",
    "sensor_data",
    "user_profile",
}
_HEALTH_TERMS = (
    "心率",
    "脂肪肝",
    "骨折",
    "伤病",
    "受伤",
    "病史",
    "诊断",
    "ppg",
    "rmssd",
    "rr间期",
    "坐姿评分",
    "screen_distance",
    "heart rate",
    "medical history",
)
_FIRST_PERSON_RE = re.compile(r"(?:我(?:的|有|患有|被诊断为|曾经)?|本人|我的)")
_MEASUREMENT_RE = re.compile(
    r"(?:心率|heart\s*rate|rmssd|rr|ppg|坐姿评分)\s*(?:为|是|[:：=])?\s*[-+]?\d+(?:\.\d+)?\s*(?:bpm|ms|分)?",
    re.IGNORECASE,
)
_PATH_RE = re.compile(r"(?:[A-Za-z]:\\|/home/|/Users/|\.db\b|\.sqlite\b)", re.I)


def _contains_sensitive(value: Any) -> bool:
    if isinstance(value, dict):
        for key, item in value.items():
            if str(key).lower() in _PRIVATE_KEYS or _contains_sensitive(item):
                return True
        return False
    if isinstance(value, list):
        return any(_contains_sensitive(item) for item in value)
    if not isinstance(value, str):
        return False
    lowered = value.lower()
    return bool(
        _PATH_RE.search(value)
        or _MEASUREMENT_RE.search(value)
        or (_FIRST_PERSON_RE.search(value) and any(term in lowered for term in _HEALTH_TERMS))
    )


class ExternalToolPrivacyGuard:
    """Allow only the minimum public arguments required by the current request."""

    def authorize(
        self,
        *,
        capability: str | None,
        arguments: dict[str, Any],
        agent_input: AgentInput,
        intent: IntentBundle,
    ) -> ExternalCallDecision:
        for key in arguments:
            if str(key).lower() in _PRIVATE_KEYS:
                return ExternalCallDecision(
                    allowed=False,
                    reason="external_private_argument_blocked",
                    audit_tags=["private_argument_key"],
                )
        if capability == "web_search":
            return self._authorize_search(arguments, agent_input, intent)
        if capability == "weather":
            return self._authorize_weather(arguments, agent_input, intent)
        if _contains_sensitive(arguments):
            return ExternalCallDecision(
                allowed=False,
                reason="external_sensitive_query_blocked",
                audit_tags=["generic_sensitive_argument"],
            )
        return ExternalCallDecision(allowed=True, arguments=dict(arguments))

    def _authorize_search(
        self,
        arguments: dict[str, Any],
        agent_input: AgentInput,
        intent: IntentBundle,
    ) -> ExternalCallDecision:
        query = str(agent_input.task or intent.raw_task or "").strip()
        query = re.sub(
            r"(?:请|麻烦)?(?:帮我)?(?:联网搜索|联网查|上网查|网上查|网页搜索|搜索网络|web search|search online)(?:一下)?",
            "",
            query,
            flags=re.I,
        ).strip(" ，,。；;：:")
        if not query:
            return ExternalCallDecision(
                allowed=False,
                reason="external_query_missing",
            )
        tags: list[str] = ["query_derived_from_current_request"]
        sanitized = dict(arguments)
        first_person_removed = _FIRST_PERSON_RE.sub("", query)
        if first_person_removed != query:
            tags.append("first_person_context_removed")
            query = first_person_removed
        if _contains_sensitive(query) or _MEASUREMENT_RE.search(query):
            query = _MEASUREMENT_RE.sub("", query)
            query = re.sub(r"\s+", " ", query).strip(" ，,。；;：:")
            tags.append("personal_health_query_generalized")
        if not query or _PATH_RE.search(query) or _MEASUREMENT_RE.search(query):
            return ExternalCallDecision(
                allowed=False,
                reason="external_sensitive_query_blocked",
                audit_tags=tags or ["query_not_safely_generalizable"],
            )
        sanitized["query"] = query[:400]
        return ExternalCallDecision(
            allowed=True,
            arguments=sanitized,
            audit_tags=tags,
        )

    def _authorize_weather(
        self,
        arguments: dict[str, Any],
        agent_input: AgentInput,
        intent: IntentBundle,
    ) -> ExternalCallDecision:
        location = str(arguments.get("location") or "").strip()
        if not location:
            return ExternalCallDecision(
                allowed=False,
                reason="external_weather_location_missing",
            )
        task = str(agent_input.task or intent.raw_task or "")
        explicit_locations = extract_weather_locations(task)
        if not explicit_locations:
            return ExternalCallDecision(
                allowed=False,
                reason="external_weather_location_missing_from_current_request",
            )
        compact_location = re.sub(r"\s+", "", location).lower()
        location_by_compact = {
            re.sub(r"\s+", "", explicit).lower(): explicit
            for explicit in explicit_locations
        }
        if compact_location not in location_by_compact:
            return ExternalCallDecision(
                allowed=False,
                reason="external_weather_location_not_in_current_request",
                audit_tags=["memory_location_not_allowed"],
            )
        sanitized = {
            key: value
            for key, value in arguments.items()
            if key in {"location", "days", "units"}
        }
        sanitized["location"] = location_by_compact[compact_location][:120]
        return ExternalCallDecision(allowed=True, arguments=sanitized)
