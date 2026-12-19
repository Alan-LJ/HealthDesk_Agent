"""Desktop companions for HealthDesk.

The current character, chat, reminder and animation shell is retained. Camera
use is intentionally limited to local PositionDetect-style posture scoring.
"""

from __future__ import annotations

import json
import logging
import os
import queue
import sqlite3
import subprocess
import sys
import threading
import time
import tkinter as tk
import base64
import ctypes
import urllib.error
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from functools import partial
from pathlib import Path
from typing import Any, Callable

from tkinter import messagebox, ttk

from .activity_state import activity_context_feature
from .desktop_context import desktop_blocked, desktop_summary, get_preferences, update_preferences
from .desktop_preferences_ui import open_desktop_preferences
from .desktop_service import start_desktop_monitor
from .companion import (
    CompanionPetBase,
    PROJECT_ROOT,
    calculate_bubble_placement,
    save_config,
)
from .posture import (
    CameraPostureWorker,
    CalibrationData,
    PostureMonitorConfig,
    PostureSnapshot,
    discover_cameras,
)
from .pet_environment import read_environment_variable
from .screen_guard import POPUP_SECONDS, RISK_KINDS, TINT_SECONDS
from .screen_guard_io import autostart_enabled as screen_guard_autostart_enabled
from .user_profile import UserProfile, load_active_profile


_INSTANCE_MUTEX: int | None = None
_LOG = logging.getLogger(__name__)

KNOWLEDGE_RESPONSE_MODE_LABELS = {
    "raw_chunks": "原始切块",
    "llm_refine": "LLM + 自动 RAG",
}


def normalize_knowledge_response_mode(value: str | None) -> str:
    """Map persisted values or UI labels to the Agent API contract."""

    candidate = str(value or "").strip()
    if candidate in KNOWLEDGE_RESPONSE_MODE_LABELS:
        return candidate
    for mode, label in KNOWLEDGE_RESPONSE_MODE_LABELS.items():
        if candidate == label:
            return mode
    return "llm_refine"


def knowledge_response_mode_label(value: str | None) -> str:
    return KNOWLEDGE_RESPONSE_MODE_LABELS[normalize_knowledge_response_mode(value)]


def format_agent_chat_output(output: dict[str, Any]) -> str:
    """Render one Agent response consistently across local and external evidence."""

    lines = [str(output.get("summary", "状态已更新。"))]
    lines.extend(f"· {item}" for item in (output.get("recommendations") or []))
    task_type = str(output.get("task_type") or "")
    runtime = str(output.get("runtime", ""))
    sensor_prefixes = ("ppg_vital:", "environment:", "posture:")
    citations = list(
        dict.fromkeys(
            str(source)
            for source in (output.get("sources") or [])
            if not str(source).startswith(sensor_prefixes)
        )
    )
    external_sources = any(
        source.startswith(("http://", "https://", "mcp:"))
        for source in citations
    )
    show_sources = task_type in {
        "knowledge_qa",
        "external_information",
        "weather",
    } or external_sources
    if (
        show_sources
        and citations
        and (task_type != "knowledge_qa" or not runtime.startswith("rag_raw_chunks"))
    ):
        lines.append("参考来源：")
        lines.extend(f"· {source}" for source in citations[:3])
    if task_type == "knowledge_qa":
        if runtime == "rag_raw_chunks":
            mode_note = "原始 Top-5 检索切块（手动选择，未调用 LLM）"
        elif runtime == "rag_raw_chunks_no_llm":
            mode_note = "原始 Top-5 检索切块（LLM 未配置，自动回退）"
        elif runtime == "rag_raw_chunks_after_llm_error":
            mode_note = "原始 Top-5 检索切块（LLM 调用失败，自动回退）"
        elif runtime.startswith("openai_compatible:"):
            mode_note = "DeepSeek 基于 Top-5 检索证据提炼"
        else:
            mode_note = "本地知识检索"
        lines.append(f"回答模式：{mode_note}")
    notice = str(output.get("guardrail_notice", "")).strip()
    if notice:
        lines.append(notice)
    return "\n".join(lines)


def _acquire_desktop_pet_instance() -> bool:
    """Prevent two Xiao Jia processes from competing for the webcam."""

    global _INSTANCE_MUTEX
    if os.name != "nt":
        return True
    kernel32 = ctypes.windll.kernel32
    kernel32.CreateMutexW.restype = ctypes.c_void_p
    # Keep the cross-version lock ID so a previous release cannot start a second pet.
    handle = kernel32.CreateMutexW(
        None, False, "Local\\HealthDeskAgent-XiaoLing-DesktopPet"
    )
    if not handle:
        return True
    if kernel32.GetLastError() == 183:  # ERROR_ALREADY_EXISTS
        kernel32.CloseHandle(ctypes.c_void_p(handle))
        return False
    _INSTANCE_MUTEX = int(handle)
    return True


@dataclass(slots=True)
class PetAction:
    emotion: str = "calm"
    animation: str = "idle"
    message: str = "我在呀，会陪你一起留意工作和身体状态。"
    priority: int = 1
    interruptible: bool = True
    reason: str = "startup"
    reminder_kind: str = ""
    candidate_id: str = ""

    @classmethod
    def from_dict(cls, value: dict[str, Any]) -> "PetAction":
        return cls(
            emotion=str(value.get("emotion", "calm")),
            animation=str(value.get("animation", "idle")),
            message=str(value.get("message", "状态已经更新啦。"))[:240],
            priority=max(0, min(int(value.get("priority", 1)), 5)),
            interruptible=bool(value.get("interruptible", True)),
            reason=str(value.get("reason", "agent")),
            reminder_kind=str(value.get("reminder_kind") or ""),
            candidate_id=str(value.get("candidate_id") or ""),
        )

    def frame_state(self) -> str:
        if self.reason == "api_offline":
            return "failed"
        if self.priority >= 5 or self.emotion == "alert":
            return "review"
        return {
            "idle": "idle",
            "wave": "waving",
            "breathe": "waiting",
            "stretch": "jumping",
            "drink": "waving",
            "alert": "review",
        }.get(self.animation, "idle")


CHINA_STANDARD_TIME = timezone(timedelta(hours=8), name="Asia/Shanghai")


def _local_time_label(value: Any) -> str:
    if not value:
        return "等待数据"
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed.astimezone(CHINA_STANDARD_TIME).strftime("%H:%M:%S")
    except (TypeError, ValueError):
        return "时间未知"


def build_health_dashboard_view(snapshot: dict[str, Any]) -> dict[str, str]:
    """Convert the deterministic Agent snapshot into user-facing metric text."""

    quality_labels = {"high": "高", "medium": "中", "low": "低", "unknown": "未知"}
    ppg = snapshot.get("ppg_vital") if isinstance(snapshot, dict) else None
    if isinstance(ppg, dict):
        payload = ppg.get("payload") if isinstance(ppg.get("payload"), dict) else {}
        heart_rate = payload.get("heart_rate_bpm")
        stale = bool(ppg.get("stale"))
        age = ppg.get("age_seconds")
        quality = quality_labels.get(str(ppg.get("quality", "unknown")), "未知")
        age_text = f"{float(age):.0f} 秒前" if isinstance(age, (int, float)) else "刚刚"
        connection = "数据已过期" if stale else "在线"
        ppg_status = f"Polar {connection} · 质量{quality} · {age_text}"
        if heart_rate is None:
            heart_rate_value = "—"
            if payload.get("raw_ppg_available"):
                rate = payload.get("ppg_sample_rate_hz") or "未知"
                heart_rate_detail = f"原始 PPG {rate} Hz；当前模式不输出心率"
            else:
                heart_rate_detail = "Polar 在线，等待标准心率特征"
        else:
            heart_rate_value = str(int(heart_rate))
            heart_rate_detail = "BPM · 当前值" + (" · 已过期" if stale else "")
        avg_30 = payload.get("avg_hr_30s")
        avg_60 = payload.get("avg_hr_60s")
        averages_value = (
            f"{float(avg_30):.1f} / {float(avg_60):.1f}"
            if isinstance(avg_30, (int, float)) and isinstance(avg_60, (int, float))
            else "—"
        )
        averages_detail = "30 秒 / 60 秒平均 BPM"
        ppg_updated = ppg.get("observed_at") or payload.get("last_update_time")
    else:
        heart_rate_value = averages_value = "—"
        heart_rate_detail = "尚未收到 Polar 心率数据"
        averages_detail = "等待连续心率样本"
        ppg_status = "Polar 数据源未连接"
        ppg_updated = snapshot.get("generated_at") if isinstance(snapshot, dict) else None

    posture = snapshot.get("posture") if isinstance(snapshot, dict) else None
    if isinstance(posture, dict):
        payload = posture.get("payload") if isinstance(posture.get("payload"), dict) else {}
        score = payload.get("score")
        screen_distance = payload.get("screen_distance_cm")
        distance_detail = (
            f" · 离屏 {float(screen_distance):.1f} cm"
            + ("（过近）" if payload.get("screen_distance_too_close") else "")
            if isinstance(screen_distance, (int, float))
            else ""
        )
        if score is not None:
            posture_value = str(int(score))
            posture_detail = "当前评分 · 3 秒中位数评估" + distance_detail
        elif posture.get("last_valid_score") is not None:
            posture_value = str(int(posture["last_valid_score"]))
            age = posture.get("last_valid_score_age_seconds")
            age_text = f"{float(age):.0f} 秒前" if isinstance(age, (int, float)) else "刚刚"
            posture_detail = (
                f"最近有效评分 · 当前关键点不足 · {age_text}" + distance_detail
            )
        elif payload.get("posture_state") == "calibrating":
            posture_value = "校准中"
            posture_detail = "请保持眼睛、鼻子和双肩稳定入镜"
        else:
            posture_value = "—"
            posture_detail = str(
                payload.get("quality_hint") or "关键点不稳定或坐姿评估未就绪"
            )
    else:
        posture_value = "—"
        posture_detail = "本地坐姿评估未启动"

    environment = snapshot.get("environment") if isinstance(snapshot, dict) else None
    if isinstance(environment, dict):
        payload = environment.get("payload") if isinstance(environment.get("payload"), dict) else {}
        temperature = payload.get("temperature_c")
        humidity = payload.get("humidity_percent")
        environment_value = (
            f"{float(temperature):.1f} °C"
            if isinstance(temperature, (int, float))
            else "—"
        )
        environment_detail = (
            f"相对湿度 {float(humidity):.0f} %RH"
            if isinstance(humidity, (int, float))
            else "等待湿度数据"
        )
    else:
        environment_value = "—"
        environment_detail = "温湿度传感器未接入"

    return {
        "heart_rate": heart_rate_value,
        "heart_detail": heart_rate_detail,
        "averages": averages_value,
        "averages_detail": averages_detail,
        "posture": posture_value,
        "posture_detail": posture_detail,
        "environment": environment_value,
        "environment_detail": environment_detail,
        "ppg_status": ppg_status,
        "updated_at": f"北京时间 {_local_time_label(ppg_updated)}",
    }


