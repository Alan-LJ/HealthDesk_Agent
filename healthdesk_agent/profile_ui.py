"""Tkinter profile editor used for first-run onboarding and manual updates."""

from __future__ import annotations

import threading
import tkinter as tk
from collections.abc import Callable
from dataclasses import replace
from typing import Any
from tkinter import messagebox, ttk

from .pet_characters import CHARACTERS
from .tk_theme import TkTheme
from .user_profile import (
    DEFAULT_PET_NAME,
    DEFAULT_STYLE_DESCRIPTION,
    UserProfile,
    UserProfileStore,
    default_profile,
    generate_profile,
    normalize_pet_name,
    normalize_style_description,
)


def _preview_text(profile: UserProfile) -> str:
    profile = profile.effective()
    return "\n\n".join(
        (
            f"生效名称：{profile.pet_name}",
            f"生成方式：{profile.generation_note}",
            f"改写后的风格：\n{profile.rewritten_style}",
            f"示例开场：\n{profile.sample_greeting}",
            f"最终驱动 Prompt：\n{profile.system_prompt}",
        )
    )


def show_profile_editor(
    parent: tk.Misc,
    profile: UserProfile,
    config: dict[str, Any],
    store: UserProfileStore,
    on_applied: Callable[[UserProfile], None],
    *,
    first_run: bool = False,
) -> tk.Toplevel:
    """Open a single profile editor and apply only reviewed persona output."""

    theme = TkTheme.for_window(parent)
    active = profile.effective()
    character_id = active.character_id
    character = CHARACTERS[character_id]
    window = theme.make(tk.Toplevel, parent, "window")
    window.title("首次设置 HealthDesk 桌宠" if first_run else "用户资料与桌宠风格")
    window.geometry("720x690")
    window.minsize(640, 600)
    window.attributes("-topmost", True)
    if not first_run:
        window.transient(parent)

    shell = ttk.Frame(window, padding=20)
    shell.pack(fill="both", expand=True)
    ttk.Label(
        shell,
        text="欢迎设置你的 HealthDesk 桌宠" if first_run else "用户资料与桌宠风格",
        font=("Microsoft YaHei UI", 16, "bold"),
    ).pack(anchor="w")
    ttk.Label(
        shell,
        text=(
            f"当前形象为{character.name}。名字保留“{DEFAULT_PET_NAME}”时随形象更名，"
            "默认风格也会随形象变化。自定义的名字和风格会一直保留。"
            "可用“恢复默认”重新跟随当前形象。"
        ),
        style="Muted.TLabel",
        wraplength=650,
    ).pack(anchor="w", pady=(4, 16))

    form = ttk.Frame(shell)
    form.pack(fill="x")
    form.columnconfigure(1, weight=1)
    ttk.Label(form, text="桌宠名字").grid(row=0, column=0, sticky="nw", pady=6)
    name_var = tk.StringVar(value=profile.pet_name)
    name_entry = ttk.Entry(form, textvariable=name_var)
    name_entry.grid(row=0, column=1, sticky="ew", padx=(16, 0), pady=6)

    ttk.Label(form, text="对话风格").grid(row=1, column=0, sticky="nw", pady=6)
    style_text = theme.make(
        tk.Text, form, "editor",
        height=5,
        wrap="word",
        font=("Microsoft YaHei UI", 10),
        relief="solid",
        borderwidth=1,
    )
    style_text.insert("1.0", profile.style_description)
    style_text.grid(row=1, column=1, sticky="ew", padx=(16, 0), pady=6)
    ttk.Label(
        form,
        text="示例：温柔简洁，像可靠的朋友；偶尔幽默，不说教，少用 Emoji。",
        style="Muted.TLabel",
        wraplength=540,
    ).grid(row=2, column=1, sticky="w", padx=(16, 0), pady=(0, 10))

    status_var = tk.StringVar(value=active.generation_note)
    ttk.Label(shell, textvariable=status_var, style="Status.TLabel").pack(
        anchor="w", pady=(8, 6)
    )
    preview = theme.make(
        tk.Text, shell, "profile",
        height=18,
        wrap="word",
        font=("Microsoft YaHei UI", 9),
        relief="solid",
        borderwidth=1,
        padx=10,
        pady=10,
    )
    preview.pack(fill="both", expand=True)

    candidate: dict[str, Any] = {
        "profile": profile,
        "source": (profile.pet_name, profile.style_description),
    }

    def render(value: UserProfile) -> None:
        preview.configure(state="normal")
        preview.delete("1.0", "end")
        preview.insert("1.0", _preview_text(value))
        preview.configure(state="disabled")

    render(profile)

    footer = ttk.Frame(shell)
    footer.pack(fill="x", pady=(14, 0))
    generate_button = ttk.Button(footer, text="生成并预览")
    save_button = ttk.Button(footer, text="保存并启用", style="Primary.TButton")

    def inputs() -> tuple[str, str]:
        return (
            normalize_pet_name(name_var.get()),
            normalize_style_description(style_text.get("1.0", "end")),
        )

    def finish_generation(
        value: UserProfile | None,
        source: tuple[str, str],
        error: Exception | None,
    ) -> None:
        if not window.winfo_exists():
            return
        generate_button.configure(state="normal")
        if error is not None or value is None:
            status_var.set(f"无法生成：{error}")
            return
        value = replace(value, character_id=character_id)
        candidate["profile"] = value
        candidate["source"] = source
        status_var.set(value.effective().generation_note)
        render(value)
        save_button.configure(state="normal")

    def generate() -> None:
        try:
            source = inputs()
        except ValueError as exc:
            messagebox.showerror("资料不完整", str(exc), parent=window)
            return
        generate_button.configure(state="disabled")
        save_button.configure(state="disabled")
        status_var.set("正在整理对话风格…")

        def work() -> None:
            try:
                value = generate_profile(*source, config=config)
                window.after(
                    0,
                    lambda generated=value, generated_from=source: finish_generation(
                        generated, generated_from, None
                    ),
                )
            except Exception as exc:  # Defensive UI boundary.
                window.after(
                    0,
                    lambda generated_from=source, error=exc: finish_generation(
                        None, generated_from, error
                    ),
                )

        threading.Thread(target=work, name="profile-persona-generation", daemon=True).start()

    def restore_default() -> None:
        value = replace(default_profile(note="已恢复内置默认资料"), character_id=character_id)
        name_var.set(DEFAULT_PET_NAME)
        style_text.delete("1.0", "end")
        style_text.insert("1.0", DEFAULT_STYLE_DESCRIPTION)
        candidate["profile"] = value
        candidate["source"] = (value.pet_name, value.style_description)
        status_var.set(value.generation_note)
        render(value)
        save_button.configure(state="normal")

    def save() -> None:
        try:
            source = inputs()
        except ValueError as exc:
            messagebox.showerror("资料不完整", str(exc), parent=window)
            return
        if source != candidate["source"]:
            messagebox.showinfo(
                "请先生成预览",
                "名称或风格描述已经改变，请重新生成并确认预览。",
                parent=window,
            )
            return
        value = candidate["profile"]
        try:
            store.save(value)
        except OSError as exc:
            messagebox.showerror("保存失败", f"无法保存本地用户资料：{exc}", parent=window)
            return
        window.destroy()
        on_applied(value)

    def close() -> None:
        if not first_run:
            window.destroy()
            return
        if messagebox.askyesno(
            "使用默认资料？",
            f"首次设置尚未保存。是否先使用默认桌宠“{character.name}”进入应用？",
            parent=window,
        ):
            value = replace(default_profile(note="首次启动暂时使用默认资料"), character_id=character_id)
            try:
                store.save(value)
            except OSError as exc:
                messagebox.showerror("保存失败", str(exc), parent=window)
                return
            window.destroy()
            on_applied(value)

    ttk.Button(footer, text="恢复默认", command=restore_default).pack(side="left")
    if not first_run:
        ttk.Button(footer, text="取消", command=close).pack(side="right")
    save_button.configure(command=save)
    save_button.pack(side="right", padx=(8, 0))
    generate_button.configure(command=generate)
    generate_button.pack(side="right", padx=(8, 0))

    ttk.Label(
        shell,
        text=(
            "隐私说明：仅在配置了模型接口时发送桌宠名字和风格描述；"
            "健康记录、传感器数据和 API Key 不会用于人格生成。"
        ),
        style="Muted.TLabel",
        wraplength=650,
    ).pack(anchor="w", pady=(10, 0))

    window.protocol("WM_DELETE_WINDOW", close)
    window.grab_set()
    window.lift()
    name_entry.focus_set()
    return window
