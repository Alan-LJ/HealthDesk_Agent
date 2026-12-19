"""Local screen guard: timed bursts, adaptive recovery checks and pink overlays."""
from __future__ import annotations

from collections import Counter
from dataclasses import asdict
from datetime import datetime, timezone
import json
from pathlib import Path
import queue
from string import Template
import time

from PySide6.QtCore import QProcess, QRectF, Qt, QTimer
from PySide6.QtGui import QAction, QColor, QFont, QIcon, QPainter, QPixmap
from PySide6.QtWidgets import (QApplication, QCheckBox, QComboBox, QDoubleSpinBox, QFrame,
    QHBoxLayout, QLabel, QMainWindow, QMenu, QPushButton, QSpinBox, QSystemTrayIcon,
    QTextEdit, QVBoxLayout, QWidget)

from .desktop_context import desktop_blocked
from .desktop_service import start_desktop_monitor
from .desktop_usage import count_popup
from .qt_theme import PALETTES, QtTheme
from .screen_alert import PinkOverlay
from .screen_guard import GuardConfig, GuardPolicy, Measurement, RISK_KINDS, SamplingSchedule, risk_command
from .screen_guard_io import DATA, ROOT, guard_geometry, load_calibration, load_settings, save_calibration, write_json

STATES = {"paused": "已暂停", "normal": "正常监测", "mild": "风险提醒 · 加密检查", "strong": "风险持续 · 已升级", "unavailable": "测量不可用"}
REASONS = {"paused_by_user": "用户暂停", "waiting_for_measurement": "等待首次测量", "collecting_consecutive_points": "观察中，异常时按指标分别累计",
    "five_abnormal_points": "同一指标连续达到异常次数阈值", "abnormal_after_grace_period": "异常持续，已达到升级时长",
    "recovered": "触发项已稳定恢复", "measurement_unavailable": "本次缺少可靠测量", "measurement_timeout": "测量结果已超时",
    "observation_gap": "观测中断，重新累计", "active_metric_unavailable": "触发项持续不可测，已撤销遮罩",
    "camera_error": "摄像头测量失败，本次不计数", "system_resumed_or_ui_gap": "系统或监测中断，重新检查",
    "recovery_cooldown": "恢复后冷却中，继续测量，暂不重复提醒"}
_STYLE = Template("""
QWidget { font-family: 'Microsoft YaHei'; font-size: 13px; background: $bg; color: $ink; }
QLabel#title { font-size: 25px; font-weight: 700; }
QLabel#muted { color: $muted; }
QLabel#level { color: $pink; font-size: 23px; font-weight: 600; }
QFrame#card { background: $card; border: 1px solid $line; border-radius: 10px; }
QFrame#card QLabel { background: transparent; border: none; }
QLabel#value { font-size: 27px; color: $brand; font-weight: 600; }
QPushButton { padding: 10px 13px; background: $button; border: 1px solid $button_line; border-radius: 7px; }
QPushButton:hover { background: $soft; }
QPushButton:disabled { color: $disabled; border-color: $disabled_line; }
QPushButton#stop { color: $stop; background: #78364d; border-color: #ba5c7f; }
QSpinBox, QDoubleSpinBox, QComboBox { padding: 6px; border: 1px solid $button_line; border-radius: 5px; }
QTextEdit { background: $card; border: 1px solid $line; border-radius: 8px; padding: 6px; }
""")
# Original colors for the comparison gallery.
STYLE = _STYLE.substitute(
    bg="#0b1220", ink="#e3edf7", muted="#97acc6", pink="#ff85b5",
    card="#142135", line="#293a52", brand="#65dfcb", button="#20364e",
    button_line="#355270", soft="#2a4965", disabled="#60738a", disabled_line="#223347",
    stop="#e3edf7",
)


class TintPreview(QWidget):
    def __init__(self):
        super().__init__()
        self.alpha = 0.
        self.setMinimumSize(290, 160)

    def paintEvent(self, event):
        p = QPainter(self)
        p.fillRect(self.rect(), QColor("#edf2f7"))
        p.setPen(QColor("#334155"))
        p.setFont(QFont("Microsoft YaHei", 12))
        p.drawText(QRectF(18, 12, self.width()-36, 34), "工作画面 · 遮罩效果示意")
        for i in range(4):
            p.fillRect(QRectF(20, 59+i*21, self.width()-(70 if i % 2 else 40), 8), QColor("#bac8d8"))
        color = QColor("#ff398d")
        color.setAlphaF(self.alpha)
        p.fillRect(self.rect(), color)
        p.end()


