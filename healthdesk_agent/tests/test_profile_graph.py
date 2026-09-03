from datetime import datetime, timezone

from fastapi.testclient import TestClient

from healthdesk_agent.api import create_app
from healthdesk_agent.memory_profile import MemoryProfileService

from healthdesk_agent.profile_graph import (
    ProfileGraphEditService,
    ProfileGraphProjector,
    ProfileGraphQueryService,
)
from healthdesk_agent.repository import AgentRepository
from healthdesk_agent.schemas import (
    MemoryRelation,
    NormalizedMemorySignal,
    ProfileGraphEditRequest,
)
from healthdesk_agent.tools import HealthDeskTools
from healthdesk_agent.intent import apply_personal_context, parse_intent


def _signal(
    *,
    user_id: str = "profile-user",
    message_id: str,
    category: str,
    entity: str,
    canonical_entity: str,
    canonical_key: str,
    sensitivity: str = "normal",
    value=None,
    relations=None,
):
    return NormalizedMemorySignal(
        category=category,
        entity=entity,
        value=value,
        polarity="positive",
        signal_kind="explicit_statement",
        temporal_scope="stable",
        sensitivity=sensitivity,
        confidence=0.95,
        evidence_text=entity,
        scope_explicit=True,
        canonical_entity=canonical_entity,
        canonical_key=canonical_key,
        weight=2.0,
        extractor="deterministic",
        ruleset_version="zh-CN-v1",
        source_user_id=user_id,
        source_thread_id="thread-1",
        source_message_id=message_id,
        observed_at=datetime.now(timezone.utc),
        relations=relations or [],
    )


def _seed_profile(repository: AgentRepository, user_id: str = "profile-user") -> None:
    repository.apply_memory_signals(
        [
            _signal(
                user_id=user_id,
                message_id="m1",
                category="preference",
                entity="我喜欢打羽毛球",
                canonical_entity="sport.badminton",
                canonical_key="preference:sport.badminton",
                value="羽毛球",
            ),
            _signal(
                user_id=user_id,
                message_id="m2",
                category="health_constraint",
                entity="我有脂肪肝",
                canonical_entity="health.fatty_liver",
                canonical_key="health_constraint:health.fatty_liver",
                sensitivity="health_sensitive",
                value=True,
            ),
            _signal(
                user_id=user_id,
                message_id="m3",
                category="health_history",
                entity="右脚踝骨折就是打羽毛球造成的",
                canonical_entity="injury.right_ankle_fracture",
                canonical_key="health_history:injury.right_ankle_fracture",
                sensitivity="health_sensitive",
                value=True,
                relations=[
                    MemoryRelation(
                        relation_type="injury_cause_activity",
                        target_canonical_entity="sport.badminton",
                        evidence_text="右脚踝骨折就是打羽毛球造成的",
                        confidence=0.98,
                    )
                ],
            ),
        ]
    )


def _services(repository: AgentRepository):
    projector = ProfileGraphProjector(repository)
    query = ProfileGraphQueryService(repository, projector)
    edit = ProfileGraphEditService(repository, projector, query)
    return projector, query, edit


def test_graph_schema_initializes_and_is_idempotent(tmp_path):
    path = tmp_path / "graph.db"
    repository = AgentRepository(path)
    names = {
        row[0]
        for row in repository._connection.execute(
            "SELECT name FROM sqlite_master WHERE type='table'"
        )
    }
    assert {
        "kg_nodes",
        "kg_edges",
        "kg_evidence",
        "profile_change_events",
        "kg_projection_state",
        "kg_layout_preferences",
    } <= names
    repository.close()
    second = AgentRepository(path)
    assert second.count("profile_items") == 0
    second.close()


