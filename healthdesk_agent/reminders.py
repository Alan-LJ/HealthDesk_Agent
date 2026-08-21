"""Stateful proactive-health reminder policies.

The posture camera publishes a compact score every few seconds.  This module
owns the Agent-level temporal rule so the acquisition process does not decide
when a user-facing health reminder is warranted.
"""

from __future__ import annotations

import threading
from dataclasses import dataclass
from datetime import datetime

from .schemas import AgentThresholds, FeatureEnvelope
from .user_profile import DEFAULT_PET_NAME, normalize_pet_name


@dataclass(frozen=True, slots=True)
class HealthReminderTrigger:
    reason: str
    sensor_kind: str
    sensor_id: str
    observed_at: datetime
    value: float
    threshold: float
    duration_sec: float
    required_duration_sec: float
    knowledge_query: str
    knowledge_domains: tuple[str, ...]

    def task(self) -> str:
        duration = max(1, round(self.required_duration_sec))
        return (
            f"坐姿评分已连续 {duration} 秒低于 {self.threshold:g} 分，"
            f"当前为 {self.value:g} 分。请先检索办公健康知识库，"
            "再生成一句简洁、温和、不作医疗诊断的桌宠坐姿提醒。"
            f"检索主题：{self.knowledge_query}。"
        )


@dataclass(slots=True)
class _PostureWindow:
    below_since: datetime | None = None
    last_observed_at: datetime | None = None
    samples: int = 0
    emitted: bool = False
    threshold: float | None = None

    def reset(self, observed_at: datetime | None = None) -> None:
        self.below_since = None
        self.last_observed_at = observed_at
        self.samples = 0
        self.emitted = False


class PostureReminderMonitor:
    """Detect one continuous low-score episode and emit exactly once.

    A missing/invalid pose breaks continuity.  A long gap also starts a new
    episode, preventing two sparse samples one minute apart from becoming a
    false "continuous" observation.
    """

    REASON = "posture_low_sustained"
    KNOWLEDGE_QUERY = "久坐行为 减少久坐 身体活动 办公坐姿调整 健康建议"
    KNOWLEDGE_DOMAINS = ("office_health",)

    def __init__(self) -> None:
        self._windows: dict[str, _PostureWindow] = {}
        self._lock = threading.RLock()

    @staticmethod
    def _valid_score(feature: FeatureEnvelope) -> float | None:
        payload = feature.payload
        score = payload.get("score")
        if (
            feature.sensor_kind != "posture"
            or feature.quality == "low"
            or feature.confidence < 0.4
            or not payload.get("calibrated")
            or not payload.get("person_detected")
            or payload.get("posture_state") in {"calibrating", "no_pose", "unknown"}
            or not isinstance(score, (int, float))
        ):
            return None
        return float(score)

    def observe(
        self,
        feature: FeatureEnvelope,
        thresholds: AgentThresholds,
    ) -> HealthReminderTrigger | None:
        if feature.sensor_kind != "posture":
            return None

        observed_at = feature.observed_at
        score = self._valid_score(feature)
        threshold = float(thresholds.posture_reminder_score)
        duration = float(thresholds.posture_reminder_duration_sec)
        max_gap = float(thresholds.posture_reminder_max_gap_sec)

        with self._lock:
            window = self._windows.setdefault(feature.sensor_id, _PostureWindow())
            if window.last_observed_at is not None and observed_at <= window.last_observed_at:
                return None
            if window.threshold is not None and window.threshold != threshold:
                window.reset()
            window.threshold = threshold

            if score is None:
                window.reset(observed_at)
                return None
            if score >= threshold:
                window.reset(observed_at)
                return None

            if (
                window.last_observed_at is None
                or (observed_at - window.last_observed_at).total_seconds() > max_gap
                or window.below_since is None
            ):
                window.below_since = observed_at
                window.samples = 1
                window.emitted = False
            else:
                window.samples += 1
            window.last_observed_at = observed_at

            elapsed = (observed_at - window.below_since).total_seconds()
            if window.emitted or window.samples < 2 or elapsed < duration:
                return None
            window.emitted = True
            return HealthReminderTrigger(
                reason=self.REASON,
                sensor_kind=feature.sensor_kind,
                sensor_id=feature.sensor_id,
                observed_at=observed_at,
                value=score,
                threshold=threshold,
                duration_sec=elapsed,
                required_duration_sec=duration,
                knowledge_query=self.KNOWLEDGE_QUERY,
                knowledge_domains=self.KNOWLEDGE_DOMAINS,
            )

    def reset(self, sensor_id: str | None = None) -> None:
        with self._lock:
            if sensor_id is None:
                self._windows.clear()
            else:
                self._windows.pop(sensor_id, None)


def compact_posture_message(
    candidate: str,
    trigger: HealthReminderTrigger,
    pet_name: str = DEFAULT_PET_NAME,
) -> str:
    """Keep proactive copy brief while preserving the required observation."""

    name = normalize_pet_name(pet_name)
    fallback = (
        f"{name}提醒：坐姿评分连续 1 分钟低于 80 分啦。"
        "先暂停片刻、活动一下，再舒服地坐好吧～"
    )
    value = " ".join(str(candidate or "").split()).strip()
    # Model-generated text is useful only when it is already compact and does
    # not lose the actual reason for this proactive interruption.
    if value and len(value) <= 72 and ("坐姿" in value or "评分" in value):
        return value
    if trigger.threshold != 80 or round(trigger.required_duration_sec) != 60:
        return (
            f"{name}提醒：坐姿评分已连续 {max(1, round(trigger.required_duration_sec))} 秒"
            f"低于 {trigger.threshold:g} 分。先暂停片刻、活动一下，再重新坐好吧～"
        )[:72]
    return fallback
