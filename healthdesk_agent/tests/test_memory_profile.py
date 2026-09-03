from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

from fastapi.testclient import TestClient

from healthdesk_agent.api import create_app
from healthdesk_agent.memory_profile import (
    MemoryBackfillService,
    MemoryFactExtractor,
    MemoryProfileService,
)
from healthdesk_agent.repository import AgentRepository
from healthdesk_agent.runtime import HealthDeskRuntime


ORIGINAL_MESSAGE = (
    "请记住，我喜欢吃果冻，并且我有脂肪肝，需要控制饮食、加强运动。"
    "在运动方面，我爱打羽毛球、会晨跑，我唱歌好听。"
)


def test_explicit_scope_extracts_all_atomic_facts_without_llm():
    result = MemoryFactExtractor().deterministic_extract(ORIGINAL_MESSAGE)

    categories = [item.category for item in result.facts]
    entities = [item.entity for item in result.facts]

    assert len(result.facts) >= 7
    assert {"preference", "health_constraint", "goal", "habit", "stable_fact"} <= set(
        categories
    )
    assert any("果冻" in item for item in entities)
    assert any("脂肪肝" in item for item in entities)
    assert any("羽毛球" in item for item in entities)
    assert any("晨跑" in item for item in entities)
    assert all(item.scope_explicit for item in result.facts)


def test_third_person_and_health_question_do_not_create_health_profile(tmp_path):
    repository = AgentRepository(tmp_path / "agent.db")
    service = MemoryProfileService(repository)

    service.process_message(
        user_id="u",
        thread_id="t",
        message_id="m1",
        text="朋友有脂肪肝。",
    )
    service.process_message(
        user_id="u",
        thread_id="t",
        message_id="m2",
        text="脂肪肝是什么？",
    )

    assert not [
        item
        for item in repository.profile_items("u")
        if item["category"] in {"health_constraint", "health_history"}
    ]
    repository.close()


def test_synonyms_share_key_and_duplicate_message_is_idempotent(tmp_path):
    repository = AgentRepository(tmp_path / "agent.db")
    service = MemoryProfileService(repository)

    first = service.process_message(
        user_id="u",
        thread_id="t",
        message_id="m1",
        text="我喜欢羽毛球。",
    )
    service.process_message(
        user_id="u",
        thread_id="t",
        message_id="m2",
        text="我爱打羽球。",
    )
    repeated = service.process_message(
        user_id="u",
        thread_id="t",
        message_id="m2",
        text="我爱打羽球。",
    )

    profile = repository.profile_items("u")
    assert first.status == "stored"
    assert repeated.status == "skipped"
    assert len(profile) == 1
    assert profile[0]["canonical_key"] == "preference:sport.badminton"
    assert profile[0]["mention_count"] == 2
    assert repository.count("memory_mentions") == 2
    repository.close()


def test_questions_form_inferred_interest_not_preference(tmp_path):
    repository = AgentRepository(tmp_path / "agent.db")
    service = MemoryProfileService(repository)

    for index, text in enumerate(
        ("甲醛是什么？", "甲醛有什么影响？", "如何关注甲醛？"),
        start=1,
    ):
        service.process_message(
            user_id="u",
            thread_id="t",
            message_id=f"m{index}",
            text=text,
        )

    profile = repository.profile_items("u")
    assert len(profile) == 1
    assert profile[0]["category"] == "topic_interest"
    assert profile[0]["inference_level"] == "inferred"
    assert profile[0]["question_count"] == 3
    assert profile[0]["confidence"] <= 0.65
    assert not [item for item in profile if item["category"] == "preference"]
    repository.close()


def test_explicit_correction_versions_current_habit(tmp_path):
    repository = AgentRepository(tmp_path / "agent.db")
    service = MemoryProfileService(repository)

    service.process_message(
        user_id="u",
        thread_id="t",
        message_id="m1",
        text="我最近在晨跑。",
    )
    service.process_message(
        user_id="u",
        thread_id="t",
        message_id="m2",
        text="我现在不再晨跑了。",
    )

    current = repository.profile_items("u")
    history = repository.profile_items("u", include_inactive=True)
    assert len(current) == 1
    assert current[0]["polarity"] == "negative"
    assert current[0]["status"] == "active"
    assert {item["status"] for item in history} == {"active", "superseded"}
    assert next(item for item in history if item["status"] == "superseded")[
        "superseded_by_profile_id"
    ] == current[0]["profile_item_id"]
    repository.close()


