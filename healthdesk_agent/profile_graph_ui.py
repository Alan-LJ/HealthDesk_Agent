"""Native PySide6 visualization and editor for the local user profile graph."""

from __future__ import annotations

import argparse
import json
import math
import os
import sys
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Callable

from PySide6.QtCore import QObject, QPointF, QRectF, QRunnable, Qt, QThreadPool, QTimer, Signal
from PySide6.QtGui import QColor, QFont, QFontDatabase, QPainter, QPainterPath, QPalette, QPen, QPolygonF
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QGraphicsObject,
    QGraphicsPathItem,
    QGraphicsScene,
    QGraphicsView,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QMainWindow,
    QMessageBox,
    QPushButton,
    QSplitter,
    QStyle,
    QTabWidget,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from .graph_rules import NODE_VISUALS, RELATION_LABELS
from .qt_theme import PALETTES, QtTheme
from .user_profile import DEFAULT_PET_NAME


def install_ui_font() -> str:
    """Load a local CJK UI font when the active Qt platform exposes no fonts."""

    preferred = ("Microsoft YaHei UI", "Microsoft YaHei", "SimHei")
    families = set(QFontDatabase.families())
    for name in preferred:
        if name in families:
            return name
    if os.name == "nt":
        for path in (
            r"C:\Windows\Fonts\msyh.ttc",
            r"C:\Windows\Fonts\simhei.ttf",
            r"C:\Windows\Fonts\simsun.ttc",
        ):
            font_id = QFontDatabase.addApplicationFont(path)
            if font_id >= 0:
                loaded = QFontDatabase.applicationFontFamilies(font_id)
                if loaded:
                    return loaded[0]
    return QApplication.font().family()


class ProfileGraphApiClient:
    def __init__(self, base_url: str, user_id: str, timeout: float = 15.0) -> None:
        self.base_url = base_url.rstrip("/")
        self.user_id = user_id
        self.timeout = timeout

    def _request(
        self,
        path: str,
        *,
        method: str = "GET",
        params: dict[str, Any] | None = None,
        payload: dict[str, Any] | None = None,
    ) -> Any:
        query = urllib.parse.urlencode(params or {})
        url = f"{self.base_url}{path}" + (f"?{query}" if query else "")
        data = None if payload is None else json.dumps(payload, ensure_ascii=False).encode("utf-8")
        request = urllib.request.Request(
            url,
            data=data,
            method=method,
            headers={"Accept": "application/json", "Content-Type": "application/json; charset=utf-8"},
        )
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:
                return json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="replace")
            try:
                detail = str(json.loads(detail).get("detail") or detail)
            except json.JSONDecodeError:
                pass
            raise RuntimeError(detail) from exc

    def snapshot(self, include_candidates: bool = False) -> dict[str, Any]:
        if include_candidates:
            return self._request(
                "/api/v1/profile-graph/candidate-preview",
                params={"user_id": self.user_id},
            )
        return self._request(
            "/api/v1/profile-graph",
            params={"user_id": self.user_id, "calculate_layout": "true"},
        )

    def search(self, query: str) -> dict[str, Any]:
        return self._request(
            "/api/v1/profile-graph/search",
            params={"user_id": self.user_id, "query": query, "depth": 3},
        )

    def evidence(self, kind: str, subject_id: str) -> list[dict[str, Any]]:
        plural = "nodes" if kind == "node" else "edges"
        return self._request(
            f"/api/v1/profile-graph/{plural}/{subject_id}/evidence",
            params={"user_id": self.user_id},
        )

    def timeline(self) -> list[dict[str, Any]]:
        return self._request(
            "/api/v1/profile-graph/timeline", params={"user_id": self.user_id}
        )

    def latest_paths(self) -> dict[str, list[str]]:
        return self._request(
            "/api/v1/profile-graph/last-agent-paths",
            params={"user_id": self.user_id},
        )

    def edit(self, values: dict[str, Any]) -> dict[str, Any]:
        return self._request(
            "/api/v1/profile-graph/edits", method="POST", payload={"user_id": self.user_id, **values}
        )

    def save_layout(self, positions: dict[str, tuple[float, float]]) -> dict[str, Any]:
        return self._request(
            "/api/v1/profile-graph/layout",
            method="PUT",
            payload={"user_id": self.user_id, "positions": positions},
        )


