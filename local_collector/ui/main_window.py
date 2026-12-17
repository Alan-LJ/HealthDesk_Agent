"""PySide6 desktop UI for the four independent collection modes."""

from __future__ import annotations

import csv
import json
import logging
import os
import queue
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from string import Template
from typing import Any

from PySide6.QtCore import Qt, QThreadPool, QTimer, QUrl
from PySide6.QtGui import QDesktopServices, QPixmap
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QButtonGroup,
    QCheckBox,
    QComboBox,
    QFileDialog,
    QFrame,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QSplitter,
    QStackedWidget,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from healthdesk_agent.companion import load_config, save_config
from healthdesk_agent.qt_theme import PALETTES, QtTheme
from healthdesk_agent.posture import (
    CalibrationData,
    CameraPostureWorker,
    PostureMonitorConfig,
    PostureSnapshot,
)

from ..adapters.healthdesk_api import HealthDeskApiClient
from ..services.event_bus import EventBus
from ..services.environment_aggregator import EnvironmentAggregator
from ..services.vital_aggregator import VitalAggregator
from ..storage.db import SQLiteStorage
from ..storage.file_store import LocalFileStore
from ..storage.models import (
    EnvironmentReading,
    PolarVerityPpgFrame,
    ReceivedFile,
    SensorSample,
    VitalTrend,
)
from ..transports.ble_transport import BLETransport
from ..transports.bluetooth_file_watcher import BluetoothFileWatcherTransport
from ..transports.bluetooth_serial_transport import BluetoothSerialTransport
from ..transports.http_upload_transport import HttpUploadTransport
from .widgets import EventBridge, FunctionWorker, PpgWaveformWidget, StatCard


_APP_STYLE = Template("""
QMainWindow, QWidget { background: $bg; color: $ink; font-family: "Segoe UI", "Microsoft YaHei UI"; font-size: 13px; }
QLabel, QCheckBox { background: transparent; }
QFrame#header { background: $header; border-radius: 0; }
QFrame#header QLabel { background: transparent; }
QLabel#brand { color: $white; font-size: 22px; font-weight: 700; }
QLabel#subtitle { color: $subtitle; font-size: 12px; }
QPushButton#modeButton { background: transparent; color: $sub; border: 0; border-radius: 8px; padding: 10px 14px; min-height: 22px; }
QPushButton#modeButton:hover { background: $well_hover; color: $white; }
QPushButton#modeButton:checked { background: $accent; color: $active_text; font-weight: 600; }
QPushButton { background: $card; border: 1px solid $line; border-radius: 8px; padding: 8px 13px; min-height: 22px; }
QPushButton:hover { border-color: $brand; color: $link; background: $bg; }
QPushButton:focus { border: 2px solid $brand; }
QPushButton:disabled { background: $soft; color: $disabled; border-color: $weak_line; }
QPushButton#primary { background: $brand; border-color: $brand; color: $on; font-weight: 600; }
QPushButton#primary:hover { background: $hover; border-color: $hover; color: $on; }
QPushButton#danger { background: $card; border-color: $bad_line; color: $bad; }
QPushButton#compactButton { padding: 4px 9px; min-height: 18px; border-radius: 6px; }
QFrame#actionBar, QFrame#sensorToolbar { background: $card; border: 1px solid $line; border-radius: 10px; }
QGroupBox { background: $card; border: 1px solid $line; border-radius: 12px; margin-top: 14px; padding: 14px 12px 12px; font-weight: 600; }
QGroupBox::title { subcontrol-origin: margin; left: 14px; padding: 0 6px; color: $ink; }
QGroupBox#realtimeGroup { margin-top: 10px; padding: 5px 4px 4px; }
QGroupBox#realtimeGroup QTabBar::tab { padding: 5px 12px; }
QLabel#sectionLabel { color: $ink; font-size: 13px; font-weight: 700; }
QLabel#streamStatus { color: $link; background: $soft; border-radius: 6px; padding: 5px 8px; }
QLineEdit, QComboBox, QSpinBox { background: $card; border: 1px solid $line; border-radius: 7px; padding: 7px; min-height: 20px; }
QLineEdit:focus, QComboBox:focus, QSpinBox:focus { border: 2px solid $brand; }
QTableWidget, QTextEdit { background: $card; border: 1px solid $line; border-radius: 8px; gridline-color: $soft; selection-background-color: $tint; selection-color: $ink; }
QTableWidget { alternate-background-color: $alternate; }
QTableWidget::item { padding: 5px; }
QHeaderView::section { background: $soft; color: $ink; padding: 7px; border: 0; border-bottom: 1px solid $line; font-weight: 600; }
QFrame#statCard { background: $card; border: 1px solid $line; border-radius: 10px; }
QFrame#heroStatCard { background: $hero; border: 1px solid $hero; border-radius: 12px; }
QFrame#statCard QLabel, QFrame#heroStatCard QLabel { background: transparent; border: none; }
QLabel#statTitle { color: $muted; font-size: 11px; font-weight: 500; }
QLabel#statValue { color: $value; font-family: "Cascadia Mono", "Consolas"; font-size: 24px; font-weight: 700; }
QLabel#statSuffix { color: $muted; font-size: 10px; }
QFrame#heroStatCard QLabel#statTitle { color: $subtitle; font-size: 13px; font-weight: 600; }
QFrame#heroStatCard QLabel#statValue { color: $glow; font-size: 42px; font-weight: 700; }
QFrame#heroStatCard QLabel#statSuffix { color: $sub; font-size: 12px; }
QFrame#metricMeta { background: $metric; border: 1px solid $weak_line; border-radius: 8px; }
QLabel#statusPill { background: $positive_bg; color: $good; border: 1px solid $positive_line; border-radius: 10px; padding: 6px 11px; }
QLabel#warning { background: $warning_bg; color: $warn; border: 1px solid $warning_line; border-radius: 8px; padding: 10px; }
QLabel#posturePreview { background: $well; color: $preview_text; border: 1px solid $preview_line; border-radius: 8px; }
QTextEdit#dataLog { font-family: "Cascadia Mono", "Consolas"; font-size: 11px; }
QTabWidget::pane { background: $card; border: 1px solid $line; border-radius: 8px; top: -1px; }
QTabBar::tab { background: $soft; color: $tab; border: 1px solid $line; padding: 7px 14px; min-width: 72px; }
QTabBar::tab:selected { background: $card; color: $link; font-weight: 600; border-bottom-color: $card; }
QTabBar::tab:focus { border: 2px solid $brand; }
QScrollArea#metricScroll { background: transparent; border: 0; }
QScrollArea#metricScroll > QWidget > QWidget { background: transparent; }
QSplitter::handle { background: $weak_line; }
QSplitter::handle:hover { background: $splitter; }
""")
# Keep the original for the design gallery's side-by-side comparison.
APP_STYLE = _APP_STYLE.substitute(
    bg="#f0f9ff", ink="#0c4a6e", header="#0b2239", white="#ffffff",
    subtitle="#bae6fd", sub="#d9eef9", well_hover="#123b5a", accent="#0284c7",
    active_text="#ffffff", card="#ffffff", line="#bae6fd", brand="#0284c7",
    link="#0369a1", soft="#e8f2f8", disabled="#94a3b8", weak_line="#d7e7ef",
    on="#ffffff", hover="#0369a1", bad_line="#fca5a5", bad="#dc2626",
    tint="#dbeafe", hero="#0c4a6e", muted="#64748b", value="#0c4a6e",
    glow="#ffffff", metric="#f8fcff", positive_bg="#ecfdf5", good="#047857",
    positive_line="#a7f3d0", warning_bg="#fffbeb", warn="#92400e", warning_line="#fcd34d",
    well="#0f172a", preview_text="#cbd5e1", preview_line="#334155", tab="#475569",
    splitter="#7dd3fc", alternate="#f7f7f7",
)


BEIJING_TIMEZONE = timezone(timedelta(hours=8), name="UTC+08:00")


def format_beijing_time(value: str | None) -> str:
    """Format an ISO-8601 timestamp for the Collector's Beijing-time UI."""

    if not value:
        return "—"
    try:
        normalized = value.strip()
        if normalized.endswith(("Z", "z")):
            normalized = f"{normalized[:-1]}+00:00"
        parsed = datetime.fromisoformat(normalized)
        if parsed.tzinfo is None:
            # Collector timestamps are UTC by contract; tolerate older naive rows.
            parsed = parsed.replace(tzinfo=timezone.utc)
        localized = parsed.astimezone(BEIJING_TIMEZONE)
    except (AttributeError, TypeError, ValueError):
        return "—"
    return f"{localized:%Y-%m-%d %H:%M:%S}（北京时间）"


def _hex_preview(value: str | None, max_bytes: int = 32) -> str:
    if not value:
        return "—"
    limit = max_bytes * 2
    return value if len(value) <= limit else f"{value[:limit]}…(+{(len(value) - limit) // 2} B)"


