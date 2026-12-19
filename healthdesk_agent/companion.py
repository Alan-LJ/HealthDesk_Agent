"""Tkinter shell for HealthDesk desktop companions."""

from __future__ import annotations

import json
import os
import random
import time
import tkinter as tk
import ctypes
import urllib.error
import urllib.request
from dataclasses import dataclass, replace
from datetime import datetime
from pathlib import Path
from tkinter import messagebox
from typing import Any

from .activity_state import (
    ACTIVITY_LABELS,
    ActivityStateTracker,
    format_activity_duration,
    normalize_activity_state,
)
from .pet_characters import CHARACTERS, DEFAULT_CHARACTER_ID
from .pet_environment import read_environment_variable
from .profile_ui import show_profile_editor
from .tk_theme import TkTheme
from .user_profile import (
    DEFAULT_PET_NAME,
    UserProfile,
    UserProfileStore,
    default_profile,
    personalize_text,
)


APP_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = APP_DIR.parent
ASSET_DIR = APP_DIR / "assets" / "frames"
PET_DATA_DIR = PROJECT_ROOT / "data" / "desktop_pet"
CONFIG_PATH = PET_DATA_DIR / "config.json"
CONFIG_EXAMPLE_PATH = APP_DIR / "assets" / "pet_config.example.json"
TRANSPARENT_KEY = "#010203"
CHAT_ROLE_LABELS = {"user": "你", "error": "连接失败"}


@dataclass(frozen=True, slots=True)
class ActivityFeedback:
    animation: str
    seconds: float
    message: str


ACTIVITY_FEEDBACK = {
    "work": ActivityFeedback(
        "review",
        3.5,
        f"工作状态已开始，{DEFAULT_PET_NAME}陪你专注。办公健康提醒已恢复。",
    ),
    "rest": ActivityFeedback(
        "idle",
        4.0,
        "休息一会儿吧，放松眼睛和肩颈。工作计时与定时提醒已暂停。",
    ),
    "exercise": ActivityFeedback(
        "jumping",
        5.0,
        f"运动时间到！先从轻松活动开始，量力而行，{DEFAULT_PET_NAME}给你加油。",
    ),
    "meal": ActivityFeedback(
        "waiting",
        4.5,
        "吃饭时间要好好补充能量呀。慢一点吃，工作提醒先暂停。",
    ),
}


def activity_feedback(state: str) -> ActivityFeedback:
    return ACTIVITY_FEEDBACK[normalize_activity_state(state)]


@dataclass(frozen=True, slots=True)
class PetDockGeometry:
    """Visible and tucked positions for QQ-style edge auto-hide."""

    edge: str
    visible_x: int
    visible_y: int
    hidden_x: int
    hidden_y: int


def calculate_pet_dock_geometry(
    pet_x: int,
    pet_y: int,
    pet_width: int,
    pet_height: int,
    work_left: int,
    work_top: int,
    work_right: int,
    work_bottom: int,
    reveal_pixels: int = 12,
) -> PetDockGeometry:
    """Return the nearest horizontal edge positions within a monitor work area."""

    width = max(1, int(pet_width))
    height = max(1, int(pet_height))
    reveal = max(8, min(int(reveal_pixels), width))
    visible_y = max(work_top, min(int(pet_y), work_bottom - height))
    distance_left = abs(int(pet_x) - work_left)
    distance_right = abs(work_right - (int(pet_x) + width))
    if distance_left <= distance_right:
        return PetDockGeometry(
            edge="left",
            visible_x=work_left,
            visible_y=visible_y,
            hidden_x=work_left - width + reveal,
            hidden_y=visible_y,
        )
    return PetDockGeometry(
        edge="right",
        visible_x=work_right - width,
        visible_y=visible_y,
        hidden_x=work_right - reveal,
        hidden_y=visible_y,
    )


def calculate_bubble_placement(
    pet_x: int,
    pet_y: int,
    pet_width: int,
    pet_height: int,
    bubble_width: int,
    bubble_height: int,
    screen_width: int,
    screen_height: int,
    margin: int = 12,
) -> tuple[int, int, str]:
    left_x = pet_x - bubble_width - margin
    right_x = pet_x + pet_width + margin
    y = max(margin, min(pet_y + 20, screen_height - bubble_height - margin))
    if left_x >= margin:
        return left_x, y, "left"
    if right_x + bubble_width <= screen_width - margin:
        return right_x, y, "right"
    above_y = max(margin, pet_y - bubble_height - margin)
    x = max(margin, min(pet_x, screen_width - bubble_width - margin))
    return x, above_y, "above"


def load_config(config_path: str | Path | None = None) -> dict[str, Any]:
    path = Path(config_path).resolve() if config_path is not None else CONFIG_PATH
    defaults = json.loads(CONFIG_EXAMPLE_PATH.read_text(encoding="utf-8"))
    if path.exists():
        try:
            current = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(current, dict):
                defaults.update(current)
        except (OSError, json.JSONDecodeError):
            pass
    for key in list(defaults):
        if key.startswith(("vision_", "vlm_")) or key == "camera_index":
            defaults.pop(key, None)
    return defaults


