"""Agent launches the guard off the Tk thread and can clear it without killing it."""
import io
import json
import queue
import subprocess
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from healthdesk_agent import desktop_pet
from healthdesk_agent.desktop_pet import HealthDeskPet


def test_pet_launches_managed_guard_with_hidden_console(monkeypatch):
    calls = []
    process = SimpleNamespace(stdin=io.BytesIO(), poll=lambda: None)
    monkeypatch.setattr("healthdesk_agent.desktop_pet.subprocess.Popen", lambda cmd, **kwargs: calls.append((cmd, kwargs)) or process)
    pet = HealthDeskPet.__new__(HealthDeskPet)
    pet.screen_guard_process = None
    pet.posture_worker = None
    pet.show_bubble = lambda *_: None
    pet.open_screen_guard(autostart=True)
    command, options = calls[0]
    assert command[1].endswith("run_screen_guard.py")
    assert "--managed" in command and "--start" in command
    assert options["close_fds"] is True
    pet.pause_screen_guard()
    assert json.loads(process.stdin.getvalue()) == {"command": "pause"}
    assert len(calls) == 1


def test_pet_reuses_existing_owned_guard_and_stops_legacy_camera(monkeypatch):
    commands = []
    stopped = []
    pet = HealthDeskPet.__new__(HealthDeskPet)
    pet.screen_guard_process = None
    pet.posture_worker = object()
    pet.posture_enabled_var = SimpleNamespace(set=lambda value: stopped.append(value))
    pet._stop_posture = lambda **kwargs: stopped.append(kwargs)
    pet.show_bubble = lambda *_: None
    process = SimpleNamespace(stdin=io.BytesIO(), poll=lambda: None)
    monkeypatch.setattr("healthdesk_agent.desktop_pet.subprocess.Popen", lambda cmd, **kwargs: commands.append(cmd) or process)
    pet.open_screen_guard()
    pet.open_screen_guard()
    pet.pause_screen_guard()
    pet.open_screen_guard(autostart=True)
    pet.open_screen_guard()
    assert len(commands) == 1
    assert "--managed" in commands[0] and "--start" not in commands[0]
    assert stopped == [{"persist": False}, False]
    assert _commands(process) == ["open", "pause", "autostart", "open"]


@pytest.fixture
def pet(monkeypatch):
    pet = HealthDeskPet.__new__(HealthDeskPet)
    pet.root = SimpleNamespace(after=Mock())
    pet._exiting = pet.agent_muted = pet._desktop_quiet = False
    pet._last_agent_action_at = pet._next_desktop_check = 0.
    pet._last_agent_action_signature = pet._last_risk_candidate_id = ""
    pet.agent_ui_callbacks = queue.Queue()
    pet.agent_actions = queue.Queue()
    pet._poll_posture_events = Mock()
    pet._dismiss_bubbles = Mock()
    pet.play_state = Mock()
    pet.show_bubble = Mock()
    pet.screen_guard_process = SimpleNamespace(stdin=io.BytesIO(), poll=lambda: None)
    monkeypatch.setattr(desktop_pet, "desktop_blocked", lambda: False)
    monkeypatch.setattr(desktop_pet.subprocess, "Popen", Mock(side_effect=AssertionError("unexpected process")))
    return pet


def _risk(kind="heart_rate_attention"):
    return {"reminder_kind": kind, "candidate_id": "candidate-123", "message": "提醒内容"}


def _commands(process):
    return [json.loads(line)["command"] for line in process.stdin.getvalue().splitlines()]


@pytest.mark.parametrize("kind", [
    "posture_low_sustained", "screen_distance_too_close_sustained",
    "environment_attention", "heart_rate_attention", "wellness_break_priority",
])
def test_agent_sends_one_short_risk_to_owned_guard_without_second_bubble(pet, kind):
    pet._receive_agent_event("health_reminder", {"kind": kind})
    pet._receive_agent_event("pet_action", _risk(kind))
    pet._poll_agent_events()
    pet._last_agent_action_at = 0.  # a replay past the usual message deduplication period
    pet._receive_agent_event("pet_action", _risk(kind))
    pet._poll_agent_events()
    assert _commands(pet.screen_guard_process) == ["notify:" + kind]
    pet.play_state.assert_called_once_with("idle", 3)
    pet.show_bubble.assert_not_called()
    pet.dismiss_screen_reminder()
    assert _commands(pet.screen_guard_process)[-1] == "dismiss"


@pytest.mark.parametrize("action", [
    {"reason": "heart_rate_attention", "message": "健康风险"},
    _risk("continuous_work"),
    _risk("unknown"),
])
def test_chat_and_regular_reminders_keep_their_bubbles(pet, action):
    pet._receive_agent_event("pet_action", action)
    pet._poll_agent_events()
    assert _commands(pet.screen_guard_process) == []
    pet.show_bubble.assert_called_once()


def test_mute_and_quiet_block_new_risks_and_clear_current_alerts(pet, monkeypatch):
    pet._receive_agent_event("pet_action", _risk())
    pet._set_agent_muted(True)
    pet._poll_agent_events()
    pet._receive_agent_event("pet_action", _risk())
    assert pet.agent_actions.empty()
    assert _commands(pet.screen_guard_process) == []
    pet._set_agent_muted(False)
    pet._receive_agent_event("pet_action", _risk())
    pet._poll_agent_events()
    pet._receive_agent_event("pet_action", _risk("environment_attention"))
    monkeypatch.setattr(desktop_pet, "desktop_blocked", lambda: True)
    pet._sync_desktop_quiet()
    pet._poll_agent_events()
    assert _commands(pet.screen_guard_process) == ["notify:heart_rate_attention", "dismiss"]
    pet.show_bubble.assert_not_called()


def test_one_shot_helper_has_no_camera_or_private_command_line(pet, monkeypatch):
    pet.screen_guard_process = None
    helper = SimpleNamespace(stdin=io.BytesIO(), poll=lambda: None)
    launch = Mock(return_value=helper)
    monkeypatch.setattr(desktop_pet.subprocess, "Popen", launch)
    pet._receive_agent_event("pet_action", _risk())
    pet._poll_agent_events()
    assert pet._notify_risk("environment_attention")
    assert pet.screen_guard_process is None
    launch.assert_called_once()
    args, options = launch.call_args
    assert len(args[0]) == 3 and args[0][-1] == "--notify-only"
    assert options["stdin"] == subprocess.PIPE
    assert _commands(helper) == ["notify:heart_rate_attention", "notify:environment_attention"]
    pet._agent_alert_until = 0.0  # delayed helper startup can leave it visible past this estimate
    pet._set_agent_muted(True)
    assert _commands(helper)[-1] == "dismiss"
    # If the helper already handed the alert to an independent guard, contact it instead.
    helper.poll = lambda: 0
    pet.dismiss_screen_reminder()
    assert launch.call_args.args[0][-2:] == ["--command", "dismiss"]


def test_short_reason_bubble_if_guard_cannot_launch(pet, monkeypatch):
    pet.screen_guard_process = None
    monkeypatch.setattr(desktop_pet.subprocess, "Popen", Mock(side_effect=OSError("unavailable")))
    pet._receive_agent_event("pet_action", _risk("environment_attention"))
    pet._poll_agent_events()
    pet.show_bubble.assert_called_once_with("环境风险 · 提醒内容", 3000)
