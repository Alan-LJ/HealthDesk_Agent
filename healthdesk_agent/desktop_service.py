"""Local D4 watcher. The API, pet and optional guard share one sampling lease."""
from __future__ import annotations

import logging
import sqlite3
import threading
import time
import uuid
from datetime import datetime, timedelta

from .desktop_context import (
    DesktopSignals, Timeline, activity_history, connect, desktop_summary, get_preferences,
    normalized, put, read_key, store_path,
)
from .desktop_usage import record_interval

log = logging.getLogger(__name__)
POLL_S = 2
LEASE_S = 8


def _add_totals(con, t0, now, increments):
    end = datetime.fromtimestamp(now).date()
    start = datetime.fromtimestamp(t0).date() if increments else end
    pieces = [(end, 1.0)]
    if start != end and now > t0:
        fraction = (datetime.combine(end, datetime.min.time()).timestamp() - t0) / (now - t0)
        pieces = [(start, fraction), (end, 1.0 - fraction)]
    for day, fraction in pieces:
        rows = []
        for key, value in increments.items():
            part = value * fraction if key != "switches" else value if day == end else 0
            if part:
                rows.append((day.isoformat(), key, part))
        con.executemany("INSERT INTO totals(day,kind,value) VALUES(?,?,?) "
                        "ON CONFLICT(day,kind) DO UPDATE SET value=value+excluded.value", rows)
    con.execute("DELETE FROM totals WHERE day < ?", ((end - timedelta(days=6)).isoformat(),))


class DesktopMonitor:
    def __init__(self, repository=None, *, sensors=None):
        self.repository = repository
        self.path = store_path(repository)
        self.sensors = sensors
        self.owner = uuid.uuid4().hex
        self.stop_event = threading.Event()
        self.thread = None
        self.sequence = None
        self.timeline = Timeline()
        self.active_since = None

    def poll(self):
        if not self.path.is_file():
            return
        with connect(self.path) as con:
            prefs = normalized(read_key(con, "preferences", {}))
            seq = read_key(con, "sequence", 0)
            lease = read_key(con, "lease", {})
        if not prefs["enabled"]:
            self.sequence = None
            return
        now = time.time()
        # A still-running legacy sampler only writes daily totals. Claim its
        # lease below using the same compare-and-swap as an expired lease.
        if (lease.get("usage_bins") and lease.get("owner") != self.owner
                and 0 < lease.get("until", 0) - now <= LEASE_S):
            return
        with connect(self.path, write=True) as con:
            current = read_key(con, "lease", {})
            if current != lease or read_key(con, "sequence", 0) != seq:
                return
            put(con, "lease", {"owner": self.owner, "until": now + LEASE_S, "usage_bins": True})
        if self.sequence is None or lease.get("owner") != self.owner:
            self.timeline = Timeline()
        elif seq != self.sequence:
            # Preference changes invalidate readiness, not the last five minutes of work.
            self.timeline.ready_since = None
            self.timeline.short_wait = False
            self.timeline.was_ready = False
        self.sequence = seq
        if self.sensors is None:
            from .desktop_sensors import DesktopSensors
            self.sensors = DesktopSensors()
        try:
            signals = self.sensors.sample()
        except Exception:
            # Never log an exception containing raw browser/window metadata.
            signals = DesktopSignals()
        now = time.time()
        t0 = self.timeline.previous[0] if self.timeline.previous else now
        state, increments = self.timeline.observe(now, signals, prefs)
        with connect(self.path, write=True) as con:
            lease = read_key(con, "lease", {})
            if (read_key(con, "sequence", 0) != seq or lease.get("owner") != self.owner
                    or lease.get("until", 0) < now or self.stop_event.is_set()):
                self.sequence = None
                return
            _add_totals(con, t0, now, increments)
            active_since = record_interval(con, t0, now, increments, self.active_since)
            put(con, "latest", state)
        self.active_since = active_since

    def run(self):
        failed = False
        while not self.stop_event.is_set():
            try:
                self.poll()
                failed = False
            except Exception:
                if not failed:
                    log.warning("Desktop monitoring unavailable, will retry locally.")
                failed = True
                self.sequence = None
            self.stop_event.wait(POLL_S)

    def stop(self):
        self.stop_event.set()
        if self.thread:
            self.thread.join(timeout=2)
        try:
            if self.path.is_file():
                with connect(self.path, write=True) as con:
                    if read_key(con, "lease", {}).get("owner") == self.owner:
                        con.execute("DELETE FROM settings WHERE key IN ('lease','latest')")
        except (OSError, sqlite3.Error, ValueError):
            pass  # the lease expires even on abrupt shutdown


def start_desktop_monitor(repository=None):
    worker = DesktopMonitor(repository)
    worker.thread = threading.Thread(target=worker.run, name="desktop-monitor", daemon=True)
    worker.thread.start()
    return worker


def install_desktop_routes(app, service):
    from fastapi import Query

    @app.get("/api/v1/desktop/context")
    def desktop_context():
        return desktop_summary(service.repository)

    @app.get("/api/v1/desktop/summary")
    def desktop_history(days: int = Query(default=1, ge=1, le=7)):
        return activity_history(service.repository, days)

    @app.get("/api/v1/desktop/preferences")
    def desktop_preferences():
        return get_preferences(service.repository)