def test_profile_projects_expected_nodes_edges_and_evidence(tmp_path):
    repository = AgentRepository(tmp_path / "graph.db")
    _seed_profile(repository)
    projector, query, _edit = _services(repository)
    state = projector.rebuild_user("profile-user")
    snapshot = query.snapshot("profile-user")

    assert state["node_count"] == 4
    assert {node.node_type for node in snapshot.nodes} == {
        "user", "activity", "health_condition", "injury_event"
    }
    assert {edge.relation_type for edge in snapshot.edges} == {
        "prefers", "has_condition", "experienced", "caused_by_activity"
    }
    cause = next(edge for edge in snapshot.edges if edge.relation_type == "caused_by_activity")
    source = next(node for node in snapshot.nodes if node.node_id == cause.source_node_id)
    target = next(node for node in snapshot.nodes if node.node_id == cause.target_node_id)
    assert source.canonical_entity == "injury.right_ankle_fracture"
    assert target.canonical_entity == "sport.badminton"
    assert repository.profile_graph_evidence("profile-user", "edge", cause.edge_id)[0][
        "evidence_text"
    ] == "右脚踝骨折就是打羽毛球造成的"
    repository.close()


def test_rebuild_is_idempotent_and_user_scoped(tmp_path):
    repository = AgentRepository(tmp_path / "graph.db")
    _seed_profile(repository, "u1")
    _seed_profile(repository, "u2")
    projector, query, _edit = _services(repository)
    first = projector.rebuild_user("u1")
    second = projector.rebuild_user("u1")
    projector.rebuild_user("u2")
    one = query.snapshot("u1")
    two = query.snapshot("u2")

    assert first["consistency_digest"] == second["consistency_digest"]
    assert {node.node_id for node in one.nodes}.isdisjoint(
        {node.node_id for node in two.nodes}
    )
    assert all(node.user_id == "u1" for node in one.nodes)
    repository.close()


def test_bounded_query_recalls_injury_cause_path(tmp_path):
    repository = AgentRepository(tmp_path / "graph.db")
    _seed_profile(repository)
    projector, query, _edit = _services(repository)
    projector.rebuild_user("profile-user")

    result = query.query("profile-user", "我的脚伤怎么来的？", depth=3)
    relation_types = {edge.relation_type for edge in result.snapshot.edges}
    assert "caused_by_activity" in relation_types
    assert any(len(path.edge_ids) <= 3 for path in result.paths)
    assert all(len(path.node_ids) <= 4 for path in result.paths)
    repository.close()


def test_saved_layout_survives_projection_rebuild(tmp_path):
    repository = AgentRepository(tmp_path / "graph.db")
    _seed_profile(repository)
    projector, query, _edit = _services(repository)
    projector.rebuild_user("profile-user")
    snapshot = query.snapshot("profile-user")
    activity = next(node for node in snapshot.nodes if node.node_type == "activity")
    assert repository.save_profile_graph_layout(
        "profile-user", {activity.node_id: (123.0, -45.0)}
    ) == 1
    projector.rebuild_user("profile-user")
    assert query.snapshot("profile-user").layout[activity.node_id] == (123.0, -45.0)
    repository.close()


def test_calculated_layout_replaces_collapsed_saved_coordinates(tmp_path):
    repository = AgentRepository(tmp_path / "graph.db")
    projector, query, _edit = _services(repository)
    _seed_profile(repository)
    projector.rebuild_user("profile-user")
    snapshot = query.snapshot("profile-user")
    collapsed = {
        node.node_id: (float(index), float(index % 2))
        for index, node in enumerate(snapshot.nodes)
    }
    repository.save_profile_graph_layout("profile-user", collapsed)

    repaired = query.snapshot("profile-user", calculate_layout=True)
    x_values = [position[0] for position in repaired.layout.values()]
    y_values = [position[1] for position in repaired.layout.values()]

    assert max(max(x_values) - min(x_values), max(y_values) - min(y_values)) > 300
    repository.close()