def test_delete_clears_content_and_old_backfill_is_suppressed(tmp_path):
    repository = AgentRepository(tmp_path / "agent.db")
    service = MemoryProfileService(repository)
    backfill = MemoryBackfillService(service)
    message = repository.save_conversation_message(
        "u",
        "t",
        "user",
        "我喜欢羽毛球。",
    )
    service.process_message(
        user_id="u",
        thread_id="t",
        message_id=message["message_id"],
        text="我喜欢羽毛球。",
        observed_at=datetime.now(timezone.utc) - timedelta(minutes=1),
    )
    profile_id = repository.profile_items("u")[0]["profile_item_id"]

    assert repository.delete_profile_item("u", profile_id)
    preview = backfill.preview(user_id="u")

    assert repository.profile_items("u") == []
    assert repository.user_memories("u") == []
    assert repository.count("memory_mentions") == 0
    assert repository.count("memory_deletions") == 1
    assert preview.candidates == []
    repository.close()


def test_chat_deletion_returns_receipt_and_removes_related_profiles(tmp_path):
    repository = AgentRepository(tmp_path / "agent.db")
    service = MemoryProfileService(repository)
    service.process_message(
        user_id="u",
        thread_id="t",
        message_id="m1",
        text="我喜欢羽毛球。",
    )

    receipt = service.process_message(
        user_id="u",
        thread_id="t",
        message_id="m2",
        text="删掉关于羽毛球的记忆。",
    )

    assert receipt.status == "stored"
    assert len(receipt.deleted_facts) == 1
    assert "已删除以下长期记忆" in receipt.message
    assert repository.profile_items("u") == []
    assert repository.user_memories("u") == []
    repository.close()


def test_backfill_preview_is_read_only_and_commit_is_idempotent(tmp_path):
    repository = AgentRepository(tmp_path / "agent.db")
    service = MemoryProfileService(repository)
    backfill = MemoryBackfillService(service)
    repository.save_conversation_message(
        "u",
        "t",
        "user",
        "请记住，我爱打羽毛球、会晨跑。",
    )

    preview = backfill.preview(user_id="u")
    assert len(preview.candidates) == 2
    assert repository.count("memory_mentions") == 0
    assert repository.count("profile_items") == 0
    assert repository.count("memory_items") == 0

    selected = [preview.candidates[0].candidate_id]
    committed = backfill.commit(user_id="u", run_id=preview.run_id, candidate_ids=selected)
    repeated = backfill.commit(user_id="u", run_id=preview.run_id, candidate_ids=selected)

    assert committed.status == "committed"
    assert committed.committed_count == 1
    assert repeated.status == "already_committed"
    assert repository.count("memory_mentions") == 1
    assert repository.count("profile_items") == 1
    repository.close()


def test_ambiguous_sentence_matches_realtime_and_backfill_classification(tmp_path):
    repository = AgentRepository(tmp_path / "agent.db")
    service = MemoryProfileService(repository)
    backfill = MemoryBackfillService(service)
    message_id = repository.save_conversation_message(
        "u", "t", "user", "我需要关注甲醛参数。"
    )

    _extraction, realtime, _skipped = service.normalize_message(
        user_id="u",
        thread_id="realtime",
        message_id="realtime-message",
        text="我需要关注甲醛参数。",
    )
    preview = backfill.preview(user_id="u", thread_id="t")

    assert message_id
    assert len(realtime) == 1
    assert len(preview.candidates) == 1
    assert preview.candidates[0].signal.category == realtime[0].category
    assert preview.candidates[0].signal.canonical_entity == realtime[0].canonical_entity
    assert preview.candidates[0].signal.extractor == "backfill"
    assert preview.candidates[0].review_outcomes[0].decision == "reclassify"
    assert repository.count("profile_items") == 0

    committed = backfill.commit(
        user_id="u",
        run_id=preview.run_id,
        candidate_ids=[preview.candidates[0].candidate_id],
    )

    assert committed.receipt.review_outcomes[0].final_category == "topic_interest"
    assert len(committed.receipt.review_event_ids) == 1
    assert len(
        repository.memory_semantic_reviews(
            "u", message_id=preview.candidates[0].source_message_id
        )
    ) == 1
    repository.close()


def test_llm_fact_not_present_in_source_is_rejected(tmp_path):
    class FakeReasoner:
        available = True
        remote_context_enabled = True

        def complete_json(self, **_kwargs):
            return SimpleNamespace(
                content={
                    "decision": "reclassify",
                    "category": "health_constraint",
                    "entity": "糖尿病",
                    "confidence": 0.99,
                    "evidence_text": "我需要关注甲醛参数",
                    "reason_code": "semantic_conflict",
                },
                runtime="openai_compatible:fake",
                error_type=None,
                error=None,
            )

    repository = AgentRepository(tmp_path / "agent.db")
    service = MemoryProfileService(repository, reasoner=FakeReasoner())

    receipt = service.process_message(
        user_id="u",
        thread_id="t",
        message_id="m1",
        text="我需要关注甲醛参数。",
    )

    assert receipt.stored_facts == []
    assert receipt.review_outcomes[0].reason_code == "entity_not_in_source"
    assert repository.count("profile_items") == 0
    repository.close()


