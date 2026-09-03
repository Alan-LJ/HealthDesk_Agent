"""Hierarchical, local-only health records built from the two runtime databases.

SQLite remains the source of truth for live collection.  This module creates
portable daily records and deterministic weekly/monthly summaries without
copying camera frames or sending personal data to an LLM.
"""

from __future__ import annotations

import gzip
import json
import math
import re
import sqlite3
import statistics
from collections import Counter
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Iterable

from .schemas import AgentThresholds


ARCHIVE_SCHEMA_VERSION = "1.0"
BEIJING_TIME = timezone(timedelta(hours=8), name="Asia/Shanghai")
DISCLAIMER = "仅用于办公健康趋势整理，不用于医疗诊断。"


def _parse_timestamp(value: str) -> datetime:
    parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _local_iso(value: str) -> str:
    return _parse_timestamp(value).astimezone(BEIJING_TIME).isoformat()


def _utc_day_bounds(day: date) -> tuple[datetime, datetime]:
    start = datetime.combine(day, time.min, tzinfo=BEIJING_TIME)
    end = start + timedelta(days=1)
    return start.astimezone(timezone.utc), end.astimezone(timezone.utc)


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _rounded(value: float | int | None, digits: int = 2) -> float | int | None:
    if value is None:
        return None
    result = round(float(value), digits)
    return int(result) if result.is_integer() else result


def _percentile(values: list[float], fraction: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    position = (len(ordered) - 1) * fraction
    lower = math.floor(position)
    upper = math.ceil(position)
    if lower == upper:
        return ordered[lower]
    return ordered[lower] + (ordered[upper] - ordered[lower]) * (position - lower)


def numeric_stats(values: Iterable[Any]) -> dict[str, Any]:
    """Return the shared bounded numeric summary used by archives and Agent tools."""

    normalized = [float(value) for value in values if _is_number(value)]
    if not normalized:
        return {
            "count": 0,
            "min": None,
            "max": None,
            "mean": None,
            "median": None,
            "p05": None,
            "p95": None,
        }
    return {
        "count": len(normalized),
        "min": _rounded(min(normalized)),
        "max": _rounded(max(normalized)),
        "mean": _rounded(statistics.fmean(normalized)),
        "median": _rounded(statistics.median(normalized)),
        "p05": _rounded(_percentile(normalized, 0.05)),
        "p95": _rounded(_percentile(normalized, 0.95)),
    }


def _safe_json(value: Any, fallback: Any) -> Any:
    if value in (None, ""):
        return fallback
    try:
        return json.loads(value)
    except (TypeError, json.JSONDecodeError):
        return fallback


def _sanitize_user_id(value: str) -> str:
    candidate = re.sub(r"[^A-Za-z0-9._-]+", "-", str(value).strip()).strip(".-")
    return candidate[:80] or "local-user"


def _write_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
        newline="\n",
    )


def _write_jsonl_gzip(path: Path, rows: Iterable[dict[str, Any]]) -> int:
    path.parent.mkdir(parents=True, exist_ok=True)
    count = 0
    with gzip.open(path, "wt", encoding="utf-8", newline="\n", compresslevel=6) as stream:
        for row in rows:
            stream.write(json.dumps(row, ensure_ascii=False, separators=(",", ":")))
            stream.write("\n")
            count += 1
    return count


def _metric_events(
    events: Iterable[dict[str, Any]], key: str, validator: Callable[[float], bool]
) -> list[tuple[datetime, float]]:
    result: list[tuple[datetime, float]] = []
    for event in events:
        value = event.get("payload", {}).get(key)
        if not _is_number(value):
            continue
        number = float(value)
        if validator(number):
            result.append((_parse_timestamp(event["observed_at"]), number))
    return sorted(result, key=lambda item: item[0])


def _duration_summary(
    samples: list[tuple[datetime, float]],
    predicate: Callable[[float], bool],
    max_gap_seconds: float,
) -> tuple[float, float]:
    """Return monitored and matching duration using bounded adjacent intervals."""

    monitored = 0.0
    matching = 0.0
    for current, following in zip(samples, samples[1:]):
        delta = (following[0] - current[0]).total_seconds()
        if delta <= 0 or delta > max_gap_seconds:
            continue
        monitored += delta
        if predicate(current[1]):
            matching += delta
    return monitored, matching