def test_ui_correction_creates_new_profile_version(tmp_path):
    repository = AgentRepository(tmp_path / "graph.db")
    _seed_profile(repository)
    projector, query, edit = _services(repository)
    projector.rebuild_user("profile-user")
    snapshot = query.snapshot("profile-user")
    preference = next(edge for edge in snapshot.edges if edge.relation_type == "prefers")

    receipt = edit.edit(
        ProfileGraphEditRequest(
            user_id="profile-user",
            target_kind="edge",
            target_id=preference.edge_id,
            action="correct",
            value={"frequency": "每周三次"},
            reason="我现在每周打三次羽毛球",
        )
    )

    assert receipt.status == "stored"
    versions = repository.profile_items(
        "profile-user", include_inactive=True, limit=20
    )
    badminton = [item for item in versions if item["canonical_entity"] == "sport.badminton"]
    assert {item["status"] for item in badminton} == {"active", "superseded"}
    assert next(item for item in badminton if item["status"] == "active")["value"] == {
        "frequency": "每周三次"
    }
    assert repository.profile_graph_timeline("profile-user")[0]["action"] == "correct"
    repository.close()


def test_hard_delete_removes_fact_but_keeps_unrelated_injury(tmp_path):
    repository = AgentRepository(tmp_path / "graph.db")
    _seed_profile(repository)
    projector, query, edit = _services(repository)
    projector.rebuild_user("profile-user")
    snapshot = query.snapshot("profile-user")
    preference = next(edge for edge in snapshot.edges if edge.relation_type == "prefers")

    receipt = edit.edit(
        ProfileGraphEditRequest(
            user_id="profile-user",
            target_kind="edge",
            target_id=preference.edge_id,
            action="delete",
            reason="忘掉我的羽毛球偏好",
        )
    )
    current = query.snapshot("profile-user")

    assert receipt.status == "stored"
    assert "prefers" not in {edge.relation_type for edge in current.edges}
    assert "experienced" in {edge.relation_type for edge in current.edges}
    assert repository.count("memory_deletions") == 1
    repository.close()


def test_profile_graph_api_snapshot_search_evidence_and_layout(tmp_path):
    app = create_app(tmp_path / "api.db")
    service = app.state.healthdesk
    _seed_profile(service.repository, "api-user")
    service.profile_graph_projector.rebuild_user("api-user")
    client = TestClient(app)

    snapshot_response = client.get(
        "/api/v1/profile-graph", params={"user_id": "api-user"}
    )
    assert snapshot_response.status_code == 200
    snapshot = snapshot_response.json()
    cause = next(
        edge for edge in snapshot["edges"] if edge["relation_type"] == "caused_by_activity"
    )
    search = client.get(
        "/api/v1/profile-graph/search",
        params={"user_id": "api-user", "query": "脚伤怎么来的", "depth": 3},
    )
    assert search.status_code == 200
    assert search.json()["paths"]
    evidence = client.get(
        f"/api/v1/profile-graph/edges/{cause['edge_id']}/evidence",
        params={"user_id": "api-user"},
    )
    assert evidence.status_code == 200
    assert evidence.json()[0]["evidence_text"] == "右脚踝骨折就是打羽毛球造成的"
    node_id = snapshot["nodes"][0]["node_id"]
    layout = client.put(
        "/api/v1/profile-graph/layout",
        json={"user_id": "api-user", "positions": {node_id: [10, 20]}},
    )
    assert layout.status_code == 200
    assert layout.json() == {"saved": 1}
    preference = next(
        edge for edge in snapshot["edges"] if edge["relation_type"] == "prefers"
    )
    edited = client.post(
        "/api/v1/profile-graph/edits",
        json={
            "user_id": "api-user",
            "target_kind": "edge",
            "target_id": preference["edge_id"],
            "action": "correct",
            "value": {"frequency": "每周三次"},
            "reason": "API 测试更正",
        },
    )
    assert edited.status_code == 200
    timeline = client.get(
        "/api/v1/profile-graph/timeline", params={"user_id": "api-user"}
    )
    assert timeline.status_code == 200
    assert timeline.json()[0]["action"] == "correct"
    assert client.get(
        f"/api/v1/profile-graph/edges/{cause['edge_id']}/evidence",
        params={"user_id": "other-user"},
    ).status_code == 404
    service.knowledge.close()
    service.runtime.close()
    service.repository.close()


