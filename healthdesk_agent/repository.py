"""SQLite repository for normalized features, settings and auditable Agent runs."""

from __future__ import annotations

import json
import sqlite3
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Sequence

from .schemas import AgentFinalOutput, AgentThresholds, FeatureEnvelope, UserFeedback


SCHEMA = """
PRAGMA journal_mode=WAL;
CREATE TABLE IF NOT EXISTS feature_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    sensor_kind TEXT NOT NULL,
    sensor_id TEXT NOT NULL,
    observed_at TEXT NOT NULL,
    received_at TEXT NOT NULL,
    sequence INTEGER,
    quality TEXT NOT NULL,
    confidence REAL NOT NULL,
    payload_json TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS current_features (
    sensor_kind TEXT NOT NULL,
    sensor_id TEXT NOT NULL,
    event_id INTEGER NOT NULL,
    observed_at TEXT NOT NULL,
    received_at TEXT NOT NULL,
    sequence INTEGER,
    quality TEXT NOT NULL,
    confidence REAL NOT NULL,
    payload_json TEXT NOT NULL,
    PRIMARY KEY(sensor_kind, sensor_id)
);
CREATE TABLE IF NOT EXISTS agent_runs (
    trace_id TEXT PRIMARY KEY,
    created_at TEXT NOT NULL,
    task TEXT NOT NULL,
    output_json TEXT NOT NULL,
    trace_json TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value_json TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS user_feedback (
    feedback_id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL,
    observed_at TEXT NOT NULL,
    trigger TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_feature_kind_time ON feature_events(sensor_kind, observed_at);
CREATE INDEX IF NOT EXISTS idx_feedback_user_time ON user_feedback(user_id, observed_at);
"""


FEATURE_KINDS = {
    "ppg_vital",
    "environment",
    "posture",
    "activity_context",
    "sensor_health",
}


