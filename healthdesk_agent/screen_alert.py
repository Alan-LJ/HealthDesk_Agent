"""Short, non-activating desktop feedback shared by screen guard and the pet."""
from __future__ import annotations

import math
import time

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QColor, QPainter
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget

from .desktop_usage import NOTICE_GROUPS
from .screen_guard import POPUP_SECONDS, RISK_KINDS, TINT_SECONDS
from .ui_theme import PALETTES, ThemeManager


RISK_DETAILS = {
    "posture_low_sustained": "坐姿评分持续偏低，请调整坐姿",
    "screen_distance_too_close_sustained": "离屏幕太近，请稍微坐远一些",
    "heart_rate_attention": "心率读数超出设定范围",
    "wellness_break_priority": "综合评估提示需要休息",
    "environment_attention": "温度或湿度超出舒适范围",
}
_FLAGS = (Qt.WindowType.Tool | Qt.WindowType.FramelessWindowHint
          | Qt.WindowType.WindowStaysOnTopHint | Qt.WindowType.WindowDoesNotAcceptFocus)


class RiskNotice(QWidget):
    """A separate clickable window keeps the full-screen surface input-transparent."""

    def __init__(self, dismiss):
        super().__init__(None, _FLAGS)
        self.setWindowTitle("HealthDesk · 风险提醒")
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.theme = ThemeManager()
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        card = QFrame()
        card.setObjectName("notice")
        layout.addWidget(card)
        row = QHBoxLayout(card)
        row.setContentsMargins(18, 14, 14, 14)
        row.setSpacing(18)
        body = QVBoxLayout()
        body.setSpacing(5)
        self.title = QLabel()
        self.title.setObjectName("risk")
        self.detail = QLabel()
        for label in (self.title, self.detail):
            label.setTextFormat(Qt.TextFormat.PlainText)
            body.addWidget(label)
        row.addLayout(body, 1)
        self.dismiss_button = QPushButton("关闭本次")
        self.dismiss_button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.dismiss_button.clicked.connect(dismiss)
        row.addWidget(self.dismiss_button)

    def present(self, screen, details):
        p = PALETTES[self.theme.current()]
        self.setStyleSheet("""
            QFrame#notice { background: %(card)s; border: 1px solid %(line)s;
                border-radius: 12px; }
            QLabel, QPushButton { font-family: 'Microsoft YaHei UI'; font-size: 14px;
                background: transparent; color: %(ink)s; }
            QLabel#risk { font-size: 18px; font-weight: 600; }
            QPushButton { background: %(soft)s; color: %(hover)s; border: 1px solid %(line)s;
                border-radius: 7px; padding: 8px 12px; }
            QPushButton:hover { background: %(brand)s; color: %(on)s; }
        """ % p)
        self.title.setText(" · ".join(dict.fromkeys(RISK_KINDS[k] for k in details)))
        self.detail.setText("　".join(details.values()))
        rect = screen.availableGeometry()
        self.setFixedWidth(min(406, max(220, rect.width()-32)))
        self.detail.setWordWrap(True)
        self.adjustSize()
        self.move(max(rect.left(), rect.right()-self.width()-22), rect.top()+24)
        self.show()
        self.raise_()


class PinkOverlay(QWidget):
    """Expire from elapsed wall time, even if the next measurement never arrives."""

    def __init__(self, screen, *, clock=time.monotonic, on_notice=None):
        super().__init__(None, _FLAGS | Qt.WindowType.WindowTransparentForInput)
        # The local full-screen detector uses this title to ignore our own tint.
        self.setWindowTitle("HealthDesk D3 Overlay")
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setGeometry(screen.geometry())
        self.clock = clock
        self.on_notice = on_notice
        self._counted = set()
        self.alpha = 0.
        self.tint_until = self.popup_until = 0.
        self.details = {}
        self.popup = RiskNotice(self.dismiss)
        self.timer = QTimer(self)
        self.timer.setTimerType(Qt.TimerType.PreciseTimer)
        self.timer.setSingleShot(True)
        self.timer.timeout.connect(self.expire)

    @property
    def active(self):
        return bool(self.tint_until or self.popup_until)

    def notify(self, kind, alpha=.10):
        self.present(alpha, {kind: RISK_DETAILS[kind]})

    def present(self, alpha, details, *, assessment=False):
        self.expire()
        now = self.clock()
        # No refresh can extend an existing deadline. A distinct cause arriving
        # after the popup closed can still be explained without prolonging pink.
        fresh = details.keys() - self.details.keys()
        if not self.tint_until:
            self.tint_until = now + TINT_SECONDS
        if not self.popup_until and fresh:
            self.popup_until = now + POPUP_SECONDS
            self.details.clear()
            self._counted.clear()
        if assessment:
            # New measurements supersede both previous camera readings.
            self.details.pop("posture_low_sustained", None)
            self.details.pop("screen_distance_too_close_sustained", None)
        self.details.update(details)
        self.alpha = min(.30, max(self.alpha, alpha))
        self.show()
        self.update()
        self._schedule(now)
        if self.popup_until:
            self.popup.present(self.screen(), self.details)
            if self.on_notice:
                # Merging a risk into a visible popup must not count the old rows again.
                new = {k for k in details if k in NOTICE_GROUPS and NOTICE_GROUPS[k] not in self._counted}
                if new:
                    self._counted.update(NOTICE_GROUPS[k] for k in new)
                    self.on_notice(new)

    def _schedule(self, now):
        deadline = min(t for t in (self.popup_until, self.tint_until) if t)
        self.timer.start(max(1, math.ceil((deadline-now)*1000)))

    def expire(self):
        if not self.active:
            return
        now = self.clock()
        if self.tint_until and now >= self.tint_until:
            self.alpha = self.tint_until = 0.
            self.hide()
        if self.popup_until and now >= self.popup_until:
            self.popup_until = 0.
            self.popup.hide()
        if not self.active:
            self.dismiss()
        elif not self.timer.isActive():
            self._schedule(now)

    def dismiss(self):
        self.timer.stop()
        self.alpha = self.tint_until = self.popup_until = 0.
        self.details.clear()
        self._counted.clear()
        self.popup.hide()
        self.hide()

    def closeEvent(self, event):
        self.dismiss()
        self.popup.close()
        super().closeEvent(event)

    def paintEvent(self, event):
        painter = QPainter(self)
        color = QColor("#ff398d")
        color.setAlphaF(self.alpha)
        painter.fillRect(self.rect(), color)
        painter.end()