def test_runtime_receipt_and_personal_followup_avoid_sensor_tools(tmp_path, monkeypatch):
    monkeypatch.setenv("HDA_MEMORY_DENSE", "0")
    monkeypatch.setenv("HDA_LLM_API_KEY", "")
    repository = AgentRepository(tmp_path / "agent.db")
    runtime = HealthDeskRuntime(repository)

    remembered = runtime.run(
        "请记住，我爱打羽毛球，曾经右脚踝在打羽毛球时骨折过。",
        user_id="u",
        thread_id="first",
    )
    recalled = runtime.run(
        "打羽毛球呢？",
        user_id="u",
        thread_id="second",
    )

    receipt = remembered.output.memory_receipt
    assert receipt is not None
    assert receipt.status == "stored"
    assert len(receipt.stored_facts) == 2
    assert {
        fact.canonical_key for fact in receipt.stored_facts
    } == {
        "preference:sport.badminton",
        "health_history:injury.right_ankle_fracture",
    }
    assert all(
        any(item["memory_id"] == fact.memory_id for item in repository.user_memories("u"))
        for fact in receipt.stored_facts
    )
    assert repository.count("memory_relations") == 1
    source_message = repository.conversation_messages("u", "first")[0]
    duplicate = runtime.memory.process_user_message(
        user_id="u",
        thread_id="first",
        message_id=source_message["message_id"],
        text="请记住，我爱打羽毛球，曾经右脚踝在打羽毛球时骨折过。",
    )
    assert duplicate.status == "skipped"
    assert repository.count("memory_relations") == 1
    injury_profile = next(
        item
        for item in repository.profile_items("u")
        if item["canonical_key"] == "health_history:injury.right_ankle_fracture"
    )
    assert injury_profile["relations"] == [
        {
            "target_canonical_entity": "sport.badminton",
            "relation_type": "injury_cause_activity",
            "evidence_text": "曾经右脚踝在打羽毛球时骨折过",
            "confidence": 0.95,
        }
    ]
    evidence = repository.profile_evidence("u", injury_profile["profile_item_id"])
    assert evidence[0]["relations"] == injury_profile["relations"]
    assistant = repository.conversation_messages("u", "first")[-1]
    assert assistant["content"] == remembered.output.summary
    assert "已记住以下内容" in remembered.output.summary
    assert recalled.intent.intents == ["personal_context"]
    assert recalled.output.task_type == "personal_context"
    assert recalled.output.tools_used == []
    assert recalled.context.model_calls == 0
    assert "羽毛球" in recalled.output.summary
    assert "骨折" in recalled.output.summary
    assert "我 喜欢 羽毛球" in recalled.output.summary
    assert "右脚踝骨折 由此造成 羽毛球" in recalled.output.summary
    latest_paths = repository.latest_profile_graph_paths("u")
    assert latest_paths["path_ids"]
    assert latest_paths["edge_ids"]
    recalled_injury = next(
        item
        for item in runtime.memory.search_memories("u", "羽毛球")
        if item["canonical_key"] == "health_history:injury.right_ankle_fracture"
    )
    assert recalled_injury["relations"][0]["target_canonical_entity"] == "sport.badminton"
    assert repository.delete_profile_item("u", injury_profile["profile_item_id"])
    assert repository.count("memory_relations") == 0

    runtime.close()
    repository.close()


def test_injury_and_preference_without_causal_word_are_not_related(tmp_path):
    repository = AgentRepository(tmp_path / "agent.db")
    service = MemoryProfileService(repository)

    receipt = service.process_message(
        user_id="u",
        thread_id="t",
        message_id="m1",
        text="请记住，我右脚踝骨折原因不明但我也喜欢羽毛球。",
    )

    assert receipt.status == "stored"
    assert repository.count("memory_relations") == 0
    repository.close()


def test_direct_injury_cause_statement_creates_user_confirmed_relation(tmp_path):
    repository = AgentRepository(tmp_path / "agent.db")
    service = MemoryProfileService(repository)

    receipt = service.process_message(
        user_id="u",
        thread_id="t",
        message_id="m1",
        text="我骨折受伤就是因为打羽毛球。",
    )

    assert receipt.status == "stored"
    assert receipt.stored_facts[0].canonical_key == "health_history:injury.fracture"
    relations = repository.memory_relations(
        "u",
        source_canonical_key="health_history:injury.fracture",
    )
    assert relations[0]["relation_type"] == "injury_cause_activity"
    assert relations[0]["target_canonical_entity"] == "sport.badminton"
    assert relations[0]["evidence_text"] == "我骨折受伤就是因为打羽毛球"
    repository.close()


