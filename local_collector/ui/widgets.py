"""Reusable Qt widgets and background-function runner."""

from __future__ import annotations

import traceback
from collections.abc import Callable
from typing import Any

from PySide6.QtCore import QObject, QRunnable, Signal, Slot
from PySide6.QtWidgets import QFrame, QLabel, QSizePolicy, QVBoxLayout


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
            return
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
    ) -> None:
        super().__init__(parent)
        self.setObjectName("heroStatCard" if emphasis else "statCard")
        self.setMinimumHeight(176 if emphasis else 82)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16 if emphasis else 12, 12 if emphasis else 9, 16 if emphasis else 12, 12 if emphasis else 9)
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
