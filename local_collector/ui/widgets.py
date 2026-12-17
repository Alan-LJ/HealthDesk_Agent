"""Reusable Qt widgets and background-function runner."""

from __future__ import annotations

import traceback
from collections import deque
from collections.abc import Callable, Sequence
from typing import Any

from PySide6.QtCore import QObject, QPointF, QRunnable, Qt, QTimer, Signal, Slot
from PySide6.QtGui import QColor, QPainter, QPen, QPolygonF
from PySide6.QtWidgets import QFrame, QLabel, QSizePolicy, QVBoxLayout, QWidget

from healthdesk_agent.ui_theme import PALETTES


class WorkerSignals(QObject):
    result = Signal(object)
    error = Signal(str)
    finished = Signal()


class FunctionWorker(QRunnable):
    def __init__(self, function: Callable[[], Any]) -> None:
        super().__init__()
        self.function = function
        self.signals = WorkerSignals()

    @Slot()
    def run(self) -> None:
        try:
            result = self.function()
        except Exception as exc:
            try:
                self.signals.error.emit(f"{exc}\n{traceback.format_exc()}")
            except RuntimeError:
                # The application may have closed while a hardware operation was ending.
                pass
        else:
            try:
                self.signals.result.emit(result)
            except RuntimeError:
                pass
        finally:
            try:
                self.signals.finished.emit()
            except RuntimeError:
                pass


