"""Deterministic sampled-posture reminder policy, independent of GUI and models."""
from __future__ import annotations

from dataclasses import asdict, dataclass
import math
import statistics


POPUP_SECONDS = 3
TINT_SECONDS = 5
# Only evaluated, proactive risks can request a screen reminder. Commands carry
# an identifier, never a conversation, free-form model output or sensor payload.
RISK_KINDS = {
    "posture_low_sustained": "坐姿风险",
    "screen_distance_too_close_sustained": "视距风险",
    "heart_rate_attention": "健康风险",
    "wellness_break_priority": "健康风险",
    "environment_attention": "环境风险",
}


def risk_command(command):
    """Return a whitelisted reminder kind or None."""
    if isinstance(command, str) and command.startswith("notify:"):
        kind = command.removeprefix("notify:")
        if kind in RISK_KINDS:
            return kind
    return None


@dataclass(frozen=True)
class GuardConfig:
    interval_s: float = 20.0
    consecutive: int = 5
    distance_enter_cm: float = 55.0
    distance_exit_cm: float = 60.0
    score_enter: float = 75.0
    score_exit: float = 80.0
    escalate_s: float = 60.0
    recovery_s: float = 6.0
    cooldown_s: float = 120.0
    normal_gap_s: float = 35.0
    active_gap_s: float = 12.0
    sample_max_age_s: float = 12.0
    mild_alpha: float = .10
    strong_alpha: float = .22

    def __post_init__(self):
        for value in asdict(self).values():
            if type(value) not in (int, float) or not math.isfinite(value) or value <= 0:
                raise ValueError("guard parameters must be positive finite numbers")
        if type(self.consecutive) is not int or self.consecutive < 2:
            raise ValueError("at least two consecutive measurements are required")
        if not 25 <= self.distance_enter_cm < self.distance_exit_cm <= 120:
            raise ValueError("invalid distance hysteresis")
        if not 0 < self.score_enter < self.score_exit <= 100:
            raise ValueError("invalid score hysteresis")
        if not 0 < self.mild_alpha < self.strong_alpha <= .30:
            raise ValueError("overlay opacity must remain at or below 30 percent")
        if self.normal_gap_s <= self.interval_s or self.active_gap_s <= self.recovery_s:
            raise ValueError("invalid timing gaps")


def finite_number(value, lower, upper):
    return type(value) in (int, float) and math.isfinite(value) and lower <= value <= upper


@dataclass(frozen=True)
class Measurement:
    t: float
    distance_cm: float | None
    score: float | None
    source: str = "camera"

    def __post_init__(self):
        if not finite_number(self.t, 0, float("inf")):
            raise ValueError("measurement timestamp must be finite and nonnegative")
        if self.distance_cm is not None and not finite_number(self.distance_cm, 15, 200):
            raise ValueError("invalid distance")
        if self.score is not None and not finite_number(self.score, 0, 100):
            raise ValueError("invalid posture score")


def values_from_payload(payload):
    """Gate distance and score separately. Never infer normality from missing data."""
    present = payload.get("person_detected") is True
    score = payload.get("score")
    score_valid = (present and payload.get("calibrated") is True
        and payload.get("signal_quality") in ("medium", "high")
        and finite_number(payload.get("confidence"), .45, 1)
        and payload.get("posture_state") in ("good", "attention", "bad")
        and finite_number(score, 0, 100))
    distance = payload.get("screen_distance_cm")
    face_ranged = payload.get("screen_distance_method") in ("face_geometry", "face_geometry_d3")
    distance_valid = ((present or face_ranged) and payload.get("screen_distance_calibrated") is True
        and payload.get("screen_distance_quality") in ("medium", "high")
        and finite_number(payload.get("screen_distance_confidence"), .45, 1)
        and finite_number(payload.get("screen_distance_sample_count"), 3, 1000)
        and finite_number(distance, 15, 200))
    return {"distance_cm": float(distance) if distance_valid else None,
            "score": float(score) if score_valid else None}


def summarize_window(rows):
    """Each source score already represents a multi-frame window.

    Require the final observation to be valid and at least half the emitted
    observations to be valid for each metric; never return an old good value
    after the final observation became unusable.
    """
    if not rows:
        return None
    values = [values_from_payload(row["payload"]) for row in rows]
    result = {"t": rows[-1]["t"], "observations": len(rows)}
    for key in ("distance_cm", "score"):
        available = [v[key] for v in values if v[key] is not None]
        result[key] = (statistics.median(available) if values[-1][key] is not None
                       and len(available) >= len(rows)/2 else None)
    last = rows[-1]["payload"]
    if result["distance_cm"] is not None and last.get("screen_distance_method") in ("face_geometry", "face_geometry_d3"):
        result["distance_method"] = last["screen_distance_method"]
        if result["distance_method"] == "face_geometry":
            result["iris_agrees"] = last.get("screen_distance_iris_agrees")
    return result


