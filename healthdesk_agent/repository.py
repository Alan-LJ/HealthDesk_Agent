"""SQLite repository for normalized features, settings and auditable Agent runs."""

from __future__ import annotations

import json
import sqlite3
import threading
from hashlib import sha256
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Sequence
from uuid import uuid4

import numpy as np

from .schemas import (
    AgentFinalOutput,
    AgentThresholds,
    FeatureEnvelope,
    ReminderPolicy,
    RiskForecast,
    UserFeedback,
)


SCHEMA = """
PRAGMA journal_mode=WAL;
PRAGMA foreign_keys=ON;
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
CREATE TABLE IF NOT EXISTS conversation_threads (
    thread_key TEXT PRIMARY KEY,
    thread_id TEXT NOT NULL,
    user_id TEXT NOT NULL,
    title TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    archived INTEGER NOT NULL DEFAULT 0,
    UNIQUE(user_id, thread_id)
);
CREATE TABLE IF NOT EXISTS conversation_messages (
    row_id INTEGER PRIMARY KEY AUTOINCREMENT,
    message_id TEXT NOT NULL UNIQUE,
    thread_key TEXT NOT NULL REFERENCES conversation_threads(thread_key),
    thread_id TEXT NOT NULL,
    user_id TEXT NOT NULL,
    role TEXT NOT NULL CHECK(role IN ('system', 'user', 'assistant', 'tool')),
    content TEXT NOT NULL,
    token_count INTEGER NOT NULL DEFAULT 0,
    trace_id TEXT NOT NULL DEFAULT '',
    metadata_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS thread_summaries (
    thread_key TEXT PRIMARY KEY REFERENCES conversation_threads(thread_key),
    thread_id TEXT NOT NULL,
    user_id TEXT NOT NULL,
    version INTEGER NOT NULL DEFAULT 1,
    through_row_id INTEGER NOT NULL DEFAULT 0,
    token_count INTEGER NOT NULL DEFAULT 0,
    summary_json TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS memory_items (
    memory_id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL,
    memory_type TEXT NOT NULL CHECK(memory_type IN ('semantic', 'episodic', 'procedural')),
    canonical_key TEXT NOT NULL,
    content TEXT NOT NULL,
    importance REAL NOT NULL DEFAULT 0.5,
    confidence REAL NOT NULL DEFAULT 1.0,
    source_thread_id TEXT NOT NULL DEFAULT '',
    source_message_id TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    last_accessed_at TEXT,
    expires_at TEXT,
    UNIQUE(user_id, canonical_key)
);
CREATE TABLE IF NOT EXISTS memory_embeddings (
    memory_id TEXT PRIMARY KEY REFERENCES memory_items(memory_id) ON DELETE CASCADE,
    model TEXT NOT NULL,
    dimensions INTEGER NOT NULL,
    vector BLOB NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_feature_kind_time ON feature_events(sensor_kind, observed_at);
CREATE INDEX IF NOT EXISTS idx_feedback_user_time ON user_feedback(user_id, observed_at);
CREATE INDEX IF NOT EXISTS idx_threads_user_time ON conversation_threads(user_id, updated_at DESC);
CREATE INDEX IF NOT EXISTS idx_messages_thread_time ON conversation_messages(thread_key, row_id);
CREATE UNIQUE INDEX IF NOT EXISTS idx_messages_trace_role
    ON conversation_messages(trace_id, role) WHERE trace_id <> '';
CREATE INDEX IF NOT EXISTS idx_memories_user_time ON memory_items(user_id, updated_at DESC);
CREATE TABLE IF NOT EXISTS wellness_alerts (
    forecast_id TEXT PRIMARY KEY,
    emitted_at TEXT NOT NULL,
    break_priority TEXT NOT NULL,
    payload_json TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_wellness_alert_time ON wellness_alerts(emitted_at);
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

    @staticmethod
    def _thread_key(user_id: str, thread_id: str) -> str:
        raw = json.dumps([user_id, thread_id], ensure_ascii=False, separators=(",", ":"))
        return sha256(raw.encode("utf-8")).hexdigest()

    def ensure_conversation_thread(
        self,
        user_id: str,
        thread_id: str,
        *,
        title: str = "",
    ) -> dict[str, Any]:
        user_id = str(user_id).strip()
        thread_id = str(thread_id).strip()
        if not user_id or not thread_id:
            raise ValueError("user_id and thread_id are required")
        now = datetime.now(timezone.utc).isoformat()
        thread_key = self._thread_key(user_id, thread_id)
        with self._lock:
            self._connection.execute(
                """INSERT INTO conversation_threads(
                       thread_key, thread_id, user_id, title, created_at, updated_at
                   ) VALUES (?, ?, ?, ?, ?, ?)
                   ON CONFLICT(thread_key) DO UPDATE SET
                       title=CASE WHEN conversation_threads.title='' AND excluded.title<>''
                                  THEN excluded.title ELSE conversation_threads.title END,
                       updated_at=excluded.updated_at""",
                (thread_key, thread_id, user_id, title.strip()[:120], now, now),
            )
            self._connection.commit()
            row = self._connection.execute(
                "SELECT * FROM conversation_threads WHERE thread_key=?",
                (thread_key,),
            ).fetchone()
        return dict(row)

    def save_conversation_message(
        self,
        user_id: str,
        thread_id: str,
        role: str,
        content: str,
        *,
        token_count: int = 0,
        trace_id: str = "",
        metadata: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        if role not in {"system", "user", "assistant", "tool"}:
            raise ValueError(f"Unsupported conversation role: {role}")
        content = str(content).strip()
        if not content:
            raise ValueError("Conversation message content cannot be empty")
        thread = self.ensure_conversation_thread(
            user_id,
            thread_id,
            title=content[:80] if role == "user" else "",
        )
        now = datetime.now(timezone.utc).isoformat()
        message_id = uuid4().hex
        metadata_json = json.dumps(metadata or {}, ensure_ascii=False, separators=(",", ":"))
        with self._lock:
            if trace_id:
                existing = self._connection.execute(
                    "SELECT * FROM conversation_messages WHERE trace_id=? AND role=?",
                    (trace_id, role),
                ).fetchone()
                if existing is not None:
                    return self._conversation_row(existing)
            self._connection.execute(
                """INSERT INTO conversation_messages(
                       message_id, thread_key, thread_id, user_id, role, content,
                       token_count, trace_id, metadata_json, created_at
                   ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    message_id,
                    thread["thread_key"],
                    thread_id,
                    user_id,
                    role,
                    content,
                    max(0, int(token_count)),
                    trace_id,
                    metadata_json,
                    now,
                ),
            )
            self._connection.execute(
                "UPDATE conversation_threads SET updated_at=? WHERE thread_key=?",
                (now, thread["thread_key"]),
            )
            self._connection.commit()
            row = self._connection.execute(
                "SELECT * FROM conversation_messages WHERE message_id=?",
                (message_id,),
            ).fetchone()
        return self._conversation_row(row)

    @staticmethod
    def _conversation_row(row: sqlite3.Row) -> dict[str, Any]:
        value = dict(row)
        value["metadata"] = json.loads(value.pop("metadata_json") or "{}")
        value.pop("thread_key", None)
        return value

    def conversation_messages(
        self,
        user_id: str,
        thread_id: str,
        *,
        limit: int = 500,
    ) -> list[dict[str, Any]]:
        safe_limit = max(1, min(int(limit), 10_000))
        thread_key = self._thread_key(user_id, thread_id)
        with self._lock:
            rows = self._connection.execute(
                """SELECT * FROM (
                       SELECT * FROM conversation_messages
                       WHERE thread_key=? ORDER BY row_id DESC LIMIT ?
                   ) ORDER BY row_id ASC""",
                (thread_key, safe_limit),
            ).fetchall()
        return [self._conversation_row(row) for row in rows]

    def conversation_message_page(
        self,
        user_id: str,
        thread_id: str,
        *,
        limit: int = 50,
        before_row_id: int | None = None,
        after_row_id: int | None = None,
        newest_first: bool = True,
    ) -> list[dict[str, Any]]:
        """Read one cursor-bounded page without materializing the whole thread.

        Both row bounds are exclusive.  ``row_id`` is used instead of timestamps
        so messages with the same creation time cannot be skipped or duplicated.
        """

        safe_limit = max(1, min(int(limit), 500))
        clauses = ["thread_key=?"]
        parameters: list[Any] = [self._thread_key(user_id, thread_id)]
        if before_row_id is not None:
            clauses.append("row_id<?")
            parameters.append(max(1, int(before_row_id)))
        if after_row_id is not None:
            clauses.append("row_id>?")
            parameters.append(max(0, int(after_row_id)))
        parameters.append(safe_limit)
        direction = "DESC" if newest_first else "ASC"
        with self._lock:
            rows = self._connection.execute(
                f"""SELECT * FROM conversation_messages
                    WHERE {' AND '.join(clauses)}
                    ORDER BY row_id {direction} LIMIT ?""",
                tuple(parameters),
            ).fetchall()
        return [self._conversation_row(row) for row in rows]

    def conversation_threads(
        self,
        user_id: str,
        *,
        include_archived: bool = False,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        clause = "" if include_archived else " AND archived=0"
        with self._lock:
            rows = self._connection.execute(
                f"""SELECT thread_id, user_id, title, created_at, updated_at, archived
                    FROM conversation_threads WHERE user_id=?{clause}
                    ORDER BY updated_at DESC LIMIT ?""",
                (user_id, max(1, min(int(limit), 1000))),
            ).fetchall()
        return [dict(row) for row in rows]

    def get_thread_summary(self, user_id: str, thread_id: str) -> dict[str, Any] | None:
        thread_key = self._thread_key(user_id, thread_id)
        with self._lock:
            row = self._connection.execute(
                "SELECT * FROM thread_summaries WHERE thread_key=?",
                (thread_key,),
            ).fetchone()
        if row is None:
            return None
        value = dict(row)
        value["summary"] = json.loads(value.pop("summary_json"))
        value.pop("thread_key", None)
        return value

    def save_thread_summary(
        self,
        user_id: str,
        thread_id: str,
        summary: dict[str, Any],
        *,
        through_row_id: int,
    ) -> dict[str, Any]:
        thread = self.ensure_conversation_thread(user_id, thread_id)
        encoded = json.dumps(summary, ensure_ascii=False, separators=(",", ":"))
        token_count = max(1, len(encoded) // 3)
        now = datetime.now(timezone.utc).isoformat()
        with self._lock:
            self._connection.execute(
                """INSERT INTO thread_summaries(
                       thread_key, thread_id, user_id, version, through_row_id,
                       token_count, summary_json, updated_at
                   ) VALUES (?, ?, ?, 1, ?, ?, ?, ?)
                   ON CONFLICT(thread_key) DO UPDATE SET
                       version=thread_summaries.version+1,
                       through_row_id=excluded.through_row_id,
                       token_count=excluded.token_count,
                       summary_json=excluded.summary_json,
                       updated_at=excluded.updated_at""",
                (
                    thread["thread_key"],
                    thread_id,
                    user_id,
                    int(through_row_id),
                    token_count,
                    encoded,
                    now,
                ),
            )
            self._connection.commit()
        return self.get_thread_summary(user_id, thread_id) or {}

    def upsert_memory(
        self,
        *,
        user_id: str,
        memory_type: str,
        canonical_key: str,
        content: str,
        importance: float,
        confidence: float,
        source_thread_id: str,
        source_message_id: str,
        expires_at: str | None = None,
    ) -> dict[str, Any]:
        if memory_type not in {"semantic", "episodic", "procedural"}:
            raise ValueError(f"Unsupported memory type: {memory_type}")
        now = datetime.now(timezone.utc).isoformat()
        memory_id = uuid4().hex
        with self._lock:
            self._connection.execute(
                """INSERT INTO memory_items(
                       memory_id, user_id, memory_type, canonical_key, content,
                       importance, confidence, source_thread_id, source_message_id,
                       created_at, updated_at, expires_at
                   ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                   ON CONFLICT(user_id, canonical_key) DO UPDATE SET
                       memory_type=excluded.memory_type,
                       content=excluded.content,
                       importance=max(memory_items.importance, excluded.importance),
                       confidence=excluded.confidence,
                       source_thread_id=excluded.source_thread_id,
                       source_message_id=excluded.source_message_id,
                       updated_at=excluded.updated_at,
                       expires_at=excluded.expires_at""",
                (
                    memory_id,
                    user_id,
                    memory_type,
                    canonical_key,
                    content,
                    max(0.0, min(float(importance), 1.0)),
                    max(0.0, min(float(confidence), 1.0)),
                    source_thread_id,
                    source_message_id,
                    now,
                    now,
                    expires_at,
                ),
            )
            self._connection.commit()
            row = self._connection.execute(
                "SELECT * FROM memory_items WHERE user_id=? AND canonical_key=?",
                (user_id, canonical_key),
            ).fetchone()
        return dict(row)

    def save_memory_embedding(self, memory_id: str, model: str, vector: np.ndarray) -> None:
        value = np.asarray(vector, dtype=np.float32)
        with self._lock:
            self._connection.execute(
                """INSERT INTO memory_embeddings(memory_id, model, dimensions, vector, updated_at)
                   VALUES (?, ?, ?, ?, ?)
                   ON CONFLICT(memory_id) DO UPDATE SET
                       model=excluded.model,
                       dimensions=excluded.dimensions,
                       vector=excluded.vector,
                       updated_at=excluded.updated_at""",
                (
                    memory_id,
                    model,
                    int(value.size),
                    value.tobytes(),
                    datetime.now(timezone.utc).isoformat(),
                ),
            )
            self._connection.commit()

    def user_memories(self, user_id: str, *, limit: int = 1000) -> list[dict[str, Any]]:
        now = datetime.now(timezone.utc).isoformat()
        with self._lock:
            rows = self._connection.execute(
                """SELECT m.*, e.model AS embedding_model,
                          e.dimensions AS embedding_dimensions, e.vector
                   FROM memory_items m LEFT JOIN memory_embeddings e USING(memory_id)
                   WHERE m.user_id=? AND (m.expires_at IS NULL OR m.expires_at>?)
                   ORDER BY m.importance DESC, m.updated_at DESC LIMIT ?""",
                (user_id, now, max(1, min(int(limit), 10_000))),
            ).fetchall()
        result = []
        for row in rows:
            value = dict(row)
            blob = value.pop("vector", None)
            dimensions = value.get("embedding_dimensions")
            value["embedding"] = (
                np.frombuffer(blob, dtype=np.float32, count=int(dimensions)).copy()
                if blob is not None and dimensions
                else None
            )
            result.append(value)
        return result

    def touch_memories(self, memory_ids: list[str]) -> None:
        if not memory_ids:
            return
        placeholders = ",".join("?" for _ in memory_ids)
        with self._lock:
            self._connection.execute(
                f"UPDATE memory_items SET last_accessed_at=? WHERE memory_id IN ({placeholders})",
                (datetime.now(timezone.utc).isoformat(), *memory_ids),
            )
            self._connection.commit()

    def delete_memory(self, user_id: str, memory_id: str) -> bool:
        with self._lock:
            cursor = self._connection.execute(
                "DELETE FROM memory_items WHERE user_id=? AND memory_id=?",
                (user_id, memory_id),
            )
            self._connection.commit()
        return bool(cursor.rowcount)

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

    def get_reminder_policy(self) -> ReminderPolicy:
        with self._lock:
            row = self._connection.execute(
                "SELECT value_json FROM settings WHERE key='reminder_policy'"
            ).fetchone()
        if not row:
            return ReminderPolicy()
        return ReminderPolicy.model_validate_json(row["value_json"])

    def set_reminder_policy(self, policy: ReminderPolicy) -> None:
        now = datetime.now(timezone.utc).isoformat()
        with self._lock:
            self._connection.execute(
                """INSERT INTO settings(key, value_json, updated_at)
                   VALUES ('reminder_policy', ?, ?)
                   ON CONFLICT(key) DO UPDATE SET
                       value_json=excluded.value_json,
                       updated_at=excluded.updated_at""",
                (policy.model_dump_json(), now),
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

    def save_wellness_alert(self, forecast: RiskForecast) -> str:
        """Persist an emitted high-priority decision so cooldown survives restarts."""

        emitted_at = self._utc_iso(forecast.window_end)
        payload = forecast.model_dump(mode="json")
        with self._lock:
            self._connection.execute(
                """INSERT INTO wellness_alerts(
                    forecast_id, emitted_at, break_priority, payload_json
                ) VALUES (?, ?, ?, ?)""",
                (
                    forecast.forecast_id,
                    emitted_at,
                    forecast.break_priority.status,
                    json.dumps(payload, ensure_ascii=False, separators=(",", ":")),
                ),
            )
            self._connection.commit()
        return forecast.forecast_id

    def last_wellness_alert(self) -> dict[str, Any] | None:
        with self._lock:
            row = self._connection.execute(
                """SELECT forecast_id, emitted_at, break_priority, payload_json
                   FROM wellness_alerts ORDER BY emitted_at DESC LIMIT 1"""
            ).fetchone()
        if row is None:
            return None
        value = dict(row)
        value["payload"] = json.loads(value.pop("payload_json"))
        return value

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
            "conversation_threads",
            "conversation_messages",
            "thread_summaries",
            "memory_items",
            "memory_embeddings",
            "wellness_alerts",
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