class StatCard(QFrame):
    def __init__(
        self,
        title: str,
        value: str = "—",
        suffix: str = "",
        parent=None,
        *,
        emphasis: bool = False,
        compact: bool = False,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("heroStatCard" if emphasis else "statCard")
        if compact:
            self.setMinimumHeight(112 if emphasis else 70)
        else:
            self.setMinimumHeight(176 if emphasis else 82)
        layout = QVBoxLayout(self)
        if compact:
            layout.setContentsMargins(10, 7, 10, 7)
        else:
            layout.setContentsMargins(
                16 if emphasis else 12,
                12 if emphasis else 9,
                16 if emphasis else 12,
                12 if emphasis else 9,
            )
        layout.setSpacing(4)
        title_label = QLabel(title)
        title_label.setObjectName("statTitle")
        self.value_label = QLabel(value)
        self.value_label.setObjectName("statValue")
        self.value_label.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        self.suffix_label = QLabel(suffix)
        self.suffix_label.setObjectName("statSuffix")
        self.suffix_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        layout.addWidget(title_label)
        layout.addWidget(self.value_label, 1)
        layout.addWidget(self.suffix_label)
        self.value_label.setToolTip(value)
        self.suffix_label.setToolTip(suffix)

    def set_value(self, value: Any, suffix: str | None = None) -> None:
        display_value = "—" if value is None else str(value)
        self.value_label.setText(display_value)
        self.value_label.setToolTip(display_value)
        if suffix is not None:
            self.suffix_label.setText(suffix)
            self.suffix_label.setToolTip(suffix)


class PpgWaveformWidget(QWidget):
    """Low-overhead rolling preview for Polar's three raw PPG channels.

    Each channel is centered and scaled inside its own lane. The view is meant
    for signal-shape and connection inspection; it deliberately does not imply
    that amplitudes are calibrated or comparable between channels.
    """

    _COLORS = (QColor("#0369a1"), QColor("#b45309"), QColor("#7c3aed"))
    _NIGHT_COLORS = (QColor("#76c9fb"), QColor("#ffbe72"), QColor("#bea1ff"))
    _LINE_STYLES = (Qt.PenStyle.SolidLine, Qt.PenStyle.DashLine, Qt.PenStyle.DotLine)

    def __init__(self, parent=None, *, window_seconds: int = 8) -> None:
        super().__init__(parent)
        self.window_seconds = max(2, int(window_seconds))
        self._sample_rate_hz = 55
        self._channels: list[deque[int]] = []
        self._reset_buffers()
        self._paused = False
        self._theme = {"card": "#f8fcff", "line": "#d7e7ef", "muted": "#64748b"}
        self._traces = self._COLORS
        self._dirty = True
        self._empty_message = "启动“原始 PPG”数据流后显示波形；标准心率服务仅提供 BPM。"
        # This is an auxiliary preview below the primary sensor metrics. Keep
        # the compact state useful without forcing the whole lower panel tall.
        self.setMinimumHeight(60)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.setAccessibleName("PPG 三通道实时波形")
        self.setAccessibleDescription("显示最近八秒 Polar Verity Sense 原始 PPG；三个通道分别归一化")

        # BLE callbacks may arrive more frequently than the display needs. The
        # storage path remains independent; cap only preview repaints to 20 FPS
        # so UI work cannot starve the event loop or delay notifications.
        self._paint_timer = QTimer(self)
        self._paint_timer.setInterval(50)
        self._paint_timer.timeout.connect(self._repaint_if_needed)
        self._paint_timer.start()

    def set_theme(self, name: str) -> None:
        self._theme = PALETTES[name]
        self._traces = self._NIGHT_COLORS if name == "night" else self._COLORS
        self.update()

    @property
    def sample_rate_hz(self) -> int:
        return self._sample_rate_hz

    @property
    def sample_count(self) -> int:
        return len(self._channels[0]) if self._channels else 0

    @property
    def current_values(self) -> tuple[int, ...]:
        return tuple(values[-1] for values in self._channels if values)

    @property
    def paused(self) -> bool:
        return self._paused

    def _reset_buffers(self) -> None:
        limit = max(2, self._sample_rate_hz * self.window_seconds)
        self._channels = [deque(maxlen=limit) for _ in range(3)]

    def append_samples(self, samples: Sequence[Sequence[int]], sample_rate_hz: int) -> None:
        """Append sample-major rows such as ``[[ch1, ch2, ch3], ...]``."""

        if self._paused or not samples:
            return
        normalized_rate = max(1, int(sample_rate_hz))
        if normalized_rate != self._sample_rate_hz:
            self._sample_rate_hz = normalized_rate
            self._reset_buffers()
        appended = False
        for sample in samples:
            if len(sample) < 3:
                continue
            for channel_index in range(3):
                self._channels[channel_index].append(int(sample[channel_index]))
            appended = True
        if appended:
            self._empty_message = ""
            self._dirty = True

    def clear(self, message: str = "等待下一帧原始 PPG 数据…") -> None:
        self._reset_buffers()
        self._empty_message = message
        self._dirty = True
        self.update()

    def set_paused(self, paused: bool) -> None:
        self._paused = bool(paused)
        self._dirty = True
        self.update()

    @Slot()
    def _repaint_if_needed(self) -> None:
        if self._dirty:
            self._dirty = False
            self.update()

    def paintEvent(self, _event) -> None:  # noqa: N802 - Qt virtual method
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.fillRect(self.rect(), QColor(self._theme["card"]))

        width = self.width()
        height = self.height()
        compact = height < 140
        left = 50 if compact else 58
        top = 20 if compact else 28
        right = 10 if compact else 14
        bottom = 14 if compact else 22
        plot_width = max(1, width - left - right)
        plot_height = max(1, height - top - bottom)

        painter.setPen(QPen(QColor(self._theme["line"]), 1))
        for second in range(self.window_seconds + 1):
            x = left + plot_width * second / self.window_seconds
            painter.drawLine(int(x), top, int(x), top + plot_height)
        for lane in range(4):
            y = top + plot_height * lane / 3
            painter.drawLine(left, int(y), left + plot_width, int(y))

        painter.setPen(QColor(self._theme["muted"]))
        painter.drawText(left, height - 3, f"-{self.window_seconds} s")
        painter.drawText(left + plot_width - 20, height - 3, "0 s")
        status = "已暂停" if self._paused else f"{self._sample_rate_hz} Hz · {self.window_seconds} 秒窗口"
        painter.drawText(left, 15 if compact else 18, status)
        if not compact:
            painter.drawText(width - 235, 18, "各通道独立归一化 · 仅作波形预览")

        if not self.sample_count:
            painter.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, self._empty_message)
            return

        for channel_index, channel_buffer in enumerate(self._channels):
            values = list(channel_buffer)
            if not values:
                continue
            low, high = min(values), max(values)
            span = max(1, high - low)
            lane_top = top + plot_height * channel_index / 3
            lane_height = plot_height / 3
            lane_padding = 4 if compact else 9
            usable_height = max(1.0, lane_height - lane_padding * 2)
            count = len(values)
            points = QPolygonF()
            for sample_index, value in enumerate(values):
                x = left + (sample_index / max(1, count - 1)) * plot_width
                normalized = (value - low) / span
                y = lane_top + lane_padding + (1.0 - normalized) * usable_height
                points.append(QPointF(x, y))

            pen = QPen(self._traces[channel_index], 1.6, self._LINE_STYLES[channel_index])
            pen.setCosmetic(True)
            painter.setPen(pen)
            painter.drawPolyline(points)
            painter.setPen(self._traces[channel_index])
            painter.drawText(7, int(lane_top + (13 if compact else 18)), f"CH{channel_index + 1}")
            if not compact:
                painter.setPen(QColor(self._theme["muted"]))
                painter.drawText(7, int(lane_top + 34), str(values[-1]))


class EventBridge(QObject):
    ble_devices = Signal(object)
    ble_gatt = Signal(object)
    packet = Signal(object)
    polar = Signal(object)
    trend = Signal(object)
    environment = Signal(object)
    ppg_frame = Signal(object)
    polar_stream_status = Signal(object)
    ble_connections = Signal(object)
    received_file = Signal(object)
    sensor_sample = Signal(object)
    status = Signal(object)
    error = Signal(str)
    agent_status = Signal(bool, str)