class _WorkerSignals(QObject):
    finished = Signal(object)
    failed = Signal(str)


class _FunctionWorker(QRunnable):
    def __init__(self, function: Callable[[], Any]) -> None:
        super().__init__()
        self.function = function
        self.signals = _WorkerSignals()

    def run(self) -> None:
        try:
            self.signals.finished.emit(self.function())
        except Exception as exc:  # pragma: no cover - worker boundary
            self.signals.failed.emit(str(exc)[:500])


class GraphNodeItem(QGraphicsObject):
    activated = Signal(str)
    moved = Signal()
    WIDTH = 132.0
    HEIGHT = 54.0

    def __init__(self, node: dict[str, Any], colors: dict[str, str] | None = None) -> None:
        super().__init__()
        self.node = node
        self.colors = colors if colors is not None else {}
        self.edges: list[GraphEdgeItem] = []
        self.setFlags(
            self.GraphicsItemFlag.ItemIsMovable
            | self.GraphicsItemFlag.ItemIsSelectable
            | self.GraphicsItemFlag.ItemSendsGeometryChanges
        )
        self.setCursor(Qt.CursorShape.OpenHandCursor)
        self.setToolTip(str(node.get("label") or ""))
        self.setZValue(2)

    def boundingRect(self) -> QRectF:
        return QRectF(-self.WIDTH / 2, -self.HEIGHT / 2, self.WIDTH, self.HEIGHT)

    def paint(self, painter: QPainter, _option: Any, _widget: Any = None) -> None:
        visual = NODE_VISUALS.get(str(self.node.get("node_type")), NODE_VISUALS["fact"])
        fill = QColor(str(visual["fill"]))
        outline = QColor(str(visual["outline"]))
        if self.node.get("node_type") == "user" and self.colors:
            fill = outline = QColor(self.colors["header"])
        if self.isSelected():
            outline = QColor(self.colors.get("brand", "#0284C7"))
        pen = QPen(outline, 3.0 if self.isSelected() else 1.5)
        if self.node.get("inference_level") == "inferred" or self.node.get("properties", {}).get("candidate"):
            pen.setStyle(Qt.PenStyle.DashLine)
        painter.setPen(pen)
        painter.setBrush(fill)
        rect = self.boundingRect().adjusted(1.5, 1.5, -1.5, -1.5)
        shape = str(visual.get("shape"))
        if shape == "circle":
            painter.drawEllipse(QRectF(-27, -27, 54, 54))
        elif shape == "hex":
            points = QPolygonF(
                [
                    QPointF(rect.left() + 14, rect.top()),
                    QPointF(rect.right() - 14, rect.top()),
                    QPointF(rect.right(), 0),
                    QPointF(rect.right() - 14, rect.bottom()),
                    QPointF(rect.left() + 14, rect.bottom()),
                    QPointF(rect.left(), 0),
                ]
            )
            painter.drawPolygon(points)
        else:
            painter.drawRoundedRect(rect, 7, 7)
        painter.setPen(QColor("#17313F" if self.node.get("node_type") != "user" else "#FFFFFF"))
        font = QFont(QApplication.font().family(), 9)
        font.setBold(self.node.get("node_type") == "user")
        painter.setFont(font)
        metrics = painter.fontMetrics()
        text = metrics.elidedText(str(self.node.get("label") or ""), Qt.TextElideMode.ElideRight, 98)
        painter.drawText(rect.adjusted(10, 0, -10, 0), Qt.AlignmentFlag.AlignCenter, text)
        if self.node.get("status") == "contested":
            painter.setPen(QPen(QColor("#B91C1C"), 2))
            painter.drawText(QRectF(rect.right() - 18, rect.top() + 2, 14, 16), "!")

    def itemChange(self, change: Any, value: Any) -> Any:
        result = super().itemChange(change, value)
        if change == self.GraphicsItemChange.ItemPositionHasChanged:
            for edge in self.edges:
                edge.update_path()
        return result

    def mouseReleaseEvent(self, event: Any) -> None:
        super().mouseReleaseEvent(event)
        self.moved.emit()

    def mouseDoubleClickEvent(self, event: Any) -> None:
        self.activated.emit(str(self.node["node_id"]))
        super().mouseDoubleClickEvent(event)


