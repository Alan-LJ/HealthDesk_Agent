"""Standalone Qt evidence replay. Opening the demo never opens a camera or calls an API."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
from string import Template
import sys

from PySide6.QtCore import QRectF, Qt, QTimer
from PySide6.QtGui import QColor, QFont, QFontDatabase, QPainter, QPen, QPixmap
from PySide6.QtWidgets import (
    QApplication, QFrame, QHBoxLayout, QLabel, QListWidget, QMainWindow,
    QPlainTextEdit, QPushButton, QSlider, QTabWidget, QVBoxLayout, QWidget,
)

if __package__:
    from .head_eye_demo_data import (
        CATEGORIES, DECISIONS, DEFAULT_DEMO, REASONS, export_run, load_demo, local_images, summary,
    )
    from .qt_theme import PALETTES, QtTheme
else:
    from head_eye_demo_data import (
        CATEGORIES, DECISIONS, DEFAULT_DEMO, REASONS, export_run, load_demo, local_images, summary,
    )
    from qt_theme import PALETTES, QtTheme

_STYLE = Template("""
QWidget { background: $bg; color: $ink; font-family: 'Microsoft YaHei'; font-size: 13px; }
QFrame#panel { background: $card; border: 1px solid $line; border-radius: 12px; }
QFrame#panel QLabel { background: transparent; border: none; }
QLabel#muted { color: $muted; font-size: 12px; }
QLabel#eyebrow { color: $brand; font-size: 12px; font-weight: 600; }
QLabel#heading { font-size: 27px; font-weight: 700; }
QLabel#number { font-size: 28px; color: $brand; font-weight: 700; }
QLabel#section { font-size: 16px; font-weight: 600; }
QLabel#verdict { font-size: 21px; color: $warn; font-weight: 600; }
QListWidget { background: $card; border: none; outline: none; }
QListWidget::item { padding: 13px 10px; border-radius: 6px; margin: 2px 0; color: $item; }
QListWidget::item:selected { background: $tint; color: $hover; }
QListWidget::item:hover { background: $soft; }
QPushButton { background: $button; border: 1px solid $button_line; border-radius: 7px; padding: 9px 14px; }
QPushButton:hover { background: $button_hover; }
QPushButton#primary { color: $on; background: $primary; border-color: $primary_line; }
QSlider::groove:horizontal { height: 5px; background: $groove; border-radius: 2px; }
QSlider::handle:horizontal { background: $slider; width: 14px; margin: -5px 0; border-radius: 7px; }
QTabWidget::pane { border: none; }
QTabBar::tab { background: $card; color: $tab; padding: 10px 15px; }
QTabBar::tab:selected { color: $active; border-bottom: 2px solid $active; }
QPlainTextEdit { background: $card; border: none; padding: 8px; color: $text; }
""")
# Original colors for the comparison gallery.
STYLE = _STYLE.substitute(
    bg="#0b1220", ink="#e8edf6", card="#121e30", line="#233249",
    muted="#92a5be", brand="#56dac9", warn="#f3c878", item="#aebdd1",
    tint="#203d4c", hover="#75eedb", soft="#1b2d43", button="#20324a",
    button_line="#36516b", button_hover="#2c4660", primary="#167c75", primary_line="#249e93",
    groove="#2b3d55", slider="#66dfcb", tab="#94a8c3", active="#6fe2cf",
    text="#b8c9dc", on="#e8edf6",
)


def label(text="", name=None, wrap=False):
    widget = QLabel(text)
    widget.setTextFormat(Qt.TextFormat.PlainText)
    if name:
        widget.setObjectName(name)
    widget.setWordWrap(wrap)
    return widget


def panel():
    widget = QFrame()
    widget.setObjectName("panel")
    layout = QVBoxLayout(widget)
    layout.setContentsMargins(18, 16, 18, 16)
    layout.setSpacing(10)
    return widget, layout


class EvidenceCanvas(QWidget):
    """A deliberately schematic avatar; never presented as measured keypoints."""
    def __init__(self):
        super().__init__()
        self.frame = None
        self.image_path = None
        self.colors = {}
        self.setMinimumSize(380, 255)

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.fillRect(self.rect(), QColor(self.colors.get("well", "#0d1929")))
        w, h = self.width(), self.height()
        if self.image_path:
            pix = QPixmap(str(self.image_path))
            pix = pix.scaled(w, h, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation)
            p.drawPixmap((w-pix.width())//2, (h-pix.height())//2, pix)
        else:
            p.setPen(QPen(QColor(self.colors.get("header", "#182b3d")), 1))
            for x in range(0, w, 32):
                p.drawLine(x, 0, x, h)
            for y in range(0, h, 32):
                p.drawLine(0, y, w, y)
            p.setPen(QPen(QColor(self.colors.get("accent", "#2c645f")), 2))
            p.setBrush(QColor(self.colors.get("header", "#17353e")))
            p.drawRoundedRect(QRectF(w*.29, h*.60, w*.42, h*.25), 36, 36)
            head = (self.frame or {}).get("observation") or {}
            p.save()
            p.translate(w*.5, h*.41)
            p.rotate(14 if head.get("head") == "down" else (-15 if head.get("head") == "turned" else 0))
            p.drawEllipse(QRectF(-45, -63, 90, 114))
            p.setPen(QPen(QColor(self.colors.get("glow", "#62d7c3")), 3))
            p.drawLine(-23, -10, -12, -10)
            p.drawLine(12, -10, 23, -10)
            p.drawLine(-12, 24, 12, 24)
            p.restore()
            p.setFont(QFont("Microsoft YaHei", 10))
            p.setPen(QColor(self.colors.get("sub", "#8da9bd")))
            p.drawText(QRectF(8, h-36, w-16, 25), Qt.AlignmentFlag.AlignCenter,
                       "脱敏示意 · 非原始画面 / 非实测关键点")
        p.setPen(QColor(self.colors.get("glow", "#70e4d1")))
        p.setFont(QFont("Consolas", 10))
        if self.frame:
            p.drawText(15, 25, f'{self.frame["id"].upper()}  /  t = {self.frame["t_s"]:.2f} s')
        p.end()


class DemoWindow(QMainWindow):
    def __init__(self, data, images=None):
        super().__init__()
        self.data, self.images = data, images
        self.clips = data["clips"]
        self.clip_index = 0
        self.frame_index = 0
        self.setWindowTitle("HealthDesk-VLM · 视觉证据回放")
        self.resize(1520, 980)
        self.setMinimumSize(1240, 900)
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.advance)
        self.timer.setInterval(1200)
        root = QWidget()
        self.setCentralWidget(root)
        layout = QVBoxLayout(root)
        layout.setContentsMargins(26, 22, 26, 16)
        layout.setSpacing(16)

        header = QHBoxLayout()
        title = QVBoxLayout()
        title.addWidget(label("HEALTHDESK  /  VISION + GEOMETRY", "eyebrow"))
        title.addWidget(label("让每一次判断，都有证据可回放", "heading"))
        header.addLayout(title)
        header.addStretch()
        source = label("真实 API 结果回放\n离线运行 · 不调用模型 · 不启动摄像头", "muted")
        source.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        header.addWidget(source)
        layout.addLayout(header)

        stats = summary(data)
        metrics = QHBoxLayout()
        for value, caption in (
            (str(stats["clips"]), "采集片段"), (str(stats["frames"]), "证据帧"),
            (f'{stats["vlm_ok"]}/{stats["clips"]}', "模型调用成功"),
            (str(stats["distance"].get("abstain", 0)), "视距结论保留判断"),
            (str(stats["posture_conflicts"]), "姿态证据冲突"),
        ):
            card, box = panel()
            box.setSpacing(2)
            box.addWidget(label(value, "number"))
            box.addWidget(label(caption, "muted"))
            metrics.addWidget(card)
        layout.addLayout(metrics)

        body = QHBoxLayout()
        body.setSpacing(16)
        side, box = panel()
        side.setFixedWidth(210)
        box.addWidget(label("01 / 选择片段", "section"))
        box.addWidget(label("按采集顺序排列\n编号不代表人工真值", "muted", True))
        self.clip_list = QListWidget()
        for i, clip in enumerate(self.clips):
            dist = clip["review"]["geometry"]["distance_cm"]
            text = f"{dist:.1f} cm" if dist is not None else "测距不可用"
            self.clip_list.addItem(f'{i+1:02d}   {text}')
        box.addWidget(self.clip_list)
        body.addWidget(side)

        center, box = panel()
        self.clip_title = label("", "section")
        box.addWidget(self.clip_title)
        self.canvas = EvidenceCanvas()
        box.addWidget(self.canvas, 1)
        self.frame_caption = label("", "muted")
        box.addWidget(self.frame_caption)
        control = QHBoxLayout()
        self.play = QPushButton("播放证据帧")
        self.play.setObjectName("primary")
        self.play.clicked.connect(self.toggle_play)
        control.addWidget(self.play)
        self.slider = QSlider(Qt.Orientation.Horizontal)
        self.slider.valueChanged.connect(self.select_frame)
        control.addWidget(self.slider, 1)
        box.addLayout(control)
        self.frame_numbers = label("", "eyebrow")
        box.addWidget(self.frame_numbers)
        self.measurement = label("", "section", True)
        box.addWidget(self.measurement)
        self.geometry_detail = label("", "muted", True)
        box.addWidget(self.geometry_detail)
        box.addWidget(label("厘米值来自个人校准的虹膜几何估算；VLM 不负责测距。", "muted", True))
        body.addWidget(center, 5)

        right, box = panel()
        box.addWidget(label("03 / 视觉复核与融合", "section"))
        self.model_label = label(f'视觉复核模型\n{data.get("model") or "未记录模型"}', "muted", True)
        box.addWidget(self.model_label)
        self.visual = label("", "eyebrow", True)
        box.addWidget(self.visual)
        box.addWidget(label("豆包逐帧证据", "muted"))
        self.evidence = label("", wrap=True)
        self.evidence.setMinimumHeight(86)
        box.addWidget(self.evidence)
        self.distance_verdict = label("", "verdict")
        box.addWidget(self.distance_verdict)
        self.distance_reason = label("", wrap=True)
        box.addWidget(self.distance_reason)
        self.posture_verdict = label("", "section")
        box.addWidget(self.posture_verdict)
        self.posture_reason = label("", "muted", True)
        box.addWidget(self.posture_reason)
        self.tabs = QTabWidget()
        self.explanation = QPlainTextEdit()
        self.explanation.setReadOnly(True)
        self.event_json = QPlainTextEdit()
        self.event_json.setReadOnly(True)
        self.event_json.setFont(QFont("Consolas", 10))
        self.tabs.addTab(self.explanation, "为什么这样判断")
        self.tabs.addTab(self.event_json, "结构化事件")
        box.addWidget(self.tabs, 1)
        body.addWidget(right, 5)
        layout.addLayout(body, 1)

        footer, box = panel()
        box.setContentsMargins(18, 12, 18, 12)
        box.addWidget(label("采集与个人校准   →   本地几何特征 + 豆包多帧语义   →   质量 / 时序 / 冲突检查   →   事件与证据回放", "eyebrow", True))
        box.addWidget(label("当前为单人 Pilot 链路演示，标签待复核，未报告识别准确率；本回放不发送桌宠通知。", "muted", True))
        layout.addWidget(footer)
        self.clip_list.currentRowChanged.connect(self.select_clip)
        self.clip_list.setCurrentRow(0)
        self.theme = QtTheme(self, self._apply_theme)

    def _apply_theme(self, name):
        colors = PALETTES[name]
        self.setStyleSheet(_STYLE.substitute(
            colors, item=colors["muted"], button=colors["soft"], button_line=colors["line"],
            button_hover=colors["tint"], primary=colors["brand"], primary_line=colors["brand"],
            groove=colors["line"], slider=colors["brand"], tab=colors["muted"],
            active=colors["brand"], text=colors["ink"],
        ))
        self.canvas.colors = colors
        self.canvas.update()

    def stop(self):
        self.timer.stop()
        self.play.setText("播放证据帧")

    def select_clip(self, index):
        if not 0 <= index < len(self.clips):
            return
        self.stop()
        self.clip_index = index
        self.frame_index = 0
        self.slider.setRange(0, len(self.clips[index]["frames"])-1)
        self.slider.setValue(0)
        self.render()

    def select_frame(self, index):
        self.frame_index = index
        self.render()

    def toggle_play(self):
        if self.timer.isActive():
            self.stop()
        else:
            if self.frame_index == len(self.clips[self.clip_index]["frames"])-1:
                self.slider.setValue(0)
            self.timer.start()
            self.play.setText("暂停回放")

    def advance(self):
        if self.frame_index + 1 < len(self.clips[self.clip_index]["frames"]):
            self.slider.setValue(self.frame_index + 1)
        else:
            self.stop()

    def render(self):
        clip = self.clips[self.clip_index]
        frame = clip["frames"][self.frame_index]
        review, features = clip["review"], frame["features"]
        obs = frame["observation"] or {}
        self.clip_title.setText(f'02 / {clip["title"]} · 证据回放')
        self.canvas.frame = frame
        self.canvas.image_path = self.images[self.clip_index][self.frame_index] if self.images else None
        self.canvas.update()
        self.frame_caption.setText("本地原始采集画面 · 仅本机预览" if self.images else "公开演示模式 · 保留真实数值与模型文本，隐藏原始人像")
        self.frame_numbers.setText("   ".join(f'[{f["id"]}]' if i == self.frame_index else f["id"] for i, f in enumerate(clip["frames"])))
        dist = features.get("screen_distance_cm")
        self.measurement.setText(f'当前帧估距  {dist:.1f} cm' if dist is not None else "当前帧估距  — 质量筛选后不可用")
        self.geometry_detail.setText(
            f'姿态评分 {features.get("score", "—")}  ·  头部 pitch {features.get("head_pitch_deg", "—")}°'
            f'\n片段几何候选：视距 {DECISIONS.get(review["geometry"]["screen_distance"], "—")} / '
            f'坐姿 {DECISIONS.get(review["geometry"]["posture"], "—")}')
        self.visual.setText("  ·  ".join(f'{title} {CATEGORIES.get(obs.get(key), "无观测")}' for key, title in
                                      (("head", "头部"), ("posture", "上身"), ("attention", "注视"))))
        self.evidence.setText(obs.get("evidence", "本片段没有可用的模型观测。"))
        distance, posture = review["screen_distance"], review["posture"]
        self.distance_verdict.setText(f'视距融合：{DECISIONS[distance["decision"]]}')
        self.distance_reason.setText(REASONS.get(distance["reason"], distance["reason"]))
        self.posture_verdict.setText(f'坐姿融合：{DECISIONS[posture["decision"]]}')
        self.posture_reason.setText(REASONS.get(posture["reason"], posture["reason"]))
        latency = clip.get("latency_ms")
        self.explanation.setPlainText(
            f'观测对象：{clip["id"]} / {frame["id"]}\n\n'
            f'视距：{self.distance_reason.text()}\n\n坐姿：{self.posture_reason.text()}\n\n'
            f'距离支持帧：{", ".join(distance["geometry_frame_ids"]) or "无"}\n'
            f'注视支持帧：{", ".join(distance["visual_frame_ids"]) or "无"}\n\n'
            + (f'原始模型调用耗时：{latency/1000:.2f} s\n' if latency is not None else "")
            + '说明由记录字段直接生成，不进行新的模型推理。片段融合结论基于完整窗口，逐帧卡片展示当前帧。')
        self.event_json.setPlainText(json.dumps({"clip_id": clip["id"], "review": review,
            "labels_status": "pending_review", "notification_sent": False}, ensure_ascii=False, indent=2))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group()
    source.add_argument("--demo", type=Path, default=None, help="image-free public replay JSON")
    source.add_argument("--run", type=Path, help="local pipeline run directory")
    parser.add_argument("--show-local-images", action="store_true", help="preview private original images; requires --run")
    parser.add_argument("--clip", type=int, default=1, help="initial clip, one-based")
    parser.add_argument("--snapshot", type=Path, help="save an image-free dashboard PNG and exit")
    parser.add_argument("--self-check", action="store_true", help="exercise every replay frame offscreen and exit")
    args = parser.parse_args(argv)
    if args.show_local_images and (not args.run or args.snapshot):
        parser.error("local images require --run and cannot be used with --snapshot")
    try:
        data = export_run(args.run) if args.run else load_demo(args.demo or DEFAULT_DEMO)
        images = local_images(args.run) if args.show_local_images else None
        if not 1 <= args.clip <= len(data["clips"]):
            raise ValueError("clip number is outside the replay")
        if args.snapshot or args.self_check:
            os.environ["QT_QPA_PLATFORM"] = "offscreen"
        app = QApplication.instance() or QApplication(sys.argv[:1])
        # The offscreen Qt platform has no system font discovery on Windows.
        # Load installed fonts for screenshots; no font assets are redistributed.
        if not QFontDatabase.families() and sys.platform == "win32":
            fonts = Path(os.environ.get("WINDIR", "C:/Windows")) / "Fonts"
            for filename in ("msyh.ttc", "msyhbd.ttc", "consola.ttf"):
                if (fonts / filename).is_file():
                    QFontDatabase.addApplicationFont(str(fonts / filename))
        app.setFont(QFont("Microsoft YaHei", 10))
        window = DemoWindow(data, images)
        window.clip_list.setCurrentRow(args.clip-1)
        window.show()
        app.processEvents()
        if args.self_check:
            for i, clip in enumerate(data["clips"]):
                window.clip_list.setCurrentRow(i)
                for j in range(len(clip["frames"])):
                    window.slider.setValue(j)
                    app.processEvents()
                window.toggle_play()
                window.advance()
                window.stop()
            print(json.dumps({"status": "ok", **summary(data)}, ensure_ascii=False))
            window.close()
            return 0
        if args.snapshot:
            args.snapshot.parent.mkdir(parents=True, exist_ok=True)
            if not window.grab().save(str(args.snapshot), "PNG"):
                raise OSError("could not save dashboard PNG")
            window.close()
            return 0
        return app.exec()
    except (OSError, ValueError, KeyError) as exc:
        parser.exit(2, f"demo could not load replay: {type(exc).__name__}\n")


if __name__ == "__main__":
    raise SystemExit(main())
