"""Masked local key entry with an explicit Paste button; clipboard access is user-triggered."""
from __future__ import annotations

import sys
import tkinter as tk
from pathlib import Path
from tkinter import simpledialog


class ArkKeyDialog(simpledialog.Dialog):
    def buttonbox(self):
        super().buttonbox()
        # The standalone connection check also runs without FastAPI or Qt.
        sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "healthdesk_agent"))
        try:
            from tk_theme import TkTheme
        finally:
            sys.path.pop(0)

        theme = TkTheme.for_window(self)
        theme.paint(self, "window")
        for frame in self.winfo_children():
            theme.paint(frame, "window")
            for control in frame.winfo_children():
                if isinstance(control, tk.Entry):
                    theme.paint(control, "entry")
                elif isinstance(control, tk.Button):
                    theme.paint(control, "primary" if control.cget("text") == "OK" else "secondary")
                elif isinstance(control, tk.Label):
                    theme.paint(control, "text")

    def body(self, master):
        self.attributes("-topmost", True)
        tk.Label(master, text="从火山方舟控制台复制 API Key，然后点击“粘贴密钥”或按 Ctrl+V。\n密钥仅用于本次运行，不写入文件。",
                 justify="left", wraplength=440).grid(row=0, column=0, columnspan=2, padx=12, pady=10, sticky="w")
        self.entry = tk.Entry(master, show="*", width=52, exportselection=False)
        self.entry.grid(row=1, column=0, padx=(12, 6), pady=6, sticky="ew")
        self.entry.bind("<Control-v>", self.paste_key)
        self.entry.bind("<Control-V>", self.paste_key)
        tk.Button(master, text="粘贴密钥", command=self.paste_key).grid(row=1, column=1, padx=(0, 12), pady=6)
        self.status = tk.StringVar(master=master, value="输入内容以星号显示；点击 OK 继续，Cancel 取消。")
        tk.Label(master, textvariable=self.status, justify="left", wraplength=440).grid(
            row=2, column=0, columnspan=2, padx=12, pady=(4, 10), sticky="w")
        return self.entry

    def paste_key(self, _event=None):
        try:
            value = self.clipboard_get().strip()
        except tk.TclError:
            self.status.set("剪贴板没有可读取的文本，请先复制 API Key。")
            return "break"
        if not value or not value.isascii() or not value.isprintable() or any(c.isspace() for c in value):
            self.status.set("剪贴板内容格式不符，请只复制密钥本身，不含引号、空格或说明文字。")
            return "break"
        self.entry.delete(0, "end")
        self.entry.insert(0, value)
        self.entry.focus_set()
        self.status.set("已粘贴密钥。点击 OK 开始连接验证。")
        return "break"

    def validate(self):
        if not self.entry.get().strip():
            self.status.set("请先粘贴或输入 API Key。")
            return False
        return True

    def apply(self):
        self.result = self.entry.get().strip()
        self.entry.delete(0, "end")

    def cancel(self, event=None):
        if hasattr(self, "entry"):
            self.entry.delete(0, "end")
        super().cancel(event)


def read_ark_key_dialog():
    try:
        root = tk.Tk()
    except tk.TclError:
        raise ValueError("无法创建密码输入窗口，请从本机桌面的 PowerShell 运行。") from None
    try:
        root.withdraw()
        dialog = ArkKeyDialog(root, title="火山方舟 · 豆包 API Key")
        if dialog.result is None:
            raise EOFError("key entry cancelled")
        return dialog.result
    finally:
        root.destroy()
