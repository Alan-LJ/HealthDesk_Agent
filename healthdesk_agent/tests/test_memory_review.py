from __future__ import annotations

import sqlite3
from types import SimpleNamespace

import pytest
from pydantic import ValidationError

from healthdesk_agent.memory_review import MemoryDecisionPolicy
from healthdesk_agent.memory_profile import MemoryProfileService
from healthdesk_agent.repository import AgentRepository
from healthdesk_agent.schemas import MemorySemanticReviewDecision


class FakeReasoner:
    available = True
    remote_context_enabled = True

    def __init__(self, content):
        self.content = content
        self.calls = []

    def complete_json(self, **kwargs):
        self.calls.append(kwargs)
        return SimpleNamespace(
            content=self.content,
            runtime="openai_compatible:fake-reviewer",
            error_type=None,
            error=None,
        )


class FailingTimelineConnection:
    def __init__(self, connection):
        self.connection = connection

    def execute(self, sql, parameters=()):
        if "INSERT OR IGNORE INTO profile_change_events" in sql:
            raise sqlite3.OperationalError("injected timeline failure")
        return self.connection.execute(sql, parameters)

    def __getattr__(self, name):
        return getattr(self.connection, name)


class RaisingReasoner:
    available = True
    remote_context_enabled = True

    def complete_json(self, **_kwargs):
        raise TimeoutError("injected reviewer timeout")


def test_authority_priority_is_fixed_and_descending():
    assert list(MemoryDecisionPolicy.priority) == [
        "user_correction",
        "safety_rule",
        "explicit_rule",
        "llm_review",
        "frequency_inference",
    ]
    assert list(MemoryDecisionPolicy.priority.values()) == [50, 40, 30, 20, 10]


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("decision", "overwrite"),
        ("category", "monitoring_requirement"),
        ("reason_code", "free form explanation"),
        ("confidence", 1.01),
        ("entity", "甲" * 161),
        ("evidence_text", "甲" * 601),
    ],
)
def test_review_schema_rejects_unknown_or_unbounded_values(field, value):
    payload = {
        "decision": "reclassify",
        "category": "topic_interest",
        "entity": "甲醛",
        "evidence_text": "我需要关注甲醛参数",
        "confidence": 0.95,
        "reason_code": "monitoring_interest_not_goal",
    }
    payload[field] = value

    with pytest.raises(ValidationError):
        MemorySemanticReviewDecision.model_validate(payload)


def test_explicit_and_safety_rules_do_not_call_reviewer(tmp_path):
    reasoner = FakeReasoner({})
    repository = AgentRepository(tmp_path / "agent.db")
    service = MemoryProfileService(repository, reasoner=reasoner)

    goal = service.process_message(
        user_id="u",
        thread_id="t",
        message_id="m1",
        text="我的目标是半年减重5kg。",
    )
    safety = service.process_message(
        user_id="u",
        thread_id="t",
        message_id="m2",
        text="我需要避免花生。",
    )

    assert reasoner.calls == []
    assert goal.review_outcomes[0].tier == "explicit_rule"
    assert safety.review_outcomes[0].tier == "safety_rule"
    assert {item["category"] for item in repository.profile_items("u")} == {
        "goal",
        "aversion",
    }
    repository.close()