def test_runtime_storage_failure_does_not_claim_success(tmp_path, monkeypatch):
    monkeypatch.setenv("HDA_MEMORY_DENSE", "0")
    monkeypatch.setenv("HDA_LLM_API_KEY", "")
    repository = AgentRepository(tmp_path / "agent.db")
    runtime = HealthDeskRuntime(repository)

    def fail(_signals):
        raise RuntimeError("write failed")

    monkeypatch.setattr(repository, "apply_memory_signals", fail)
    result = runtime.run(
        "请记住我喜欢羽毛球。",
        user_id="u",
        thread_id="t",
    )

    assert result.output.memory_receipt is not None
    assert result.output.memory_receipt.status == "failed"
    assert "写入失败" in result.output.summary
    assert "已记住以下内容" not in result.output.summary
    assert repository.count("memory_items") == 0

    runtime.close()
    repository.close()


def test_profile_and_backfill_api_are_user_scoped(tmp_path, monkeypatch):
    monkeypatch.setenv("HDA_MEMORY_DENSE", "0")
    monkeypatch.setenv("HDA_LLM_API_KEY", "")
    app = create_app(tmp_path / "agent.db")
    with TestClient(app) as client:
        response = client.post(
            "/api/v1/agent/run",
            json={
                "task": "请记住我喜欢羽毛球。",
                "user_id": "u",
                "thread_id": "t",
            },
        )
        assert response.status_code == 200
        profile = client.get("/api/v1/profile", params={"user_id": "u"}).json()
        assert len(profile) == 1
        profile_id = profile[0]["profile_item_id"]

        evidence = client.get(
            f"/api/v1/profile/{profile_id}/evidence",
            params={"user_id": "u"},
        )
        other_user = client.get(
            f"/api/v1/profile/{profile_id}/evidence",
            params={"user_id": "other"},
        )
        preview = client.post(
            "/api/v1/memory-backfill/preview",
            json={"user_id": "u", "limit": 100},
        )

        assert evidence.status_code == 200
        assert evidence.json()[0]["source_message_id"]
        assert other_user.status_code == 404
        assert preview.status_code == 200
        assert preview.json()["status"] == "previewed"
        assert preview.json()["candidates"] == []

        deleted = client.delete(
            f"/api/v1/profile/{profile_id}",
            params={"user_id": "u"},
        )
        assert deleted.status_code == 200
        assert client.get("/api/v1/profile", params={"user_id": "u"}).json() == []


def test_frequency_correction_creates_same_entity_profile_version(tmp_path):
    repository = AgentRepository(tmp_path / "agent.db")
    service = MemoryProfileService(repository)
    service.process_message(
        user_id="u", thread_id="t", message_id="m1", text="我每天晨跑。"
    )

    receipt = service.process_message(
        user_id="u",
        thread_id="t",
        message_id="m2",
        text="我不是每天晨跑，是每周三次。",
    )

    assert receipt.status == "stored"
    versions = [
        item
        for item in repository.profile_items("u", include_inactive=True, limit=20)
        if item["canonical_entity"] == "activity.morning_run"
    ]
    assert {item["status"] for item in versions} == {"active", "superseded"}
    assert next(item for item in versions if item["status"] == "active")["value"] == {
        "frequency": "每周三次"
    }
    repository.close()


def test_explicit_topic_correction_replaces_preference(tmp_path):
    repository = AgentRepository(tmp_path / "agent.db")
    service = MemoryProfileService(repository)
    service.process_message(
        user_id="u", thread_id="t", message_id="m1", text="我喜欢甲醛相关知识。"
    )

    receipt = service.process_message(
        user_id="u",
        thread_id="t",
        message_id="m2",
        text="甲醛只是关注，不是偏好。",
    )

    assert receipt.status == "stored"
    current = repository.profile_items("u")
    assert len(current) == 1
    assert current[0]["category"] == "topic_interest"
    assert current[0]["canonical_entity"] == "environment.formaldehyde"
    assert current[0]["inference_level"] == "explicit"
    repository.close()


def test_ambiguous_pronoun_correction_requests_clarification(tmp_path):
    repository = AgentRepository(tmp_path / "agent.db")
    service = MemoryProfileService(repository)
    service.process_message(
        user_id="u", thread_id="t", message_id="m1", text="我每天晨跑。"
    )
    service.process_message(
        user_id="u", thread_id="t", message_id="m2", text="我经常打羽毛球。"
    )

    receipt = service.process_message(
        user_id="u", thread_id="t", message_id="m3", text="我现在不做那个了。"
    )

    assert receipt.status == "skipped"
    assert receipt.needs_clarification is True
    assert len(receipt.clarification_candidates) == 2
    assert repository.count("profile_items") == 2
    repository.close()
