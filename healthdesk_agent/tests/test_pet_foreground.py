"""Windows foreground classification with mocked process and window data."""

import ctypes
import os
from unittest.mock import Mock

import pytest

from healthdesk_agent import desktop_sensors as ds
from healthdesk_agent.desktop_context import Timeline, normalized


NOW = 1_800_000_000.0


@pytest.mark.skipif(os.name != "nt", reason="Windows callback types")
@pytest.mark.parametrize("pid_known, background_call, status, reason", [
    (True, False, 5, "allowed"),
    (True, True, 5, "meeting"),
    (True, False, 6, "dnd"),
    (False, False, 5, "unknown"),
])
def test_own_foreground_window_without_activitywatch(
    monkeypatch, pid_known, background_call, status, reason
):
    user, kernel, shell = Mock(), Mock(), Mock()
    user.GetForegroundWindow.return_value = 11
    user.GetLastInputInfo.side_effect = lambda p: setattr(p._obj, "tick", 100) or 1
    kernel.GetTickCount.return_value = 100
    shell.SHQueryUserNotificationState.side_effect = lambda p: setattr(p._obj, "value", status) or 0

    def window_pid(hwnd, pid):
        if hwnd == 11 and not pid_known:
            return 0
        pid._obj.value = os.getpid() if hwnd == 11 else os.getpid() + 1
        return 1

    user.GetWindowThreadProcessId.side_effect = window_pid
    user.EnumWindows.side_effect = lambda visit, _: visit(11, 0) and (not background_call or visit(12, 0))
    user.GetWindowTextW.side_effect = lambda h, b, n: setattr(b, "value", "Meet - abc-defg-hij") or 19
    kernel.QueryFullProcessImageNameW.side_effect = lambda h, flags, b, n: setattr(b, "value", "chrome.exe") or 1
    monkeypatch.setattr(ctypes, "WinDLL", {"user32": user, "kernel32": kernel, "shell32": shell}.__getitem__)
    sensor = ds.DesktopSensors()
    monkeypatch.setattr(sensor, "_activitywatch", lambda now: {})

    sample = sensor.sample()
    prefs = normalized({"enabled": True, "settle_seconds": 0})
    state, _ = Timeline().observe(NOW, sample, prefs)
    assert sample.category == ("other" if pid_known else "unknown")
    assert state["reason"] == reason
    assert user.GetWindowTextW.call_count == int(background_call)