def test_ambiguous_monitoring_intent_is_reclassified_by_llm(tmp_path):
    reasoner = FakeReasoner(
        {
            "decision": "reclassify",
            "category": "topic_interest",
            "entity": "甲醛",
            "evidence_text": "我需要关注甲醛的参数",
            "confidence": 0.94,
            "reason_code": "monitoring_interest_not_goal",
        }
    )
    repository = AgentRepository(tmp_path / "agent.db")
    service = MemoryProfileService(repository, reasoner=reasoner)

    receipt = service.process_message(
        user_id="private-user",
        thread_id="private-thread",
        message_id="private-message",
        text="我需要关注甲醛的参数。",
    )

    assert len(reasoner.calls) == 1
    payload = reasoner.calls[0]["payload"]
    serialized = repr(payload)
    assert "private-user" not in serialized
    assert "private-thread" not in serialized
    assert "private-message" not in serialized
    assert reasoner.calls[0]["temperature"] == 0.0
    assert set(payload["output_contract"]) == {
        "decision",
        "category",
        "entity",
        "evidence_text",
        "confidence",
        "reason_code",
    }
    assert "confidence" not in payload["initial_candidate"]
    assert "confidence_rubric" in payload
    assert "decision_rules" in payload
    profile = repository.profile_items("private-user")
    assert len(profile) == 1
    assert profile[0]["canonical_key"] == "topic_interest:environment.formaldehyde"
    assert profile[0]["inference_level"] == "explicit"
    assert receipt.review_outcomes[0].reviewed is True
    assert receipt.review_outcomes[0].tier == "llm_review"
    assert len(receipt.review_event_ids) == 1
    reviews = repository.memory_semantic_reviews("private-user")
    assert reviews[0]["reason_code"] == "monitoring_interest_not_goal"
    assert "evidence" not in reviews[0]
    repository.close()


def test_incomplete_model_output_uses_conservative_local_fallback(tmp_path):
    reasoner = FakeReasoner(
        {
            "decision": "reclassify",
            "category": "topic_interest",
            "reason_code": "monitoring_interest_not_goal",
        }
    )
    repository = AgentRepository(tmp_path / "agent.db")
    service = MemoryProfileService(repository, reasoner=reasoner)

    receipt = service.process_message(
        user_id="u", thread_id="t", message_id="m1", text="我需要关注甲醛参数。"
    )

    assert receipt.review_outcomes[0].decision == "reclassify"
    assert receipt.review_outcomes[0].reviewed is False
    assert receipt.review_outcomes[0].runtime.endswith(":schema_error")
    assert repository.profile_items("u")[0]["category"] == "topic_interest"
    repository.close()


def test_extra_model_control_field_cannot_bypass_schema(tmp_path):
    reasoner = FakeReasoner(
        {
            "decision": "accept",
            "category": "goal",
            "entity": "每天走8000步",
            "evidence_text": "我需要每天走8000步",
            "confidence": 0.99,
            "reason_code": "rule_accept",
            "profile_item_id": "overwrite-production-row",
        }
    )
    repository = AgentRepository(tmp_path / "agent.db")
    service = MemoryProfileService(repository, reasoner=reasoner)

    receipt = service.process_message(
        user_id="u", thread_id="t", message_id="m1", text="我需要每天走8000步。"
    )

    assert receipt.needs_clarification is True
    assert receipt.review_outcomes[0].reason_code == "schema_error"
    assert repository.count("profile_items") == 0
    repository.close()


def test_evidence_outside_reviewed_clause_is_rejected(tmp_path):
    reasoner = FakeReasoner(
        {
            "decision": "accept",
            "category": "goal",
            "entity": "每天走8000步",
            "evidence_text": "我喜欢羽毛球",
            "confidence": 0.95,
            "reason_code": "rule_accept",
        }
    )
    repository = AgentRepository(tmp_path / "agent.db")
    service = MemoryProfileService(repository, reasoner=reasoner)

    receipt = service.process_message(
        user_id="u",
        thread_id="t",
        message_id="m1",
        text="我喜欢羽毛球。我需要每天走8000步。",
    )

    reviewed = next(item for item in receipt.review_outcomes if item.tier == "llm_review")
    assert reviewed.reason_code == "evidence_not_in_source"
    assert not [item for item in repository.profile_items("u") if item["category"] == "goal"]
    repository.close()


def test_hallucinated_entity_is_rejected_without_local_replacement(tmp_path):
    reasoner = FakeReasoner(
        {
            "decision": "reclassify",
            "category": "health_constraint",
            "entity": "糖尿病",
            "evidence_text": "我需要关注甲醛参数",
            "confidence": 0.99,
            "reason_code": "semantic_conflict",
        }
    )
    repository = AgentRepository(tmp_path / "agent.db")
    service = MemoryProfileService(repository, reasoner=reasoner)

    receipt = service.process_message(
        user_id="u", thread_id="t", message_id="m1", text="我需要关注甲醛参数。"
    )

    assert receipt.status == "skipped"
    assert receipt.review_outcomes[0].reason_code == "entity_not_in_source"
    assert repository.count("profile_items") == 0
    assert repository.count("memory_items") == 0
    repository.close()


