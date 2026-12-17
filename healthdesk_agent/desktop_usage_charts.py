"""Painter-backed panels for the local usage dashboard. No input or sensor access."""
from __future__ import annotations

from datetime import datetime

from PySide6.QtCore import QEvent, QRectF, Qt
from PySide6.QtGui import QColor, QFont, QLinearGradient, QPainter, QPen
from PySide6.QtWidgets import QToolTip, QWidget

from .desktop_context import CATEGORY_LABELS
from .ui_theme import PALETTES

LEFT = Qt.AlignmentFlag.AlignLeft
CENTER = Qt.AlignmentFlag.AlignHCenter
RIGHT = Qt.AlignmentFlag.AlignRight
NOTICE_LABELS = {"posture": "坐姿", "distance": "视距", "health": "健康", "environment": "环境"}
# Qualitative colours supplement the shared palette for the ten application categories.
LIGHT = ("#4199AB", "#EFA45C", "#9B84C9", "#7DB978", "#CB7187",
         "#4480D6", "#B39361", "#349D80", "#8D9CA2")
DARK = ("#83DFC4", "#F6B466", "#B39FFB", "#A2CD76", "#F68EAA",
        "#7893EE", "#D5C88B", "#46A68E", "#8591A7")


def duration(seconds, *, exact=False):
    if seconds is None:
        return "—"
    hours, minutes = divmod(int(seconds) // 60, 60)
    secs = int(seconds) % 60
    if 0 < seconds < 1:
        return "<1秒"
    result = (f"{hours}小时" if hours else "") + (f"{minutes}分" if minutes or hours else "")
    if not result or (secs and exact):
        result += f"{secs}秒"
    return result


def time_label(timestamp):
    return datetime.fromtimestamp(timestamp).strftime("%H:%M")


def slot_time(i):
    return f"{i // 4:02d}:{(i % 4) * 15:02d}"


class Panel(QWidget):
    """Use the same rectangles for painting, hover details and accessible descriptions."""

    def __init__(self, title, height):
        super().__init__()
        self.title = title
        self.setAccessibleName(title)
        self.setMinimumHeight(height)
        self.colors = PALETTES["sage"]
        self.report = None
        self.regions = []

    def zone(self, rect, description):
        self.regions.append((rect, description))

    def event(self, event):
        if event.type() == QEvent.Type.ToolTip:
            for rect, description in self.regions:
                if rect.contains(event.pos()):
                    QToolTip.showText(event.globalPos(), description, self, rect.toRect())
                    return True
            QToolTip.hideText()
            event.ignore()
            return True
        return super().event(event)

    def label(self, p, x, y, width, text, size=13, color="ink", bold=False, align=LEFT, height=24):
        font = QFont("Microsoft YaHei UI")
        font.setPixelSize(size)
        font.setBold(bold)
        p.setFont(font)
        p.setPen(QColor(self.colors.get(color, color)))
        p.drawText(QRectF(x, y, width, height), align | Qt.AlignmentFlag.AlignVCenter, text)

    @staticmethod
    def rounded(p, rect, brush, radius=5):
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(brush) if isinstance(brush, str) else brush)
        p.drawRoundedRect(rect, radius, radius)

    def paintEvent(self, event):
        if self.report is None:
            return
        self.regions.clear()
        p = QPainter(self)
        try:
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            self.rounded(p, QRectF(self.rect()), self.colors["card"], 16)
            if self.title:
                self.label(p, 22, 15, 200, self.title, 17, bold=True)
            self.draw(p, self.report)
        finally:
            p.end()
        description = "。".join(text for _, text in self.regions)
        if description != self.accessibleDescription():
            self.setAccessibleDescription(description)


