"""Versioned ontology and deterministic mappings for the local profile graph."""

from __future__ import annotations

import os
from typing import Any


def _bounded_env(name: str, default: int, minimum: int, maximum: int) -> int:
    try:
        value = int(os.getenv(name, str(default)))
    except ValueError:
        value = default
    return max(minimum, min(value, maximum))


ONTOLOGY_VERSION = "profile-kg-v1"
PROJECTION_VERSION = "profile-kg-projection-v1"
MAX_QUERY_DEPTH = 3
DEFAULT_QUERY_DEPTH = _bounded_env(
    "HDA_PROFILE_GRAPH_DEFAULT_DEPTH", 2, 1, MAX_QUERY_DEPTH
)
MAX_QUERY_NODES = _bounded_env("HDA_PROFILE_GRAPH_QUERY_NODE_LIMIT", 200, 20, 200)
MAX_QUERY_EDGES = _bounded_env("HDA_PROFILE_GRAPH_QUERY_EDGE_LIMIT", 400, 40, 400)
MAX_VISUAL_NODES = _bounded_env("HDA_PROFILE_GRAPH_VISUAL_NODE_LIMIT", 500, 50, 500)
MAX_VISUAL_EDGES = _bounded_env("HDA_PROFILE_GRAPH_VISUAL_EDGE_LIMIT", 1000, 100, 1000)

NODE_TYPES = {
    "user",
    "activity",
    "food",
    "health_condition",
    "injury_event",
    "goal",
    "device",
    "identity",
    "topic",
    "fact",
}

RELATION_ENDPOINTS: dict[str, tuple[set[str], set[str]]] = {
    "prefers": ({"user"}, {"activity", "food", "fact"}),
    "avoids": ({"user"}, {"activity", "food", "fact"}),
    "has_habit": ({"user"}, {"activity"}),
    "has_condition": ({"user"}, {"health_condition"}),
    "experienced": ({"user"}, {"injury_event"}),
    "caused_by_activity": ({"injury_event"}, {"activity"}),
    "has_goal": ({"user"}, {"goal"}),
    "uses": ({"user"}, {"device"}),
    "identified_as": ({"user"}, {"identity"}),
    "interested_in": ({"user"}, {"topic"}),
    "related_to": (NODE_TYPES, NODE_TYPES),
}

CATEGORY_GRAPH_MAPPING: dict[str, tuple[str, str]] = {
    "preference": ("fact", "prefers"),
    "aversion": ("fact", "avoids"),
    "habit": ("activity", "has_habit"),
    "goal": ("goal", "has_goal"),
    "device": ("device", "uses"),
    "identity": ("identity", "identified_as"),
    "health_constraint": ("health_condition", "has_condition"),
    "health_history": ("injury_event", "experienced"),
    "stable_fact": ("fact", "related_to"),
    "topic_interest": ("topic", "interested_in"),
    "procedure": ("goal", "has_goal"),
}

MEMORY_RELATION_MAPPING = {
    "injury_cause_activity": "caused_by_activity",
    "related_to": "related_to",
}

ENTITY_PREFIX_NODE_TYPES = {
    "sport.": "activity",
    "activity.": "activity",
    "food.": "food",
    "health.": "health_condition",
    "injury.": "injury_event",
    "device.": "device",
    "environment.": "topic",
}

NODE_VISUALS: dict[str, dict[str, Any]] = {
    "user": {"fill": "#125675", "outline": "#083E58", "shape": "circle", "label": "用户"},
    "activity": {"fill": "#D8EFD3", "outline": "#39734A", "shape": "round", "label": "活动"},
    "food": {"fill": "#FFE4B8", "outline": "#9A641A", "shape": "round", "label": "饮食"},
    "health_condition": {"fill": "#F9D5D3", "outline": "#A33D37", "shape": "hex", "label": "健康"},
    "injury_event": {"fill": "#F5D2E0", "outline": "#9D3761", "shape": "hex", "label": "经历"},
    "goal": {"fill": "#D8E8F8", "outline": "#35688E", "shape": "round", "label": "目标"},
    "device": {"fill": "#D7E7EA", "outline": "#3A6F77", "shape": "round", "label": "设备"},
    "identity": {"fill": "#E7DDF4", "outline": "#684C86", "shape": "round", "label": "身份"},
    "topic": {"fill": "#ECECEC", "outline": "#646464", "shape": "round", "label": "关注"},
    "fact": {"fill": "#F2F4F5", "outline": "#59636A", "shape": "round", "label": "事实"},
}

RELATION_LABELS = {
    "prefers": "喜欢",
    "avoids": "避免",
    "has_habit": "习惯",
    "has_condition": "健康状况",
    "experienced": "经历过",
    "caused_by_activity": "由此造成",
    "has_goal": "目标",
    "uses": "使用",
    "identified_as": "身份",
    "interested_in": "关注",
    "related_to": "相关",
}


def node_type_for_entity(canonical_entity: str, category: str | None = None) -> str:
    for prefix, node_type in ENTITY_PREFIX_NODE_TYPES.items():
        if canonical_entity.startswith(prefix):
            return node_type
    if category:
        return CATEGORY_GRAPH_MAPPING.get(category, ("fact", "related_to"))[0]
    return "fact"


def graph_mapping_for_profile(category: str, canonical_entity: str) -> tuple[str, str]:
    node_type, relation_type = CATEGORY_GRAPH_MAPPING.get(category, ("fact", "related_to"))
    inferred_type = node_type_for_entity(canonical_entity, category)
    if category in {"preference", "aversion"}:
        node_type = inferred_type if inferred_type in {"activity", "food"} else "fact"
    return node_type, relation_type


def validate_relation_endpoint(relation_type: str, source_type: str, target_type: str) -> bool:
    endpoints = RELATION_ENDPOINTS.get(relation_type)
    return bool(endpoints and source_type in endpoints[0] and target_type in endpoints[1])
