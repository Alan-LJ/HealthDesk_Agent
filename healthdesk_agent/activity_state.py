"""Local, privacy-preserving tracking for Xiao Ling's declared user state.

The desktop pet records only a state label and timestamps.  It does not infer
what the user is doing and it does not store screenshots or camera frames.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from typing import Any, Mapping

from .schemas import FeatureEnvelope


BEIJING_TIME = timezone(timedelta(hours=8), name="Asia/Shanghai")
ACTIVITY_LABELS = {
    "work": "工作",
    "rest": "休息",
    "exercise": "运动",
    "meal": "吃饭",
}
LEGACY_ACTIVITY_ALIASES = {
    "study": "work",
    "basketball": "exercise",
}


def normalize_activity_state(value: Any, default: str = "work") -> str:
    candidate = str(value or "").strip().lower()
    candidate = LEGACY_ACTIVITY_ALIASES.get(candidate, candidate)
    return candidate if candidate in ACTIVITY_LABELS else default


def format_activity_duration(seconds: float | int) -> str:
    total = max(0, int(round(float(seconds))))
    hours, remainder = divmod(total, 3600)
    minutes, secs = divmod(remainder, 60)
    if hours:
        return f"{hours} 小时 {minutes} 分"
    if minutes:
        return f"{minutes} 分 {secs} 秒"
    return f"{secs} 秒"


def _aware(value: datetime | None) -> datetime:
    current = value or datetime.now(BEIJING_TIME)
    if current.tzinfo is None:
        return current.replace(tzinfo=BEIJING_TIME)
    return current.astimezone(BEIJING_TIME)


def _parse_timestamp(value: Any) -> datetime | None:
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    return _aware(parsed)


def _atomic_json_write(path: Path, payload: Mapping[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    temporary.replace(path)


@dataclass(frozen=True, slots=True)
class ActivitySnapshot:
    day: date
    current_state: str
    current_label: str
    current_started_at: datetime
    current_seconds: int
    state_seconds: dict[str, int]
    transition_counts: dict[str, int]
    intervals: tuple[dict[str, Any], ...]


class ActivityStateTracker:
    """Persist one mutually-exclusive activity state and daily intervals.

    ``latest.json`` acts as a lightweight crash journal.  A periodic checkpoint
    advances ``last_checkpoint_at`` without fragmenting the visible timeline.
    After an unexpected stop, only the interval up to that checkpoint is
    recovered, so application downtime is never counted as user activity.
    """

    SCHEMA_VERSION = 1

    def __init__(self, directory: str | Path):
        self.directory = Path(directory)
        self.daily_directory = self.directory / "daily"
        self.latest_path = self.directory / "latest.json"
        self.state = "work"
        now = datetime.now(BEIJING_TIME)
        self.started_at = now
        self.last_checkpoint_at = now
        self._running = False

    def start(
        self,
        preferred_state: str | None = None,
        at: datetime | None = None,
    ) -> str:
        now = _aware(at)
        latest = self._read_json(self.latest_path, {})
        stored_state = normalize_activity_state(latest.get("state"))
        state = normalize_activity_state(preferred_state, stored_state)

        if bool(latest.get("active")):
            previous_start = _parse_timestamp(latest.get("started_at"))
            checkpoint = _parse_timestamp(latest.get("last_checkpoint_at"))
            if (
                previous_start is not None
                and checkpoint is not None
                and checkpoint > previous_start
                and checkpoint <= now
            ):
                self._record_interval(
                    previous_start,
                    checkpoint,
                    stored_state,
                    source="crash_recovery",
                    count_transition=False,
                )

        self.state = state
        self.started_at = now
        self.last_checkpoint_at = now
        self._running = True
        self._write_latest(active=True)
        return state

    def switch(self, state: str, at: datetime | None = None) -> bool:
        new_state = normalize_activity_state(state)
        now = _aware(at)
        if not self._running:
            self.start(new_state, now)
            return True
        if new_state == self.state:
            self.checkpoint(now)
            return False
        self._record_interval(
            self.started_at,
            now,
            self.state,
            source="manual_switch",
            count_transition=False,
        )
        self.state = new_state
        self.started_at = now
        self.last_checkpoint_at = now
        self._write_latest(active=True)
        self._increment_transition(now.date(), new_state)
        return True

    def checkpoint(self, at: datetime | None = None) -> None:
        if not self._running:
            return
        now = _aware(at)
        if now < self.started_at:
            return
        self.last_checkpoint_at = now
        self._write_latest(active=True)

    def close(self, at: datetime | None = None) -> None:
        if not self._running:
            return
        now = _aware(at)
        self._record_interval(
            self.started_at,
            now,
            self.state,
            source="session_close",
            count_transition=False,
        )
        self.last_checkpoint_at = now
        self._running = False
        self._write_latest(active=False, ended_at=now)

    def snapshot(
        self,
        day: date | None = None,
        as_of: datetime | None = None,
    ) -> ActivitySnapshot:
        now = _aware(as_of)
        target_day = day or now.date()
        payload = self._read_day(target_day)
        totals = {
            state: max(0.0, float(payload["state_seconds"].get(state, 0.0)))
            for state in ACTIVITY_LABELS
        }
        intervals = list(payload["intervals"])
        current_seconds = 0
        if self._running and now >= self.started_at:
            current_seconds = int(
                round(self._seconds_on_day(self.started_at, now, target_day))
            )
            totals[self.state] += current_seconds
        return ActivitySnapshot(
            day=target_day,
            current_state=self.state,
            current_label=ACTIVITY_LABELS[self.state],
            current_started_at=self.started_at,
            current_seconds=current_seconds,
            state_seconds={
                state: max(0, int(round(seconds)))
                for state, seconds in totals.items()
            },
            transition_counts={
                state: max(0, int(payload["transition_counts"].get(state, 0)))
                for state in ACTIVITY_LABELS
            },
            intervals=tuple(intervals),
        )

    def _record_interval(
        self,
        started_at: datetime,
        ended_at: datetime,
        state: str,
        *,
        source: str,
        count_transition: bool,
    ) -> None:
        start = _aware(started_at)
        end = _aware(ended_at)
        if end <= start:
            return
        cursor = start
        first_segment = True
        while cursor.date() < end.date():
            boundary = datetime.combine(
                cursor.date() + timedelta(days=1),
                time.min,
                tzinfo=BEIJING_TIME,
            )
            self._record_segment(
                cursor,
                boundary,
                state,
                source,
                count_transition and first_segment,
            )
            cursor = boundary
            first_segment = False
        self._record_segment(
            cursor,
            end,
            state,
            source,
            count_transition and first_segment,
        )

    def _record_segment(
        self,
        started_at: datetime,
        ended_at: datetime,
        state: str,
        source: str,
        count_transition: bool,
    ) -> None:
        seconds = max(0.0, (ended_at - started_at).total_seconds())
        if seconds <= 0:
            return
        payload = self._read_day(started_at.date())
        payload["state_seconds"][state] = (
            float(payload["state_seconds"].get(state, 0.0)) + seconds
        )
        if count_transition:
            payload["transition_counts"][state] = (
                int(payload["transition_counts"].get(state, 0)) + 1
            )
        payload["intervals"].append(
            {
                "state": state,
                "label": ACTIVITY_LABELS[state],
                "started_at": started_at.isoformat(timespec="seconds"),
                "ended_at": ended_at.isoformat(timespec="seconds"),
                "seconds": round(seconds, 3),
                "source": source,
            }
        )
        payload["updated_at"] = datetime.now(BEIJING_TIME).isoformat(
            timespec="seconds"
        )
        _atomic_json_write(self._day_path(started_at.date()), payload)

    def _increment_transition(self, day: date, state: str) -> None:
        payload = self._read_day(day)
        payload["transition_counts"][state] = (
            int(payload["transition_counts"].get(state, 0)) + 1
        )
        payload["updated_at"] = datetime.now(BEIJING_TIME).isoformat(
            timespec="seconds"
        )
        _atomic_json_write(self._day_path(day), payload)

    def _write_latest(
        self,
        *,
        active: bool,
        ended_at: datetime | None = None,
    ) -> None:
        payload: dict[str, Any] = {
            "schema_version": self.SCHEMA_VERSION,
            "active": active,
            "state": self.state,
            "label": ACTIVITY_LABELS[self.state],
            "started_at": self.started_at.isoformat(timespec="seconds"),
            "last_checkpoint_at": self.last_checkpoint_at.isoformat(
                timespec="seconds"
            ),
        }
        if ended_at is not None:
            payload["ended_at"] = ended_at.isoformat(timespec="seconds")
        _atomic_json_write(self.latest_path, payload)

    def _day_path(self, day: date) -> Path:
        return self.daily_directory / f"{day.isoformat()}.json"

    def _read_day(self, day: date) -> dict[str, Any]:
        empty = {
            "schema_version": self.SCHEMA_VERSION,
            "day": day.isoformat(),
            "timezone": "Asia/Shanghai",
            "state_seconds": {state: 0.0 for state in ACTIVITY_LABELS},
            "transition_counts": {state: 0 for state in ACTIVITY_LABELS},
            "intervals": [],
            "updated_at": None,
        }
        payload = self._read_json(self._day_path(day), empty)
        if not isinstance(payload.get("state_seconds"), dict):
            payload["state_seconds"] = dict(empty["state_seconds"])
        if not isinstance(payload.get("transition_counts"), dict):
            payload["transition_counts"] = dict(empty["transition_counts"])
        if not isinstance(payload.get("intervals"), list):
            payload["intervals"] = []
        return payload

    @staticmethod
    def _read_json(path: Path, fallback: dict[str, Any]) -> dict[str, Any]:
        if not path.exists():
            return dict(fallback)
        try:
            value = json.loads(path.read_text(encoding="utf-8"))
            return value if isinstance(value, dict) else dict(fallback)
        except (OSError, ValueError, TypeError):
            return dict(fallback)

    @staticmethod
    def _seconds_on_day(
        started_at: datetime,
        ended_at: datetime,
        day: date,
    ) -> float:
        day_start = datetime.combine(day, time.min, tzinfo=BEIJING_TIME)
        day_end = day_start + timedelta(days=1)
        clipped_start = max(started_at, day_start)
        clipped_end = min(ended_at, day_end)
        if clipped_end <= clipped_start:
            return 0.0
        return (clipped_end - clipped_start).total_seconds()


def activity_context_feature(
    snapshot: ActivitySnapshot,
    *,
    observed_at: datetime | None = None,
    user_id: str = "local-user",
) -> FeatureEnvelope:
    """Convert the local tracker snapshot into the shared trusted contract."""

    current = _aware(observed_at)
    last_rest_ended_at: datetime | None = None
    for interval in reversed(snapshot.intervals):
        if interval.get("state") != "rest":
            continue
        last_rest_ended_at = _parse_timestamp(interval.get("ended_at"))
        if last_rest_ended_at is not None:
            break
    if snapshot.current_state == "rest":
        time_since_last_rest_sec: float | None = 0.0
    elif last_rest_ended_at is not None:
        time_since_last_rest_sec = max(
            0.0,
            (current - last_rest_ended_at).total_seconds(),
        )
    else:
        time_since_last_rest_sec = None

    started_at = _aware(snapshot.current_started_at)
    state_elapsed_sec = max(0.0, (current - started_at).total_seconds())
    session_id = f"{snapshot.current_state}:{started_at.isoformat(timespec='seconds')}"
    payload = {
        "source": "desktop_pet_declared",
        "user_id": user_id,
        "activity_state": snapshot.current_state,
        "activity_label": snapshot.current_label,
        "session_id": session_id,
        "state_started_at": started_at,
        "state_elapsed_sec": state_elapsed_sec,
        "continuous_work_sec": (
            state_elapsed_sec if snapshot.current_state == "work" else 0
        ),
        "time_since_last_rest_sec": time_since_last_rest_sec,
        "last_rest_ended_at": last_rest_ended_at,
        "work_seconds_today": snapshot.state_seconds["work"],
        "rest_seconds_today": snapshot.state_seconds["rest"],
        "exercise_seconds_today": snapshot.state_seconds["exercise"],
        "meal_seconds_today": snapshot.state_seconds["meal"],
        "user_declared": True,
        "last_update_time": current.astimezone(timezone.utc).isoformat(),
    }
    return FeatureEnvelope(
        sensor_id=f"desktop-pet-activity:{user_id}",
        sensor_kind="activity_context",
        observed_at=current,
        quality="high",
        confidence=1.0,
        payload=payload,
    )