def save_config(
    config: dict[str, Any],
    config_path: str | Path | None = None,
) -> None:
    path = Path(config_path).resolve() if config_path is not None else CONFIG_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    persisted = dict(config)
    # Persona data has its own per-Windows-user store and must not be copied
    # back into the project-local legacy settings file.
    persisted.pop("pet_name", None)
    persisted.pop("system_prompt", None)
    path.write_text(
        json.dumps(persisted, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )


class OpenAICompatibleClient:
    def __init__(self, config: dict[str, Any]) -> None:
        self.config = config

    def update_config(self, config: dict[str, Any]) -> None:
        self.config = config

    def chat(self, messages: list[dict[str, str]]) -> str:
        base_url = str(self.config.get("base_url", "")).rstrip("/")
        model = str(self.config.get("model", "")).strip()
        key_name = str(self.config.get("api_key_env", "DEEPSEEK_API_KEY")).strip()
        api_key = read_environment_variable(key_name)
        if not base_url or not model:
            pet_name = str(self.config.get("pet_name") or "桌宠")
            raise RuntimeError(f"请先在{pet_name}设置中填写兼容模型接口和模型名。")
        if not api_key:
            raise RuntimeError(f"没有找到环境变量 {key_name}。")
        url = base_url if base_url.endswith("/chat/completions") else f"{base_url}/chat/completions"
        body = {
            "model": model,
            "temperature": float(self.config.get("temperature", 0.7)),
            "messages": messages,
        }
        request = urllib.request.Request(
            url,
            data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
            method="POST",
            headers={
                "Authorization": f"Bearer {api_key}",
                "Content-Type": "application/json; charset=utf-8",
            },
        )
        try:
            with urllib.request.urlopen(request, timeout=35) as response:
                result = json.loads(response.read().decode("utf-8"))
            return str(result["choices"][0]["message"]["content"]).strip()
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="replace")
            raise RuntimeError(f"模型接口返回 HTTP {exc.code}: {detail[:240]}") from exc
        except (OSError, KeyError, TypeError, ValueError, urllib.error.URLError) as exc:
            raise RuntimeError(f"模型接口调用失败：{exc}") from exc


