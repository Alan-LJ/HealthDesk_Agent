"""Local profile-graph projection, bounded querying and user-approved edits."""

from __future__ import annotations

import json
import os
from collections import deque
from datetime import datetime, timezone
from hashlib import sha256
from typing import Any, Iterable
from uuid import uuid4

import networkx as nx

from .graph_rules import (
    DEFAULT_QUERY_DEPTH,
    MAX_QUERY_DEPTH,
    MAX_QUERY_EDGES,
    MAX_QUERY_NODES,
    MEMORY_RELATION_MAPPING,
    PROJECTION_VERSION,
    graph_mapping_for_profile,
    node_type_for_entity,
    validate_relation_endpoint,
)
from .memory_rules import RULESET_VERSION, aliases_for_entity, canonical_entities_for_text
from .repository import AgentRepository
from .schemas import (
    GraphEdge,
    GraphEvidence,
    GraphNode,
    GraphPath,
    GraphSnapshot,
    NormalizedMemorySignal,
    ProfileGraphEditReceipt,
    ProfileGraphEditRequest,
    ProfileGraphQueryResult,
)


def _stable_id(kind: str, *parts: object) -> str:
    raw = json.dumps([kind, *parts], ensure_ascii=False, separators=(",", ":"), default=str)
    return sha256(raw.encode("utf-8")).hexdigest()


def _enabled() -> bool:
    return os.getenv("HDA_PROFILE_GRAPH_ENABLED", "1").strip().lower() not in {
        "0", "false", "no", "off"
    }


def _label_for_entity(canonical_entity: str, value: Any = None) -> str:
    aliases = aliases_for_entity(canonical_entity)
    if aliases:
        return aliases[0]
    if isinstance(value, str) and value.strip():
        return value.strip()[:160]
    return canonical_entity.rsplit(".", 1)[-1].replace("_", " ")[:160]


def _min_status(left: str, right: str) -> str:
    priority = {"contested": 0, "active": 1, "superseded": 2, "deleted": 3}
    return left if priority.get(left, 9) <= priority.get(right, 9) else right


