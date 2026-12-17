"""Local, read-only view of today's desktop activity in the user's time zone."""
from __future__ import annotations

import sys
from datetime import datetime

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QApplication, QBoxLayout, QDialog, QFrame, QHBoxLayout, QLabel, QPushButton,
    QScrollArea, QVBoxLayout, QWidget,
)

from .desktop_context import CATEGORY_LABELS, STALE_SECONDS
from .desktop_usage import usage_report
from .desktop_usage_charts import Day, Distribution, Metrics, Notices, Week, duration
from .desktop_usage_control import bind_pet_controls
from .qt_theme import PALETTES, QtTheme

TITLE = "今日电脑使用情况"
INTERVAL_MS = 10_000
ENABLE = "右键小加，选择「HealthDesk 健康 → 办公活动与勿扰…」，勾选「启用本地桌面活动判断」并保存。"
GUIDE = (
    ("统计范围", "按电脑当地时间从零点统计至最近一次有效采样。每 10 秒更新，也可按 F5。"
     "移到图表上可查看具体时长。旧版只有日汇总，分时、连续活跃和提醒从新版开始记录。"),
    ("活跃与空闲", "活跃指未锁屏且判定为非空闲的前台时间。Windows 连续 3 分钟无输入才判为空闲，备用信号以 ActivityWatch 为准。空闲或锁屏不能证明已经休息。"
     "输入状态未知时只计入记录时长。会议可能与其他活动重叠，请勿相加。"),
    ("连续活跃与应用切换", f"换应用不打断连续活跃。空闲、锁屏、状态未知、采样重启、跨日或超过 {STALE_SECONDS} 秒的缺口会重新计时。"
     "仅相邻活跃样本间切换应用才计次。手动设置的「工作」状态单独记录。"),
    ("时间轴与趋势", "每格 15 分钟，灰蓝色表示输入状态未知，浅色表示无记录。未来时段留白。"
     "近 7 天包含今天，横线表示缺少记录。"),
    ("提醒与隐私", "按弹窗实际显示的类别计数，同一弹窗同类只记一次。模拟和聊天气泡不计。本地存储持续繁忙时可能漏计。"
     "数据仅在本机汇总，保留最近 7 个自然日，不保存窗口标题或网址。"),
    ("如何开始记录", ENABLE + "保持小加、Agent 或屏幕守护至少一项运行。打开此窗口不会启动监测。"),
)

_STYLE = """
    QWidget#usage, QWidget#body, QDialog, QScrollArea, QScrollArea > QWidget {
        background: %(bg)s; }
    QLabel, QPushButton { font-family: 'Microsoft YaHei UI'; font-size: 14px;
        color: %(ink)s; background: transparent; }
    QLabel#title { font-weight: bold; font-size: 25px; }
    QLabel#stamp { color: %(muted)s; font-size: 13px; }
    QLabel#live, QLabel#paused { border-radius: 12px; background: %(tint)s; padding: 5px 11px;
        font-size: 13px; color: %(good)s; font-weight: bold; }
    QLabel#paused { color: %(warn)s; background: %(card)s; }
    QLabel#hint { background: %(card)s; border-radius: 12px; padding: 13px 18px; color: %(warn)s; }
    QFrame#summary { background: %(card)s; border-radius: 16px; }
    QLabel#heading { font-weight: bold; font-size: 17px; }
    QLabel#detail { font-size: 14px; color: %(muted)s; }
    QPushButton { background: %(card)s; padding: 8px 16px; border: 1px solid %(line)s;
        border-radius: 10px; font-weight: bold; }
    QPushButton#refresh { background: %(brand)s; color: %(on)s; border-color: %(brand)s; }
    QPushButton:hover, QPushButton#refresh:hover { background: %(hover)s; color: %(on)s; }
    QPushButton:focus { border: 2px solid %(accent)s; padding: 7px 15px; }
    QToolTip { background: %(card)s; color: %(ink)s; border: 1px solid %(line)s;
        font: 13px 'Microsoft YaHei UI'; padding: 6px; }
    QScrollBar:vertical { width: 10px; background: %(bg)s; }
    QScrollBar::handle:vertical { background: %(line)s; min-height: 35px; border-radius: 5px; }
    QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height: 0; }
"""