class LocalAgentClient:
    """Small standard-library client for the local HealthDesk Agent API."""

    def __init__(self, base_url: str, request_timeout: float | None = None) -> None:
        self.base_url = base_url.rstrip("/")
        configured_timeout = request_timeout
        if configured_timeout is None:
            raw_timeout = read_environment_variable("HDA_AGENT_CLIENT_TIMEOUT_SEC") or "75"
            try:
                configured_timeout = float(raw_timeout)
            except ValueError:
                configured_timeout = 75.0
        self.request_timeout = max(30.0, min(float(configured_timeout), 300.0))

    def run_agent(
        self,
        task: str,
        user_id: str = "desktop-pet",
        knowledge_response_mode: str = "llm_refine",
        thread_id: str = "default",
    ) -> dict[str, Any]:
        request = urllib.request.Request(
            f"{self.base_url}/api/v1/agent/run",
            data=json.dumps(
                {
                    "task": task,
                    "user_id": user_id,
                    "thread_id": thread_id,
                    "knowledge_response_mode": normalize_knowledge_response_mode(
                        knowledge_response_mode
                    ),
                },
                ensure_ascii=False,
            ).encode("utf-8"),
            method="POST",
            headers={
                "Content-Type": "application/json; charset=utf-8",
                "Accept": "application/json",
            },
        )
        with urllib.request.urlopen(request, timeout=self.request_timeout) as response:
            return json.loads(response.read().decode("utf-8"))

    def health(self) -> dict[str, Any]:
        request = urllib.request.Request(
            f"{self.base_url}/health", headers={"Accept": "application/json"}
        )
        with urllib.request.urlopen(request, timeout=5) as response:
            return json.loads(response.read().decode("utf-8"))

    def current_state(self) -> dict[str, Any]:
        request = urllib.request.Request(
            f"{self.base_url}/api/v1/state/current",
            headers={"Accept": "application/json"},
        )
        with urllib.request.urlopen(request, timeout=5) as response:
            return json.loads(response.read().decode("utf-8"))

    def get_thresholds(self) -> dict[str, Any]:
        request = urllib.request.Request(
            f"{self.base_url}/api/v1/config/thresholds",
            headers={"Accept": "application/json"},
        )
        with urllib.request.urlopen(request, timeout=5) as response:
            return json.loads(response.read().decode("utf-8"))

    def put_thresholds(self, values: dict[str, Any]) -> dict[str, Any]:
        request = urllib.request.Request(
            f"{self.base_url}/api/v1/config/thresholds",
            data=json.dumps(values, ensure_ascii=False).encode("utf-8"),
            method="PUT",
            headers={
                "Content-Type": "application/json; charset=utf-8",
                "Accept": "application/json",
            },
        )
        with urllib.request.urlopen(request, timeout=8) as response:
            return json.loads(response.read().decode("utf-8"))

    def get_reminder_policy(self) -> dict[str, Any]:
        request = urllib.request.Request(
            f"{self.base_url}/api/v1/config/reminder-policy",
            headers={"Accept": "application/json"},
        )
        with urllib.request.urlopen(request, timeout=5) as response:
            return json.loads(response.read().decode("utf-8"))

    def put_reminder_policy(self, values: dict[str, Any]) -> dict[str, Any]:
        request = urllib.request.Request(
            f"{self.base_url}/api/v1/config/reminder-policy",
            data=json.dumps(values, ensure_ascii=False).encode("utf-8"),
            method="PUT",
            headers={
                "Content-Type": "application/json; charset=utf-8",
                "Accept": "application/json",
            },
        )
        with urllib.request.urlopen(request, timeout=8) as response:
            return json.loads(response.read().decode("utf-8"))

    def push_feature(self, feature: dict[str, Any]) -> dict[str, Any]:
        request = urllib.request.Request(
            f"{self.base_url}/api/v1/ingestion/features",
            data=json.dumps(feature, ensure_ascii=False).encode("utf-8"),
            method="POST",
            headers={
                "Content-Type": "application/json; charset=utf-8",
                "Accept": "application/json",
            },
        )
        with urllib.request.urlopen(request, timeout=20) as response:
            return json.loads(response.read().decode("utf-8"))

    def listen(
        self,
        stop: threading.Event,
        callback: Callable[[str, dict[str, Any]], None],
    ) -> None:
        while not stop.is_set():
            request = urllib.request.Request(
                f"{self.base_url}/api/v1/events/stream",
                headers={"Accept": "text/event-stream", "Cache-Control": "no-cache"},
            )
            try:
                with urllib.request.urlopen(request, timeout=45) as response:
                    event_type = "message"
                    data_lines: list[str] = []
                    while not stop.is_set():
                        raw = response.readline()
                        if not raw:
                            break
                        line = raw.decode("utf-8", errors="replace").rstrip("\r\n")
                        if line.startswith("event:"):
                            event_type = line[6:].strip()
                        elif line.startswith("data:"):
                            data_lines.append(line[5:].strip())
                        elif not line and data_lines:
                            callback(event_type, json.loads("\n".join(data_lines)))
                            event_type, data_lines = "message", []
            except (OSError, ValueError, urllib.error.URLError):
                stop.wait(3)