def demo_samples(kind="distance"):
    bad = {"posture": (65., 60.), "both": (45., 60.)}.get(kind, (45., 95.))
    rows = [(i*20., *bad, i) for i in range(5)]
    if kind == "missing":
        rows += [(float(t), None, None, None) for t in range(83, 99, 3)]
        rows += [(120., 65., 95., 0)]
    else:
        rows += [(float(t), *bad, None) for t in range(83, 180, 3)]
        rows += [(float(t), 65., 95., None) for t in range(182, 194, 3)]
        rows += [(214., 65., 95., 0)]
    return rows


class GuardWindow(QMainWindow):
    def __init__(self, *, demo=False, data_dir=DATA, worker=None, commands=None, clock=time.monotonic,
                 monitor_desktop=True):
        super().__init__()
        self.demo, self.data_dir, self.clock = demo, Path(data_dir), clock
        self.worker = Path(worker or ROOT / "scripts" / "screen_guard_camera.py")
        self.settings_path = self.data_dir / "settings.json"
        self.calibration_path = self.data_dir / "calibration.json"
        self.settings = load_settings(self.settings_path)
        self.policy = GuardPolicy(GuardConfig(**self.settings["policy"]), source="demo" if demo else "camera")
        self.schedule = SamplingSchedule(self.policy.config.interval_s)
        self.commands = commands or queue.Queue()
        self.running = self.closing = self.stopping = False
        self.process = None
        self.worker_mode = self.worker_slot = None
        self.buffer = b""
        self.pending_measurement = self.pending_calibration = None
        self.released = False
        self.last_error = None
        self.worker_phase = None
        self.worker_stderr = b""
        self.camera_status = "关闭"
        self.resume_at = None
        self.manual_pause = self.needs_calibration = False
        self.desktop_quiet = self.resume_when_clear = False
        self._next_quiet_check = 0.
        self.demo_rows, self.demo_index, self.demo_started = [], 0, 0.
        self.started = self.last_tick = self.clock()
        self.current_display = self.display_context()
        self.overlay = self._new_overlay()
        self._last_guard_notice = float("-inf")
        self.events = Counter()
        self.run_dir = self.data_dir / "runs" / datetime.now(timezone.utc).strftime(("demo_" if demo else "real_")+"%Y%m%d_%H%M%S_%f")
        self.run_dir.mkdir(parents=True, exist_ok=False)
        self.log_file = (self.run_dir / "events.jsonl").open("x", encoding="utf-8", newline="\n")
        self.setWindowTitle("HealthDesk · 屏幕守护" + (" · 模拟演示" if demo else ""))
        self.resize(1000, 730)
        self.theme = QtTheme(self, self._apply_theme)
        self.build_ui()
        self.make_tray()
        self.timer = QTimer(self)
        self.timer.setInterval(100)
        self.timer.timeout.connect(self.tick)
        self.timer.start()
        self.journal("opened", mode="demo" if demo else "camera", policy=asdict(self.policy.config))
        self._monitor_desktop = monitor_desktop and not demo
        self._desktop_monitor = start_desktop_monitor() if self._monitor_desktop else None
        self._sync_desktop_quiet()
        self.render()

    def _new_overlay(self):
        return PinkOverlay(QApplication.primaryScreen(), clock=self.clock,
                           on_notice=None if self.demo else count_popup)

    def _apply_theme(self, name):
        colors = PALETTES[name]
        # Only the controls are themed. The independent pink overlay keeps its tint.
        self.setStyleSheet(_STYLE.substitute(
            colors, pink="#ff97bc" if name == "night" else "#ac225b",
            button=colors["card"], button_line=colors["line"], disabled=colors["muted"],
            disabled_line=colors["line"], stop="#ffffff",
        ))

    def display_context(self):
        screen = QApplication.primaryScreen()
        rect = screen.geometry()
        return {"name": screen.name(), "geometry": [rect.x(), rect.y(), rect.width(), rect.height()],
                "device_pixel_ratio": screen.devicePixelRatio()}

    def build_ui(self):
        central = QWidget()
        self.setCentralWidget(central)
        layout = QVBoxLayout(central)
        layout.setContentsMargins(24, 22, 24, 20)
        layout.setSpacing(14)
        self.title = QLabel("屏幕守护 · 提示 3 秒，5 秒恢复原色")
        self.title.setObjectName("title")
        layout.addWidget(self.title)
        cfg = self.policy.config
        subtitle = QLabel("模拟测量 10 倍速 · 提醒按实际时间显示 · 不启动摄像头" if self.demo else
                          f"普通：{cfg.interval_s:g} 秒一次测量  /  提醒后：约 3 秒一次更新  /  本地处理，不调用豆包")
        subtitle.setObjectName("muted")
        layout.addWidget(subtitle)
        metrics = QHBoxLayout()
        self.value_labels = {}
        for key, title in (("distance", "本次离屏估距"), ("score", "本次坐姿评分"), ("counts", "连续异常点")):
            card = QFrame()
            card.setObjectName("card")
            box = QVBoxLayout(card)
            caption = QLabel(title)
            if key == "distance":
                self.distance_caption = caption
                if not self.demo:
                    caption.setText("离屏估距 · 待确认校准")
            box.addWidget(caption)
            value = QLabel("—")
            value.setObjectName("value")
            box.addWidget(value)
            self.value_labels[key] = value
            metrics.addWidget(card)
        layout.addLayout(metrics)
        row = QHBoxLayout()
        info = QVBoxLayout()
        self.level = QLabel()
        self.level.setObjectName("level")
        info.addWidget(self.level)
        self.status = QLabel()
        self.status.setWordWrap(True)
        info.addWidget(self.status)
        self.reason = QLabel()
        self.reason.setWordWrap(True)
        self.reason.setObjectName("muted")
        info.addWidget(self.reason)
        self.preview = TintPreview()
        row.addLayout(info, 3)
        row.addWidget(self.preview, 2)
        layout.addLayout(row)
        settings_row = QHBoxLayout()
        settings_row.addWidget(QLabel("摄像头"))
        self.camera_index = QSpinBox()
        self.camera_index.setRange(0, 12)
        self.camera_index.setValue(self.settings["camera_index"])
        settings_row.addWidget(self.camera_index)
        settings_row.addWidget(QLabel("尺量校准距离 cm"))
        self.reference = QDoubleSpinBox()
        self.reference.setRange(30, 120)
        self.reference.setValue(self.settings["reference_cm"])
        settings_row.addWidget(self.reference)
        self.autostart = QCheckBox("随桌宠启动")
        self.autostart.setChecked(self.settings["start_with_agent"])
        self.autostart.setEnabled(not self.demo)
        self.autostart.toggled.connect(self.save_preferences)
        settings_row.addWidget(self.autostart)
        self.scenario = QComboBox()
        for label, scenario in (("持续近距 → 升级 → 恢复", "distance"),
                                ("持续低分 → 升级 → 恢复", "posture"),
                                ("缺测：停止升级并撤销", "missing"),
                                ("坐姿与视距同时异常", "both"),
                                ("健康风险 · 心率", "heart_rate_attention"),
                                ("环境风险 · 温湿度", "environment_attention")):
            self.scenario.addItem(label, scenario)
        self.scenario.setVisible(self.demo)
        settings_row.addWidget(self.scenario)
        layout.addLayout(settings_row)
        buttons = QHBoxLayout()
        self.calibrate_button = QPushButton("1. 校准坐姿与距离")
        self.calibrate_button.clicked.connect(self.calibrate)
        self.calibrate_button.setEnabled(not self.demo)
        buttons.addWidget(self.calibrate_button)
        self.start_button = QPushButton("播放 / 重播模拟流程" if self.demo else "2. 开始间歇监测")
        self.start_button.clicked.connect(self.start)
        buttons.addWidget(self.start_button)
        self.pause_button = QPushButton("暂停并恢复屏幕")
        self.pause_button.setObjectName("stop")
        self.pause_button.clicked.connect(lambda: self.pause())
        buttons.addWidget(self.pause_button)
        self.hide_button = QPushButton("隐藏到托盘")
        self.hide_button.clicked.connect(self.hide)
        self.hide_button.setEnabled(QSystemTrayIcon.isSystemTrayAvailable())
        buttons.addWidget(self.hide_button)
        exit_button = QPushButton("退出")
        exit_button.clicked.connect(self.shutdown)
        buttons.addWidget(exit_button)
        layout.addLayout(buttons)
        self.log_view = QTextEdit()
        self.log_view.setReadOnly(True)
        self.log_view.setMinimumHeight(100)
        layout.addWidget(self.log_view, 1)
        self.note = QLabel(f"先用尺子在参考位置自然正坐并校准。阈值：距离 <{cfg.distance_enter_cm:g} cm 或评分 <{cfg.score_enter:g}，分别连续 {cfg.consecutive} 点。\n"
                           f"恢复线：距离 ≥{cfg.distance_exit_cm:g} cm、评分 ≥{cfg.score_exit:g}；稳定约 {cfg.recovery_s:g} 秒后结束加密检查。可点「关闭本次」立即恢复主屏。")
        self.note.setWordWrap(True)
        self.note.setObjectName("muted")
        layout.addWidget(self.note)

    def make_tray(self):
        pix = QPixmap(32, 32)
        pix.fill(QColor("#ed5a99"))
        self.tray = QSystemTrayIcon(QIcon(pix), self)
        menu = QMenu()
        for title, callback in (("显示屏幕守护", self.show_panel), ("关闭本次提醒", self.dismiss_notice),
                                ("暂停并恢复屏幕", lambda: self.pause()),
                                ("稍后提醒 10 分钟", lambda: self.pause(600)), ("退出并恢复屏幕", self.shutdown)):
            action = QAction(title, menu)
            action.triggered.connect(callback)
            menu.addAction(action)
        self.tray.setContextMenu(menu)
        self.tray.activated.connect(lambda reason: self.show_panel() if reason in (
            QSystemTrayIcon.ActivationReason.Trigger, QSystemTrayIcon.ActivationReason.DoubleClick) else None)
        if QSystemTrayIcon.isSystemTrayAvailable():
            self.tray.show()

    def dismiss_notice(self):
        self.overlay.dismiss()
        self.render()

    def show_panel(self):
        self.showNormal()
        self.raise_()
        self.activateWindow()

    def journal(self, event, **fields):
        self.events[event] += 1
        try:
            self.log_file.write(json.dumps({"event": event, "elapsed_s": round(self.clock()-self.started, 3),
                "source": self.policy.source, **fields}, ensure_ascii=False, allow_nan=False)+"\n")
            self.log_file.flush()
        except OSError:
            # Log storage must never prevent the emergency clear path.
            pass

    def message(self, text):
        self.log_view.append(text)
        if self.log_view.document().blockCount() > 180:
            self.log_view.clear()

    def save_preferences(self, *unused):
        if self.demo:
            return
        self.settings.update(camera_index=self.camera_index.value(), reference_cm=self.reference.value(),
                             start_with_agent=self.autostart.isChecked())
        write_json(self.settings_path, self.settings)

    def calibrate(self):
        if self.demo or self.process is not None or self._sync_desktop_quiet():
            return
        self.pause()
        self.save_preferences()
        try:
            screen = guard_geometry(self.calibration_path, self.settings["camera_index"])
        except (OSError, ValueError) as exc:
            self.message(f"请先检查屏幕几何配置。{exc}")
            return
        self.show_distance_method(screen)
        self.message(f'请独立尺量眼位到屏幕的垂距 {self.reference.value():g} cm，自然正坐，保持头眼和双肩清晰。')
        self.launch_worker("calibrate")

    def show_distance_method(self, screen):
        name = "D3 屏幕垂距" if screen else "轴深近似 · 未标定屏幕"
        self.distance_caption.setText(name)
        self.message(f"当前测距方式为{name}。")
        self.journal("range_mode", method="face_geometry_d3" if screen else "face_geometry")

    def start(self):
        if self.closing or (self.running and not self.demo):
            return
        if self.process is not None and not self.stopping:
            return
        self.manual_pause = self.needs_calibration = False
        self.resume_at = None
        # A new open request may arrive before the previous worker releases
        # the camera. tick() retries once both the worker and quiet mode clear.
        if self._sync_desktop_quiet() or self.process is not None:
            self.resume_when_clear = True
            self.render()
            return
        self.resume_when_clear = False
        if not self.demo:
            self.save_preferences()
            try:
                baseline = load_calibration(self.calibration_path, self.settings["camera_index"], self.settings["reference_cm"], self.display_context())
                self.show_distance_method(baseline.face_range.screen)
            except (OSError, ValueError, TypeError) as exc:
                self.needs_calibration = True
                self.message("请先完成本机位校准。" if isinstance(exc, FileNotFoundError)
                             else f"请先完成本机位校准：{exc}")
                self.render()
                return
        self.policy.start()
        self.running = True
        self.overlay.dismiss()
        self.schedule.reset(self.clock())
        if self.demo:
            scenario = self.scenario.currentData()
            if scenario in RISK_KINDS:
                self.running = False
                self.policy.pause()
                self.overlay.notify(scenario)
                self.message(f"模拟{RISK_KINDS[scenario]} · 仅演示短时提醒，不读取传感器。")
                self.render()
                return
            self.demo_rows = demo_samples(scenario)
            self.demo_started, self.demo_index = self.clock(), 0
        self.journal("started")
        self.message("模拟流程开始，时间 10 倍加速。" if self.demo else f"监测开始：摄像头每 {self.policy.config.interval_s:g} 秒做一次短时多帧测量，段间关闭。")
        self.render()

    def _sync_desktop_quiet(self, *, periodic=False):
        """A meeting can suspend an active guard, never undo a manual pause."""
        if not self._monitor_desktop or self.closing:
            return False
        now = self.clock()
        if periodic and now < self._next_quiet_check:
            return self.desktop_quiet
        self._next_quiet_check = now + .5
        blocked = desktop_blocked()
        if blocked != self.desktop_quiet:
            self.desktop_quiet = blocked
            if blocked and (self.running or (self.process is not None and not self.stopping)):
                self.pause(for_quiet=True)
            else:
                if blocked:
                    self.overlay.dismiss()
                self.render()
        return blocked

    def pause(self, seconds=None, *, for_quiet=False):
        self.manual_pause = not for_quiet
        self.needs_calibration = False
        self.resume_when_clear = bool(for_quiet and self.running)
        self.running = False
        self.resume_at = self.clock()+seconds if seconds else None
        self.policy.pause()
        self.overlay.dismiss()
        self.stop_worker()
        self.journal("paused", resume_in_s=seconds, desktop_quiet=for_quiet)
        if for_quiet:
            self.message("已进入勿扰，清除遮罩并停止摄像头采集。")
        else:
            self.message("已恢复屏幕，10 分钟后重新开始累计。" if seconds else "已暂停，屏幕已恢复，异常计数清零。")
        self.render()

    def launch_worker(self, mode, slot=None):
        if self.demo:
            raise RuntimeError("demo cannot open a camera worker")
        if self.process is not None or self.closing or self._sync_desktop_quiet():
            return
        self.worker_mode, self.worker_slot = mode, slot
        self.stopping = self.released = False
        self.pending_measurement = self.pending_calibration = self.last_error = None
        self.worker_phase = "launching"
        self.worker_stderr = b""
        self.buffer = b""
        self.job_started = self.clock()
        self.camera_status = "正在启动测量进程"
        process = QProcess(self)
        self.process = process
        process.readyReadStandardOutput.connect(self.read_worker)
        process.readyReadStandardError.connect(self.read_worker_stderr)
        process.finished.connect(self.worker_finished)
        process.errorOccurred.connect(lambda e: self.worker_failed_to_start() if e == QProcess.ProcessError.FailedToStart else None)
        import sys
        process.start(sys.executable, ["-X", "utf8", str(self.worker), "--mode", mode,
            "--calibration", str(self.calibration_path), "--camera-index", str(self.settings["camera_index"]),
            "--reference-cm", str(self.settings["reference_cm"])])
        self.journal("worker_started", mode=mode, slot=slot)
        self.render()

    def read_worker_stderr(self):
        if self.process is not None:
            self.worker_stderr = (self.worker_stderr+bytes(self.process.readAllStandardError()))[-8192:]

    def worker_failed_to_start(self):
        self.last_error = "无法启动项目摄像头子进程。"
        self.worker_finished(2)

    def read_worker(self):
        if self.process is None:
            return
        self.buffer += bytes(self.process.readAllStandardOutput())
        if len(self.buffer) > 65536:
            self.buffer = b""
            self.last_error = "invalid_worker_output"
            self.stop_worker()
            return
        while b"\n" in self.buffer:
            line, self.buffer = self.buffer.split(b"\n", 1)
            try:
                row = json.loads(line)
                phase = row.get("phase")
                if phase == "released":
                    self.released, self.camera_status = True, "关闭"
                elif not self.stopping:
                    if phase == "loading_dependencies":
                        self.camera_status = "正在加载本地视觉依赖"
                    elif phase == "dependencies_ready":
                        self.camera_status = "依赖已就绪，准备打开摄像头"
                    elif phase == "opening_camera":
                        self.camera_status = f'正在打开 {row["camera_index"]} 号摄像头'
                    elif phase == "started":
                        self.camera_status = {"watch": "临时加密检查", "calibrate": "已开启，正在校准"}.get(self.worker_mode, "短时采集中")
                    elif phase == "calibration_progress":
                        self.camera_status = f'校准采集中 {row["samples"]}/{row["target"]}'
                    elif phase == "calibrated":
                        self.pending_calibration = row["calibration"]
                    elif phase == "measurement":
                        if self.worker_mode == "watch":
                            self.accept_measurement(row)
                        else:
                            self.pending_measurement = row
                    elif phase == "error":
                        self.last_error = row.get("hint") or row.get("error_type")
                if phase != self.worker_phase:
                    self.worker_phase = phase
                    self.journal("worker_phase", phase=phase, mode=self.worker_mode)
            except (ValueError, KeyError, TypeError, AttributeError):
                self.last_error = "invalid_worker_result"
        self.render()

    def worker_finished(self, exit_code, exit_status=None):
        if self.process is None:
            return
        self.read_worker()
        self.read_worker_stderr()
        process, self.process = self.process, None
        process.deleteLater()
        self.camera_status = "关闭"
        mode, stopped = self.worker_mode, self.stopping
        self.worker_mode = None
        self.journal("worker_finished", mode=mode, exit_code=exit_code, stopped=stopped, released=self.released)
        if exit_code != 0 and self.worker_stderr:
            self.journal("worker_diagnostics", phase=self.worker_phase,
                         stderr=self.worker_stderr.decode("utf-8", errors="replace")[-8192:])
        if not stopped:
            try:
                if exit_code != 0 or not self.released or self.last_error:
                    raise ValueError(self.last_error or "摄像头进程异常结束。")
                if mode == "calibrate":
                    if not self.pending_calibration:
                        raise ValueError("未获得完整的坐姿与人脸几何校准。")
                    save_calibration(self.calibration_path, self.pending_calibration,
                        self.settings["camera_index"], self.settings["reference_cm"], self.display_context())
                    self.message("校准完成，摄像头已关闭。现在可点击“开始间歇监测”。")
                    self.journal("calibrated")
                elif mode == "burst" and self.running and self.pending_measurement:
                    self.accept_measurement(self.pending_measurement, slot=self.worker_slot)
                elif mode == "watch" and self.running:
                    raise ValueError("加密检查进程提前结束。")
                elif mode == "burst" and self.running:
                    raise ValueError("未获得测量结果。")
            except (OSError, ValueError, TypeError) as exc:
                self.policy.unavailable("camera_error")
                self.overlay.dismiss()
                self.schedule.reset(self.clock(), immediate=False)
                self.message(f"本次未计数，屏幕已恢复：{exc}")
                self.journal("camera_error", hint=str(exc)[:240])
        self.stopping = False
        self.render()
        if self.closing:
            self.finish_shutdown()

    def stop_worker(self):
        if self.process is not None and not self.stopping:
            self.stopping = True
            self.stop_started = self.clock()
            self.camera_status = "正在关闭"
            self.process.write(b'{"command":"stop"}\n')

    def accept_measurement(self, row, slot=None, *, now=None):
        if self._sync_desktop_quiet():
            return
        now = self.clock() if now is None else now
        before = self.policy.state
        previous_causes = self.policy.causes.copy()
        sample = Measurement(row["t"], row.get("distance_cm"), row.get("score"), row.get("source", "invalid"))
        if not self.policy.observe(sample, now, slot=slot):
            return
        self.journal("measurement", sample=asdict(sample), slot=slot,
                     distance_method=row.get("distance_method"), iris_agrees=row.get("iris_agrees"),
                     result=self.policy.snapshot())
        if before != self.policy.state:
            self.journal("transition", previous=before, result=self.policy.snapshot())
            self.message(f'{STATES[before]} → {STATES[self.policy.state]}  ·  {REASONS.get(self.policy.reason, "等待有效测量")}')
        # The demo accelerates measurement time only. A notification always
        # uses real elapsed seconds, independent of the camera/recovery state.
        current = self.clock()
        risks = self.policy.current_risks()
        if risks and (before != self.policy.state or self.policy.causes - previous_causes
                      or current-self._last_guard_notice >= self.policy.config.interval_s):
            self._last_guard_notice = current
            self.overlay.present(self.policy.opacity, risks, assessment=True)
            self.journal("notice", kinds=list(risks), strength=self.policy.opacity)
        if before in ("mild", "strong") and not self.policy.active:
            if self.policy.state == "unavailable":
                self.overlay.dismiss()
            self.stop_worker()
            self.schedule.reset(now, immediate=False)
        self.render(now=now)

    def tick(self):
        now = self.clock()
        while not self.commands.empty():
            self.command(self.commands.get_nowait())
        if self.closing:
            if self.process is None:
                self.finish_shutdown()
            elif now-self.stop_started > 4:
                self.process.kill()
            return
        self.overlay.expire()
        if self.process is not None:
            if self.stopping and now-self.stop_started > 4:
                self.process.kill()
            elif not self.stopping and self.worker_mode != "watch" and now-self.job_started > 40:
                self.last_error = f"启动或校准超过 40 秒；最后阶段：{self.camera_status}。"
                self.process.kill()
        self._sync_desktop_quiet(periodic=True)
        if self.display_context() != self.current_display:
            self.pause()
            self.current_display = self.display_context()
            self.overlay.close()
            self.overlay = self._new_overlay()
            self.message("主屏设置发生变化，已暂停。请重新校准。")
        if not self.desktop_quiet and self.process is None and (
            self.resume_when_clear or (self.resume_at is not None and now >= self.resume_at)
        ):
            self.start()
        if self.running:
            if self.demo:
                virtual = (now-self.demo_started)*10
                while self.demo_index < len(self.demo_rows) and self.demo_rows[self.demo_index][0] <= virtual:
                    t, distance, score, slot = self.demo_rows[self.demo_index]
                    self.accept_measurement({"t": t, "distance_cm": distance, "score": score, "source": "demo"}, slot=slot, now=t)
                    self.demo_index += 1
                self.policy.tick(virtual)
                if self.policy.state == "unavailable":
                    self.overlay.dismiss()
                if self.demo_index == len(self.demo_rows):
                    self.running = False
                    self.message("模拟流程结束，可重新播放。全部数值来自模拟数据。")
                self.render(now=virtual)
            else:
                before = self.policy.state
                if now-self.last_tick > self.policy.config.normal_gap_s:
                    self.policy.unavailable("system_resumed_or_ui_gap")
                    self.stop_worker()
                    self.schedule.reset(now)
                self.policy.tick(now)
                if before != self.policy.state:
                    self.overlay.dismiss()
                    self.journal("transition", previous=before, result=self.policy.snapshot())
                    if self.worker_mode == "watch":
                        self.stop_worker()
                        self.schedule.reset(now, immediate=False)
                if self.process is None:
                    if self.policy.active:
                        self.launch_worker("watch")
                    else:
                        slot = self.schedule.claim(now)
                        if slot is not None:
                            self.launch_worker("burst", slot)
                self.render(now=now)
        elif self.preview.alpha != self.overlay.alpha:
            self.render(now=now)
        self.last_tick = now

    def render(self, *, now=None):
        now = self.clock() if now is None else now
        last = self.policy.last
        self.value_labels["distance"].setText(f'{last.distance_cm:.1f} cm' if last and last.distance_cm is not None else "—")
        self.value_labels["score"].setText(f'{last.score:.0f} 分' if last and last.score is not None else "—")
        n = self.policy.config.consecutive
        self.value_labels["counts"].setText(f'距 {self.policy.counts["distance"]}/{n}  姿 {self.policy.counts["posture"]}/{n}')
        calibrating = self.process is not None and self.worker_mode == "calibrate" and not self.stopping
        level = STATES[self.policy.state]
        waiting = "未开始" if not self.running else ("加密检查中" if self.policy.active else f'下次约 {max(0,self.schedule.next_due-now):.0f} 秒')
        if calibrating:
            level = "正在校准"
            waiting = "请保持参考距离并自然正坐，等待校准进度完成"
        elif self.resume_when_clear:
            level = "等待勿扰结束" if self.desktop_quiet else "正在恢复监测"
            waiting = "等待摄像头释放后恢复监测"
        elif self.needs_calibration:
            level = "请先校准"
            waiting = "请点击“1. 校准坐姿与距离”"
        self.level.setText(level)
        if self.demo:
            waiting = "模拟运行 · 10 倍加速" if self.running else "可播放模拟流程"
        if self.desktop_quiet:
            waiting = ("勿扰中，恢复后重新检查" if self.resume_when_clear or self.resume_at is not None
                       else "勿扰中，已暂停")
        progress = ""
        if self.policy.state == "normal" and now < self.policy.cooldown_until:
            progress = f'\n恢复后冷却还剩 {self.policy.cooldown_until-now:.0f} 秒'
        if self.policy.active:
            if self.policy.recovery_since is not None:
                progress = f'\n正在确认稳定恢复：{max(0,now-self.policy.recovery_since):.0f} / {self.policy.config.recovery_s:g} 秒'
            elif self.policy.unknown_since is not None:
                progress = "\n触发项暂不可测，已暂停升级"
            elif self.policy.state == "mild" and self.policy.bad_since is not None:
                progress = f'\n持续异常：{max(0,now-self.policy.bad_since):.0f} / {self.policy.config.escalate_s:g} 秒后检查升级'
            elif self.policy.bad_since is None:
                progress = "\n已有改善，等待稳定达到恢复线"
        tint_status = (f"主屏变色 {self.overlay.alpha:.0%} · 可从托盘关闭本次提醒"
                       if self.overlay.alpha else "主屏已恢复原色")
        self.status.setText(f'摄像头：{self.camera_status}\n{waiting}\n{tint_status}{progress}')
        if self.overlay.active:
            causes = "、".join(dict.fromkeys(RISK_KINDS[k] for k in self.overlay.details))
            self.reason.setText(f"本次提醒：{causes}\n关闭本次提醒不会暂停监测。")
        elif self.resume_when_clear:
            self.reason.setText("已收到启动请求，点击暂停可取消。")
        elif self.needs_calibration:
            self.reason.setText("尚无匹配当前机位和屏幕的有效校准，摄像头未开启。")
        else:
            causes = "、".join({"distance": "距离偏近", "posture": "坐姿低分"}[c] for c in sorted(self.policy.causes)) or "尚未触发"
            self.reason.setText(f'触发记录：{causes}\n状态：{REASONS.get(self.policy.reason, "等待有效测量")}\n测量不可用时不会凭计时升级。')
        if calibrating:
            self.reason.setText("正在建立个人坐姿与人脸几何距离基线。\n校准期间不累计异常点，也不会触发粉红遮罩。")
        self.preview.alpha = self.overlay.alpha
        self.preview.update()
        busy = self.process is not None
        self.calibrate_button.setEnabled(not self.desktop_quiet and not self.demo and not busy and not self.running)
        self.start_button.setEnabled(not self.desktop_quiet and not busy and not self.closing and (not self.running or self.demo))
        self.camera_index.setEnabled(not self.demo and not busy and not self.running)
        self.reference.setEnabled(not self.demo and not busy and not self.running)
        self.tray.setToolTip(f'HealthDesk 屏幕守护 · {level}')

    def command(self, command):
        kind = risk_command(command)
        if kind:
            if not self.closing and not self.demo and not self._sync_desktop_quiet():
                self.overlay.notify(kind, self.policy.config.mild_alpha)
                self.render()
        elif command == "dismiss":
            self.dismiss_notice()
        elif command == "show":
            self.show_panel()
        elif command == "open" and not self.log_file.closed:
            # The user may reopen while a window close is waiting for release.
            self.closing = False
            self.show_panel()
            self.start()
        elif command == "pause":
            self.pause()
        elif command == "start" or (command == "autostart" and not self.manual_pause):
            self.start()
        elif command == "quit":
            self.shutdown()

    def shutdown(self):
        if self.closing:
            return
        self.closing = True
        self.pause()
        self.stop_started = self.clock()
        if self.process is None:
            self.finish_shutdown()

    def finish_shutdown(self):
        if self.process is not None or self.log_file.closed:
            return
        self.timer.stop()
        if self._desktop_monitor is not None:
            self._desktop_monitor.stop()
            self._desktop_monitor = None
        self.overlay.close()
        self.tray.hide()
        self.journal("closed")
        try:
            write_json(self.run_dir / "summary.json", {"mode": "demo" if self.demo else "camera",
                "event_counts": dict(self.events), "screen_restored": True, "camera_process_running": False})
        except OSError:
            pass
        self.log_file.close()
        self.hide()
        QApplication.instance().quit()

    def closeEvent(self, event):
        event.ignore()
        self.shutdown()
