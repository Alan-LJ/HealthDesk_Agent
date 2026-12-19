"""Color-only updates for the Tk pet, including already open dialogs."""

from __future__ import annotations

import tkinter as tk
from tkinter import ttk
from typing import TypeVar
from weakref import WeakKeyDictionary

if __package__:
    from .ui_theme import PALETTES, THEMES, ThemeManager, next_check_ms
else:  # Standalone key dialog runs without the Agent dependencies.
    from ui_theme import PALETTES, THEMES, ThemeManager, next_check_ms


_Widget = TypeVar("_Widget", bound=tk.Misc)
_INPUT = dict(bg="card", fg="ink", insertbackground="ink",
              selectbackground="brand", selectforeground="on")
# The role belongs to the widget, independent of the currently active palette.
_COLORS = {
    "window": dict(bg="bg"),
    "header": dict(bg="header"),
    "title": dict(bg="header", fg="#ffffff"),
    "subtitle": dict(bg="header", fg="sub"),
    "status": dict(bg="bg", fg="hover"),
    "muted": dict(bg="bg", fg="muted"),
    "text": dict(bg="bg", fg="ink"),
    "card": dict(bg="card", highlightbackground="line"),
    "caption": dict(bg="card", fg="muted"),
    "metric": dict(bg="card", fg="ink"),
    "strip": dict(bg="soft"),
    "strip_title": dict(bg="soft", fg="ink"),
    "strip_detail": dict(bg="soft", fg="muted"),
    "preview": dict(bg="well", fg="sub"),
    "bubble": dict(bg="card", highlightbackground="accent"),
    "menu": dict(bg="card", fg="ink", activebackground="brand",
                 activeforeground="on", disabledforeground="muted", selectcolor="brand"),
    "secondary": dict(bg="soft", fg="ink", activebackground="tint", activeforeground="ink"),
    "primary": dict(bg="brand", fg="on", activebackground="hover",
                    activeforeground="on", disabledforeground="on"),
    "refresh": dict(bg="glow", fg="well", activebackground="accent",
                    activeforeground="well", disabledforeground="well"),
    "composer": dict(bg="bg", highlightbackground="line"),
    "entry": dict(**_INPUT, highlightbackground="line", highlightcolor="brand",
                  disabledbackground="soft", disabledforeground="muted"),
    "message": _INPUT,
    "editor": _INPUT,
    "profile": {**_INPUT, "bg": "soft"},
}


def _strip_native_fills(layout):
    """Keep every edit and focus element, omitting the opaque Windows fill."""
    for element, options in layout:
        if "children" in options:
            options["children"] = list(_strip_native_fills(options["children"]))
        if element in {"Entry.background", "Combobox.background"}:
            yield from options.get("children", [])
        else:
            yield element, options


def _colorable_elements(style: ttk.Style) -> None:
    """Only replace Vista's hard-coded native paint surfaces, keeping its metrics."""
    if style.theme_use() != "vista" or "clam" not in style.theme_names():
        return
    # Toplevel windows using the same interpreter share ttk elements.
    registered = set(style.element_names())
    for widget, element in (
        ("TButton", "Button.border"), ("TEntry", "Entry.field"),
        ("TCombobox", "Combobox.field"), ("TNotebook", "Notebook.client"),
        ("TNotebook.Tab", "Notebook.tab"),
    ):
        name = "HealthDesk." + element
        if name in registered:
            continue
        style.element_create(name, "from", "clam", element)
        layout = list(_strip_native_fills(style.layout(widget)))
        layout[0] = (name, layout[0][1])
        style.layout(widget, layout)
    # Compensate for the different insets of the painted edges just replaced.
    style.configure("TButton", padding=2, borderwidth=2)
    style.configure("TCombobox", padding=0)
    style.configure("TNotebook.Tab", padding=(1, 0, 1, 1))


