"""Deterministic policy for the chat health-safety disclaimer."""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from typing import Any


HEALTH_DISCLAIMER = "仅用于办公健康趋势参考，不用于医疗诊断。"

HEALTH_TASK_TYPES = frozenset(
    {
        "health_snapshot",
        "wellness_forecast",
        "ppg_analysis",
        "environment_analysis",
        "posture_analysis",
        "knowledge_qa",
        "visual_qa",
    }
)

NON_HEALTH_TASK_TYPES = frozenset(
    {
        "weather",
        "external_information",
        "general_chat",
        "personal_context",
        "sensor_status",
        "reminder_policy",
    }
)

_HEALTH_SEMANTIC_TERMS = (
    "健康",
    "疾病",
    "患病",
    "心脏病",
    "高血压",
    "低血压",
    "糖尿病",
    "冠心病",
    "心律失常",
    "哮喘",
    "症状",
    "头晕",
    "胸闷",
    "心悸",
    "发烧",
    "发热",
    "咳嗽",
    "呼吸困难",
    "疼痛",
    "受伤",
    "损伤",
    "扭伤",
    "拉伤",
    "骨折",
    "生命体征",
    "心率",
    "心电",
    "ecg",
    "ppg",
    "血压",
    "血氧",
    "体温",
    "呼吸率",
    "hrv",
    "脉搏",
    "诊断",
    "确诊",
    "治疗",
    "用药",
    "吃药",
    "就医",
    "医院",
    "医生",
    "急诊",
)
_HEALTH_SEMANTIC_PATTERN = re.compile(
    "|".join(re.escape(term) for term in _HEALTH_SEMANTIC_TERMS),
    re.IGNORECASE,
)

_SUMMARY_OVERRIDE_TERMS = (
    "疾病",
    "患病",
    "心脏病",
    "高血压",
    "低血压",
    "糖尿病",
    "冠心病",
    "心律失常",
    "哮喘",
    "症状",
    "头晕",
    "胸闷",
    "心悸",
    "发烧",
    "发热",
    "咳嗽",
    "呼吸困难",
    "疼痛",
    "受伤",
    "损伤",
    "扭伤",
    "拉伤",
    "骨折",
    "诊断",
    "确诊",
    "治疗",
    "用药",
    "吃药",
    "就医",
    "医院",
    "医生",
    "急诊",
    "生命体征异常",
    "心率异常",
    "血压异常",
    "血氧异常",
    "体温异常",
    "ppg异常",
)
_SUMMARY_OVERRIDE_PATTERN = re.compile(
    "|".join(re.escape(term) for term in _SUMMARY_OVERRIDE_TERMS),
    re.IGNORECASE,
)
_DISCOMFORT_PATTERN = re.compile(r"不适(?!合)")


def should_show_health_disclaimer(
    task: str,
    *,
    task_type: str,
    summary: str = "",
    risk_tags: Sequence[str] = (),
) -> bool:
    """Return whether the current response needs the health disclaimer."""

    if _contains_health_semantics(task):
        return True

    normalized_type = str(task_type or "").strip().lower()
    if normalized_type in HEALTH_TASK_TYPES:
        return True
    if _contains_summary_override(summary):
        return True
    if normalized_type in NON_HEALTH_TASK_TYPES:
        return False
    return any(str(tag).strip() for tag in risk_tags)


def health_disclaimer_notice(task: str, result: Mapping[str, Any]) -> str:
    """Return the one supported notice, or an empty string when hidden."""

    raw_risk_tags = result.get("risk_tags") or ()
    risk_tags = (
        tuple(str(tag) for tag in raw_risk_tags)
        if isinstance(raw_risk_tags, Sequence)
        and not isinstance(raw_risk_tags, (str, bytes))
        else ()
    )
    show = should_show_health_disclaimer(
        task,
        task_type=str(result.get("task_type") or ""),
        summary=str(result.get("summary") or ""),
        risk_tags=risk_tags,
    )
    return HEALTH_DISCLAIMER if show else ""


def _contains_health_semantics(text: str) -> bool:
    normalized = str(text or "")
    return bool(
        _HEALTH_SEMANTIC_PATTERN.search(normalized)
        or _DISCOMFORT_PATTERN.search(normalized)
    )


def _contains_summary_override(text: str) -> bool:
    normalized = str(text or "")
    return bool(
        _SUMMARY_OVERRIDE_PATTERN.search(normalized)
        or _DISCOMFORT_PATTERN.search(normalized)
    )


__all__ = [
    "HEALTH_DISCLAIMER",
    "HEALTH_TASK_TYPES",
    "NON_HEALTH_TASK_TYPES",
    "health_disclaimer_notice",
    "should_show_health_disclaimer",
]