class HealthArchiveBuilder:
    """Export local runtime history into daily, weekly and monthly documents."""

    def __init__(
        self,
        agent_db: str | Path = "data/healthdesk_agent.db",
        collector_db: str | Path = "data/local_collector.db",
        output_root: str | Path = "health_records",
        user_id: str = "local-user",
    ) -> None:
        self.agent_db = Path(agent_db).resolve()
        self.collector_db = Path(collector_db).resolve()
        self.output_root = Path(output_root).resolve()
        self.user_id = _sanitize_user_id(user_id)
        self.user_root = self.output_root / "users" / self.user_id

    @staticmethod
    def _connect(path: Path) -> sqlite3.Connection | None:
        if not path.exists():
            return None
        connection = sqlite3.connect(path, timeout=15)
        connection.row_factory = sqlite3.Row
        return connection

    @staticmethod
    def _table_exists(connection: sqlite3.Connection, table_name: str) -> bool:
        row = connection.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table_name,)
        ).fetchone()
        return row is not None

    def _thresholds(self) -> AgentThresholds:
        connection = self._connect(self.agent_db)
        if connection is None:
            return AgentThresholds()
        try:
            if not self._table_exists(connection, "settings"):
                return AgentThresholds()
            row = connection.execute(
                "SELECT value_json FROM settings WHERE key='thresholds'"
            ).fetchone()
            return AgentThresholds.model_validate_json(row["value_json"]) if row else AgentThresholds()
        except (sqlite3.Error, ValueError):
            return AgentThresholds()
        finally:
            connection.close()

    def _features(self, start: datetime, end: datetime) -> list[dict[str, Any]]:
        connection = self._connect(self.agent_db)
        if connection is None:
            return []
        try:
            if not self._table_exists(connection, "feature_events"):
                return []
            rows = connection.execute(
                """SELECT id, sensor_kind, sensor_id, observed_at, received_at, sequence,
                          quality, confidence, payload_json
                   FROM feature_events
                   WHERE observed_at>=? AND observed_at<?
                   ORDER BY observed_at, id""",
                (start.isoformat(), end.isoformat()),
            ).fetchall()
            result = []
            for row in rows:
                item = dict(row)
                item["payload"] = _safe_json(item.pop("payload_json"), {})
                item["observed_at_local"] = _local_iso(item["observed_at"])
                item["received_at_local"] = _local_iso(item["received_at"])
                result.append(item)
            return result
        finally:
            connection.close()

    def _agent_runs(self, start: datetime, end: datetime) -> list[dict[str, Any]]:
        connection = self._connect(self.agent_db)
        if connection is None:
            return []
        try:
            if not self._table_exists(connection, "agent_runs"):
                return []
            rows = connection.execute(
                """SELECT trace_id, created_at, task, output_json, trace_json
                   FROM agent_runs WHERE created_at>=? AND created_at<?
                   ORDER BY created_at, trace_id""",
                (start.isoformat(), end.isoformat()),
            ).fetchall()
            result = []
            for row in rows:
                item = dict(row)
                item["output"] = _safe_json(item.pop("output_json"), {})
                item["trace"] = _safe_json(item.pop("trace_json"), [])
                item["created_at_local"] = _local_iso(item["created_at"])
                result.append(item)
            return result
        finally:
            connection.close()

    def _ppg_frames(self, start: datetime, end: datetime) -> list[dict[str, Any]]:
        connection = self._connect(self.collector_db)
        if connection is None:
            return []
        try:
            if not self._table_exists(connection, "polar_verity_ppg_frames"):
                return []
            rows = connection.execute(
                """SELECT id, session_id, timestamp, device_address, pmd_timestamp_ns,
                          sample_rate_hz, frame_type, compressed, sample_count,
                          channels_json, ambient_json, raw_payload_hex
                   FROM polar_verity_ppg_frames
                   WHERE timestamp>=? AND timestamp<?
                   ORDER BY timestamp, id""",
                (start.isoformat(), end.isoformat()),
            ).fetchall()
            result = []
            for row in rows:
                item = dict(row)
                item["compressed"] = bool(item["compressed"])
                item["channels"] = _safe_json(item.pop("channels_json"), [])
                item["ambient"] = _safe_json(item.pop("ambient_json"), [])
                item["timestamp_local"] = _local_iso(item["timestamp"])
                result.append(item)
            return result
        finally:
            connection.close()

    def _available_range(self) -> tuple[date, date] | None:
        timestamps: list[str] = []
        sources = (
            (self.agent_db, "feature_events", "observed_at"),
            (self.agent_db, "agent_runs", "created_at"),
            (self.collector_db, "polar_verity_ppg_frames", "timestamp"),
        )
        for path, table_name, column in sources:
            connection = self._connect(path)
            if connection is None:
                continue
            try:
                if not self._table_exists(connection, table_name):
                    continue
                row = connection.execute(
                    f"SELECT MIN({column}) AS first_at, MAX({column}) AS last_at FROM {table_name}"
                ).fetchone()
                if row and row["first_at"]:
                    timestamps.extend((row["first_at"], row["last_at"]))
            finally:
                connection.close()
        if not timestamps:
            return None
        dates = [_parse_timestamp(value).astimezone(BEIJING_TIME).date() for value in timestamps]
        return min(dates), max(dates)

    def _day_path(self, day: date) -> Path:
        return self.user_root / "daily" / f"{day:%Y}" / f"{day:%m}" / day.isoformat()

    def _week_path(self, iso_year: int, iso_week: int) -> Path:
        return self.user_root / "weekly" / f"{iso_year:04d}" / f"{iso_year:04d}-W{iso_week:02d}"

    def _month_path(self, year: int, month: int) -> Path:
        return self.user_root / "monthly" / f"{year:04d}" / f"{year:04d}-{month:02d}"

    def _daily_summary(
        self,
        day: date,
        features: list[dict[str, Any]],
        runs: list[dict[str, Any]],
        ppg_frames: list[dict[str, Any]],
        thresholds: AgentThresholds,
    ) -> dict[str, Any]:
        start, end = _utc_day_bounds(day)
        ppg_events = [item for item in features if item["sensor_kind"] == "ppg_vital"]
        posture_events = [item for item in features if item["sensor_kind"] == "posture"]
        environment_events = [item for item in features if item["sensor_kind"] == "environment"]

        heart_samples = _metric_events(ppg_events, "heart_rate_bpm", lambda value: 0 < value <= 300)
        rr_values = [
            rr
            for event in ppg_events
            for rr in event.get("payload", {}).get("rr_intervals_ms", [])
            if _is_number(rr) and 200 <= float(rr) <= 3000
        ]
        rmssd_values = [
            event.get("payload", {}).get("rmssd_ms") for event in ppg_events
        ]
        posture_samples = _metric_events(posture_events, "score", lambda value: 0 <= value <= 100)
        distance_samples = _metric_events(
            posture_events, "screen_distance_cm", lambda value: 10 <= value <= 300
        )
        heart_monitored, _ = _duration_summary(heart_samples, lambda _value: True, 15)
        posture_monitored, posture_low = _duration_summary(
            posture_samples,
            lambda value: value < thresholds.posture_reminder_score,
            thresholds.posture_reminder_max_gap_sec,
        )
        distance_monitored, distance_close = _duration_summary(
            distance_samples,
            lambda value: value < thresholds.screen_distance_attention_cm,
            thresholds.posture_reminder_max_gap_sec,
        )

        quality_counts = Counter(str(item.get("quality") or "unknown") for item in features)
        kind_counts = Counter(item["sensor_kind"] for item in features)
        task_types: Counter[str] = Counter()
        risks: Counter[str] = Counter()
        tools: Counter[str] = Counter()
        pet_reasons: Counter[str] = Counter()
        runtimes: Counter[str] = Counter()
        for run in runs:
            output = run.get("output") if isinstance(run.get("output"), dict) else {}
            task_types.update([str(output.get("task_type") or "unknown")])
            risks.update(str(value) for value in output.get("risk_tags", []) if value)
            tools.update(str(value) for value in output.get("tools_used", []) if value)
            pet_action = output.get("pet_action") if isinstance(output.get("pet_action"), dict) else {}
            if pet_action.get("reason"):
                pet_reasons.update([str(pet_action["reason"])])
            runtimes.update([str(output.get("runtime") or "unknown")])

        frame_sample_count = sum(int(frame.get("sample_count") or 0) for frame in ppg_frames)
        raw_seconds = sum(
            int(frame.get("sample_count") or 0) / int(frame.get("sample_rate_hz") or 1)
            for frame in ppg_frames
            if int(frame.get("sample_rate_hz") or 0) > 0
        )
        heart_stats = numeric_stats(value for _at, value in heart_samples)
        posture_stats = numeric_stats(value for _at, value in posture_samples)
        distance_stats = numeric_stats(value for _at, value in distance_samples)
        posture_low_count = sum(
            1 for _at, value in posture_samples if value < thresholds.posture_reminder_score
        )
        distance_close_count = sum(
            1 for _at, value in distance_samples if value < thresholds.screen_distance_attention_cm
        )

        highlights: list[str] = []
        if ppg_frames:
            highlights.append(
                f"记录 Polar 原始 PPG {len(ppg_frames)} 帧、{frame_sample_count} 个多通道采样点。"
            )
        if heart_stats["count"]:
            highlights.append(
                f"心率有效记录 {heart_stats['count']} 条，日均 {heart_stats['mean']} BPM。"
            )
        if posture_stats["count"]:
            highlights.append(
                f"坐姿有效评分 {posture_stats['count']} 条，平均 {posture_stats['mean']} 分；"
                f"低于 {thresholds.posture_reminder_score} 分的估算时长为 {round(posture_low / 60, 1)} 分钟。"
            )
        if distance_stats["count"]:
            highlights.append(
                f"离屏距离有效记录 {distance_stats['count']} 条，平均 {distance_stats['mean']} cm；"
                f"低于 {thresholds.screen_distance_attention_cm:g} cm 的估算时长为 {round(distance_close / 60, 1)} 分钟。"
            )
        if runs:
            highlights.append(f"Agent 共执行 {len(runs)} 次，完整 Trace 已归档。")
        if not highlights:
            highlights.append("当天没有可归档的健康数据。")

        return {
            "schema_version": ARCHIVE_SCHEMA_VERSION,
            "user_id": self.user_id,
            "period": {
                "type": "day",
                "key": day.isoformat(),
                "timezone": "Asia/Shanghai",
                "start_at": start.astimezone(BEIJING_TIME).isoformat(),
                "end_at": end.astimezone(BEIJING_TIME).isoformat(),
            },
            "generated_at": datetime.now(timezone.utc).astimezone(BEIJING_TIME).isoformat(),
            "summary_generator": "local-deterministic-v1",
            "data_quality": {
                "feature_event_count": len(features),
                "feature_counts": dict(sorted(kind_counts.items())),
                "quality_counts": dict(sorted(quality_counts.items())),
                "raw_ppg_frame_count": len(ppg_frames),
                "agent_run_count": len(runs),
            },
            "ppg": {
                "raw_frame_count": len(ppg_frames),
                "raw_sample_count": frame_sample_count,
                "raw_recording_seconds": _rounded(raw_seconds),
                "sample_rates_hz": sorted(
                    {int(frame["sample_rate_hz"]) for frame in ppg_frames if frame.get("sample_rate_hz")}
                ),
                "heart_rate_bpm": heart_stats,
                "rr_interval_ms": numeric_stats(rr_values),
                "rmssd_ms": numeric_stats(rmssd_values),
                "estimated_monitoring_minutes": _rounded(heart_monitored / 60),
            },
            "posture": {
                "score": posture_stats,
                "reminder_threshold": thresholds.posture_reminder_score,
                "below_threshold_sample_count": posture_low_count,
                "below_threshold_ratio": _rounded(
                    posture_low_count / len(posture_samples) if posture_samples else None, 4
                ),
                "estimated_monitoring_minutes": _rounded(posture_monitored / 60),
                "estimated_below_threshold_minutes": _rounded(posture_low / 60),
            },
            "screen_distance": {
                "distance_cm": distance_stats,
                "attention_threshold_cm": thresholds.screen_distance_attention_cm,
                "too_close_sample_count": distance_close_count,
                "too_close_ratio": _rounded(
                    distance_close_count / len(distance_samples) if distance_samples else None, 4
                ),
                "estimated_monitoring_minutes": _rounded(distance_monitored / 60),
                "estimated_too_close_minutes": _rounded(distance_close / 60),
            },
            "environment": {
                "event_count": len(environment_events),
                "temperature_c": numeric_stats(
                    event.get("payload", {}).get("temperature_c") for event in environment_events
                ),
                "humidity_percent": numeric_stats(
                    event.get("payload", {}).get("humidity_percent") for event in environment_events
                ),
            },
            "agent_activity": {
                "run_count": len(runs),
                "task_types": dict(sorted(task_types.items())),
                "risk_tags": dict(risks.most_common()),
                "tools_used": dict(tools.most_common()),
                "pet_action_reasons": dict(pet_reasons.most_common()),
                "runtimes": dict(sorted(runtimes.items())),
            },
            "highlights": highlights,
            "disclaimer": DISCLAIMER,
        }

    @staticmethod
    def _daily_markdown(summary: dict[str, Any]) -> str:
        day = summary["period"]["key"]
        ppg = summary["ppg"]
        posture = summary["posture"]
        distance = summary["screen_distance"]
        heart = ppg["heart_rate_bpm"]
        posture_score = posture["score"]
        distance_stats = distance["distance_cm"]

        lines = [
            f"# {day} 健康日档案",
            "",
            "> 本摘要由本地确定性统计生成，未调用 LLM。",
            "",
            "## 当日概览",
            "",
        ]
        lines.extend(f"- {item}" for item in summary["highlights"])
        lines.extend(
            [
                "",
                "## 指标摘要",
                "",
                "| 数据项 | 有效记录 | 平均值 | 最小值 | 最大值 | 观察时长 |",
                "|---|---:|---:|---:|---:|---:|",
                f"| 心率 | {heart['count']} | {heart['mean'] or '—'} BPM | {heart['min'] or '—'} | {heart['max'] or '—'} | {ppg['estimated_monitoring_minutes'] or 0} 分钟 |",
                f"| 坐姿评分 | {posture_score['count']} | {posture_score['mean'] or '—'} 分 | {posture_score['min'] or '—'} | {posture_score['max'] or '—'} | {posture['estimated_monitoring_minutes'] or 0} 分钟 |",
                f"| 离屏距离 | {distance_stats['count']} | {distance_stats['mean'] or '—'} cm | {distance_stats['min'] or '—'} | {distance_stats['max'] or '—'} | {distance['estimated_monitoring_minutes'] or 0} 分钟 |",
                "",
                "## 关注事件",
                "",
                f"- 坐姿低于 {posture['reminder_threshold']} 分：{posture['below_threshold_sample_count']} 个样本，估算 {posture['estimated_below_threshold_minutes'] or 0} 分钟。",
                f"- 离屏距离低于 {distance['attention_threshold_cm']:g} cm：{distance['too_close_sample_count']} 个样本，估算 {distance['estimated_too_close_minutes'] or 0} 分钟。",
                f"- Agent 执行：{summary['agent_activity']['run_count']} 次；Trace 均保存在原始日志中。",
                "",
                "## 原始数据",
                "",
                "- [`raw/ppg_frames.jsonl.gz`](./raw/ppg_frames.jsonl.gz)：Polar PMD 原始 PPG 帧与通道值。",
                "- [`raw/features.jsonl.gz`](./raw/features.jsonl.gz)：心率、坐姿、离屏距离及环境结构化事件。",
                "- [`raw/agent_runs.jsonl.gz`](./raw/agent_runs.jsonl.gz)：Agent 输出与完整 Trace。",
                "- [`manifest.json`](./manifest.json)：文件说明、记录数和数据来源。",
                "",
                f"> {summary['disclaimer']}",
                "",
            ]
        )
        return "\n".join(lines)

    def build_day(self, day: date, include_empty: bool = False) -> dict[str, Any] | None:
        start, end = _utc_day_bounds(day)
        features = self._features(start, end)
        runs = self._agent_runs(start, end)
        ppg_frames = self._ppg_frames(start, end)
        if not include_empty and not (features or runs or ppg_frames):
            return None

        output = self._day_path(day)
        raw_dir = output / "raw"
        feature_count = _write_jsonl_gzip(raw_dir / "features.jsonl.gz", features)
        run_count = _write_jsonl_gzip(raw_dir / "agent_runs.jsonl.gz", runs)
        frame_count = _write_jsonl_gzip(raw_dir / "ppg_frames.jsonl.gz", ppg_frames)
        summary = self._daily_summary(day, features, runs, ppg_frames, self._thresholds())
        manifest = {
            "schema_version": ARCHIVE_SCHEMA_VERSION,
            "period": day.isoformat(),
            "timezone": "Asia/Shanghai",
            "generated_at": summary["generated_at"],
            "source_databases": {
                "agent": self.agent_db.name,
                "collector": self.collector_db.name,
            },
            "files": {
                "raw/features.jsonl.gz": {
                    "format": "gzip-jsonl",
                    "records": feature_count,
                    "description": "归一化传感器特征；坐姿事件同时包含离屏距离。",
                },
                "raw/agent_runs.jsonl.gz": {
                    "format": "gzip-jsonl",
                    "records": run_count,
                    "description": "Agent 输出、工具链和 Trace。",
                },
                "raw/ppg_frames.jsonl.gz": {
                    "format": "gzip-jsonl",
                    "records": frame_count,
                    "description": "Polar Verity Sense PMD 原始 PPG 帧。",
                },
                "summary.json": {"format": "json", "records": 1},
                "summary.md": {"format": "markdown", "records": 1},
            },
            "privacy": {
                "camera_frames_retained": False,
                "llm_used_for_summary": False,
                "local_only": True,
            },
        }
        _write_json(output / "manifest.json", manifest)
        _write_json(output / "summary.json", summary)
        (output / "summary.md").write_text(
            self._daily_markdown(summary), encoding="utf-8", newline="\n"
        )
        return summary

    @staticmethod
    def _weighted_stats(daily: list[dict[str, Any]], section: str, metric: str) -> dict[str, Any]:
        values = [item.get(section, {}).get(metric, {}) for item in daily]
        total = sum(int(item.get("count") or 0) for item in values)
        weighted = sum(
            float(item["mean"]) * int(item["count"])
            for item in values
            if _is_number(item.get("mean")) and int(item.get("count") or 0) > 0
        )
        minima = [float(item["min"]) for item in values if _is_number(item.get("min"))]
        maxima = [float(item["max"]) for item in values if _is_number(item.get("max"))]
        return {
            "count": total,
            "min": _rounded(min(minima)) if minima else None,
            "max": _rounded(max(maxima)) if maxima else None,
            "weighted_mean": _rounded(weighted / total) if total else None,
        }

    @staticmethod
    def _sum_counters(daily: list[dict[str, Any]], key: str) -> dict[str, int]:
        counter: Counter[str] = Counter()
        for item in daily:
            counter.update(item.get("agent_activity", {}).get(key, {}))
        return dict(counter.most_common())

    @staticmethod
    def _trend(daily: list[dict[str, Any]], section: str, metric: str) -> dict[str, Any]:
        points = [
            (item["period"]["key"], item.get(section, {}).get(metric, {}).get("mean"))
            for item in daily
        ]
        valid = [(key, float(value)) for key, value in points if _is_number(value)]
        if len(valid) < 2:
            return {"first_day": None, "last_day": None, "change": None}
        return {
            "first_day": {"date": valid[0][0], "value": _rounded(valid[0][1])},
            "last_day": {"date": valid[-1][0], "value": _rounded(valid[-1][1])},
            "change": _rounded(valid[-1][1] - valid[0][1]),
        }

    def _period_summary(
        self,
        period_type: str,
        key: str,
        start_day: date,
        end_day: date,
        daily: list[dict[str, Any]],
    ) -> dict[str, Any]:
        heart = self._weighted_stats(daily, "ppg", "heart_rate_bpm")
        posture = self._weighted_stats(daily, "posture", "score")
        distance = self._weighted_stats(daily, "screen_distance", "distance_cm")
        ppg_frames = sum(item["ppg"]["raw_frame_count"] for item in daily)
        ppg_samples = sum(item["ppg"]["raw_sample_count"] for item in daily)
        posture_low = sum(
            float(item["posture"].get("estimated_below_threshold_minutes") or 0)
            for item in daily
        )
        distance_close = sum(
            float(item["screen_distance"].get("estimated_too_close_minutes") or 0)
            for item in daily
        )
        agent_runs = sum(item["agent_activity"]["run_count"] for item in daily)
        highlights = [
            f"{len(daily)} 个有数据日，共归档 {ppg_frames} 帧原始 PPG。",
            f"心率加权均值 {heart['weighted_mean'] if heart['weighted_mean'] is not None else '—'} BPM；坐姿加权均值 {posture['weighted_mean'] if posture['weighted_mean'] is not None else '—'} 分。",
            f"低分坐姿估算累计 {round(posture_low, 1)} 分钟；离屏过近估算累计 {round(distance_close, 1)} 分钟。",
            f"Agent 共执行 {agent_runs} 次。",
        ]
        return {
            "schema_version": ARCHIVE_SCHEMA_VERSION,
            "user_id": self.user_id,
            "period": {
                "type": period_type,
                "key": key,
                "timezone": "Asia/Shanghai",
                "start_date": start_day.isoformat(),
                "end_date": end_day.isoformat(),
                "calendar_days": (end_day - start_day).days + 1,
                "days_with_data": len(daily),
            },
            "generated_at": datetime.now(timezone.utc).astimezone(BEIJING_TIME).isoformat(),
            "summary_generator": "daily-summary-aggregation-v1",
            "source_daily_records": [item["period"]["key"] for item in daily],
            "ppg": {
                "raw_frame_count": ppg_frames,
                "raw_sample_count": ppg_samples,
                "heart_rate_bpm": heart,
                "daily_mean_trend": self._trend(daily, "ppg", "heart_rate_bpm"),
            },
            "posture": {
                "score": posture,
                "estimated_below_threshold_minutes": _rounded(posture_low),
                "daily_mean_trend": self._trend(daily, "posture", "score"),
            },
            "screen_distance": {
                "distance_cm": distance,
                "estimated_too_close_minutes": _rounded(distance_close),
                "daily_mean_trend": self._trend(daily, "screen_distance", "distance_cm"),
            },
            "agent_activity": {
                "run_count": agent_runs,
                "task_types": self._sum_counters(daily, "task_types"),
                "risk_tags": self._sum_counters(daily, "risk_tags"),
                "tools_used": self._sum_counters(daily, "tools_used"),
                "pet_action_reasons": self._sum_counters(daily, "pet_action_reasons"),
            },
            "highlights": highlights,
            "disclaimer": DISCLAIMER,
        }

    def _period_markdown(self, summary: dict[str, Any]) -> str:
        period = summary["period"]
        label = "健康周摘要" if period["type"] == "week" else "健康月摘要"
        ppg = summary["ppg"]
        posture = summary["posture"]
        distance = summary["screen_distance"]
        lines = [
            f"# {period['key']} {label}",
            "",
            f"> 汇总范围：{period['start_date']} 至 {period['end_date']}；有数据 {period['days_with_data']} / {period['calendar_days']} 天。",
            "",
            "## 周期概览" if period["type"] == "week" else "## 月度概览",
            "",
        ]
        lines.extend(f"- {item}" for item in summary["highlights"])
        lines.extend(
            [
                "",
                "## 聚合指标",
                "",
                "| 数据项 | 有效记录 | 周期均值 | 最小值 | 最大值 |",
                "|---|---:|---:|---:|---:|",
                f"| 心率 | {ppg['heart_rate_bpm']['count']} | {ppg['heart_rate_bpm']['weighted_mean'] or '—'} BPM | {ppg['heart_rate_bpm']['min'] or '—'} | {ppg['heart_rate_bpm']['max'] or '—'} |",
                f"| 坐姿评分 | {posture['score']['count']} | {posture['score']['weighted_mean'] or '—'} 分 | {posture['score']['min'] or '—'} | {posture['score']['max'] or '—'} |",
                f"| 离屏距离 | {distance['distance_cm']['count']} | {distance['distance_cm']['weighted_mean'] or '—'} cm | {distance['distance_cm']['min'] or '—'} | {distance['distance_cm']['max'] or '—'} |",
                "",
                "## 每日档案索引",
                "",
            ]
        )
        for day_key in summary["source_daily_records"]:
            day = date.fromisoformat(day_key)
            target = self._day_path(day) / "summary.md"
            relative = target.relative_to(self.user_root)
            # Both locations share the user root; an absolute-like repository path is easier
            # to resolve consistently in local Markdown viewers.
            lines.append(f"- [{day_key}](../../../{relative.as_posix()})")
        lines.extend(["", f"> {summary['disclaimer']}", ""])
        return "\n".join(lines)

    def _daily_summaries(self) -> list[dict[str, Any]]:
        result: list[dict[str, Any]] = []
        daily_root = self.user_root / "daily"
        if not daily_root.exists():
            return result
        for path in sorted(daily_root.glob("*/*/*/summary.json")):
            try:
                value = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                continue
            if value.get("period", {}).get("type") == "day":
                result.append(value)
        return sorted(result, key=lambda item: item["period"]["key"])

    def _build_periods(self, touched_days: list[date]) -> tuple[int, int]:
        all_daily = self._daily_summaries()
        week_keys = {(day.isocalendar().year, day.isocalendar().week) for day in touched_days}
        month_keys = {(day.year, day.month) for day in touched_days}
        weeks = 0
        months = 0

        for iso_year, iso_week in sorted(week_keys):
            start_day = date.fromisocalendar(iso_year, iso_week, 1)
            end_day = start_day + timedelta(days=6)
            matching = [
                item
                for item in all_daily
                if start_day <= date.fromisoformat(item["period"]["key"]) <= end_day
            ]
            if not matching:
                continue
            key = f"{iso_year:04d}-W{iso_week:02d}"
            summary = self._period_summary("week", key, start_day, end_day, matching)
            output = self._week_path(iso_year, iso_week)
            _write_json(output / "summary.json", summary)
            (output / "summary.md").write_text(
                self._period_markdown(summary), encoding="utf-8", newline="\n"
            )
            weeks += 1

        for year, month in sorted(month_keys):
            start_day = date(year, month, 1)
            next_month = date(year + 1, 1, 1) if month == 12 else date(year, month + 1, 1)
            end_day = next_month - timedelta(days=1)
            matching = [
                item
                for item in all_daily
                if start_day <= date.fromisoformat(item["period"]["key"]) <= end_day
            ]
            if not matching:
                continue
            key = f"{year:04d}-{month:02d}"
            summary = self._period_summary("month", key, start_day, end_day, matching)
            output = self._month_path(year, month)
            _write_json(output / "summary.json", summary)
            (output / "summary.md").write_text(
                self._period_markdown(summary), encoding="utf-8", newline="\n"
            )
            months += 1
        return weeks, months

    def _write_index(self) -> dict[str, Any]:
        def entries(pattern: str) -> list[dict[str, str]]:
            values = []
            for path in sorted(self.user_root.glob(pattern)):
                try:
                    summary = json.loads(path.read_text(encoding="utf-8"))
                    key = summary["period"]["key"]
                except (OSError, json.JSONDecodeError, KeyError):
                    continue
                values.append(
                    {
                        "key": key,
                        "summary_json": path.relative_to(self.user_root).as_posix(),
                        "summary_markdown": (path.parent / "summary.md")
                        .relative_to(self.user_root)
                        .as_posix(),
                    }
                )
            return values

        daily = entries("daily/*/*/*/summary.json")
        weekly = entries("weekly/*/*/summary.json")
        monthly = entries("monthly/*/*/summary.json")
        index = {
            "schema_version": ARCHIVE_SCHEMA_VERSION,
            "user_id": self.user_id,
            "timezone": "Asia/Shanghai",
            "generated_at": datetime.now(timezone.utc).astimezone(BEIJING_TIME).isoformat(),
            "latest": {
                "daily": daily[-1] if daily else None,
                "weekly": weekly[-1] if weekly else None,
                "monthly": monthly[-1] if monthly else None,
            },
            "daily": daily,
            "weekly": weekly,
            "monthly": monthly,
        }
        _write_json(self.user_root / "index.json", index)
        return index

    def build(
        self,
        start_date: date | None = None,
        end_date: date | None = None,
        include_empty: bool = False,
    ) -> dict[str, Any]:
        available = self._available_range()
        if available is None and (start_date is None or end_date is None):
            return {
                "user_id": self.user_id,
                "status": "no_data",
                "daily_records": 0,
                "weekly_summaries": 0,
                "monthly_summaries": 0,
                "output_root": str(self.user_root),
            }
        first = start_date or available[0]  # type: ignore[index]
        last = end_date or available[1]  # type: ignore[index]
        if last < first:
            raise ValueError("end_date must not be earlier than start_date")
        if (last - first).days > 3660:
            raise ValueError("archive range cannot exceed 10 years")

        touched: list[date] = []
        current = first
        while current <= last:
            if self.build_day(current, include_empty=include_empty) is not None:
                touched.append(current)
            current += timedelta(days=1)
        weeks, months = self._build_periods(touched)
        index = self._write_index()
        return {
            "user_id": self.user_id,
            "status": "ok",
            "start_date": first.isoformat(),
            "end_date": last.isoformat(),
            "daily_records": len(touched),
            "weekly_summaries": weeks,
            "monthly_summaries": months,
            "output_root": str(self.user_root),
            "latest": index["latest"],
        }
