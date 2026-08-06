"""Small, thread-safe SQLite repository for collector records."""

from __future__ import annotations

import json
import sqlite3
import threading
from pathlib import Path
from typing import Any

from .models import (
    PolarH10Sample,
    PolarVerityPpgFrame,
    RawPacket,
    ReceivedFile,
    SensorSample,
    utc_now_iso,
)


SCHEMA = """
PRAGMA journal_mode=WAL;
PRAGMA foreign_keys=ON;

CREATE TABLE IF NOT EXISTS collector_sessions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    mode TEXT NOT NULL,
    started_at TEXT NOT NULL,
    ended_at TEXT,
    status TEXT NOT NULL,
    error_message TEXT,
    metadata_json TEXT
);

CREATE TABLE IF NOT EXISTS raw_packets (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id INTEGER,
    source_type TEXT NOT NULL,
    timestamp TEXT NOT NULL,
    device_name TEXT,
    device_address TEXT,
    channel TEXT,
    payload_hex TEXT,
    payload_text TEXT,
    payload_len INTEGER,
    parser_name TEXT NOT NULL,
    parsed_json TEXT,
    FOREIGN KEY(session_id) REFERENCES collector_sessions(id)
);

CREATE TABLE IF NOT EXISTS received_files (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id INTEGER,
    source_type TEXT NOT NULL,
    filename TEXT NOT NULL,
    mime_type TEXT,
    file_size INTEGER NOT NULL,
    sha256 TEXT NOT NULL,
    storage_path TEXT NOT NULL,
    received_at TEXT NOT NULL,
    metadata_json TEXT,
    FOREIGN KEY(session_id) REFERENCES collector_sessions(id)
);

CREATE TABLE IF NOT EXISTS sensor_samples (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id INTEGER,
    source_type TEXT NOT NULL,
    sensor_type TEXT NOT NULL,
    timestamp TEXT NOT NULL,
    value_json TEXT NOT NULL,
    confidence REAL,
    quality TEXT,
    FOREIGN KEY(session_id) REFERENCES collector_sessions(id)
);

CREATE TABLE IF NOT EXISTS polar_h10_samples (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id INTEGER,
    timestamp TEXT NOT NULL,
    device_address TEXT,
    heart_rate_bpm INTEGER NOT NULL,
    rr_intervals_json TEXT NOT NULL,
    rr_count INTEGER NOT NULL,
    sensor_contact_status TEXT,
    energy_expended INTEGER,
    raw_payload_hex TEXT NOT NULL,
    FOREIGN KEY(session_id) REFERENCES collector_sessions(id)
);

CREATE TABLE IF NOT EXISTS polar_verity_ppg_frames (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id INTEGER,
    timestamp TEXT NOT NULL,
    device_address TEXT,
    pmd_timestamp_ns INTEGER NOT NULL,
    sample_rate_hz INTEGER NOT NULL,
    frame_type INTEGER NOT NULL,
    compressed INTEGER NOT NULL,
    sample_count INTEGER NOT NULL,
    channels_json TEXT NOT NULL,
    ambient_json TEXT NOT NULL,
    raw_payload_hex TEXT NOT NULL,
    FOREIGN KEY(session_id) REFERENCES collector_sessions(id)
);

CREATE TABLE IF NOT EXISTS ble_devices (
    address TEXT PRIMARY KEY,
    name TEXT,
    service_uuids_json TEXT NOT NULL DEFAULT '[]',
    last_rssi INTEGER,
    last_seen_at TEXT NOT NULL,
    last_connected_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_raw_packets_time ON raw_packets(timestamp);
CREATE INDEX IF NOT EXISTS idx_received_files_time ON received_files(received_at);
CREATE INDEX IF NOT EXISTS idx_sensor_samples_time ON sensor_samples(timestamp);
CREATE INDEX IF NOT EXISTS idx_polar_samples_time ON polar_h10_samples(timestamp);
CREATE INDEX IF NOT EXISTS idx_verity_ppg_time ON polar_verity_ppg_frames(timestamp);
CREATE INDEX IF NOT EXISTS idx_ble_devices_connected ON ble_devices(last_connected_at DESC);
"""


