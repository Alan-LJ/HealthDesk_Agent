"""Small, focused Tkinter shell for the Xiao Ling desktop companion."""

from __future__ import annotations

import json
import os
import random
import time
import tkinter as tk
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

from .pet_environment import read_environment_variable


APP_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = APP_DIR.parent
ASSET_DIR = APP_DIR / "assets" / "frames"
PET_DATA_DIR = PROJECT_ROOT / "data" / "desktop_pet"
CONFIG_PATH = PET_DATA_DIR / "config.json"
CONFIG_EXAMPLE_PATH = APP_DIR / "assets" / "pet_config.example.json"
TRANSPARENT_KEY = "#010203"
CHAT_ROLE_LABELS = {"user": "你", "assistant": "小灵", "error": "连接失败"}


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


def load_config() -> dict[str, Any]:
    defaults = json.loads(CONFIG_EXAMPLE_PATH.read_text(encoding="utf-8"))
    if CONFIG_PATH.exists():
        try:
            current = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
            if isinstance(current, dict):
                defaults.update(current)
        except (OSError, json.JSONDecodeError):
            pass
    for key in list(defaults):
        if key.startswith(("vision_", "vlm_")) or key == "camera_index":
            defaults.pop(key, None)
    return defaults


def save_config(config: dict[str, Any]) -> None:
    PET_DATA_DIR.mkdir(parents=True, exist_ok=True)
    CONFIG_PATH.write_text(
        json.dumps(config, ensure_ascii=False, indent=2) + "\n",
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
            raise RuntimeError("请先在小灵设置中填写兼容模型接口和模型名。")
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
        self.client = OpenAICompatibleClient(self.config)
        self.root = tk.Tk()
        self.root.title("小灵 HealthDesk 健康桌宠")
        self.root.overrideredirect(True)
        self.root.attributes("-topmost", True)
        self.root.configure(bg=TRANSPARENT_KEY)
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
        self.frames = self._load_frames()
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
        self.activity_mode = "study"
        self.reminder_window: tk.Toplevel | None = None
        self.reminder_after_id: str | None = None

        self._build_menu()
        self._bind_events()
        self.root.protocol("WM_DELETE_WINDOW", self.exit_app)
        self._place_bottom_right()
        self._animate()
        self._schedule_next_reminder()

    def _load_frames(self) -> dict[str, list[tk.PhotoImage]]:
        if not ASSET_DIR.exists():
            raise RuntimeError(f"缺少桌宠帧目录：{ASSET_DIR}")
        frames: dict[str, list[tk.PhotoImage]] = {}
        for state_dir in sorted(path for path in ASSET_DIR.iterdir() if path.is_dir()):
            values = [tk.PhotoImage(file=str(path)) for path in sorted(state_dir.glob("*.png"))]
            if values:
                frames[state_dir.name] = values
        if "idle" not in frames:
            raise RuntimeError("桌宠资源缺少 idle 动画。")
        return frames

    def _build_menu(self) -> None:
        self.menu = tk.Menu(self.root, tearoff=False)
        self.menu.add_command(label="和小灵聊天", command=self.open_chat)
        self.menu.add_command(label="现在关心我一下", command=self.study_reminder)
        self.menu.add_separator()
        self.menu.add_command(label="设置", command=self.open_settings)
        self.menu.add_separator()
        self.menu.add_command(label="退出", command=self.exit_app)

    def _bind_events(self) -> None:
        self.canvas.bind("<ButtonPress-1>", self._drag_start)
        self.canvas.bind("<B1-Motion>", self._drag_move)
        self.canvas.bind("<Double-Button-1>", lambda _event: self.open_chat())
        self.canvas.bind("<Button-3>", self._show_menu)

    def _place_bottom_right(self) -> None:
        self.root.update_idletasks()
        x = self.root.winfo_screenwidth() - 230
        y = self.root.winfo_screenheight() - 280
        self.root.geometry(f"192x208+{x}+{y}")

    def _drag_start(self, event: tk.Event) -> None:
        self.drag_origin = (event.x_root - self.root.winfo_x(), event.y_root - self.root.winfo_y())

    def _drag_move(self, event: tk.Event) -> None:
        x = event.x_root - self.drag_origin[0]
        y = event.y_root - self.drag_origin[1]
        self.root.geometry(f"+{x}+{y}")

    def _show_menu(self, event: tk.Event) -> None:
        self.menu.tk_popup(event.x_root, event.y_root)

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
        bubble = tk.Toplevel(self.root)
        bubble.attributes("-topmost", True)
        frame = tk.Frame(
            bubble,
            bg="#fff7fb",
            highlightbackground="#e9a8c7",
            highlightthickness=2,
        )
        tk.Label(
            frame,
            text=text,
            bg="#fff7fb",
            fg="#3d2934",
            font=("Microsoft YaHei UI", 11),
            wraplength=280,
            justify="left",
            padx=14,
            pady=11,
        ).pack(fill="both", expand=True)
        self._place_bubble_beside_pet(bubble, frame)
        bubble.after(duration_ms, bubble.destroy)

    def _schedule_next_reminder(self) -> None:
        if self.reminder_after_id is not None:
            try:
                self.root.after_cancel(self.reminder_after_id)
            except tk.TclError:
                pass
        minutes = max(1, int(self.config.get("reminder_interval_minutes", 45)))
        self.reminder_after_id = self.root.after(minutes * 60_000, self._reminder_tick)

    def _reminder_tick(self) -> None:
        self.reminder_after_id = None
        if not self._exiting:
            self.study_reminder()
            self._schedule_next_reminder()

    def study_reminder(self) -> None:
        messages = self.config.get("reminder_messages") or ["陪我活动一下肩颈，再继续工作吧。"]
        self.play_state("jumping", 6)
        self.show_bubble(str(random.choice(messages)), 7000)

    def _append_chat(self, tag: str, text: str) -> None:
        if self.chat_log is None:
            return
        self.chat_log.configure(state="normal")
        label = CHAT_ROLE_LABELS.get(tag, tag)
        self.chat_log.insert("end", f"{label}\n{text}\n\n", tag)
        self.chat_log.see("end")
        self.chat_log.configure(state="disabled")

    def _trim_messages(self) -> None:
        if len(self.messages) > 18:
            self.messages = [self.messages[0], *self.messages[-16:]]

    def _enable_chat_input(self) -> None:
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
        if self.reminder_after_id is not None:
            try:
                self.root.after_cancel(self.reminder_after_id)
            except tk.TclError:
                pass
        self.root.destroy()

    def run(self) -> None:
        self.root.mainloop()