def test_llm_cannot_accept_monitoring_phrase_as_goal(tmp_path):
    reasoner = FakeReasoner(
        {
            "decision": "accept",
            "category": "goal",
            "entity": "关注甲醛参数",
            "evidence_text": "我需要关注甲醛参数",
            "confidence": 0.99,
            "reason_code": "rule_accept",
        }
    )
    repository = AgentRepository(tmp_path / "agent.db")
    service = MemoryProfileService(repository, reasoner=reasoner)

    service.process_message(
        user_id="u", thread_id="t", message_id="m1", text="我需要关注甲醛参数。"
    )

    profile = repository.profile_items("u")
    assert profile[0]["category"] == "topic_interest"
    assert not [item for item in profile if item["category"] == "goal"]
    repository.close()


def test_medium_confidence_requests_clarification(tmp_path):
    reasoner = FakeReasoner(
        {
            "decision": "reclassify",
            "category": "goal",
            "entity": "每天走8000步",
            "evidence_text": "我需要每天走8000步",
            "confidence": 0.7,
            "reason_code": "insufficient_context",
        }
    )
    repository = AgentRepository(tmp_path / "agent.db")
    service = MemoryProfileService(repository, reasoner=reasoner)

    receipt = service.process_message(
        user_id="u", thread_id="t", message_id="m1", text="我需要每天走8000步。"
    )

    assert receipt.needs_clarification is True
    assert receipt.clarification_candidates == ["每天走8000步"]
    assert "多种含义" in receipt.message
    assert repository.count("profile_items") == 0
    repository.close()


def test_high_confidence_ambiguous_goal_is_stored(tmp_path):
    reasoner = FakeReasoner(
        {
            "decision": "accept",
            "category": "goal",
            "entity": "每天走8000步",
            "evidence_text": "我需要每天走8000步",
            "confidence": 0.95,
            "reason_code": "rule_accept",
        }
    )
    repository = AgentRepository(tmp_path / "agent.db")
    service = MemoryProfileService(repository, reasoner=reasoner)

    receipt = service.process_message(
        user_id="u", thread_id="t", message_id="m1", text="我需要每天走8000步。"
    )

    assert receipt.status == "stored"
    assert receipt.review_outcomes[0].final_category == "goal"
    assert repository.profile_items("u")[0]["category"] == "goal"
    repository.close()


def test_low_confidence_is_rejected(tmp_path):
    reasoner = FakeReasoner(
        {
            "decision": "accept",
            "category": "goal",
            "entity": "每天走8000步",
            "evidence_text": "我需要每天走8000步",
            "confidence": 0.59,
            "reason_code": "insufficient_context",
        }
    )
    repository = AgentRepository(tmp_path / "agent.db")
    service = MemoryProfileService(repository, reasoner=reasoner)

    receipt = service.process_message(
        user_id="u", thread_id="t", message_id="m1", text="我需要每天走8000步。"
    )

    assert receipt.review_outcomes[0].reason_code == "low_confidence"
    assert repository.count("profile_items") == 0
    repository.close()


def test_reasoner_exception_falls_back_without_failing_write(tmp_path):
    repository = AgentRepository(tmp_path / "agent.db")
    service = MemoryProfileService(repository, reasoner=RaisingReasoner())

    receipt = service.process_message(
        user_id="u", thread_id="t", message_id="m1", text="我需要关注甲醛参数。"
    )

    assert receipt.status == "stored"
    assert receipt.review_outcomes[0].runtime.endswith("TimeoutError")
    assert repository.profile_items("u")[0]["category"] == "topic_interest"
    repository.close()


