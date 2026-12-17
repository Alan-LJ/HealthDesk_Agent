"""Desktop-context preferences. The panel only receives local aggregate fields."""
from __future__ import annotations

import sqlite3
import tkinter as tk
from tkinter import ttk

from .activity_state import format_activity_duration
from .tk_theme import TkTheme
from .desktop_context import (
    CATEGORY_LABELS as CATEGORIES,
    REASON_LABELS as REASONS,
    desktop_summary, get_preferences, update_preferences,
)


LEVELS = {"allow": "允许提醒", "defer": "等切换", "quiet": "勿扰"}


def status_label(summary):
    reason = REASONS.get(summary.get("reason"), "状态待确认")
    mode = "已暂缓" if summary.get("blocked") else "未拦截"
    if not summary.get("enabled"):
        return f"{mode}  ·  {reason}"
    group = CATEGORIES.get(summary.get("category"), "未识别")
    duration = format_activity_duration(summary.get("category_seconds") or 0)
    task = format_activity_duration(summary.get("task_seconds") or 0)
    switches = int(summary.get("switches_5m") or 0)
    source = {"activitywatch": "ActivityWatch", "windows": "Windows",
              "combined": "ActivityWatch + Windows"}.get(summary.get("source"), "暂无新数据")
    meeting = ""
    if summary.get("meeting"):
        meeting = "  ·  参会 " + format_activity_duration(summary.get("meeting_seconds") or 0)
    return (f"{mode}  ·  {reason}{meeting}  ·  {source}\n"
            f"{group} {duration}  ·  当前任务 {task}  ·  5 分钟内切换应用 {switches} 次")


def open_desktop_preferences(parent):
    prefs = get_preferences()
    theme = TkTheme.for_window(parent)
    window = theme.make(tk.Toplevel, parent, "window")
    window.title("HealthDesk · 办公活动与勿扰")
    window.resizable(False, False)
    body = ttk.Frame(window, padding=18)
    body.pack(fill="both", expand=True)
    ttk.Label(body, text="办公活动与勿扰", font=("Microsoft YaHei UI", 14, "bold")).pack(anchor="w")
    status = tk.StringVar(master=window)
    ttk.Label(body, textvariable=status, style="Status.TLabel", width=62).pack(anchor="w", pady=(6, 12))

    enabled = tk.BooleanVar(master=window, value=prefs["enabled"])
    ttk.Checkbutton(body, variable=enabled, text="启用本地桌面活动判断").pack(anchor="w")
    ttk.Label(body, text="此开关只管理 HealthDesk。ActivityWatch 的采集需在其托盘中单独管理。",
              style="Muted.TLabel", wraplength=510).pack(anchor="w", pady=(3, 10))
    grid = ttk.Frame(body)
    grid.pack(fill="x")
    choices = {}
    for index, (key, name) in enumerate(CATEGORIES.items()):
        row, column = divmod(index, 2)
        ttk.Label(grid, text=name).grid(row=row, column=column * 2, sticky="w", padx=(0, 10))
        choices[key] = tk.StringVar(master=window, value=LEVELS[prefs["levels"][key]])
        ttk.Combobox(grid, width=13, state="readonly", textvariable=choices[key],
                     values=tuple(LEVELS.values())).grid(row=row, column=column*2+1, padx=(0, 20), pady=4)
    delay = ttk.Frame(body)
    delay.pack(anchor="w", pady=(12, 6))
    ttk.Label(delay, text="恢复可提醒活动后，等待稳定").pack(side="left")
    seconds = tk.StringVar(master=window, value=str(prefs["settle_seconds"]))
    ttk.Entry(delay, width=6, textvariable=seconds).pack(side="left", padx=8)
    ttk.Label(delay, text="秒再复核（0–600）").pack(side="left")
    ttk.Label(body, style="Muted.TLabel", wraplength=510,
              text="两种限制都会暂缓主动提醒和屏幕守护。“等切换”恢复时最多等 15 秒，“勿扰”等待完整稳定期。"
                   "会议应用仅指前台类别。参会、共享或手动勿扰优先，手动开关在桌宠健康菜单中。").pack(anchor="w")
    footer = ttk.Frame(body)
    footer.pack(fill="x", pady=(14, 0))
    feedback = tk.StringVar(master=window)
    ttk.Label(footer, textvariable=feedback, style="Error.TLabel").pack(side="left")

    def save():
        try:
            duration = int(seconds.get())
            if not 0 <= duration <= 600:
                raise ValueError()
        except ValueError:
            feedback.set("请输入 0 到 600 之间的整数秒数。")
            return
        keys = {label: key for key, label in LEVELS.items()}
        try:
            update_preferences(enabled=enabled.get(), settle_seconds=duration,
                               levels={key: keys[item.get()] for key, item in choices.items()})
        except (ValueError, OSError, sqlite3.Error):
            feedback.set("无法保存设置，请检查本地配置。")
            return
        window.destroy()

    ttk.Button(footer, text="保存", style="Primary.TButton", command=save).pack(side="right")
    ttk.Button(footer, text="取消", command=window.destroy).pack(side="right", padx=8)

    def refresh():
        status.set(status_label(desktop_summary()))
        window.after(1000, refresh)

    refresh()
    return window
