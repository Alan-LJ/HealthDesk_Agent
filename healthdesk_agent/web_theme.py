"""Shared, inline-only theme for the collector upload page and offline HealthDesk pages."""
from __future__ import annotations

import json
import re
from pathlib import Path

if __package__:
    from .ui_theme import PALETTES, THEMES
else:  # the offline document builder has no application dependencies
    from ui_theme import PALETTES, THEMES

ASSETS = Path(__file__).parent / "assets"
_SECTIONS = re.split(r"/\* @(\w+) \*/", (ASSETS / "ui_theme.css").read_text(encoding="utf-8"))
SHEETS = dict(zip(_SECTIONS[1::2], _SECTIONS[2::2]))
SCHEDULE = (ASSETS / "ui_schedule.js").read_text(encoding="utf-8")
SCRIPT = (ASSETS / "ui_theme.js").read_text(encoding="utf-8").replace("/*__SCHEDULE__*/", SCHEDULE)
BEGIN = "<!-- HealthDesk theme begin -->"
END = "<!-- HealthDesk theme end -->"


def _tokens(scope: str, *, samples=False) -> str:
    rules = []
    for theme, colors in PALETTES.items():
        dark = theme == "night"
        entries = dict(colors)
        if samples:
            entries = {k: colors[k] for k in ("brand", "on", "bg", "ink", "line", "card")}
        else:
            entries.update(copper="#FFAD72" if dark else "#A74B1E",
                           screen="#425E84" if dark else colors["header"])
        tokens = "".join(f"--{key}:{value};" for key, value in entries.items())
        default = scope + ":not([data-hda-theme])," if theme == "sage" and not samples else ""
        scheme = "dark" if dark else "light"
        rules.append(f'{default}{scope}[data-hda-theme="{theme}"]{{{tokens}color-scheme:{scheme}}}')
    return "\n".join(rules)


def theme_markup(page: str) -> str:
    if page == "replay":
        # This fragment also runs inside another page. Leave the host's scheme alone.
        scope = "#hda-office-context"
        variables = SHEETS["common"].split("body{", 1)[0].replace(":root", scope)
        scoped = re.sub(r"([^{}]+)\{", lambda m: scope + " :is(" + m[1].strip() + "){", SHEETS[page])
        # A directly opened fragment has no page shell. Extend only its backdrop
        # to the rest of the viewport, without moving the existing selector.
        backdrop = "".join(
            f'body:has(> {scope}[data-hda-theme="{name}"]:only-child){{background:{p["bg"]}}}'
            for name, p in PALETTES.items()
        )
        css = (_tokens(scope) + variables + backdrop +
               scope + "{background:var(--haze) var(--bg);color:var(--ink)}" + scoped)
    else:
        css = _tokens(":root") + SHEETS["common"] + SHEETS[page]
    code = SCRIPT.replace("__HDA_NAMES__", json.dumps(THEMES, ensure_ascii=False))
    code = code.replace("__HDA_SWATCHES__", _tokens("[data-choice]", samples=True))
    encoding = '<meta charset="utf-8">' if page == "replay" else ""
    return f'{BEGIN}{encoding}\n<style media="screen">\n{css}\n</style>\n<script>\n{code}\n</script>\n{END}'


def without_theme(document: str) -> str:
    before, marker, rest = document.partition(BEGIN)
    if not marker:
        return document
    _, end, after = rest.partition(END)
    if not end:
        raise ValueError("Missing end of HealthDesk theme block")
    return before + after


def apply_theme(document: str, page: str) -> str:
    original = without_theme(document)
    anchor = '<div id="hda-office-context">' if page == "replay" else "</style>"
    start, marker, rest = original.partition(anchor)
    if not marker:
        raise ValueError(f"Missing insertion point for {page}")
    return start + marker + theme_markup(page) + rest