def _paint_styles(style: ttk.Style, p: dict[str, str]) -> None:
    style.configure(".", background=p["bg"], foreground=p["ink"], focuscolor=p["brand"],
                    selectbackground=p["brand"], selectforeground=p["on"], insertcolor=p["ink"])
    style.map(".", foreground=[("disabled", p["muted"])])
    for label, color in (("Status", "hover"), ("Muted", "muted"), ("Error", "bad")):
        style.configure(label + ".TLabel", foreground=p[color])
    for control in ("TEntry", "TCombobox"):
        style.configure(control, fieldbackground=p["card"], bordercolor=p["line"],
                        lightcolor=p["card"], darkcolor=p["card"], arrowcolor=p["ink"])
        style.map(control, foreground=[("disabled", p["muted"]), ("!disabled", p["ink"])],
                  fieldbackground=[("disabled", p["soft"]), ("!disabled", p["card"])],
                  bordercolor=[("focus", p["brand"])], focusfill=[("readonly", p["card"])],
                  selectforeground=[("!focus", p["ink"]), ("focus", p["on"])],
                  selectbackground=[("!focus", p["card"]), ("focus", p["brand"])])
    for control in ("TNotebook.Tab", "TNotebook", "TButton", "Primary.TButton"):
        face = {"TNotebook": "bg", "Primary.TButton": "brand"}.get(control, "soft")
        style.configure(control, background=p[face], bordercolor=p["line"],
                        lightcolor=p[face], darkcolor=p[face])
    style.map("TNotebook.Tab", background=[("selected", p["card"]), ("active", p["tint"])],
              foreground=[("selected", p["hover"])])
    style.map("TButton", background=[("pressed", p["tint"]), ("active", p["card"])],
              bordercolor=[("focus", p["brand"]), ("active", p["brand"])])
    style.configure("Primary.TButton", foreground=p["on"], bordercolor=p["brand"])
    style.map("Primary.TButton", foreground=[("disabled", p["muted"]), ("!disabled", p["on"])],
              background=[("disabled", p["soft"]), ("active", p["hover"])],
              bordercolor=[("focus", p["ink"]), ("active", p["hover"])])


class TkTheme:
    """One scheduler per Tk root. Never rebuild widgets on a palette change."""

    def __init__(self, root: tk.Tk, manager: ThemeManager | None = None):
        self.root = root
        self.manager = manager or ThemeManager()
        self.style = ttk.Style(root)
        self.widgets: WeakKeyDictionary[tk.Misc, str] = WeakKeyDictionary()
        self.name = ""
        self.choice = tk.StringVar(master=root)
        self.menu: tk.Menu | None = None
        self._menu_state: tuple[str, str | None] | None = None
        _colorable_elements(self.style)
        self._poll()
        root._healthdesk_theme = self

    @classmethod
    def for_window(cls, window: tk.Misc) -> TkTheme:
        while window.master is not None:
            window = window.master
        return getattr(window, "_healthdesk_theme", None) or cls(window)

    def _paint(self, widget: tk.Misc, role: str) -> None:
        p = PALETTES[self.name]
        if role == "dock":
            widget.itemconfigure("dock", fill=p["brand"], outline=p["on"])
            return
        widget.configure(**{key: p.get(value, value) for key, value in _COLORS[role].items()})
        if role == "message":
            for tag, role_name in (("user", "hover"), ("assistant", "good"), ("error", "bad")):
                widget.tag_configure(tag, foreground=p[role_name])

    def paint(self, widget: _Widget, role: str) -> _Widget:
        self.widgets[widget] = role
        self._paint(widget, role)
        return widget

    def make(self, kind: type[_Widget], parent: tk.Misc, role: str, **options) -> _Widget:
        return self.paint(kind(parent, **options), role)

    def _poll(self) -> None:
        self.refresh()
        self.root.after(next_check_ms(), self._poll)

    def refresh(self) -> None:
        name = self.manager.current()
        if name != self.name:
            self.name = name
            palette = PALETTES[name]
            _paint_styles(self.style, palette)
            # Tk creates its own listbox the first time each combobox is opened.
            for option, key in (("background", "card"), ("foreground", "ink"),
                                ("selectBackground", "brand"), ("selectForeground", "on")):
                self.root.option_add("*TCombobox*Listbox." + option, palette[key])
            for widget, role in list(self.widgets.items()):
                if widget.winfo_exists():
                    self._paint(widget, role)
        if self.menu:
            manual = self.manager.manual()
            if self._menu_state == (name, manual):
                return
            self._menu_state = (name, manual)
            self.choice.set(manual or "auto")
            mode = "手动" if manual else "自动"
            self.menu.entryconfigure(0, label=f"当前：{THEMES[name]} · {mode}")

    def _select(self) -> None:
        value = self.choice.get()
        self.manager.select(None if value == "auto" else value)
        self.refresh()

    def add_menu(self, parent: tk.Menu) -> None:
        self.menu = self.make(tk.Menu, parent, "menu", tearoff=False, postcommand=self.refresh)
        self.menu.add_command(label="当前主题", state="disabled")
        self.menu.add_separator()
        for key, name in THEMES.items():
            self.menu.add_radiobutton(label=name, variable=self.choice, value=key, command=self._select)
        self.menu.add_separator()
        self.menu.add_radiobutton(label="恢复自动（07:00 / 19:00）", value="auto",
                                  variable=self.choice, command=self._select)
        parent.add_cascade(label="界面主题", menu=self.menu)
        self.refresh()