def status(d):
    if d["unavailable"]:
        return "读取失败", "暂时无法读取本地统计。请稍后刷新，窗口也会自动重试。"
    if not d["enabled"]:
        return "未启用", ENABLE
    at = d["last_sample"]
    if at is None:
        return "等待采样", "暂未收到实时数据。请保持小加、Agent 或屏幕守护运行。"
    if d["as_of"] - at > STALE_SECONDS:
        last = datetime.fromtimestamp(at).strftime("%m月%d日 %H:%M:%S")
        return "采样中断", f"上次采样在 {last}。中断时段不计入使用时长。"
    if d.get("source_available") is False:
        return "信号中断", "暂时无法获取桌面活动信号。已记录的数据保留，缺失时段不会推算。"
    if not d["observed_seconds"]:
        return "等待记录", "今天还没有有效的桌面活动记录。数据到达后将自动更新。"
    return "每 10 秒更新", ""


def summary(d):
    if not d["enabled"]:
        return "暂无统计数据。"
    if not d["observed_seconds"]:
        return "收到有效记录后，这里会显示今天的使用小结。"
    if not d["active_seconds"]:
        if d["observed_seconds"] - d["idle_seconds"] > .01:
            return "有些时段无法判断键鼠状态，这部分只计入已记录时间。"
        return "尚未记录到键鼠活跃时间。空闲或锁屏时长不能说明实际休息了多久。"
    key = max(d["categories"], key=d["categories"].get)
    lead = f"{CATEGORY_LABELS[key]}用时最多，累计 {duration(d['categories'][key])}。"
    if d["longest_seconds"] is None:
        return lead + "重启正在运行的小加、Agent 和屏幕守护后，可记录分时明细。"
    counts = d["notices"]
    if counts["posture"] or counts["distance"]:
        return lead + "下次切换任务时，可以顺手检查坐姿和视距。"
    return lead + "完成手头的任务后，可以起身活动一下。"


def label(text, name, *, wrap=False):
    widget = QLabel(text)
    widget.setObjectName(name)
    widget.setWordWrap(wrap)
    widget.setTextFormat(Qt.TextFormat.PlainText)
    return widget


