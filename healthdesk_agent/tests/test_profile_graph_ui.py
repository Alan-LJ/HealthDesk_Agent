import os
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

from healthdesk_agent.profile_graph_ui import GraphNodeItem, ProfileGraphWindow


NOW = "2026-08-30T10:00:00+00:00"


def _node(node_id, node_type, entity, label, sensitivity="normal"):
    return {
        "node_id": node_id,
        "user_id": "ui-user",
        "node_type": node_type,
        "canonical_entity": entity,
        "label": label,
        "properties": {"value": label},
        "sensitivity": sensitivity,
        "status": "active",
        "inference_level": "explicit",
        "confidence": 0.95,
        "first_seen_at": NOW,
        "last_seen_at": NOW,
        "updated_at": NOW,
    }


def _edge(edge_id, source, target, relation, profile_id=None, relation_id=None):
    return {
        "edge_id": edge_id,
        "user_id": "ui-user",
        "source_node_id": source,
        "target_node_id": target,
        "relation_type": relation,
        "source_profile_item_id": profile_id,
        "source_relation_id": relation_id,
        "properties": {"value": True},
        "sensitivity": "health_sensitive" if relation in {"experienced", "caused_by_activity"} else "normal",
        "status": "active",
        "inference_level": "explicit",
        "confidence": 0.95,
        "first_seen_at": NOW,
        "last_seen_at": NOW,
        "updated_at": NOW,
        "superseded_by_edge_id": None,
    }


def _snapshot(long_label=False):
    badminton_label = (
        "羽毛球训练与周末俱乐部活动这个非常长但不会撑大节点的标签"
        if long_label
        else "羽毛球"
    )
    nodes = [
        _node("user", "user", "self", "我"),
        _node("badminton", "activity", "sport.badminton", badminton_label),
        _node("fatty", "health_condition", "health.fatty_liver", "脂肪肝", "health_sensitive"),
        _node("injury", "injury_event", "injury.right_ankle_fracture", "右脚踝骨折", "health_sensitive"),
    ]
    edges = [
        _edge("prefers", "user", "badminton", "prefers", "p1"),
        _edge("condition", "user", "fatty", "has_condition", "p2"),
        _edge("experienced", "user", "injury", "experienced", "p3"),
        _edge("cause", "injury", "badminton", "caused_by_activity", "p3", "r1"),
    ]
    return {
        "user_id": "ui-user",
        "projection_version": "profile-kg-projection-v1",
        "nodes": nodes,
        "edges": edges,
        "truncated": False,
        "layout": {
            "user": [0, 0],
            "badminton": [260, -130],
            "fatty": [-250, -120],
            "injury": [30, 210],
        },
    }


def test_profile_graph_window_renders_graph_and_stable_controls(tmp_path):
    app = QApplication.instance() or QApplication([])
    window = ProfileGraphWindow(initial_snapshot=_snapshot())
    window.show()
    app.processEvents()

    assert window.size().width() >= 760
    assert window.size().height() >= 520
    assert len(window.node_items) == 4
    assert len(window.edge_items) == 4
    assert not window.scene.itemsBoundingRect().isEmpty()
    assert [window.tabs.tabText(index) for index in range(window.tabs.count())] == [
        "关系图", "时间线", "证据"
    ]
    assert window.correct_button.geometry().width() > 40
    assert not window.correct_button.geometry().intersects(window.confirm_button.geometry())

    window.node_items["badminton"].setSelected(True)
    app.processEvents()
    assert window.selected_kind == "node"
    assert "羽毛球" in window.detail_type.text()
    assert window.correct_button.isEnabled()

    screenshot = tmp_path / "profile-graph-default.png"
    assert window.grab().save(str(screenshot))
    assert screenshot.stat().st_size > 20_000
    window.close()


def test_profile_graph_minimum_size_and_long_labels_do_not_resize_nodes(tmp_path):
    app = QApplication.instance() or QApplication([])
    window = ProfileGraphWindow(initial_snapshot=_snapshot(long_label=True))
    window.resize(760, 520)
    window.show()
    app.processEvents()

    item = window.node_items["badminton"]
    assert isinstance(item, GraphNodeItem)
    assert item.boundingRect().width() == 132
    assert item.boundingRect().height() == 54
    assert "不会撑大节点" in item.toolTip()
    assert window.canvas.width() > 300
    assert window.tabs.width() > window.detail_type.parentWidget().width()

    target = Path(os.getenv("HDA_UI_SCREENSHOT_DIR", str(tmp_path)))
    target.mkdir(parents=True, exist_ok=True)
    screenshot = target / "user-profile-knowledge-graph.png"
    assert window.grab().save(str(screenshot))
    assert screenshot.stat().st_size > 15_000
    window.close()
