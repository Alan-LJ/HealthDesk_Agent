"""Explainable rule-based office-wellness forecasting.

The rules deliberately emit ordinal risk levels, not invented probabilities.  Each
head has its own data sufficiency gate, temporal activation requirement and
hysteresis.  Only an explicitly consumed high break-priority decision starts the
local reminder cooldown.
"""

from __future__ import annotations

import threading
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
from typing import Callable, Literal

from ..repository import AgentRepository
from ..schemas import AgentThresholds, FusionMetricSummary, FusionWindow, RiskForecast, RiskHead
from .windowing import FusionWindowService


RiskStatus = Literal["unknown", "low", "medium", "high"]
RANK: dict[RiskStatus, int] = {"unknown": -1, "low": 0, "medium": 1, "high": 2}


@dataclass(frozen=True, slots=True)
class WellnessRuleConfig:
    model_version: str = "wellness-rules-v1"
    horizon_minutes: int = 30
    replay_minutes: int = 15
    min_metric_confidence: float = 0.45
    min_ppg_confidence: float = 0.55
    max_environment_age_sec: int = 8 * 60 * 60
    recovery_minutes: int = 2
    musculoskeletal_medium_minutes: int = 2
    musculoskeletal_high_minutes: int = 1
    visual_medium_minutes: int = 3
    visual_high_minutes: int = 2
    thermal_medium_minutes: int = 1
    thermal_high_minutes: int = 1
    physiological_medium_minutes: int = 2
    physiological_high_minutes: int = 2


@dataclass(frozen=True, slots=True)
class _Evidence:
    status: RiskStatus
    confidence: float
    factors: tuple[str, ...]
    explanation: str
    unknown_reasons: tuple[str, ...] = ()


def _utc(value: datetime | None) -> datetime:
    current = value or datetime.now(timezone.utc)
    if current.tzinfo is None:
        return current.replace(tzinfo=timezone.utc)
    return current.astimezone(timezone.utc)


def _metric(window: FusionWindow, name: str) -> FusionMetricSummary | None:
    value = window.metrics.get(name)
    if value is None or value.latest is None:
        return None
    return value


def _minimum_confidence(*values: FusionMetricSummary | None) -> float:
    present = [float(value.confidence) for value in values if value is not None]
    return min(present) if present else 0.0


def _unknown(*reasons: str) -> _Evidence:
    labels = tuple(dict.fromkeys(reason for reason in reasons if reason))
    return _Evidence(
        "unknown",
        0.0,
        (),
        "数据不足，暂不判断。",
        labels or ("insufficient_data",),
    )