def test_agent_graph_tool_binds_user_outside_model_arguments(tmp_path):
    repository = AgentRepository(tmp_path / "tool.db")
    _seed_profile(repository, "bound-user")
    tools = HealthDeskTools(repository)
    tools.profile_graph_projector.rebuild_user("bound-user")
    manifest = next(
        item for item in tools.planner_definitions() if item["name"] == "query_profile_graph"
    )
    assert "user_id" not in manifest["arguments_schema"]["properties"]

    tools.set_active_user("bound-user")
    result = tools.query_profile_graph("脚伤怎么来的", depth=3)
    tools.set_active_user(None)

    assert result["snapshot"]["user_id"] == "bound-user"
    assert result["paths"]
    tools.close()
    repository.close()


def test_backfill_candidate_preview_is_visible_but_not_committed(tmp_path):
    repository = AgentRepository(tmp_path / "candidate.db")
    injury = _signal(
        user_id="candidate-user",
        message_id="history-1",
        category="health_history",
        entity="右脚踝骨折就是打羽毛球造成的",
        canonical_entity="injury.right_ankle_fracture",
        canonical_key="health_history:injury.right_ankle_fracture",
        sensitivity="health_sensitive",
        value=True,
        relations=[
            MemoryRelation(
                relation_type="injury_cause_activity",
                target_canonical_entity="sport.badminton",
                evidence_text="右脚踝骨折就是打羽毛球造成的",
                confidence=0.98,
            )
        ],
    )
    repository.create_memory_backfill_preview(
        "candidate-user",
        thread_id="old-thread",
        cutoff_row_id=10,
        ruleset_version="zh-CN-v1",
        signals=[injury],
    )
    projector, query, _edit = _services(repository)
    before = (
        repository.count("profile_items"),
        repository.count("memory_items"),
        repository.count("kg_edges"),
    )

    preview = query.candidate_snapshot("candidate-user")
    after = (
        repository.count("profile_items"),
        repository.count("memory_items"),
        repository.count("kg_edges"),
    )

    assert preview.projection_version.startswith("candidate:")
    assert "caused_by_activity" in {edge.relation_type for edge in preview.edges}
    assert any(edge.properties.get("candidate") for edge in preview.edges)
    assert before == after == (0, 0, 0)
    repository.close()


def test_personalized_suitability_keeps_graph_context_and_knowledge_route():
    intent = parse_intent("考虑到我的脚踝骨折，我适合打羽毛球吗？")
    combined = apply_personal_context(
        intent,
        [
            {
                "score": 0.9,
                "source_kind": "personal_profile",
                "content": "我 经历过 右脚踝骨折",
            }
        ],
    )

    assert intent.requires_knowledge is True
    assert intent.requires_current_state is False
    assert {"knowledge_qa", "personal_context"} <= set(combined.intents)
    assert combined.requires_knowledge is True


def test_formaldehyde_reclassification_projects_only_current_interest_edge(tmp_path):
    repository = AgentRepository(tmp_path / "agent.db")
    projector = ProfileGraphProjector(repository)
    service = MemoryProfileService(
        repository,
        project_profile=projector.rebuild_user,
    )
    service.process_message(
        user_id="u",
        thread_id="t",
        message_id="m1",
        text="我的目标是甲醛。",
    )
    service.process_message(
        user_id="u",
        thread_id="profile-graph",
        message_id="m2",
        text="甲醛只是关注，不是目标。",
    )

    snapshot = ProfileGraphQueryService(repository, projector).snapshot("u")
    relations = {edge.relation_type for edge in snapshot.edges}
    assert "interested_in" in relations
    assert "has_goal" not in relations
    assert len([node for node in snapshot.nodes if node.label == "甲醛"]) == 1
    timeline = repository.profile_graph_timeline("u")
    assert timeline[0]["action"] == "reclassify"
    repository.close()