class ProfileGraphProjector:
    """Build a deterministic property-graph projection from validated profile facts."""

    def __init__(self, repository: AgentRepository) -> None:
        self.repository = repository

    @staticmethod
    def node_id(user_id: str, node_type: str, canonical_entity: str) -> str:
        return _stable_id("node", user_id, node_type, canonical_entity)

    @staticmethod
    def edge_id(
        user_id: str,
        source_node_id: str,
        target_node_id: str,
        relation_type: str,
        source_id: str,
    ) -> str:
        return _stable_id(
            "edge", user_id, source_node_id, target_node_id, relation_type, source_id
        )

    @staticmethod
    def _merge_node(nodes: dict[str, dict[str, Any]], node: dict[str, Any]) -> None:
        current = nodes.get(str(node["node_id"]))
        if current is None:
            nodes[str(node["node_id"])] = node
            return
        current["first_seen_at"] = min(str(current["first_seen_at"]), str(node["first_seen_at"]))
        current["last_seen_at"] = max(str(current["last_seen_at"]), str(node["last_seen_at"]))
        current["updated_at"] = max(str(current["updated_at"]), str(node["updated_at"]))
        current["confidence"] = max(float(current["confidence"]), float(node["confidence"]))
        current["status"] = _min_status(str(current["status"]), str(node["status"]))
        if node.get("sensitivity") == "health_sensitive":
            current["sensitivity"] = "health_sensitive"
        if node.get("inference_level") == "explicit":
            current["inference_level"] = "explicit"

    @staticmethod
    def _evidence(
        user_id: str,
        subject_kind: str,
        subject_id: str,
        item: dict[str, Any],
    ) -> dict[str, Any]:
        source_message_id = str(item.get("source_message_id") or "")
        source_kind = "user_edit" if source_message_id and item.get("source_thread_id") == "profile-graph" else (
            "backfill" if item.get("extractor") == "backfill" else "conversation"
        )
        evidence_id = _stable_id(
            "evidence", user_id, subject_kind, subject_id,
            item.get("mention_id"), source_message_id, item.get("evidence_text", "")
        )
        return {
            "evidence_id": evidence_id,
            "user_id": user_id,
            "subject_kind": subject_kind,
            "subject_id": subject_id,
            "mention_id": item.get("mention_id"),
            "source_kind": source_kind,
            "source_thread_id": item.get("source_thread_id"),
            "source_message_id": item.get("source_message_id"),
            "evidence_text": str(item.get("evidence_text") or "")[:600],
            "extractor": str(item.get("extractor") or "deterministic")[:100],
            "ruleset_version": str(item.get("ruleset_version") or RULESET_VERSION)[:40],
            "confidence": float(item.get("confidence", 1.0)),
            "observed_at": str(item.get("observed_at") or datetime.now(timezone.utc).isoformat()),
        }

    def build(self, user_id: str) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
        profiles = self.repository.profile_items(
            user_id, include_inactive=False, limit=1000
        )
        now = datetime.now(timezone.utc).isoformat()
        user_node_id = self.node_id(user_id, "user", "self")
        nodes: dict[str, dict[str, Any]] = {
            user_node_id: {
                "node_id": user_node_id,
                "user_id": user_id,
                "node_type": "user",
                "canonical_entity": "self",
                "label": "我",
                "properties": {},
                "sensitivity": "normal",
                "status": "active",
                "inference_level": "explicit",
                "confidence": 1.0,
                "first_seen_at": min((str(item["first_seen_at"]) for item in profiles), default=now),
                "last_seen_at": max((str(item["last_seen_at"]) for item in profiles), default=now),
                "updated_at": max((str(item["updated_at"]) for item in profiles), default=now),
            }
        }
        edges: dict[str, dict[str, Any]] = {}
        evidence: dict[str, dict[str, Any]] = {}
        profile_by_key: dict[str, dict[str, Any]] = {}
        node_by_key: dict[str, str] = {}

        for profile in profiles:
            canonical_key = str(profile["canonical_key"])
            profile_by_key[canonical_key] = profile
            node_type, relation_type = graph_mapping_for_profile(
                str(profile["category"]), str(profile["canonical_entity"])
            )
            entity_node_id = self.node_id(user_id, node_type, str(profile["canonical_entity"]))
            node_by_key[canonical_key] = entity_node_id
            self._merge_node(
                nodes,
                {
                    "node_id": entity_node_id,
                    "user_id": user_id,
                    "node_type": node_type,
                    "canonical_entity": str(profile["canonical_entity"]),
                    "label": _label_for_entity(str(profile["canonical_entity"]), profile.get("value")),
                    "properties": {
                        "value": profile.get("value"),
                        "category": profile["category"],
                        "mention_count": int(profile.get("mention_count", 0)),
                        "explicit_count": int(profile.get("explicit_count", 0)),
                    },
                    "sensitivity": profile.get("sensitivity", "normal"),
                    "status": profile.get("status", "active"),
                    "inference_level": profile.get("inference_level", "explicit"),
                    "confidence": float(profile.get("confidence", 1.0)),
                    "first_seen_at": profile["first_seen_at"],
                    "last_seen_at": profile["last_seen_at"],
                    "updated_at": profile["updated_at"],
                },
            )
            edge_id = self.edge_id(
                user_id, user_node_id, entity_node_id, relation_type,
                str(profile["profile_item_id"]),
            )
            edges[edge_id] = {
                "edge_id": edge_id,
                "user_id": user_id,
                "source_node_id": user_node_id,
                "target_node_id": entity_node_id,
                "relation_type": relation_type,
                "source_profile_item_id": profile["profile_item_id"],
                "source_relation_id": None,
                "properties": {"canonical_key": canonical_key, "value": profile.get("value")},
                "sensitivity": profile.get("sensitivity", "normal"),
                "status": profile.get("status", "active"),
                "inference_level": profile.get("inference_level", "explicit"),
                "confidence": float(profile.get("confidence", 1.0)),
                "first_seen_at": profile["first_seen_at"],
                "last_seen_at": profile["last_seen_at"],
                "updated_at": profile["updated_at"],
                "superseded_by_edge_id": None,
            }
            for item in self.repository.profile_evidence(user_id, str(profile["profile_item_id"])):
                for subject_kind, subject_id in (("edge", edge_id), ("node", entity_node_id)):
                    evidence_item = self._evidence(user_id, subject_kind, subject_id, item)
                    evidence[evidence_item["evidence_id"]] = evidence_item

        for relation in self.repository.memory_relations(user_id):
            if str(relation.get("status") or "active") not in {"active", "contested"}:
                continue
            source_key = str(relation["source_canonical_key"])
            source_profile = profile_by_key.get(source_key)
            source_node_id = node_by_key.get(source_key)
            if source_profile is None or source_node_id is None:
                continue
            graph_relation = MEMORY_RELATION_MAPPING.get(str(relation["relation_type"]))
            if graph_relation is None:
                continue
            target_entity = str(relation["target_canonical_entity"])
            target_type = node_type_for_entity(target_entity)
            source_type = str(nodes[source_node_id]["node_type"])
            if not validate_relation_endpoint(graph_relation, source_type, target_type):
                continue
            target_node_id = self.node_id(user_id, target_type, target_entity)
            relation_time = str(relation.get("updated_at") or relation.get("created_at") or now)
            self._merge_node(
                nodes,
                {
                    "node_id": target_node_id,
                    "user_id": user_id,
                    "node_type": target_type,
                    "canonical_entity": target_entity,
                    "label": _label_for_entity(target_entity),
                    "properties": {},
                    "sensitivity": source_profile.get("sensitivity", "normal"),
                    "status": relation.get("status", "active"),
                    "inference_level": relation.get("inference_level", "explicit"),
                    "confidence": float(relation.get("confidence", 1.0)),
                    "first_seen_at": relation.get("created_at") or relation_time,
                    "last_seen_at": relation_time,
                    "updated_at": relation_time,
                },
            )
            relation_id = str(relation["relation_id"])
            edge_id = self.edge_id(
                user_id, source_node_id, target_node_id, graph_relation, relation_id
            )
            edges[edge_id] = {
                "edge_id": edge_id,
                "user_id": user_id,
                "source_node_id": source_node_id,
                "target_node_id": target_node_id,
                "relation_type": graph_relation,
                "source_profile_item_id": source_profile["profile_item_id"],
                "source_relation_id": relation_id,
                "properties": {"source_canonical_key": source_key},
                "sensitivity": source_profile.get("sensitivity", "normal"),
                "status": relation.get("status", "active"),
                "inference_level": relation.get("inference_level", "explicit"),
                "confidence": float(relation.get("confidence", 1.0)),
                "first_seen_at": relation.get("created_at") or relation_time,
                "last_seen_at": relation_time,
                "updated_at": relation_time,
                "superseded_by_edge_id": None,
            }
            evidence_item = self._evidence(
                user_id,
                "edge",
                edge_id,
                {
                    "source_message_id": relation.get("source_message_id"),
                    "source_thread_id": None,
                    "evidence_text": relation["evidence_text"],
                    "extractor": "deterministic",
                    "ruleset_version": RULESET_VERSION,
                    "confidence": relation.get("confidence", 1.0),
                    "observed_at": relation.get("created_at") or relation_time,
                },
            )
            evidence[evidence_item["evidence_id"]] = evidence_item

        return list(nodes.values()), list(edges.values()), list(evidence.values())

    def rebuild_user(self, user_id: str) -> dict[str, Any]:
        if not _enabled():
            return {"user_id": user_id, "status": "disabled", "node_count": 0, "edge_count": 0}
        nodes, edges, evidence = self.build(user_id)
        digest = _stable_id(
            "projection",
            sorted(node["node_id"] for node in nodes),
            sorted(edge["edge_id"] for edge in edges),
            sorted(item["evidence_id"] for item in evidence),
        )
        return self.repository.replace_profile_graph(
            user_id,
            nodes=nodes,
            edges=edges,
            evidence=evidence,
            projection_version=PROJECTION_VERSION,
            ruleset_version=RULESET_VERSION,
            consistency_digest=digest,
        )

    def build_candidate_overlay(
        self, user_id: str
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]], str | None]:
        nodes, edges, _evidence = self.build(user_id)
        run = self.repository.latest_memory_backfill_preview(user_id)
        if run is None:
            return nodes, edges, None
        node_map = {str(node["node_id"]): node for node in nodes}
        edge_map = {str(edge["edge_id"]): edge for edge in edges}
        user_node_id = self.node_id(user_id, "user", "self")
        for candidate in list(run.get("candidates") or []):
            signal = NormalizedMemorySignal.model_validate(candidate["signal"])
            node_type, relation_type = graph_mapping_for_profile(
                signal.category, signal.canonical_entity
            )
            target_node_id = self.node_id(user_id, node_type, signal.canonical_entity)
            if target_node_id not in node_map:
                node_map[target_node_id] = {
                    "node_id": target_node_id,
                    "user_id": user_id,
                    "node_type": node_type,
                    "canonical_entity": signal.canonical_entity,
                    "label": _label_for_entity(signal.canonical_entity, signal.value),
                    "properties": {
                        "value": signal.value,
                        "category": signal.category,
                        "candidate": True,
                        "candidate_id": candidate["candidate_id"],
                        "evidence_text": signal.evidence_text,
                    },
                    "sensitivity": signal.sensitivity,
                    "status": "active",
                    "inference_level": "inferred",
                    "confidence": signal.confidence,
                    "first_seen_at": signal.observed_at.isoformat(),
                    "last_seen_at": signal.observed_at.isoformat(),
                    "updated_at": signal.observed_at.isoformat(),
                }
            candidate_edge_id = self.edge_id(
                user_id, user_node_id, target_node_id, relation_type,
                f"candidate:{candidate['candidate_id']}",
            )
            edge_map[candidate_edge_id] = {
                "edge_id": candidate_edge_id,
                "user_id": user_id,
                "source_node_id": user_node_id,
                "target_node_id": target_node_id,
                "relation_type": relation_type,
                "source_profile_item_id": None,
                "source_relation_id": None,
                "properties": {
                    "candidate": True,
                    "candidate_id": candidate["candidate_id"],
                    "evidence_text": signal.evidence_text,
                    "value": signal.value,
                },
                "sensitivity": signal.sensitivity,
                "status": "active",
                "inference_level": "inferred",
                "confidence": signal.confidence,
                "first_seen_at": signal.observed_at.isoformat(),
                "last_seen_at": signal.observed_at.isoformat(),
                "updated_at": signal.observed_at.isoformat(),
                "superseded_by_edge_id": None,
            }
            for relation in signal.relations:
                graph_relation = MEMORY_RELATION_MAPPING.get(relation.relation_type)
                target_type = node_type_for_entity(relation.target_canonical_entity)
                if graph_relation is None or not validate_relation_endpoint(
                    graph_relation, node_type, target_type
                ):
                    continue
                related_node_id = self.node_id(
                    user_id, target_type, relation.target_canonical_entity
                )
                if related_node_id not in node_map:
                    node_map[related_node_id] = {
                        "node_id": related_node_id,
                        "user_id": user_id,
                        "node_type": target_type,
                        "canonical_entity": relation.target_canonical_entity,
                        "label": _label_for_entity(relation.target_canonical_entity),
                        "properties": {"candidate": True},
                        "sensitivity": signal.sensitivity,
                        "status": "active",
                        "inference_level": "inferred",
                        "confidence": relation.confidence,
                        "first_seen_at": signal.observed_at.isoformat(),
                        "last_seen_at": signal.observed_at.isoformat(),
                        "updated_at": signal.observed_at.isoformat(),
                    }
                relation_edge_id = self.edge_id(
                    user_id, target_node_id, related_node_id, graph_relation,
                    f"candidate-relation:{candidate['candidate_id']}",
                )
                edge_map[relation_edge_id] = {
                    "edge_id": relation_edge_id,
                    "user_id": user_id,
                    "source_node_id": target_node_id,
                    "target_node_id": related_node_id,
                    "relation_type": graph_relation,
                    "source_profile_item_id": None,
                    "source_relation_id": None,
                    "properties": {
                        "candidate": True,
                        "candidate_id": candidate["candidate_id"],
                        "evidence_text": relation.evidence_text,
                    },
                    "sensitivity": signal.sensitivity,
                    "status": "active",
                    "inference_level": "inferred",
                    "confidence": relation.confidence,
                    "first_seen_at": signal.observed_at.isoformat(),
                    "last_seen_at": signal.observed_at.isoformat(),
                    "updated_at": signal.observed_at.isoformat(),
                    "superseded_by_edge_id": None,
                }
        return list(node_map.values()), list(edge_map.values()), str(run["run_id"])

    def ensure_user(self, user_id: str) -> None:
        if not _enabled():
            return
        rows = self.repository.profile_graph_rows(user_id, node_limit=1, edge_limit=1)
        if rows.get("state") is None:
            self.rebuild_user(user_id)