class WellnessForecastService:
    """Build four explainable risk heads plus a break-priority decision."""

    def __init__(
        self,
        repository: AgentRepository,
        *,
        fusion: FusionWindowService | None = None,
        config: WellnessRuleConfig | None = None,
    ) -> None:
        self.repository = repository
        self.fusion = fusion or FusionWindowService(repository)
        self.config = config or WellnessRuleConfig()
        self._cooldown_lock = threading.RLock()

    def latest(
        self,
        minutes: int = 15,
        *,
        end: datetime | None = None,
        consume_alert: bool = False,
    ) -> RiskForecast:
        safe_minutes = int(minutes)
        if not 1 <= safe_minutes <= 120:
            raise ValueError("forecast minutes must be between 1 and 120")
        window_end = _utc(end)
        current = self.fusion.latest(safe_minutes, end=window_end)
        replay_minutes = max(safe_minutes, self.config.replay_minutes)
        timeline = self.fusion.series(
            window_end - timedelta(minutes=replay_minutes),
            window_end,
            window_minutes=1,
        )
        thresholds = self.repository.get_thresholds()

        musculoskeletal = self._run_head(
            timeline,
            lambda window, state: self._musculoskeletal(window, state, thresholds),
            {
                "medium": self.config.musculoskeletal_medium_minutes,
                "high": self.config.musculoskeletal_high_minutes,
            },
            reset_on_activity_session=True,
        )
        visual = self._run_head(
            timeline,
            lambda window, state: self._visual(window, state, thresholds),
            {
                "medium": self.config.visual_medium_minutes,
                "high": self.config.visual_high_minutes,
            },
            reset_on_activity_session=True,
        )
        thermal = self._run_head(
            timeline,
            lambda window, state: self._thermal(window, state, thresholds),
            {
                "medium": self.config.thermal_medium_minutes,
                "high": self.config.thermal_high_minutes,
            },
        )
        physiological = self._run_head(
            timeline,
            lambda window, state: self._physiological(window, state, thresholds),
            {
                "medium": self.config.physiological_medium_minutes,
                "high": self.config.physiological_high_minutes,
            },
            reset_on_activity_session=True,
        )
        break_priority = self._break_priority(
            current,
            musculoskeletal,
            visual,
            thermal,
            physiological,
        )
        forecast = RiskForecast(
            window_start=current.window_start,
            window_end=current.window_end,
            window_minutes=current.window_minutes,
            horizon_minutes=self.config.horizon_minutes,
            model_version=self.config.model_version,
            musculoskeletal=musculoskeletal,
            visual=visual,
            thermal=thermal,
            physiological=physiological,
            break_priority=break_priority,
            input_quality=current.quality,
            input_coverage_ratio=current.coverage_ratio,
            missing_sensor_kinds=current.missing_sensor_kinds,
            source_sensor_ids=current.source_sensor_ids,
            recommendation=self._recommendation(break_priority),
        )
        return self._apply_cooldown(forecast, consume_alert=consume_alert)

    def _run_head(
        self,
        windows: list[FusionWindow],
        evaluator: Callable[[FusionWindow, RiskStatus], _Evidence],
        activation_minutes: dict[str, int],
        *,
        reset_on_activity_session: bool = False,
    ) -> RiskHead:
        state: RiskStatus = "unknown"
        state_minutes = 0
        pending: RiskStatus | None = None
        pending_minutes = 0
        recovery_minutes = 0
        output = _unknown("no_recent_window")
        output_required = 0
        output_evidence_minutes = 0
        last_activity_session_id: str | None = None

        for window in windows:
            activity_session_id = (
                window.activity_context.session_id
                if window.activity_context is not None
                else None
            )
            if (
                reset_on_activity_session
                and last_activity_session_id is not None
                and activity_session_id is not None
                and activity_session_id != last_activity_session_id
            ):
                state = "unknown"
                state_minutes = 0
                pending = None
                pending_minutes = 0
                recovery_minutes = 0
                output = _unknown("activity_session_changed")
                output_required = 0
                output_evidence_minutes = 0
            if activity_session_id is not None:
                last_activity_session_id = activity_session_id
            evidence = evaluator(window, state)
            candidate = evidence.status
            if candidate == "unknown":
                state = "unknown"
                state_minutes = 0
                pending = None
                pending_minutes = 0
                recovery_minutes = 0
                output = evidence
                output_required = 0
                output_evidence_minutes = 0
                continue

            if state == "unknown":
                if candidate == "low":
                    state = "low"
                    state_minutes = 1
                    output = evidence
                    output_required = 1
                    output_evidence_minutes = 1
                    continue
                required = max(1, int(activation_minutes.get(candidate, 1)))
                if pending == candidate:
                    pending_minutes += 1
                else:
                    pending = candidate
                    pending_minutes = 1
                if pending_minutes >= required:
                    state = candidate
                    state_minutes = pending_minutes
                    pending = None
                    pending_minutes = 0
                    output = evidence
                    output_required = required
                    output_evidence_minutes = state_minutes
                else:
                    output = replace(
                        evidence,
                        status="unknown",
                        factors=(*evidence.factors, "continuity_pending"),
                        explanation=(
                            f"已观察到 {pending_minutes}/{required} 分钟风险证据，"
                            "连续性尚不足，暂不升级。"
                        ),
                        unknown_reasons=("insufficient_continuity",),
                    )
                    output_required = required
                    output_evidence_minutes = pending_minutes
                continue

            if RANK[candidate] > RANK[state]:
                required = max(1, int(activation_minutes.get(candidate, 1)))
                if pending == candidate:
                    pending_minutes += 1
                else:
                    pending = candidate
                    pending_minutes = 1
                recovery_minutes = 0
                if pending_minutes >= required:
                    state = candidate
                    state_minutes = pending_minutes
                    pending = None
                    pending_minutes = 0
                    output = evidence
                    output_required = required
                    output_evidence_minutes = state_minutes
                else:
                    state_minutes += 1
                    output = replace(
                        evidence,
                        status=state,
                        factors=(*evidence.factors, "continuity_pending"),
                        explanation=(
                            f"风险证据已出现 {pending_minutes}/{required} 分钟，"
                            f"当前仍维持 {state}。"
                        ),
                    )
                    output_required = required
                    output_evidence_minutes = pending_minutes
                continue

            if RANK[candidate] < RANK[state]:
                recovery_minutes += 1
                pending = None
                pending_minutes = 0
                if recovery_minutes >= self.config.recovery_minutes:
                    state = candidate
                    state_minutes = recovery_minutes
                    recovery_minutes = 0
                    output = evidence
                    output_required = self.config.recovery_minutes
                    output_evidence_minutes = state_minutes
                else:
                    state_minutes += 1
                    output = replace(
                        evidence,
                        status=state,
                        factors=(*evidence.factors, "hysteresis_hold"),
                        explanation=(
                            f"恢复证据 {recovery_minutes}/{self.config.recovery_minutes} 分钟，"
                            f"迟滞期内维持 {state}。"
                        ),
                    )
                    output_required = self.config.recovery_minutes
                    output_evidence_minutes = recovery_minutes
                continue

            state_minutes += 1
            pending = None
            pending_minutes = 0
            recovery_minutes = 0
            output = evidence
            output_required = max(1, int(activation_minutes.get(state, 1)))
            output_evidence_minutes = state_minutes

        return RiskHead(
            status=output.status,
            probability=None,
            confidence=output.confidence,
            factors=list(dict.fromkeys(output.factors)),
            unknown_reasons=list(dict.fromkeys(output.unknown_reasons)),
            evidence_minutes=output_evidence_minutes,
            required_minutes=output_required,
            explanation=output.explanation,
        )

    def _musculoskeletal(
        self,
        window: FusionWindow,
        state: RiskStatus,
        thresholds: AgentThresholds,
    ) -> _Evidence:
        score = _metric(window, "score")
        work = _metric(window, "continuous_work_sec")
        context = window.activity_context
        if context is None:
            return _unknown("activity_context_missing")
        if score is None:
            return _unknown("posture_score_missing")
        confidence = _minimum_confidence(score, work)
        if confidence < self.config.min_metric_confidence:
            return _unknown("posture_quality_insufficient")
        if context.activity_state != "work":
            return _Evidence(
                "low",
                confidence,
                (f"activity_state:{context.activity_state}",),
                "当前不是声明的工作状态，未累积工位肌肉骨骼风险。",
            )
        score_value = float(score.latest)
        work_minutes = float(context.continuous_work_sec) / 60.0
        high_hold = state == "high" and score_value < thresholds.posture_recovery_score
        medium_hold = state == "medium" and (
            score_value < thresholds.posture_reminder_score + 5 or work_minutes >= 50
        )
        if high_hold or score_value < thresholds.posture_attention_score or (
            score_value < thresholds.posture_recovery_score + 5 and work_minutes >= 90
        ):
            return _Evidence(
                "high",
                confidence,
                (f"posture_score:{score_value:.0f}", f"continuous_work_min:{work_minutes:.0f}"),
                "坐姿评分很低，或长时间工作同时伴随明显姿态偏差。",
            )
        if medium_hold or score_value < thresholds.posture_reminder_score or work_minutes >= 60:
            return _Evidence(
                "medium",
                confidence,
                (f"posture_score:{score_value:.0f}", f"continuous_work_min:{work_minutes:.0f}"),
                "坐姿评分或连续工作时长达到关注条件。",
            )
        return _Evidence(
            "low",
            confidence,
            (f"posture_score:{score_value:.0f}", f"continuous_work_min:{work_minutes:.0f}"),
            "坐姿评分和连续工作时长当前未触发规则阈值。",
        )

    def _visual(
        self,
        window: FusionWindow,
        state: RiskStatus,
        thresholds: AgentThresholds,
    ) -> _Evidence:
        distance = _metric(window, "screen_distance_cm")
        distance_signal = _metric(window, "screen_distance_confidence")
        work = _metric(window, "continuous_work_sec")
        context = window.activity_context
        if context is None:
            return _unknown("activity_context_missing")
        if distance is None or distance_signal is None:
            return _unknown("calibrated_screen_distance_missing")
        confidence = min(
            _minimum_confidence(distance, distance_signal, work),
            float(distance_signal.latest),
        )
        if confidence < self.config.min_metric_confidence:
            return _unknown("screen_distance_quality_insufficient")
        if context.activity_state != "work":
            return _Evidence(
                "low",
                confidence,
                (f"activity_state:{context.activity_state}",),
                "当前不是声明的工作状态，未累积近屏用眼风险。",
            )
        distance_cm = float(distance.latest)
        work_minutes = float(context.continuous_work_sec) / 60.0
        high_hold = state == "high" and distance_cm < 42.0
        medium_hold = state == "medium" and distance_cm < thresholds.screen_distance_attention_cm + 5
        if high_hold or distance_cm < 35.0:
            return _Evidence(
                "high",
                confidence,
                (f"screen_distance_cm:{distance_cm:.1f}", f"continuous_work_min:{work_minutes:.0f}"),
                "校准后的离屏距离持续处于明显过近区间。",
            )
        if medium_hold or distance_cm < thresholds.screen_distance_attention_cm or (
            distance_cm < thresholds.screen_distance_attention_cm + 5 and work_minutes >= 90
        ):
            return _Evidence(
                "medium",
                confidence,
                (f"screen_distance_cm:{distance_cm:.1f}", f"continuous_work_min:{work_minutes:.0f}"),
                "离屏距离或连续近屏工作时长达到关注条件。",
            )
        return _Evidence(
            "low",
            confidence,
            (f"screen_distance_cm:{distance_cm:.1f}", f"continuous_work_min:{work_minutes:.0f}"),
            "经校准的离屏距离当前未触发规则阈值。",
        )

    def _thermal(
        self,
        window: FusionWindow,
        state: RiskStatus,
        thresholds: AgentThresholds,
    ) -> _Evidence:
        temperature = _metric(window, "temperature_c")
        humidity = _metric(window, "humidity_percent")
        environment_metadata = window.context_metadata.get("environment", {})
        point_measurement = (
            environment_metadata.get("measurement_mode") == "point_measurement"
        )
        if point_measurement and not environment_metadata.get("valid_for_context", True):
            return _unknown("environment_point_too_old")
        if temperature is None and humidity is None:
            return _unknown("environment_missing")
        carried_age = float(window.carried_forward_age_seconds.get("environment", 0.0))
        if point_measurement and carried_age > self.config.max_environment_age_sec:
            return _unknown("environment_point_too_old")
        confidence = _minimum_confidence(temperature, humidity)
        if confidence < self.config.min_metric_confidence:
            return _unknown("environment_quality_insufficient")
        temp = float(temperature.latest) if temperature is not None else None
        humid = float(humidity.latest) if humidity is not None else None
        factors = tuple(
            value
            for value in (
                f"temperature_c:{temp:.1f}" if temp is not None else "",
                f"humidity_percent:{humid:.1f}" if humid is not None else "",
            )
            if value
        )
        high = (
            (temp is not None and (temp >= 30.0 or temp <= 16.0))
            or (humid is not None and (humid >= 80.0 or humid <= 20.0))
        )
        high_hold = state == "high" and (
            (temp is not None and (temp >= 29.0 or temp <= 17.0))
            or (humid is not None and (humid >= 75.0 or humid <= 25.0))
        )
        medium = (
            (temp is not None and (temp > thresholds.temperature_high_c or temp < thresholds.temperature_low_c))
            or (humid is not None and (humid > thresholds.humidity_high_percent or humid < thresholds.humidity_low_percent))
        )
        medium_hold = state == "medium" and (
            (temp is not None and (
                temp > thresholds.temperature_high_c - 1.0
                or temp < thresholds.temperature_low_c + 1.0
            ))
            or (humid is not None and (
                humid > thresholds.humidity_high_percent - 5.0
                or humid < thresholds.humidity_low_percent + 5.0
            ))
        )
        label = "环境点测值" if point_measurement else "连续环境读数"
        if high or high_hold:
            return _Evidence("high", confidence, factors, f"{label}达到明显不舒适区间。")
        if medium or medium_hold:
            return _Evidence("medium", confidence, factors, f"{label}超出本地舒适区间。")
        return _Evidence("low", confidence, factors, f"{label}处于本地舒适区间。")

    def _physiological(
        self,
        window: FusionWindow,
        state: RiskStatus,
        thresholds: AgentThresholds,
    ) -> _Evidence:
        heart_rate = _metric(window, "heart_rate_bpm")
        context = window.activity_context
        if context is None:
            return _unknown("activity_context_missing")
        if context.activity_state not in {"work", "rest"}:
            return _unknown("activity_context_not_suitable_for_resting_hr")
        if heart_rate is None:
            return _unknown("heart_rate_missing")
        confidence = float(heart_rate.confidence)
        if confidence < self.config.min_ppg_confidence:
            return _unknown("ppg_quality_insufficient")
        bpm = float(heart_rate.latest)
        factors = (f"heart_rate_bpm:{bpm:.0f}", f"activity_state:{context.activity_state}")
        high_hold = state == "high" and (bpm >= 110.0 or bpm <= 43.0)
        medium_hold = state == "medium" and (bpm >= 95.0 or bpm <= 50.0)
        if high_hold or bpm >= thresholds.ppg_alert_high_bpm or bpm <= 40.0:
            return _Evidence(
                "high",
                confidence,
                factors,
                "工作或休息上下文中的心率持续达到高关注区间；先排除刚运动和佩戴问题。",
            )
        if medium_hold or bpm >= thresholds.ppg_attention_high_bpm or bpm <= thresholds.ppg_attention_low_bpm:
            return _Evidence(
                "medium",
                confidence,
                factors,
                "工作或休息上下文中的心率达到关注区间。",
            )
        return _Evidence("low", confidence, factors, "心率当前未触发本地关注阈值。")

    @staticmethod
    def _break_priority(
        window: FusionWindow,
        musculoskeletal: RiskHead,
        visual: RiskHead,
        thermal: RiskHead,
        physiological: RiskHead,
    ) -> RiskHead:
        heads = {
            "musculoskeletal": musculoskeletal,
            "visual": visual,
            "thermal": thermal,
            "physiological": physiological,
        }
        if window.activity_context is None:
            return RiskHead(
                status="unknown",
                unknown_reasons=["activity_context_missing"],
                explanation="缺少活动上下文，无法判断当前是否应安排办公休息。",
            )
        known = {name: head for name, head in heads.items() if head.status != "unknown"}
        if len(known) < 2:
            return RiskHead(
                status="unknown",
                unknown_reasons=["fewer_than_two_known_subrisks"],
                factors=[f"known_subrisks:{len(known)}"],
                explanation="少于两个子风险可判定，综合休息优先级保持未知。",
            )
        high = [name for name, head in known.items() if head.status == "high"]
        medium = [name for name, head in known.items() if head.status == "medium"]
        work_minutes = float(window.activity_context.continuous_work_sec) / 60.0
        confidence = min(head.confidence for head in known.values())
        factors = [*(f"{name}:{head.status}" for name, head in known.items())]
        factors.append(f"continuous_work_min:{work_minutes:.0f}")
        if high or len(medium) >= 2 or work_minutes >= 120:
            evidence = max(
                [head.evidence_minutes for head in known.values() if head.status in {"high", "medium"}]
                or [1]
            )
            return RiskHead(
                status="high",
                confidence=confidence,
                factors=factors,
                evidence_minutes=evidence,
                required_minutes=1,
                explanation="存在高风险子项、多个中风险子项，或连续工作已超过两小时。",
            )
        if medium or work_minutes >= 60:
            evidence = max([head.evidence_minutes for head in known.values()] or [1])
            return RiskHead(
                status="medium",
                confidence=confidence,
                factors=factors,
                evidence_minutes=evidence,
                required_minutes=1,
                explanation="存在中风险子项，或连续工作已达到一小时。",
            )
        return RiskHead(
            status="low",
            confidence=confidence,
            factors=factors,
            evidence_minutes=min(head.evidence_minutes for head in known.values()),
            required_minutes=1,
            explanation="已知子风险和连续工作时长当前均未触发休息优先条件。",
        )

    def _apply_cooldown(
        self,
        forecast: RiskForecast,
        *,
        consume_alert: bool,
    ) -> RiskForecast:
        if forecast.break_priority.status != "high":
            return forecast
        cooldown = self.repository.get_thresholds().proactive_cooldown_sec
        with self._cooldown_lock:
            last = self.repository.last_wellness_alert()
            remaining = 0
            if last is not None:
                emitted_at = _utc(datetime.fromisoformat(str(last["emitted_at"]).replace("Z", "+00:00")))
                elapsed = (forecast.window_end - emitted_at).total_seconds()
                if 0 <= elapsed < cooldown:
                    remaining = int(cooldown - elapsed)
            if remaining > 0:
                return forecast.model_copy(
                    update={
                        "alert_eligible": False,
                        "cooldown_active": True,
                        "cooldown_remaining_sec": remaining,
                    }
                )
            result = forecast.model_copy(
                update={
                    "alert_eligible": True,
                    "cooldown_active": False,
                    "cooldown_remaining_sec": 0,
                }
            )
            if consume_alert:
                self.repository.save_wellness_alert(result)
            return result

    @staticmethod
    def _recommendation(head: RiskHead) -> str:
        if head.status == "high":
            return "建议在 5 分钟内安排一次短休息，并优先处理解释中列出的主要因素。"
        if head.status == "medium":
            return "建议在 15 分钟内安排短休息或调整坐姿、视距和环境。"
        if head.status == "low":
            return "当前无需打断；继续监测并保持舒适的工作节奏。"
        return "数据不足，先补齐缺失或低质量传感器数据，不生成休息结论。"