class Metrics(Panel):
    def __init__(self):
        super().__init__("", 102)
        self.setAccessibleName("今日概览")

    def draw(self, p, d):
        c = self.colors
        lead, h = self.width() * .245, self.height()
        col = (self.width() - lead) / 4
        bg = QLinearGradient(0, 0, lead, h)
        bg.setColorAt(0, QColor(c["header"]))
        bg.setColorAt(1, QColor(c["hover"] if c["on"] == "#FFFFFF" else c["well"]))
        self.rounded(p, QRectF(0, 0, lead, h), bg, 16)
        # Three small concentric arcs echo the activity ring.
        p.setBrush(Qt.BrushStyle.NoBrush)
        scale = min(1., lead/250)
        for i, color in enumerate(("accent", "glow", "sub")):
            size = (64 - i * 18) * scale
            pen = QPen(QColor(c[color]), 5 * scale)
            pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            p.setPen(pen)
            p.drawArc(QRectF(lead-15*scale-size/2, h-10-size/2, size, size), 90*16, (87-i*17)*16)
        observed = d["observed_seconds"] > 0
        values = [
            ("累计活跃", d["active_seconds"] if observed else None),
            ("空闲 / 锁屏", d["idle_seconds"] if observed else None),
            ("最长连续活跃", d["longest_seconds"]),
            ("应用切换", d["switches"] if observed else None),
            ("会议时长", d["meeting_seconds"] if observed or d["meeting_seconds"] else None),
        ]
        for i, (name, value) in enumerate(values):
            x, w = (lead+(i-1)*col, col) if i else (0, lead)
            if i > 1:
                p.fillRect(QRectF(x, 25, 1, h-50), QColor(c["line"]))
            pad = min(26, w*.1)
            title = "muted" if i else "sub"
            self.label(p, x+pad, 16, w-pad, name, 14, title)
            text, tip = duration(value), duration(value, exact=True)
            if i == 3 and value is not None:
                text = tip = f"{value} 次"
            if i == 2 and d["detail_start"] is not None:
                tip += f"（{time_label(d['detail_start'])} 起）"
            if i == 4:
                tip += "（可与活跃时间重叠）"
            size = min(23, int(w/6.1)) if i else min(30, int(w/8))
            self.label(p, x+pad, 40, w-pad, text, size, "ink" if i else "#FFFFFF", True, height=43)
            self.zone(QRectF(x, 0, w, h), f"{name}  {tip}")