class GuardPolicy:
    def __init__(self, config=None, *, source="camera"):
        self.config = config or GuardConfig()
        self.source = source
        self.state = "paused"
        self.counts = {"distance": 0, "posture": 0}
        self.causes = set()
        self.last = None
        self.last_slot = None
        self.bad_since = self.recovery_since = self.unknown_since = None
        self.cooldown_until = 0.
        self.reason = "paused_by_user"

    @property
    def active(self):
        return self.state in ("mild", "strong")

    @property
    def opacity(self):
        """Requested strength when a reminder is due, not current screen opacity."""
        return {"mild": self.config.mild_alpha, "strong": self.config.strong_alpha}.get(self.state, 0.)

    def current_risks(self):
        """Only report measured violations, never recovered or missing historical causes."""
        if not self.active or self.last is None:
            return {}
        risks = {}
        if ("posture" in self.causes and self.last.score is not None
                and self.last.score < self.config.score_enter):
            risks["posture_low_sustained"] = f"坐姿评分 {self.last.score:g} 分"
        if ("distance" in self.causes and self.last.distance_cm is not None
                and self.last.distance_cm < self.config.distance_enter_cm):
            risks["screen_distance_too_close_sustained"] = f"视距 {self.last.distance_cm:.1f} cm"
        return risks

    def _clear_episode(self):
        self.counts = {"distance": 0, "posture": 0}
        self.causes.clear()
        self.bad_since = self.recovery_since = self.unknown_since = None
        self.last_slot = None

    def start(self):
        self._clear_episode()
        self.last = None
        self.cooldown_until = 0.
        self.state, self.reason = "normal", "waiting_for_measurement"

    def pause(self):
        self._clear_episode()
        self.last = None
        self.state, self.reason = "paused", "paused_by_user"

    def unavailable(self, reason="measurement_unavailable"):
        if self.state != "paused":
            self._clear_episode()
            self.last = None
            self.state, self.reason = "unavailable", reason

    def tick(self, now):
        # Stale data ends the assessment. Only fresh observations can escalate it.
        if self.last is not None and self.state != "paused":
            gap = self.config.active_gap_s if self.active else self.config.normal_gap_s
            if now-self.last.t > gap:
                self.unavailable("measurement_timeout")

    def observe(self, sample, now, *, slot=None):
        if (self.state == "paused" or sample.source != self.source or sample.t > now+.25
                or now-sample.t > self.config.sample_max_age_s
                or (self.last is not None and sample.t <= self.last.t)):
            return False
        was_active = self.active
        if self.last is not None and sample.t-self.last.t > (self.config.active_gap_s if was_active else self.config.normal_gap_s):
            self.unavailable("observation_gap")
            was_active = False
        self.last = sample
        cfg = self.config
        statuses = {}
        for key, value, enter, recover in (("distance", sample.distance_cm, cfg.distance_enter_cm, cfg.distance_exit_cm),
                                           ("posture", sample.score, cfg.score_enter, cfg.score_exit)):
            statuses[key] = "unknown" if value is None else ("bad" if value < enter else ("clear" if value >= recover else "band"))
        bad = {key for key, state in statuses.items() if state == "bad"}
        if was_active:
            self.causes.update(bad)
            if bad:
                self.recovery_since = self.unknown_since = None
                if self.bad_since is None:
                    self.bad_since = now
                if self.state == "mild" and now-self.bad_since >= cfg.escalate_s:
                    self.state, self.reason = "strong", "abnormal_after_grace_period"
            else:
                self.bad_since = None
                if any(statuses[c] == "unknown" for c in self.causes):
                    self.recovery_since = None
                    if self.unknown_since is None:
                        self.unknown_since = now
                    if now-self.unknown_since >= cfg.active_gap_s:
                        self.unavailable("active_metric_unavailable")
                elif all(statuses[c] == "clear" for c in self.causes):
                    self.unknown_since = None
                    if self.recovery_since is None:
                        self.recovery_since = now
                    if now-self.recovery_since >= cfg.recovery_s:
                        self._clear_episode()
                        self.state, self.reason = "normal", "recovered"
                        self.cooldown_until = now+cfg.cooldown_s
                else:
                    self.recovery_since = self.unknown_since = None
            return True
        if slot is None:
            return True  # A late adaptive result cannot count as a normal scheduled point.
        if self.last_slot is not None and slot <= self.last_slot:
            return False
        consecutive_slot = self.last_slot is not None and slot == self.last_slot+1
        self.last_slot = slot
        self.state = "normal" if any(s != "unknown" for s in statuses.values()) else "unavailable"
        self.reason = "collecting_consecutive_points" if self.state == "normal" else "measurement_unavailable"
        if self.state == "normal" and sample.t < self.cooldown_until:
            self.reason = "recovery_cooldown"
        for key, status in statuses.items():
            self.counts[key] = ((self.counts[key]+1 if consecutive_slot else 1)
                                if status == "bad" and sample.t >= self.cooldown_until else 0)
        triggered = {key for key, count in self.counts.items() if count >= cfg.consecutive}
        if triggered:
            self.causes = triggered
            self.state, self.reason, self.bad_since = "mild", "five_abnormal_points", now
        return True

    def snapshot(self):
        return {"state": self.state, "reason": self.reason, "counts": dict(self.counts),
                "causes": sorted(self.causes), "opacity": self.opacity,
                "last": asdict(self.last) if self.last else None, "cooldown_until": self.cooldown_until}


class SamplingSchedule:
    """Claim at most one due slot; skip missed slots rather than catching up."""
    def __init__(self, interval_s=20.):
        self.interval_s = interval_s
        self.reset(0.)

    def reset(self, now, *, immediate=True):
        self.anchor = now if immediate else now+self.interval_s
        self.next_slot = 0

    @property
    def next_due(self):
        return self.anchor+self.next_slot*self.interval_s

    def claim(self, now):
        if now < self.next_due:
            return None
        slot = max(self.next_slot, int((now-self.anchor)//self.interval_s))
        self.next_slot = slot+1
        return slot
