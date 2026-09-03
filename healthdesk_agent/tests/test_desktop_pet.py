import json
import queue

from healthdesk_agent.disclaimer_policy import HEALTH_DISCLAIMER
from healthdesk_agent.desktop_pet import (
    HealthDeskPet,
    LocalAgentClient,
    PetAction,
    build_health_dashboard_view,
    calculate_bubble_placement,
    format_agent_chat_output,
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


def test_pet_launches_profile_graph_as_single_child_process(monkeypatch):
    calls = []

    class FakeProcess:
        @staticmethod
        def poll():
            return None

    def fake_popen(command, **kwargs):
        calls.append((command, kwargs))
        return FakeProcess()

    monkeypatch.setattr("healthdesk_agent.desktop_pet.subprocess.Popen", fake_popen)
    monkeypatch.setattr("healthdesk_agent.desktop_pet.sys.executable", "pythonw.exe")
    pet = HealthDeskPet.__new__(HealthDeskPet)
    pet.profile = type("Profile", (), {"pet_name": "小加"})()
    pet.agent_client = type("Client", (), {"base_url": "http://127.0.0.1:8000"})()
    pet.profile_graph_process = None
    pet.play_state = lambda *_args: None
    pet.show_bubble = lambda *_args: None

    pet.open_profile_graph()

    assert len(calls) == 1
    assert calls[0][0][:3] == [
        "pythonw.exe", "-m", "healthdesk_agent.profile_graph_ui"
    ]
    assert "desktop-pet-chat" in calls[0][0]
    assert calls[0][1]["close_fds"] is True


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
    assert normalize_knowledge_response_mode("LLM + 自动 RAG") == "llm_refine"
    assert normalize_knowledge_response_mode("LLM 提炼") == "llm_refine"
    assert normalize_knowledge_response_mode("unknown") == "llm_refine"
    assert knowledge_response_mode_label("raw_chunks") == "原始切块"
    assert knowledge_response_mode_label("llm_refine") == "LLM + 自动 RAG"


def test_external_chat_sources_are_visible_deduplicated_and_limited():
    answer = format_agent_chat_output(
        {
            "task_type": "external_information",
            "summary": "已整理实时公开信息。",
            "sources": [
                "https://example.com/one",
                "https://example.com/one",
                "https://example.com/two",
                "https://example.com/three",
                "https://example.com/four",
            ],
            "guardrail_notice": "",
        }
    )

    assert "参考来源：" in answer
    assert answer.count("https://example.com/one") == 1
    assert "https://example.com/three" in answer
    assert "https://example.com/four" not in answer
    assert "医疗诊断" not in answer


def test_empty_guardrail_notice_adds_no_blank_line_or_suffix():
    answer = format_agent_chat_output(
        {
            "task_type": "general_chat",
            "summary": "你好，我是小加。",
            "recommendations": [],
            "sources": [],
            "guardrail_notice": "",
        }
    )

    assert answer == "你好，我是小加。"


def test_health_guardrail_notice_remains_the_last_paragraph():
    answer = format_agent_chat_output(
        {
            "task_type": "health_snapshot",
            "summary": "当前办公健康状态已整理。",
            "recommendations": ["起身活动两分钟。"],
            "sources": [],
            "guardrail_notice": HEALTH_DISCLAIMER,
        }
    )

    assert answer.endswith(HEALTH_DISCLAIMER)
    assert answer.splitlines()[-1] == HEALTH_DISCLAIMER


def test_agent_event_polling_continues_after_one_ui_callback_fails():
    scheduled = []
    completed = []

    class FakeRoot:
        @staticmethod
        def after(delay, callback):
            scheduled.append((delay, callback))

    def failed_callback(_value, _error):
        raise RuntimeError("render failed")

    pet = HealthDeskPet.__new__(HealthDeskPet)
    pet._exiting = False
    pet.root = FakeRoot()
    pet._poll_posture_events = lambda: None
    pet.agent_ui_callbacks = queue.Queue()
    pet.agent_actions = queue.Queue()
    pet.agent_ui_callbacks.put((failed_callback, None, None))
    pet.agent_ui_callbacks.put(
        (lambda value, error: completed.append((value, error)), "answer", None)
    )

    pet._poll_agent_events()

    assert completed == [("answer", None)]
    assert scheduled and scheduled[0][0] == 100


def test_chat_completion_restores_input_status_and_controls():
    class FakeVariable:
        value = "小加正在思考…"

        def set(self, value):
            self.value = value

    class FakeWidget:
        state = "disabled"
        focused = False

        @staticmethod
        def winfo_exists():
            return True

        def configure(self, **values):
            self.state = values.get("state", self.state)

        def focus_set(self):
            self.focused = True

    pet = HealthDeskPet.__new__(HealthDeskPet)
    pet.chat_status_var = FakeVariable()
    pet.chat_entry = FakeWidget()
    pet.chat_send = FakeWidget()

    pet._enable_chat_input()

    assert pet.chat_status_var.value == "输入消息"
    assert pet.chat_entry.state == "normal"
    assert pet.chat_entry.focused is True
    assert pet.chat_send.state == "normal"


def test_local_agent_client_waits_for_full_rag_workflow(monkeypatch):
    captured = {}

    class FakeResponse:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        @staticmethod
        def read():
            return json.dumps({"output": {"summary": "ok"}}).encode("utf-8")

    def fake_urlopen(request, timeout):
        captured["url"] = request.full_url
        captured["timeout"] = timeout
        return FakeResponse()

    monkeypatch.setattr(
        "healthdesk_agent.desktop_pet.read_environment_variable",
        lambda _name: "",
    )
    monkeypatch.setattr(
        "healthdesk_agent.desktop_pet.urllib.request.urlopen",
        fake_urlopen,
    )

    result = LocalAgentClient("http://127.0.0.1:8000").run_agent("空气质量标准")

    assert result["output"]["summary"] == "ok"
    assert captured["url"].endswith("/api/v1/agent/run")
    assert captured["timeout"] == 75.0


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