class Distribution(Panel):
    def __init__(self):
        super().__init__("应用分类", 244)

    def draw(self, p, d):
        c = self.colors
        w, h = self.width(), self.height()
        rows = sorted(((k, v) for k, v in d["categories"].items() if v > 0),
                      key=lambda pair: -pair[1])
        total = sum(v for _, v in rows)
        colors = (c["brand"], *(DARK if c == PALETTES["night"] else LIGHT))
        self.label(p, w-180, 15, 158, "占累计活跃时间的比例", 12, "muted", align=RIGHT)
        cx, cy = w*.22, (h+33)/2
        diameter = min(154, h-92, w*.32)
        rect = QRectF(cx-diameter/2, cy-diameter/2, diameter, diameter)
        p.setBrush(Qt.BrushStyle.NoBrush)
        angle = 90*16
        if not total:
            p.setPen(QPen(QColor(c["soft"]), 18))
            p.drawEllipse(rect)
            self.label(p, cx-54, cy-12, 108, "暂无记录", 14, "muted", align=CENTER)
            self.label(p, w*.49, cy-12, w*.5, "还没有前台活跃记录", 14, "muted")
            return
        for i, (_, value) in enumerate(rows):
            pen = QPen(QColor(colors[i]), 18)
            pen.setCapStyle(Qt.PenCapStyle.FlatCap)
            p.setPen(pen)
            span = round(value/total*360*16)
            gap = min(32, span//5) if len(rows) > 1 else 0
            p.drawArc(rect, angle, -(span-gap))
            angle -= span
        percent = f"{rows[0][1]/total:.0%}"
        self.label(p, cx-56, cy-30, 112, percent, 25, bold=True, align=CENTER, height=34)
        self.label(p, cx-56, cy+4, 112, CATEGORY_LABELS[rows[0][0]], 13, "muted", align=CENTER)
        step = min(34, (h-58)/len(rows))
        start = cy - step*len(rows)/2
        x = w*.455
        for i, (key, value) in enumerate(rows):
            y = start + step*i
            label = CATEGORY_LABELS[key]
            percent = f"{value/total:.0%}" if value/total >= .01 else "<1%"
            self.rounded(p, QRectF(x, y+step/2-5, 10, 10), colors[i], 3)
            self.label(p, x+19, y, 90, label, 13, height=step)
            self.label(p, x+86, y, w-x-166, duration(value), 13, bold=True, align=RIGHT, height=step)
            self.label(p, w-76, y, 53, percent, 13, "muted", align=RIGHT, height=step)
            self.zone(QRectF(x-5, y, w-x-10, step), f"{label}  {duration(value, exact=True)}  ·  {percent}")


class Week(Panel):
    def __init__(self):
        super().__init__("近 7 天活跃时长", 244)

    def draw(self, p, d):
        c = self.colors
        w, h = self.width(), self.height()
        self.label(p, w-160, 15, 138, "小时 / 分钟", 12, "muted", align=RIGHT)
        peak = max(1, max(row["active_seconds"] for row in d["trend"]))
        base, step = h-43, (w-36)/7
        for j in range(4):
            p.fillRect(QRectF(22, base-(base-75)*j/3, w-44, 1), QColor(c["soft"]))
        for i, row in enumerate(d["trend"]):
            today = row["date"] == d["date"]
            color = "brand" if today else "muted"
            x = 18+step*i
            sec = row["active_seconds"]
            recorded = row["observed_seconds"] > 0
            bar = max(3, sec/peak*(base-75)) if sec else 0
            bw = min(38, step*.53)
            if bar:
                self.rounded(p, QRectF(x+(step-bw)/2, base-bar, bw, bar),
                             c["brand" if today else "line"], 6)
            value = f"{int(sec)//3600}:{int(sec)//60%60:02d}" if recorded else "—"
            if 0 < sec < 60:
                value = "<1分"
            self.label(p, x, base-bar-26, step, value, 13, color, today, CENTER)
            label = "今天" if today else row["date"][5:].replace("-", "/")
            self.label(p, x, base+6, step, label, 12, color, today, CENTER)
            detail = (f"活跃 {duration(sec, exact=True)}  ·  记录 {duration(row['observed_seconds'], exact=True)}"
                      if recorded else "暂无记录")
            self.zone(QRectF(x, 42, step, h-48), f"{row['date']}  {detail}")


class Day(Panel):
    def __init__(self):
        super().__init__("今日时间轴", 143)

    def draw(self, p, d):
        w, base, c = self.width(), self.height()-39, self.colors
        start = d["detail_start"]
        caption = f"{time_label(start)} 起记录  ·  每格 15 分钟" if start is not None else "暂无分时明细"
        self.label(p, 126, 16, 245, caption, 12, "muted")
        idle = "#FFBF83" if c == PALETTES["night"] else "#E9A45F"
        unknown = "#8997AD"
        for x, color, label in [(w-356, c["brand"], "活跃"), (w-293, idle, "空闲 / 锁屏"),
                                (w-183, unknown, "状态未知"), (w-93, c["soft"], "无记录")]:
            self.rounded(p, QRectF(x, 23, 10, 10), color, 3)
            self.label(p, x+16, 16, 85, label, 12, "muted")
        now = datetime.fromtimestamp(d["as_of"])
        minutes = now.hour*60 + now.minute + now.second/60
        step = (w-62)/96
        for i, bucket in enumerate(d["bins"]):
            x = 31+step*i
            if i*15 > minutes:
                break
            seconds = bucket["observed_seconds"]
            description = f"{slot_time(i)} – {slot_time(i+1)}"
            if (i+1)*15 > minutes:
                description = f"{slot_time(i)} – {now:%H:%M:%S}"
            width = step-2
            self.rounded(p, QRectF(x, 53, width, base-53), c["soft"], 2)
            y = base
            unmatched = seconds - bucket["active_seconds"] - bucket["idle_seconds"]
            for value, color, label in [(bucket["active_seconds"], c["brand"], "活跃"),
                                        (bucket["idle_seconds"], idle, "空闲 / 锁屏"),
                                        (unmatched, unknown, "状态未知")]:
                if color == unknown and value < .001:
                    continue
                if value:
                    size = max(2, (base-53)*value/max(900, seconds))
                    y -= size
                    self.rounded(p, QRectF(x, y, width, size), color, 2)
                if seconds:
                    description += f"\n{label}  {duration(value, exact=True)}"
            if not seconds:
                description += "\n暂无分时记录"
            else:
                description += f"\n已记录  {duration(seconds, exact=True)}"
            self.zone(QRectF(x-1, 48, step, base-41), description)
        for i in range(9):
            x = 31+i*step*12
            self.label(p, x-28, base+5, 56, f"{i*3:02d}:00", 12, "muted", align=CENTER)
        if start is None:
            self.rounded(p, QRectF(w/2-153, 61, 306, 34), c["card"], 9)
            if not d["enabled"]:
                message = "暂时无法读取记录" if d["unavailable"] else "启用本地桌面活动判断后开始记录"
            else:
                message = "仅有日汇总，重启旧版采样程序后开始记录" if d["observed_seconds"] else "等待今天的第一段有效记录"
            self.label(p, w/2-150, 66, 300, message, 13, "muted", align=CENTER)


class Notices(Panel):
    def __init__(self):
        super().__init__("今日提醒", 113)

    def draw(self, p, d):
        w, step = self.width(), (self.width()-32)/4
        start = d["notices_start"]
        caption = "暂无计数记录" if start is None else f"{time_label(start)} 起  ·  按弹窗类别计次"
        self.label(p, w-218, 15, 196, caption, 12, "muted", align=RIGHT)
        for i, (key, label) in enumerate(NOTICE_LABELS.items()):
            x = 16+i*step
            n = d["notices"][key] if start is not None else None
            value = str(n) if n is not None else "—"
            self.rounded(p, QRectF(x+4, 51, step-8, 44), self.colors["soft"], 10)
            self.label(p, x+step/2-38, 61, 34, label, 14, "muted")
            self.label(p, x+step/2-3, 60, 45, value, 18, "brand", True, CENTER)
            self.zone(QRectF(x, 51, step, 44), f"{label}提醒  {value}")
