"""Single-user D4 state. Store only bounded categories, flags and durations."""
from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import time
from collections import deque
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path


@dataclass(frozen=True)
class DesktopSignals:
    category: str = "unknown"
    app_key: str = ""  # volatile, never serialized
    idle: bool | None = None
    meeting: bool | None = None
    sharing: bool | None = None
    locked: bool = False
    dnd: bool = False
    source: str = "unavailable"
    meeting_hint: bool = False


CATEGORIES = ("coding", "documents", "research", "browser", "communication",
              "meeting_app", "design", "video", "other", "unknown")
SOURCES = ("activitywatch", "windows", "combined", "unavailable")
STALE_SECONDS = 12
LEVELS = ("allow", "defer", "quiet")
REASONS = ("disabled", "manual_quiet", "manual_meeting", "meeting", "sharing",
           "meeting_hint", "locked", "dnd", "idle", "unknown", "inactive",
           "quiet", "defer", "settling", "allowed")
ROOT = Path(__file__).resolve().parents[1]


def defaults():
    return dict(enabled=False, manual_quiet=False, manual_meeting=False, settle_seconds=60,
                levels={k: ("quiet" if k == "meeting_app" else
                            "defer" if k in ("video", "unknown") else "allow")
                        for k in CATEGORIES})


def normalized(patch, base=None):
    out = defaults() if base is None else {**base, "levels": dict(base["levels"])}
    for k, v in patch.items():
        if k == "levels" and isinstance(v, dict):
            if any(a not in CATEGORIES or b not in LEVELS for a, b in v.items()):
                raise ValueError("invalid activity mapping")
            out[k].update(v)
        elif k == "settle_seconds" and type(v) is int and 0 <= v <= 600:
            out[k] = v
        elif k in ("enabled", "manual_quiet", "manual_meeting") and type(v) is bool:
            out[k] = v
        else:
            raise ValueError("invalid desktop preference")
    return out


def store_path(repository=None):
    # A second Windows account has its own AppData. Profiles within an OS account
    # can be separated via a startup environment setting, never a model argument.
    override = os.getenv("HDA_DESKTOP_DIR")
    home = Path(override) if override else Path(os.getenv("LOCALAPPDATA") or Path.home()) / "HealthDesk"
    db = getattr(repository, "db_path", None)
    if db and not override and Path(db).resolve() not in {
        (ROOT / "data/healthdesk_agent.db").resolve(),
        Path(os.getenv("HDA_DB_PATH") or "data/healthdesk_agent.db").resolve(),
    }:
        home = Path(db).parent / ("." + Path(db).name + ".context")
    profile = hashlib.sha256(os.getenv("HDA_DESKTOP_PROFILE", "default").encode()).hexdigest()[:16]
    return home / ("desktop-" + profile + ".sqlite3")


@contextmanager
def connect(path, *, write=False):
    if write:
        path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(path, timeout=0.5 if write else 0.08)
    try:
        with con:
            if write:
                con.execute("BEGIN IMMEDIATE")
                con.execute("CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, data TEXT)")
                con.execute("CREATE TABLE IF NOT EXISTS totals (day TEXT, kind TEXT, value REAL, PRIMARY KEY(day,kind))")
            yield con
    finally:
        con.close()


def read_key(con, key, default=None):
    row = con.execute("SELECT data FROM settings WHERE key=?", (key,)).fetchone()
    return json.loads(row[0]) if row else default


def put(con, key, value):
    con.execute("INSERT OR REPLACE INTO settings VALUES(?,?)", (key, json.dumps(value)))


def get_preferences(repository=None):
    path = store_path(repository)
    if not path.is_file():
        return defaults()
    with connect(path) as con:
        return normalized(read_key(con, "preferences", {}))


def update_preferences(repository=None, **changes):
    with connect(store_path(repository), write=True) as con:
        before = normalized(read_key(con, "preferences", {}))
        prefs = normalized(changes, before)
        if prefs != before:
            put(con, "preferences", prefs)
            put(con, "sequence", read_key(con, "sequence", 0) + 1)
            con.execute("DELETE FROM settings WHERE key='latest'")
        return prefs


def _manual(prefs):
    if prefs["manual_quiet"]:
        return "manual_quiet"
    if prefs["manual_meeting"]:
        return "manual_meeting"
    return None


