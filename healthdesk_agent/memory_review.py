"""Local authority policy and constrained semantic review for memory candidates."""

from __future__ import annotations

import os
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any

from pydantic import ValidationError

from .memory_rules import (
    AMBIGUOUS_INTENT_TRIGGERS,
    INFORMATION_REQUEST_MARKERS,
    MEMORY_DECISION_PRIORITY,
    MONITORING_INTENT_MARKERS,
    TRANSIENT_REQUEST_MARKERS,
    canonical_entity_for_text,
)
from .schemas import (
    MemoryDecisionOutcome,
    MemoryDecisionTier,
    MemoryFactCandidate,
    MemorySemanticReviewDecision,
)


def _enabled(name: str, default: str = "1") -> bool:
    return os.getenv(name, default).strip().lower() not in {"0", "false", "no", "off"}


def _bounded_float(name: str, default: float, minimum: float, maximum: float) -> float:
    try:
        value = float(os.getenv(name, str(default)))
    except ValueError:
        value = default
    return max(minimum, min(value, maximum))


@dataclass(frozen=True, slots=True)
class MemoryCandidateEnvelope:
    candidate: MemoryFactCandidate
    clause: str
    bounded_context: str
    tier: MemoryDecisionTier
    rule_id: str
    ambiguous: bool
    safety_sensitive: bool

    def model_payload(self) -> dict[str, Any]:
        return {
            "clause": self.clause[:600],
            "context": self.bounded_context[:600],
            "initial_candidate": {
                "category": self.candidate.category,
                "entity": self.candidate.entity,
                "evidence_text": self.candidate.evidence_text,
            },
            "allowed_categories": [
                "preference",
                "aversion",
                "habit",
                "goal",
                "device",
                "identity",
                "health_constraint",
                "health_history",
                "stable_fact",
                "topic_interest",
                "procedure",
            ],
            "allowed_decisions": ["accept", "reclassify", "reject", "clarify"],
            "allowed_reason_codes": [
                "monitoring_interest_not_goal",
                "transient_request",
                "semantic_conflict",
                "insufficient_context",
                "rule_accept",
            ],
            "output_contract": {
                "decision": "required: one allowed_decisions value",
                "category": (
                    "required: one allowed_categories value; return the initial category "
                    "for reject or clarify"
                ),
                "entity": "required: an exact substring of clause; do not rewrite it",
                "evidence_text": "required: an exact contiguous substring of clause",
                "confidence": "required: JSON number from 0.0 through 1.0",
                "reason_code": "required: one allowed_reason_codes value",
            },
            "confidence_rubric": {
                "0.90-0.99": "the clause directly and unambiguously supports the decision",
                "0.60-0.84": "two or more allowed interpretations remain plausible",
                "0.00-0.59": "the clause is insufficient for a durable-memory decision",
            },
            "decision_rules": [
                (
                    "A non-transient concern, monitoring need, parameter, metric, or standard "
                    "is reclassify + topic_interest, not reject and not goal."
                ),
                (
                    "A one-time information request with a transient time marker is reject + "
                    "transient_request."
                ),
                "Use clarify only when two or more allowed durable categories remain plausible.",
            ],
        }