def format_packet_line(packet: Any, clock: str) -> str:
    """Render sensor packets without pretending binary PMD bytes are UTF-8 text."""

    parsed = packet.parsed_json or {}
    parser_name = str(packet.parser_name or "")
    prefix = f"[{clock}] {packet.device_name or packet.device_address or packet.source_type}"
    if parser_name == "polar_verity_pmd_data" and parsed.get("measurement") == "ppg":
        ranges = "; ".join(
            f"CH{index + 1} {values[0]}..{values[1]}"
            for index, values in enumerate(parsed.get("ppg_ranges") or [])
        ) or "—"
        return (
            f"{prefix} | PPG {parsed.get('sample_rate_hz')} Hz | "
            f"{parsed.get('sample_count')} samples | "
            f"{'compressed' if parsed.get('compressed') else 'raw'} | "
            f"last={parsed.get('last_ppg') or '—'} | ranges={ranges} | "
            f"ambient={parsed.get('ambient_range') or '—'} | "
            f"hex={_hex_preview(packet.payload_hex)}"
        )
    if parser_name == "polar_verity_pmd_data" and parsed.get("measurement") == "ppi":
        return (
            f"{prefix} | PPI | HR={parsed.get('heart_rate_bpm')} BPM | "
            f"intervals={parsed.get('pp_intervals_ms') or []} ms | "
            f"hex={_hex_preview(packet.payload_hex)}"
        )
    if parser_name == "polar_verity_pmd_control_point":
        return (
            f"{prefix} | PMD control | op={parsed.get('opcode')} | "
            f"type={parsed.get('measurement_type')} | status={parsed.get('status')} | "
            f"params={parsed.get('parameters_hex') or '—'}"
        )

    parts = [
        prefix,
        str(packet.channel or "—"),
        f"hex={_hex_preview(packet.payload_hex)}",
    ]
    if packet.payload_text:
        parts.append(f"text={packet.payload_text.replace(chr(10), r'\n')}")
    if parsed:
        parts.append(f"parsed={json.dumps(parsed, ensure_ascii=False, separators=(',', ':'))}")
    return " | ".join(parts)


