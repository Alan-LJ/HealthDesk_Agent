"""Read-only daily usage snapshots and bounded counters in the local D4 store."""
from __future__ import annotations

import sqlite3
import threading
import time
from contextlib import closing
from datetime import datetime, timedelta

from .desktop_context import CATEGORIES, STALE_SECONDS, normalized, read_key, store_path


NOTICE_GROUPS = {
    "posture_low_sustained": "posture",
    "screen_distance_too_close_sustained": "distance",
    "heart_rate_attention": "health",
    "wellness_break_priority": "health",
    "environment_attention": "environment",
}

# Keep the same (local day, kind) key and seven-day purge as the original totals.
# Existing activity_history readers only expose their own allowlisted keys.
_ADD = ("INSERT INTO totals(day,kind,value) VALUES(?,?,?) "
        "ON CONFLICT(day,kind) DO UPDATE SET value=value+excluded.value")
_FIRST = ("INSERT INTO totals(day,kind,value) VALUES(?,?,?) "
          "ON CONFLICT(day,kind) DO UPDATE SET value=MIN(value,excluded.value)")
_LONGEST = ("INSERT INTO totals(day,kind,value) VALUES(?,'longest_seconds',?) "
            "ON CONFLICT(day,kind) DO UPDATE SET value=MAX(value,excluded.value)")
_STORE_ERRORS = (OSError, sqlite3.Error, TypeError, ValueError, AttributeError, OverflowError)


def record_interval(con, start, end, increments, active_since):
    """Use only intervals credited by Timeline, in the sampler's transaction.

    The active run start stays in memory. A new owner, gap or unavailable
    observation cannot join a previous run, even if both apps are the same.
    """
    if not increments.get("observed_seconds") or not 0 < end - start <= STALE_SECONDS:
        return None
    active = any(key in increments for key in CATEGORIES)
    if not active:
        active_since = None
    while start < end:
        local = datetime.fromtimestamp(int(start))
        day = local.date().isoformat()
        slot = local.hour * 4 + local.minute // 15
        boundary = int(start) + (15 - local.minute % 15) * 60 - local.second
        stop = min(end, boundary)
        seconds = stop - start
        rows = [(day, f"slot:{slot}:observed_seconds", seconds)]
        if active:
            if active_since is None or datetime.fromtimestamp(active_since).date() != local.date():
                active_since = start
            rows.append((day, f"slot:{slot}:active_seconds", seconds))
        elif increments.get("idle_seconds"):
            rows.append((day, f"slot:{slot}:idle_seconds", seconds))
        con.executemany(_ADD, rows)
        con.execute(_FIRST, (day, "detail_start", start))
        con.execute(_LONGEST, (day, stop - active_since if active else 0))
        start = stop
    return active_since


def count_popup(kinds):
    """Capture the display time now. A brief sampler write lock must not delay the UI."""
    threading.Thread(target=record_notice, args=(tuple(kinds),),
                     kwargs={"now": time.time()}, name="usage-notice", daemon=True).start()


def record_notice(kinds, *, repository=None, now=None):
    """Best effort, once per group per visible alert. Allow a short lease write to finish."""
    try:
        if isinstance(kinds, str):
            kinds = (kinds,)
        groups = {NOTICE_GROUPS[k] for k in kinds if k in NOTICE_GROUPS}
        path = store_path(repository)
        if not groups or not path.is_file():
            return False
        now = time.time() if now is None else now
        today = datetime.fromtimestamp(now).date()
        uri = path.resolve().as_uri() + "?mode=rw"
        with closing(sqlite3.connect(uri, uri=True, timeout=0.4)) as con, con:
            con.execute("BEGIN IMMEDIATE")
            if not normalized(read_key(con, "preferences", {}))["enabled"]:
                return False
            day = today.isoformat()
            con.executemany(_ADD, [(day, f"notice:{group}", 1) for group in groups])
            con.execute(_FIRST, (day, "notices_start", now))
            con.execute("DELETE FROM totals WHERE day < ?", ((today - timedelta(days=6)).isoformat(),))
        return True
    except _STORE_ERRORS:
        return False


def _empty(today, now):
    return {
        "enabled": False, "unavailable": False, "date": today.isoformat(), "as_of": now,
        "last_sample": None, "source_available": None, "detail_start": None, "notices_start": None,
        "observed_seconds": 0, "active_seconds": 0, "idle_seconds": 0, "meeting_seconds": 0,
        "switches": 0, "longest_seconds": None, "categories": {},
        "notices": dict.fromkeys(NOTICE_GROUPS.values(), 0),
        "bins": [dict(active_seconds=0, idle_seconds=0, observed_seconds=0) for _ in range(96)],
        "trend": [dict(date=(today - timedelta(days=i)).isoformat(),
                       active_seconds=0, observed_seconds=0) for i in range(6, -1, -1)],
    }


def usage_report(repository=None, *, now=None):
    """One local snapshot. Preserve fractional seconds and never extend the last sample."""
    now = time.time() if now is None else now
    today = datetime.fromtimestamp(now).date()
    out = _empty(today, now)
    try:
        path = store_path(repository)
        if not path.is_file():
            return out
        uri = path.resolve().as_uri() + "?mode=ro"
        with closing(sqlite3.connect(uri, uri=True, timeout=0.08)) as con:
            con.execute("BEGIN")
            if not normalized(read_key(con, "preferences", {}))["enabled"]:
                return out
            out["enabled"] = True
            latest = read_key(con, "latest", {})
            at = latest.get("at")
            if type(at) in (int, float) and 0 <= at <= now:
                out["last_sample"] = at
                out["source_available"] = latest.get("source") != "unavailable"
            trend = {entry["date"]: entry for entry in out["trend"]}
            rows = con.execute("SELECT day,kind,value FROM totals WHERE day BETWEEN ? AND ? "
                               "AND (day=? OR kind NOT LIKE 'slot:%')",
                               (out["trend"][0]["date"], out["date"], out["date"])).fetchall()

        totals = {}
        for day, kind, value in rows:
            if kind in CATEGORIES:
                trend[day]["active_seconds"] += value
            elif kind == "observed_seconds":
                trend[day]["observed_seconds"] = value
            if day == out["date"]:
                totals[kind] = value
        out["categories"] = {key: totals[key] for key in CATEGORIES if key in totals}
        out["active_seconds"] = trend[out["date"]]["active_seconds"]
        for key in ("observed_seconds", "idle_seconds", "meeting_seconds", "longest_seconds", "detail_start"):
            out[key] = totals.get(key, out[key])
        out["switches"] = int(totals.get("switches", 0))
        out["notices_start"] = min((totals[k] for k in ("detail_start", "notices_start") if k in totals),
                                   default=None)
        for group in out["notices"]:
            out["notices"][group] = int(totals.get(f"notice:{group}", 0))
        for slot, bucket in enumerate(out["bins"]):
            for metric in bucket:
                bucket[metric] = totals.get(f"slot:{slot}:{metric}", 0)
    except _STORE_ERRORS:
        out = _empty(today, now)
        out["unavailable"] = True
    return out