class DesktopUsageWindow(QWidget):
    def __init__(self, *, reader=usage_report):
        super().__init__()
        self.reader = reader
        self.setWindowTitle(TITLE)
        self.setObjectName("usage")
        self.setMinimumSize(720, 450)
        area = self.screen().availableGeometry()
        self.resize(min(1100, area.width()-36), min(776, area.height()-56))
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        header = QHBoxLayout()
        header.setContentsMargins(26, 18, 24, 16)
        header.setSpacing(12)
        info = QVBoxLayout()
        info.setSpacing(4)
        info.addWidget(label(TITLE, "title"))
        self.stamp = label("", "stamp")
        info.addWidget(self.stamp)
        header.addLayout(info, 1)
        self.state = label("", "live")
        header.addWidget(self.state, alignment=Qt.AlignmentFlag.AlignVCenter)
        self.help_button = QPushButton("统计说明")
        self.help_button.clicked.connect(self.show_guide)
        header.addWidget(self.help_button)
        self.refresh_button = QPushButton("刷新")
        self.refresh_button.setObjectName("refresh")
        self.refresh_button.setToolTip("立即更新（F5）")
        self.refresh_button.clicked.connect(self.refresh)
        self.shortcut = QShortcut(QKeySequence("F5"), self)
        self.shortcut.activated.connect(self.refresh)
        header.addWidget(self.refresh_button)
        root.addLayout(header)

        scroll = QScrollArea()
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        root.addWidget(scroll)
        body = QWidget()
        body.setObjectName("body")
        content = QVBoxLayout(body)
        content.setContentsMargins(22, 0, 22, 20)
        content.setSpacing(14)
        self.hint = label("", "hint", wrap=True)
        content.addWidget(self.hint)
        self.metrics = Metrics()
        self.distribution, self.week = Distribution(), Week()
        self.day, self.notices = Day(), Notices()
        self.panels = (self.metrics, self.distribution, self.week, self.day, self.notices)
        content.addWidget(self.metrics)
        self.pair = QBoxLayout(QBoxLayout.Direction.LeftToRight)
        self.pair.setSpacing(14)
        self.pair.addWidget(self.distribution, 54)
        self.pair.addWidget(self.week, 46)
        content.addLayout(self.pair, 3)
        content.addWidget(self.day, 1)
        self.footer = QBoxLayout(QBoxLayout.Direction.LeftToRight)
        self.footer.setSpacing(14)
        self.footer.addWidget(self.notices, 54)
        card = QFrame()
        card.setObjectName("summary")
        card.setMinimumHeight(113)
        details = QVBoxLayout(card)
        details.setContentsMargins(22, 14, 22, 14)
        details.setSpacing(4)
        details.addWidget(label("今日小结", "heading"))
        self.note = label("", "detail", wrap=True)
        details.addWidget(self.note, 1)
        self.footer.addWidget(card, 46)
        content.addLayout(self.footer)
        scroll.setWidget(body)

        self.theme = QtTheme(self, self.apply_theme)
        self.refresh()
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.refresh)
        self.timer.start(INTERVAL_MS)

    def resizeEvent(self, event):
        direction = (QBoxLayout.Direction.TopToBottom if event.size().width() < 980
                     else QBoxLayout.Direction.LeftToRight)
        self.pair.setDirection(direction)
        self.footer.setDirection(direction)
        super().resizeEvent(event)

    def apply_theme(self, name):
        colors = PALETTES[name]
        self.setStyleSheet(_STYLE % colors)
        for panel in self.panels:
            panel.colors = colors
            panel.update()

    def refresh(self):
        report = self.reader()
        moment = datetime.fromtimestamp(report["as_of"])
        weekday = "一二三四五六日"[moment.weekday()]
        stamp = f"{moment:%m月%d日} 星期{weekday}  ·  截至 {moment:%H:%M:%S}"
        if report["observed_seconds"]:
            stamp += "  ·  已记录 " + duration(report["observed_seconds"])
        self.stamp.setText(stamp)
        state, hint = status(report)
        self.state.setText(state)
        name = "paused" if hint else "live"
        if self.state.objectName() != name:
            self.state.setObjectName(name)
            self.state.style().unpolish(self.state)
            self.state.style().polish(self.state)
        self.hint.setText(hint)
        self.hint.setVisible(bool(hint))
        self.note.setText(summary(report))
        self.distribution.setMinimumHeight(max(244, 60+len(report["categories"])*24))
        for panel in self.panels:
            panel.report = report
            panel.update()

    def show_guide(self):
        dialog = QDialog(self)
        dialog.setWindowTitle("统计说明")
        dialog.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        dialog.resize(min(586, self.width()-30), min(620, self.height()-24))
        root = QVBoxLayout(dialog)
        scroll = QScrollArea()
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setWidgetResizable(True)
        body = QWidget()
        body.setObjectName("body")
        content = QVBoxLayout(body)
        content.setContentsMargins(16, 10, 16, 10)
        for title, paragraph in GUIDE:
            content.addWidget(label(title, "heading"))
            content.addWidget(label(paragraph, "detail", wrap=True))
            content.addSpacing(8)
        scroll.setWidget(body)
        root.addWidget(scroll)
        close = QPushButton("知道了")
        close.clicked.connect(dialog.accept)
        root.addWidget(close, alignment=Qt.AlignmentFlag.AlignRight)
        dialog.open()


def main():
    app = QApplication(sys.argv)
    window = DesktopUsageWindow()
    bind_pet_controls(window)
    window.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