class ProfileGraphQueryService:
    def __init__(self, repository: AgentRepository, projector: ProfileGraphProjector) -> None:
        self.repository = repository
        self.projector = projector

    @staticmethod
    def _snapshot_from_rows(user_id: str, rows: dict[str, Any]) -> GraphSnapshot:
        state = rows.get("state") or {}
        return GraphSnapshot(
            user_id=user_id,
            projection_version=str(state.get("projection_version") or PROJECTION_VERSION),
            nodes=[GraphNode.model_validate(item) for item in rows["nodes"]],
            edges=[GraphEdge.model_validate(item) for item in rows["edges"]],
            truncated=bool(rows.get("truncated")),
            layout=rows.get("layout") or {},
        )

    def snapshot(
        self,
        user_id: str,
        *,
        include_inactive: bool = False,
        node_limit: int = 500,
        edge_limit: int = 1000,
        calculate_layout: bool = False,
    ) -> GraphSnapshot:
        self.projector.ensure_user(user_id)
        snapshot = self._snapshot_from_rows(
            user_id,
            self.repository.profile_graph_rows(
                user_id,
                include_inactive=include_inactive,
                node_limit=node_limit,
                edge_limit=edge_limit,
            ),
        )
        if calculate_layout:
            snapshot.layout = self.layout(snapshot)
        return snapshot

    def candidate_snapshot(self, user_id: str) -> GraphSnapshot:
        nodes, edges, run_id = self.projector.build_candidate_overlay(user_id)
        snapshot = GraphSnapshot(
            user_id=user_id,
            projection_version=(
                f"candidate:{run_id[:20]}" if run_id else PROJECTION_VERSION
            ),
            nodes=[GraphNode.model_validate(item) for item in nodes[:500]],
            edges=[GraphEdge.model_validate(item) for item in edges[:1000]],
            truncated=len(nodes) > 500 or len(edges) > 1000,
        )
        snapshot.layout = self.layout(snapshot)
        return snapshot

    @staticmethod
    def layout(snapshot: GraphSnapshot) -> dict[str, tuple[float, float]]:
        if not snapshot.nodes:
            return {}
        graph = nx.MultiDiGraph()
        graph.add_nodes_from(node.node_id for node in snapshot.nodes)
        graph.add_edges_from(
            (edge.source_node_id, edge.target_node_id, edge.edge_id) for edge in snapshot.edges
        )
        initial = {
            node_id: tuple(position)
            for node_id, position in snapshot.layout.items()
            if node_id in graph
        }
        if len(initial) == len(graph):
            x_values = [float(position[0]) for position in initial.values()]
            y_values = [float(position[1]) for position in initial.values()]
            span = max(max(x_values) - min(x_values), max(y_values) - min(y_values))
            minimum_span = min(180.0, max(80.0, len(graph) * 18.0))
            if len(graph) == 1 or span >= minimum_span:
                return {
                    node_id: (round(float(position[0]), 2), round(float(position[1]), 2))
                    for node_id, position in initial.items()
                }
        if len(graph) == 1:
            positions = {next(iter(graph.nodes)): (0.0, 0.0)}
        else:
            positions = nx.spring_layout(
                graph,
                seed=42,
                k=max(0.5, 2.0 / max(1.0, len(graph) ** 0.5)),
                iterations=80,
                scale=360.0,
            )
        return {
            node_id: (round(float(position[0]), 2), round(float(position[1]), 2))
            for node_id, position in positions.items()
        }

    @staticmethod
    def _seed_score(query: str, node: GraphNode, canonical: set[str]) -> float:
        lowered = query.lower()
        score = 0.0
        if node.canonical_entity in canonical:
            score += 2.0
        if node.label.lower() in lowered:
            score += 1.2
        for alias in aliases_for_entity(node.canonical_entity):
            if alias.lower() in lowered:
                score += 1.0
        if node.node_type == "user" and any(token in query for token in ("我", "画像", "偏好", "经历")):
            score += 0.5
        return score

    def query(
        self,
        user_id: str,
        query: str,
        *,
        depth: int = DEFAULT_QUERY_DEPTH,
        node_limit: int = MAX_QUERY_NODES,
        edge_limit: int = MAX_QUERY_EDGES,
    ) -> ProfileGraphQueryResult:
        depth = max(1, min(int(depth), MAX_QUERY_DEPTH))
        node_limit = max(1, min(int(node_limit), MAX_QUERY_NODES))
        edge_limit = max(1, min(int(edge_limit), MAX_QUERY_EDGES))
        snapshot = self.snapshot(
            user_id, node_limit=node_limit, edge_limit=edge_limit, calculate_layout=False
        )
        node_map = {node.node_id: node for node in snapshot.nodes}
        edge_map = {edge.edge_id: edge for edge in snapshot.edges}
        canonical = set(canonical_entities_for_text(query))
        scored_seeds = sorted(
            (
                (self._seed_score(query, node, canonical), node.node_id)
                for node in snapshot.nodes
            ),
            reverse=True,
        )
        seeds = [node_id for score, node_id in scored_seeds if score > 0][:8]
        if not seeds:
            seeds = [node.node_id for node in snapshot.nodes if node.node_type == "user"][:1]

        if seeds:
            snapshot = self._snapshot_from_rows(
                user_id,
                self.repository.profile_graph_neighborhood(
                    user_id,
                    seeds,
                    depth=depth,
                    node_limit=node_limit,
                    edge_limit=edge_limit,
                ),
            )
            node_map = {node.node_id: node for node in snapshot.nodes}
            edge_map = {edge.edge_id: edge for edge in snapshot.edges}

        adjacency: dict[str, list[tuple[str, str]]] = {}
        for edge in snapshot.edges:
            adjacency.setdefault(edge.source_node_id, []).append((edge.target_node_id, edge.edge_id))
            adjacency.setdefault(edge.target_node_id, []).append((edge.source_node_id, edge.edge_id))

        paths: list[GraphPath] = []
        seen_paths: set[tuple[str, ...]] = set()
        for seed in seeds:
            queue: deque[tuple[list[str], list[str]]] = deque([([seed], [])])
            while queue and len(paths) < 100:
                node_ids, edge_ids = queue.popleft()
                if edge_ids:
                    key = tuple(sorted(edge_ids))
                    if key not in seen_paths:
                        seen_paths.add(key)
                        confidences = [edge_map[item].confidence for item in edge_ids]
                        statuses = [edge_map[item].status for item in edge_ids]
                        score = (sum(confidences) / len(confidences)) / len(edge_ids)
                        if "contested" in statuses:
                            score *= 0.7
                        if any(edge_map[item].inference_level == "inferred" for item in edge_ids):
                            score *= 0.8
                        evidence_ids: list[str] = []
                        for edge_id in edge_ids:
                            evidence_ids.extend(
                                str(item["evidence_id"])
                                for item in self.repository.profile_graph_evidence(
                                    user_id, "edge", edge_id
                                )[:4]
                            )
                        paths.append(
                            GraphPath(
                                path_id=_stable_id("path", user_id, node_ids, edge_ids),
                                node_ids=node_ids,
                                edge_ids=edge_ids,
                                score=round(score, 6),
                                evidence_ids=list(dict.fromkeys(evidence_ids))[:24],
                            )
                        )
                if len(edge_ids) >= depth:
                    continue
                for next_node, edge_id in adjacency.get(node_ids[-1], []):
                    if next_node in node_ids:
                        continue
                    queue.append(([*node_ids, next_node], [*edge_ids, edge_id]))

        paths.sort(key=lambda item: (-item.score, len(item.edge_ids), item.path_id))
        paths = paths[:50]
        selected_edge_ids = {edge_id for path in paths for edge_id in path.edge_ids}
        selected_node_ids = {node_id for path in paths for node_id in path.node_ids} | set(seeds)
        result_snapshot = GraphSnapshot(
            user_id=user_id,
            projection_version=snapshot.projection_version,
            nodes=[node_map[item] for item in selected_node_ids if item in node_map][:node_limit],
            edges=[edge_map[item] for item in selected_edge_ids if item in edge_map][:edge_limit],
            truncated=snapshot.truncated,
            layout={key: value for key, value in snapshot.layout.items() if key in selected_node_ids},
        )
        labels = [node_map[item].label for item in seeds if item in node_map]
        summary = (
            f"命中 {len(labels)} 个画像实体，返回 {len(paths)} 条最多 {depth} 跳的关系路径。"
            if labels else "未命中可用的用户画像实体。"
        )
        return ProfileGraphQueryResult(
            seeds=seeds, snapshot=result_snapshot, paths=paths, summary=summary
        )


