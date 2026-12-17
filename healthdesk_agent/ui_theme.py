"""Local day/night themes shared by the pet and independent desktop processes.

Keep this module free of GUI and package imports. The calibration and demo
launchers also run it directly from the package directory.
"""
from __future__ import annotations

import json
import logging
import os
from datetime import datetime, timedelta
from pathlib import Path
from typing import Callable
from uuid import uuid4

THEMES = {"apricot": "晨光暖杏", "sage": "林间薄荷", "tide": "晴海脉动", "night": "极夜星河"}
PALETTES = json.loads(
    (Path(__file__).parent / "assets" / "ui_palettes.json").read_text(encoding="utf-8-sig")
)
DAY_START = 7
NIGHT_START = 19


def period(now: datetime) -> tuple[str, str]:
    """Identify the local interval by its start date, including the previous evening."""
    day = DAY_START <= now.hour < NIGHT_START
    start_date = now.date() - timedelta(days=int(now.hour < DAY_START))
    hour = DAY_START if day else NIGHT_START
    return f"{start_date.isoformat()}T{hour:02d}", "sage" if day else "night"


def next_check_ms(now: datetime | None = None) -> int:
    """Check for other processes every two seconds, aligning to the next boundary."""
    now = now or datetime.now()
    if now.minute == 59 and now.second >= 58 and now.hour in (DAY_START - 1, NIGHT_START - 1):
        return (60 - now.second) * 1000 - now.microsecond // 1000
    return 2000


def _preference_file() -> Path:
    folder = os.getenv("HDA_DESKTOP_DIR")
    home = Path(folder) if folder else Path(os.getenv("LOCALAPPDATA") or Path.home()) / "HealthDesk"
    return home / "theme.json"


class ThemeManager:
    """A manual choice belongs to one interval only, even across restarts or sleep."""

    def __init__(self, path: Path | None = None, clock: Callable[[], datetime] | None = None):
        self.path = Path(path) if path is not None else _preference_file()
        self.clock = clock or datetime.now
        self._session: dict | None = None

    def _read(self, slot: str) -> str | None:
        # A read-only profile must still allow switching in this window.
        if self._session is not None:
            if self._session["period"] == slot:
                return self._session["theme"]
            self._session = None
        try:
            record = json.loads(self.path.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError):
            return None
        if isinstance(record, dict) and record.get("period") == slot:
            theme = record.get("theme")
            if isinstance(theme, str) and theme in THEMES:
                return theme
        return None

    def manual(self) -> str | None:
        return self._read(period(self.clock())[0])

    def current(self) -> str:
        slot, default = period(self.clock())
        return self._read(slot) or default

    def select(self, theme: str | None) -> str:
        """Choose for the current interval, or pass None to immediately resume auto."""
        if theme is not None and theme not in THEMES:
            raise ValueError(f"Unknown theme: {theme}")
        slot, default = period(self.clock())
        record = {"period": slot, "theme": theme}
        # A unique sibling prevents concurrent writers from sharing a partial file.
        temporary = self.path.with_name(f".{self.path.name}.{uuid4().hex}.tmp")
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            temporary.write_text(json.dumps(record), encoding="utf-8")
            temporary.replace(self.path)
            self._session = None
        except OSError:
            self._session = record
            logging.getLogger(__name__).warning("无法保存界面主题，本次选择仅在当前会话生效。")
            try:
                temporary.unlink(missing_ok=True)
            except OSError:
                pass
        return theme or default