class MemoryDecisionPolicy:
    """Assign immutable local authority and conservative offline outcomes."""

    priority = dict(MEMORY_DECISION_PRIORITY)

    @staticmethod
    def tier_for(candidate: MemoryFactCandidate) -> MemoryDecisionTier:
        evidence = candidate.evidence_text
        if candidate.signal_kind in {"correction", "deletion"}:
            return "user_correction"
        if candidate.category in {"aversion", "health_constraint", "health_history"}:
            return "safety_rule"
        if candidate.category == "goal" and any(
            trigger in evidence for trigger in AMBIGUOUS_INTENT_TRIGGERS
        ):
            return "llm_review"
        if candidate.signal_kind in {"question", "mention"}:
            return "frequency_inference"
        return "explicit_rule"

    def envelope(self, candidate: MemoryFactCandidate, context: str) -> MemoryCandidateEnvelope:
        tier = self.tier_for(candidate)
        return MemoryCandidateEnvelope(
            candidate=candidate,
            clause=candidate.evidence_text,
            bounded_context=context[:600],
            tier=tier,
            rule_id=f"memory.{tier}.v2",
            ambiguous=tier == "llm_review",
            safety_sensitive=tier in {"user_correction", "safety_rule"},
        )

    @staticmethod
    def _outcome(
        envelope: MemoryCandidateEnvelope,
        *,
        status: str,
        decision: str,
        candidate: MemoryFactCandidate | None,
        reason_code: str,
        runtime: str,
        confidence: float,
        reviewed: bool,
    ) -> MemoryDecisionOutcome:
        return MemoryDecisionOutcome(
            tier=envelope.tier,
            status=status,
            decision=decision,
            initial_category=envelope.candidate.category,
            final_category=candidate.category if candidate is not None else None,
            entity=(candidate or envelope.candidate).entity,
            evidence_text=envelope.candidate.evidence_text,
            confidence=confidence,
            reason_code=reason_code,
            runtime=runtime,
            rule_id=envelope.rule_id,
            reviewed=reviewed,
        )

    def accept_local(
        self, envelope: MemoryCandidateEnvelope
    ) -> tuple[MemoryFactCandidate, MemoryDecisionOutcome]:
        reason = {
            "user_correction": "user_correction",
            "safety_rule": "safety_rule",
            "explicit_rule": "explicit_rule",
            "frequency_inference": "rule_accept",
        }.get(envelope.tier, "rule_accept")
        return envelope.candidate, self._outcome(
            envelope,
            status="accepted",
            decision="accept",
            candidate=envelope.candidate,
            reason_code=reason,
            runtime="deterministic",
            confidence=envelope.candidate.confidence,
            reviewed=False,
        )

    def fallback(
        self,
        envelope: MemoryCandidateEnvelope,
        *,
        runtime: str,
        reason_code: str = "model_unavailable",
    ) -> tuple[MemoryFactCandidate | None, MemoryDecisionOutcome]:
        evidence = envelope.candidate.evidence_text
        if any(token in evidence for token in MONITORING_INTENT_MARKERS):
            candidate = envelope.candidate.model_copy(
                update={
                    "category": "topic_interest",
                    "temporal_scope": "stable",
                    "sensitivity": "normal",
                    "confidence": min(0.8, envelope.candidate.confidence),
                    "signal_kind": "explicit_statement",
                }
            )
            return candidate, self._outcome(
                envelope,
                status="accepted",
                decision="reclassify",
                candidate=candidate,
                reason_code="monitoring_interest_not_goal",
                runtime=runtime,
                confidence=candidate.confidence,
                reviewed=False,
            )
        if any(token in evidence for token in TRANSIENT_REQUEST_MARKERS) and any(
            token in evidence for token in INFORMATION_REQUEST_MARKERS
        ):
            return None, self._outcome(
                envelope,
                status="rejected",
                decision="reject",
                candidate=None,
                reason_code="transient_request",
                runtime=runtime,
                confidence=0.0,
                reviewed=False,
            )
        return None, self._outcome(
            envelope,
            status="clarification",
            decision="clarify",
            candidate=None,
            reason_code=reason_code,
            runtime=runtime,
            confidence=0.0,
            reviewed=False,
        )