def test_offline_monitoring_fallback_and_transient_rejection(tmp_path):
    repository = AgentRepository(tmp_path / "agent.db")
    service = MemoryProfileService(repository)

    monitoring = service.process_message(
        user_id="u", thread_id="t", message_id="m1", text="我需要关注甲醛参数。"
    )
    transient = service.process_message(
        user_id="u", thread_id="t", message_id="m2", text="我想知道明天天气。"
    )

    assert monitoring.review_outcomes[0].decision == "reclassify"
    assert monitoring.review_outcomes[0].reviewed is False
    assert transient.review_outcomes[0].reason_code == "transient_request"
    assert [item["canonical_key"] for item in repository.profile_items("u")] == [
        "topic_interest:environment.formaldehyde"
    ]
    repository.close()


def test_duplicate_ambiguous_candidates_call_reviewer_once_and_audit_once(tmp_path):
    reasoner = FakeReasoner(
        {
            "decision": "reclassify",
            "category": "topic_interest",
            "entity": "甲醛",
            "evidence_text": "我需要关注甲醛参数",
            "confidence": 0.95,
            "reason_code": "monitoring_interest_not_goal",
        }
    )
    repository = AgentRepository(tmp_path / "agent.db")
    service = MemoryProfileService(repository, reasoner=reasoner)
    text = "我需要关注甲醛参数。我需要关注甲醛参数。"

    service.process_message(user_id="u", thread_id="t", message_id="m1", text=text)
    service.process_message(user_id="u", thread_id="t", message_id="m1", text=text)

    assert len(reasoner.calls) == 2
    assert len(repository.memory_semantic_reviews("u", message_id="m1")) == 1
    assert len(repository.profile_items("u")) == 1
    repository.close()


def test_topic_correction_supersedes_goal_with_version_link(tmp_path):
    repository = AgentRepository(tmp_path / "agent.db")
    service = MemoryProfileService(repository)
    service.process_message(
        user_id="u", thread_id="t", message_id="m1", text="我的目标是甲醛。"
    )

    receipt = service.process_message(
        user_id="u",
        thread_id="profile-graph",
        message_id="m2",
        text="甲醛只是关注，不是目标。",
    )

    assert receipt.status == "stored"
    current = repository.profile_items("u")
    versions = repository.profile_items("u", include_inactive=True)
    assert len(current) == 1
    assert current[0]["canonical_key"] == "topic_interest:environment.formaldehyde"
    old = next(item for item in versions if item["category"] == "goal")
    assert old["status"] == "superseded"
    assert old["superseded_by_profile_id"] == current[0]["profile_item_id"]
    timeline = repository.profile_graph_timeline("u")
    assert timeline[0]["action"] == "reclassify"
    assert timeline[0]["source_kind"] == "user_edit"
    repository.close()


def test_reclassification_rolls_back_if_timeline_write_fails(tmp_path):
    repository = AgentRepository(tmp_path / "agent.db")
    service = MemoryProfileService(repository)
    service.process_message(
        user_id="u", thread_id="t", message_id="m1", text="我的目标是甲醛。"
    )
    original_connection = repository._connection
    repository._connection = FailingTimelineConnection(original_connection)

    receipt = service.process_message(
        user_id="u",
        thread_id="profile-graph",
        message_id="m2",
        text="甲醛只是关注，不是目标。",
    )

    assert receipt.status == "failed"
    current = repository.profile_items("u")
    assert len(current) == 1
    assert current[0]["canonical_key"] == "goal:environment.formaldehyde"
    assert repository.count("memory_mentions") == 1
    repository.close()


def test_reclassification_is_scoped_to_one_user(tmp_path):
    repository = AgentRepository(tmp_path / "agent.db")
    service = MemoryProfileService(repository)
    for user_id in ("u1", "u2"):
        service.process_message(
            user_id=user_id,
            thread_id="t",
            message_id=f"{user_id}-m1",
            text="我的目标是甲醛。",
        )

    service.process_message(
        user_id="u1",
        thread_id="profile-graph",
        message_id="u1-m2",
        text="甲醛只是关注，不是目标。",
    )

    assert repository.profile_items("u1")[0]["category"] == "topic_interest"
    assert repository.profile_items("u2")[0]["category"] == "goal"
    repository.close()