class GraphEdgeItem(QGraphicsPathItem):
    def __init__(
        self, edge: dict[str, Any], source: GraphNodeItem, target: GraphNodeItem
    ) -> None:
        super().__init__()
        self.edge = edge
        self.source = source
        self.target = target
        source.edges.append(self)
        target.edges.append(self)
        self.setFlags(self.GraphicsItemFlag.ItemIsSelectable)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setToolTip(RELATION_LABELS.get(str(edge.get("relation_type")), str(edge.get("relation_type"))))
        self.setZValue(1)
        self.update_path()

    def update_path(self) -> None:
        start = self.source.pos()
        end = self.target.pos()
        path = QPainterPath(start)
        distance = max(1.0, math.hypot(end.x() - start.x(), end.y() - start.y()))
        curve = min(70.0, distance * 0.18)
        path.cubicTo(
            QPointF(start.x() + curve, start.y()),
            QPointF(end.x() - curve, end.y()),
            end,
        )
        self.setPath(path)

    def paint(self, painter: QPainter, option: Any, widget: Any = None) -> None:
        colors = self.source.colors
        color = QColor(colors.get("bad", "#B91C1C") if self.edge.get("status") == "contested"
                       else colors.get("brand", "#0F6B78"))
        pen = QPen(color, 2.6 if self.isSelected() else 1.5)
        if self.edge.get("inference_level") == "inferred" or self.edge.get("properties", {}).get("candidate"):
            pen.setStyle(Qt.PenStyle.DashLine)
        painter.setPen(pen)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawPath(self.path())
        end = self.path().pointAtPercent(0.88)
        before = self.path().pointAtPercent(0.84)
        angle = math.atan2(end.y() - before.y(), end.x() - before.x())
        arrow = QPolygonF(
            [
                end,
                end - QPointF(math.cos(angle - 0.55) * 9, math.sin(angle - 0.55) * 9),
                end - QPointF(math.cos(angle + 0.55) * 9, math.sin(angle + 0.55) * 9),
            ]
        )
        painter.setBrush(color)
        painter.drawPolygon(arrow)
        midpoint = self.path().pointAtPercent(0.5)
        label = RELATION_LABELS.get(str(self.edge.get("relation_type")), str(self.edge.get("relation_type")))
        font = QFont(QApplication.font().family(), 8)
        painter.setFont(font)
        metrics = painter.fontMetrics()
        width = min(92, metrics.horizontalAdvance(label) + 12)
        label_rect = QRectF(midpoint.x() - width / 2, midpoint.y() - 18, width, 18)
        painter.setPen(QPen(QColor(colors.get("line", "#C5D5DC")), 1))
        painter.setBrush(QColor(colors.get("card", "#FFFFFF")))
        painter.drawRoundedRect(label_rect, 3, 3)
        painter.setPen(QColor(colors.get("ink", "#294955")))
        painter.drawText(label_rect, Qt.AlignmentFlag.AlignCenter, label)


class GraphCanvas(QGraphicsView):
    def __init__(self, scene: QGraphicsScene) -> None:
        super().__init__(scene)
        self.setRenderHints(QPainter.RenderHint.Antialiasing | QPainter.RenderHint.TextAntialiasing)
        self.setDragMode(self.DragMode.RubberBandDrag)
        self.setTransformationAnchor(self.ViewportAnchor.AnchorUnderMouse)
        self.setBackgroundBrush(QColor("#F6FAFB"))

    def wheelEvent(self, event: Any) -> None:
        factor = 1.15 if event.angleDelta().y() > 0 else 1 / 1.15
        current = self.transform().m11()
        if 0.25 <= current * factor <= 4.0:
            self.scale(factor, factor)