def _reason(s, prefs):
    if manual := _manual(prefs):
        return manual
    if not prefs["enabled"]:
        return "disabled"
    if s.locked:
        return "locked"
    if s.sharing:
        return "sharing"
    if s.meeting:
        return "meeting"
    if s.meeting_hint:
        return "meeting_hint"
    if s.dnd:
        return "dnd"
    if s.idle:
        return "idle"
    if (s.source not in SOURCES[:-1] or s.meeting is None or s.idle is None
            or s.sharing is None):
        return "unknown"
    level = prefs["levels"].get(s.category, "quiet")
    return "allowed" if level == "allow" else level


def _empty(reason, enabled=False, meeting=None):
    return dict(enabled=enabled, category="unknown", category_seconds=0, switches_5m=0,
                meeting=meeting, sharing=None, idle=None, source="unavailable",
                blocked=reason != "disabled", reason=reason, meeting_seconds=0,
                task_seconds=0, level="quiet" if reason != "disabled" else "allow")


def desktop_summary(repository=None):
    """The allowlist here also guards the model boundary on readback."""
    path = store_path(repository)
    if not path.is_file():
        return _empty("disabled")
    try:
        with connect(path) as con:
            prefs = normalized(read_key(con, "preferences", {}))
            state = read_key(con, "latest", {})
        manual = _manual(prefs)
        if not prefs["enabled"] or not 0 <= time.time() - state.get("at", 0) <= STALE_SECONDS:
            return _empty(manual or ("inactive" if prefs["enabled"] else "disabled"),
                          prefs["enabled"], True if prefs["manual_meeting"] else None)
        result = _empty(manual or state["reason"], True)
        if result["reason"] not in REASONS or result["reason"] == "disabled":
            raise ValueError("invalid state")
        result["blocked"] = result["reason"] != "allowed"
        for k, valid in (("source", SOURCES), ("category", CATEGORIES), ("level", LEVELS)):
            if state[k] in valid:
                result[k] = state[k]
        for k in ("meeting", "sharing", "idle"):
            if type(state[k]) is bool:
                result[k] = state[k]
        for k in ("category_seconds", "task_seconds", "switches_5m", "meeting_seconds"):
            result[k] = max(0, int(state[k]))
        if prefs["manual_meeting"]:
            result["meeting"] = True
        return result
    except (OSError, sqlite3.Error, TypeError, AttributeError, KeyError, ValueError):
        return _empty("inactive", True)


def desktop_blocked(repository=None):
    return desktop_summary(repository)["blocked"]


def activity_history(repository=None, days=1):
    if type(days) is not int or not 1 <= days <= 7:
        raise ValueError("days must be between 1 and 7")
    start = date.today() - timedelta(days=days - 1)
    out = {"days": days, "active_seconds": {}, "meeting_seconds": 0,
           "idle_seconds": 0, "switches": 0, "observed_seconds": 0}
    path = store_path(repository)
    if not path.is_file() or not get_preferences(repository)["enabled"]:
        return out
    with connect(path) as con:
        rows = con.execute("SELECT kind,SUM(value) FROM totals WHERE day BETWEEN ? AND ? GROUP BY kind",
                           (start.isoformat(), date.today().isoformat())).fetchall()
    for k, value in rows:
        if k in CATEGORIES:
            out["active_seconds"][k] = int(value)
        elif k in ("meeting_seconds", "idle_seconds", "switches", "observed_seconds"):
            out[k] = int(value)
    return out