class AgentRepository:
    def __init__(self, db_path: str | Path = "data/healthdesk_agent.db") -> None:
        self.db_path = Path(db_path).resolve()
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._connection = sqlite3.connect(self.db_path, check_same_thread=False, timeout=10)
        self._connection.row_factory = sqlite3.Row
        with self._lock:
            self._connection.executescript(SCHEMA)
            self._connection.commit()

    def close(self) -> None:
        with self._lock:
            self._connection.close()

    def save_feature(self, feature: FeatureEnvelope) -> int:
        values = (
            feature.sensor_kind,
            feature.sensor_id,
            feature.observed_at.isoformat(),
            feature.received_at.isoformat(),
            feature.sequence,
            feature.quality,
            feature.confidence,
            json.dumps(feature.payload, ensure_ascii=False, separators=(",", ":")),
        )
        with self._lock:
            cursor = self._connection.execute(
                """INSERT INTO feature_events(
                    sensor_kind, sensor_id, observed_at, received_at, sequence,
                    quality, confidence, payload_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                values,
            )
            event_id = int(cursor.lastrowid)
            self._connection.execute(
                """INSERT INTO current_features(
                    sensor_kind, sensor_id, event_id, observed_at, received_at, sequence,
                    quality, confidence, payload_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(sensor_kind, sensor_id) DO UPDATE SET
                    event_id=excluded.event_id,
                    observed_at=excluded.observed_at,
                    received_at=excluded.received_at,
                    sequence=excluded.sequence,
                    quality=excluded.quality,
                    confidence=excluded.confidence,
                    payload_json=excluded.payload_json
                WHERE excluded.observed_at >= current_features.observed_at""",
                (values[0], values[1], event_id, *values[2:]),
            )
            self._connection.commit()
        return event_id

    @staticmethod
    def _row_to_feature(row: sqlite3.Row | None) -> dict[str, Any] | None:
        if row is None:
            return None
        value = dict(row)
        value["payload"] = json.loads(value.pop("payload_json"))
        return value

    def latest(self, sensor_kind: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._connection.execute(
                "SELECT * FROM current_features WHERE sensor_kind=? ORDER BY observed_at DESC LIMIT 1",
                (sensor_kind,),
            ).fetchone()
        return self._row_to_feature(row)

    def latest_before(
        self,
        sensor_kind: str,
        before: datetime,
    ) -> dict[str, Any] | None:
        if sensor_kind not in FEATURE_KINDS:
            raise ValueError(f"Unsupported sensor kind: {sensor_kind}")
        boundary = self._utc_iso(before)
        with self._lock:
            row = self._connection.execute(
                """SELECT * FROM feature_events
                   WHERE sensor_kind=? AND observed_at<?
                   ORDER BY observed_at DESC LIMIT 1""",
                (sensor_kind, boundary),
            ).fetchone()
        return self._row_to_feature(row)

    def feature_range(
        self,
        started_at: datetime,
        ended_at: datetime,
        sensor_kinds: Sequence[str] | None = None,
        *,
        limit: int = 100000,
    ) -> list[dict[str, Any]]:
        """Return trusted feature events in ascending event-time order."""

        start = self._utc_iso(started_at)
        end = self._utc_iso(ended_at)
        if end <= start:
            raise ValueError("ended_at must be after started_at")
        kinds = tuple(dict.fromkeys(sensor_kinds or ()))
        unsupported = set(kinds) - FEATURE_KINDS
        if unsupported:
            raise ValueError(f"Unsupported sensor kinds: {', '.join(sorted(unsupported))}")
        safe_limit = max(1, min(int(limit), 100000))
        parameters: list[Any] = [start, end]
        kind_clause = ""
        if kinds:
            kind_clause = f" AND sensor_kind IN ({','.join('?' for _ in kinds)})"
            parameters.extend(kinds)
        parameters.append(safe_limit)
        with self._lock:
            rows = self._connection.execute(
                f"""SELECT * FROM feature_events
                    WHERE observed_at>=? AND observed_at<?{kind_clause}
                    ORDER BY observed_at ASC, id ASC LIMIT ?""",
                tuple(parameters),
            ).fetchall()
        return [self._row_to_feature(row) for row in rows if row is not None]

    def current_features(self) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._connection.execute(
                "SELECT * FROM current_features ORDER BY sensor_kind, observed_at DESC"
            ).fetchall()
        return [self._row_to_feature(row) for row in rows if row is not None]

    def metric_history(self, metric: str, hours: float = 1.0, limit: int = 300) -> list[dict[str, Any]]:
        metric_map = {
            "heart_rate_bpm": ("ppg_vital", "heart_rate_bpm"),
            "rmssd_ms": ("ppg_vital", "rmssd_ms"),
            "temperature_c": ("environment", "temperature_c"),
            "humidity_percent": ("environment", "humidity_percent"),
            "posture_score": ("posture", "score"),
            "screen_distance_cm": ("posture", "screen_distance_cm"),
        }
        if metric not in metric_map:
            raise ValueError(f"Unsupported metric: {metric}")
        sensor_kind, key = metric_map[metric]
        since = (datetime.now(timezone.utc) - timedelta(hours=max(0.01, min(hours, 168)))).isoformat()
        safe_limit = max(1, min(int(limit), 2000))
        with self._lock:
            rows = self._connection.execute(
                """SELECT observed_at, sensor_id, quality, confidence, payload_json
                   FROM feature_events
                   WHERE sensor_kind=? AND observed_at>=?
                   ORDER BY observed_at DESC LIMIT ?""",
                (sensor_kind, since, safe_limit),
            ).fetchall()
        result = []
        for row in rows:
            payload = json.loads(row["payload_json"])
            if payload.get(key) is not None:
                result.append(
                    {
                        "observed_at": row["observed_at"],
                        "sensor_id": row["sensor_id"],
                        "value": payload[key],
                        "quality": row["quality"],
                        "confidence": row["confidence"],
                    }
                )
        return result

    def get_thresholds(self) -> AgentThresholds:
        with self._lock:
            row = self._connection.execute("SELECT value_json FROM settings WHERE key='thresholds'").fetchone()
        if not row:
            return AgentThresholds()
        return AgentThresholds.model_validate_json(row["value_json"])

    def set_thresholds(self, settings: AgentThresholds) -> None:
        now = datetime.now(timezone.utc).isoformat()
        with self._lock:
            self._connection.execute(
                """INSERT INTO settings(key, value_json, updated_at) VALUES ('thresholds', ?, ?)
                   ON CONFLICT(key) DO UPDATE SET value_json=excluded.value_json, updated_at=excluded.updated_at""",
                (settings.model_dump_json(), now),
            )
            self._connection.commit()

    def save_user_feedback(self, feedback: UserFeedback) -> str:
        observed_at = self._utc_iso(feedback.observed_at)
        payload = feedback.model_dump(mode="json")
        payload["observed_at"] = observed_at
        with self._lock:
            self._connection.execute(
                """INSERT INTO user_feedback(
                    feedback_id, user_id, observed_at, trigger, payload_json, created_at
                ) VALUES (?, ?, ?, ?, ?, ?)""",
                (
                    feedback.feedback_id,
                    feedback.user_id,
                    observed_at,
                    feedback.trigger,
                    json.dumps(payload, ensure_ascii=False, separators=(",", ":")),
                    datetime.now(timezone.utc).isoformat(),
                ),
            )
            self._connection.commit()
        return feedback.feedback_id

    def feedback_range(
        self,
        started_at: datetime,
        ended_at: datetime,
        *,
        user_id: str = "local-user",
        limit: int = 2000,
    ) -> list[dict[str, Any]]:
        start = self._utc_iso(started_at)
        end = self._utc_iso(ended_at)
        if end <= start:
            raise ValueError("ended_at must be after started_at")
        safe_limit = max(1, min(int(limit), 10000))
        with self._lock:
            rows = self._connection.execute(
                """SELECT payload_json FROM user_feedback
                   WHERE user_id=? AND observed_at>=? AND observed_at<?
                   ORDER BY observed_at ASC LIMIT ?""",
                (user_id, start, end, safe_limit),
            ).fetchall()
        return [json.loads(row["payload_json"]) for row in rows]

    def save_run(self, task: str, output: AgentFinalOutput, trace: list[dict[str, Any]]) -> None:
        with self._lock:
            self._connection.execute(
                "INSERT INTO agent_runs(trace_id, created_at, task, output_json, trace_json) VALUES (?, ?, ?, ?, ?)",
                (
                    output.trace_id,
                    datetime.now(timezone.utc).isoformat(),
                    task,
                    output.model_dump_json(),
                    json.dumps(trace, ensure_ascii=False, separators=(",", ":")),
                ),
            )
            self._connection.commit()

    def count(self, table: str) -> int:
        if table not in {
            "feature_events",
            "current_features",
            "agent_runs",
            "settings",
            "user_feedback",
        }:
            raise ValueError(f"Unsupported table: {table}")
        with self._lock:
            row = self._connection.execute(f"SELECT COUNT(*) AS count FROM {table}").fetchone()
        return int(row["count"])

    @staticmethod
    def _utc_iso(value: datetime) -> str:
        if value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc).isoformat()
