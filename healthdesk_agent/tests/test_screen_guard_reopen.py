"""Pet reopens the same guard without a real camera, desktop monitor or tray."""
import os
from unittest.mock import Mock

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtWidgets import QApplication

from healthdesk_agent import screen_guard_ui
from healthdesk_agent.screen_guard_io import save_calibration
from healthdesk_agent.screen_guard_ui import GuardWindow
from scripts import run_screen_guard


@pytest.fixture
def guard(monkeypatch, tmp_path):
    app = QApplication.instance() or QApplication([])
    app.setQuitOnLastWindowClosed(False)
    monkeypatch.setattr(GuardWindow, "make_tray", lambda w: setattr(w, "tray", Mock()))
    monkeypatch.setattr(GuardWindow, "launch_worker", Mock())
    window = GuardWindow(data_dir=tmp_path, monitor_desktop=False, clock=lambda: 0.)
    window.timer.stop()
    raw = {"mode": "upper_body_v2", "neck_inclination": 2., "head_tilt": 1.,
           "shoulder_tilt": 1., "recorded_at": 1., "head_scale_ratio": .2,
           "face_range": {"reference_distance_cm": 60., "reference_depth": 60.,
                          "frame_width": 640, "frame_height": 480, "method": "face_pnp_v1"}}
    save_calibration(window.calibration_path, raw, 0, 60., window.display_context())
    try:
        yield window
    finally:
        window.process = None
        if not window.log_file.closed:
            window.shutdown()
        app.processEvents()


@pytest.mark.parametrize("flags, expected", [
    (["--managed"], "open"), (["--managed", "--start"], "autostart"),
    ([], "show"), (["--start"], "start"),
])
def test_launch_forwards_intent_to_independent_guard(guard, monkeypatch, flags, expected):
    send = Mock(return_value=(True, {"ok": True}))
    monkeypatch.setattr(run_screen_guard, "send_command", send)
    assert run_screen_guard.main(flags) == 0
    assert send.call_args.args[1] == expected
    assert expected in run_screen_guard.GUARD_COMMANDS


@pytest.mark.parametrize("flags, starts", [(["--managed"], True), ([], False)])
def test_fresh_pet_launch_starts_but_plain_cli_only_shows(guard, monkeypatch, flags, starts):
    monkeypatch.setattr(run_screen_guard, "send_command", lambda *args: (False, None))
    monkeypatch.setattr(run_screen_guard, "threading", Mock())
    monkeypatch.setattr(run_screen_guard, "signal", Mock())
    monkeypatch.setattr("PySide6.QtNetwork.QLocalServer", Mock())
    monkeypatch.setattr(screen_guard_ui, "GuardWindow", lambda **kwargs: guard)
    app = QApplication.instance()

    def run_once():
        app.processEvents()
        assert guard.isVisible() and guard.running == starts
        guard.tick()
        assert guard.launch_worker.call_count == int(starts)
        return 0

    monkeypatch.setattr(app, "exec", run_once)
    assert run_screen_guard.main(flags) == 0


@pytest.mark.parametrize("seconds", [None, 600])
def test_open_resumes_once_without_resetting_running_guard(guard, seconds):
    guard.start()
    guard.pause(seconds)
    guard.command("show")
    guard.command("autostart")
    assert not guard.running and guard.level.text() == "已暂停"
    guard.hide()
    guard.commands.put("open")
    guard.tick()
    assert guard.isVisible() and guard.running and guard.level.text() == "正常监测"
    assert guard.resume_at is None
    guard.policy.counts["distance"] = 2
    guard.command("open")
    guard.tick()
    assert guard.policy.counts["distance"] == 2
    guard.launch_worker.assert_called_once_with("burst", 0)


@pytest.mark.parametrize("action", ["pause", "quit"])
def test_immediate_reopen_waits_for_camera_release(guard, action):
    guard.start()
    guard.process = Mock()
    guard.worker_mode = "burst"
    guard.command(action)
    guard.command("open")
    guard.tick()
    assert not guard.running and guard.level.text() == "正在恢复监测"
    guard.launch_worker.assert_not_called()
    guard.process.readAllStandardOutput.return_value = b""
    guard.process.readAllStandardError.return_value = b""
    guard.worker_finished(0)
    guard.tick()
    assert guard.running and not guard.closing
    guard.launch_worker.assert_called_once_with("burst", 0)


@pytest.mark.parametrize("cancel", [False, True])
def test_reopen_during_meeting_can_be_cancelled(guard, monkeypatch, cancel):
    blocked = True
    monkeypatch.setattr(screen_guard_ui, "desktop_blocked", lambda: blocked)
    guard._monitor_desktop = True
    guard.pause()
    guard.command("open")
    guard.tick()
    assert guard.isVisible() and guard.level.text() == "等待勿扰结束"
    guard.launch_worker.assert_not_called()
    if cancel:
        guard.command("pause")
    blocked = False
    guard._sync_desktop_quiet()
    guard.tick()
    assert guard.running == (not cancel)
    assert guard.launch_worker.call_count == int(not cancel)


def test_open_requires_valid_calibration(guard):
    guard.camera_index.setValue(1)
    guard.command("open")
    guard.tick()
    assert guard.isVisible() and guard.level.text() == "请先校准"
    assert not guard.running and guard.calibrate_button.isEnabled()
    guard.launch_worker.assert_not_called()