class Timeline:
    """Time between adjacent samples belongs to the earlier observation."""
    def __init__(self):
        self.previous = None
        self.switches = deque()
        self.ready_since = None
        self.short_wait = False
        self.was_ready = False
        self.task = self.category = self.meeting = 0.0

    def observe(self, now, s, prefs):
        reason = _reason(s, prefs)
        meeting = True if prefs["manual_meeting"] else s.meeting
        increments = {}
        last = self.previous
        if not last or not 0 <= now - last[0] <= STALE_SECONDS:
            self.switches.clear()
            self.task = self.category = self.meeting = 0.0
            self.ready_since = None
            self.short_wait = False
            self.was_ready = False
        else:
            then, old, old_meeting = last
            dt = now - then
            def add(key, value):
                increments[key] = increments.get(key, 0) + value
            if old.source in SOURCES[:-1]:
                add("observed_seconds", dt)
                if old.idle is False and not old.locked and old.category in CATEGORIES:
                    add(old.category, dt)
                elif old.idle or old.locked:
                    add("idle_seconds", dt)
            if old_meeting is True:
                add("meeting_seconds", dt)
            self.meeting = self.meeting + dt if old_meeting and meeting else 0.0
            active = (old.idle is False and s.idle is False and not old.locked and not s.locked
                      and old.source in SOURCES[:-1] and s.source in SOURCES[:-1])
            self.category = self.category + dt if active and old.category == s.category else 0.0
            same = active and old.app_key and old.app_key == s.app_key
            self.task = self.task + dt if same and old.category == s.category else 0.0
            if active and old.app_key and s.app_key and old.app_key != s.app_key:
                self.switches.append(now)
                add("switches", 1)
        while self.switches and self.switches[0] <= now - 300:
            self.switches.popleft()
        self.previous = (now, s, meeting)
        if reason == "allowed":
            if self.ready_since is None:
                self.ready_since = now
            wait = min(15, prefs["settle_seconds"]) if self.short_wait else prefs["settle_seconds"]
            if now - self.ready_since < wait:
                reason = "settling"
        else:
            self.ready_since = None
            # An intervening 'defer' activity must not shorten the meeting
            # protection while the full interval has not yet elapsed.
            self.short_wait = reason == "defer" and (not last or self.short_wait or self.was_ready)
        self.was_ready = reason == "allowed"
        state = _empty(reason, prefs["enabled"], meeting)
        state.update(at=now, category=s.category if s.category in CATEGORIES else "unknown",
                     source=s.source if s.source in SOURCES else "unavailable",
                     category_seconds=int(self.category), task_seconds=int(self.task),
                     switches_5m=len(self.switches), sharing=s.sharing, idle=s.idle,
                     meeting_seconds=int(self.meeting),
                     level=prefs["levels"].get(s.category, "quiet"))
        state["blocked"] = reason not in ("disabled", "allowed")
        return state, increments


CATEGORY_LABELS = {
    "coding": "编程开发", "documents": "文档办公", "research": "资料查阅",
    "browser": "普通浏览", "communication": "沟通协作", "meeting_app": "会议应用",
    "design": "设计绘图", "video": "视频播放", "other": "其他应用", "unknown": "未识别",
}
REASON_LABELS = {
    "disabled": "未启用自动判断", "manual_quiet": "手动勿扰", "manual_meeting": "手动会议",
    "meeting": "会议中", "sharing": "正在共享或演示", "meeting_hint": "可能在开会",
    "locked": "系统不可打扰", "dnd": "系统勿扰", "idle": "键鼠空闲", "unknown": "状态待确认",
    "inactive": "等待活动数据", "quiet": "当前活动已设置勿扰", "defer": "等待活动切换",
    "settling": "等待状态稳定", "allowed": "当前允许提醒",
}


def describe_desktop(observations):
    context = observations.get("get_desktop_context") or {}
    if not context or context.get("error"):
        return "暂时无法读取本机办公活动，请稍后再试。"
    reason = REASON_LABELS.get(context.get("reason"), "状态待确认")
    if not context.get("enabled"):
        return f"桌面自动判断已关闭。当前为{reason}。"
    active = CATEGORY_LABELS.get(context.get("category"), "未识别")
    seconds = int(context.get("task_seconds", 0))
    minutes, seconds = divmod(seconds, 60)
    if context.get("reason") == "inactive":
        line = "正在等待本机活动数据，普通健康提醒暂缓。"
    else:
        call = "检测到会议状态，" if context.get("meeting") and reason != "会议中" else ""
        line = (f"前台类别为{active}，同一应用和类别连续活跃 {minutes} 分 {seconds} 秒。"
                f"近 5 分钟切换应用 {context['switches_5m']} 次。{call}{reason}。")
    history = observations.get("get_desktop_activity_summary") or {}
    if history and "active_seconds" in history:
        period = "今天" if history["days"] == 1 else f"近 {history['days']} 个自然日"
        if not history.get("observed_seconds"):
            return line + f"{period}还没有足够的时长记录。"
        totals = "、".join(f"{CATEGORY_LABELS[k]} {int(v)//60}分{int(v)%60}秒"
                          for k, v in history["active_seconds"].items() if k in CATEGORY_LABELS)
        meet = int(history.get("meeting_seconds", 0))
        line += (f"{period}已监测时段内的前台活跃时间为{totals or '0秒'}。"
                 f"会议单独统计为 {meet//60} 分 {meet%60} 秒，可能与前台活动重叠。")
    return line

