"""Live, window-local themes for the collector and the standalone Qt tools."""

from __future__ import annotations

from collections.abc import Callable
from string import Template

from PySide6.QtCore import QObject, Qt, QTimer
from PySide6.QtGui import QAction, QKeySequence, QShortcut
from PySide6.QtWidgets import QMenu, QWidget

if __package__:
    from .ui_theme import PALETTES, THEMES, ThemeManager, next_check_ms
else:  # The offline replay and calibration scripts also run without the API package.
    from ui_theme import PALETTES, THEMES, ThemeManager, next_check_ms


_MENU_STYLE = Template("""
QMenu { background: $card; color: $ink; border: 1px solid $line; }
QMenu::item { padding: 6px 24px; }
QMenu::item:selected { background: $brand; color: $on; }
QMenu::separator { height: 1px; background: $line; }
""")


class QtTheme(QObject):
    """Track the shared preference without rebuilding a window or replacing its actions."""

    def __init__(
        self,
        window: QWidget,
        apply: Callable[[str], None],
        *,
        can_open: Callable[[], bool] | None = None,
    ) -> None:
        super().__init__(window)
        self.manager = ThemeManager()
        self.name: str | None = None
        self._apply = apply
        self._can_open = can_open
        self.menu = QMenu(window)
        self.actions = {}
        for name, title in [(None, "自动（07:00 林间薄荷 · 19:00 极夜星河）"), *THEMES.items()]:
            action = self.menu.addAction(title)
            action.setData(name)
            action.setCheckable(True)
            self.actions[name] = action
            if name is None:
                self.menu.addSeparator()
        self.menu.triggered.connect(self._selected)
        self.menu.aboutToShow.connect(self._mark_selection)
        self.shortcut = QShortcut(QKeySequence("Ctrl+Shift+T"), window)
        self.shortcut.setAutoRepeat(False)
        self.shortcut.activated.connect(self.show_menu)
        self.timer = QTimer(self)
        self.timer.setSingleShot(True)
        self.timer.setTimerType(Qt.TimerType.PreciseTimer)
        self.timer.timeout.connect(self.refresh)
        self.refresh()

    def show_menu(self) -> None:
        if self._can_open is not None and not self._can_open():
            return
        self.refresh()
        window = self.parent()
        self.menu.popup(window.mapToGlobal(window.rect().center()))

    def _mark_selection(self) -> None:
        selected = self.manager.manual()
        for name, action in self.actions.items():
            action.setChecked(name == selected)

    def _selected(self, action: QAction) -> None:
        self.manager.select(action.data())
        self.refresh()

    def refresh(self) -> None:
        name = self.manager.current()
        if name != self.name:
            self._apply(name)
            self.menu.setStyleSheet(_MENU_STYLE.substitute(PALETTES[name]))
            self.name = name
        if self.menu.isVisible():
            self._mark_selection()
        self.timer.start(next_check_ms())