class MemorySemanticReviewer:
    def __init__(self, reasoner: Any | None, policy: MemoryDecisionPolicy | None = None) -> None:
        self.reasoner = reasoner
        self.policy = policy or MemoryDecisionPolicy()

    @staticmethod
    def _entity_supported(entity: str, envelope: MemoryCandidateEnvelope) -> bool:
        compact_entity = "".join(entity.split()).lower()
        compact_source = "".join(envelope.clause.split()).lower()
        if compact_entity and compact_entity in compact_source:
            return True
        return canonical_entity_for_text(entity, envelope.clause) is not None

    def review(
        self, envelope: MemoryCandidateEnvelope
    ) -> tuple[MemoryFactCandidate | None, MemoryDecisionOutcome]:
        if not envelope.ambiguous:
            return self.policy.accept_local(envelope)
        reasoner = self.reasoner
        if not _enabled("HDA_MEMORY_SEMANTIC_REVIEW_ENABLED", "1"):
            return self.policy.fallback(
                envelope,
                runtime="deterministic_fallback:review_disabled",
                reason_code="review_disabled",
            )
        if (
            reasoner is None
            or not getattr(reasoner, "available", False)
            or not getattr(reasoner, "remote_context_enabled", True)
        ):
            return self.policy.fallback(
                envelope, runtime="deterministic_fallback:model_unavailable"
            )
        timeout = _bounded_float("HDA_MEMORY_REVIEW_TIMEOUT_SEC", 4.0, 0.5, 12.0)
        try:
            result = reasoner.complete_json(
                system_prompt=(
                    "你是长期记忆候选的受约束语义复核器。只判断给定 clause 中的一个候选，"
                    "不得新增事实、用户、ID 或数据库字段。关注、查询、监测参数不是个人目标；"
                    "短期信息请求不应持久化。只输出一个扁平 JSON 对象，必须且只能包含 "
                    "decision、category、entity、evidence_text、confidence、reason_code 六个字段；"
                    "每个字段都必须出现，严格遵守 output_contract 和 allowed_*，不得输出自然语言、"
                    "Markdown 或嵌套对象。confidence 是你对最终语义裁决的独立置信度，"
                    "不得复制或猜测初始规则分数，并须按照 confidence_rubric 校准。"
                    "必须执行 decision_rules：没有瞬时时间标记的稳定关注或监测需求应重新分类为 "
                    "topic_interest，只有一次性信息请求才拒绝。"
                ),
                payload=envelope.model_payload(),
                deadline_at=datetime.now(timezone.utc) + timedelta(seconds=timeout),
                temperature=0.0,
            )
        except Exception as exc:
            return self.policy.fallback(
                envelope,
                runtime=f"deterministic_fallback:reasoner_exception:{type(exc).__name__}",
                reason_code="model_error",
            )
        if not result.content:
            return self.policy.fallback(
                envelope,
                runtime=f"deterministic_fallback:{result.runtime}",
                reason_code="model_error",
            )
        try:
            decision = MemorySemanticReviewDecision.model_validate(result.content)
        except (ValidationError, TypeError, ValueError):
            return self.policy.fallback(
                envelope,
                runtime=f"deterministic_fallback:{result.runtime}:schema_error",
                reason_code="schema_error",
            )
        if decision.evidence_text not in envelope.clause:
            return None, self.policy._outcome(
                envelope,
                status="rejected",
                decision="reject",
                candidate=None,
                reason_code="evidence_not_in_source",
                runtime=result.runtime,
                confidence=decision.confidence,
                reviewed=True,
            )
        entity = decision.entity or envelope.candidate.entity
        if not self._entity_supported(entity, envelope):
            return None, self.policy._outcome(
                envelope,
                status="rejected",
                decision="reject",
                candidate=None,
                reason_code="entity_not_in_source",
                runtime=result.runtime,
                confidence=decision.confidence,
                reviewed=True,
            )
        if decision.decision == "reclassify" and decision.category is None:
            return None, self.policy._outcome(
                envelope,
                status="rejected",
                decision="reject",
                candidate=None,
                reason_code="schema_error",
                runtime=result.runtime,
                confidence=decision.confidence,
                reviewed=True,
            )

        accept_threshold = _bounded_float(
            "HDA_MEMORY_REVIEW_ACCEPT_CONFIDENCE", 0.85, 0.6, 0.99
        )
        clarify_threshold = _bounded_float(
            "HDA_MEMORY_REVIEW_CLARIFY_CONFIDENCE", 0.6, 0.3, accept_threshold
        )
        if decision.decision == "reject":
            return None, self.policy._outcome(
                envelope,
                status="rejected",
                decision="reject",
                candidate=None,
                reason_code=decision.reason_code,
                runtime=result.runtime,
                confidence=decision.confidence,
                reviewed=True,
            )
        if decision.decision == "clarify" or (
            clarify_threshold <= decision.confidence < accept_threshold
        ):
            return None, self.policy._outcome(
                envelope,
                status="clarification",
                decision="clarify",
                candidate=None,
                reason_code=decision.reason_code,
                runtime=result.runtime,
                confidence=decision.confidence,
                reviewed=True,
            )
        if decision.confidence < clarify_threshold:
            return None, self.policy._outcome(
                envelope,
                status="rejected",
                decision="reject",
                candidate=None,
                reason_code="low_confidence",
                runtime=result.runtime,
                confidence=decision.confidence,
                reviewed=True,
            )
        category = (
            decision.category
            if decision.decision == "reclassify" and decision.category is not None
            else envelope.candidate.category
        )
        if category == "goal" and any(
            token in envelope.candidate.evidence_text
            for token in MONITORING_INTENT_MARKERS
        ):
            category = "topic_interest"
            decision = decision.model_copy(
                update={
                    "decision": "reclassify",
                    "category": "topic_interest",
                    "reason_code": "monitoring_interest_not_goal",
                }
            )
        candidate = envelope.candidate.model_copy(
            update={
                "category": category,
                "entity": entity,
                "value": entity,
                "evidence_text": decision.evidence_text,
                "confidence": decision.confidence,
                "signal_kind": (
                    "explicit_statement"
                    if category == "topic_interest"
                    else envelope.candidate.signal_kind
                ),
                "temporal_scope": (
                    "stable" if category == "topic_interest" else envelope.candidate.temporal_scope
                ),
            }
        )
        return candidate, self.policy._outcome(
            envelope,
            status="accepted",
            decision=decision.decision,
            candidate=candidate,
            reason_code=decision.reason_code,
            runtime=result.runtime,
            confidence=decision.confidence,
            reviewed=True,
        )
