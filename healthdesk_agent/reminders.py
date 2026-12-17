"""Stateful proactive-health reminder policies.

The posture camera publishes a compact score every few seconds.  This module
owns the Agent-level temporal rule so the acquisition process does not decide
when a user-facing health reminder is warranted.
"""

from __future__ import annotations

import hashlib
import threading
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any

from .environment_policy import describe_environment_freshness
from .fusion import WellnessForecastService
from .repository import AgentRepository
from .schemas import (
    AgentThresholds,
    FeatureEnvelope,
    ReminderCandidate,
    ReminderPolicy,
    RiskForecast,
)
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

    def to_candidate(self, user_id: str = "local-user") -> ReminderCandidate:
        evidence = {
            "sensor_kind": self.sensor_kind,
            "sensor_id": self.sensor_id,
            "value": self.value,
            "threshold": self.threshold,
            "duration_sec": self.duration_sec,
            "required_duration_sec": self.required_duration_sec,
        }
        return make_candidate(
            kind="posture_low_sustained",
            reason=self.reason,
            user_id=user_id,
            observed_at=self.observed_at,
            source_id=self.sensor_id,
            evidence=evidence,
            knowledge_query=self.knowledge_query,
            knowledge_domains=list(self.knowledge_domains),
            priority=3,
        )


