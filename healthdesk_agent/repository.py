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
    AgentTraceEvent,
    AgentThresholds,
    FeatureEnvelope,
    MemoryDecisionOutcome,
    NormalizedMemorySignal,
    ReminderCandidate,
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
CREATE TABLE IF NOT EXISTS agent_trace_events (
    trace_id TEXT NOT NULL,
    sequence INTEGER NOT NULL,
    recorded_at TEXT NOT NULL,
    node TEXT NOT NULL,
    status TEXT NOT NULL,
    elapsed_ms INTEGER NOT NULL DEFAULT 0,
    event_json TEXT NOT NULL,
    PRIMARY KEY(trace_id, sequence)
);
CREATE TABLE IF NOT EXISTS agent_effects (
    idempotency_key TEXT PRIMARY KEY,
    trace_id TEXT NOT NULL,
    effect_type TEXT NOT NULL,
    candidate_id TEXT,
    cooldown_key TEXT,
    status TEXT NOT NULL CHECK(status IN ('reserved', 'completed', 'failed', 'blocked')),
    payload_json TEXT NOT NULL,
    result_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL,
    completed_at TEXT
);
CREATE TABLE IF NOT EXISTS reminder_decisions (
    decision_id TEXT PRIMARY KEY,
    candidate_id TEXT NOT NULL,
    trace_id TEXT NOT NULL,
    action TEXT NOT NULL CHECK(action IN ('notify_now', 'defer', 'suppress')),
    rationale TEXT NOT NULL DEFAULT '',
    defer_until TEXT,
    status TEXT NOT NULL CHECK(status IN ('pending', 'completed', 'cancelled', 'expired')),
    payload_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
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
CREATE TABLE IF NOT EXISTS memory_mentions (
    mention_id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL,
    canonical_key TEXT NOT NULL,
    category TEXT NOT NULL,
    canonical_entity TEXT NOT NULL,
    value_json TEXT NOT NULL DEFAULT 'null',
    polarity TEXT NOT NULL CHECK(polarity IN ('positive', 'negative')),
    signal_kind TEXT NOT NULL,
    temporal_scope TEXT NOT NULL,
    sensitivity TEXT NOT NULL CHECK(sensitivity IN ('normal', 'health_sensitive')),
    weight REAL NOT NULL,
    confidence REAL NOT NULL,
    evidence_text TEXT NOT NULL,
    source_thread_id TEXT NOT NULL,
    source_message_id TEXT NOT NULL,
    extractor TEXT NOT NULL,
    ruleset_version TEXT NOT NULL,
    observed_at TEXT NOT NULL,
    created_at TEXT NOT NULL,
    UNIQUE(user_id, source_message_id, canonical_key, polarity, signal_kind)
);
CREATE TABLE IF NOT EXISTS profile_items (
    profile_item_id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL,
    canonical_key TEXT NOT NULL,
    category TEXT NOT NULL,
    canonical_entity TEXT NOT NULL,
    value_json TEXT NOT NULL DEFAULT 'null',
    polarity TEXT NOT NULL CHECK(polarity IN ('positive', 'negative')),
    sensitivity TEXT NOT NULL CHECK(sensitivity IN ('normal', 'health_sensitive')),
    status TEXT NOT NULL CHECK(status IN ('active', 'contested', 'superseded', 'deleted')),
    inference_level TEXT NOT NULL CHECK(inference_level IN ('explicit', 'inferred')),
    score REAL NOT NULL DEFAULT 0,
    confidence REAL NOT NULL DEFAULT 0,
    explicit_count INTEGER NOT NULL DEFAULT 0,
    mention_count INTEGER NOT NULL DEFAULT 0,
    question_count INTEGER NOT NULL DEFAULT 0,
    positive_count INTEGER NOT NULL DEFAULT 0,
    negative_count INTEGER NOT NULL DEFAULT 0,
    distinct_day_count INTEGER NOT NULL DEFAULT 0,
    first_seen_at TEXT NOT NULL,
    last_seen_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    superseded_by_profile_id TEXT
);
CREATE TABLE IF NOT EXISTS memory_relations (
    relation_id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL,
    source_canonical_key TEXT NOT NULL,
    target_canonical_entity TEXT NOT NULL,
    relation_type TEXT NOT NULL CHECK(relation_type IN ('injury_cause_activity', 'related_to')),
    evidence_text TEXT NOT NULL,
    source_message_id TEXT NOT NULL,
    confidence REAL NOT NULL,
    created_at TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'active',
    inference_level TEXT NOT NULL DEFAULT 'explicit',
    updated_at TEXT NOT NULL DEFAULT '',
    superseded_by_relation_id TEXT,
    UNIQUE(
        user_id,
        source_canonical_key,
        target_canonical_entity,
        relation_type,
        source_message_id
    )
);
CREATE TABLE IF NOT EXISTS memory_deletions (
    user_id TEXT NOT NULL,
    canonical_key_hash TEXT NOT NULL,
    deleted_at TEXT NOT NULL,
    PRIMARY KEY(user_id, canonical_key_hash)
);
CREATE TABLE IF NOT EXISTS memory_backfill_runs (
    run_id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL,
    thread_id TEXT,
    cutoff_row_id INTEGER NOT NULL DEFAULT 0,
    ruleset_version TEXT NOT NULL,
    status TEXT NOT NULL CHECK(status IN ('previewed', 'committed', 'cancelled')),
    created_at TEXT NOT NULL,
    committed_at TEXT
);
CREATE TABLE IF NOT EXISTS memory_backfill_candidates (
    candidate_id TEXT PRIMARY KEY,
    run_id TEXT NOT NULL REFERENCES memory_backfill_runs(run_id) ON DELETE CASCADE,
    user_id TEXT NOT NULL,
    source_thread_id TEXT NOT NULL,
    source_message_id TEXT NOT NULL,
    canonical_key TEXT NOT NULL,
    candidate_json TEXT NOT NULL,
    conflict TEXT,
    committed INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    UNIQUE(run_id, source_message_id, canonical_key)
);
CREATE TABLE IF NOT EXISTS kg_nodes (
    node_id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL,
    node_type TEXT NOT NULL,
    canonical_entity TEXT NOT NULL,
    label TEXT NOT NULL,
    properties_json TEXT NOT NULL DEFAULT '{}',
    sensitivity TEXT NOT NULL CHECK(sensitivity IN ('normal', 'health_sensitive')),
    status TEXT NOT NULL CHECK(status IN ('active', 'contested', 'superseded', 'deleted')),
    inference_level TEXT NOT NULL CHECK(inference_level IN ('explicit', 'inferred')),
    confidence REAL NOT NULL DEFAULT 1,
    first_seen_at TEXT NOT NULL,
    last_seen_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE(user_id, node_type, canonical_entity)
);
CREATE TABLE IF NOT EXISTS kg_edges (
    edge_id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL,
    source_node_id TEXT NOT NULL REFERENCES kg_nodes(node_id) ON DELETE CASCADE,
    target_node_id TEXT NOT NULL REFERENCES kg_nodes(node_id) ON DELETE CASCADE,
    relation_type TEXT NOT NULL,
    source_profile_item_id TEXT,
    source_relation_id TEXT,
    properties_json TEXT NOT NULL DEFAULT '{}',
    sensitivity TEXT NOT NULL CHECK(sensitivity IN ('normal', 'health_sensitive')),
    status TEXT NOT NULL CHECK(status IN ('active', 'contested', 'superseded', 'deleted')),
    inference_level TEXT NOT NULL CHECK(inference_level IN ('explicit', 'inferred')),
    confidence REAL NOT NULL DEFAULT 1,
    first_seen_at TEXT NOT NULL,
    last_seen_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    superseded_by_edge_id TEXT,
    UNIQUE(user_id, source_node_id, target_node_id, relation_type, source_profile_item_id, source_relation_id)
);
CREATE TABLE IF NOT EXISTS kg_evidence (
    evidence_id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL,
    subject_kind TEXT NOT NULL CHECK(subject_kind IN ('node', 'edge')),
    subject_id TEXT NOT NULL,
    mention_id TEXT,
    source_kind TEXT NOT NULL CHECK(source_kind IN ('conversation', 'user_edit', 'backfill')),
    source_thread_id TEXT,
    source_message_id TEXT,
    evidence_text TEXT NOT NULL,
    extractor TEXT NOT NULL,
    ruleset_version TEXT NOT NULL,
    confidence REAL NOT NULL DEFAULT 1,
    observed_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS profile_change_events (
    event_id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL,
    target_kind TEXT NOT NULL CHECK(target_kind IN ('node', 'edge', 'profile')),
    target_id TEXT NOT NULL DEFAULT '',
    action TEXT NOT NULL,
    before_json TEXT NOT NULL DEFAULT '{}',
    after_json TEXT NOT NULL DEFAULT '{}',
    source_kind TEXT NOT NULL CHECK(source_kind IN ('conversation', 'user_edit', 'backfill', 'projection')),
    source_message_id TEXT,
    status TEXT NOT NULL CHECK(status IN ('stored', 'skipped', 'failed')),
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS memory_semantic_reviews (
    review_id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL,
    source_thread_id TEXT NOT NULL,
    source_message_id TEXT NOT NULL,
    candidate_hash TEXT NOT NULL,
    initial_category TEXT NOT NULL,
    final_category TEXT,
    entity TEXT NOT NULL,
    tier TEXT NOT NULL,
    decision TEXT NOT NULL,
    confidence REAL NOT NULL,
    reason_code TEXT NOT NULL,
    runtime TEXT NOT NULL,
    status TEXT NOT NULL CHECK(status IN ('accepted', 'rejected', 'clarification')),
    created_at TEXT NOT NULL,
    UNIQUE(user_id, source_message_id, candidate_hash)
);
CREATE TABLE IF NOT EXISTS kg_projection_state (
    user_id TEXT PRIMARY KEY,
    projection_version TEXT NOT NULL,
    ruleset_version TEXT NOT NULL,
    rebuilt_at TEXT NOT NULL,
    node_count INTEGER NOT NULL DEFAULT 0,
    edge_count INTEGER NOT NULL DEFAULT 0,
    evidence_count INTEGER NOT NULL DEFAULT 0,
    consistency_digest TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS kg_layout_preferences (
    user_id TEXT NOT NULL,
    node_id TEXT NOT NULL,
    x REAL NOT NULL,
    y REAL NOT NULL,
    pinned INTEGER NOT NULL DEFAULT 0,
    updated_at TEXT NOT NULL,
    PRIMARY KEY(user_id, node_id)
);
CREATE INDEX IF NOT EXISTS idx_feature_kind_time ON feature_events(sensor_kind, observed_at);
CREATE INDEX IF NOT EXISTS idx_trace_events_trace ON agent_trace_events(trace_id, sequence);
CREATE INDEX IF NOT EXISTS idx_effects_cooldown ON agent_effects(cooldown_key, completed_at DESC);
CREATE INDEX IF NOT EXISTS idx_reminder_due ON reminder_decisions(status, defer_until);
CREATE INDEX IF NOT EXISTS idx_reminder_candidate ON reminder_decisions(candidate_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_feedback_user_time ON user_feedback(user_id, observed_at);
CREATE INDEX IF NOT EXISTS idx_threads_user_time ON conversation_threads(user_id, updated_at DESC);
CREATE INDEX IF NOT EXISTS idx_messages_thread_time ON conversation_messages(thread_key, row_id);
CREATE UNIQUE INDEX IF NOT EXISTS idx_messages_trace_role
    ON conversation_messages(trace_id, role) WHERE trace_id <> '';
CREATE INDEX IF NOT EXISTS idx_memories_user_time ON memory_items(user_id, updated_at DESC);
CREATE INDEX IF NOT EXISTS idx_mentions_user_key ON memory_mentions(user_id, canonical_key, observed_at);
CREATE INDEX IF NOT EXISTS idx_mentions_source ON memory_mentions(user_id, source_message_id);
CREATE INDEX IF NOT EXISTS idx_profile_user_status ON profile_items(user_id, status, updated_at DESC);
CREATE UNIQUE INDEX IF NOT EXISTS idx_profile_current
    ON profile_items(user_id, canonical_key) WHERE status IN ('active', 'contested');
CREATE INDEX IF NOT EXISTS idx_relations_source
    ON memory_relations(user_id, source_canonical_key, source_message_id);
CREATE INDEX IF NOT EXISTS idx_relations_target
    ON memory_relations(user_id, target_canonical_entity);
CREATE INDEX IF NOT EXISTS idx_backfill_user_time ON memory_backfill_runs(user_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_backfill_candidates_run ON memory_backfill_candidates(run_id, committed);
CREATE INDEX IF NOT EXISTS idx_kg_nodes_user_status_type
    ON kg_nodes(user_id, status, node_type, updated_at DESC);
CREATE INDEX IF NOT EXISTS idx_kg_edges_user_source
    ON kg_edges(user_id, source_node_id, status);
CREATE INDEX IF NOT EXISTS idx_kg_edges_user_target
    ON kg_edges(user_id, target_node_id, status);
CREATE INDEX IF NOT EXISTS idx_kg_edges_user_relation
    ON kg_edges(user_id, relation_type, status);
CREATE INDEX IF NOT EXISTS idx_kg_evidence_subject
    ON kg_evidence(user_id, subject_kind, subject_id);
CREATE INDEX IF NOT EXISTS idx_profile_changes_user_time
    ON profile_change_events(user_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_memory_reviews_user_time
    ON memory_semantic_reviews(user_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_memory_reviews_message
    ON memory_semantic_reviews(user_id, source_message_id);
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
            self._migrate_schema()
            self._connection.commit()
            self.reminders_pending = threading.Event()
            self._sync_reminder_signal()

    def _migrate_schema(self) -> None:
        """Apply additive migrations needed by databases created by older releases."""

        columns = {
            str(row["name"])
            for row in self._connection.execute("PRAGMA table_info(memory_relations)")
        }
        additions = {
            "status": "TEXT NOT NULL DEFAULT 'active'",
            "inference_level": "TEXT NOT NULL DEFAULT 'explicit'",
            "updated_at": "TEXT NOT NULL DEFAULT ''",
            "superseded_by_relation_id": "TEXT",
        }
        for name, declaration in additions.items():
            if name not in columns:
                self._connection.execute(
                    f"ALTER TABLE memory_relations ADD COLUMN {name} {declaration}"
                )
        self._connection.execute(
            """UPDATE memory_relations SET updated_at=created_at
               WHERE updated_at IS NULL OR updated_at=''"""
        )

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
            row = self._connection.execute(
                "SELECT canonical_key FROM memory_items WHERE user_id=? AND memory_id=?",
                (user_id, memory_id),
            ).fetchone()
            if row is None:
                return False
            canonical_key = str(row["canonical_key"])
            now = datetime.now(timezone.utc).isoformat()
            canonical_hash = sha256(canonical_key.encode("utf-8")).hexdigest()
            self._connection.execute(
                "DELETE FROM memory_mentions WHERE user_id=? AND canonical_key=?",
                (user_id, canonical_key),
            )
            self._connection.execute(
                "DELETE FROM memory_relations WHERE user_id=? AND source_canonical_key=?",
                (user_id, canonical_key),
            )
            self._connection.execute(
                "DELETE FROM profile_items WHERE user_id=? AND canonical_key=?",
                (user_id, canonical_key),
            )
            cursor = self._connection.execute(
                "DELETE FROM memory_items WHERE user_id=? AND memory_id=?",
                (user_id, memory_id),
            )
            self._connection.execute(
                """INSERT INTO memory_deletions(user_id, canonical_key_hash, deleted_at)
                   VALUES (?, ?, ?)
                   ON CONFLICT(user_id, canonical_key_hash) DO UPDATE SET
                       deleted_at=excluded.deleted_at""",
                (user_id, canonical_hash, now),
            )
            self._connection.commit()
        return bool(cursor.rowcount)

    @staticmethod
    def _memory_mention_id(signal: NormalizedMemorySignal) -> str:
        raw = json.dumps(
            [
                signal.source_user_id,
                signal.source_message_id,
                signal.canonical_key,
                signal.polarity,
                signal.signal_kind,
            ],
            ensure_ascii=False,
            separators=(",", ":"),
        )
        return sha256(raw.encode("utf-8")).hexdigest()

    @staticmethod
    def _decode_profile_row(row: sqlite3.Row | dict[str, Any]) -> dict[str, Any]:
        value = dict(row)
        value["value"] = json.loads(value.pop("value_json", "null"))
        return value

    def record_memory_semantic_reviews(
        self,
        user_id: str,
        *,
        thread_id: str,
        message_id: str,
        outcomes: Sequence[MemoryDecisionOutcome],
    ) -> list[str]:
        if not outcomes:
            return []
        now = datetime.now(timezone.utc).isoformat()
        review_ids: list[str] = []
        with self._lock:
            try:
                self._connection.execute("BEGIN IMMEDIATE")
                for outcome in outcomes[:24]:
                    candidate_hash = sha256(
                        json.dumps(
                            [
                                outcome.initial_category,
                                outcome.entity,
                                outcome.evidence_text,
                                outcome.rule_id,
                            ],
                            ensure_ascii=False,
                            separators=(",", ":"),
                        ).encode("utf-8")
                    ).hexdigest()
                    review_id = sha256(
                        json.dumps(
                            ["memory-review", user_id, message_id, candidate_hash],
                            ensure_ascii=False,
                            separators=(",", ":"),
                        ).encode("utf-8")
                    ).hexdigest()
                    self._connection.execute(
                        """INSERT OR IGNORE INTO memory_semantic_reviews(
                               review_id, user_id, source_thread_id, source_message_id,
                               candidate_hash, initial_category, final_category, entity,
                               tier, decision, confidence, reason_code, runtime, status,
                               created_at
                           ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                        (
                            review_id,
                            user_id,
                            thread_id,
                            message_id,
                            candidate_hash,
                            outcome.initial_category,
                            outcome.final_category,
                            outcome.entity,
                            outcome.tier,
                            outcome.decision,
                            outcome.confidence,
                            outcome.reason_code,
                            outcome.runtime,
                            outcome.status,
                            now,
                        ),
                    )
                    review_ids.append(review_id)
                self._connection.commit()
            except Exception:
                self._connection.rollback()
                raise
        return list(dict.fromkeys(review_ids))

    def memory_semantic_reviews(
        self, user_id: str, *, message_id: str | None = None, limit: int = 200
    ) -> list[dict[str, Any]]:
        query = "SELECT * FROM memory_semantic_reviews WHERE user_id=?"
        params: list[Any] = [user_id]
        if message_id is not None:
            query += " AND source_message_id=?"
            params.append(message_id)
        query += " ORDER BY created_at DESC LIMIT ?"
        params.append(max(1, min(int(limit), 500)))
        with self._lock:
            rows = self._connection.execute(query, params).fetchall()
        return [dict(row) for row in rows]

    def apply_memory_signals(
        self,
        signals: Sequence[NormalizedMemorySignal],
    ) -> list[dict[str, Any]]:
        """Atomically append signals, rebuild aggregates and update search projections."""

        results: list[dict[str, Any]] = []
        if not signals:
            return results
        now = datetime.now(timezone.utc).isoformat()
        with self._lock:
            try:
                self._connection.execute("BEGIN IMMEDIATE")
                for signal in signals:
                    canonical_hash = sha256(signal.canonical_key.encode("utf-8")).hexdigest()
                    deletion = self._connection.execute(
                        """SELECT deleted_at FROM memory_deletions
                           WHERE user_id=? AND canonical_key_hash=?""",
                        (signal.source_user_id, canonical_hash),
                    ).fetchone()
                    observed_at = self._utc_iso(signal.observed_at)
                    if deletion is not None and observed_at <= str(deletion["deleted_at"]):
                        results.append(
                            {
                                "status": "skipped",
                                "reason": "deleted_history_tombstone",
                                "canonical_key": signal.canonical_key,
                                "evidence_text": signal.evidence_text,
                            }
                        )
                        continue

                    mention_id = self._memory_mention_id(signal)
                    cursor = self._connection.execute(
                        """INSERT OR IGNORE INTO memory_mentions(
                               mention_id, user_id, canonical_key, category,
                               canonical_entity, value_json, polarity, signal_kind,
                               temporal_scope, sensitivity, weight, confidence,
                               evidence_text, source_thread_id, source_message_id,
                               extractor, ruleset_version, observed_at, created_at
                           ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                        (
                            mention_id,
                            signal.source_user_id,
                            signal.canonical_key,
                            signal.category,
                            signal.canonical_entity,
                            json.dumps(signal.value, ensure_ascii=False, separators=(",", ":")),
                            signal.polarity,
                            signal.signal_kind,
                            signal.temporal_scope,
                            signal.sensitivity,
                            signal.weight,
                            signal.confidence,
                            signal.evidence_text,
                            signal.source_thread_id,
                            signal.source_message_id,
                            signal.extractor,
                            signal.ruleset_version,
                            observed_at,
                            now,
                        ),
                    )
                    if cursor.rowcount == 0:
                        results.append(
                            {
                                "status": "skipped",
                                "reason": "duplicate_signal",
                                "canonical_key": signal.canonical_key,
                                "evidence_text": signal.evidence_text,
                            }
                        )
                        continue

                    for relation in signal.relations:
                        relation_id = sha256(
                            json.dumps(
                                [
                                    signal.source_user_id,
                                    signal.canonical_key,
                                    relation.target_canonical_entity,
                                    relation.relation_type,
                                    signal.source_message_id,
                                ],
                                ensure_ascii=False,
                                separators=(",", ":"),
                            ).encode("utf-8")
                        ).hexdigest()
                        self._connection.execute(
                            """INSERT OR IGNORE INTO memory_relations(
                                   relation_id, user_id, source_canonical_key,
                                   target_canonical_entity, relation_type, evidence_text,
                                   source_message_id, confidence, created_at, status,
                                   inference_level, updated_at
                               ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'active', 'explicit', ?)""",
                            (
                                relation_id,
                                signal.source_user_id,
                                signal.canonical_key,
                                relation.target_canonical_entity,
                                relation.relation_type,
                                relation.evidence_text,
                                signal.source_message_id,
                                relation.confidence,
                                now,
                                now,
                            ),
                        )

                    mentions = self._connection.execute(
                        """SELECT * FROM memory_mentions
                           WHERE user_id=? AND canonical_key=? ORDER BY observed_at, created_at""",
                        (signal.source_user_id, signal.canonical_key),
                    ).fetchall()
                    message_count = len({str(item["source_message_id"]) for item in mentions})
                    day_count = len({str(item["observed_at"])[:10] for item in mentions})
                    explicit_count = sum(
                        str(item["signal_kind"])
                        in {"explicit_instruction", "explicit_statement", "correction"}
                        for item in mentions
                    )
                    question_count = sum(
                        str(item["signal_kind"]) == "question" for item in mentions
                    )
                    positive_count = sum(str(item["polarity"]) == "positive" for item in mentions)
                    negative_count = sum(str(item["polarity"]) == "negative" for item in mentions)
                    score = 0.0
                    current_time = datetime.now(timezone.utc)
                    for item in mentions:
                        weight = float(item["weight"])
                        if str(item["category"]) == "habit" and str(item["temporal_scope"]) == "current":
                            seen_at = datetime.fromisoformat(str(item["observed_at"]))
                            if seen_at.tzinfo is None:
                                seen_at = seen_at.replace(tzinfo=timezone.utc)
                            age_days = max(
                                0.0,
                                (current_time - seen_at.astimezone(timezone.utc)).total_seconds()
                                / 86400,
                            )
                            weight *= 0.5 ** (age_days / 30.0)
                        score += weight

                    is_topic = signal.category == "topic_interest"
                    explicit_topic = is_topic and signal.signal_kind in {
                        "correction", "explicit_statement", "explicit_instruction"
                    }
                    should_activate = (
                        not is_topic or explicit_topic or message_count >= 3 or day_count >= 2
                    )
                    if not should_activate:
                        results.append(
                            {
                                "status": "pending",
                                "reason": "topic_interest_below_threshold",
                                "canonical_key": signal.canonical_key,
                                "evidence_text": signal.evidence_text,
                                "mention_id": mention_id,
                            }
                        )
                        continue

                    inference_level = "inferred" if is_topic and not explicit_topic else "explicit"
                    confidence = max(float(item["confidence"]) for item in mentions)
                    if is_topic and not explicit_topic:
                        confidence = min(confidence, 0.65)
                    first_seen_at = str(mentions[0]["observed_at"])
                    last_seen_at = str(mentions[-1]["observed_at"])
                    current = self._connection.execute(
                        """SELECT * FROM profile_items
                           WHERE user_id=? AND canonical_key=?
                             AND status IN ('active', 'contested')
                           ORDER BY updated_at DESC LIMIT 1""",
                        (signal.source_user_id, signal.canonical_key),
                    ).fetchone()
                    profile_item_id: str
                    status = "active"
                    if current is not None and (
                        str(current["polarity"]) != signal.polarity
                        or signal.signal_kind == "correction"
                    ):
                        if signal.signal_kind in {"correction", "explicit_instruction"}:
                            profile_item_id = uuid4().hex
                            self._connection.execute(
                                """UPDATE profile_items SET status='superseded',
                                       superseded_by_profile_id=?, updated_at=?
                                   WHERE profile_item_id=?""",
                                (profile_item_id, now, str(current["profile_item_id"])),
                            )
                            current = None
                        else:
                            profile_item_id = str(current["profile_item_id"])
                            status = "contested"
                    elif current is not None:
                        profile_item_id = str(current["profile_item_id"])
                        status = str(current["status"])
                    else:
                        profile_item_id = uuid4().hex

                    if current is None:
                        self._connection.execute(
                            """INSERT INTO profile_items(
                                   profile_item_id, user_id, canonical_key, category,
                                   canonical_entity, value_json, polarity, sensitivity,
                                   status, inference_level, score, confidence,
                                   explicit_count, mention_count, question_count,
                                   positive_count, negative_count, distinct_day_count,
                                   first_seen_at, last_seen_at, updated_at
                               ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                            (
                                profile_item_id,
                                signal.source_user_id,
                                signal.canonical_key,
                                signal.category,
                                signal.canonical_entity,
                                json.dumps(signal.value, ensure_ascii=False, separators=(",", ":")),
                                signal.polarity,
                                signal.sensitivity,
                                status,
                                inference_level,
                                score,
                                confidence,
                                explicit_count,
                                message_count,
                                question_count,
                                positive_count,
                                negative_count,
                                day_count,
                                first_seen_at,
                                last_seen_at,
                                now,
                            ),
                        )
                    else:
                        self._connection.execute(
                            """UPDATE profile_items SET value_json=?, polarity=?, sensitivity=?,
                                   status=?, inference_level=?, score=?, confidence=?,
                                   explicit_count=?, mention_count=?, question_count=?,
                                   positive_count=?, negative_count=?, distinct_day_count=?,
                                   first_seen_at=?, last_seen_at=?, updated_at=?
                               WHERE profile_item_id=?""",
                            (
                                json.dumps(signal.value, ensure_ascii=False, separators=(",", ":")),
                                signal.polarity,
                                signal.sensitivity,
                                status,
                                inference_level,
                                score,
                                confidence,
                                explicit_count,
                                message_count,
                                question_count,
                                positive_count,
                                negative_count,
                                day_count,
                                first_seen_at,
                                last_seen_at,
                                now,
                                profile_item_id,
                            ),
                        )

                    memory_type = (
                        "procedural"
                        if signal.category == "procedure"
                        else "episodic"
                        if signal.category == "health_history"
                        else "semantic"
                    )
                    memory_id = uuid4().hex
                    self._connection.execute(
                        """INSERT INTO memory_items(
                               memory_id, user_id, memory_type, canonical_key, content,
                               importance, confidence, source_thread_id, source_message_id,
                               created_at, updated_at
                           ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                           ON CONFLICT(user_id, canonical_key) DO UPDATE SET
                               memory_type=excluded.memory_type,
                               content=excluded.content,
                               importance=max(memory_items.importance, excluded.importance),
                               confidence=excluded.confidence,
                               source_thread_id=excluded.source_thread_id,
                               source_message_id=excluded.source_message_id,
                               updated_at=excluded.updated_at""",
                        (
                            memory_id,
                            signal.source_user_id,
                            memory_type,
                            signal.canonical_key,
                            signal.evidence_text,
                            0.9 if inference_level == "explicit" else 0.6,
                            confidence,
                            signal.source_thread_id,
                            signal.source_message_id,
                            now,
                            now,
                        ),
                    )
                    memory_row = self._connection.execute(
                        "SELECT memory_id FROM memory_items WHERE user_id=? AND canonical_key=?",
                        (signal.source_user_id, signal.canonical_key),
                    ).fetchone()
                    if signal.category == "topic_interest" and signal.signal_kind in {
                        "correction",
                        "explicit_statement",
                        "explicit_instruction",
                    }:
                        replaced_rows = self._connection.execute(
                            """SELECT * FROM profile_items
                               WHERE user_id=? AND canonical_entity=? AND canonical_key<>?
                                 AND category IN ('goal', 'preference')
                                 AND status IN ('active', 'contested')""",
                            (
                                signal.source_user_id,
                                signal.canonical_entity,
                                signal.canonical_key,
                            ),
                        ).fetchall()
                        if replaced_rows:
                            for replaced in replaced_rows:
                                self._connection.execute(
                                    """UPDATE profile_items SET status='superseded',
                                           superseded_by_profile_id=?, updated_at=?
                                       WHERE profile_item_id=?""",
                                    (profile_item_id, now, replaced["profile_item_id"]),
                                )
                                self._connection.execute(
                                    "DELETE FROM memory_items WHERE user_id=? AND canonical_key=?",
                                    (signal.source_user_id, replaced["canonical_key"]),
                                )
                            event_id = sha256(
                                json.dumps(
                                    [
                                        "reclassify",
                                        signal.source_user_id,
                                        signal.canonical_entity,
                                        profile_item_id,
                                        signal.source_message_id,
                                    ],
                                    ensure_ascii=False,
                                    separators=(",", ":"),
                                ).encode("utf-8")
                            ).hexdigest()
                            before = [
                                {
                                    "profile_item_id": str(item["profile_item_id"]),
                                    "canonical_key": str(item["canonical_key"]),
                                    "category": str(item["category"]),
                                    "status": str(item["status"]),
                                }
                                for item in replaced_rows
                            ]
                            after = {
                                "profile_item_id": profile_item_id,
                                "canonical_key": signal.canonical_key,
                                "category": signal.category,
                                "status": status,
                            }
                            source_kind = (
                                "user_edit"
                                if signal.signal_kind == "correction"
                                or signal.source_thread_id == "profile-graph"
                                else "backfill"
                                if signal.extractor == "backfill"
                                else "conversation"
                            )
                            self._connection.execute(
                                """INSERT OR IGNORE INTO profile_change_events(
                                       event_id, user_id, target_kind, target_id, action,
                                       before_json, after_json, source_kind, source_message_id,
                                       status, created_at
                                   ) VALUES (?, ?, 'profile', ?, 'reclassify', ?, ?, ?, ?,
                                             'stored', ?)""",
                                (
                                    event_id,
                                    signal.source_user_id,
                                    profile_item_id,
                                    json.dumps(
                                        before, ensure_ascii=False, separators=(",", ":")
                                    ),
                                    json.dumps(
                                        after, ensure_ascii=False, separators=(",", ":")
                                    ),
                                    source_kind,
                                    signal.source_message_id,
                                    now,
                                ),
                            )
                    results.append(
                        {
                            "status": "stored",
                            "mention_id": mention_id,
                            "memory_id": str(memory_row["memory_id"]),
                            "profile_item_id": profile_item_id,
                            "canonical_key": signal.canonical_key,
                            "category": signal.category,
                            "content": signal.evidence_text,
                        }
                    )
                self._connection.commit()
            except Exception:
                self._connection.rollback()
                raise
        return results

    def profile_items(
        self,
        user_id: str,
        *,
        include_inactive: bool = False,
        limit: int = 1000,
    ) -> list[dict[str, Any]]:
        where = "user_id=?" if include_inactive else "user_id=? AND status IN ('active', 'contested')"
        with self._lock:
            rows = self._connection.execute(
                f"""SELECT * FROM profile_items WHERE {where}
                    ORDER BY updated_at DESC LIMIT ?""",
                (user_id, max(1, min(int(limit), 10_000))),
            ).fetchall()
            relation_rows = self._connection.execute(
                """SELECT source_canonical_key, target_canonical_entity,
                          relation_type, evidence_text, confidence
                   FROM memory_relations WHERE user_id=? ORDER BY created_at DESC""",
                (user_id,),
            ).fetchall()
        relations_by_key: dict[str, list[dict[str, Any]]] = {}
        for relation in relation_rows:
            value = dict(relation)
            source_key = str(value.pop("source_canonical_key"))
            related = relations_by_key.setdefault(source_key, [])
            if len(related) < 20:
                related.append(value)
        result = []
        for row in rows:
            item = self._decode_profile_row(row)
            item["relations"] = relations_by_key.get(str(item["canonical_key"]), [])
            result.append(item)
        return result

    def profile_evidence(self, user_id: str, profile_item_id: str) -> list[dict[str, Any]]:
        with self._lock:
            profile = self._connection.execute(
                """SELECT canonical_key FROM profile_items
                   WHERE user_id=? AND profile_item_id=?""",
                (user_id, profile_item_id),
            ).fetchone()
            if profile is None:
                return []
            rows = self._connection.execute(
                """SELECT mention_id, source_thread_id, source_message_id,
                          evidence_text, signal_kind, weight, confidence,
                          extractor, ruleset_version, observed_at
                   FROM memory_mentions WHERE user_id=? AND canonical_key=?
                   ORDER BY observed_at""",
                (user_id, str(profile["canonical_key"])),
            ).fetchall()
            relation_rows = self._connection.execute(
                """SELECT source_message_id, target_canonical_entity,
                          relation_type, evidence_text, confidence
                   FROM memory_relations
                   WHERE user_id=? AND source_canonical_key=?""",
                (user_id, str(profile["canonical_key"])),
            ).fetchall()
        relations_by_message: dict[str, list[dict[str, Any]]] = {}
        for relation in relation_rows:
            value = dict(relation)
            source_message_id = str(value.pop("source_message_id"))
            relations_by_message.setdefault(source_message_id, []).append(value)
        result = []
        for row in rows:
            item = dict(row)
            item["relations"] = relations_by_message.get(str(item["source_message_id"]), [])
            result.append(item)
        return result

    def memory_relations(
        self,
        user_id: str,
        *,
        source_canonical_key: str | None = None,
    ) -> list[dict[str, Any]]:
        params: list[Any] = [user_id]
        where = "user_id=?"
        if source_canonical_key is not None:
            where += " AND source_canonical_key=?"
            params.append(source_canonical_key)
        with self._lock:
            rows = self._connection.execute(
                f"""SELECT relation_id, source_canonical_key, target_canonical_entity,
                           relation_type, evidence_text, source_message_id, confidence,
                           status, inference_level, created_at, updated_at,
                           superseded_by_relation_id
                    FROM memory_relations WHERE {where}
                    ORDER BY created_at""",
                params,
            ).fetchall()
        return [dict(row) for row in rows]

    def replace_profile_graph(
        self,
        user_id: str,
        *,
        nodes: Sequence[dict[str, Any]],
        edges: Sequence[dict[str, Any]],
        evidence: Sequence[dict[str, Any]],
        projection_version: str,
        ruleset_version: str,
        consistency_digest: str,
    ) -> dict[str, Any]:
        """Atomically replace one user's rebuildable graph projection."""

        now = datetime.now(timezone.utc).isoformat()
        with self._lock:
            try:
                self._connection.execute("BEGIN IMMEDIATE")
                self._connection.execute("DELETE FROM kg_evidence WHERE user_id=?", (user_id,))
                self._connection.execute("DELETE FROM kg_edges WHERE user_id=?", (user_id,))
                self._connection.execute("DELETE FROM kg_nodes WHERE user_id=?", (user_id,))
                for node in nodes:
                    self._connection.execute(
                        """INSERT INTO kg_nodes(
                               node_id, user_id, node_type, canonical_entity, label,
                               properties_json, sensitivity, status, inference_level,
                               confidence, first_seen_at, last_seen_at, updated_at
                           ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                        (
                            node["node_id"], user_id, node["node_type"],
                            node["canonical_entity"], node["label"],
                            json.dumps(node.get("properties", {}), ensure_ascii=False, separators=(",", ":")),
                            node.get("sensitivity", "normal"), node.get("status", "active"),
                            node.get("inference_level", "explicit"), float(node.get("confidence", 1.0)),
                            str(node["first_seen_at"]), str(node["last_seen_at"]), str(node["updated_at"]),
                        ),
                    )
                for edge in edges:
                    self._connection.execute(
                        """INSERT INTO kg_edges(
                               edge_id, user_id, source_node_id, target_node_id, relation_type,
                               source_profile_item_id, source_relation_id, properties_json,
                               sensitivity, status, inference_level, confidence, first_seen_at,
                               last_seen_at, updated_at, superseded_by_edge_id
                           ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                        (
                            edge["edge_id"], user_id, edge["source_node_id"], edge["target_node_id"],
                            edge["relation_type"], edge.get("source_profile_item_id"),
                            edge.get("source_relation_id"),
                            json.dumps(edge.get("properties", {}), ensure_ascii=False, separators=(",", ":")),
                            edge.get("sensitivity", "normal"), edge.get("status", "active"),
                            edge.get("inference_level", "explicit"), float(edge.get("confidence", 1.0)),
                            str(edge["first_seen_at"]), str(edge["last_seen_at"]), str(edge["updated_at"]),
                            edge.get("superseded_by_edge_id"),
                        ),
                    )
                for item in evidence:
                    self._connection.execute(
                        """INSERT INTO kg_evidence(
                               evidence_id, user_id, subject_kind, subject_id, mention_id,
                               source_kind, source_thread_id, source_message_id, evidence_text,
                               extractor, ruleset_version, confidence, observed_at
                           ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                        (
                            item["evidence_id"], user_id, item["subject_kind"], item["subject_id"],
                            item.get("mention_id"), item.get("source_kind", "conversation"),
                            item.get("source_thread_id"), item.get("source_message_id"),
                            item["evidence_text"], item.get("extractor", "deterministic"),
                            item["ruleset_version"], float(item.get("confidence", 1.0)),
                            str(item["observed_at"]),
                        ),
                    )
                self._connection.execute(
                    """INSERT INTO kg_projection_state(
                           user_id, projection_version, ruleset_version, rebuilt_at,
                           node_count, edge_count, evidence_count, consistency_digest
                       ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                       ON CONFLICT(user_id) DO UPDATE SET
                           projection_version=excluded.projection_version,
                           ruleset_version=excluded.ruleset_version,
                           rebuilt_at=excluded.rebuilt_at,
                           node_count=excluded.node_count,
                           edge_count=excluded.edge_count,
                           evidence_count=excluded.evidence_count,
                           consistency_digest=excluded.consistency_digest""",
                    (
                        user_id, projection_version, ruleset_version, now,
                        len(nodes), len(edges), len(evidence), consistency_digest,
                    ),
                )
                self._connection.execute(
                    """DELETE FROM kg_layout_preferences
                       WHERE user_id=? AND node_id NOT IN (
                           SELECT node_id FROM kg_nodes WHERE user_id=?
                       )""",
                    (user_id, user_id),
                )
                self._connection.commit()
            except Exception:
                self._connection.rollback()
                raise
        return {
            "user_id": user_id,
            "projection_version": projection_version,
            "ruleset_version": ruleset_version,
            "rebuilt_at": now,
            "node_count": len(nodes),
            "edge_count": len(edges),
            "evidence_count": len(evidence),
            "consistency_digest": consistency_digest,
        }

    @staticmethod
    def _decode_graph_row(row: sqlite3.Row | dict[str, Any]) -> dict[str, Any]:
        value = dict(row)
        if "properties_json" in value:
            value["properties"] = json.loads(value.pop("properties_json") or "{}")
        return value

    def profile_graph_rows(
        self,
        user_id: str,
        *,
        include_inactive: bool = False,
        node_limit: int = 500,
        edge_limit: int = 1000,
    ) -> dict[str, Any]:
        node_limit = max(1, min(int(node_limit), 500))
        edge_limit = max(1, min(int(edge_limit), 1000))
        status_filter = "" if include_inactive else " AND status IN ('active', 'contested')"
        with self._lock:
            node_rows = self._connection.execute(
                f"""SELECT * FROM kg_nodes WHERE user_id=?{status_filter}
                    ORDER BY node_type, label LIMIT ?""",
                (user_id, node_limit + 1),
            ).fetchall()
            selected_ids = [str(row["node_id"]) for row in node_rows[:node_limit]]
            edge_rows: list[sqlite3.Row] = []
            if selected_ids:
                placeholders = ",".join("?" for _ in selected_ids)
                edge_rows = self._connection.execute(
                    f"""SELECT * FROM kg_edges WHERE user_id=?{status_filter}
                        AND source_node_id IN ({placeholders})
                        AND target_node_id IN ({placeholders})
                        ORDER BY updated_at DESC LIMIT ?""",
                    (user_id, *selected_ids, *selected_ids, edge_limit + 1),
                ).fetchall()
            state = self._connection.execute(
                "SELECT * FROM kg_projection_state WHERE user_id=?", (user_id,)
            ).fetchone()
            layout_rows = self._connection.execute(
                """SELECT node_id, x, y, pinned FROM kg_layout_preferences
                   WHERE user_id=?""",
                (user_id,),
            ).fetchall()
        return {
            "nodes": [self._decode_graph_row(row) for row in node_rows[:node_limit]],
            "edges": [self._decode_graph_row(row) for row in edge_rows[:edge_limit]],
            "state": dict(state) if state is not None else None,
            "layout": {
                str(row["node_id"]): (float(row["x"]), float(row["y"]))
                for row in layout_rows
            },
            "truncated": len(node_rows) > node_limit or len(edge_rows) > edge_limit,
        }

    def profile_graph_neighborhood(
        self,
        user_id: str,
        seed_node_ids: Sequence[str],
        *,
        depth: int,
        node_limit: int,
        edge_limit: int,
    ) -> dict[str, Any]:
        """Load a bounded, cycle-safe undirected neighborhood using SQLite recursion."""

        seeds = list(dict.fromkeys(str(item) for item in seed_node_ids if item))[:20]
        if not seeds:
            return self.profile_graph_rows(
                user_id, node_limit=node_limit, edge_limit=edge_limit
            )
        depth = max(1, min(int(depth), 3))
        node_limit = max(1, min(int(node_limit), 200))
        edge_limit = max(1, min(int(edge_limit), 400))
        seed_values = ",".join("(?)" for _ in seeds)
        other_node = (
            "CASE WHEN e.source_node_id=w.node_id "
            "THEN e.target_node_id ELSE e.source_node_id END"
        )
        with self._lock:
            node_rows = self._connection.execute(
                f"""WITH RECURSIVE
                    seeds(node_id) AS (VALUES {seed_values}),
                    walk(node_id, depth, visited) AS (
                        SELECT s.node_id, 0, '|' || s.node_id || '|' FROM seeds s
                        UNION ALL
                        SELECT {other_node}, w.depth + 1,
                               w.visited || {other_node} || '|'
                        FROM walk w
                        JOIN kg_edges e
                          ON e.user_id=? AND e.status IN ('active', 'contested')
                         AND (e.source_node_id=w.node_id OR e.target_node_id=w.node_id)
                        WHERE w.depth < ?
                          AND instr(w.visited, '|' || {other_node} || '|')=0
                    )
                    SELECT n.* FROM kg_nodes n
                    JOIN (SELECT node_id, MIN(depth) AS depth FROM walk GROUP BY node_id) w
                      ON w.node_id=n.node_id
                    WHERE n.user_id=? AND n.status IN ('active', 'contested')
                    ORDER BY w.depth, n.node_type, n.label LIMIT ?""",
                (*seeds, user_id, depth, user_id, node_limit + 1),
            ).fetchall()
            selected_ids = [str(row["node_id"]) for row in node_rows[:node_limit]]
            edge_rows: list[sqlite3.Row] = []
            if selected_ids:
                placeholders = ",".join("?" for _ in selected_ids)
                edge_rows = self._connection.execute(
                    f"""SELECT * FROM kg_edges
                        WHERE user_id=? AND status IN ('active', 'contested')
                          AND source_node_id IN ({placeholders})
                          AND target_node_id IN ({placeholders})
                        ORDER BY updated_at DESC LIMIT ?""",
                    (user_id, *selected_ids, *selected_ids, edge_limit + 1),
                ).fetchall()
            state = self._connection.execute(
                "SELECT * FROM kg_projection_state WHERE user_id=?", (user_id,)
            ).fetchone()
            layout_rows = self._connection.execute(
                """SELECT node_id, x, y FROM kg_layout_preferences
                   WHERE user_id=?""",
                (user_id,),
            ).fetchall()
        return {
            "nodes": [self._decode_graph_row(row) for row in node_rows[:node_limit]],
            "edges": [self._decode_graph_row(row) for row in edge_rows[:edge_limit]],
            "state": dict(state) if state is not None else None,
            "layout": {
                str(row["node_id"]): (float(row["x"]), float(row["y"]))
                for row in layout_rows if str(row["node_id"]) in selected_ids
            },
            "truncated": len(node_rows) > node_limit or len(edge_rows) > edge_limit,
        }

    def profile_graph_evidence(
        self,
        user_id: str,
        subject_kind: str,
        subject_id: str,
    ) -> list[dict[str, Any]]:
        if subject_kind not in {"node", "edge"}:
            raise ValueError("Unsupported graph subject kind")
        with self._lock:
            owner_table = "kg_nodes" if subject_kind == "node" else "kg_edges"
            owner_column = "node_id" if subject_kind == "node" else "edge_id"
            owner = self._connection.execute(
                f"SELECT 1 FROM {owner_table} WHERE user_id=? AND {owner_column}=?",
                (user_id, subject_id),
            ).fetchone()
            if owner is None:
                return []
            rows = self._connection.execute(
                """SELECT * FROM kg_evidence
                   WHERE user_id=? AND subject_kind=? AND subject_id=?
                   ORDER BY observed_at DESC LIMIT 200""",
                (user_id, subject_kind, subject_id),
            ).fetchall()
        return [dict(row) for row in rows]

    def save_profile_graph_layout(
        self,
        user_id: str,
        positions: dict[str, tuple[float, float]],
    ) -> int:
        now = datetime.now(timezone.utc).isoformat()
        saved = 0
        with self._lock:
            try:
                self._connection.execute("BEGIN IMMEDIATE")
                for node_id, (x, y) in positions.items():
                    owner = self._connection.execute(
                        "SELECT 1 FROM kg_nodes WHERE user_id=? AND node_id=?",
                        (user_id, node_id),
                    ).fetchone()
                    if owner is None:
                        continue
                    self._connection.execute(
                        """INSERT INTO kg_layout_preferences(user_id, node_id, x, y, pinned, updated_at)
                           VALUES (?, ?, ?, ?, 1, ?)
                           ON CONFLICT(user_id, node_id) DO UPDATE SET
                               x=excluded.x, y=excluded.y, pinned=1, updated_at=excluded.updated_at""",
                        (user_id, node_id, float(x), float(y), now),
                    )
                    saved += 1
                self._connection.commit()
            except Exception:
                self._connection.rollback()
                raise
        return saved

    def record_profile_change(
        self,
        user_id: str,
        *,
        target_kind: str,
        target_id: str,
        action: str,
        before: dict[str, Any] | None = None,
        after: dict[str, Any] | None = None,
        source_kind: str = "user_edit",
        source_message_id: str | None = None,
        status: str = "stored",
        event_id: str | None = None,
    ) -> str:
        event_id = event_id or uuid4().hex
        now = datetime.now(timezone.utc).isoformat()
        with self._lock:
            self._connection.execute(
                """INSERT INTO profile_change_events(
                       event_id, user_id, target_kind, target_id, action, before_json,
                       after_json, source_kind, source_message_id, status, created_at
                   ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    event_id, user_id, target_kind, target_id, action,
                    json.dumps(before or {}, ensure_ascii=False, separators=(",", ":"), default=str),
                    json.dumps(after or {}, ensure_ascii=False, separators=(",", ":"), default=str),
                    source_kind, source_message_id, status, now,
                ),
            )
            self._connection.commit()
        return event_id

    def profile_graph_timeline(self, user_id: str, *, limit: int = 200) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._connection.execute(
                """SELECT * FROM profile_change_events WHERE user_id=?
                   ORDER BY created_at DESC LIMIT ?""",
                (user_id, max(1, min(int(limit), 500))),
            ).fetchall()
        values: list[dict[str, Any]] = []
        for row in rows:
            value = dict(row)
            value["before"] = json.loads(value.pop("before_json") or "{}")
            value["after"] = json.loads(value.pop("after_json") or "{}")
            values.append(value)
        return values

    def latest_profile_graph_paths(self, user_id: str) -> dict[str, list[str]]:
        with self._lock:
            row = self._connection.execute(
                """SELECT te.event_json
                   FROM conversation_messages cm
                   JOIN agent_trace_events te ON te.trace_id=cm.trace_id
                   WHERE cm.user_id=? AND cm.role='assistant' AND cm.trace_id<>''
                     AND te.node='recall_memory'
                   ORDER BY cm.row_id DESC, te.sequence DESC LIMIT 1""",
                (user_id,),
            ).fetchone()
        if row is None:
            return {"path_ids": [], "node_ids": [], "edge_ids": []}
        try:
            details = dict(json.loads(str(row["event_json"])).get("details") or {})
        except (TypeError, ValueError, json.JSONDecodeError):
            details = {}
        return {
            "path_ids": [str(item) for item in details.get("graph_path_ids", [])][:20],
            "node_ids": [str(item) for item in details.get("graph_node_ids", [])][:40],
            "edge_ids": [str(item) for item in details.get("graph_edge_ids", [])][:60],
        }

    def profile_graph_subject(
        self, user_id: str, target_kind: str, target_id: str
    ) -> dict[str, Any] | None:
        if target_kind not in {"node", "edge"}:
            raise ValueError("Unsupported graph subject kind")
        table = "kg_nodes" if target_kind == "node" else "kg_edges"
        column = "node_id" if target_kind == "node" else "edge_id"
        with self._lock:
            row = self._connection.execute(
                f"SELECT * FROM {table} WHERE user_id=? AND {column}=?",
                (user_id, target_id),
            ).fetchone()
        return self._decode_graph_row(row) if row is not None else None

    def revise_profile_item(
        self,
        user_id: str,
        profile_item_id: str,
        *,
        value: Any,
        evidence_text: str,
        event_id: str,
    ) -> dict[str, Any] | None:
        """Create an explicit profile version from a user-approved edit."""

        now = datetime.now(timezone.utc).isoformat()
        with self._lock:
            current = self._connection.execute(
                """SELECT * FROM profile_items WHERE user_id=? AND profile_item_id=?
                   AND status IN ('active', 'contested')""",
                (user_id, profile_item_id),
            ).fetchone()
            if current is None:
                return None
            new_id = uuid4().hex
            new_value_json = json.dumps(value, ensure_ascii=False, separators=(",", ":"))
            mention_id = sha256(
                json.dumps([user_id, event_id, str(current["canonical_key"]), "correction"],
                           ensure_ascii=False, separators=(",", ":")).encode("utf-8")
            ).hexdigest()
            try:
                self._connection.execute("BEGIN IMMEDIATE")
                self._connection.execute(
                    """UPDATE profile_items SET status='superseded',
                           superseded_by_profile_id=?, updated_at=?
                       WHERE profile_item_id=?""",
                    (new_id, now, profile_item_id),
                )
                self._connection.execute(
                    """INSERT INTO memory_mentions(
                           mention_id, user_id, canonical_key, category, canonical_entity,
                           value_json, polarity, signal_kind, temporal_scope, sensitivity,
                           weight, confidence, evidence_text, source_thread_id,
                           source_message_id, extractor, ruleset_version, observed_at, created_at
                       ) VALUES (?, ?, ?, ?, ?, ?, ?, 'correction', 'current', ?, 3, 1,
                                 ?, 'profile-graph', ?, 'deterministic', 'profile-kg-v1', ?, ?)""",
                    (
                        mention_id, user_id, current["canonical_key"], current["category"],
                        current["canonical_entity"], new_value_json, current["polarity"],
                        current["sensitivity"], evidence_text[:600], event_id, now, now,
                    ),
                )
                self._connection.execute(
                    """INSERT INTO profile_items(
                           profile_item_id, user_id, canonical_key, category, canonical_entity,
                           value_json, polarity, sensitivity, status, inference_level, score,
                           confidence, explicit_count, mention_count, question_count,
                           positive_count, negative_count, distinct_day_count, first_seen_at,
                           last_seen_at, updated_at
                       ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'active', 'explicit', ?, 1, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (
                        new_id, user_id, current["canonical_key"], current["category"],
                        current["canonical_entity"], new_value_json, current["polarity"],
                        current["sensitivity"], max(3.0, float(current["score"])),
                        int(current["explicit_count"]) + 1, int(current["mention_count"]) + 1,
                        int(current["question_count"]), int(current["positive_count"]) +
                        (1 if str(current["polarity"]) == "positive" else 0),
                        int(current["negative_count"]) +
                        (1 if str(current["polarity"]) == "negative" else 0),
                        max(1, int(current["distinct_day_count"])), current["first_seen_at"], now, now,
                    ),
                )
                memory_type = (
                    "procedural" if str(current["category"]) == "procedure"
                    else "episodic" if str(current["category"]) == "health_history"
                    else "semantic"
                )
                self._connection.execute(
                    """INSERT INTO memory_items(
                           memory_id, user_id, memory_type, canonical_key, content, importance,
                           confidence, source_thread_id, source_message_id, created_at, updated_at
                       ) VALUES (?, ?, ?, ?, ?, 0.9, 1, 'profile-graph', ?, ?, ?)
                       ON CONFLICT(user_id, canonical_key) DO UPDATE SET
                           memory_type=excluded.memory_type, content=excluded.content,
                           importance=excluded.importance, confidence=excluded.confidence,
                           source_thread_id=excluded.source_thread_id,
                           source_message_id=excluded.source_message_id,
                           updated_at=excluded.updated_at""",
                    (uuid4().hex, user_id, memory_type, current["canonical_key"], evidence_text[:600], event_id, now, now),
                )
                self._connection.commit()
            except Exception:
                self._connection.rollback()
                raise
            row = self._connection.execute(
                "SELECT * FROM profile_items WHERE profile_item_id=?", (new_id,)
            ).fetchone()
        return self._decode_profile_row(row)

    def invalidate_profile_item(self, user_id: str, profile_item_id: str) -> bool:
        with self._lock:
            row = self._connection.execute(
                """SELECT canonical_key FROM profile_items
                   WHERE user_id=? AND profile_item_id=? AND status IN ('active', 'contested')""",
                (user_id, profile_item_id),
            ).fetchone()
            if row is None:
                return False
            now = datetime.now(timezone.utc).isoformat()
            try:
                self._connection.execute("BEGIN IMMEDIATE")
                self._connection.execute(
                    """UPDATE profile_items SET status='superseded', updated_at=?
                       WHERE profile_item_id=?""",
                    (now, profile_item_id),
                )
                self._connection.execute(
                    "DELETE FROM memory_items WHERE user_id=? AND canonical_key=?",
                    (user_id, row["canonical_key"]),
                )
                self._connection.commit()
            except Exception:
                self._connection.rollback()
                raise
        return True

    def invalidate_profile_items_by_entity(
        self,
        user_id: str,
        canonical_entity: str,
        *,
        exclude_canonical_key: str = "",
    ) -> int:
        now = datetime.now(timezone.utc).isoformat()
        with self._lock:
            rows = self._connection.execute(
                """SELECT profile_item_id, canonical_key FROM profile_items
                   WHERE user_id=? AND canonical_entity=?
                     AND canonical_key<>? AND status IN ('active', 'contested')""",
                (user_id, canonical_entity, exclude_canonical_key),
            ).fetchall()
            if not rows:
                return 0
            try:
                self._connection.execute("BEGIN IMMEDIATE")
                for row in rows:
                    self._connection.execute(
                        """UPDATE profile_items SET status='superseded', updated_at=?
                           WHERE profile_item_id=?""",
                        (now, row["profile_item_id"]),
                    )
                    self._connection.execute(
                        "DELETE FROM memory_items WHERE user_id=? AND canonical_key=?",
                        (user_id, row["canonical_key"]),
                    )
                self._connection.commit()
            except Exception:
                self._connection.rollback()
                raise
        return len(rows)

    def supersede_profile_items_by_entity(
        self,
        user_id: str,
        canonical_entity: str,
        *,
        new_profile_item_id: str,
        exclude_canonical_key: str,
        source_message_id: str,
        source_kind: str = "conversation",
    ) -> int:
        if source_kind not in {"conversation", "user_edit", "backfill"}:
            raise ValueError("Unsupported profile reclassification source")
        now = datetime.now(timezone.utc).isoformat()
        with self._lock:
            new_row = self._connection.execute(
                """SELECT * FROM profile_items
                   WHERE user_id=? AND profile_item_id=?
                     AND canonical_key=? AND status IN ('active', 'contested')""",
                (user_id, new_profile_item_id, exclude_canonical_key),
            ).fetchone()
            if new_row is None:
                raise KeyError("new_profile_item_not_found")
            rows = self._connection.execute(
                """SELECT * FROM profile_items
                   WHERE user_id=? AND canonical_entity=? AND canonical_key<>?
                     AND status IN ('active', 'contested')""",
                (user_id, canonical_entity, exclude_canonical_key),
            ).fetchall()
            if not rows:
                return 0
            event_id = sha256(
                json.dumps(
                    [
                        "reclassify",
                        user_id,
                        canonical_entity,
                        new_profile_item_id,
                        source_message_id,
                    ],
                    ensure_ascii=False,
                    separators=(",", ":"),
                ).encode("utf-8")
            ).hexdigest()
            before = [
                {
                    "profile_item_id": str(row["profile_item_id"]),
                    "canonical_key": str(row["canonical_key"]),
                    "category": str(row["category"]),
                    "status": str(row["status"]),
                }
                for row in rows
            ]
            after = {
                "profile_item_id": new_profile_item_id,
                "canonical_key": str(new_row["canonical_key"]),
                "category": str(new_row["category"]),
                "status": str(new_row["status"]),
            }
            try:
                self._connection.execute("BEGIN IMMEDIATE")
                for row in rows:
                    self._connection.execute(
                        """UPDATE profile_items SET status='superseded',
                               superseded_by_profile_id=?, updated_at=?
                           WHERE profile_item_id=?""",
                        (new_profile_item_id, now, row["profile_item_id"]),
                    )
                    self._connection.execute(
                        "DELETE FROM memory_items WHERE user_id=? AND canonical_key=?",
                        (user_id, row["canonical_key"]),
                    )
                self._connection.execute(
                    """INSERT OR IGNORE INTO profile_change_events(
                           event_id, user_id, target_kind, target_id, action,
                           before_json, after_json, source_kind, source_message_id,
                           status, created_at
                       ) VALUES (?, ?, 'profile', ?, 'reclassify', ?, ?, ?, ?, 'stored', ?)""",
                    (
                        event_id,
                        user_id,
                        new_profile_item_id,
                        json.dumps(before, ensure_ascii=False, separators=(",", ":")),
                        json.dumps(after, ensure_ascii=False, separators=(",", ":")),
                        source_kind,
                        source_message_id,
                        now,
                    ),
                )
                self._connection.commit()
            except Exception:
                self._connection.rollback()
                raise
        return len(rows)

    def revise_memory_relation(
        self,
        user_id: str,
        relation_id: str,
        *,
        target_canonical_entity: str,
        relation_type: str,
        evidence_text: str,
        event_id: str,
    ) -> dict[str, Any] | None:
        now = datetime.now(timezone.utc).isoformat()
        with self._lock:
            current = self._connection.execute(
                """SELECT * FROM memory_relations
                   WHERE user_id=? AND relation_id=? AND status IN ('active', 'contested')""",
                (user_id, relation_id),
            ).fetchone()
            if current is None:
                return None
            new_id = sha256(
                json.dumps(
                    [user_id, current["source_canonical_key"], target_canonical_entity,
                     relation_type, event_id], ensure_ascii=False, separators=(",", ":")
                ).encode("utf-8")
            ).hexdigest()
            try:
                self._connection.execute("BEGIN IMMEDIATE")
                self._connection.execute(
                    """UPDATE memory_relations SET status='superseded',
                           superseded_by_relation_id=?, updated_at=? WHERE relation_id=?""",
                    (new_id, now, relation_id),
                )
                self._connection.execute(
                    """INSERT INTO memory_relations(
                           relation_id, user_id, source_canonical_key, target_canonical_entity,
                           relation_type, evidence_text, source_message_id, confidence,
                           created_at, status, inference_level, updated_at
                       ) VALUES (?, ?, ?, ?, ?, ?, ?, 1, ?, 'active', 'explicit', ?)""",
                    (
                        new_id, user_id, current["source_canonical_key"], target_canonical_entity,
                        relation_type, evidence_text[:600], event_id, now, now,
                    ),
                )
                self._connection.commit()
            except Exception:
                self._connection.rollback()
                raise
            row = self._connection.execute(
                "SELECT * FROM memory_relations WHERE relation_id=?", (new_id,)
            ).fetchone()
        return dict(row)

    def invalidate_memory_relation(self, user_id: str, relation_id: str) -> bool:
        with self._lock:
            cursor = self._connection.execute(
                """UPDATE memory_relations SET status='superseded', updated_at=?
                   WHERE user_id=? AND relation_id=? AND status IN ('active', 'contested')""",
                (datetime.now(timezone.utc).isoformat(), user_id, relation_id),
            )
            self._connection.commit()
        return cursor.rowcount == 1

    def delete_memory_relation(self, user_id: str, relation_id: str) -> bool:
        with self._lock:
            cursor = self._connection.execute(
                "DELETE FROM memory_relations WHERE user_id=? AND relation_id=?",
                (user_id, relation_id),
            )
            self._connection.commit()
        return cursor.rowcount == 1

    def related_memory_keys(
        self,
        user_id: str,
        target_canonical_entities: Sequence[str],
    ) -> set[str]:
        entities = list(dict.fromkeys(str(item) for item in target_canonical_entities if item))
        if not entities:
            return set()
        placeholders = ",".join("?" for _ in entities)
        with self._lock:
            rows = self._connection.execute(
                f"""SELECT DISTINCT source_canonical_key FROM memory_relations
                    WHERE user_id=? AND target_canonical_entity IN ({placeholders})""",
                (user_id, *entities),
            ).fetchall()
        return {str(row["source_canonical_key"]) for row in rows}

    def memory_signal_is_suppressed_or_recorded(
        self,
        signal: NormalizedMemorySignal,
    ) -> bool:
        mention_id = self._memory_mention_id(signal)
        canonical_hash = sha256(signal.canonical_key.encode("utf-8")).hexdigest()
        observed_at = self._utc_iso(signal.observed_at)
        with self._lock:
            mention = self._connection.execute(
                "SELECT 1 FROM memory_mentions WHERE mention_id=?",
                (mention_id,),
            ).fetchone()
            deletion = self._connection.execute(
                """SELECT deleted_at FROM memory_deletions
                   WHERE user_id=? AND canonical_key_hash=?""",
                (signal.source_user_id, canonical_hash),
            ).fetchone()
        return mention is not None or (
            deletion is not None and observed_at <= str(deletion["deleted_at"])
        )

    def delete_profile_item(self, user_id: str, profile_item_id: str) -> bool:
        with self._lock:
            row = self._connection.execute(
                """SELECT canonical_key FROM profile_items
                   WHERE user_id=? AND profile_item_id=?""",
                (user_id, profile_item_id),
            ).fetchone()
            if row is None:
                return False
            canonical_key = str(row["canonical_key"])
            canonical_hash = sha256(canonical_key.encode("utf-8")).hexdigest()
            now = datetime.now(timezone.utc).isoformat()
            try:
                self._connection.execute("BEGIN IMMEDIATE")
                self._connection.execute(
                    "DELETE FROM memory_mentions WHERE user_id=? AND canonical_key=?",
                    (user_id, canonical_key),
                )
                self._connection.execute(
                    "DELETE FROM memory_relations WHERE user_id=? AND source_canonical_key=?",
                    (user_id, canonical_key),
                )
                self._connection.execute(
                    "DELETE FROM profile_items WHERE user_id=? AND canonical_key=?",
                    (user_id, canonical_key),
                )
                self._connection.execute(
                    "DELETE FROM memory_items WHERE user_id=? AND canonical_key=?",
                    (user_id, canonical_key),
                )
                self._connection.execute(
                    """INSERT INTO memory_deletions(user_id, canonical_key_hash, deleted_at)
                       VALUES (?, ?, ?)
                       ON CONFLICT(user_id, canonical_key_hash) DO UPDATE SET
                           deleted_at=excluded.deleted_at""",
                    (user_id, canonical_hash, now),
                )
                self._connection.commit()
            except Exception:
                self._connection.rollback()
                raise
        return True

    def delete_profile_items_by_entity(
        self,
        user_id: str,
        canonical_entity: str,
    ) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._connection.execute(
                """SELECT p.profile_item_id, p.canonical_key, m.content
                   FROM profile_items p
                   LEFT JOIN memory_items m
                     ON m.user_id=p.user_id AND m.canonical_key=p.canonical_key
                   WHERE p.user_id=? AND p.canonical_entity=?
                     AND p.status IN ('active', 'contested')""",
                (user_id, canonical_entity),
            ).fetchall()
            if not rows:
                return []
            now = datetime.now(timezone.utc).isoformat()
            try:
                self._connection.execute("BEGIN IMMEDIATE")
                for canonical_key in dict.fromkeys(str(row["canonical_key"]) for row in rows):
                    canonical_hash = sha256(canonical_key.encode("utf-8")).hexdigest()
                    self._connection.execute(
                        "DELETE FROM memory_mentions WHERE user_id=? AND canonical_key=?",
                        (user_id, canonical_key),
                    )
                    self._connection.execute(
                        "DELETE FROM memory_relations WHERE user_id=? AND source_canonical_key=?",
                        (user_id, canonical_key),
                    )
                    self._connection.execute(
                        "DELETE FROM profile_items WHERE user_id=? AND canonical_key=?",
                        (user_id, canonical_key),
                    )
                    self._connection.execute(
                        "DELETE FROM memory_items WHERE user_id=? AND canonical_key=?",
                        (user_id, canonical_key),
                    )
                    self._connection.execute(
                        """INSERT INTO memory_deletions(user_id, canonical_key_hash, deleted_at)
                           VALUES (?, ?, ?)
                           ON CONFLICT(user_id, canonical_key_hash) DO UPDATE SET
                               deleted_at=excluded.deleted_at""",
                        (user_id, canonical_hash, now),
                    )
                self._connection.commit()
            except Exception:
                self._connection.rollback()
                raise
        return [dict(row) for row in rows]

    def conversation_user_messages_for_backfill(
        self,
        user_id: str,
        *,
        thread_id: str | None = None,
        limit: int = 500,
    ) -> tuple[int, list[dict[str, Any]]]:
        bounded = max(1, min(int(limit), 2000))
        with self._lock:
            params: list[Any] = [user_id]
            thread_filter = ""
            if thread_id:
                thread_filter = " AND thread_id=?"
                params.append(thread_id)
            cutoff_row = self._connection.execute(
                f"""SELECT COALESCE(MAX(row_id), 0) AS row_id
                    FROM conversation_messages
                    WHERE user_id=? AND role='user'{thread_filter}""",
                tuple(params),
            ).fetchone()
            cutoff = int(cutoff_row["row_id"] if cutoff_row is not None else 0)
            rows = self._connection.execute(
                f"""SELECT row_id, message_id, thread_id, user_id, content, created_at
                    FROM conversation_messages
                    WHERE user_id=? AND role='user'{thread_filter} AND row_id<=?
                    ORDER BY row_id LIMIT ?""",
                (*params, cutoff, bounded),
            ).fetchall()
        return cutoff, [dict(row) for row in rows]

    def create_memory_backfill_preview(
        self,
        user_id: str,
        *,
        thread_id: str | None,
        cutoff_row_id: int,
        ruleset_version: str,
        signals: Sequence[NormalizedMemorySignal],
        review_outcomes: dict[tuple[str, str], Sequence[MemoryDecisionOutcome]] | None = None,
    ) -> dict[str, Any]:
        run_id = uuid4().hex
        now = datetime.now(timezone.utc).isoformat()
        with self._lock:
            try:
                self._connection.execute("BEGIN IMMEDIATE")
                self._connection.execute(
                    """INSERT INTO memory_backfill_runs(
                           run_id, user_id, thread_id, cutoff_row_id,
                           ruleset_version, status, created_at
                       ) VALUES (?, ?, ?, ?, ?, 'previewed', ?)""",
                    (run_id, user_id, thread_id, int(cutoff_row_id), ruleset_version, now),
                )
                candidate_rows = []
                for signal in signals:
                    candidate_outcomes = list(
                        (review_outcomes or {}).get(
                            (signal.source_message_id, signal.canonical_key), ()
                        )
                    )[:24]
                    raw = json.dumps(
                        [
                            run_id,
                            signal.source_message_id,
                            signal.canonical_key,
                            signal.polarity,
                        ],
                        ensure_ascii=False,
                        separators=(",", ":"),
                    )
                    candidate_id = sha256(raw.encode("utf-8")).hexdigest()
                    encoded = json.dumps(
                        {
                            "signal": signal.model_dump(mode="json"),
                            "review_outcomes": [
                                item.model_dump(mode="json") for item in candidate_outcomes
                            ],
                        },
                        ensure_ascii=False,
                        separators=(",", ":"),
                    )
                    cursor = self._connection.execute(
                        """INSERT OR IGNORE INTO memory_backfill_candidates(
                               candidate_id, run_id, user_id, source_thread_id,
                               source_message_id, canonical_key, candidate_json,
                               created_at
                           ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                        (
                            candidate_id,
                            run_id,
                            user_id,
                            signal.source_thread_id,
                            signal.source_message_id,
                            signal.canonical_key,
                            encoded,
                            now,
                        ),
                    )
                    if cursor.rowcount:
                        candidate_rows.append(
                            {
                                "candidate_id": candidate_id,
                                "run_id": run_id,
                                "source_thread_id": signal.source_thread_id,
                                "source_message_id": signal.source_message_id,
                                "signal": signal.model_dump(mode="json"),
                                "review_outcomes": [
                                    item.model_dump(mode="json") for item in candidate_outcomes
                                ],
                                "conflict": None,
                            }
                        )
                self._connection.commit()
            except Exception:
                self._connection.rollback()
                raise
        return {
            "run_id": run_id,
            "user_id": user_id,
            "status": "previewed",
            "cutoff_row_id": int(cutoff_row_id),
            "candidates": candidate_rows,
        }

    def memory_backfill_run(self, user_id: str, run_id: str) -> dict[str, Any] | None:
        with self._lock:
            run = self._connection.execute(
                "SELECT * FROM memory_backfill_runs WHERE user_id=? AND run_id=?",
                (user_id, run_id),
            ).fetchone()
            if run is None:
                return None
            candidates = self._connection.execute(
                """SELECT * FROM memory_backfill_candidates
                   WHERE user_id=? AND run_id=? ORDER BY created_at, candidate_id""",
                (user_id, run_id),
            ).fetchall()
        result = dict(run)
        decoded_candidates = []
        for row in candidates:
            encoded = json.loads(str(row["candidate_json"]))
            if isinstance(encoded, dict) and "signal" in encoded:
                signal = encoded["signal"]
                outcomes = encoded.get("review_outcomes") or []
            else:
                signal = encoded
                outcomes = []
            decoded_candidates.append(
                {
                    "candidate_id": str(row["candidate_id"]),
                    "run_id": str(row["run_id"]),
                    "source_thread_id": str(row["source_thread_id"]),
                    "source_message_id": str(row["source_message_id"]),
                    "signal": signal,
                    "review_outcomes": outcomes,
                    "conflict": row["conflict"],
                    "committed": bool(row["committed"]),
                }
            )
        result["candidates"] = decoded_candidates
        return result

    def latest_memory_backfill_preview(self, user_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._connection.execute(
                """SELECT run_id FROM memory_backfill_runs
                   WHERE user_id=? AND status='previewed'
                   ORDER BY created_at DESC LIMIT 1""",
                (user_id,),
            ).fetchone()
        if row is None:
            return None
        return self.memory_backfill_run(user_id, str(row["run_id"]))

    def mark_memory_backfill_committed(
        self,
        user_id: str,
        run_id: str,
        candidate_ids: Sequence[str],
    ) -> bool:
        now = datetime.now(timezone.utc).isoformat()
        with self._lock:
            run = self._connection.execute(
                "SELECT status FROM memory_backfill_runs WHERE user_id=? AND run_id=?",
                (user_id, run_id),
            ).fetchone()
            if run is None:
                raise KeyError("backfill_run_not_found")
            if str(run["status"]) == "committed":
                return False
            selected = list(dict.fromkeys(str(item) for item in candidate_ids))
            if selected:
                placeholders = ",".join("?" for _ in selected)
                rows = self._connection.execute(
                    f"""SELECT candidate_id FROM memory_backfill_candidates
                        WHERE user_id=? AND run_id=? AND candidate_id IN ({placeholders})""",
                    (user_id, run_id, *selected),
                ).fetchall()
                if len(rows) != len(selected):
                    raise ValueError("invalid_backfill_candidate")
                self._connection.execute(
                    f"""UPDATE memory_backfill_candidates SET committed=1
                        WHERE user_id=? AND run_id=? AND candidate_id IN ({placeholders})""",
                    (user_id, run_id, *selected),
                )
            self._connection.execute(
                """UPDATE memory_backfill_runs SET status='committed', committed_at=?
                   WHERE user_id=? AND run_id=?""",
                (now, user_id, run_id),
            )
            self._connection.commit()
        return True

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

    def save_trace_events(
        self,
        trace_id: str,
        events: Sequence[AgentTraceEvent | dict[str, Any]],
    ) -> None:
        rows = []
        for value in events:
            event = value if isinstance(value, AgentTraceEvent) else AgentTraceEvent.model_validate(value)
            payload = event.model_dump(mode="json")
            rows.append(
                (
                    trace_id,
                    event.sequence,
                    payload["recorded_at"],
                    event.node,
                    event.status,
                    event.elapsed_ms,
                    json.dumps(payload, ensure_ascii=False, separators=(",", ":")),
                )
            )
        if not rows:
            return
        with self._lock:
            self._connection.executemany(
                """INSERT INTO agent_trace_events(
                    trace_id, sequence, recorded_at, node, status, elapsed_ms, event_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(trace_id, sequence) DO UPDATE SET
                    recorded_at=excluded.recorded_at,
                    node=excluded.node,
                    status=excluded.status,
                    elapsed_ms=excluded.elapsed_ms,
                    event_json=excluded.event_json""",
                rows,
            )
            self._connection.commit()

    def trace_events(self, trace_id: str) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._connection.execute(
                """SELECT event_json FROM agent_trace_events
                   WHERE trace_id=? ORDER BY sequence""",
                (trace_id,),
            ).fetchall()
        return [json.loads(row["event_json"]) for row in rows]

    def reserve_effect(
        self,
        idempotency_key: str,
        trace_id: str,
        effect_type: str,
        payload: dict[str, Any],
        *,
        candidate_id: str | None = None,
        cooldown_key: str | None = None,
    ) -> bool:
        now = datetime.now(timezone.utc).isoformat()
        with self._lock:
            cursor = self._connection.execute(
                """INSERT OR IGNORE INTO agent_effects(
                    idempotency_key, trace_id, effect_type, candidate_id, cooldown_key,
                    status, payload_json, created_at
                ) VALUES (?, ?, ?, ?, ?, 'reserved', ?, ?)""",
                (
                    idempotency_key,
                    trace_id,
                    effect_type,
                    candidate_id,
                    cooldown_key,
                    json.dumps(payload, ensure_ascii=False, separators=(",", ":")),
                    now,
                ),
            )
            if not cursor.rowcount and effect_type == "proactive_notification":
                # Only an explicitly withheld, never published notification may be retried.
                cursor = self._connection.execute(
                    """UPDATE agent_effects
                       SET trace_id=?, payload_json=?, created_at=?, completed_at=NULL,
                           status='reserved', result_json='{}'
                       WHERE idempotency_key=? AND candidate_id=? AND status='blocked'
                         AND effect_type='proactive_notification'""",
                    (trace_id, json.dumps(payload), now, idempotency_key, candidate_id),
                )
            self._connection.commit()
        return cursor.rowcount == 1

    def complete_effect(
        self,
        idempotency_key: str,
        *,
        status: str = "completed",
        result: dict[str, Any] | None = None,
    ) -> bool:
        if status not in {"completed", "failed", "blocked"}:
            raise ValueError("Unsupported effect status")
        with self._lock:
            cursor = self._connection.execute(
                """UPDATE agent_effects SET status=?, result_json=?, completed_at=?
                   WHERE idempotency_key=? AND status='reserved'""",
                (
                    status,
                    json.dumps(result or {}, ensure_ascii=False, separators=(",", ":")),
                    datetime.now(timezone.utc).isoformat(),
                    idempotency_key,
                ),
            )
            self._connection.commit()
        return cursor.rowcount == 1

    def effect(self, idempotency_key: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._connection.execute(
                "SELECT * FROM agent_effects WHERE idempotency_key=?",
                (idempotency_key,),
            ).fetchone()
        if row is None:
            return None
        value = dict(row)
        value["payload"] = json.loads(value.pop("payload_json"))
        value["result"] = json.loads(value.pop("result_json"))
        return value

    def last_completed_effect(self, cooldown_key: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._connection.execute(
                """SELECT * FROM agent_effects
                   WHERE cooldown_key=? AND status='completed'
                   ORDER BY completed_at DESC LIMIT 1""",
                (cooldown_key,),
            ).fetchone()
        if row is None:
            return None
        value = dict(row)
        value["payload"] = json.loads(value.pop("payload_json"))
        value["result"] = json.loads(value.pop("result_json"))
        return value

    def save_reminder_decision(
        self,
        candidate_id: str,
        trace_id: str,
        action: str,
        *,
        rationale: str = "",
        defer_until: datetime | None = None,
        payload: dict[str, Any] | None = None,
        status: str | None = None,
    ) -> str:
        if action not in {"notify_now", "defer", "suppress"}:
            raise ValueError("Unsupported reminder action")
        decision_id = uuid4().hex
        now = datetime.now(timezone.utc).isoformat()
        decision_status = status or ("pending" if action == "defer" else "completed")
        with self._lock:
            self._connection.execute(
                """INSERT INTO reminder_decisions(
                    decision_id, candidate_id, trace_id, action, rationale, defer_until,
                    status, payload_json, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    decision_id,
                    candidate_id,
                    trace_id,
                    action,
                    rationale,
                    self._utc_iso(defer_until) if defer_until else None,
                    decision_status,
                    json.dumps(payload or {}, ensure_ascii=False, separators=(",", ":")),
                    now,
                    now,
                ),
            )
            self._connection.commit()
            if action == "defer" and decision_status == "pending":
                self.reminders_pending.set()
        return decision_id

    def _sync_reminder_signal(self) -> None:
        """Called under _lock so a late clear cannot hide a concurrent enqueue."""
        pending = self._connection.execute(
            "SELECT 1 FROM reminder_decisions WHERE status='pending' AND action='defer' LIMIT 1"
        ).fetchone()
        if pending:
            self.reminders_pending.set()
        else:
            self.reminders_pending.clear()

    def has_reminder_action(self, trace_id: str, candidate_id: str, action: str) -> bool:
        with self._lock:
            return self._connection.execute(
                """SELECT 1 FROM reminder_decisions
                   WHERE candidate_id=? AND trace_id=? AND action=? LIMIT 1""",
                (candidate_id, trace_id, action),
            ).fetchone() is not None

    def defer_desktop_need(self, candidate: ReminderCandidate) -> str:
        """Keep one outstanding reason per user/kind, independently of a popup's expiry."""
        trace = f"desktop_recheck:{candidate.cooldown_key}"
        payload = {"candidate": candidate.model_dump(mode="json")}
        current = datetime.now(timezone.utc)
        with self._lock:
            row = self._connection.execute(
                """SELECT decision_id, candidate_id, payload_json FROM reminder_decisions
                   WHERE trace_id=? AND action='defer' AND status='pending' LIMIT 1""",
                (trace,),
            ).fetchone()
            if row is None:
                return self.save_reminder_decision(
                    candidate.candidate_id, trace, "defer", rationale="desktop_recheck",
                    defer_until=current, payload=payload,
                )
            if row["candidate_id"] != candidate.candidate_id:
                prior = ReminderCandidate.model_validate(json.loads(row["payload_json"])["candidate"])
                if candidate.observed_at >= prior.observed_at:
                    self._connection.execute(
                        """UPDATE reminder_decisions SET candidate_id=?, payload_json=?, updated_at=?
                           WHERE decision_id=? AND status='pending'""",
                        (candidate.candidate_id, json.dumps(payload), current.isoformat(), row["decision_id"]),
                    )
                    self._connection.commit()
            return row["decision_id"]

    def withhold_notification(self, trace_id: str, idempotency_key: str, decision_id: str) -> None:
        """A protected activity began between authorization and delivery to the SSE broker."""
        now = datetime.now(timezone.utc).isoformat()
        with self._lock, self._connection:
            result = self._connection.execute(
                """UPDATE agent_effects SET status='blocked', result_json='{}'
                   WHERE trace_id=? AND idempotency_key=? AND effect_type='proactive_notification'
                     AND status='completed'""",
                (trace_id, idempotency_key),
            )
            if result.rowcount:
                self._connection.execute(
                    """UPDATE reminder_decisions SET status='cancelled', updated_at=?
                       WHERE trace_id=? AND decision_id=? AND action='notify_now'""",
                    (now, trace_id, decision_id),
                )

    def due_reminder_decisions(
        self,
        now: datetime | None = None,
        *,
        limit: int = 20,
    ) -> list[dict[str, Any]]:
        boundary = self._utc_iso(now or datetime.now(timezone.utc))
        safe_limit = max(1, min(int(limit), 100))
        with self._lock:
            rows = self._connection.execute(
                """SELECT * FROM reminder_decisions
                   WHERE action='defer' AND status='pending' AND defer_until<=?
                   ORDER BY defer_until, created_at LIMIT ?""",
                (boundary, safe_limit),
            ).fetchall()
        values = []
        for row in rows:
            value = dict(row)
            value["payload"] = json.loads(value.pop("payload_json"))
            values.append(value)
        return values

    def reminder_decisions_range(
        self,
        started_at: datetime,
        ended_at: datetime,
        *,
        limit: int = 2000,
    ) -> list[dict[str, Any]]:
        start = self._utc_iso(started_at)
        end = self._utc_iso(ended_at)
        if end <= start:
            raise ValueError("ended_at must be after started_at")
        safe_limit = max(1, min(int(limit), 10000))
        with self._lock:
            rows = self._connection.execute(
                """SELECT decision_id, candidate_id, trace_id, action, rationale,
                          defer_until, status, created_at, updated_at
                   FROM reminder_decisions
                   WHERE created_at>=? AND created_at<?
                   ORDER BY created_at LIMIT ?""",
                (start, end, safe_limit),
            ).fetchall()
        return [dict(row) for row in rows]

    def update_reminder_decision(self, decision_id: str, status: str) -> bool:
        if status not in {"completed", "cancelled", "expired"}:
            raise ValueError("Unsupported reminder decision status")
        with self._lock:
            cursor = self._connection.execute(
                """UPDATE reminder_decisions SET status=?, updated_at=?
                   WHERE decision_id=? AND status='pending'""",
                (status, datetime.now(timezone.utc).isoformat(), decision_id),
            )
            self._connection.commit()
            self._sync_reminder_signal()
        return cursor.rowcount == 1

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
            "memory_mentions",
            "profile_items",
            "memory_relations",
            "memory_deletions",
            "memory_backfill_runs",
            "memory_backfill_candidates",
            "memory_semantic_reviews",
            "kg_nodes",
            "kg_edges",
            "kg_evidence",
            "profile_change_events",
            "kg_projection_state",
            "kg_layout_preferences",
            "wellness_alerts",
            "agent_trace_events",
            "agent_effects",
            "reminder_decisions",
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