def _json(value: Any) -> str | None:
    if value is None:
        return None
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


class SQLiteStorage:
    def __init__(self, db_path: str | Path = "data/local_collector.db") -> None:
        self.db_path = Path(db_path).resolve()
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._connection = sqlite3.connect(self.db_path, check_same_thread=False, timeout=10)
        self._connection.row_factory = sqlite3.Row
        with self._lock:
            self._connection.executescript(SCHEMA)
            self._backfill_ble_devices_from_sessions()
            self._connection.commit()

    def _backfill_ble_devices_from_sessions(self) -> None:
        """Migrate successfully opened BLE sessions from databases made before the registry."""

        rows = self._connection.execute(
            """SELECT started_at, metadata_json
            FROM collector_sessions
            WHERE mode='ble' AND metadata_json IS NOT NULL
            ORDER BY id DESC"""
        ).fetchall()
        for row in rows:
            try:
                metadata = json.loads(row["metadata_json"] or "{}")
            except (TypeError, json.JSONDecodeError):
                continue
            address = str(metadata.get("address") or "").strip()
            if not address:
                continue
            self._connection.execute(
                """INSERT OR IGNORE INTO ble_devices(
                    address, name, service_uuids_json, last_rssi, last_seen_at, last_connected_at
                ) VALUES (?, ?, '[]', NULL, ?, ?)""",
                (address, metadata.get("name"), row["started_at"], row["started_at"]),
            )

    def close(self) -> None:
        with self._lock:
            self._connection.close()

    def _execute(self, sql: str, values: tuple[Any, ...]) -> int:
        with self._lock:
            cursor = self._connection.execute(sql, values)
            self._connection.commit()
            return int(cursor.lastrowid)

    def create_session(self, mode: str, metadata: dict[str, Any] | None = None) -> int:
        return self._execute(
            "INSERT INTO collector_sessions(mode, started_at, status, metadata_json) VALUES (?, ?, ?, ?)",
            (mode, utc_now_iso(), "running", _json(metadata)),
        )

    def finish_session(self, session_id: int, status: str = "completed", error_message: str | None = None) -> None:
        self._execute(
            "UPDATE collector_sessions SET ended_at=?, status=?, error_message=? WHERE id=?",
            (utc_now_iso(), status, error_message, session_id),
        )

    def insert_raw_packet(self, packet: RawPacket, session_id: int | None = None) -> int:
        return self._execute(
            """INSERT INTO raw_packets(
                session_id, source_type, timestamp, device_name, device_address, channel,
                payload_hex, payload_text, payload_len, parser_name, parsed_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                session_id, packet.source_type, packet.timestamp, packet.device_name,
                packet.device_address, packet.channel, packet.payload_hex, packet.payload_text,
                packet.payload_len, packet.parser_name, _json(packet.parsed_json),
            ),
        )

    def insert_received_file(self, item: ReceivedFile, session_id: int | None = None) -> int:
        return self._execute(
            """INSERT INTO received_files(
                session_id, source_type, filename, mime_type, file_size, sha256,
                storage_path, received_at, metadata_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                session_id, item.source_type, item.filename, item.mime_type, item.file_size,
                item.sha256, item.storage_path, item.received_at, _json(item.metadata_json),
            ),
        )

    def insert_sensor_sample(self, sample: SensorSample, session_id: int | None = None) -> int:
        return self._execute(
            """INSERT INTO sensor_samples(
                session_id, source_type, sensor_type, timestamp, value_json, confidence, quality
            ) VALUES (?, ?, ?, ?, ?, ?, ?)""",
            (
                session_id, sample.source_type, sample.sensor_type, sample.timestamp,
                _json(sample.value_json), sample.confidence, sample.quality,
            ),
        )

    def insert_polar_sample(self, sample: PolarH10Sample, session_id: int | None = None) -> int:
        return self._execute(
            """INSERT INTO polar_h10_samples(
                session_id, timestamp, device_address, heart_rate_bpm, rr_intervals_json,
                rr_count, sensor_contact_status, energy_expended, raw_payload_hex
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                session_id, sample.timestamp, sample.device_address, sample.heart_rate_bpm,
                _json(sample.rr_intervals_ms), len(sample.rr_intervals_ms),
                sample.sensor_contact_status, sample.energy_expended, sample.raw_payload_hex,
            ),
        )

    def insert_polar_verity_ppg_frame(
        self,
        frame: PolarVerityPpgFrame,
        session_id: int | None = None,
    ) -> int:
        return self._execute(
            """INSERT INTO polar_verity_ppg_frames(
                session_id, timestamp, device_address, pmd_timestamp_ns, sample_rate_hz,
                frame_type, compressed, sample_count, channels_json, ambient_json,
                raw_payload_hex
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                session_id,
                frame.timestamp,
                frame.device_address,
                frame.pmd_timestamp_ns,
                frame.sample_rate_hz,
                frame.frame_type,
                int(frame.compressed),
                len(frame.channels),
                _json(frame.channels),
                _json(frame.ambient),
                frame.raw_payload_hex,
            ),
        )

    def remember_ble_device(
        self,
        address: str,
        name: str | None,
        service_uuids: list[str] | None = None,
        rssi: int | None = None,
    ) -> None:
        """Persist a device only after a successful GATT connection."""

        now = utc_now_iso()
        normalized_services = sorted({str(value).lower() for value in service_uuids or []})
        self._execute(
            """INSERT INTO ble_devices(
                address, name, service_uuids_json, last_rssi, last_seen_at, last_connected_at
            ) VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(address) DO UPDATE SET
                name=COALESCE(excluded.name, ble_devices.name),
                service_uuids_json=CASE
                    WHEN excluded.service_uuids_json='[]' THEN ble_devices.service_uuids_json
                    ELSE excluded.service_uuids_json
                END,
                last_rssi=COALESCE(excluded.last_rssi, ble_devices.last_rssi),
                last_seen_at=excluded.last_seen_at,
                last_connected_at=excluded.last_connected_at""",
            (address, name, _json(normalized_services), rssi, now, now),
        )

    def known_ble_devices(self, limit: int = 20) -> list[dict[str, Any]]:
        safe_limit = max(1, min(int(limit), 100))
        with self._lock:
            rows = self._connection.execute(
                "SELECT * FROM ble_devices ORDER BY last_connected_at DESC LIMIT ?",
                (safe_limit,),
            ).fetchall()
        result: list[dict[str, Any]] = []
        for row in rows:
            value = dict(row)
            value["service_uuids"] = json.loads(value.pop("service_uuids_json") or "[]")
            value["registered"] = True
            value["available"] = False
            value["rssi"] = value.pop("last_rssi")
            result.append(value)
        return result

    def recent_files(self, limit: int = 100) -> list[dict[str, Any]]:
        safe_limit = max(1, min(int(limit), 1000))
        with self._lock:
            rows = self._connection.execute(
                "SELECT * FROM received_files ORDER BY id DESC LIMIT ?", (safe_limit,)
            ).fetchall()
        return [dict(row) for row in rows]

    def count(self, table: str) -> int:
        allowed = {
            "collector_sessions",
            "raw_packets",
            "received_files",
            "sensor_samples",
            "polar_h10_samples",
            "polar_verity_ppg_frames",
            "ble_devices",
        }
        if table not in allowed:
            raise ValueError(f"Unsupported table: {table}")
        with self._lock:
            row = self._connection.execute(f"SELECT COUNT(*) AS count FROM {table}").fetchone()
        return int(row["count"])