class MainWindow(QMainWindow):
    def __init__(
        self,
        data_dir: str | Path = "data",
        *,
        environment_refresh_sec: int = 600,
        enable_agent_push: bool = False,
    ) -> None:
        super().__init__()
        self.data_dir = Path(data_dir).resolve()
        self.posture_config_path = self.data_dir / "desktop_pet" / "config.json"
        self.posture_config = load_config(self.posture_config_path)
        self.posture_event_queue: queue.Queue[tuple[str, Any]] = queue.Queue()
        self.posture_worker: CameraPostureWorker | None = None
        self.posture_snapshot: PostureSnapshot | None = None
        self.posture_last_error: str | None = None
        self._last_posture_store_at = 0.0
        self._posture_preview_pixmap = QPixmap()
        self.storage = SQLiteStorage(self.data_dir / "local_collector.db")
        self.file_store = LocalFileStore(self.data_dir / "received")
        self.aggregator = VitalAggregator()
        self.environment_refresh_sec = max(30, int(environment_refresh_sec))
        self.environment_aggregator = EnvironmentAggregator(
            measurement_mode="periodic_snapshot",
            refresh_interval_sec=self.environment_refresh_sec,
        )
        self.bridge = EventBridge()
        self.thread_pool = QThreadPool.globalInstance()
        self._workers: set[FunctionWorker] = set()
        self._ble_device_catalog: list[dict[str, Any]] = []
        self._ble_devices: list[dict[str, Any]] = []
        self._connected_ble_addresses: set[str] = set()
        self._connected_ble_devices: list[dict[str, Any]] = []
        self._agent_api_unavailable = False

        self.ble_events = EventBus()
        self.file_events = EventBus()
        self.serial_events = EventBus()
        self.http_events = EventBus()
        self.ble = BLETransport(
            self.storage,
            self.aggregator,
            self.ble_events,
            environment_aggregator=self.environment_aggregator,
            environment_poll_sec=self.environment_refresh_sec,
        )
        self.file_watcher = BluetoothFileWatcherTransport(self.storage, self.file_store, self.file_events)
        self.serial = BluetoothSerialTransport(self.storage, self.serial_events)
        self.http = HttpUploadTransport(self.storage, self.file_store, self.http_events)
        self.agent = HealthDeskApiClient(on_status=lambda ok, msg: self.bridge.agent_status.emit(ok, msg))

        self._wire_events()
        self._build_ui()
        self.posture_event_timer = QTimer(self)
        self.posture_event_timer.setInterval(100)
        self.posture_event_timer.timeout.connect(self._poll_posture_events)
        self.posture_event_timer.start()
        self._load_known_ble_devices()
        self._load_recent_files()
        self.setWindowTitle("HealthDesk Local Data Collector")
        self.setMinimumSize(1200, 760)
        self.resize(1440, 900)
        self.theme = QtTheme(self, self._apply_theme)
        QTimer.singleShot(0, self._apply_initial_workspace_split)
        QTimer.singleShot(0, self.refresh_ports)
        if enable_agent_push or self.agent.enabled_by_environment:
            self.push_checkbox.setChecked(True)
        if bool(self.posture_config.get("posture_enabled", False)):
            QTimer.singleShot(1000, self.start_posture_assessment)

    def _apply_theme(self, name: str) -> None:
        colors = PALETTES[name]
        dark = name == "night"
        self.setStyleSheet(_APP_STYLE.substitute(
            colors, white="#ffffff", subtitle=colors["sub"], well_hover=colors["well"], alternate=colors["bg"],
            active_text=colors["well"], link=colors["brand"], disabled=colors["muted"],
            weak_line=colors["line"], bad_line=colors["bad"], hero=colors["header"],
            value=colors["brand"], metric=colors["soft"], tab=colors["muted"],
            positive_bg="#14393e" if dark else "#dbf3e6",
            positive_line="#346562" if dark else "#9bd3b7",
            warning_bg="#3e3030" if dark else "#fff3d4",
            warning_line="#775a3c" if dark else "#eac179",
            preview_text=colors["sub"], preview_line=colors["line"], splitter=colors["accent"],
        ))
        self.ppg_waveform.set_theme(name)

    def _wire_events(self) -> None:
        self.ble_events.subscribe("devices", self.bridge.ble_devices.emit)
        self.ble_events.subscribe("packet", self.bridge.packet.emit)
        self.ble_events.subscribe("vital_trend", self.bridge.trend.emit)
        self.ble_events.subscribe("environment", self.bridge.environment.emit)
        self.ble_events.subscribe("ppg_frame", self.bridge.ppg_frame.emit)
        self.ble_events.subscribe("polar_stream_status", self.bridge.polar_stream_status.emit)
        self.ble_events.subscribe("connections", self.bridge.ble_connections.emit)
        self.file_events.subscribe("file", self.bridge.received_file.emit)
        self.serial_events.subscribe("packet", self.bridge.packet.emit)
        self.serial_events.subscribe("sensor_sample", self.bridge.sensor_sample.emit)
        self.http_events.subscribe("file", self.bridge.received_file.emit)
        for bus in (self.ble_events, self.file_events, self.serial_events, self.http_events):
            bus.subscribe("status", self.bridge.status.emit)
            bus.subscribe("error", self.bridge.error.emit)

        self.bridge.ble_devices.connect(self._show_ble_devices)
        self.bridge.packet.connect(self._show_packet)
        self.bridge.trend.connect(self._show_trend)
        self.bridge.environment.connect(self._show_environment)
        self.bridge.ppg_frame.connect(self._show_ppg_frame)
        self.bridge.polar_stream_status.connect(self._show_polar_stream_status)
        self.bridge.ble_connections.connect(self._show_ble_connections)
        self.bridge.received_file.connect(self._add_file)
        self.bridge.sensor_sample.connect(self._show_sensor_sample)
        self.bridge.status.connect(lambda status: self._log(status.message))
        self.bridge.error.connect(self._show_error)
        self.bridge.agent_status.connect(self._show_agent_status)

    def _build_ui(self) -> None:
        root = QWidget()
        root_layout = QVBoxLayout(root)
        root_layout.setContentsMargins(0, 0, 0, 0)
        root_layout.setSpacing(0)
        root_layout.addWidget(self._build_header())

        body = QWidget()
        body_layout = QVBoxLayout(body)
        body_layout.setContentsMargins(22, 18, 22, 18)
        body_layout.setSpacing(12)
        self.pages = QStackedWidget()
        self.pages.addWidget(self._build_ble_page())
        self.pages.addWidget(self._build_file_page())
        self.pages.addWidget(self._build_serial_page())
        self.pages.addWidget(self._build_http_page())

        self.workspace_splitter = QSplitter(Qt.Orientation.Vertical)
        self.workspace_splitter.setObjectName("workspaceSplitter")
        self.workspace_splitter.setAccessibleName("采集面板与底部监控区域分隔器")
        self.workspace_splitter.setChildrenCollapsible(False)
        self.workspace_splitter.setHandleWidth(8)
        self.workspace_splitter.addWidget(self.pages)

        self.bottom_monitor_splitter = QSplitter(Qt.Orientation.Horizontal)
        self.bottom_monitor_splitter.setObjectName("bottomMonitorSplitter")
        self.bottom_monitor_splitter.setAccessibleName("运行状态与实时数据分隔器")
        self.bottom_monitor_splitter.setChildrenCollapsible(False)
        self.bottom_monitor_splitter.setHandleWidth(8)

        status_panel = QWidget()
        status_layout = QVBoxLayout(status_panel)
        status_layout.setContentsMargins(0, 0, 0, 0)
        status_layout.setSpacing(6)
        log_label = QLabel("运行状态")
        log_label.setObjectName("sectionLabel")
        status_layout.addWidget(log_label)
        self.global_log = QTextEdit()
        self.global_log.setObjectName("dataLog")
        self.global_log.setReadOnly(True)
        self.global_log.setMinimumHeight(80)
        self.global_log.document().setMaximumBlockCount(400)
        self.global_log.setPlaceholderText("运行日志将在这里显示…")
        status_layout.addWidget(self.global_log, 1)

        self.bottom_monitor_splitter.addWidget(status_panel)
        self.bottom_monitor_splitter.addWidget(self.realtime_group)
        self.bottom_monitor_splitter.setStretchFactor(0, 9)
        self.bottom_monitor_splitter.setStretchFactor(1, 11)
        self.bottom_monitor_splitter.setSizes([620, 760])
        self.workspace_splitter.addWidget(self.bottom_monitor_splitter)
        self.workspace_splitter.setStretchFactor(0, 4)
        self.workspace_splitter.setStretchFactor(1, 1)
        self.workspace_splitter.setSizes([600, 175])
        body_layout.addWidget(self.workspace_splitter, 1)
        root_layout.addWidget(body, 1)
        self.setCentralWidget(root)

    def _build_header(self) -> QWidget:
        header = QFrame()
        header.setObjectName("header")
        layout = QHBoxLayout(header)
        layout.setContentsMargins(22, 14, 22, 14)
        brand_box = QVBoxLayout()
        brand = QLabel("HealthDesk Local Data Collector")
        brand.setObjectName("brand")
        subtitle = QLabel("本地采集 · 结构化存储 · 可选 Agent 推送")
        subtitle.setObjectName("subtitle")
        brand_box.addWidget(brand)
        brand_box.addWidget(subtitle)
        layout.addLayout(brand_box)
        layout.addStretch()
        self.mode_group = QButtonGroup(self)
        self.mode_group.setExclusive(True)
        names = ["BLE 传感器", "蓝牙文件接收", "蓝牙串口 / SPP", "Wi-Fi 上传"]
        for index, name in enumerate(names):
            button = QPushButton(name)
            button.setObjectName("modeButton")
            button.setCheckable(True)
            self.mode_group.addButton(button, index)
            layout.addWidget(button)
            if index == 0:
                button.setChecked(True)
        self.mode_group.idClicked.connect(self.pages_set_index)
        return header

    def pages_set_index(self, index: int) -> None:
        if hasattr(self, "pages"):
            self.pages.setCurrentIndex(index)
        if hasattr(self, "realtime_group"):
            self.realtime_group.setVisible(index == 0)
            if index == 0:
                QTimer.singleShot(0, self._apply_initial_monitor_widths)

    def _build_ble_page(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(12)

        action_bar = QFrame()
        action_bar.setObjectName("actionBar")
        toolbar = QHBoxLayout(action_bar)
        toolbar.setContentsMargins(10, 8, 10, 8)
        toolbar.setSpacing(8)
        self.scan_button = QPushButton("扫描设备（5 秒）")
        self.scan_button.setObjectName("primary")
        self.scan_button.clicked.connect(self.scan_ble)
        self.fast_scan_checkbox = QCheckBox("历史设备优先")
        self.fast_scan_checkbox.setChecked(True)
        self.fast_scan_checkbox.setToolTip("发现曾成功连接的设备后立即停止扫描；取消勾选可完整扫描新设备")
        self.connect_ble_button = QPushButton("连接所选设备")
        self.connect_ble_button.setToolTip("BLE GATT 直连，无需点击 Windows 的“添加设备”通知")
        self.connect_ble_button.clicked.connect(self.connect_ble)
        self.disconnect_ble_button = QPushButton("断开当前设备")
        self.disconnect_ble_button.setObjectName("danger")
        self.disconnect_ble_button.clicked.connect(lambda: self._run_task(self.ble.disconnect, None, "BLE 断开失败"))
        self.ble_status = QLabel("● 未连接")
        self.ble_status.setObjectName("statusPill")
        toolbar.addWidget(self.scan_button)
        toolbar.addWidget(self.fast_scan_checkbox)
        toolbar.addWidget(self.connect_ble_button)
        toolbar.addWidget(self.disconnect_ble_button)
        toolbar.addStretch()
        toolbar.addWidget(self.ble_status)
        layout.addWidget(action_bar)

        content = QSplitter(Qt.Orientation.Horizontal)
        content.setChildrenCollapsible(False)

        self.ble_posture_splitter = QSplitter(Qt.Orientation.Vertical)
        self.ble_posture_splitter.setObjectName("blePostureSplitter")
        self.ble_posture_splitter.setAccessibleName("BLE 设备与坐姿评估面板分隔器")
        self.ble_posture_splitter.setChildrenCollapsible(False)
        self.ble_posture_splitter.setHandleWidth(8)

        self.ble_device_group = QGroupBox("附近 BLE 设备")
        # Header + four 34 px rows + group/table chrome. Additional devices
        # remain reachable by scrolling without taking space from posture.
        self.ble_device_group.setMinimumHeight(230)
        device_layout = QVBoxLayout(self.ble_device_group)
        self.ble_device_table = self._table(["设备名称", "Address", "RSSI", "广播 Service UUID"])
        self.ble_device_table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.ble_device_table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        self.ble_device_table.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        self.ble_device_table.horizontalHeader().setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        device_layout.addWidget(self.ble_device_table)
        self.ble_posture_splitter.addWidget(self.ble_device_group)

        self.posture_group = self._build_posture_group()
        self.posture_group.setMinimumHeight(260)
        self.ble_posture_splitter.addWidget(self.posture_group)
        self.ble_posture_splitter.setStretchFactor(0, 0)
        self.ble_posture_splitter.setStretchFactor(1, 1)
        self.ble_posture_splitter.setSizes([230, 1000])

        polar_group = QGroupBox("BLE 生理与环境传感器")
        polar_layout = QVBoxLayout(polar_group)
        polar_layout.setSpacing(6)

        sensor_toolbar = QFrame()
        sensor_toolbar.setObjectName("sensorToolbar")
        verity_controls = QHBoxLayout(sensor_toolbar)
        verity_controls.setContentsMargins(8, 7, 8, 7)
        verity_controls.setSpacing(7)
        self.polar_stream_combo = QComboBox()
        self.polar_stream_combo.addItem("原始 PPG", "ppg")
        self.polar_stream_combo.addItem("PPI 间期", "ppi")
        self.polar_rate_combo = QComboBox()
        self.polar_rate_combo.addItems(["28", "44", "55", "135", "176"])
        self.polar_rate_combo.setCurrentText("55")
        self.polar_sdk_mode = QCheckBox("SDK Mode")
        self.polar_start_button = QPushButton("启动 Verity 数据流")
        self.polar_start_button.setObjectName("primary")
        self.polar_start_button.clicked.connect(self.start_polar_stream)
        self.polar_stop_button = QPushButton("停止数据流")
        self.polar_stop_button.clicked.connect(self.stop_polar_stream)
        self.polar_stream_status = QLabel("PMD：未启动")
        self.polar_stream_status.setObjectName("streamStatus")
        self.polar_stream_combo.currentIndexChanged.connect(self._update_polar_stream_controls)
        verity_label = QLabel("Verity Sense")
        verity_label.setObjectName("sectionLabel")
        verity_controls.addWidget(verity_label)
        verity_controls.addWidget(self.polar_stream_combo)
        verity_controls.addWidget(QLabel("采样率"))
        verity_controls.addWidget(self.polar_rate_combo)
        verity_controls.addWidget(self.polar_sdk_mode)
        verity_controls.addStretch()
        verity_controls.addWidget(self.polar_start_button)
        verity_controls.addWidget(self.polar_stop_button)
        polar_layout.addWidget(sensor_toolbar)
        polar_layout.addWidget(self.polar_stream_status)

        metrics_label = QLabel("关键生命体征")
        metrics_label.setObjectName("sectionLabel")
        polar_layout.addWidget(metrics_label)

        primary_cards = QGridLayout()
        primary_cards.setContentsMargins(0, 0, 0, 0)
        primary_cards.setHorizontalSpacing(8)
        self.hr_card = StatCard(
            "当前心率",
            "—",
            "BPM · 标准 BLE 心率服务",
            emphasis=True,
            compact=True,
        )
        self.avg30_card = StatCard("30 秒平均", "—", "BPM", compact=True)
        self.avg60_card = StatCard("60 秒平均", "—", "BPM", compact=True)
        self.quality_card = StatCard(
            "信号质量", "unknown", "confidence 0.00", compact=True
        )
        # RMSSD is retained for backend aggregation but omitted from the
        # dashboard until the usual acquisition flow produces enough RR/PPI.
        self.rmssd_card = StatCard("RMSSD", "—", "ms", polar_group, compact=True)
        self.rmssd_card.hide()
        primary_cards.addWidget(self.hr_card, 0, 0)
        primary_cards.addWidget(self.avg30_card, 0, 1)
        primary_cards.addWidget(self.avg60_card, 0, 2)
        primary_cards.addWidget(self.quality_card, 0, 3)
        primary_cards.addWidget(self.rmssd_card, 0, 4)
        for column in range(4):
            primary_cards.setColumnStretch(column, 1)
        self.primary_metric_cards = primary_cards
        polar_layout.addLayout(primary_cards)

        sensor_label = QLabel("传感器与环境")
        sensor_label.setObjectName("sectionLabel")
        polar_layout.addWidget(sensor_label)
        secondary_cards = QGridLayout()
        secondary_cards.setContentsMargins(0, 0, 0, 0)
        secondary_cards.setHorizontalSpacing(8)
        self.rr_card = StatCard("RR 间期数", "0", "最近 60 秒", compact=True)
        self.temperature_card = StatCard("环境温度", "—", "°C", compact=True)
        self.humidity_card = StatCard("相对湿度", "—", "%RH", compact=True)
        self.raw_ppg_card = StatCard(
            "原始 PPG", "未启用", "Verity Sense PMD", compact=True
        )
        self.ppg_frame_card = StatCard("PPG 帧", "—", "样本/帧", compact=True)
        for index, card in enumerate((self.rr_card, self.raw_ppg_card, self.ppg_frame_card, self.temperature_card, self.humidity_card)):
            secondary_cards.addWidget(card, 0, index)
        for column in range(5):
            secondary_cards.setColumnStretch(column, 1)
        polar_layout.addLayout(secondary_cards)

        metric_meta = QFrame()
        metric_meta.setObjectName("metricMeta")
        metric_meta_layout = QHBoxLayout(metric_meta)
        metric_meta_layout.setContentsMargins(10, 7, 10, 7)
        self.rr_label = QLabel("RR intervals: —")
        self.last_update_label = QLabel("最后更新：—")
        metric_meta_layout.addWidget(self.rr_label)
        metric_meta_layout.addStretch()
        metric_meta_layout.addWidget(self.last_update_label)
        polar_layout.addWidget(metric_meta)
        flags = QHBoxLayout()
        sqlite_check = QCheckBox("写入 SQLite")
        sqlite_check.setChecked(True)
        sqlite_check.setEnabled(False)
        self.push_checkbox = QCheckBox("推送给 HealthDesk Agent")
        self.push_checkbox.toggled.connect(self.toggle_agent_push)
        flags.addWidget(sqlite_check)
        flags.addWidget(self.push_checkbox)
        polar_layout.addLayout(flags)
        warning = QLabel("生命体征仅供办公健康参考，不作为医疗诊断依据。")
        warning.setWordWrap(True)
        warning.setObjectName("warning")
        polar_layout.addWidget(warning)

        polar_group.setMinimumHeight(500)
        self.sensor_metric_scroll = QScrollArea()
        self.sensor_metric_scroll.setObjectName("metricScroll")
        self.sensor_metric_scroll.setWidgetResizable(True)
        self.sensor_metric_scroll.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff
        )
        self.sensor_metric_scroll.setWidget(polar_group)

        self.realtime_group = QGroupBox("实时数据")
        self.realtime_group.setObjectName("realtimeGroup")
        packet_layout = QVBoxLayout(self.realtime_group)
        packet_layout.setContentsMargins(4, 4, 4, 4)
        self.realtime_tabs = QTabWidget()
        self.realtime_tabs.setAccessibleName("实时数据视图")

        waveform_page = QWidget()
        waveform_layout = QVBoxLayout(waveform_page)
        waveform_layout.setContentsMargins(4, 4, 4, 4)
        waveform_layout.setSpacing(4)
        waveform_toolbar = QHBoxLayout()
        waveform_hint = QLabel("Polar Verity Sense 原始 PPG · CH1/CH2/CH3")
        waveform_hint.setObjectName("sectionLabel")
        self.waveform_pause_button = QPushButton("暂停波形")
        self.waveform_pause_button.setObjectName("compactButton")
        self.waveform_pause_button.setCheckable(True)
        self.waveform_pause_button.setToolTip("暂停或继续波形预览；不会停止 BLE 采集与 SQLite 保存")
        self.waveform_pause_button.toggled.connect(self._toggle_ppg_waveform)
        self.waveform_clear_button = QPushButton("清空")
        self.waveform_clear_button.setObjectName("compactButton")
        self.waveform_clear_button.setToolTip("清空当前预览窗口；后续 PPG 数据会继续显示")
        self.waveform_clear_button.clicked.connect(self._clear_ppg_waveform)
        waveform_toolbar.addWidget(waveform_hint)
        waveform_toolbar.addStretch()
        waveform_toolbar.addWidget(self.waveform_pause_button)
        waveform_toolbar.addWidget(self.waveform_clear_button)
        waveform_layout.addLayout(waveform_toolbar)
        self.ppg_waveform = PpgWaveformWidget(window_seconds=8)
        waveform_layout.addWidget(self.ppg_waveform, 1)
        self.realtime_tabs.addTab(waveform_page, "PPG 波形")

        log_page = QWidget()
        log_layout = QVBoxLayout(log_page)
        log_layout.setContentsMargins(4, 4, 4, 4)
        self.ble_packet_log = QTextEdit()
        self.ble_packet_log.setObjectName("dataLog")
        self.ble_packet_log.setReadOnly(True)
        self.ble_packet_log.setMinimumHeight(50)
        self.ble_packet_log.setPlaceholderText("BLE 二进制包显示为结构化摘要和十六进制预览，不按 UTF-8 文本解码。")
        self.ble_packet_log.document().setMaximumBlockCount(500)
        log_layout.addWidget(self.ble_packet_log)
        self.realtime_tabs.addTab(log_page, "解析日志")

        posture_preview_page = QWidget()
        posture_preview_layout = QVBoxLayout(posture_preview_page)
        posture_preview_layout.setContentsMargins(4, 4, 4, 4)
        posture_preview_layout.setSpacing(4)
        posture_preview_page.setToolTip("本地摄像头预览 · 画面不保存、不上传")
        self.posture_preview_label = QLabel("启动坐姿评估后在此预览本地画面")
        self.posture_preview_label.setObjectName("posturePreview")
        self.posture_preview_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.posture_preview_label.setMinimumHeight(55)
        self.posture_preview_label.setScaledContents(False)
        posture_preview_layout.addWidget(self.posture_preview_label, 1)
        self.posture_preview_tab_index = self.realtime_tabs.addTab(
            posture_preview_page, "坐姿预览"
        )
        self.realtime_tabs.setTabToolTip(
            self.posture_preview_tab_index,
            "本地摄像头预览；画面不保存、不上传",
        )
        self._posture_preview_return_tab = self.realtime_tabs.currentIndex()
        self.realtime_tabs.currentChanged.connect(self._sync_posture_preview_tab)
        packet_layout.addWidget(self.realtime_tabs)

        content.addWidget(self.ble_posture_splitter)
        content.addWidget(self.sensor_metric_scroll)
        content.setStretchFactor(0, 9)
        content.setStretchFactor(1, 11)
        content.setSizes([620, 760])
        layout.addWidget(content, 1)
        return page

    def _apply_initial_workspace_split(self) -> None:
        """Allocate a compact bottom row without crowding the collection panels."""
        available = sum(self.workspace_splitter.sizes())
        if available <= 0:
            return
        monitor_height = min(300, max(220, round(available * 0.30)))
        self.workspace_splitter.setSizes(
            [max(0, available - monitor_height), monitor_height]
        )
        self._apply_initial_monitor_widths()

    def _apply_initial_monitor_widths(self) -> None:
        available = sum(self.bottom_monitor_splitter.sizes())
        if available <= 0:
            return
        status_width = round(available * 0.45)
        self.bottom_monitor_splitter.setSizes(
            [status_width, max(0, available - status_width)]
        )

    def _build_posture_group(self) -> QGroupBox:
        group = QGroupBox("本地坐姿评估")
        group.setObjectName("postureAssessmentGroup")
        layout = QVBoxLayout(group)
        layout.setSpacing(7)

        controls = QHBoxLayout()
        self.posture_start_button = QPushButton("启动坐姿评估")
        self.posture_start_button.setObjectName("primary")
        self.posture_start_button.clicked.connect(self.start_posture_assessment)
        self.posture_stop_button = QPushButton("停止")
        self.posture_stop_button.setEnabled(False)
        self.posture_stop_button.clicked.connect(self.stop_posture_assessment)
        self.posture_recalibrate_button = QPushButton("重新校准")
        self.posture_recalibrate_button.clicked.connect(
            self.recalibrate_posture_assessment
        )
        self.posture_preview_toggle = QPushButton("打开坐姿预览")
        self.posture_preview_toggle.setCheckable(True)
        self.posture_preview_toggle.setAccessibleName("显示或隐藏坐姿摄像头预览")
        self.posture_preview_toggle.setToolTip(
            "在右侧实时数据区打开本地预览；关闭预览不会停止坐姿评分与数据推送"
        )
        self.posture_preview_toggle.toggled.connect(self._toggle_posture_preview)
        controls.addWidget(self.posture_start_button)
        controls.addWidget(self.posture_stop_button)
        controls.addWidget(self.posture_recalibrate_button)
        controls.addWidget(self.posture_preview_toggle)
        controls.addStretch()
        layout.addLayout(controls)

        self.posture_status_label = QLabel(
            "启动后请自然正坐，让眼睛、鼻子和双肩完整进入画面。"
        )
        self.posture_status_label.setObjectName("streamStatus")
        self.posture_status_label.setWordWrap(True)
        layout.addWidget(self.posture_status_label)

        cards = QGridLayout()
        cards.setContentsMargins(0, 0, 0, 0)
        cards.setHorizontalSpacing(6)
        self.posture_score_card = StatCard("当前评分", "—", "分")
        self.posture_stage_card = StatCard("评估阶段", "等待启动", "")
        self.posture_quality_card = StatCard("识别质量", "—", "关键点置信度")
        self.posture_distance_card = StatCard("离屏距离", "—", "cm")
        for index, card in enumerate(
            (
                self.posture_score_card,
                self.posture_stage_card,
                self.posture_quality_card,
                self.posture_distance_card,
            )
        ):
            card.setMinimumHeight(76)
            cards.addWidget(card, 0, index)
            cards.setColumnStretch(index, 1)
        layout.addLayout(cards)

        self.posture_privacy_label = QLabel(
            "预览已移至右侧“实时数据”；仅保存和推送评分、角度、离屏距离与质量。"
        )
        self.posture_privacy_label.setWordWrap(True)
        self.posture_privacy_label.setObjectName("statSuffix")
        layout.addWidget(self.posture_privacy_label)
        return group

    def _build_file_page(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        row = QHBoxLayout()
        self.watch_directory = QLineEdit(str(Path.home() / "Downloads"))
        browse = QPushButton("选择目录")
        browse.clicked.connect(self.choose_watch_directory)
        self.watch_button = QPushButton("开始监听")
        self.watch_button.setObjectName("primary")
        self.watch_button.clicked.connect(self.toggle_file_watch)
        row.addWidget(QLabel("Windows 蓝牙接收目录"))
        row.addWidget(self.watch_directory, 1)
        row.addWidget(browse)
        row.addWidget(self.watch_button)
        layout.addLayout(row)
        note = QLabel("本模式不接管 Windows 蓝牙传输；请先用系统“接收文件”，本工具只监听所选目录并自动入库。")
        note.setObjectName("warning")
        layout.addWidget(note)
        split = QHBoxLayout()
        files_group = QGroupBox("已接收文件")
        files_layout = QVBoxLayout(files_group)
        self.file_table = self._table(["文件名", "类型", "大小", "SHA-256", "来源", "接收时间"])
        self.file_table.itemSelectionChanged.connect(self.preview_selected_file)
        files_layout.addWidget(self.file_table)
        open_button = QPushButton("打开文件所在目录")
        open_button.clicked.connect(self.open_selected_file_directory)
        files_layout.addWidget(open_button)
        preview_group = QGroupBox("预览 / 元数据")
        preview_layout = QVBoxLayout(preview_group)
        self.file_image_preview = QLabel("选择文件查看预览")
        self.file_image_preview.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.file_image_preview.setMinimumSize(300, 240)
        self.file_image_preview.setScaledContents(False)
        self.file_text_preview = QTextEdit()
        self.file_text_preview.setReadOnly(True)
        preview_layout.addWidget(self.file_image_preview, 2)
        preview_layout.addWidget(self.file_text_preview, 1)
        split.addWidget(files_group, 3)
        split.addWidget(preview_group, 2)
        layout.addLayout(split, 1)
        return page

    def _build_serial_page(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        toolbar = QHBoxLayout()
        self.port_combo = QComboBox()
        self.baud_combo = QComboBox()
        self.baud_combo.addItems(["9600", "19200", "38400", "57600", "115200"])
        refresh = QPushButton("刷新 COM 口")
        refresh.clicked.connect(self.refresh_ports)
        self.serial_button = QPushButton("连接")
        self.serial_button.setObjectName("primary")
        self.serial_button.clicked.connect(self.toggle_serial)
        toolbar.addWidget(QLabel("COM 口"))
        toolbar.addWidget(self.port_combo, 1)
        toolbar.addWidget(QLabel("Baudrate"))
        toolbar.addWidget(self.baud_combo)
        toolbar.addWidget(refresh)
        toolbar.addWidget(self.serial_button)
        layout.addLayout(toolbar)
        example = QLabel('支持 JSON Line：{"sensor_type":"hydration","value":320,"unit":"ml"}；也支持带表头的 CSV Line。')
        example.setObjectName("warning")
        layout.addWidget(example)
        self.serial_table = self._table(["时间", "Parser", "Sensor type", "原始内容 / parsed_json"])
        layout.addWidget(self.serial_table, 1)
        return page

    def _build_http_page(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        group = QGroupBox("同一局域网内的手机文件上传")
        group_layout = QVBoxLayout(group)
        settings = QHBoxLayout()
        self.http_port = QSpinBox()
        self.http_port.setRange(1024, 65535)
        self.http_port.setValue(8765)
        self.http_button = QPushButton("启动上传服务")
        self.http_button.setObjectName("primary")
        self.http_button.clicked.connect(self.toggle_http)
        settings.addWidget(QLabel("监听端口"))
        settings.addWidget(self.http_port)
        settings.addWidget(self.http_button)
        settings.addStretch()
        group_layout.addLayout(settings)
        self.http_address = QLineEdit("服务尚未启动")
        self.http_address.setReadOnly(True)
        copy_button = QPushButton("复制地址")
        copy_button.clicked.connect(lambda: QApplication.clipboard().setText(self.http_address.text()))
        address_row = QHBoxLayout()
        address_row.addWidget(QLabel("手机访问地址"))
        address_row.addWidget(self.http_address, 1)
        address_row.addWidget(copy_button)
        group_layout.addLayout(address_row)
        instructions = QLabel("电脑和 Android 手机需连接同一可信 Wi-Fi。启动后，在手机浏览器打开上方地址即可上传图片、CSV、Excel、PDF 或 Word 文档。首次运行时请允许 Windows 防火墙的“专用网络”访问。")
        instructions.setWordWrap(True)
        instructions.setObjectName("warning")
        group_layout.addWidget(instructions)
        self.http_files = self._table(["上传时间", "文件名", "大小", "保存路径"])
        group_layout.addWidget(self.http_files, 1)
        layout.addWidget(group, 1)
        return page

    @staticmethod
    def _table(headers: list[str]) -> QTableWidget:
        table = QTableWidget(0, len(headers))
        table.setHorizontalHeaderLabels(headers)
        table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        table.verticalHeader().setVisible(False)
        table.verticalHeader().setDefaultSectionSize(34)
        table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        table.setAlternatingRowColors(True)
        return table

    def _run_task(self, function, success=None, context: str = "操作失败") -> FunctionWorker:
        worker = FunctionWorker(function)
        self._workers.add(worker)
        if success:
            worker.signals.result.connect(success)
        worker.signals.error.connect(lambda detail: self._show_error(f"{context}：{detail}"))
        worker.signals.finished.connect(lambda: self._workers.discard(worker))
        self.thread_pool.start(worker)
        return worker

    def scan_ble(self) -> None:
        self.scan_button.setEnabled(False)
        self.fast_scan_checkbox.setEnabled(False)
        stop_on_known = self.fast_scan_checkbox.isChecked()
        self.scan_button.setText("扫描中（最多 5 秒）…")
        self.ble_status.setText("● 正在快速查找历史设备…" if stop_on_known else "● 正在扫描新设备…")
        worker = self._run_task(
            lambda: self.ble.scan(
                5,
                stop_on_known=stop_on_known,
                keep_advertisement_monitoring=True,
            ),
            None,
            "BLE 扫描失败",
        )

        def restore_scan_button() -> None:
            self.scan_button.setEnabled(True)
            self.fast_scan_checkbox.setEnabled(True)
            self.scan_button.setText("扫描设备（5 秒）")

        worker.signals.finished.connect(restore_scan_button)

    @staticmethod
    def _ble_address_key(address: Any) -> str:
        return str(address or "").strip().casefold()

    def _selected_ble_address(self) -> str | None:
        row = self.ble_device_table.currentRow()
        if 0 <= row < len(self._ble_devices):
            return self._ble_address_key(self._ble_devices[row].get("address"))
        return None

    def _render_ble_devices(self, selected_address: str | None = None) -> None:
        self._ble_devices = sorted(
            self._ble_device_catalog,
            key=lambda device: self._ble_address_key(device.get("address"))
            not in self._connected_ble_addresses,
        )
        self.ble_device_table.setRowCount(0)
        selected_row: int | None = None
        for device in self._ble_devices:
            row = self.ble_device_table.rowCount()
            self.ble_device_table.insertRow(row)
            advertised_services = ", ".join(device.get("service_uuids") or []) or "—"
            address_key = self._ble_address_key(device.get("address"))
            is_connected = address_key in self._connected_ble_addresses
            is_historical = (
                bool(device.get("registered"))
                and not bool(device.get("available", True))
                and not is_connected
            )
            if is_connected:
                display_name = f"{device['name']}（已连接）"
            elif is_historical:
                display_name = f"{device['name']}（历史）"
            else:
                display_name = device["name"]
            for column, value in enumerate(
                (
                    display_name,
                    device["address"],
                    "历史" if is_historical else (device["rssi"] if device["rssi"] is not None else "—"),
                    advertised_services,
                )
            ):
                item = QTableWidgetItem(str(value))
                item.setToolTip(str(value))
                self.ble_device_table.setItem(row, column, item)
            if selected_address and address_key == selected_address:
                selected_row = row
        if selected_row is not None:
            self.ble_device_table.selectRow(selected_row)
        elif self._ble_devices:
            self.ble_device_table.selectRow(0)

    def _show_ble_devices(self, devices: list[dict[str, Any]]) -> None:
        selected_address = self._selected_ble_address()
        self._ble_device_catalog = list(devices)
        self._render_ble_devices(selected_address)
        self.scan_button.setEnabled(True)
        live_count = sum(1 for device in devices if device.get("available", True))
        historical_count = len(devices) - live_count
        suffix = f"，另有 {historical_count} 个历史设备" if historical_count else ""
        self.ble_status.setText(f"● 发现 {live_count} 个在线设备{suffix}")

    def _load_known_ble_devices(self) -> None:
        devices = self.ble.known_devices
        if not devices:
            return
        self._show_ble_devices(devices)
        self.ble_device_table.selectRow(0)
        self.ble_status.setText(f"● 已载入 {len(devices)} 个历史设备，可直接连接")

    def connect_ble(self) -> None:
        row = self.ble_device_table.currentRow()
        if row < 0:
            self._show_error("请先选择一个 BLE 设备")
            return
        device = self._ble_devices[row]
        self.connect_ble_button.setEnabled(False)
        self.connect_ble_button.setText("正在连接…")
        self.ble_status.setText("● 正在连接…")

        def connected(_result) -> None:
            self.connect_ble_button.setEnabled(True)
            self.connect_ble_button.setText("连接所选设备")
            self.ble_status.setText(
                f"● 已连接 {device['name']}（共 {len(self.ble.connected_devices)} 个）"
            )

        worker = self._run_task(
            lambda: self.ble.connect(device["address"], device["name"]),
            connected,
            "BLE 连接失败",
        )

        def restore_connect_button() -> None:
            self.connect_ble_button.setEnabled(True)
            self.connect_ble_button.setText("连接所选设备")

        worker.signals.finished.connect(restore_connect_button)

    def _update_polar_stream_controls(self, _index: int | None = None) -> None:
        is_ppg = self.polar_stream_combo.currentData() == "ppg"
        self.polar_rate_combo.setEnabled(is_ppg)
        self.polar_sdk_mode.setEnabled(is_ppg)
        if not is_ppg:
            self.polar_sdk_mode.setChecked(False)

    def start_polar_stream(self) -> None:
        stream_type = str(self.polar_stream_combo.currentData())
        sample_rate = int(self.polar_rate_combo.currentText())
        sdk_mode = self.polar_sdk_mode.isChecked()
        self.polar_start_button.setEnabled(False)
        self.polar_stream_status.setText("PMD：正在协商设置…")

        def started(result: dict[str, Any]) -> None:
            self._show_polar_stream_status(result)
            self.polar_start_button.setEnabled(True)

        worker = self._run_task(
            lambda: self.ble.start_polar_stream(stream_type, sample_rate, sdk_mode),
            started,
            "Verity Sense 数据流启动失败",
        )
        worker.signals.finished.connect(lambda: self.polar_start_button.setEnabled(True))

    def stop_polar_stream(self) -> None:
        self.polar_stop_button.setEnabled(False)
        worker = self._run_task(
            lambda: self.ble.stop_polar_stream(None, disable_sdk_mode=True),
            self._show_polar_stream_status,
            "Verity Sense 数据流停止失败",
        )
        worker.signals.finished.connect(lambda: self.polar_stop_button.setEnabled(True))

    def _save_posture_config(self) -> None:
        save_config(self.posture_config, self.posture_config_path)

    def _toggle_posture_preview(self, visible: bool) -> None:
        if visible:
            current_index = self.realtime_tabs.currentIndex()
            if current_index != self.posture_preview_tab_index:
                self._posture_preview_return_tab = current_index
            target_index = self.posture_preview_tab_index
        else:
            target_index = self._posture_preview_return_tab
        if self.realtime_tabs.currentIndex() != target_index:
            self.realtime_tabs.setCurrentIndex(target_index)
            return
        self._set_posture_preview_active(visible)

    def _sync_posture_preview_tab(self, index: int) -> None:
        if index != self.posture_preview_tab_index:
            self._posture_preview_return_tab = index
        self._set_posture_preview_active(index == self.posture_preview_tab_index)

    def _set_posture_preview_active(self, active: bool) -> None:
        self.posture_preview_toggle.blockSignals(True)
        self.posture_preview_toggle.setChecked(active)
        self.posture_preview_toggle.setText(
            "关闭坐姿预览" if active else "打开坐姿预览"
        )
        self.posture_preview_toggle.blockSignals(False)
        worker = self.posture_worker
        if worker is not None:
            worker.set_preview_enabled(active)
        if not active:
            self._posture_preview_pixmap = QPixmap()
            self.posture_preview_label.setPixmap(QPixmap())
            self.posture_preview_label.setText("启动坐姿评估后在此预览本地画面")

    def start_posture_assessment(self) -> None:
        if self.posture_worker is not None and self.posture_worker.running:
            return
        try:
            config = PostureMonitorConfig.from_mapping(self.posture_config)
        except (TypeError, ValueError) as exc:
            self._show_error(f"坐姿设置无效：{exc}")
            return

        self.posture_last_error = None
        self.posture_config["posture_enabled"] = True
        self._save_posture_config()
        worker = CameraPostureWorker(config, self.posture_event_queue)
        worker.set_preview_enabled(self.posture_preview_toggle.isChecked())
        self.posture_worker = worker
        self.posture_start_button.setEnabled(False)
        self.posture_stop_button.setEnabled(True)
        self.posture_status_label.setText("正在启动摄像头与本地姿态模型…")
        worker.start()

    def stop_posture_assessment(self, *, persist: bool = True) -> None:
        worker = self.posture_worker
        self.posture_worker = None
        if worker is not None:
            worker.set_preview_enabled(False)
            worker.stop()
        if persist:
            self.posture_config["posture_enabled"] = False
            self._save_posture_config()
        self.posture_start_button.setEnabled(True)
        self.posture_stop_button.setEnabled(False)
        self.posture_status_label.setText("坐姿评估已停止，摄像头已释放。")
        self._posture_preview_pixmap = QPixmap()
        self.posture_preview_label.setPixmap(QPixmap())
        self.posture_preview_label.setText("本地摄像头预览（画面不保存、不上传）")

    def recalibrate_posture_assessment(self) -> None:
        self.posture_config.pop("posture_baseline", None)
        self._save_posture_config()
        worker = self.posture_worker
        if worker is None or not worker.running:
            self.start_posture_assessment()
            return
        worker.request_recalibration()
        reference = float(
            self.posture_config.get("screen_distance_reference_cm", 60.0)
        )
        self.posture_status_label.setText(
            f"重新校准：请正对屏幕自然正坐，并保持约 {reference:g} cm。"
        )

    def _poll_posture_events(self) -> None:
        try:
            while True:
                kind, payload = self.posture_event_queue.get_nowait()
                if kind in {"started", "camera_status", "calibrating"}:
                    self.posture_status_label.setText(str(payload))
                elif kind == "calibrated" and isinstance(payload, CalibrationData):
                    self.posture_config["posture_baseline"] = payload.to_mapping()
                    self._save_posture_config()
                    suffix = (
                        "坐姿与离屏距离基线已记录。"
                        if payload.screen_distance is not None
                        else "坐姿基线已记录；虹膜样本不足，离屏距离暂不可用。"
                    )
                    self.posture_status_label.setText(suffix)
                elif kind == "snapshot" and isinstance(payload, PostureSnapshot):
                    self.posture_snapshot = payload
                    self._record_posture_snapshot(payload)
                elif kind == "error":
                    self.posture_last_error = str(payload)
                    self.posture_config["posture_enabled"] = False
                    self._save_posture_config()
                    self.posture_worker = None
                    self.posture_start_button.setEnabled(True)
                    self.posture_stop_button.setEnabled(False)
                    self.posture_status_label.setText(
                        f"坐姿评估停止：{self.posture_last_error}"
                    )
                    self.posture_preview_label.setPixmap(QPixmap())
                    self.posture_preview_label.setText(
                        "没有取得有效摄像头画面，请查看运行状态。"
                    )
                elif kind == "stopped" and self.posture_worker is not None:
                    if not self.posture_worker.running:
                        self.posture_worker = None
                        self.posture_start_button.setEnabled(True)
                        self.posture_stop_button.setEnabled(False)
        except queue.Empty:
            pass
        self._refresh_posture_panel()

    def _record_posture_snapshot(self, snapshot: PostureSnapshot) -> None:
        now = time.monotonic()
        if not snapshot.alert_triggered and now - self._last_posture_store_at < 2.5:
            return
        self._last_posture_store_at = now
        payload = snapshot.to_payload()
        quality = str(payload["signal_quality"])
        self.storage.insert_sensor_sample(
            SensorSample(
                source_type="local_camera",
                sensor_type="posture",
                timestamp=snapshot.observed_at,
                value_json=payload,
                confidence=snapshot.confidence,
                quality=quality,
            )
        )
        if not self.push_checkbox.isChecked():
            return
        feature = {
            "schema_version": "1.0",
            "sensor_id": f"camera-{snapshot.camera_index}",
            "sensor_kind": "posture",
            "observed_at": snapshot.observed_at,
            "quality": quality,
            "confidence": snapshot.confidence,
            "payload": payload,
        }
        self._run_task(
            lambda: self.agent.push_feature(feature),
            None,
            "坐姿评分推送失败",
        )

    def _refresh_posture_panel(self) -> None:
        snapshot = self.posture_snapshot
        if snapshot is not None:
            self.posture_score_card.set_value(snapshot.score)
            if snapshot.posture_state == "calibrating":
                stage = (
                    f"校准 {snapshot.calibration_sample_count}/"
                    f"{snapshot.calibration_sample_target or '?'}"
                )
            else:
                stage = {
                    "good": "坐姿良好",
                    "attention": "需要关注",
                    "bad": "提醒状态",
                    "no_pose": "关键点不稳",
                }.get(snapshot.posture_state, "等待评估")
            self.posture_stage_card.set_value(stage)
            self.posture_quality_card.set_value(
                f"{snapshot.confidence * 100:.0f}%"
            )
            if snapshot.screen_distance is not None:
                suffix = "cm · 过近" if snapshot.screen_distance.too_close else "cm"
                self.posture_distance_card.set_value(
                    f"{snapshot.screen_distance.distance_cm:.1f}", suffix
                )
            elif snapshot.screen_distance_calibrated:
                self.posture_distance_card.set_value("稳定中…", "")
            else:
                self.posture_distance_card.set_value("待校准", "")

            if snapshot.posture_state == "calibrating":
                text = snapshot.quality_hint or (
                    "请自然正坐并让眼睛、鼻子和双肩完整进入画面。"
                )
            elif snapshot.posture_state == "no_pose":
                text = snapshot.quality_hint or "未获得稳定关键点，请调整摄像头。"
            else:
                text = f"坐姿 {snapshot.score if snapshot.score is not None else '--'} 分"
                if snapshot.angles is not None:
                    text += (
                        f" · 颈倾 {snapshot.angles.neck_inclination:.1f}°"
                        f" · 头倾 {snapshot.angles.head_tilt:.1f}°"
                        f" · 肩倾 {snapshot.angles.shoulder_tilt:.1f}°"
                    )
                if snapshot.screen_distance is not None:
                    text += f" · 离屏 {snapshot.screen_distance.distance_cm:.1f} cm"
            worker = self.posture_worker
            if worker is not None and worker.camera_description:
                text += f"\n图像源：{worker.camera_description}"
            self.posture_status_label.setText(text)

        worker = self.posture_worker
        if worker is None or not self.posture_preview_toggle.isChecked():
            return
        png = worker.latest_preview_png()
        if not png:
            return
        pixmap = QPixmap()
        if not pixmap.loadFromData(png, "PNG"):
            return
        self._posture_preview_pixmap = pixmap
        self.posture_preview_label.setText("")
        self.posture_preview_label.setPixmap(
            pixmap.scaled(
                self.posture_preview_label.size(),
                Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation,
            )
        )

    def _show_packet(self, packet) -> None:
        parsed = json.dumps(packet.parsed_json, ensure_ascii=False) if packet.parsed_json else ""
        line = format_packet_line(packet, self._clock())
        if packet.source_type == "ble":
            self.ble_packet_log.append(line)
        elif packet.source_type == "bluetooth_serial":
            row = 0
            self.serial_table.insertRow(row)
            values = (self._clock(), packet.parser_name, (packet.parsed_json or {}).get("sensor_type", "—"), packet.payload_text or parsed)
            for column, value in enumerate(values):
                self.serial_table.setItem(row, column, QTableWidgetItem(str(value)))
        # Sensor payloads belong to their dedicated data views. The global log is
        # reserved for operational state, errors and connection feedback.
        if packet.source_type != "ble":
            self._log(line)

    def _show_sensor_sample(self, sample) -> None:
        self._log(f"结构化样本：{sample.sensor_type} {json.dumps(sample.value_json, ensure_ascii=False)}")

    def _show_trend(self, trend: VitalTrend) -> None:
        rounded = lambda value: "—" if value is None else f"{value:.1f}"
        self.hr_card.set_value(trend.heart_rate_bpm)
        self.avg30_card.set_value(rounded(trend.avg_hr_30s))
        self.avg60_card.set_value(rounded(trend.avg_hr_60s))
        self.rmssd_card.set_value(rounded(trend.rmssd_ms))
        rmssd_available = trend.rmssd_ms is not None
        self.rmssd_card.setVisible(rmssd_available)
        self.primary_metric_cards.setColumnStretch(4, 1 if rmssd_available else 0)
        self.quality_card.set_value(trend.signal_quality, f"confidence {trend.confidence:.2f}")
        self.rr_card.set_value(trend.rr_count_60s)
        if trend.raw_ppg_available:
            self.raw_ppg_card.set_value(
                f"{trend.ppg_sample_rate_hz} Hz",
                f"{trend.ppg_channel_count or 0} PPG channels · 本地保存",
            )
        elif trend.ppg_stream_mode == "ppi":
            self.raw_ppg_card.set_value("PPI 模式", "原始 PPG 未启用")
        elif trend.ppg_stream_mode == "heart_rate":
            self.raw_ppg_card.set_value("HR 模式", "标准 BLE 0x2A37")
        recent_rr = ", ".join(f"{value:.0f}" for value in trend.rr_intervals_ms[-8:]) or "—"
        self.rr_label.setText(f"RR intervals: {recent_rr} ms")
        self.last_update_label.setText(f"最后更新：{format_beijing_time(trend.last_update_time)}")

    def _show_ppg_frame(self, frame: PolarVerityPpgFrame) -> None:
        self.ppg_waveform.append_samples(frame.channels, frame.sample_rate_hz)
        self.ppg_frame_card.set_value(
            len(frame.channels),
            f"样本/帧 · {'压缩' if frame.compressed else '未压缩'}",
        )
        self.raw_ppg_card.set_value(frame.sample_rate_hz, "Hz · 3 PPG channels · 本地保存")

    def _show_polar_stream_status(self, status: dict[str, Any]) -> None:
        if status.get("status") == "streaming":
            stream_type = str(status.get("stream_type", "")).lower()
            stream = stream_type.upper()
            rate = status.get("selected_sample_rate_hz")
            mode = "SDK Mode" if status.get("sdk_mode") else "普通模式"
            rate_text = f" · {rate} Hz" if rate else ""
            self.polar_stream_status.setText(f"PMD：{stream} 采集中 · {mode}{rate_text}")
            if stream_type != "ppg":
                self.ppg_waveform.clear("PPI 模式不包含原始 PPG 波形")
        else:
            self.polar_stream_status.setText("PMD：已停止")
            self.raw_ppg_card.set_value("未启用", "Verity Sense PMD")
            self.ppg_waveform.clear("PPG 数据流已停止")
        self._log(f"Polar PMD 状态：{json.dumps(status, ensure_ascii=False)}")

    def _toggle_ppg_waveform(self, paused: bool) -> None:
        self.ppg_waveform.set_paused(paused)
        self.waveform_pause_button.setText("继续波形" if paused else "暂停波形")

    def _clear_ppg_waveform(self) -> None:
        self.ppg_waveform.clear("等待下一帧原始 PPG 数据…")

    def _show_environment(self, reading: EnvironmentReading) -> None:
        temperature = "—" if reading.temperature_c is None else f"{reading.temperature_c:.1f}"
        humidity = "—" if reading.humidity_percent is None else f"{reading.humidity_percent:.1f}"
        self.temperature_card.set_value(temperature, f"°C · {reading.signal_quality}")
        self.humidity_card.set_value(humidity, f"%RH · {reading.signal_quality}")

    def _show_ble_connections(self, connections: list[dict[str, Any]]) -> None:
        selected_address = self._selected_ble_address()
        self._connected_ble_devices = [dict(item) for item in connections]
        self._connected_ble_addresses = {
            self._ble_address_key(item.get("address"))
            for item in connections
            if item.get("address")
        }
        self._render_ble_devices(selected_address)
        self._restore_ble_connection_status()

    def _restore_ble_connection_status(self) -> None:
        if self._agent_api_unavailable and self.push_checkbox.isChecked():
            self.ble_status.setText("● Agent 暂不可用，采集仍在继续")
            return
        if self._connected_ble_devices:
            names = ", ".join(
                str(item.get("name") or item.get("address"))
                for item in self._connected_ble_devices
            )
            self.ble_status.setText(
                f"● 已连接 {len(self._connected_ble_devices)} 个：{names}"
            )
            return
        self.ble_status.setText("● 未连接")

    def _agent_features(self) -> list[VitalTrend | EnvironmentReading]:
        result: list[VitalTrend | EnvironmentReading] = []
        vital = self.aggregator.trend()
        environment = self.environment_aggregator.reading()
        if vital.heart_rate_bpm is not None or vital.raw_ppg_available or vital.ppg_stream_mode == "ppi":
            result.append(vital)
        if (
            environment.temperature_c is not None
            or environment.humidity_percent is not None
        ) and (
            environment.measurement_session_id is None
            or environment.point_measurement_complete
        ):
            result.append(environment)
        return result

    def toggle_agent_push(self, checked: bool) -> None:
        if checked:
            self.agent.start(self._agent_features)
        else:
            self.agent.stop()

    def _show_agent_status(self, ok: bool, message: str) -> None:
        self._log(message)
        if "已关闭" in message:
            self._agent_api_unavailable = False
            self._restore_ble_connection_status()
            return
        if not ok and self.push_checkbox.isChecked():
            self._agent_api_unavailable = True
            self._restore_ble_connection_status()
            return
        if ok and "已推送到 Agent" in message:
            self._agent_api_unavailable = False
            self._restore_ble_connection_status()

    def choose_watch_directory(self) -> None:
        selected = QFileDialog.getExistingDirectory(self, "选择 Windows 蓝牙接收目录", self.watch_directory.text())
        if selected:
            self.watch_directory.setText(selected)

    def toggle_file_watch(self) -> None:
        if self.file_watcher.running:
            self.file_watcher.stop()
            self.watch_button.setText("开始监听")
            self.watch_button.setObjectName("primary")
        else:
            try:
                self.file_watcher.start(self.watch_directory.text())
                self.watch_button.setText("停止监听")
                self.watch_button.setObjectName("danger")
            except Exception as exc:
                self._show_error(f"目录监听启动失败：{exc}")
        self.watch_button.style().unpolish(self.watch_button)
        self.watch_button.style().polish(self.watch_button)

    def _load_recent_files(self) -> None:
        for item in reversed(self.storage.recent_files(100)):
            self._add_file(item)

    def _add_file(self, record: ReceivedFile | dict[str, Any]) -> None:
        value = record.model_dump() if hasattr(record, "model_dump") else record
        row = 0
        self.file_table.insertRow(row)
        size = self._human_size(int(value["file_size"]))
        values = (value["filename"], value.get("mime_type") or "—", size, value["sha256"], value["source_type"], value["received_at"])
        for column, cell in enumerate(values):
            item = QTableWidgetItem(str(cell))
            if column == 0:
                item.setData(Qt.ItemDataRole.UserRole, value["storage_path"])
            self.file_table.setItem(row, column, item)
        if value["source_type"] == "http_upload":
            http_row = 0
            self.http_files.insertRow(http_row)
            for column, cell in enumerate((value["received_at"], value["filename"], size, value["storage_path"])):
                self.http_files.setItem(http_row, column, QTableWidgetItem(str(cell)))

    def _selected_file_path(self) -> Path | None:
        row = self.file_table.currentRow()
        item = self.file_table.item(row, 0) if row >= 0 else None
        if not item:
            return None
        return Path(str(item.data(Qt.ItemDataRole.UserRole)))

    def preview_selected_file(self) -> None:
        path = self._selected_file_path()
        if not path or not path.exists():
            return
        self.file_image_preview.setPixmap(QPixmap())
        self.file_image_preview.setText("")
        if path.suffix.lower() in {".png", ".jpg", ".jpeg", ".bmp", ".gif", ".webp"}:
            pixmap = QPixmap(str(path))
            self.file_image_preview.setPixmap(pixmap.scaled(420, 320, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation))
            self.file_text_preview.setPlainText(f"{path.name}\n{self._human_size(path.stat().st_size)}\n{path}")
        elif path.suffix.lower() == ".csv":
            rows: list[list[str]] = []
            try:
                with path.open("r", encoding="utf-8-sig", errors="replace", newline="") as handle:
                    for index, row in enumerate(csv.reader(handle)):
                        if index >= 20:
                            break
                        rows.append(row)
                text = "\n".join(" | ".join(row) for row in rows)
            except OSError as exc:
                text = f"CSV 预览失败：{exc}"
            self.file_image_preview.setText("CSV · 前 20 行")
            self.file_text_preview.setPlainText(text)
        else:
            self.file_image_preview.setText(path.suffix.upper().lstrip(".") or "文件")
            self.file_text_preview.setPlainText(f"文件名：{path.name}\n大小：{self._human_size(path.stat().st_size)}\n路径：{path}\n\nExcel / PDF / Word 仅显示元数据和路径。")

    def open_selected_file_directory(self) -> None:
        path = self._selected_file_path()
        if not path:
            self._show_error("请先选择文件")
            return
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(path.parent)))

    def refresh_ports(self) -> None:
        def show(ports) -> None:
            self.port_combo.clear()
            for port in ports:
                self.port_combo.addItem(f"{port['device']} — {port['description']}", port["device"])
            self._log(f"发现 {len(ports)} 个 COM 口")

        self._run_task(self.serial.list_ports, show, "读取 COM 口失败")

    def toggle_serial(self) -> None:
        if self.serial.running:
            self.serial.stop()
            self.serial_button.setText("连接")
            return
        port = self.port_combo.currentData()
        if not port:
            self._show_error("没有可用 COM 口。请先在 Windows 蓝牙设置中完成 SPP 配对。")
            return
        try:
            self.serial.start(str(port), int(self.baud_combo.currentText()))
            self.serial_button.setText("断开")
        except Exception as exc:
            self._show_error(f"串口连接失败：{exc}")

    def toggle_http(self) -> None:
        if self.http.running:
            self.http.stop()
            self.http_button.setText("启动上传服务")
            self.http_address.setText("服务尚未启动")
            return
        try:
            address = self.http.start(port=self.http_port.value())
            self.http_address.setText(address)
            self.http_button.setText("停止上传服务")
        except Exception as exc:
            self._show_error(f"HTTP 服务启动失败（端口可能被占用）：{exc}")

    def _show_error(self, message: str) -> None:
        summary = message.splitlines()[0]
        logging.getLogger(__name__).error(message)
        self._log(f"错误：{summary}")
        QMessageBox.warning(self, "HealthDesk Local Collector", summary)

    def _log(self, message: str) -> None:
        self.global_log.append(f"[{self._clock()}] {message}")

    @staticmethod
    def _clock() -> str:
        return datetime.now().strftime("%H:%M:%S")

    @staticmethod
    def _human_size(size: int) -> str:
        value = float(size)
        for unit in ("B", "KB", "MB", "GB"):
            if value < 1024 or unit == "GB":
                return f"{value:.1f} {unit}"
            value /= 1024
        return f"{value:.1f} GB"

    def closeEvent(self, event) -> None:
        try:
            self.stop_posture_assessment(persist=False)
        except Exception:
            logging.getLogger(__name__).exception("Posture worker shutdown failed")
        for transport in (self.file_watcher, self.serial, self.http, self.ble):
            try:
                transport.stop()
            except Exception:
                logging.getLogger(__name__).exception("Transport shutdown failed")
        self.agent.stop()
        self.thread_pool.waitForDone(7000)
        self.storage.close()
        event.accept()