class HealthDeskPet(CompanionPetBase):
    """Desktop companion driven by Polar, environment and posture facts."""

    def __init__(self, api_url: str | None = None) -> None:
        self._runtime_services_started = False
        self.agent_stop_event = threading.Event()
        self.agent_actions: queue.Queue[tuple[PetAction, bool]] = queue.Queue()
        self.agent_ui_callbacks: queue.Queue[
            tuple[Callable[[Any, Exception | None], None], Any, Exception | None]
        ] = queue.Queue()
        self.chat_status_var: tk.StringVar | None = None
        self._last_agent_action_signature = ""
        self._last_agent_action_at = 0.0
        self.posture_event_queue: queue.Queue[tuple[str, Any]] = queue.Queue()
        self.posture_worker: CameraPostureWorker | None = None
        self.posture_snapshot: PostureSnapshot | None = None
        self.posture_last_error: str | None = None
        self.posture_panel: tk.Toplevel | None = None
        self.posture_preview_label: tk.Label | None = None
        self.posture_preview_image: tk.PhotoImage | None = None
        self.posture_status_var: tk.StringVar | None = None
        self.posture_score_var: tk.StringVar | None = None
        self.posture_stage_var: tk.StringVar | None = None
        self.posture_quality_var: tk.StringVar | None = None
        self.posture_distance_var: tk.StringVar | None = None
        self.health_panel: tk.Toplevel | None = None
        self.health_metric_vars: dict[str, tk.StringVar] = {}
        self.health_status_var: tk.StringVar | None = None
        self.health_refresh_button: tk.Button | None = None
        self.knowledge_mode_var: tk.StringVar | None = None
        self._health_refresh_inflight = False
        self._health_refresh_after_id: str | None = None
        self.collector_process: subprocess.Popen[bytes] | None = None
        self.profile_graph_process: subprocess.Popen[bytes] | None = None
        self.desktop_usage_process: subprocess.Popen[bytes] | None = None
        self.screen_guard_process: subprocess.Popen[bytes] | None = None
        self._notification_process: subprocess.Popen[bytes] | None = None
        self._last_risk_candidate_id = ""
        self._agent_alert_until = 0.0
        self._last_posture_push_at = 0.0
        self._posture_push_error_at = 0.0
        self._activity_push_lock = threading.Lock()
        self._desktop_monitor = None
        self._desktop_panel = None
        self._desktop_quiet = False
        self._next_desktop_check = 0.0
        super().__init__()

        configured_url = api_url or os.getenv("HEALTHDESK_AGENT_API") or str(
            self.config.get("agent_api_url", "http://127.0.0.1:8000")
        )
        self.agent_client = LocalAgentClient(configured_url)
        self.agent_muted = bool(self.config.get("mute_proactive", False))
        self.agent_muted_var = tk.BooleanVar(value=self.agent_muted)
        self._quiet_flags = {
            name: tk.BooleanVar(value=False)
            for name in ("manual_meeting", "manual_quiet")
        }
        self.posture_enabled_var = tk.BooleanVar(
            value=bool(self.config.get("posture_enabled", False))
        )
        self.theme.paint(self._augment_menu(), "menu")
        if not self.profile_needs_onboarding:
            self._start_runtime_services()

    def _start_runtime_services(self) -> None:
        if self._runtime_services_started:
            return
        self._runtime_services_started = True
        self._desktop_monitor = start_desktop_monitor()
        if screen_guard_autostart_enabled():
            self.root.after(1200, lambda: self.open_screen_guard(autostart=True))
        self._start_agent_listener()
        self._sync_reminder_policy()
        self.on_activity_context_updated()
        self.root.after(100, self._poll_agent_events)
        self.root.after(
            700,
            lambda: None if desktop_blocked() else self._request_healthdesk(
                "请同步当前办公健康快照。",
                show_action=True,
                user_id="desktop-pet-startup",
            ),
        )

    def on_activity_context_updated(self) -> None:
        if (
            not getattr(self, "_runtime_services_started", False)
            or not hasattr(self, "agent_client")
            or not self._activity_push_lock.acquire(blocking=False)
        ):
            return
        feature = activity_context_feature(
            self.activity_tracker.snapshot(),
            user_id="local-user",
        ).model_dump(mode="json")

        def work() -> None:
            try:
                self.agent_client.push_feature(feature)
            except (OSError, ValueError, urllib.error.URLError):
                # Context is opportunistic. The next 30-second checkpoint
                # retries without interrupting the user.
                pass
            finally:
                self._activity_push_lock.release()

        threading.Thread(
            target=work,
            name="activity-context-push",
            daemon=True,
        ).start()

    def on_scheduled_reminder(self) -> bool:
        if not getattr(self, "_runtime_services_started", False):
            return False
        feature = activity_context_feature(
            self.activity_tracker.snapshot(),
            user_id="local-user",
        ).model_dump(mode="json")

        def work() -> None:
            try:
                response = self.agent_client.push_feature(feature)
                self.agent_ui_callbacks.put(
                    (self._scheduled_reminder_result, response, None)
                )
            except (OSError, ValueError, urllib.error.URLError) as exc:
                self.agent_ui_callbacks.put(
                    (self._scheduled_reminder_result, None, exc)
                )

        threading.Thread(
            target=work,
            name="continuous-work-reminder-candidate",
            daemon=True,
        ).start()
        return True

    def _scheduled_reminder_result(
        self,
        _value: Any,
        error: Exception | None,
    ) -> None:
        # Repeated checkpoints carry the current session and working time.
        # Let the server re-evaluate after reconnect instead of playing a stale
        # local bubble on top of its pending reminder.
        if (error is not None and not self.agent_muted and not desktop_blocked()
                and not desktop_summary()["enabled"]):
            CompanionPetBase.study_reminder(self)

    def _sync_desktop_quiet(self) -> None:
        now = time.monotonic()
        if now < self._next_desktop_check:
            return
        self._next_desktop_check = now + 0.5
        blocked = desktop_blocked()
        if blocked == self._desktop_quiet:
            return
        self._desktop_quiet = blocked
        if blocked:
            self._dismiss_bubbles(keep_manual=True)
            self._clear_agent_alert()
            self.play_state("idle", 0.5)
        else:
            # Retry the current session, not a popup captured before the meeting.
            self.on_activity_context_updated()

    def show_bubble(self, text: str, duration_ms: int = 8000) -> None:
        if not desktop_blocked():
            super().show_bubble(text, duration_ms)

    def _show_menu(self, event: tk.Event) -> None:
        try:
            prefs = get_preferences()
            for key, flag in self._quiet_flags.items():
                flag.set(prefs[key])
        except (OSError, ValueError, sqlite3.Error):
            _LOG.warning("Desktop settings unavailable")
        super()._show_menu(event)

    def _toggle_quiet_flag(self, name: str) -> None:
        flag = self._quiet_flags[name]
        try:
            update_preferences(**{name: bool(flag.get())})
        except (OSError, ValueError, sqlite3.Error):
            flag.set(not flag.get())
            messagebox.showerror("办公活动与勿扰", "无法保存勿扰状态，请检查本地配置。", parent=self.root)
            return
        self._next_desktop_check = 0.0
        self._sync_desktop_quiet()

    def _open_desktop_panel(self) -> None:
        if self._desktop_panel is not None and self._desktop_panel.winfo_exists():
            self._desktop_panel.deiconify()
            self._desktop_panel.lift()
            return
        try:
            self._desktop_panel = open_desktop_preferences(self.root)
        except (OSError, ValueError, sqlite3.Error):
            messagebox.showerror("办公活动与勿扰", "无法读取桌面活动配置。", parent=self.root)

    def _apply_profile(self, profile: UserProfile) -> None:
        super()._apply_profile(profile)
        self._start_runtime_services()

    def _augment_menu(self) -> tk.Menu:
        health_menu = tk.Menu(self.menu, tearoff=False)
        for key, flag in getattr(self, "_quiet_flags", {}).items():
            health_menu.add_checkbutton(
                label="手动会议模式" if key == "manual_meeting" else "手动勿扰",
                variable=flag, command=lambda name=key: self._toggle_quiet_flag(name),
            )
        health_menu.add_command(label="办公活动与勿扰…", command=self._open_desktop_panel)
        health_menu.add_separator()
        health_menu.add_command(
            label="实时健康指标…", command=self.open_health_dashboard
        )
        health_menu.add_command(
            label="打开数据采集面板…", command=self.open_data_collector_panel
        )
        health_menu.add_command(
            label="屏幕守护（启动或恢复监测）…", command=self.open_screen_guard
        )
        health_menu.add_command(
            label="暂停屏幕守护并恢复屏幕", command=self.pause_screen_guard
        )
        health_menu.add_command(
            label="打开用户画像…", command=self.open_profile_graph
        )
        health_menu.add_separator()
        health_menu.add_command(
            label="立即分析健康状态", command=self.request_health_snapshot
        )
        health_menu.add_command(
            label="检查传感器状态", command=self.request_sensor_status
        )
        health_menu.add_separator()
        health_menu.add_checkbutton(
            label="静音主动健康提醒",
            variable=self.agent_muted_var,
            command=self._toggle_agent_mute,
        )
        health_menu.add_command(label="关闭本次提醒", command=self.dismiss_screen_reminder)
        health_menu.add_command(label="今日电脑使用情况…", command=self.open_desktop_usage)
        self.menu.insert_cascade(2, label="HealthDesk 健康", menu=health_menu)
        return health_menu

    @staticmethod
    def _write_child_command(process: subprocess.Popen[bytes] | None, command: str) -> bool:
        if process is not None and process.poll() is None and process.stdin is not None:
            try:
                process.stdin.write((json.dumps({"command": command})+"\n").encode("utf-8"))
                process.stdin.flush()
                return True
            except (OSError, ValueError):
                pass
        return False

    def _send_screen_guard_command(self, command: str) -> bool:
        return self._write_child_command(getattr(self, "screen_guard_process", None), command)

    def _notify_risk(self, kind: str) -> bool:
        """Send only the trusted category, never readings or chat content, to Qt."""
        if kind not in RISK_KINDS:
            return False
        command = "notify:" + kind
        if self._send_screen_guard_command(command):
            return True
        if self._write_child_command(getattr(self, "_notification_process", None), command):
            return True
        # A separate one-shot process does not start monitoring or take over the camera.
        try:
            self._notification_process = subprocess.Popen(
                [sys.executable, str(PROJECT_ROOT / "scripts" / "run_screen_guard.py"), "--notify-only"],
                cwd=str(PROJECT_ROOT), stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL, close_fds=True,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0,
            )
        except OSError:
            return False
        return self._write_child_command(self._notification_process, command)

    def _clear_agent_alert(self) -> None:
        # The helper may already have forwarded the alert to an independent guard.
        if time.monotonic() < getattr(self, "_agent_alert_until", 0.0):
            self.dismiss_screen_reminder()
        else:
            # A cold Qt launch may start its own five-second timer slightly later.
            self._write_child_command(getattr(self, "_notification_process", None), "dismiss")

    def dismiss_screen_reminder(self) -> None:
        self._agent_alert_until = 0.0
        sent = self._write_child_command(getattr(self, "_notification_process", None), "dismiss")
        if not self._send_screen_guard_command("dismiss") and not sent:
            self._control_independent_guard("dismiss")

    def open_screen_guard(self, *, autostart: bool = False) -> None:
        if self._send_screen_guard_command("autostart" if autostart else "open"):
            return
        if getattr(self, "posture_worker", None) is not None:
            self._stop_posture(persist=False)
            self.posture_enabled_var.set(False)
        command = [sys.executable, str(PROJECT_ROOT / "scripts" / "run_screen_guard.py"), "--managed"]
        if autostart:
            command.append("--start")
        try:
            self.screen_guard_process = subprocess.Popen(command, cwd=str(PROJECT_ROOT),
                stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0,
                close_fds=True)
        except OSError as exc:
            self.show_bubble(f"屏幕守护启动失败：{exc}", 6000)
            return
        if not autostart:
            self.show_bubble("正在打开屏幕守护。已有有效校准时会恢复监测，首次使用请先校准。", 6500)

    def pause_screen_guard(self) -> None:
        self._agent_alert_until = 0.0
        self._write_child_command(getattr(self, "_notification_process", None), "dismiss")
        if not self._send_screen_guard_command("pause"):
            self._control_independent_guard("pause")

    def _control_independent_guard(self, command: str) -> None:
        try:
            subprocess.Popen([sys.executable, str(PROJECT_ROOT / "scripts" / "run_screen_guard.py"), "--command", command],
                cwd=str(PROJECT_ROOT), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0,
                close_fds=True)
        except OSError:
            if command == "pause":
                self.show_bubble("请从屏幕守护窗口或系统托盘暂停监测。", 4500)

    def open_profile_graph(self) -> None:
        process = getattr(self, "profile_graph_process", None)
        title = f"{self.pet_name} · 用户画像"
        if process is not None and process.poll() is None:
            if os.name == "nt":
                handle = ctypes.windll.user32.FindWindowW(None, title)
                if handle:
                    ctypes.windll.user32.ShowWindow(handle, 9)
                    ctypes.windll.user32.SetForegroundWindow(handle)
            return
        creation_flags = (
            getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
        )
        try:
            self.profile_graph_process = subprocess.Popen(
                [
                    sys.executable,
                    "-m",
                    "healthdesk_agent.profile_graph_ui",
                    "--api-url",
                    self.agent_client.base_url,
                    "--user-id",
                    "desktop-pet-chat",
                    "--pet-name",
                    self.pet_name,
                ],
                cwd=str(PROJECT_ROOT),
                creationflags=creation_flags,
                close_fds=True,
            )
        except OSError as exc:
            self.play_state("failed", 5)
            self.show_bubble(f"用户画像窗口启动失败：{exc}", 5200)

    def open_desktop_usage(self) -> None:
        """Reuse our own window, even while Qt is still starting up."""
        previous = getattr(self, "desktop_usage_process", None)
        if previous is not None:
            # A Windows venv can return a launcher's PID. The private pipe
            # reaches the actual UI and cannot activate an unrelated window.
            if self._write_child_command(previous, "show"):
                return
            if previous.poll() is None:
                self.show_bubble("无法唤起今日电脑使用情况，请稍后重试。", 4000)
                return
            self._close_desktop_usage()
        try:
            process = subprocess.Popen(
                [sys.executable, "-m", "healthdesk_agent.desktop_usage_ui"],
                cwd=str(PROJECT_ROOT),
                env=dict(os.environ, HDA_USAGE_MANAGED="1"),
                stdin=subprocess.PIPE,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0,
                close_fds=True,
            )
        except OSError as exc:
            self.play_state("failed", 5)
            self.show_bubble(f"今日电脑使用情况窗口启动失败：{exc}", 5200)
            return
        self.desktop_usage_process = process
        self.root.after(1500, lambda: self._check_desktop_usage(process))

    def _check_desktop_usage(self, process: subprocess.Popen[bytes]) -> None:
        if self.desktop_usage_process is not process:
            return
        code = process.poll()
        if code is None:
            self.root.after(1500, lambda: self._check_desktop_usage(process))
            return
        self._close_desktop_usage()
        if code:
            self.play_state("failed", 5)
            self.show_bubble("今日电脑使用情况窗口异常退出，请重新打开。", 5200)

    def _close_desktop_usage(self) -> None:
        process = getattr(self, "desktop_usage_process", None)
        self.desktop_usage_process = None
        if process is not None and process.stdin is not None:
            self._write_child_command(process, "quit")
            try:
                process.stdin.close()
            except (OSError, ValueError):
                pass

    def open_data_collector_panel(self) -> None:
        """Launch Collector without blocking the Tk event loop.

        The Collector owns its single-instance activation channel. Starting the
        launcher again therefore either opens a new Collector or raises the
        existing window instead of creating a second BLE connection process.
        """

        launcher = PROJECT_ROOT / "scripts" / "run_local_collector.py"
        if not launcher.is_file():
            self.play_state("failed", 4)
            self.show_bubble(
                "没有找到数据采集模块启动入口，请确认项目文件完整。",
                5200,
            )
            return

        self.play_state("waiting", 10)
        self.show_bubble("正在打开数据采集面板…", 1200)
        creation_flags = (
            getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
        )
        try:
            process = subprocess.Popen(
                [sys.executable, str(launcher)],
                cwd=str(PROJECT_ROOT),
                creationflags=creation_flags,
                close_fds=True,
            )
        except OSError as exc:
            self.play_state("failed", 5)
            self.show_bubble(
                f"数据采集面板启动失败：{exc}。可在项目目录运行 scripts\\run_local_collector.bat 重试。",
                7200,
            )
            return

        self.collector_process = process
        self.root.after(
            1500,
            lambda launched=process: self._finish_data_collector_launch(launched),
        )

    def _finish_data_collector_launch(
        self, process: subprocess.Popen[bytes]
    ) -> None:
        return_code = process.poll()
        if return_code is None:
            self.play_state("waving", 3)
            self.show_bubble("数据采集面板已打开，可以开始连接 BLE 设备啦。", 4200)
            return
        if return_code == 0:
            self.play_state("waving", 3)
            self.show_bubble("已切换到正在运行的数据采集面板。", 3800)
            return
        self.play_state("failed", 5)
        self.show_bubble(
            "数据采集面板没有成功启动。请运行 scripts\\run_local_collector.bat 查看详细错误。",
            6800,
        )

    def _start_agent_listener(self) -> None:
        self.agent_stop_event.clear()
        threading.Thread(
            target=self.agent_client.listen,
            args=(self.agent_stop_event, self._receive_agent_event),
            name="healthdesk-pet-sse",
            daemon=True,
        ).start()

    def _restart_agent_listener(self) -> None:
        self.agent_stop_event.set()
        self.agent_stop_event = threading.Event()
        self._start_agent_listener()

    def _apply_reminder_policy_response(
        self,
        value: Any,
        error: Exception | None,
    ) -> None:
        if error is not None or not isinstance(value, dict):
            return
        updated = dict(self.config)
        updated["reminder_enabled"] = bool(value.get("enabled", True))
        updated["reminder_interval_minutes"] = max(
            1, int(value.get("interval_minutes", 45))
        )
        updated["reminder_grace_seconds"] = max(
            1, int(value.get("grace_seconds", 60))
        )
        updated["mute_proactive"] = bool(value.get("mute_proactive", False))
        save_config(updated)
        self.config = updated
        self._set_agent_muted(updated["mute_proactive"])
        self._schedule_next_reminder()

    def _sync_reminder_policy(self) -> None:
        def work() -> None:
            try:
                policy = self.agent_client.get_reminder_policy()
                if policy.get("source") == "default":
                    policy.update(
                        {
                            "enabled": bool(self.config.get("reminder_enabled", True)),
                            "interval_minutes": max(
                                1, int(self.config.get("reminder_interval_minutes", 45))
                            ),
                            "grace_seconds": max(
                                1, int(self.config.get("reminder_grace_seconds", 60))
                            ),
                            "mute_proactive": bool(
                                self.config.get("mute_proactive", False)
                            ),
                        }
                    )
                    policy = self.agent_client.put_reminder_policy(policy)
                self.agent_ui_callbacks.put(
                    (self._apply_reminder_policy_response, policy, None)
                )
            except Exception as exc:
                self.agent_ui_callbacks.put(
                    (self._apply_reminder_policy_response, None, exc)
                )

        threading.Thread(
            target=work,
            name="reminder-policy-sync",
            daemon=True,
        ).start()

    def _set_agent_muted(self, muted: bool) -> None:
        self.agent_muted = muted
        if hasattr(self, "agent_muted_var"):
            self.agent_muted_var.set(muted)
        if muted:
            self._clear_agent_alert()

    def _toggle_agent_mute(self) -> None:
        self._set_agent_muted(bool(self.agent_muted_var.get()))
        self.config["mute_proactive"] = self.agent_muted
        save_config(self.config)
        message = (
            "主动健康提醒已静音；手动分析仍会显示结果。"
            if self.agent_muted
            else "主动健康提醒已恢复。"
        )
        self.show_bubble(message, 4200)

    def _receive_agent_event(self, event_type: str, data: dict[str, Any]) -> None:
        if event_type == "pet_action" and not self.agent_muted:
            self.agent_actions.put((PetAction.from_dict(data), False))
        elif event_type == "reminder_policy":
            self.agent_ui_callbacks.put(
                (self._apply_reminder_policy_response, data, None)
            )

    def _request_healthdesk(
        self,
        task: str,
        callback: Callable[[dict[str, Any], Exception | None], None] | None = None,
        *,
        show_action: bool = True,
        user_id: str = "desktop-pet",
        knowledge_response_mode: str = "llm_refine",
        thread_id: str = "default",
    ) -> None:
        self.play_state("waiting", 20)

        def work() -> None:
            try:
                response = self.agent_client.run_agent(
                    task,
                    user_id=user_id,
                    knowledge_response_mode=knowledge_response_mode,
                    thread_id=thread_id,
                )
                output = response["output"]
                if show_action:
                    self.agent_actions.put(
                        (PetAction.from_dict(output["pet_action"]), True)
                    )
                if callback is not None:
                    self.agent_ui_callbacks.put((callback, response, None))
            except (OSError, KeyError, ValueError, urllib.error.URLError) as exc:
                if show_action:
                    self.agent_actions.put(
                        (
                            PetAction(
                                "concerned",
                                "alert",
                                f"HealthDesk Agent 暂时没连上：{exc}",
                                3,
                                True,
                                "api_offline",
                            ),
                            True,
                        )
                    )
                if callback is not None:
                    self.agent_ui_callbacks.put((callback, None, exc))

        threading.Thread(target=work, name="healthdesk-pet-agent", daemon=True).start()

    def _poll_agent_events(self) -> None:
        if self._exiting:
            return
        try:
            if getattr(self, "_runtime_services_started", False):
                self._sync_desktop_quiet()
            try:
                self._poll_posture_events()
            except Exception:
                _LOG.exception("Posture UI event polling failed")

            while True:
                try:
                    callback, value, error = self.agent_ui_callbacks.get_nowait()
                except queue.Empty:
                    break
                try:
                    callback(value, error)
                except Exception:
                    _LOG.exception("Agent UI callback failed")

            candidates: list[tuple[PetAction, bool]] = []
            try:
                while True:
                    candidates.append(self.agent_actions.get_nowait())
            except queue.Empty:
                pass
            # Check at presentation time too: a meeting may have started
            # while an Agent response was being generated or queued.
            if candidates and not desktop_blocked():
                action, force = max(candidates, key=lambda item: item[0].priority)
                # Manual calls and messages can have identical text to a real alert.
                # Only the additional metadata on the final proactive event authorizes it.
                risk = not force and action.reminder_kind in RISK_KINDS and bool(action.candidate_id)
                signature = json.dumps(
                    {
                        "message": action.message,
                        "reason": action.reason,
                        "animation": action.animation,
                        "reminder_kind": action.reminder_kind if risk else "",
                    },
                    ensure_ascii=False,
                    sort_keys=True,
                )
                now = time.monotonic()
                duplicate = (
                    signature == self._last_agent_action_signature
                    and now - self._last_agent_action_at < 2.5
                ) or (risk and action.candidate_id == getattr(self, "_last_risk_candidate_id", ""))
                if not duplicate and (force or not self.agent_muted):
                    self._last_agent_action_signature = signature
                    self._last_agent_action_at = now
                    duration = POPUP_SECONDS if risk else max(5.0, min(14.0, 5.0 + action.priority * 1.5))
                    self.play_state(action.frame_state(), duration)
                    if risk:
                        self._last_risk_candidate_id = action.candidate_id
                        if self._notify_risk(action.reminder_kind):
                            self._agent_alert_until = time.monotonic() + TINT_SECONDS
                        else:
                            self.show_bubble(
                                f"{RISK_KINDS[action.reminder_kind]} · {action.message}",
                                POPUP_SECONDS * 1000,
                            )
                    elif action.message:
                        self.show_bubble(action.message, int(duration * 1000))
        except Exception:
            _LOG.exception("Agent UI event polling failed")
        finally:
            if not self._exiting:
                try:
                    self.root.after(100, self._poll_agent_events)
                except tk.TclError:
                    pass

    def request_health_snapshot(self) -> None:
        self._request_healthdesk(
            "请结合最新 Polar 心率/PPG、温湿度和坐姿评分进行一次办公健康分析。",
            show_action=True,
            user_id="desktop-pet-manual-health",
        )

    def request_sensor_status(self) -> None:
        self._request_healthdesk(
            "请检查当前所有传感器的连接、数据新鲜度与质量。",
            show_action=True,
            user_id="desktop-pet-sensor-check",
        )

    def open_health_dashboard(self) -> None:
        if self.health_panel is not None and self.health_panel.winfo_exists():
            self.health_panel.deiconify()
            self.health_panel.lift()
            self._request_health_dashboard_refresh()
            return

        window = self.theme.make(tk.Toplevel, self.root, "window")
        self.health_panel = window
        window.title(f"{self.pet_name} · 实时健康指标")
        window.geometry("680x530")
        window.minsize(620, 500)
        window.attributes("-topmost", True)

        header = self.theme.make(tk.Frame, window, "header", padx=20, pady=16)
        header.pack(fill="x")
        title_group = self.theme.make(tk.Frame, header, "header")
        title_group.pack(side="left", fill="x", expand=True)
        self.theme.make(
            tk.Label, title_group, "title",
            text="实时健康指标",
            font=("Microsoft YaHei UI", 16, "bold"),
        ).pack(anchor="w")
        self.theme.make(
            tk.Label, title_group, "subtitle",
            text="直接读取本地 Agent 特征 · 2 秒自动刷新",
            font=("Microsoft YaHei UI", 9),
        ).pack(anchor="w", pady=(3, 0))
        self.health_refresh_button = self.theme.make(
            tk.Button, header, "refresh",
            text="立即刷新",
            command=self._request_health_dashboard_refresh,
            relief="flat",
            cursor="hand2",
            padx=16,
            pady=9,
            font=("Microsoft YaHei UI", 9, "bold"),
        )
        self.health_refresh_button.pack(side="right")

        body = self.theme.make(tk.Frame, window, "window", padx=18, pady=14)
        body.pack(fill="both", expand=True)
        self.health_status_var = tk.StringVar(value="正在读取 HealthDesk Agent…")
        self.theme.make(
            tk.Label, body, "status",
            textvariable=self.health_status_var,
            anchor="w",
            font=("Microsoft YaHei UI", 9),
        ).pack(fill="x", pady=(0, 10))

        metrics = self.theme.make(tk.Frame, body, "window")
        metrics.pack(fill="both", expand=True)
        metrics.columnconfigure(0, weight=1, uniform="metric")
        metrics.columnconfigure(1, weight=1, uniform="metric")
        metrics.rowconfigure(0, weight=1)
        metrics.rowconfigure(1, weight=1)

        def metric_card(row: int, column: int, title: str, key: str, detail_key: str) -> None:
            card = self.theme.make(
                tk.Frame, metrics, "card",
                padx=16,
                pady=13,
                highlightthickness=1,
            )
            card.grid(
                row=row,
                column=column,
                sticky="nsew",
                padx=(0, 6) if column == 0 else (6, 0),
                pady=(0, 6) if row == 0 else (6, 0),
            )
            self.theme.make(
                tk.Label, card, "caption",
                text=title,
                font=("Microsoft YaHei UI", 9),
            ).pack(anchor="w")
            value_var = tk.StringVar(value="—")
            detail_var = tk.StringVar(value="等待数据")
            self.health_metric_vars[key] = value_var
            self.health_metric_vars[detail_key] = detail_var
            self.theme.make(
                tk.Label, card, "metric",
                textvariable=value_var,
                font=("Microsoft YaHei UI", 26, "bold"),
            ).pack(anchor="w", pady=(5, 2))
            self.theme.make(
                tk.Label, card, "caption",
                textvariable=detail_var,
                justify="left",
                wraplength=270,
                font=("Microsoft YaHei UI", 9),
            ).pack(anchor="w")

        metric_card(0, 0, "当前心率", "heart_rate", "heart_detail")
        metric_card(0, 1, "心率趋势", "averages", "averages_detail")
        metric_card(1, 0, "坐姿评分", "posture", "posture_detail")
        metric_card(1, 1, "办公环境", "environment", "environment_detail")

        strip = self.theme.make(tk.Frame, body, "strip", padx=12, pady=10)
        strip.pack(fill="x", pady=(12, 0))
        self.health_metric_vars["ppg_status"] = tk.StringVar(value="Polar 状态待同步")
        self.health_metric_vars["updated_at"] = tk.StringVar(value="北京时间 --:--:--")
        self.theme.make(
            tk.Label, strip, "strip_title",
            textvariable=self.health_metric_vars["ppg_status"],
            font=("Microsoft YaHei UI", 9, "bold"),
        ).pack(side="left")
        self.theme.make(
            tk.Label, strip, "strip_detail",
            textvariable=self.health_metric_vars["updated_at"],
            font=("Microsoft YaHei UI", 9),
        ).pack(side="right")
        self.theme.make(
            tk.Label, body, "muted",
            text="指标来自确定性解析与本地聚合，仅用于办公健康趋势参考，不用于医疗诊断。",
            anchor="w",
            font=("Microsoft YaHei UI", 9),
        ).pack(fill="x", pady=(10, 0))

        def close_panel() -> None:
            if self._health_refresh_after_id is not None:
                try:
                    self.root.after_cancel(self._health_refresh_after_id)
                except tk.TclError:
                    pass
            self._health_refresh_after_id = None
            self._health_refresh_inflight = False
            self.health_metric_vars = {}
            self.health_status_var = None
            self.health_refresh_button = None
            self.health_panel = None
            window.destroy()

        window.protocol("WM_DELETE_WINDOW", close_panel)
        self._request_health_dashboard_refresh()

    def _request_health_dashboard_refresh(self) -> None:
        if self.health_panel is None or not self.health_panel.winfo_exists():
            return
        if self._health_refresh_inflight:
            return
        if self._health_refresh_after_id is not None:
            try:
                self.root.after_cancel(self._health_refresh_after_id)
            except tk.TclError:
                pass
            self._health_refresh_after_id = None
        self._health_refresh_inflight = True
        if self.health_status_var is not None:
            self.health_status_var.set("正在同步本地 Agent 特征…")
        if self.health_refresh_button is not None:
            self.health_refresh_button.configure(
                state="disabled", text="同步中…", cursor="arrow"
            )

        def work() -> None:
            try:
                value = self.agent_client.current_state()
                self.agent_ui_callbacks.put((self._apply_health_dashboard, value, None))
            except Exception as exc:
                self.agent_ui_callbacks.put((self._apply_health_dashboard, None, exc))

        threading.Thread(target=work, name="health-dashboard-refresh", daemon=True).start()

    def _apply_health_dashboard(self, value: Any, error: Exception | None) -> None:
        self._health_refresh_inflight = False
        if self.health_panel is None or not self.health_panel.winfo_exists():
            return
        if self.health_refresh_button is not None:
            self.health_refresh_button.configure(
                state="normal", text="立即刷新", cursor="hand2"
            )
        if error is not None or not isinstance(value, dict):
            if self.health_status_var is not None:
                self.health_status_var.set(f"Agent 暂时不可用：{error} · 2 秒后重试")
        else:
            view = build_health_dashboard_view(value)
            for key, text in view.items():
                variable = self.health_metric_vars.get(key)
                if variable is not None:
                    variable.set(text)
            if self.health_status_var is not None:
                self.health_status_var.set("Agent 在线 · 数值未经过大模型改写")
        self._health_refresh_after_id = self.root.after(
            2000, self._request_health_dashboard_refresh
        )

    def _toggle_posture(self) -> None:
        if self.posture_enabled_var.get():
            self._start_posture()
        else:
            self._stop_posture(persist=True)
            self.show_bubble("本地坐姿评估已关闭，摄像头已释放。", 3800)

    def _start_posture(self) -> None:
        if self._exiting:
            return
        guard = getattr(self, "screen_guard_process", None)
        if guard is not None and guard.poll() is None:
            self.posture_enabled_var.set(False)
            self.show_bubble("请先退出屏幕守护，再开启独立坐姿预览，避免两个功能争用摄像头。", 5500)
            return
        if self.posture_worker is not None and self.posture_worker.running:
            return
        try:
            config = PostureMonitorConfig.from_mapping(self.config)
        except (TypeError, ValueError) as exc:
            self.posture_enabled_var.set(False)
            self.show_bubble(f"坐姿设置无效：{exc}", 5200)
            return
        self.config["posture_enabled"] = True
        self.posture_last_error = None
        save_config(self.config)
        worker = CameraPostureWorker(config, self.posture_event_queue)
        self.posture_worker = worker
        if self.posture_panel is not None and self.posture_panel.winfo_exists():
            worker.set_preview_enabled(True)
        worker.start()

    def _stop_posture(self, *, persist: bool = False) -> None:
        worker = self.posture_worker
        self.posture_worker = None
        if worker is not None:
            worker.stop()
        if persist:
            self.config["posture_enabled"] = False
            save_config(self.config)
            self.posture_enabled_var.set(False)

    def _recalibrate_posture(self) -> None:
        worker = self.posture_worker
        if worker is None or not worker.running:
            self.posture_enabled_var.set(True)
            self.config.pop("posture_baseline", None)
            save_config(self.config)
            self._start_posture()
            return
        worker.request_recalibration()
        reference = float(self.config.get("screen_distance_reference_cm", 60.0))
        self.show_bubble(
            f"请正对屏幕自然正坐，并保持约 {reference:g} cm。"
            f"{self.pet_name}会同时校准坐姿和双眼虹膜距离。",
            6500,
        )

    def _push_posture_snapshot(self, snapshot: PostureSnapshot) -> None:
        payload = snapshot.to_payload()
        quality = str(payload["signal_quality"])
        feature = {
            "schema_version": "1.0",
            "sensor_id": f"camera-{snapshot.camera_index}",
            "sensor_kind": "posture",
            "observed_at": snapshot.observed_at,
            "quality": quality,
            "confidence": snapshot.confidence,
            "payload": payload,
        }

        def work() -> None:
            try:
                self.agent_client.push_feature(feature)
            except (OSError, ValueError, urllib.error.URLError) as exc:
                now = time.monotonic()
                if now - self._posture_push_error_at > 30:
                    self._posture_push_error_at = now
                    self.posture_event_queue.put(("push_error", str(exc)))

        threading.Thread(target=work, name="posture-feature-push", daemon=True).start()

    def _poll_posture_events(self) -> None:
        try:
            while True:
                kind, payload = self.posture_event_queue.get_nowait()
                if kind == "started":
                    if self.posture_status_var is not None:
                        self.posture_status_var.set(str(payload))
                elif kind == "camera_status":
                    if self.posture_status_var is not None:
                        self.posture_status_var.set(str(payload))
                    if self.posture_preview_label is not None and (
                        "无效" in str(payload) or "切换" in str(payload)
                    ):
                        self.posture_preview_image = None
                        self.posture_preview_label.configure(
                            image="", text="正在重新连接可用的 RGB 摄像头…"
                        )
                elif kind == "calibrating":
                    if self.posture_status_var is not None:
                        self.posture_status_var.set(str(payload))
                elif kind == "calibrated" and isinstance(payload, CalibrationData):
                    self.config["posture_baseline"] = payload.to_mapping()
                    save_config(self.config)
                    if payload.screen_distance is not None:
                        message = (
                            "正坐姿和离屏距离基线已记录。之后只上传评分、距离与质量，"
                            "不上传画面。"
                        )
                    else:
                        message = (
                            "正坐姿基线已记录，但双眼虹膜样本不足，离屏距离暂不输出。"
                            "请正对屏幕后重新校准。"
                        )
                    self.show_bubble(message, 6500)
                elif kind == "snapshot" and isinstance(payload, PostureSnapshot):
                    self.posture_snapshot = payload
                    now = time.monotonic()
                    if payload.alert_triggered or now - self._last_posture_push_at >= 2.5:
                        self._last_posture_push_at = now
                        self._push_posture_snapshot(payload)
                    self._refresh_posture_panel()
                elif kind == "error":
                    self.posture_last_error = str(payload)
                    self.posture_enabled_var.set(False)
                    self.config["posture_enabled"] = False
                    save_config(self.config)
                    if self.posture_status_var is not None:
                        self.posture_status_var.set(f"坐姿评估停止：{payload}")
                    if self.posture_preview_label is not None:
                        self.posture_preview_image = None
                        self.posture_preview_label.configure(
                            image="", text="没有取得有效摄像头画面，请查看上方错误信息。"
                        )
                    self.show_bubble(f"坐姿评估暂时不可用：{payload}", 6500)
                elif kind == "push_error" and self.posture_status_var is not None:
                    self.posture_status_var.set(f"坐姿评分暂未推送到 Agent：{payload}")
                elif kind == "stopped" and self.posture_status_var is not None:
                    if self.posture_last_error:
                        self.posture_status_var.set(
                            f"坐姿评估停止：{self.posture_last_error}"
                        )
                    else:
                        self.posture_status_var.set("坐姿评估已停止。")
        except queue.Empty:
            pass

    def open_posture_panel(self) -> None:
        if self.posture_panel is not None and self.posture_panel.winfo_exists():
            self.posture_panel.deiconify()
            self.posture_panel.lift()
            return
        window = self.theme.make(tk.Toplevel, self.root, "window")
        self.posture_panel = window
        window.title(f"{self.pet_name} · 本地坐姿评估")
        window.geometry("720x680")
        window.minsize(620, 590)
        window.attributes("-topmost", True)

        body = ttk.Frame(window, padding=16)
        body.pack(fill="both", expand=True)
        header = ttk.Frame(body)
        header.pack(fill="x", pady=(0, 10))
        ttk.Label(
            header,
            text="PositionDetect 坐姿评估",
            font=("Microsoft YaHei UI", 13, "bold"),
        ).pack(side="left")
        ttk.Button(
            header,
            text="启动",
            style="Primary.TButton",
            command=lambda: (self.posture_enabled_var.set(True), self._start_posture()),
        ).pack(side="right", padx=(8, 0))
        ttk.Button(header, text="停止", command=lambda: self._stop_posture(persist=True)).pack(side="right")
        ttk.Button(header, text="重新校准", command=self._recalibrate_posture).pack(side="right", padx=(0, 8))

        self.posture_status_var = tk.StringVar(
            value="启动后请自然正坐，程序会先记录个人基线。"
        )
        ttk.Label(
            body,
            textvariable=self.posture_status_var,
            style="Status.TLabel",
            wraplength=660,
        ).pack(fill="x", pady=(0, 10))
        summary = self.theme.make(tk.Frame, body, "window")
        summary.pack(fill="x", pady=(0, 10))
        summary.columnconfigure(0, weight=1, uniform="posture-summary")
        summary.columnconfigure(1, weight=1, uniform="posture-summary")
        summary.columnconfigure(2, weight=1, uniform="posture-summary")
        summary.columnconfigure(3, weight=1, uniform="posture-summary")
        self.posture_score_var = tk.StringVar(value="— 分")
        self.posture_stage_var = tk.StringVar(value="等待启动")
        self.posture_quality_var = tk.StringVar(value="关键点 —")
        self.posture_distance_var = tk.StringVar(value="— cm")

        for column, (title, variable) in enumerate(
            (
                ("当前评分", self.posture_score_var),
                ("评估阶段", self.posture_stage_var),
                ("识别质量", self.posture_quality_var),
                ("离屏距离", self.posture_distance_var),
            )
        ):
            card = self.theme.make(
                tk.Frame, summary, "card",
                padx=12,
                pady=9,
                highlightthickness=1,
            )
            card.grid(
                row=0,
                column=column,
                sticky="ew",
                padx=(0, 4) if column == 0 else ((4, 0) if column == 3 else (4, 4)),
            )
            self.theme.make(
                tk.Label, card, "caption",
                text=title,
                font=("Microsoft YaHei UI", 8),
            ).pack(anchor="w")
            self.theme.make(
                tk.Label, card, "metric",
                textvariable=variable,
                font=("Microsoft YaHei UI", 13, "bold"),
            ).pack(anchor="w", pady=(3, 0))
        self.posture_preview_label = self.theme.make(
            tk.Label, body, "preview",
            text="本地预览（画面不保存、不上传）",
            font=("Microsoft YaHei UI", 11),
        )
        self.posture_preview_label.pack(fill="both", expand=True)
        ttk.Label(
            body,
            text=(
                "同一摄像头帧完成上半身评分与双眼虹膜测距；距离经过头部姿态、"
                "双眼一致性和时间窗口门控。画面只在本机内存预览，不保存、不上传。"
            ),
            wraplength=660,
            style="Muted.TLabel",
        ).pack(fill="x", pady=(10, 0))

        def close_panel() -> None:
            if self.posture_worker is not None:
                self.posture_worker.set_preview_enabled(False)
            self.posture_preview_label = None
            self.posture_preview_image = None
            self.posture_status_var = None
            self.posture_score_var = None
            self.posture_stage_var = None
            self.posture_quality_var = None
            self.posture_distance_var = None
            self.posture_panel = None
            window.destroy()

        window.protocol("WM_DELETE_WINDOW", close_panel)
        if self.posture_worker is not None:
            self.posture_worker.set_preview_enabled(True)
        self._refresh_posture_panel()

    def _refresh_posture_panel(self) -> None:
        if self.posture_panel is None or not self.posture_panel.winfo_exists():
            return
        snapshot = self.posture_snapshot
        if self.posture_status_var is not None and snapshot is not None:
            if snapshot.posture_state == "calibrating":
                if snapshot.calibration_sample_count > 0:
                    text = (
                        "校准中：请保持自然正坐，稳定样本 "
                        f"{snapshot.calibration_sample_count}/{snapshot.calibration_sample_target}。"
                    )
                else:
                    text = snapshot.quality_hint or (
                        "请自然正坐并让眼睛、鼻子和双肩进入画面，无需拍到髋部。"
                    )
            elif snapshot.posture_state == "no_pose":
                text = snapshot.quality_hint or (
                    "未获得稳定关键点：请调整摄像头，使上半身完整入镜。"
                )
            else:
                angles = snapshot.angles
                angle_text = (
                    f"颈倾 {angles.neck_inclination:.1f}° · 头倾 {angles.head_tilt:.1f}° · "
                    f"肩倾 {angles.shoulder_tilt:.1f}° · 头距比 {angles.head_scale_ratio:.2f}"
                    if angles is not None
                    else "等待角度"
                )
                text = f"坐姿 {snapshot.score if snapshot.score is not None else '--'} 分 · {angle_text}"
                if snapshot.screen_distance is not None:
                    text += f" · 离屏 {snapshot.screen_distance.distance_cm:.1f} cm"
            worker = self.posture_worker
            if worker is not None and worker.camera_description:
                text = f"{text}\n图像源：{worker.camera_description}"
            self.posture_status_var.set(text)
        if snapshot is not None:
            if self.posture_score_var is not None:
                self.posture_score_var.set(
                    f"{snapshot.score} 分" if snapshot.score is not None else "— 分"
                )
            if self.posture_stage_var is not None:
                if snapshot.posture_state == "calibrating":
                    stage = (
                        f"校准 {snapshot.calibration_sample_count}/"
                        f"{snapshot.calibration_sample_target or '?'}"
                    )
                else:
                    stage = {
                        "good": "坐姿良好",
                        "attention": "需要关注",
                        "bad": "提醒状态",
                        "no_pose": "关键点不稳",
                    }.get(snapshot.posture_state, "等待评估")
                self.posture_stage_var.set(stage)
            if self.posture_quality_var is not None:
                self.posture_quality_var.set(f"关键点 {snapshot.confidence * 100:.0f}%")
            if self.posture_distance_var is not None:
                if snapshot.screen_distance is not None:
                    suffix = " · 过近" if snapshot.screen_distance.too_close else ""
                    self.posture_distance_var.set(
                        f"{snapshot.screen_distance.distance_cm:.1f} cm{suffix}"
                    )
                elif snapshot.screen_distance_calibrated:
                    self.posture_distance_var.set("稳定中…")
                else:
                    self.posture_distance_var.set("待校准")
        worker = self.posture_worker
        if worker is None or self.posture_preview_label is None:
            return
        png = worker.latest_preview_png()
        if not png:
            return
        try:
            photo = tk.PhotoImage(data=base64.b64encode(png))
        except tk.TclError:
            return
        self.posture_preview_image = photo
        self.posture_preview_label.configure(image=photo, text="")

    def open_chat(self) -> None:
        if self.chat_window and self.chat_window.winfo_exists():
            self.chat_window.deiconify()
            self.chat_window.lift()
            return
        window = self.theme.make(tk.Toplevel, self.root, "window")
        self.chat_window = window
        window.title(f"和{self.pet_name}聊健康与工作")
        window.geometry("520x600")
        window.minsize(440, 480)
        window.attributes("-topmost", True)
        window.grid_columnconfigure(0, weight=1)
        window.grid_rowconfigure(2, weight=1)

        header = self.theme.make(tk.Frame, window, "header", padx=14, pady=10)
        header.grid(row=0, column=0, sticky="ew")
        self.chat_heading = self.theme.make(
            tk.Label, header, "title",
            text=f"{self.pet_name} · HealthDesk",
            font=("Microsoft YaHei UI", 13, "bold"),
        )
        self.chat_heading.pack(side="left")
        provider = str(self.config.get("chat_provider", "healthdesk_agent"))
        self.theme.make(
            tk.Label, header, "subtitle",
            text="Agent · LLM+RAG" if provider == "healthdesk_agent" else "兼容模型",
            font=("Microsoft YaHei UI", 9),
        ).pack(side="right")

        quick = self.theme.make(tk.Frame, window, "window", padx=10, pady=8)
        quick.grid(row=1, column=0, sticky="ew")

        mode_group = self.theme.make(tk.Frame, quick, "window")
        mode_group.pack(side="right")
        self.theme.make(
            tk.Label, mode_group, "muted",
            text="回答模式",
            font=("Microsoft YaHei UI", 9),
        ).pack(side="left", padx=(0, 5))
        self.knowledge_mode_var = tk.StringVar(
            value=knowledge_response_mode_label(
                str(self.config.get("knowledge_response_mode", "llm_refine"))
            )
        )
        mode_selector = ttk.Combobox(
            mode_group,
            textvariable=self.knowledge_mode_var,
            values=tuple(KNOWLEDGE_RESPONSE_MODE_LABELS.values()),
            state="readonly",
            width=13,
            font=("Microsoft YaHei UI", 9),
        )
        mode_selector.pack(side="left")
        mode_selector.bind(
            "<<ComboboxSelected>>", self._knowledge_mode_selected
        )
        for label, task in (
            ("健康快照", "请分析我当前的办公健康状态。"),
            ("传感器", "请检查当前传感器状态。"),
            ("坐姿", "请分析我当前的坐姿评分。"),
        ):
            self.theme.make(
                tk.Button, quick, "secondary",
                text=label,
                command=lambda value=task: self._send_chat_text(value),
                relief="flat",
                cursor="hand2",
                padx=10,
                pady=4,
            ).pack(side="left", padx=(0, 7))
        self.theme.make(
            tk.Button, quick, "secondary",
            text="画像",
            command=self.open_profile_graph,
            relief="flat",
            cursor="hand2",
            padx=10,
            pady=4,
        ).pack(side="left", padx=(0, 7))

        self.chat_log = self.theme.make(
            tk.Text, window, "message",
            wrap="word",
            state="disabled",
            font=("Microsoft YaHei UI", 10),
            padx=14,
            pady=12,
            relief="flat",
        )
        self.chat_log.grid(row=2, column=0, sticky="nsew", padx=10, pady=(0, 7))
        for tag in ("user", "assistant", "error"):
            self.chat_log.tag_configure(tag, spacing1=9, spacing3=7)

        input_frame = self.theme.make(
            tk.Frame, window, "composer",
            padx=10,
            pady=10,
            highlightthickness=1,
        )
        input_frame.grid(row=3, column=0, sticky="ew", padx=10, pady=(0, 10))
        status_row = self.theme.make(tk.Frame, input_frame, "window")
        status_row.pack(fill="x", pady=(0, 6))
        self.theme.make(
            tk.Button, status_row, "secondary",
            text="现在关心我一下",
            command=lambda: self.study_reminder(manual=True),
            relief="flat",
            cursor="hand2",
            padx=10,
            pady=3,
        ).pack(side="right")
        self.chat_status_var = tk.StringVar(value="输入消息")
        self.theme.make(
            tk.Label, status_row, "muted",
            textvariable=self.chat_status_var,
            anchor="w",
            font=("Microsoft YaHei UI", 9, "bold"),
        ).pack(side="left", fill="x", expand=True)
        input_row = self.theme.make(tk.Frame, input_frame, "window")
        input_row.pack(fill="x")
        self.chat_entry = self.theme.make(
            tk.Entry, input_row, "entry",
            font=("Microsoft YaHei UI", 10),
            relief="solid",
            bd=1,
            highlightthickness=1,
        )
        self.chat_entry.pack(side="left", fill="x", expand=True, padx=(0, 8), ipady=7)

        def submit_chat(_event: tk.Event | None = None) -> str:
            self.send_chat()
            return "break"

        self.chat_entry.bind("<Return>", submit_chat)
        self.chat_send = self.theme.make(
            tk.Button, input_row, "primary",
            text="发送",
            command=self.send_chat,
            relief="flat",
            cursor="hand2",
            padx=18,
            pady=7,
        )
        self.chat_send.pack(side="right")
        self._append_chat(
            "assistant",
            "我在呀。可以问我实时心率、PPG 数据质量、传感器状态，"
            "也可以问温湿度、当前坐姿和日常健康知识。"
            "普通聊天直接使用 LLM；需要健康知识时，由 Agent 判断是否检索本地知识库。",
        )
        self.chat_entry.focus_set()

    def _knowledge_mode_selected(self, _event: tk.Event | None = None) -> None:
        if self.knowledge_mode_var is None:
            return
        mode = normalize_knowledge_response_mode(self.knowledge_mode_var.get())
        self.config["knowledge_response_mode"] = mode
        save_config(self.config)

    def _send_chat_text(self, text: str) -> None:
        if not self.chat_entry or not self.chat_entry.winfo_exists():
            return
        self.chat_entry.delete(0, "end")
        self.chat_entry.insert(0, text)
        self.send_chat()

    def send_chat(self) -> None:
        if not self.chat_entry or not self.chat_send:
            return
        text = self.chat_entry.get().strip()
        if not text:
            return
        self.chat_entry.delete(0, "end")
        self.chat_entry.configure(state="disabled")
        self.chat_send.configure(state="disabled")
        if self.chat_status_var is not None:
            self.chat_status_var.set(f"{self.pet_name}正在思考…")
        self._append_chat("user", text)
        self.messages.append({"role": "user", "content": text})
        self._trim_messages()

        provider = str(self.config.get("chat_provider", "healthdesk_agent"))
        if provider == "openai_compatible":
            self._send_external_chat()
            return

        task = text
        sender = self.pet_name
        knowledge_response_mode = normalize_knowledge_response_mode(
            self.knowledge_mode_var.get()
            if self.knowledge_mode_var is not None
            else str(self.config.get("knowledge_response_mode", "llm_refine"))
        )

        def completed(value: Any, error: Exception | None) -> None:
            try:
                if error is not None or not isinstance(value, dict):
                    self._append_chat("error", f"HealthDesk Agent 暂时不可用：{error}")
                    self.play_state("failed", 5)
                    self._enable_chat_input()
                    return
                output = value.get("output", {})
                answer = format_agent_chat_output(output)
                self._finish_chat_answer(answer, sender)
            except Exception:
                _LOG.exception("Chat response rendering failed")
                self._append_chat("error", "回复已返回，但界面显示失败，请重试。")
                self.play_state("failed", 5)
                self._enable_chat_input()

        self._request_healthdesk(
            task,
            completed,
            show_action=False,
            user_id="desktop-pet-chat",
            knowledge_response_mode=knowledge_response_mode,
            thread_id=str(self.config.get("conversation_thread_id", "desktop-pet-main")),
        )

    def _send_external_chat(self) -> None:
        self.play_state("waiting", 60)
        request_messages = [dict(message) for message in self.messages]
        completed = partial(self._external_chat_completed, sender=self.pet_name)

        def work() -> None:
            try:
                answer = self.client.chat(request_messages)
                self.agent_ui_callbacks.put((completed, answer, None))
            except Exception as exc:
                self.agent_ui_callbacks.put((completed, None, exc))

        threading.Thread(target=work, name="desktop-pet-chat", daemon=True).start()

    def _external_chat_completed(self, value: Any, error: Exception | None, *, sender: str) -> None:
        if error is not None:
            self._append_chat("error", str(error))
            self.play_state("failed", 5)
            self._enable_chat_input()
            return
        self._finish_chat_answer(str(value), sender)

    def _finish_chat_answer(self, answer: str, sender: str) -> None:
        try:
            self.messages.append({"role": "assistant", "content": answer})
            self._trim_messages()
            self._append_chat("assistant", answer, sender=sender)
            self.play_state("waving", 4)
        finally:
            self._enable_chat_input()

    def open_settings(self) -> None:
        window = self.theme.make(tk.Toplevel, self.root, "window")
        window.title(f"{self.pet_name} HealthDesk 设置")
        window.geometry("660x650")
        window.minsize(600, 580)
        window.attributes("-topmost", True)

        shell = ttk.Frame(window, padding=16)
        shell.pack(fill="both", expand=True)
        ttk.Label(
            shell,
            text="设置",
            font=("Microsoft YaHei UI", 15, "bold"),
        ).pack(anchor="w")
        ttk.Label(
            shell,
            text="按场景分组；本地健康知识库已接入，久坐/饮水传感器暂不在本版中。",
            style="Muted.TLabel",
        ).pack(anchor="w", pady=(2, 12))
        settings_status_var = tk.StringVar(value="正在读取 Agent 阈值…")
        ttk.Label(
            shell,
            textvariable=settings_status_var,
            style="Status.TLabel",
        ).pack(anchor="w", pady=(0, 8))
        notebook = ttk.Notebook(shell)
        notebook.pack(fill="both", expand=True)

        def tab(title: str) -> ttk.Frame:
            frame = ttk.Frame(notebook, padding=18)
            frame.columnconfigure(1, weight=1)
            notebook.add(frame, text=title)
            return frame

        base_tab = tab("基础")
        environment_tab = tab("环境阈值")
        posture_tab = tab("坐姿评估")
        model_tab = tab("模型（可选）")

        entries: dict[str, ttk.Entry] = {}

        def add_entry(
            parent: ttk.Frame,
            row: int,
            label: str,
            key: str,
            default: Any = "",
            helper: str = "",
        ) -> ttk.Entry:
            ttk.Label(parent, text=label).grid(row=row, column=0, sticky="nw", pady=8)
            field = ttk.Entry(parent)
            field.insert(0, str(self.config.get(key, default)))
            field.grid(row=row, column=1, sticky="ew", padx=(16, 0), pady=8)
            entries[key] = field
            if helper:
                ttk.Label(
                    parent,
                    text=helper,
                    style="Muted.TLabel",
                    wraplength=360,
                ).grid(row=row + 1, column=1, sticky="w", padx=(16, 0), pady=(0, 6))
            return field

        add_entry(base_tab, 0, "HealthDesk Agent 地址", "agent_api_url", "http://127.0.0.1:8000")
        add_entry(base_tab, 1, "活动提醒间隔（分钟）", "reminder_interval_minutes", 45)
        add_entry(base_tab, 2, "提醒确认宽限（秒）", "reminder_grace_seconds", 60)
        add_entry(base_tab, 3, "桌宠自动隐身延迟（秒）", "auto_hide_delay_seconds", 5)
        reminder_enabled_var = tk.BooleanVar(
            value=bool(self.config.get("reminder_enabled", True))
        )
        mute_var = tk.BooleanVar(value=bool(self.config.get("mute_proactive", False)))
        reduced_var = tk.BooleanVar(value=bool(self.config.get("reduced_motion", False)))
        auto_hide_var = tk.BooleanVar(value=bool(self.config.get("auto_hide_enabled", True)))
        ttk.Checkbutton(
            base_tab,
            text="启用工作状态定时活动提醒",
            variable=reminder_enabled_var,
        ).grid(
            row=4, column=0, columnspan=2, sticky="w", pady=(14, 5)
        )
        ttk.Checkbutton(base_tab, text="静音主动健康提醒", variable=mute_var).grid(
            row=5, column=0, columnspan=2, sticky="w", pady=5
        )
        ttk.Checkbutton(base_tab, text="减少桌宠动画", variable=reduced_var).grid(
            row=6, column=0, columnspan=2, sticky="w", pady=5
        )
        ttk.Checkbutton(
            base_tab,
            text="闲置后贴边隐身，鼠标移入唤醒",
            variable=auto_hide_var,
        ).grid(
            row=7, column=0, columnspan=2, sticky="w", pady=5
        )
        ttk.Label(
            base_tab,
            text=f"隐身后仅保留屏幕边缘的细条热区；提醒出现时会自动唤醒{self.pet_name}。",
            style="Muted.TLabel",
            wraplength=500,
        ).grid(row=8, column=0, columnspan=2, sticky="w", pady=(4, 0))

        environment_defaults = {
            "environment_temperature_low_c": 22.0,
            "environment_temperature_high_c": 26.0,
            "environment_humidity_low_percent": 40.0,
            "environment_humidity_high_percent": 60.0,
        }
        add_entry(environment_tab, 0, "舒适温度下限（°C）", "environment_temperature_low_c", 22.0)
        add_entry(environment_tab, 1, "舒适温度上限（°C）", "environment_temperature_high_c", 26.0)
        add_entry(environment_tab, 2, "舒适湿度下限（%RH）", "environment_humidity_low_percent", 40.0)
        add_entry(environment_tab, 3, "舒适湿度上限（%RH）", "environment_humidity_high_percent", 60.0)
        ttk.Label(
            environment_tab,
            text=f"超出舒适区时，{self.pet_name}只给出办公环境调整建议，不进行疾病判断。",
            style="Muted.TLabel",
            wraplength=500,
        ).grid(row=4, column=0, columnspan=2, sticky="w", pady=(18, 0))

        posture_fallback_var = tk.BooleanVar(
            value=bool(self.config.get("posture_camera_auto_fallback", True))
        )
        posture_backend_var = tk.StringVar(
            value=str(self.config.get("posture_camera_backend", "auto"))
        )
        add_entry(posture_tab, 0, "摄像头编号", "posture_camera_index", 0)
        ttk.Label(posture_tab, text="Windows 摄像头后端").grid(
            row=1, column=0, sticky="w", pady=8
        )
        ttk.Combobox(
            posture_tab,
            textvariable=posture_backend_var,
            values=("auto", "msmf", "dshow"),
            state="readonly",
        ).grid(row=1, column=1, sticky="ew", padx=(16, 0), pady=8)
        add_entry(posture_tab, 2, "主动提醒评分阈值", "posture_reminder_score", 80)
        add_entry(posture_tab, 3, "连续低分时长（秒）", "posture_reminder_duration_sec", 60)
        add_entry(
            posture_tab,
            4,
            "校准时实际离屏距离（cm）",
            "screen_distance_reference_cm",
            60,
        )
        add_entry(
            posture_tab,
            5,
            "离屏过近关注线（cm）",
            "screen_distance_attention_cm",
            50,
        )
        ttk.Checkbutton(
            posture_tab,
            text="黑帧时自动尝试备用摄像头",
            variable=posture_fallback_var,
        ).grid(row=6, column=0, columnspan=2, sticky="w", pady=(12, 4))
        ttk.Label(
            posture_tab,
            text=(
                "校准时请用尺子确认眼睛到屏幕平面的距离，并正对屏幕自然正坐。"
                "请在数据采集面板中启动或重新校准；程序只向 Agent 推送评分、"
                "距离、角度和质量，画面不落盘、不上传。"
            ),
            style="Muted.TLabel",
            wraplength=500,
        ).grid(row=7, column=0, columnspan=2, sticky="w", pady=(12, 0))

        provider_var = tk.StringVar(value=str(self.config.get("chat_provider", "healthdesk_agent")))
        ttk.Label(model_tab, text="对话服务").grid(row=0, column=0, sticky="w", pady=8)
        ttk.Combobox(
            model_tab,
            textvariable=provider_var,
            values=("healthdesk_agent", "openai_compatible"),
            state="readonly",
        ).grid(row=0, column=1, sticky="ew", padx=(16, 0), pady=8)
        add_entry(model_tab, 1, "OpenAI 兼容接口", "base_url")
        add_entry(model_tab, 2, "模型名", "model")
        add_entry(model_tab, 3, "API Key 环境变量", "api_key_env", "DEEPSEEK_API_KEY")
        ttk.Label(
            model_tab,
            text=(
                "推荐保留 healthdesk_agent，以继续使用传感器 Tool 和本地 RAG。若需 LLM 润色，"
                "请在启动 Agent 前设置 HDA_LLM_* 或 DEEPSEEK_API_KEY；密钥不会写入配置文件。"
                "openai_compatible 是绕过本地 RAG 的直连调试模式。"
            ),
            style="Muted.TLabel",
            wraplength=500,
        ).grid(row=4, column=0, columnspan=2, sticky="w", pady=(16, 0))

        def apply_loaded_thresholds(value: Any, error: Exception | None) -> None:
            if not window.winfo_exists():
                return
            if error is not None or not isinstance(value, dict):
                settings_status_var.set("Agent 暂未连接，当前显示本地保存值。")
                return
            mapping = {
                "temperature_low_c": "environment_temperature_low_c",
                "temperature_high_c": "environment_temperature_high_c",
                "humidity_low_percent": "environment_humidity_low_percent",
                "humidity_high_percent": "environment_humidity_high_percent",
                "posture_reminder_score": "posture_reminder_score",
                "posture_reminder_duration_sec": "posture_reminder_duration_sec",
                "screen_distance_attention_cm": "screen_distance_attention_cm",
            }
            for api_key, config_key in mapping.items():
                if api_key in value:
                    field = entries[config_key]
                    field.delete(0, "end")
                    field.insert(0, str(value[api_key]))
            settings_status_var.set("已读取 Agent 当前环境阈值。")

        def load_thresholds() -> None:
            try:
                value = self.agent_client.get_thresholds()
                self.agent_ui_callbacks.put((apply_loaded_thresholds, value, None))
            except Exception as exc:
                self.agent_ui_callbacks.put((apply_loaded_thresholds, None, exc))

        threading.Thread(target=load_thresholds, name="settings-threshold-load", daemon=True).start()

        def apply_settings() -> None:
            updated = dict(self.config)
            try:
                text_keys = ("agent_api_url", "base_url", "model", "api_key_env")
                for key in text_keys:
                    updated[key] = entries[key].get().strip()
                updated["reminder_interval_minutes"] = max(1, int(entries["reminder_interval_minutes"].get()))
                updated["reminder_grace_seconds"] = max(1, int(entries["reminder_grace_seconds"].get()))
                updated["auto_hide_delay_seconds"] = float(
                    entries["auto_hide_delay_seconds"].get()
                )
                if not 2 <= updated["auto_hide_delay_seconds"] <= 300:
                    raise ValueError("桌宠自动隐身延迟必须在 2 到 300 秒之间")
                updated["posture_camera_index"] = max(0, int(entries["posture_camera_index"].get()))
                updated["posture_camera_backend"] = posture_backend_var.get()
                updated["posture_camera_auto_fallback"] = posture_fallback_var.get()
                updated["posture_reminder_score"] = int(entries["posture_reminder_score"].get())
                updated["posture_reminder_duration_sec"] = int(
                    entries["posture_reminder_duration_sec"].get()
                )
                updated["screen_distance_reference_cm"] = float(
                    entries["screen_distance_reference_cm"].get()
                )
                updated["screen_distance_attention_cm"] = float(
                    entries["screen_distance_attention_cm"].get()
                )
                if not 0 <= updated["posture_reminder_score"] <= 100:
                    raise ValueError("坐姿提醒分数必须在 0 到 100 之间")
                if not 5 <= updated["posture_reminder_duration_sec"] <= 3600:
                    raise ValueError("连续低分时长必须在 5 到 3600 秒之间")
                if not 30 <= updated["screen_distance_reference_cm"] <= 120:
                    raise ValueError("校准离屏距离必须在 30 到 120 cm 之间")
                if not 25 <= updated["screen_distance_attention_cm"] <= 100:
                    raise ValueError("离屏过近关注线必须在 25 到 100 cm 之间")
                for key in environment_defaults:
                    updated[key] = float(entries[key].get())
                if updated["environment_temperature_high_c"] <= updated["environment_temperature_low_c"]:
                    raise ValueError("温度上限必须大于下限")
                if updated["environment_humidity_high_percent"] <= updated["environment_humidity_low_percent"]:
                    raise ValueError("湿度上限必须大于下限")
                if not 0 <= updated["environment_humidity_low_percent"] <= 100 or not 0 <= updated["environment_humidity_high_percent"] <= 100:
                    raise ValueError("湿度阈值必须在 0 到 100 之间")
            except ValueError as exc:
                messagebox.showerror(
                    "设置错误",
                    f"请检查设置值：{exc}",
                    parent=window,
                )
                return
            updated["chat_provider"] = provider_var.get()
            updated["reminder_enabled"] = reminder_enabled_var.get()
            updated["mute_proactive"] = mute_var.get()
            updated["reduced_motion"] = reduced_var.get()
            updated["auto_hide_enabled"] = auto_hide_var.get()
            save_config(updated)
            self.config = updated
            self.client.update_config(updated)
            self.agent_client = LocalAgentClient(updated["agent_api_url"])
            self._restart_agent_listener()
            self._set_agent_muted(bool(mute_var.get()))
            self.apply_auto_hide_preferences()
            if self.activity_mode == "work":
                self._schedule_next_reminder()

            threshold_updates = {
                "temperature_low_c": updated["environment_temperature_low_c"],
                "temperature_high_c": updated["environment_temperature_high_c"],
                "humidity_low_percent": updated["environment_humidity_low_percent"],
                "humidity_high_percent": updated["environment_humidity_high_percent"],
                "posture_reminder_score": updated["posture_reminder_score"],
                "posture_reminder_duration_sec": updated["posture_reminder_duration_sec"],
                "screen_distance_attention_cm": updated["screen_distance_attention_cm"],
            }

            def threshold_saved(_value: Any, error: Exception | None) -> None:
                if error is None:
                    self.show_bubble("设置已保存，环境与坐姿提醒阈值已同步到 HealthDesk Agent。", 4200)
                else:
                    self.show_bubble("本地设置已保存；Agent 暂时离线，提醒阈值尚未同步。", 5200)

            def push_thresholds() -> None:
                try:
                    values = self.agent_client.get_thresholds()
                    values.update(threshold_updates)
                    result = self.agent_client.put_thresholds(values)
                    self.agent_ui_callbacks.put((threshold_saved, result, None))
                except Exception as exc:
                    self.agent_ui_callbacks.put((threshold_saved, None, exc))

            threading.Thread(target=push_thresholds, name="settings-threshold-save", daemon=True).start()

            def push_reminder_policy() -> None:
                try:
                    values = self.agent_client.get_reminder_policy()
                    values.update(
                        {
                            "enabled": updated["reminder_enabled"],
                            "interval_minutes": updated["reminder_interval_minutes"],
                            "grace_seconds": updated["reminder_grace_seconds"],
                            "mute_proactive": updated["mute_proactive"],
                        }
                    )
                    self.agent_client.put_reminder_policy(values)
                except Exception:
                    pass

            threading.Thread(
                target=push_reminder_policy,
                name="settings-reminder-policy-save",
                daemon=True,
            ).start()
            window.destroy()

        footer = ttk.Frame(shell)
        footer.pack(fill="x", pady=(14, 0))
        ttk.Button(footer, text="取消", command=window.destroy).pack(side="right")
        ttk.Button(footer, text="保存设置", style="Primary.TButton", command=apply_settings).pack(
            side="right", padx=(0, 8)
        )

    def _animate(self) -> None:
        if bool(getattr(self, "config", {}).get("reduced_motion", False)):
            if getattr(self, "frames", None):
                current = self.frames.get(self.state, self.frames["idle"])
                self.canvas.itemconfigure(self.canvas_image, image=current[0])
            self.root.after(700, self._animate)
            return
        super()._animate()

    def exit_app(self) -> None:
        self.agent_stop_event.set()
        self._clear_agent_alert()
        if self._desktop_monitor is not None:
            self._desktop_monitor.stop()
        self._send_screen_guard_command("quit")
        for guard in (getattr(self, "screen_guard_process", None), getattr(self, "_notification_process", None)):
            if guard is not None and guard.stdin is not None:
                try:
                    guard.stdin.close()
                except (OSError, ValueError):
                    pass
        self._stop_posture(persist=False)
        self._close_desktop_usage()
        graph_process = getattr(self, "profile_graph_process", None)
        if graph_process is not None and graph_process.poll() is None:
            graph_process.terminate()
        super().exit_app()


