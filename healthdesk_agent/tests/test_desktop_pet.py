from healthdesk_agent.desktop_pet import (
    HealthDeskPet,
    PetAction,
    build_health_dashboard_view,
    calculate_bubble_placement,
    knowledge_response_mode_label,
    normalize_knowledge_response_mode,
)
from healthdesk_agent.companion import calculate_pet_dock_geometry


def test_pet_action_maps_health_state_to_xiao_ling_animation():
    assert PetAction(animation="wave").frame_state() == "waving"
    assert PetAction(animation="breathe").frame_state() == "waiting"
    assert PetAction(animation="stretch").frame_state() == "jumping"
    assert PetAction(emotion="alert", priority=5).frame_state() == "review"
    assert PetAction(reason="api_offline").frame_state() == "failed"


def test_pet_launches_collector_in_background(monkeypatch):
    calls = {}
    bubbles = []
    states = []

    class FakeProcess:
        def poll(self):
            return None

    class FakeRoot:
        @staticmethod
        def after(_delay, callback):
            callback()

    def fake_popen(command, **kwargs):
        calls["command"] = command
        calls["kwargs"] = kwargs
        return FakeProcess()

    monkeypatch.setattr("healthdesk_agent.desktop_pet.subprocess.Popen", fake_popen)
    monkeypatch.setattr("healthdesk_agent.desktop_pet.sys.executable", "pythonw.exe")

    pet = HealthDeskPet.__new__(HealthDeskPet)
    pet.root = FakeRoot()
    pet.play_state = lambda state, duration: states.append((state, duration))
    pet.show_bubble = lambda message, duration: bubbles.append((message, duration))

    pet.open_data_collector_panel()

    assert calls["command"][0] == "pythonw.exe"
    assert calls["command"][1].endswith("scripts\\run_local_collector.py")
    assert calls["kwargs"]["close_fds"] is True
    assert pet.collector_process is not None
    assert states[0][0] == "waiting"
    assert states[-1][0] == "waving"
    assert any("数据采集面板已打开" in message for message, _duration in bubbles)


def test_pet_reports_existing_collector_activation():
    bubbles = []

    class ExistingInstanceSignal:
        @staticmethod
        def poll():
            return 0

    pet = HealthDeskPet.__new__(HealthDeskPet)
    pet.play_state = lambda *_args: None
    pet.show_bubble = lambda message, duration: bubbles.append((message, duration))

    pet._finish_data_collector_launch(ExistingInstanceSignal())

    assert "正在运行" in bubbles[-1][0]


def test_pet_health_menu_delegates_posture_controls_to_collector(monkeypatch):
    class FakeMenu:
        def __init__(self, *_args, **_kwargs):
            self.items = []

        def add_command(self, **kwargs):
            self.items.append(("command", kwargs))

        def add_checkbutton(self, **kwargs):
            self.items.append(("checkbutton", kwargs))

        def add_separator(self):
            self.items.append(("separator", {}))

        def insert_cascade(self, index, **kwargs):
            self.items.append(("cascade", {"index": index, **kwargs}))

    monkeypatch.setattr("healthdesk_agent.desktop_pet.tk.Menu", FakeMenu)
    pet = HealthDeskPet.__new__(HealthDeskPet)
    pet.menu = FakeMenu()
    pet.agent_muted_var = object()

    pet._augment_menu()

    health_menu = next(
        item[1]["menu"] for item in pet.menu.items if item[0] == "cascade"
    )
    labels = {
        item[1].get("label")
        for item in health_menu.items
        if item[0] in {"command", "checkbutton"}
    }
    assert "打开数据采集面板…" in labels
    assert "启用本地坐姿评估" not in labels
    assert "坐姿评估面板…" not in labels
    assert "重新校准正坐姿" not in labels


def test_bubble_placement_remains_visible():
    x, y, side = calculate_bubble_placement(1700, 800, 192, 208, 260, 100, 1920, 1080)
    assert side in {"left", "above"}
    assert 12 <= x <= 1920 - 260 - 12
    assert 12 <= y <= 1080 - 100 - 12


def test_pet_auto_hide_docks_to_nearest_monitor_edge():
    right = calculate_pet_dock_geometry(
        1700, 780, 192, 208, 0, 0, 1920, 1040, reveal_pixels=12
    )
    assert right.edge == "right"
    assert (right.visible_x, right.hidden_x) == (1728, 1908)
    assert right.visible_y == 780

    left = calculate_pet_dock_geometry(
        -1910, 120, 192, 208, -1920, 0, 0, 1040, reveal_pixels=12
    )
    assert left.edge == "left"
    assert (left.visible_x, left.hidden_x) == (-1920, -2100)
    assert left.visible_y == 120


def test_pet_auto_hide_clamps_to_monitor_work_area():
    dock = calculate_pet_dock_geometry(
        1800, 990, 192, 208, 0, 0, 1920, 1040, reveal_pixels=4
    )
    assert dock.hidden_x == 1912  # reveal width is kept usable at a minimum of 8 px
    assert dock.visible_y == 832


def test_knowledge_response_mode_maps_ui_labels_and_safe_default():
    assert normalize_knowledge_response_mode("原始切块") == "raw_chunks"
    assert normalize_knowledge_response_mode("LLM 提炼") == "llm_refine"
    assert normalize_knowledge_response_mode("unknown") == "llm_refine"
    assert knowledge_response_mode_label("raw_chunks") == "原始切块"


def test_health_dashboard_shows_current_heart_rate_without_llm():
    view = build_health_dashboard_view(
        {
            "generated_at": "2026-08-06T04:57:54+00:00",
            "ppg_vital": {
                "observed_at": "2026-08-06T04:57:53+00:00",
                "quality": "medium",
                "age_seconds": 1.2,
                "stale": False,
                "payload": {
                    "heart_rate_bpm": 67,
                    "avg_hr_30s": 68.7,
                    "avg_hr_60s": 67.5,
                    "raw_ppg_available": False,
                },
            },
            "environment": None,
            "posture": {
                "payload": {
                    "posture_state": "good",
                    "score": 92,
                    "screen_distance_cm": 48.2,
                    "screen_distance_too_close": True,
                },
            },
        }
    )
    assert view["heart_rate"] == "67"
    assert view["averages"] == "68.7 / 67.5"
    assert view["posture"] == "92"
    assert "离屏 48.2 cm（过近）" in view["posture_detail"]
    assert view["updated_at"] == "北京时间 12:57:53"


def test_health_dashboard_explains_raw_ppg_without_heart_rate():
    view = build_health_dashboard_view(
        {
            "ppg_vital": {
                "quality": "high",
                "age_seconds": 1,
                "stale": False,
                "payload": {
                    "heart_rate_bpm": None,
                    "raw_ppg_available": True,
                    "ppg_sample_rate_hz": 55,
                },
            }
        }
    )
    assert view["heart_rate"] == "—"
    assert "当前模式不输出心率" in view["heart_detail"]


def test_health_dashboard_keeps_recent_valid_posture_score_during_brief_dropout():
    view = build_health_dashboard_view(
        {
            "posture": {
                "payload": {
                    "posture_state": "no_pose",
                    "score": None,
                    "quality_hint": "请让双肩完整进入画面。",
                },
                "last_valid_score": 86,
                "last_valid_score_age_seconds": 4.2,
            }
        }
    )

    assert view["posture"] == "86"
    assert "最近有效评分" in view["posture_detail"]
    assert "4 秒前" in view["posture_detail"]
