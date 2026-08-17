from datetime import datetime, timezone, timedelta

from healthdesk_agent.activity_state import (
    ACTIVITY_LABELS,
    ActivityStateTracker,
    format_activity_duration,
    normalize_activity_state,
)
from healthdesk_agent.companion import CompanionPetBase, activity_feedback


BEIJING = timezone(timedelta(hours=8))


def at(hour: int, minute: int = 0) -> datetime:
    return datetime(2026, 8, 17, hour, minute, tzinfo=BEIJING)


def test_activity_names_are_scoped_to_the_four_requested_states():
    assert ACTIVITY_LABELS == {
        "work": "工作",
        "rest": "休息",
        "exercise": "运动",
        "meal": "吃饭",
    }
    assert normalize_activity_state("study") == "work"
    assert normalize_activity_state("basketball") == "exercise"


def test_activity_tracker_records_switches_and_daily_duration(tmp_path):
    tracker = ActivityStateTracker(tmp_path)
    assert tracker.start("work", at(9)) == "work"
    assert tracker.switch("rest", at(10)) is True
    assert tracker.switch("exercise", at(10, 30)) is True
    assert tracker.switch("meal", at(11)) is True
    tracker.close(at(11, 45))

    snapshot = tracker.snapshot(as_of=at(11, 45))
    assert snapshot.state_seconds == {
        "work": 3600,
        "rest": 1800,
        "exercise": 1800,
        "meal": 2700,
    }
    assert snapshot.transition_counts == {
        "work": 0,
        "rest": 1,
        "exercise": 1,
        "meal": 1,
    }
    assert [item["state"] for item in snapshot.intervals] == [
        "work",
        "rest",
        "exercise",
        "meal",
    ]


def test_activity_tracker_recovers_only_to_last_checkpoint(tmp_path):
    interrupted = ActivityStateTracker(tmp_path)
    interrupted.start("work", at(9))
    interrupted.checkpoint(at(9, 10))

    restarted = ActivityStateTracker(tmp_path)
    assert restarted.start(at=at(9, 30)) == "work"
    snapshot = restarted.snapshot(as_of=at(9, 30))

    assert snapshot.state_seconds["work"] == 600
    assert snapshot.intervals[0]["source"] == "crash_recovery"


def test_same_activity_does_not_create_duplicate_interval(tmp_path):
    tracker = ActivityStateTracker(tmp_path)
    tracker.start("work", at(9))
    assert tracker.switch("work", at(9, 5)) is False
    tracker.close(at(9, 10))

    snapshot = tracker.snapshot(as_of=at(9, 10))
    assert snapshot.state_seconds["work"] == 600
    assert len(snapshot.intervals) == 1


def test_each_activity_has_a_distinct_pet_interaction():
    assert activity_feedback("work").animation == "review"
    assert activity_feedback("rest").animation == "idle"
    assert activity_feedback("exercise").animation == "jumping"
    assert activity_feedback("meal").animation == "waiting"
    assert "工作" in activity_feedback("work").message
    assert "休息" in activity_feedback("rest").message
    assert "运动" in activity_feedback("exercise").message
    assert "吃饭" in activity_feedback("meal").message
    assert format_activity_duration(3661) == "1 小时 1 分"


def test_pet_switches_activity_and_confirms_with_animation(monkeypatch):
    calls = {"cancelled": [], "states": [], "bubbles": []}

    class Value:
        current = "rest"

        def get(self):
            return self.current

        def set(self, value):
            self.current = value

    class Tracker:
        def switch(self, value):
            calls["tracker"] = value

    class Root:
        def after_cancel(self, value):
            calls["cancelled"].append(value)

    class Menu:
        def entryconfigure(self, index, **values):
            calls["menu"] = (index, values)

    monkeypatch.setattr("healthdesk_agent.companion.save_config", lambda config: None)
    pet = CompanionPetBase.__new__(CompanionPetBase)
    pet.activity_mode = "work"
    pet.activity_var = Value()
    pet.activity_tracker = Tracker()
    pet.activity_menu = Menu()
    pet.reminder_after_id = "work-timer"
    pet.root = Root()
    pet.config = {}
    pet.play_state = lambda state, seconds: calls["states"].append((state, seconds))
    pet.show_bubble = lambda message, duration: calls["bubbles"].append(
        (message, duration)
    )
    pet._refresh_activity_summary = lambda: None

    pet._on_activity_change()

    assert pet.activity_mode == "rest"
    assert calls["tracker"] == "rest"
    assert calls["cancelled"] == ["work-timer"]
    assert calls["states"][0][0] == "idle"
    assert "休息" in calls["bubbles"][0][0]
    assert calls["menu"] == (0, {"label": "当前状态：休息"})