class ProfileGraphWindow(QMainWindow):
    def __init__(
        self,
        client: ProfileGraphApiClient | None = None,
        *,
        initial_snapshot: dict[str, Any] | None = None,
        title: str = f"{DEFAULT_PET_NAME} · 用户画像",
    ) -> None:
        super().__init__()
        self.client = client
        self.snapshot: dict[str, Any] = initial_snapshot or {}
        self.node_items: dict[str, GraphNodeItem] = {}
        self.edge_items: dict[str, GraphEdgeItem] = {}
        self.selected_kind: str | None = None
        self.selected_id: str | None = None
        self._workers: set[_FunctionWorker] = set()
        self._evidence_generation = 0
        self.ui_font_family = install_ui_font()
        QApplication.instance().setFont(QFont(self.ui_font_family, 9))
        self.setWindowTitle(title)
        self.resize(960, 680)
        self.setMinimumSize(760, 520)
        self._build_ui()
        self.graph_colors: dict[str, str] = {}
        self.theme = QtTheme(self, self._apply_theme)
        self.layout_save_timer = QTimer(self)
        self.layout_save_timer.setSingleShot(True)
        self.layout_save_timer.setInterval(700)
        self.layout_save_timer.timeout.connect(self._save_layout)
        self.path_poll_timer = QTimer(self)
        self.path_poll_timer.setInterval(3000)
        self.path_poll_timer.timeout.connect(self._poll_agent_paths)
        if client is not None:
            self.path_poll_timer.start()
        if initial_snapshot is not None:
            self._render_snapshot(initial_snapshot)
        elif client is not None:
            self.refresh()

    def _apply_theme(self, name: str) -> None:
        colors = PALETTES[name]
        palette = self.palette()
        for role, key in {
            "Window": "bg", "WindowText": "ink", "Button": "card", "ButtonText": "ink",
            "Base": "card", "AlternateBase": "bg", "Text": "ink", "PlaceholderText": "muted",
            "Light": "card", "Midlight": "soft", "Dark": "line", "Mid": "line", "Shadow": "line",
            "Highlight": "brand", "HighlightedText": "on",
        }.items():
            palette.setColor(getattr(QPalette.ColorRole, role), QColor(colors[key]))
        for role in (QPalette.ColorRole.Text, QPalette.ColorRole.WindowText, QPalette.ColorRole.ButtonText):
            palette.setColor(QPalette.ColorGroup.Disabled, role, QColor(colors["muted"]))
        self.setPalette(palette)
        # Keep the native black arrows legible without touching their icons or sizes.
        tools = QPalette(palette)
        if name == "night":
            tools.setColor(QPalette.ColorRole.Button, QColor(colors["muted"]))
        for button in self.findChildren(QToolButton):
            button.setPalette(tools)
        self.status_label.setStyleSheet(f'color:{colors["muted"]}; padding:4px;')
        self.delete_button.setStyleSheet(f'background-color:{colors["card"]}; color:{colors["bad"]};')
        # Repaint in place so zoom, positions, selection and unsaved edits survive.
        self.graph_colors.update(colors)
        self.canvas.setBackgroundBrush(QColor(colors["card"]))
        self.scene.update()

    def _tool_button(self, icon: Any, tooltip: str, handler: Callable[[], None]) -> QToolButton:
        button = QToolButton()
        button.setIcon(self.style().standardIcon(icon))
        button.setToolTip(tooltip)
        button.setFixedSize(32, 30)
        button.clicked.connect(handler)
        return button

    def _build_ui(self) -> None:
        root = QWidget()
        outer = QVBoxLayout(root)
        outer.setContentsMargins(8, 8, 8, 8)
        outer.setSpacing(7)
        toolbar = QHBoxLayout()
        self.search_input = QLineEdit()
        self.search_input.setPlaceholderText("搜索画像")
        self.search_input.setClearButtonEnabled(True)
        self.search_input.setMaximumWidth(260)
        self.search_input.returnPressed.connect(self.search)
        toolbar.addWidget(self.search_input)
        self.type_filter = QComboBox()
        self.type_filter.addItem("全部类型", "")
        for key, values in NODE_VISUALS.items():
            if key != "user":
                self.type_filter.addItem(str(values["label"]), key)
        self.type_filter.currentIndexChanged.connect(self._apply_filter)
        toolbar.addWidget(self.type_filter)
        self.current_only = QCheckBox("仅当前")
        self.current_only.setChecked(True)
        self.current_only.toggled.connect(self._apply_filter)
        toolbar.addWidget(self.current_only)
        self.candidate_preview = QCheckBox("候选预览")
        self.candidate_preview.setToolTip("只读显示尚未批准提交的历史候选")
        self.candidate_preview.toggled.connect(self.refresh)
        toolbar.addWidget(self.candidate_preview)
        toolbar.addStretch(1)
        toolbar.addWidget(self._tool_button(QStyle.StandardPixmap.SP_ArrowUp, "放大", lambda: self.canvas.scale(1.2, 1.2)))
        toolbar.addWidget(self._tool_button(QStyle.StandardPixmap.SP_ArrowDown, "缩小", lambda: self.canvas.scale(1 / 1.2, 1 / 1.2)))
        toolbar.addWidget(self._tool_button(QStyle.StandardPixmap.SP_DesktopIcon, "适应窗口", self.fit_graph))
        toolbar.addWidget(self._tool_button(QStyle.StandardPixmap.SP_BrowserReload, "刷新", self.refresh))
        outer.addLayout(toolbar)

        splitter = QSplitter(Qt.Orientation.Horizontal)
        self.tabs = QTabWidget()
        graph_page = QWidget()
        graph_layout = QVBoxLayout(graph_page)
        graph_layout.setContentsMargins(0, 0, 0, 0)
        self.scene = QGraphicsScene(self)
        self.scene.selectionChanged.connect(self._selection_changed)
        self.canvas = GraphCanvas(self.scene)
        graph_layout.addWidget(self.canvas)
        self.status_label = QLabel("正在读取画像…")
        self.status_label.setStyleSheet("color:#526873; padding:4px;")
        graph_layout.addWidget(self.status_label)
        self.tabs.addTab(graph_page, "关系图")
        self.timeline_list = QListWidget()
        self.tabs.addTab(self.timeline_list, "时间线")
        self.evidence_list = QListWidget()
        self.tabs.addTab(self.evidence_list, "证据")
        splitter.addWidget(self.tabs)

        details = QWidget()
        details.setMinimumWidth(235)
        details.setMaximumWidth(320)
        detail_layout = QVBoxLayout(details)
        detail_layout.setContentsMargins(10, 4, 4, 4)
        heading = QLabel("画像详情")
        heading.setFont(QFont(self.ui_font_family, 11, QFont.Weight.Bold))
        detail_layout.addWidget(heading)
        self.detail_type = QLabel("未选择")
        self.detail_type.setWordWrap(True)
        detail_layout.addWidget(self.detail_type)
        form = QFormLayout()
        self.value_edit = QLineEdit()
        self.value_edit.setPlaceholderText("值或 JSON")
        form.addRow("内容", self.value_edit)
        self.relation_combo = QComboBox()
        for relation, label in RELATION_LABELS.items():
            self.relation_combo.addItem(label, relation)
        form.addRow("关系", self.relation_combo)
        self.target_combo = QComboBox()
        form.addRow("目标", self.target_combo)
        self.reason_edit = QLineEdit()
        self.reason_edit.setPlaceholderText("更正依据")
        form.addRow("说明", self.reason_edit)
        detail_layout.addLayout(form)
        action_row = QHBoxLayout()
        self.confirm_button = QPushButton("确认")
        self.correct_button = QPushButton("更正")
        action_row.addWidget(self.confirm_button)
        action_row.addWidget(self.correct_button)
        detail_layout.addLayout(action_row)
        action_row2 = QHBoxLayout()
        self.invalidate_button = QPushButton("设为失效")
        self.delete_button = QPushButton("彻底删除")
        self.delete_button.setStyleSheet("color:#B42318;")
        action_row2.addWidget(self.invalidate_button)
        action_row2.addWidget(self.delete_button)
        detail_layout.addLayout(action_row2)
        detail_layout.addStretch(1)
        self.confirm_button.clicked.connect(lambda: self._submit_edit("confirm"))
        self.correct_button.clicked.connect(lambda: self._submit_edit("correct"))
        self.invalidate_button.clicked.connect(lambda: self._submit_edit("invalidate"))
        self.delete_button.clicked.connect(self._confirm_delete)
        splitter.addWidget(details)
        splitter.setSizes([690, 250])
        outer.addWidget(splitter, 1)
        self.setCentralWidget(root)
        self._set_edit_enabled(False)

    def _submit(
        self,
        function: Callable[[], Any],
        completed: Callable[[Any], None],
        failed: Callable[[str], None] | None = None,
    ) -> None:
        worker = _FunctionWorker(function)
        self._workers.add(worker)

        def finish(value: Any) -> None:
            self._workers.discard(worker)
            completed(value)

        def failure(message: str) -> None:
            self._workers.discard(worker)
            (failed or self._show_error)(message)

        worker.signals.finished.connect(finish)
        worker.signals.failed.connect(failure)
        QThreadPool.globalInstance().start(worker)

    def refresh(self) -> None:
        if self.client is None:
            return
        self.status_label.setText("正在读取画像…")
        self._submit(
            lambda: self.client.snapshot(self.candidate_preview.isChecked()),
            self._render_snapshot,
        )
        self._submit(self.client.timeline, self._render_timeline, lambda _message: None)
        self._poll_agent_paths()

    def search(self) -> None:
        query = self.search_input.text().strip()
        if not query:
            self.refresh()
            return
        if self.client is None:
            self._apply_filter()
            return
        self.status_label.setText("正在搜索…")
        self._submit(
            lambda: self.client.search(query),
            lambda value: self._render_snapshot(value["snapshot"]),
        )

    def _fallback_positions(self, nodes: list[dict[str, Any]]) -> dict[str, tuple[float, float]]:
        result: dict[str, tuple[float, float]] = {}
        others = [node for node in nodes if node.get("node_type") != "user"]
        for node in nodes:
            if node.get("node_type") == "user":
                result[str(node["node_id"])] = (0.0, 0.0)
        for index, node in enumerate(others):
            angle = (2 * math.pi * index) / max(1, len(others))
            result[str(node["node_id"])] = (math.cos(angle) * 260, math.sin(angle) * 210)
        return result

    def _render_snapshot(self, snapshot: dict[str, Any]) -> None:
        self.snapshot = snapshot
        self.scene.clear()
        self.node_items.clear()
        self.edge_items.clear()
        nodes = list(snapshot.get("nodes") or [])
        edges = list(snapshot.get("edges") or [])
        positions = dict(snapshot.get("layout") or {}) or self._fallback_positions(nodes)
        for node in nodes:
            item = GraphNodeItem(node, self.graph_colors)
            item.moved.connect(self._layout_changed)
            position = positions.get(str(node["node_id"]), (0.0, 0.0))
            item.setPos(float(position[0]), float(position[1]))
            self.scene.addItem(item)
            self.node_items[str(node["node_id"])] = item
        for edge in edges:
            source = self.node_items.get(str(edge["source_node_id"]))
            target = self.node_items.get(str(edge["target_node_id"]))
            if source is None or target is None:
                continue
            item = GraphEdgeItem(edge, source, target)
            self.scene.addItem(item)
            self.edge_items[str(edge["edge_id"])] = item
        self.target_combo.clear()
        for node in nodes:
            if node.get("node_type") != "user":
                self.target_combo.addItem(str(node.get("label")), str(node["node_id"]))
        self._apply_filter()
        self.scene.setSceneRect(self.scene.itemsBoundingRect().adjusted(-80, -80, 80, 80))
        self.fit_graph()
        QTimer.singleShot(0, self.fit_graph)
        if nodes:
            note = f"{len(nodes)} 个节点 · {len(edges)} 条关系"
            if str(snapshot.get("projection_version") or "").startswith("candidate:"):
                note += " · 候选只读预览"
            if snapshot.get("truncated"):
                note += " · 已按上限截断"
            self.status_label.setText(note)
        else:
            self.status_label.setText("还没有已确认的画像内容")

    def _render_timeline(self, events: list[dict[str, Any]]) -> None:
        self.timeline_list.clear()
        if not events:
            self.timeline_list.addItem("暂无编辑记录")
            return
        labels = {"confirm": "确认", "correct": "更正", "invalidate": "失效", "delete": "删除"}
        for event in events:
            when = str(event.get("created_at") or "").replace("T", " ")[:19]
            self.timeline_list.addItem(
                f"{when}  {labels.get(str(event.get('action')), str(event.get('action')))}"
            )

    def _poll_agent_paths(self) -> None:
        if self.client is None:
            return

        def highlight(value: dict[str, list[str]]) -> None:
            node_ids = set(value.get("node_ids") or [])
            edge_ids = set(value.get("edge_ids") or [])
            if not node_ids and not edge_ids:
                return
            self.scene.blockSignals(True)
            try:
                for node_id, item in self.node_items.items():
                    item.setSelected(node_id in node_ids)
                for edge_id, item in self.edge_items.items():
                    item.setSelected(edge_id in edge_ids)
            finally:
                self.scene.blockSignals(False)
            self.status_label.setText(
                f"已高亮 Agent 使用的 {len(node_ids)} 个节点 · {len(edge_ids)} 条关系"
            )

        self._submit(self.client.latest_paths, highlight, lambda _message: None)

    def _apply_filter(self) -> None:
        node_type = str(self.type_filter.currentData() or "")
        query = self.search_input.text().strip().lower() if self.client is None else ""
        visible_nodes: set[str] = set()
        for node_id, item in self.node_items.items():
            node = item.node
            visible = (
                (not node_type or node.get("node_type") == node_type or node.get("node_type") == "user")
                and (not self.current_only.isChecked() or node.get("status") in {"active", "contested"})
                and (not query or query in str(node.get("label") or "").lower())
            )
            item.setVisible(visible)
            if visible:
                visible_nodes.add(node_id)
        for item in self.edge_items.values():
            item.setVisible(
                item.source.node["node_id"] in visible_nodes
                and item.target.node["node_id"] in visible_nodes
                and (not self.current_only.isChecked() or item.edge.get("status") in {"active", "contested"})
            )

    def _selection_changed(self) -> None:
        selected = self.scene.selectedItems()
        if not selected:
            self.selected_kind = None
            self.selected_id = None
            self.detail_type.setText("未选择")
            self._set_edit_enabled(False)
            return
        item = selected[0]
        if isinstance(item, GraphNodeItem):
            subject = item.node
            self.selected_kind = "node"
            self.selected_id = str(subject["node_id"])
            self.detail_type.setText(
                f"{subject.get('label')}\n{NODE_VISUALS.get(str(subject.get('node_type')), {}).get('label', subject.get('node_type'))}"
            )
            self.value_edit.setText(json.dumps(subject.get("properties", {}).get("value"), ensure_ascii=False))
            candidate = bool(subject.get("properties", {}).get("candidate"))
            can_edit = subject.get("node_type") != "user" and not candidate
            self.relation_combo.setEnabled(False)
            self.target_combo.setEnabled(False)
        elif isinstance(item, GraphEdgeItem):
            subject = item.edge
            self.selected_kind = "edge"
            self.selected_id = str(subject["edge_id"])
            label = RELATION_LABELS.get(str(subject.get("relation_type")), str(subject.get("relation_type")))
            self.detail_type.setText(f"关系：{label}")
            self.value_edit.setText(json.dumps(subject.get("properties", {}).get("value"), ensure_ascii=False))
            index = self.relation_combo.findData(subject.get("relation_type"))
            if index >= 0:
                self.relation_combo.setCurrentIndex(index)
            target_index = self.target_combo.findData(subject.get("target_node_id"))
            if target_index >= 0:
                self.target_combo.setCurrentIndex(target_index)
            candidate = bool(subject.get("properties", {}).get("candidate"))
            can_edit = not candidate
            self.relation_combo.setEnabled(bool(subject.get("source_relation_id")))
            self.target_combo.setEnabled(bool(subject.get("source_relation_id")))
        else:
            return
        self._set_edit_enabled(can_edit)
        if candidate:
            self.evidence_list.clear()
            self.evidence_list.addItem(
                "候选预览（尚未提交）\n"
                + str(subject.get("properties", {}).get("evidence_text") or "暂无原文")
            )
        else:
            self._load_evidence()

    def _load_evidence(self) -> None:
        if self.client is None or self.selected_kind is None or self.selected_id is None:
            return
        self._evidence_generation += 1
        generation = self._evidence_generation
        kind, subject_id = self.selected_kind, self.selected_id

        def completed(values: list[dict[str, Any]]) -> None:
            if generation != self._evidence_generation:
                return
            self.evidence_list.clear()
            if not values:
                self.evidence_list.addItem("暂无证据")
            for value in values:
                self.evidence_list.addItem(
                    f"{str(value.get('observed_at') or '')[:19]}\n{value.get('evidence_text') or ''}"
                )

        self._submit(lambda: self.client.evidence(kind, subject_id), completed)

    def _set_edit_enabled(self, enabled: bool) -> None:
        for widget in (
            self.value_edit, self.reason_edit, self.confirm_button, self.correct_button,
            self.invalidate_button, self.delete_button,
        ):
            widget.setEnabled(enabled)

    def _submit_edit(self, action: str) -> None:
        if self.client is None or not self.selected_kind or not self.selected_id:
            return
        raw = self.value_edit.text().strip()
        try:
            value = json.loads(raw) if raw else None
        except json.JSONDecodeError:
            value = raw
        payload = {
            "target_kind": self.selected_kind,
            "target_id": self.selected_id,
            "action": action,
            "value": value,
            "reason": self.reason_edit.text().strip() or None,
            "relation_type": self.relation_combo.currentData() if self.relation_combo.isEnabled() else None,
            "target_node_id": self.target_combo.currentData() if self.target_combo.isEnabled() else None,
        }
        self._set_edit_enabled(False)

        def completed(_value: Any) -> None:
            self.status_label.setText("画像已更新")
            self.refresh()

        self._submit(lambda: self.client.edit(payload), completed, self._edit_failed)

    def _confirm_delete(self) -> None:
        if not self.selected_id:
            return
        answer = QMessageBox.question(
            self,
            "彻底删除画像",
            "将清除该事实的画像、证据原文和检索投影，并保留不含原文的删除墓碑。确认继续？",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer == QMessageBox.StandardButton.Yes:
            self._submit_edit("delete")

    def _edit_failed(self, message: str) -> None:
        self._set_edit_enabled(True)
        self._show_error(message)

    def _layout_changed(self) -> None:
        self.layout_save_timer.start()

    def _save_layout(self) -> None:
        if self.client is None:
            return
        positions = {
            node_id: (round(item.pos().x(), 2), round(item.pos().y(), 2))
            for node_id, item in self.node_items.items()
        }
        self._submit(lambda: self.client.save_layout(positions), lambda _value: None, lambda _message: None)

    def fit_graph(self) -> None:
        if self.scene.items():
            self.canvas.fitInView(
                self.scene.itemsBoundingRect().adjusted(-30, -30, 30, 30),
                Qt.AspectRatioMode.KeepAspectRatio,
            )

    def _show_error(self, message: str) -> None:
        self.status_label.setText(f"加载失败：{message}")


def main() -> None:
    parser = argparse.ArgumentParser(description="HealthDesk user profile graph")
    parser.add_argument("--api-url", default="http://127.0.0.1:8000")
    parser.add_argument("--user-id", default="desktop-pet-chat")
    parser.add_argument("--pet-name", default=DEFAULT_PET_NAME)
    arguments = parser.parse_args()
    app = QApplication.instance() or QApplication(sys.argv[:1])
    app.setApplicationName("HealthDesk 用户画像")
    client = ProfileGraphApiClient(arguments.api_url, arguments.user_id)
    window = ProfileGraphWindow(client, title=f"{arguments.pet_name} · 用户画像")
    window.show()
    raise SystemExit(app.exec())


if __name__ == "__main__":
    main()