class ProfileGraphEditService:
    """Translate UI edit intent into versioned profile-ledger operations."""

    GRAPH_TO_MEMORY_RELATION = {
        "caused_by_activity": "injury_cause_activity",
        "related_to": "related_to",
    }

    def __init__(
        self,
        repository: AgentRepository,
        projector: ProfileGraphProjector,
        query: ProfileGraphQueryService,
    ) -> None:
        self.repository = repository
        self.projector = projector
        self.query = query

    def _edges_for_subject(self, user_id: str, target_kind: str, target_id: str) -> list[GraphEdge]:
        snapshot = self.query.snapshot(user_id)
        if target_kind == "edge":
            return [edge for edge in snapshot.edges if edge.edge_id == target_id]
        return [
            edge for edge in snapshot.edges
            if edge.source_node_id == target_id or edge.target_node_id == target_id
        ]

    def edit(self, request: ProfileGraphEditRequest) -> ProfileGraphEditReceipt:
        subject = self.repository.profile_graph_subject(
            request.user_id, request.target_kind, request.target_id
        )
        if subject is None:
            return ProfileGraphEditReceipt(
                status="failed", action=request.action, old_subject_id=request.target_id,
                message="未找到该画像内容，可能已被更新或删除。",
            )
        event_id = uuid4().hex
        reason = (request.reason or "用户在画像界面中更正").strip()[:600]
        edges = self._edges_for_subject(request.user_id, request.target_kind, request.target_id)
        source_edges = [edge for edge in edges if edge.source_profile_item_id]
        relation_edges = [edge for edge in edges if edge.source_relation_id]
        changed = False
        after: dict[str, Any] = {}

        if request.action in {"confirm", "correct"}:
            if request.target_kind == "node":
                source_edges = [edge for edge in source_edges if edge.target_node_id == request.target_id]
            if relation_edges and request.target_kind == "edge":
                edge = relation_edges[0]
                target = self.repository.profile_graph_subject(
                    request.user_id, "node", request.target_node_id or edge.target_node_id
                )
                source = self.repository.profile_graph_subject(
                    request.user_id, "node", edge.source_node_id
                )
                relation_type = request.relation_type or edge.relation_type
                memory_relation = self.GRAPH_TO_MEMORY_RELATION.get(relation_type)
                if target is None or source is None or memory_relation is None or not validate_relation_endpoint(
                    relation_type, str(source["node_type"]), str(target["node_type"])
                ):
                    return ProfileGraphEditReceipt(
                        status="failed", action=request.action,
                        old_subject_id=request.target_id, message="该关系类型与起止节点不匹配。",
                    )
                revised = self.repository.revise_memory_relation(
                    request.user_id,
                    str(edge.source_relation_id),
                    target_canonical_entity=str(target["canonical_entity"]),
                    relation_type=memory_relation,
                    evidence_text=reason,
                    event_id=event_id,
                )
                changed = revised is not None
                after = revised or {}
            elif len(source_edges) == 1:
                edge = source_edges[0]
                current_value = edge.properties.get("value")
                revised = self.repository.revise_profile_item(
                    request.user_id,
                    str(edge.source_profile_item_id),
                    value=current_value if request.action == "confirm" and request.value is None else request.value,
                    evidence_text=reason,
                    event_id=event_id,
                )
                changed = revised is not None
                after = revised or {}
            else:
                return ProfileGraphEditReceipt(
                    status="skipped", action=request.action,
                    old_subject_id=request.target_id,
                    message="该节点关联多条画像，请选择具体关系后再修改。",
                )
        elif request.action == "invalidate":
            targets = relation_edges if request.target_kind == "edge" and relation_edges else source_edges
            for edge in targets:
                if edge.source_relation_id:
                    changed = self.repository.invalidate_memory_relation(
                        request.user_id, str(edge.source_relation_id)
                    ) or changed
                elif edge.source_profile_item_id:
                    changed = self.repository.invalidate_profile_item(
                        request.user_id, str(edge.source_profile_item_id)
                    ) or changed
        elif request.action == "delete":
            targets = relation_edges if request.target_kind == "edge" and relation_edges else source_edges
            for edge in targets:
                if edge.source_relation_id:
                    changed = self.repository.delete_memory_relation(
                        request.user_id, str(edge.source_relation_id)
                    ) or changed
                elif edge.source_profile_item_id:
                    changed = self.repository.delete_profile_item(
                        request.user_id, str(edge.source_profile_item_id)
                    ) or changed

        if not changed:
            return ProfileGraphEditReceipt(
                status="skipped", action=request.action, old_subject_id=request.target_id,
                message="画像未发生变化。",
            )
        self.repository.record_profile_change(
            request.user_id,
            target_kind=request.target_kind,
            target_id=request.target_id,
            action=request.action,
            before=subject,
            after=after,
            source_kind="user_edit",
            status="stored",
            event_id=event_id,
        )
        self.projector.rebuild_user(request.user_id)
        snapshot = self.query.snapshot(request.user_id)
        return ProfileGraphEditReceipt(
            status="stored",
            action=request.action,
            old_subject_id=request.target_id,
            affected_node_ids=[node.node_id for node in snapshot.nodes],
            affected_edge_ids=[edge.edge_id for edge in snapshot.edges],
            message="画像已更新，并保留了变更记录。",
        )


def evidence_models(items: Iterable[dict[str, Any]]) -> list[GraphEvidence]:
    return [GraphEvidence.model_validate(item) for item in items]