def _report_pet_startup(pet: HealthDeskPet, path: Path) -> None:
    """Tell the launcher which process and menu actually finished loading."""
    menu = pet.character_menu
    report = {
        "pid": os.getpid(),
        "project": str(PROJECT_ROOT),
        "menu": pet.menu.entrycget("切换形象", "label"),
        "characters": [
            menu.entrycget(i, "label") for i in range(menu.index("end") + 1)
        ],
    }
    with path.open("x", encoding="utf-8") as stream:
        json.dump(report, stream, ensure_ascii=False)


def main(
    *, show_usage: bool = False, show_pet: bool = False, startup_report: Path | None = None
) -> None:
    if not _acquire_desktop_pet_instance():
        pet_name = load_active_profile().pet_name
        if os.name == "nt":
            ctypes.windll.user32.MessageBoxW(
                None,
                f"{pet_name}已经在运行。请使用当前桌宠窗口，避免重复进程占用摄像头。",
                "HealthDesk Agent",
                0x40,
            )
        return
    api_url = os.getenv("HEALTHDESK_AGENT_API")
    try:
        pet = HealthDeskPet(api_url)
        if (show_usage or show_pet) and not pet.profile_needs_onboarding:
            # Make the pet easy to find on this launch without changing the user's preferences.
            pet.wake_pet(hold_ms=120_000, immediate=True)
            if show_usage:
                pet.root.after_idle(pet.open_desktop_usage)
        if startup_report is not None:
            _report_pet_startup(pet, startup_report)
        pet.run()
    except (tk.TclError, RuntimeError) as exc:
        print(f"{load_active_profile().pet_name} HealthDesk 桌宠启动失败：{exc}")


if __name__ == "__main__":
    main()