def make_candidate(
    *,
    kind: str,
    reason: str,
    user_id: str,
    observed_at: datetime,
    source_id: str,
    evidence: dict[str, Any],
    priority: int = 2,
    knowledge_query: str = "",
    knowledge_domains: list[str] | None = None,
    valid_for_sec: int = 1800,
) -> ReminderCandidate:
    normalized = observed_at.astimezone(timezone.utc)
    identity = "|".join((kind, reason, user_id, source_id, normalized.isoformat()))
    candidate_id = "rc_" + hashlib.sha256(identity.encode("utf-8")).hexdigest()[:28]
    return ReminderCandidate(
        candidate_id=candidate_id,
        kind=kind,
        reason=reason,
        user_id=user_id,
        observed_at=normalized,
        expires_at=normalized + timedelta(seconds=max(60, valid_for_sec)),
        cooldown_key=f"{kind}:{user_id}",
        priority=priority,
        evidence=evidence,
        knowledge_query=knowledge_query,
        knowledge_domains=knowledge_domains or [],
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


@dataclass(slots=True)
class _DistanceWindow:
    too_close_since: datetime | None = None
    last_observed_at: datetime | None = None
    samples: int = 0
    emitted: bool = False


class ScreenDistanceReminderMonitor:
    """Require a continuous calibrated close-screen episode before candidacy."""

    def __init__(self) -> None:
        self._windows: dict[str, _DistanceWindow] = {}
        self._lock = threading.RLock()

    def observe(
        self,
        feature: FeatureEnvelope,
        thresholds: AgentThresholds,
        *,
        user_id: str = "local-user",
    ) -> ReminderCandidate | None:
        if feature.sensor_kind != "posture":
            return None
        payload = feature.payload
        distance = payload.get("screen_distance_cm")
        valid = bool(
            feature.quality != "low"
            and feature.confidence >= 0.4
            and payload.get("person_detected")
            and payload.get("screen_distance_calibrated")
            and payload.get("screen_distance_quality") != "low"
            and float(payload.get("screen_distance_confidence") or 0.0) >= 0.4
            and isinstance(distance, (int, float))
        )
        threshold = float(thresholds.screen_distance_attention_cm)
        observed_at = feature.observed_at
        with self._lock:
            window = self._windows.setdefault(feature.sensor_id, _DistanceWindow())
            if window.last_observed_at is not None and observed_at <= window.last_observed_at:
                return None
            gap = (
                (observed_at - window.last_observed_at).total_seconds()
                if window.last_observed_at is not None
                else None
            )
            if not valid or float(distance) >= threshold:
                self._windows[feature.sensor_id] = _DistanceWindow(last_observed_at=observed_at)
                return None
            if (
                window.too_close_since is None
                or gap is None
                or gap > thresholds.posture_reminder_max_gap_sec
            ):
                window.too_close_since = observed_at
                window.samples = 1
                window.emitted = False
            else:
                window.samples += 1
            window.last_observed_at = observed_at
            elapsed = (observed_at - window.too_close_since).total_seconds()
            if (
                window.emitted
                or window.samples < 2
                or elapsed < thresholds.screen_distance_reminder_duration_sec
            ):
                return None
            window.emitted = True
            return make_candidate(
                kind="screen_distance_too_close_sustained",
                reason="screen_distance_too_close_sustained",
                user_id=user_id,
                observed_at=observed_at,
                source_id=feature.sensor_id,
                priority=3,
                evidence={
                    "sensor_kind": "posture",
                    "sensor_id": feature.sensor_id,
                    "screen_distance_cm": float(distance),
                    "threshold_cm": threshold,
                    "duration_sec": elapsed,
                    "required_duration_sec": thresholds.screen_distance_reminder_duration_sec,
                    "calibrated": True,
                },
                knowledge_query="办公用眼 屏幕距离 视疲劳 工效学建议",
                knowledge_domains=["office_health"],
            )


class ReminderCandidateFactory:
    """Convert deterministic eligibility facts into unified Agent candidates."""

    def __init__(self) -> None:
        self.posture = PostureReminderMonitor()
        self.screen_distance = ScreenDistanceReminderMonitor()
        self._work_episodes: set[str] = set()
        self._lock = threading.RLock()

    def observe(
        self,
        feature: FeatureEnvelope,
        thresholds: AgentThresholds,
        policy: ReminderPolicy,
    ) -> list[ReminderCandidate]:
        candidates: list[ReminderCandidate] = []
        user_id = str(feature.payload.get("user_id") or "local-user")
        posture = self.posture.observe(feature, thresholds)
        if posture is not None:
            candidates.append(posture.to_candidate(user_id))
        distance = self.screen_distance.observe(feature, thresholds, user_id=user_id)
        if distance is not None:
            candidates.append(distance)

        payload = feature.payload
        if (
            feature.sensor_kind == "ppg_vital"
            and feature.quality != "low"
            and feature.confidence >= 0.4
        ):
            heart_rate = payload.get("heart_rate_bpm")
            if isinstance(heart_rate, (int, float)) and (
                heart_rate >= thresholds.ppg_attention_high_bpm
                or heart_rate <= thresholds.ppg_attention_low_bpm
            ):
                candidates.append(
                    make_candidate(
                        kind="heart_rate_attention",
                        reason="heart_rate_attention",
                        user_id=user_id,
                        observed_at=feature.observed_at,
                        source_id=feature.sensor_id,
                        priority=5 if heart_rate >= thresholds.ppg_alert_high_bpm else 3,
                        evidence={
                            "sensor_kind": feature.sensor_kind,
                            "sensor_id": feature.sensor_id,
                            "heart_rate_bpm": heart_rate,
                            "quality": feature.quality,
                            "confidence": feature.confidence,
                        },
                        knowledge_query="办公静息场景心率读数偏高或偏低时的安全观察建议",
                        knowledge_domains=["cardiovascular"],
                        valid_for_sec=300,
                    )
                )

        if (
            feature.sensor_kind == "environment"
            and feature.quality != "low"
            and feature.confidence >= 0.4
            and (
                not payload.get("point_measurement_complete")
                or payload.get("temperature_c") is not None
                and payload.get("humidity_percent") is not None
            )
        ):
            temperature = payload.get("temperature_c")
            humidity = payload.get("humidity_percent")
            abnormal = bool(
                isinstance(temperature, (int, float))
                and not thresholds.temperature_low_c
                <= float(temperature)
                <= thresholds.temperature_high_c
                or isinstance(humidity, (int, float))
                and not thresholds.humidity_low_percent
                <= float(humidity)
                <= thresholds.humidity_high_percent
            )
            if abnormal:
                candidates.append(
                    make_candidate(
                        kind="environment_attention",
                        reason="environment_attention",
                        user_id=user_id,
                        observed_at=feature.observed_at,
                        source_id=feature.sensor_id,
                        evidence={
                            "sensor_kind": feature.sensor_kind,
                            "sensor_id": feature.sensor_id,
                            "temperature_c": temperature,
                            "humidity_percent": humidity,
                            "point_measurement": bool(payload.get("point_measurement_complete")),
                        },
                        knowledge_query="办公环境温度湿度舒适度调整建议",
                        knowledge_domains=["environment"],
                    )
                )

        if feature.sensor_kind == "activity_context":
            session_id = str(payload.get("session_id") or feature.sensor_id)
            episode_key = f"{user_id}:{session_id}:{policy.interval_minutes}"
            is_due = bool(
                policy.enabled
                and payload.get("activity_state") == "work"
                and payload.get("user_declared")
                and float(payload.get("continuous_work_sec") or 0.0)
                >= policy.interval_minutes * 60
            )
            with self._lock:
                if payload.get("activity_state") != "work":
                    self._work_episodes = {
                        key for key in self._work_episodes if not key.startswith(f"{user_id}:")
                    }
                elif is_due and episode_key not in self._work_episodes:
                    self._work_episodes.add(episode_key)
                    candidates.append(
                        make_candidate(
                            kind="continuous_work",
                            reason="continuous_work_interval",
                            user_id=user_id,
                            observed_at=feature.observed_at,
                            source_id=session_id,
                            priority=2,
                            evidence={
                                "activity_state": "work",
                                "session_id": session_id,
                                "user_declared": True,
                                "continuous_work_sec": payload.get("continuous_work_sec"),
                                "interval_minutes": policy.interval_minutes,
                            },
                            knowledge_query="减少连续工作和久坐的短时活动建议",
                            knowledge_domains=["office_health"],
                        )
                    )
        return candidates

    def visual_episode_active(self, kind: str, sensor_id: str) -> bool:
        monitor = self.posture if kind == "posture_low_sustained" else self.screen_distance
        with monitor._lock:
            window = monitor._windows.get(sensor_id)
            return bool(window and window.emitted)

    @staticmethod
    def from_forecast(
        forecast: RiskForecast,
        *,
        user_id: str = "local-user",
    ) -> ReminderCandidate | None:
        if not forecast.alert_eligible or forecast.break_priority.status != "high":
            return None
        return make_candidate(
            kind="wellness_break_priority",
            reason="wellness_break_priority_high",
            user_id=user_id,
            observed_at=forecast.window_end,
            source_id=forecast.forecast_id,
            priority=4,
            evidence={
                "forecast_id": forecast.forecast_id,
                "window_minutes": forecast.window_minutes,
                "break_priority": forecast.break_priority.model_dump(mode="json"),
                "input_quality": forecast.input_quality,
                "coverage_ratio": forecast.input_coverage_ratio,
            },
            knowledge_query="办公健康综合休息和短时活动建议",
            knowledge_domains=["office_health"],
        )


class DeferredReminderCoordinator:
    """Read due work without consuming it. Acknowledge only after a decision."""

    def __init__(
        self, repository: AgentRepository, forecast: WellnessForecastService | None = None,
    ) -> None:
        self.repository = repository
        self.forecast = forecast

    def due_candidates(self, now: datetime | None = None) -> list[ReminderCandidate]:
        return [candidate for _, candidate in self.due_reviews(now)]

    def due_reviews(self, now: datetime | None = None) -> list[tuple[str, ReminderCandidate]]:
        current = now or datetime.now(timezone.utc)
        ready = []
        for row in self.repository.due_reminder_decisions(current, limit=100):
            decision_id = row["decision_id"]
            raw = (row.get("payload") or {}).get("candidate")
            if not raw:
                self.repository.update_reminder_decision(decision_id, "expired")
                continue
            original = ReminderCandidate.model_validate(raw)
            status, candidate = self.review(original, current)
            if candidate is not None:
                ready.append((decision_id, candidate))
            elif status != "pending":
                self.repository.update_reminder_decision(decision_id, status)
        return ready

    def review(
        self, original: ReminderCandidate, now: datetime
    ) -> tuple[str, ReminderCandidate | None]:
        """A marker can survive a long meeting, an expired observation cannot."""
        evidence = original.evidence
        work = original.kind == "continuous_work"
        if now - original.observed_at >= timedelta(days=1):
            return "expired", None
        if original.kind == "wellness_break_priority" and self.forecast is not None:
            fresh = ReminderCandidateFactory.from_forecast(
                self.forecast.latest(minutes=evidence.get("window_minutes", 15), end=now),
                user_id=original.user_id,
            )
            if fresh is None:
                return "cancelled", None
            return "ready", fresh.model_copy(update={"allowed_actions": original.allowed_actions})
        sensor = "activity_context" if work else evidence.get("sensor_kind")
        if not sensor:
            # No per-feature evidence to refresh an old multi-sensor forecast.
            return "expired", None
        latest = self.repository.latest(sensor)
        if latest is None:
            return "pending" if now < original.expires_at else "expired", None
        observed = datetime.fromisoformat(latest["observed_at"])
        payload = latest["payload"]
        thresholds = self.repository.get_thresholds()
        policy = self.repository.get_reminder_policy()
        age = (now - observed).total_seconds()
        if observed < original.observed_at or age < -5:
            return "pending", None
        if work:
            session = payload.get("session_id")
            same_session = session == evidence.get("session_id")
            if session and "session_id" not in evidence:
                # Before D4 the session was only present in the candidate identity.
                same_session = make_candidate(
                    kind=original.kind, reason=original.reason, user_id=original.user_id,
                    observed_at=original.observed_at, source_id=session, evidence={},
                ).candidate_id == original.candidate_id
            if (
                payload.get("activity_state") != "work"
                or not payload.get("user_declared")
                or payload.get("user_id") != original.user_id
                or not same_session
                or not policy.enabled
                or policy.interval_minutes != evidence.get("interval_minutes")
            ):
                return "cancelled", None
            if age > thresholds.activity_stale_after_sec:
                # The next work heartbeat is still needed even after a long call.
                return "pending", None
        elif latest["sensor_id"] != evidence.get("sensor_id"):
            return "cancelled", None
        elif sensor == "posture" and age > thresholds.posture_stale_after_sec:
            return "expired", None
        elif sensor == "ppg_vital" and age > thresholds.ppg_stale_after_sec:
            return "expired", None
        elif sensor == "environment":
            freshness = describe_environment_freshness(latest, thresholds, now=now)
            if not freshness or not freshness["valid_for_context"]:
                return "expired", None

        # Reuse the same quality and threshold rules as live ingestion. In particular,
        # an isolated low score after a gap must NOT revive the previous episode.
        factory = ReminderCandidateFactory()
        rows = [latest]
        if sensor == "posture":
            span = (thresholds.posture_reminder_duration_sec
                    if original.kind == "posture_low_sustained"
                    else thresholds.screen_distance_reminder_duration_sec)
            rows = self.repository.feature_range(
                observed - timedelta(seconds=span + thresholds.posture_reminder_max_gap_sec),
                observed + timedelta(microseconds=1), ["posture"],
            )
        fresh = None
        for row in rows:
            if row["sensor_id"] != latest["sensor_id"]:
                continue
            feature = FeatureEnvelope(
                sensor_kind=row["sensor_kind"], sensor_id=row["sensor_id"],
                observed_at=row["observed_at"], confidence=row["confidence"],
                quality=row["quality"], payload=row["payload"],
            )
            for candidate in factory.observe(feature, thresholds, policy):
                if candidate.kind == original.kind:
                    fresh = candidate
        if fresh is None:
            return "cancelled", None
        if sensor == "posture":
            # The last sample can have recovered after the replay produced a trigger.
            if not factory.visual_episode_active(original.kind, latest["sensor_id"]):
                return "cancelled", None
            field = "score" if original.kind == "posture_low_sustained" else "screen_distance_cm"
            fresh.evidence["value" if field == "score" else field] = payload.get(field)
        if now >= fresh.expires_at:
            return "expired", None
        return "ready", fresh.model_copy(update={"allowed_actions": original.allowed_actions})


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