class CompanionPetBase:
    """Character/interaction shell with no camera or VLM dependency."""

    def __init__(self) -> None:
        self.config = load_config()
        self.profile_store = UserProfileStore()
        stored_profile = self.profile_store.load()
        self.profile_needs_onboarding = stored_profile is None
        self._raw_profile = stored_profile or default_profile(note="等待完成首次设置")
        self.profile = self._raw_profile.effective()
        self.config["pet_name"] = self.profile.pet_name
        self.config["system_prompt"] = self.profile.system_prompt
        self.client = OpenAICompatibleClient(self.config)
        self.root = tk.Tk()
        self.theme = TkTheme(self.root)
        self.root.title(f"{self.profile.pet_name} HealthDesk 健康桌宠")
        self.root.overrideredirect(True)
        self.root.attributes("-topmost", True)
        self.root.configure(bg=TRANSPARENT_KEY)
        if self.profile_needs_onboarding:
            self.root.withdraw()
        try:
            self.root.wm_attributes("-transparentcolor", TRANSPARENT_KEY)
        except tk.TclError:
            pass

        self.canvas = tk.Canvas(
            self.root,
            width=192,
            height=208,
            bg=TRANSPARENT_KEY,
            highlightthickness=0,
            bd=0,
        )
        self.canvas.pack()
        self.canvas_image = self.canvas.create_image(96, 104)
        self.auto_hide_handle = self.canvas.create_rectangle(
            1,
            68,
            11,
            140,
            tags=("dock",),
            width=1,
            state="hidden",
        )
        self.theme.paint(self.canvas, "dock")
        self._frame_cache: dict[str, dict[str, list[tk.PhotoImage]]] = {}
        displayed_id = self.profile.character_id
        try:
            self.frames = self._frames_for(displayed_id)
        except (ImportError, ValueError, RuntimeError, OSError, tk.TclError) as exc:
            if displayed_id == DEFAULT_CHARACTER_ID:
                raise
            # Keep the saved identity in sync with the Agent even if its art is unavailable.
            displayed_id = DEFAULT_CHARACTER_ID
            self.frames = self._frames_for(displayed_id)
            messagebox.showwarning(
                "桌宠形象", f"{exc}\n暂用小加的外观，保留原名称和风格。", parent=self.root
            )
        self.state = "idle"
        self.frame_index = 0
        self.temporary_state_until = 0.0
        self.drag_origin = (0, 0)
        self._exiting = False
        self.chat_window: tk.Toplevel | None = None
        self.chat_log: tk.Text | None = None
        self.chat_entry: tk.Entry | None = None
        self.chat_send: tk.Button | None = None
        self.messages: list[dict[str, str]] = [
            {"role": "system", "content": str(self.config.get("system_prompt", ""))}
        ]
        self.activity_tracker = ActivityStateTracker(PET_DATA_DIR / "activity_state")
        self.activity_mode = self.activity_tracker.start(
            self.config.get("activity_mode")
        )
        self.activity_var = tk.StringVar(value=self.activity_mode)
        self.activity_menu: tk.Menu | None = None
        self.activity_panel: tk.Toplevel | None = None
        self.activity_panel_vars: dict[str, tk.StringVar] = {}
        self._activity_checkpoint_after_id: str | None = None
        self._activity_panel_after_id: str | None = None
        self.reminder_window: tk.Toplevel | None = None
        self.reminder_after_id: str | None = None
        self._bubbles: set[tk.Toplevel] = set()
        self._pointer_inside_pet = False
        self._auto_hide_after_id: str | None = None
        self._geometry_animation_after_id: str | None = None
        self._visibility_state = "visible"
        self._dock_geometry: PetDockGeometry | None = None
        self._visibility_hold_until = 0.0

        self._build_menu(displayed_id)
        self._bind_events()
        self.root.protocol("WM_DELETE_WINDOW", self.exit_app)
        self._place_bottom_right()
        self._animate()
        self._schedule_next_reminder()
        self._schedule_activity_checkpoint()
        self._schedule_auto_hide()

    @property
    def pet_name(self) -> str:
        profile = getattr(self, "profile", None)
        return str(getattr(profile, "pet_name", None) or DEFAULT_PET_NAME)

    def _load_frames(self) -> dict[str, list[tk.PhotoImage]]:
        if not ASSET_DIR.exists():
            raise RuntimeError(f"缺少桌宠帧目录：{ASSET_DIR}")
        frames: dict[str, list[tk.PhotoImage]] = {}
        for state_dir in sorted(path for path in ASSET_DIR.iterdir() if path.is_dir()):
            values = [
                tk.PhotoImage(master=self.root, file=str(path))
                for path in sorted(state_dir.glob("*.png"))
            ]
            if values:
                frames[state_dir.name] = values
        if "idle" not in frames:
            raise RuntimeError("桌宠资源缺少 idle 动画。")
        return frames

    def _frames_for(self, character_id: str) -> dict[str, list[tk.PhotoImage]]:
        if character_id not in self._frame_cache:
            if character_id == DEFAULT_CHARACTER_ID:
                frames = self._load_frames()
            else:
                from .pet_portraits import portrait_png

                png = portrait_png(CHARACTERS[character_id])
                frames = {"idle": [tk.PhotoImage(master=self.root, data=png)]}
            self._frame_cache[character_id] = frames
        return self._frame_cache[character_id]

    def _show_character_icons(self) -> None:
        # Defer loading other characters until the user opens the submenu.
        for index, character_id in enumerate(CHARACTERS):
            if character_id in self._character_icons:
                continue
            try:
                portrait = self._frames_for(character_id)["idle"][0]
                icon = portrait.subsample(5, 5)
                self.character_menu.entryconfigure(index, image=icon, compound="left")
                self._character_icons[character_id] = icon
            except (ImportError, ValueError, RuntimeError, OSError, tk.TclError):
                # Keep a text option. Selecting it can retry and explain the error.
                continue

    def _on_character_change(self) -> None:
        character_id = self.character_var.get()
        if character_id == self._displayed_id == self.profile.character_id:
            return
        if character_id not in CHARACTERS:
            self.character_var.set(self._displayed_id)
            return
        profile = replace(self._raw_profile, character_id=character_id)
        try:
            frames = self._frames_for(character_id)
            self.profile_store.save(profile)
        except (ImportError, ValueError, RuntimeError, OSError, tk.TclError) as exc:
            self.character_var.set(self._displayed_id)
            messagebox.showerror("切换形象失败", f"已保留原形象。\n{exc}", parent=self.root)
            return
        self._displayed_id = character_id
        self.frames = frames
        self.state = "idle"
        self.frame_index = 0
        self.temporary_state_until = 0.0
        self.canvas.itemconfigure(self.canvas_image, image=frames["idle"][0])
        self._update_identity(profile)
        self.wake_pet(hold_ms=3000, immediate=True)

    def _build_menu(self, displayed_id: str | None = None) -> None:
        self.menu = self.theme.make(tk.Menu, self.root, "menu", tearoff=False)
        self.menu.add_command(
            label=f"和{self.profile.pet_name}聊天", command=self.open_chat
        )
        self.chat_menu_index = int(self.menu.index("end"))
        self.menu.add_command(
            label="现在关心我一下", command=lambda: self.study_reminder(manual=True)
        )
        self.menu.add_separator()
        self.activity_menu = self.theme.make(tk.Menu, self.menu, "menu", tearoff=False)
        self.activity_menu.add_command(
            label=f"当前状态：{ACTIVITY_LABELS[self.activity_mode]}",
            state="disabled",
        )
        self.activity_menu.add_separator()
        for value, label in ACTIVITY_LABELS.items():
            self.activity_menu.add_radiobutton(
                label=label,
                value=value,
                variable=self.activity_var,
                command=self._on_activity_change,
            )
        self.activity_menu.add_separator()
        self.activity_menu.add_command(
            label="查看今日状态记录…",
            command=self.open_activity_summary,
        )
        self.menu.add_cascade(label="活动状态", menu=self.activity_menu)
        self.menu.add_separator()
        self.menu.add_command(label="暂时隐身", command=self.hide_pet_now)
        self._displayed_id = displayed_id or self.profile.character_id
        self.character_var = tk.StringVar(self.root, self._displayed_id)
        self._character_icons: dict[str, tk.PhotoImage] = {}
        self.character_menu = self.theme.make(
            tk.Menu, self.menu, "menu", tearoff=False, postcommand=self._show_character_icons
        )
        for character_id, character in CHARACTERS.items():
            self.character_menu.add_radiobutton(
                label=f"{character.name} · {character.role}",
                value=character_id,
                variable=self.character_var,
                command=self._on_character_change,
            )
        self.menu.add_cascade(label="切换形象", menu=self.character_menu)
        self.menu.add_command(
            label="用户资料与桌宠风格…", command=self.open_profile_editor
        )
        self.menu.add_command(label="设置", command=self.open_settings)
        self.menu.add_separator()
        self.menu.add_command(label="退出", command=self.exit_app)
        self.theme.add_menu(self.menu)

    def open_profile_editor(self, *, first_run: bool = False) -> None:
        show_profile_editor(
            self.root,
            self._raw_profile,
            self.config,
            self.profile_store,
            self._apply_profile,
            first_run=first_run,
        )

    def _update_identity(self, profile: UserProfile) -> None:
        self._raw_profile = profile
        self.profile = profile.effective()
        self.config.update(pet_name=self.pet_name, system_prompt=self.profile.system_prompt)
        self.client.update_config(self.config)
        self.messages[0] = {"role": "system", "content": self.profile.system_prompt}
        self.root.title(f"{self.pet_name} HealthDesk 健康桌宠")
        self.menu.entryconfigure(self.chat_menu_index, label=f"和{self.pet_name}聊天")
        if self.chat_window is not None and self.chat_window.winfo_exists():
            self.chat_window.title(f"和{self.pet_name}聊健康与工作")
            self.chat_heading.configure(text=f"{self.pet_name} · HealthDesk")

    def _apply_profile(self, profile: UserProfile) -> None:
        """Apply deliberately edited preferences and reset chat as before."""

        old_name = self.pet_name
        self._update_identity(profile)
        self.profile_needs_onboarding = False
        self.messages = self.messages[:1]
        if self.chat_window is not None and self.chat_window.winfo_exists():
            self.chat_window.destroy()
        self.chat_window = None
        self.chat_log = None
        self.chat_entry = None
        self.chat_send = None
        self.root.deiconify()
        self.root.after(
            100,
            lambda: self.show_bubble(
                f"设置好了，我是{self.pet_name}。以后会用你喜欢的方式陪伴你。",
                5200,
            ),
        )
        if old_name != self.pet_name:
            self._dock_geometry = None

    def _bind_events(self) -> None:
        self.canvas.bind("<Enter>", self._pet_pointer_enter)
        self.canvas.bind("<Leave>", self._pet_pointer_leave)
        self.canvas.bind("<ButtonPress-1>", self._drag_start)
        self.canvas.bind("<B1-Motion>", self._drag_move)
        self.canvas.bind("<ButtonRelease-1>", self._drag_end)
        self.canvas.bind("<Double-Button-1>", lambda _event: self.open_chat())
        self.canvas.bind("<Button-3>", self._show_menu)

    def _place_bottom_right(self) -> None:
        self.root.update_idletasks()
        x = self.root.winfo_screenwidth() - 230
        y = self.root.winfo_screenheight() - 280
        self.root.geometry(f"192x208+{x}+{y}")

    def _drag_start(self, event: tk.Event) -> None:
        self.wake_pet(hold_ms=2500, immediate=True)
        self.drag_origin = (event.x_root - self.root.winfo_x(), event.y_root - self.root.winfo_y())

    def _drag_move(self, event: tk.Event) -> None:
        x = event.x_root - self.drag_origin[0]
        y = event.y_root - self.drag_origin[1]
        self.root.geometry(f"192x208{x:+d}{y:+d}")

    def _drag_end(self, _event: tk.Event) -> None:
        self._dock_geometry = None
        self._schedule_auto_hide()

    def _show_menu(self, event: tk.Event) -> None:
        self.wake_pet(hold_ms=2500, immediate=True)
        try:
            self.menu.tk_popup(event.x_root, event.y_root)
        finally:
            self.menu.grab_release()
            self._schedule_auto_hide()

    def _pet_pointer_enter(self, _event: tk.Event) -> None:
        self._pointer_inside_pet = True
        self._cancel_auto_hide()
        if self._visibility_state != "visible":
            self.wake_pet(hold_ms=1200)

    def _pet_pointer_leave(self, _event: tk.Event) -> None:
        self._pointer_inside_pet = False
        self._schedule_auto_hide()

    def _auto_hide_enabled(self) -> bool:
        return bool(self.config.get("auto_hide_enabled", True))

    def _auto_hide_delay_ms(self) -> int:
        try:
            seconds = float(self.config.get("auto_hide_delay_seconds", 5))
        except (TypeError, ValueError):
            seconds = 5.0
        return int(max(2.0, min(seconds, 300.0)) * 1000)

    def _auto_hide_reveal_pixels(self) -> int:
        try:
            value = int(self.config.get("auto_hide_reveal_pixels", 12))
        except (TypeError, ValueError):
            value = 12
        return max(8, min(value, 24))

    def _cancel_auto_hide(self) -> None:
        if self._auto_hide_after_id is not None:
            try:
                self.root.after_cancel(self._auto_hide_after_id)
            except tk.TclError:
                pass
            self._auto_hide_after_id = None

    def _schedule_auto_hide(self, delay_ms: int | None = None) -> None:
        self._cancel_auto_hide()
        if (
            self._exiting
            or not self._auto_hide_enabled()
            or self._visibility_state != "visible"
            or self._pointer_inside_pet
        ):
            return
        remaining_hold_ms = max(
            0, int((self._visibility_hold_until - time.monotonic()) * 1000)
        )
        wait_ms = max(
            self._auto_hide_delay_ms() if delay_ms is None else max(0, delay_ms),
            remaining_hold_ms,
        )
        self._auto_hide_after_id = self.root.after(wait_ms, self._begin_auto_hide)

    def _monitor_work_area(self) -> tuple[int, int, int, int]:
        """Get the work area for the monitor containing the pet on Windows."""

        if os.name == "nt":
            try:
                class Rect(ctypes.Structure):
                    _fields_ = [
                        ("left", ctypes.c_long),
                        ("top", ctypes.c_long),
                        ("right", ctypes.c_long),
                        ("bottom", ctypes.c_long),
                    ]

                class MonitorInfo(ctypes.Structure):
                    _fields_ = [
                        ("cbSize", ctypes.c_ulong),
                        ("rcMonitor", Rect),
                        ("rcWork", Rect),
                        ("dwFlags", ctypes.c_ulong),
                    ]

                user32 = ctypes.windll.user32
                user32.MonitorFromWindow.restype = ctypes.c_void_p
                user32.MonitorFromWindow.argtypes = [ctypes.c_void_p, ctypes.c_ulong]
                user32.GetMonitorInfoW.argtypes = [
                    ctypes.c_void_p,
                    ctypes.POINTER(MonitorInfo),
                ]
                monitor = user32.MonitorFromWindow(
                    ctypes.c_void_p(self.root.winfo_id()), 2
                )
                info = MonitorInfo()
                info.cbSize = ctypes.sizeof(MonitorInfo)
                if monitor and user32.GetMonitorInfoW(monitor, ctypes.byref(info)):
                    work = info.rcWork
                    return work.left, work.top, work.right, work.bottom
            except (AttributeError, OSError, tk.TclError):
                pass
        return 0, 0, self.root.winfo_screenwidth(), self.root.winfo_screenheight()

    def _show_auto_hide_handle(self, edge: str) -> None:
        reveal = self._auto_hide_reveal_pixels()
        if edge == "left":
            self.canvas.coords(
                self.auto_hide_handle, 192 - reveal + 1, 68, 191, 140
            )
        else:
            self.canvas.coords(self.auto_hide_handle, 1, 68, reveal - 1, 140)
        self.canvas.itemconfigure(self.auto_hide_handle, state="normal")
        self.canvas.tag_raise(self.auto_hide_handle)
        self.canvas.configure(cursor="hand2")

    def _hide_auto_hide_handle(self) -> None:
        self.canvas.itemconfigure(self.auto_hide_handle, state="hidden")
        self.canvas.configure(cursor="")

    def _cancel_geometry_animation(self) -> None:
        if self._geometry_animation_after_id is not None:
            try:
                self.root.after_cancel(self._geometry_animation_after_id)
            except tk.TclError:
                pass
            self._geometry_animation_after_id = None

    def _move_pet_window(
        self,
        target_x: int,
        target_y: int,
        *,
        entering: bool,
        immediate: bool = False,
        completed: Callable[[], None] | None = None,
    ) -> None:
        self._cancel_geometry_animation()
        start_x, start_y = self.root.winfo_x(), self.root.winfo_y()
        reduced_motion = bool(self.config.get("reduced_motion", False))
        if immediate or reduced_motion or (start_x, start_y) == (target_x, target_y):
            self.root.geometry(f"192x208{target_x:+d}{target_y:+d}")
            if completed is not None:
                completed()
            return

        duration_ms = 180
        steps = 12

        def step(index: int) -> None:
            progress = min(1.0, index / steps)
            eased = 1 - (1 - progress) ** 3 if entering else progress**3
            x = round(start_x + (target_x - start_x) * eased)
            y = round(start_y + (target_y - start_y) * eased)
            self.root.geometry(f"192x208{x:+d}{y:+d}")
            if index >= steps:
                self._geometry_animation_after_id = None
                if completed is not None:
                    completed()
                return
            self._geometry_animation_after_id = self.root.after(
                max(10, duration_ms // steps), lambda: step(index + 1)
            )

        step(1)

    def _begin_auto_hide(self) -> None:
        self._auto_hide_after_id = None
        if (
            self._exiting
            or not self._auto_hide_enabled()
            or self._pointer_inside_pet
            or time.monotonic() < self._visibility_hold_until
        ):
            self._schedule_auto_hide()
            return
        work_area = self._monitor_work_area()
        self._dock_geometry = calculate_pet_dock_geometry(
            self.root.winfo_x(),
            self.root.winfo_y(),
            192,
            208,
            *work_area,
            reveal_pixels=self._auto_hide_reveal_pixels(),
        )
        self._visibility_state = "hiding"
        self._show_auto_hide_handle(self._dock_geometry.edge)

        def completed() -> None:
            self._visibility_state = "hidden"

        self._move_pet_window(
            self._dock_geometry.hidden_x,
            self._dock_geometry.hidden_y,
            entering=False,
            completed=completed,
        )

    def hide_pet_now(self) -> None:
        self._visibility_hold_until = 0.0
        self._pointer_inside_pet = False
        self._cancel_auto_hide()
        self._begin_auto_hide()

    def wake_pet(self, hold_ms: int = 0, *, immediate: bool = False) -> None:
        self._cancel_auto_hide()
        if hold_ms > 0:
            self._visibility_hold_until = max(
                self._visibility_hold_until,
                time.monotonic() + hold_ms / 1000,
            )
        if self._visibility_state == "visible":
            self._schedule_auto_hide()
            return
        if self._dock_geometry is None:
            work_area = self._monitor_work_area()
            self._dock_geometry = calculate_pet_dock_geometry(
                self.root.winfo_x(),
                self.root.winfo_y(),
                192,
                208,
                *work_area,
                reveal_pixels=self._auto_hide_reveal_pixels(),
            )
        self._visibility_state = "revealing"
        self._hide_auto_hide_handle()

        def completed() -> None:
            self._visibility_state = "visible"
            self._schedule_auto_hide()

        self._move_pet_window(
            self._dock_geometry.visible_x,
            self._dock_geometry.visible_y,
            entering=True,
            immediate=immediate,
            completed=completed,
        )

    def apply_auto_hide_preferences(self) -> None:
        """Apply settings immediately without requiring a pet restart."""

        if self._auto_hide_enabled():
            self._schedule_auto_hide()
        else:
            self.wake_pet(immediate=True)
            self._cancel_auto_hide()

    def _animate(self) -> None:
        if self._exiting:
            return
        if time.monotonic() >= self.temporary_state_until and self.state != "idle":
            self.state = "idle"
            self.frame_index = 0
        current = self.frames.get(self.state, self.frames["idle"])
        self.canvas.itemconfigure(self.canvas_image, image=current[self.frame_index % len(current)])
        self.frame_index = (self.frame_index + 1) % len(current)
        delay = 170 if self.state == "idle" else 135
        self.root.after(delay, self._animate)

    def play_state(self, state: str, seconds: float = 5.0) -> None:
        self.state = state if state in self.frames else "idle"
        self.frame_index = 0
        self.temporary_state_until = time.monotonic() + max(0.5, seconds)

    def _place_bubble_beside_pet(self, bubble: tk.Toplevel, frame: tk.Frame) -> None:
        bubble.overrideredirect(True)
        bubble.update_idletasks()
        width = max(250, frame.winfo_reqwidth())
        height = max(70, frame.winfo_reqheight())
        x, y, _side = calculate_bubble_placement(
            self.root.winfo_x(),
            self.root.winfo_y(),
            self.root.winfo_width(),
            self.root.winfo_height(),
            width,
            height,
            self.root.winfo_screenwidth(),
            self.root.winfo_screenheight(),
        )
        bubble.geometry(f"{width}x{height}+{x}+{y}")
        frame.pack(fill="both", expand=True)

    def show_bubble(self, text: str, duration_ms: int = 8000) -> None:
        self._create_bubble(text, duration_ms)

    def _create_bubble(self, text: str, duration_ms: int) -> tk.Toplevel:
        self.wake_pet(hold_ms=duration_ms + 800, immediate=True)
        bubble = self.theme.make(tk.Toplevel, self.root, "window")
        bubble.attributes("-topmost", True)
        frame = self.theme.make(
            tk.Frame, bubble, "bubble",
            highlightthickness=2,
        )
        self.theme.make(
            tk.Label, frame, "metric",
            text=text,
            font=("Microsoft YaHei UI", 11),
            wraplength=280,
            justify="left",
            padx=14,
            pady=11,
        ).pack(fill="both", expand=True)
        self._place_bubble_beside_pet(bubble, frame)
        self._bubbles.add(bubble)
        bubble.after(duration_ms, lambda: self._close_bubble(bubble))
        return bubble

    def _close_bubble(self, bubble: tk.Toplevel) -> None:
        self._bubbles.discard(bubble)
        if self.reminder_window is bubble:
            self.reminder_window = None
        if bubble.winfo_exists():
            bubble.destroy()

    def _dismiss_bubbles(self, *, keep_manual: bool = False) -> None:
        for bubble in tuple(self._bubbles):
            if not keep_manual or bubble is not self.reminder_window:
                self._close_bubble(bubble)
        if not self._bubbles:
            self._visibility_hold_until = 0.0
            self._schedule_auto_hide()

    def _schedule_next_reminder(self) -> None:
        if self.reminder_after_id is not None:
            try:
                self.root.after_cancel(self.reminder_after_id)
            except tk.TclError:
                pass
        if self.activity_mode != "work" or not bool(
            self.config.get("reminder_enabled", True)
        ):
            self.reminder_after_id = None
            return
        minutes = max(1, int(self.config.get("reminder_interval_minutes", 45)))
        self.reminder_after_id = self.root.after(minutes * 60_000, self._reminder_tick)

    def _reminder_tick(self) -> None:
        self.reminder_after_id = None
        if (
            not self._exiting
            and self.activity_mode == "work"
            and bool(self.config.get("reminder_enabled", True))
        ):
            if not self.on_scheduled_reminder():
                self.study_reminder()
            self._schedule_next_reminder()

    def on_scheduled_reminder(self) -> bool:
        """Return true when an edition handles the reminder asynchronously."""

        return False

    def study_reminder(self, *, manual: bool = False) -> None:
        if self.activity_mode != "work":
            feedback = activity_feedback(self.activity_mode)
            self.play_state(feedback.animation, feedback.seconds)
            message, duration_ms = feedback.message, 5600
        else:
            messages = self.config.get("reminder_messages") or ["陪我活动一下肩颈，再继续工作吧。"]
            self.play_state("jumping", 6)
            message, duration_ms = str(random.choice(messages)), 7000
        text = personalize_text(message, self.pet_name)
        if not manual:
            self.show_bubble(text, duration_ms)
            return

        # Only a direct click gets a local reply during quiet mode.
        if self.reminder_window is not None:
            self._close_bubble(self.reminder_window)
        self.reminder_window = self._create_bubble(text, duration_ms)
        self.reminder_window.lift()

    def _on_activity_change(self) -> None:
        new_mode = normalize_activity_state(self.activity_var.get())
        if new_mode == self.activity_mode:
            self.activity_var.set(self.activity_mode)
            return

        if self.reminder_after_id is not None:
            try:
                self.root.after_cancel(self.reminder_after_id)
            except tk.TclError:
                pass
            self.reminder_after_id = None

        self.activity_tracker.switch(new_mode)
        self.activity_mode = new_mode
        self.config["activity_mode"] = new_mode
        save_config(self.config)
        if self.activity_menu is not None:
            self.activity_menu.entryconfigure(
                0,
                label=f"当前状态：{ACTIVITY_LABELS[new_mode]}",
            )

        feedback = activity_feedback(new_mode)
        self.play_state(feedback.animation, feedback.seconds)
        self.show_bubble(
            personalize_text(feedback.message, self.pet_name),
            5600,
        )
        if new_mode == "work":
            self._schedule_next_reminder()
        self._refresh_activity_summary()
        self.on_activity_context_updated()

    def _schedule_activity_checkpoint(self) -> None:
        if self._exiting:
            return
        self.activity_tracker.checkpoint()
        self.on_activity_context_updated()
        self._activity_checkpoint_after_id = self.root.after(
            30_000,
            self._schedule_activity_checkpoint,
        )

    def on_activity_context_updated(self) -> None:
        """Extension hook for editions that publish context to an Agent."""

        return

    def open_activity_summary(self) -> None:
        if self.activity_panel is not None and self.activity_panel.winfo_exists():
            self.activity_panel.deiconify()
            self.activity_panel.lift()
            self._refresh_activity_summary()
            return

        window = self.theme.make(tk.Toplevel, self.root, "window")
        self.activity_panel = window
        window.title(f"{self.pet_name} · 今日活动状态")
        window.geometry("520x390")
        window.minsize(480, 350)
        window.attributes("-topmost", True)

        header = self.theme.make(tk.Frame, window, "header", padx=20, pady=16)
        header.pack(fill="x")
        self.theme.make(
            tk.Label, header, "title",
            text="今日活动状态",
            font=("Microsoft YaHei UI", 16, "bold"),
        ).pack(anchor="w")
        self.activity_panel_vars = {
            "current": tk.StringVar(),
            **{state: tk.StringVar() for state in ACTIVITY_LABELS},
            "path": tk.StringVar(),
        }
        self.theme.make(
            tk.Label, header, "subtitle",
            textvariable=self.activity_panel_vars["current"],
            font=("Microsoft YaHei UI", 10),
        ).pack(anchor="w", pady=(5, 0))

        body = self.theme.make(tk.Frame, window, "window", padx=18, pady=16)
        body.pack(fill="both", expand=True)
        cards = self.theme.make(tk.Frame, body, "window")
        cards.pack(fill="both", expand=True)
        for index, (state, label) in enumerate(ACTIVITY_LABELS.items()):
            card = self.theme.make(
                tk.Frame, cards, "card",
                highlightthickness=1,
                padx=16,
                pady=14,
            )
            card.grid(
                row=index // 2,
                column=index % 2,
                sticky="nsew",
                padx=5,
                pady=5,
            )
            self.theme.make(
                tk.Label, card, "caption",
                text=label,
                font=("Microsoft YaHei UI", 10),
            ).pack(anchor="w")
            self.theme.make(
                tk.Label, card, "metric",
                textvariable=self.activity_panel_vars[state],
                font=("Microsoft YaHei UI", 16, "bold"),
            ).pack(anchor="w", pady=(7, 0))
        for index in range(2):
            cards.grid_columnconfigure(index, weight=1, uniform="activity")
            cards.grid_rowconfigure(index, weight=1, uniform="activity")

        self.theme.make(
            tk.Label, body, "muted",
            textvariable=self.activity_panel_vars["path"],
            wraplength=470,
            justify="left",
            font=("Microsoft YaHei UI", 9),
        ).pack(fill="x", padx=5, pady=(10, 0))

        def close_panel() -> None:
            if self._activity_panel_after_id is not None:
                try:
                    window.after_cancel(self._activity_panel_after_id)
                except tk.TclError:
                    pass
            self._activity_panel_after_id = None
            self.activity_panel = None
            window.destroy()

        window.protocol("WM_DELETE_WINDOW", close_panel)
        self._refresh_activity_summary()

    def _refresh_activity_summary(self) -> None:
        window = self.activity_panel
        if window is None or not window.winfo_exists() or not self.activity_panel_vars:
            return
        snapshot = self.activity_tracker.snapshot()
        self.activity_panel_vars["current"].set(
            f"当前：{snapshot.current_label} · 已持续 {format_activity_duration(snapshot.current_seconds)}"
        )
        for state in ACTIVITY_LABELS:
            self.activity_panel_vars[state].set(
                format_activity_duration(snapshot.state_seconds[state])
            )
        self.activity_panel_vars["path"].set(
            "状态区间仅保存在本机：data/desktop_pet/activity_state/daily/"
            f"{snapshot.day.isoformat()}.json"
        )
        self._activity_panel_after_id = window.after(
            1_000,
            self._refresh_activity_summary,
        )

    def _append_chat(self, tag: str, text: str, *, sender: str | None = None) -> None:
        if self.chat_log is None or not self.chat_log.winfo_exists():
            return
        self.chat_log.configure(state="normal")
        label = (sender or self.pet_name) if tag == "assistant" else CHAT_ROLE_LABELS.get(tag, tag)
        self.chat_log.insert("end", f"{label}\n{text}\n\n", tag)
        self.chat_log.see("end")
        self.chat_log.configure(state="disabled")

    def _trim_messages(self) -> None:
        if len(self.messages) > 18:
            self.messages = [self.messages[0], *self.messages[-16:]]

    def _enable_chat_input(self) -> None:
        status_var = getattr(self, "chat_status_var", None)
        if status_var is not None:
            status_var.set("输入消息")
        if self.chat_entry is not None and self.chat_entry.winfo_exists():
            self.chat_entry.configure(state="normal")
            self.chat_entry.focus_set()
        if self.chat_send is not None and self.chat_send.winfo_exists():
            self.chat_send.configure(state="normal")

    def open_chat(self) -> None:  # overridden by HealthDeskPet
        return

    def open_settings(self) -> None:  # overridden by HealthDeskPet
        return

    def exit_app(self) -> None:
        if self._exiting:
            return
        self._exiting = True
        self._cancel_auto_hide()
        self._cancel_geometry_animation()
        if self.reminder_after_id is not None:
            try:
                self.root.after_cancel(self.reminder_after_id)
            except tk.TclError:
                pass
        if self._activity_checkpoint_after_id is not None:
            try:
                self.root.after_cancel(self._activity_checkpoint_after_id)
            except tk.TclError:
                pass
            self._activity_checkpoint_after_id = None
        self.activity_tracker.close(datetime.now().astimezone())
        self.root.destroy()

    def run(self) -> None:
        if self.profile_needs_onboarding:
            self.root.after_idle(lambda: self.open_profile_editor(first_run=True))
        self.root.mainloop()
