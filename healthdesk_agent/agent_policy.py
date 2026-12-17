"""Deterministic validation, progress, loop, and side-effect policies."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any

from . import desktop_context
from .external_routing import ExternalRoutingPolicy
from .intent import parse_intent
from .mcp.privacy import ExternalToolPrivacyGuard
from .repository import AgentRepository
from .schemas import (
    AgentInput,
    EvidenceProgress,
    ExecutionBudget,
    ExternalRouteDecision,
    IntentBundle,
    LocalEvidenceDecision,
    PlannerDecision,
    ReminderPolicy,
    ToolObservation,
)
from .tools import ReminderPolicyArguments, ToolExecutor, ToolRegistry


@dataclass(slots=True)
class ValidationOutcome:
    valid: bool
    errors: list[str] = field(default_factory=list)


@dataclass(slots=True)
class GuardOutcome:
    stop_reason: str | None = None
    duplicate_fingerprints: list[str] = field(default_factory=list)

    @property
    def should_stop(self) -> bool:
        return self.stop_reason is not None


@dataclass(slots=True)
class AuthorizationResult:
    allowed: bool
    reason: str
    idempotency_key: str | None = None
    decision_id: str | None = None
    result: dict[str, Any] = field(default_factory=dict)


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def build_execution_budget(mode: str, *, now: datetime | None = None) -> ExecutionBudget:
    started = now or utc_now()
    proactive = mode == "reminder_candidate"
    seconds_default = 15 if proactive else 30
    tokens_default = 24_000 if proactive else 48_000
    seconds = max(
        1,
        int(
            os.getenv(
                "HDA_PROACTIVE_DEADLINE_SEC" if proactive else "HDA_AGENT_DEADLINE_SEC",
                str(seconds_default),
            )
        ),
    )
    total_tokens = max(
        100,
        int(
            os.getenv(
                "HDA_PROACTIVE_TOTAL_TOKEN_BUDGET"
                if proactive
                else "HDA_AGENT_TOTAL_TOKEN_BUDGET",
                str(tokens_default),
            )
        ),
    )
    per_call = max(100, int(os.getenv("HDA_AGENT_MAX_INPUT_TOKENS", "12000")))
    return ExecutionBudget(
        started_at=started,
        deadline_at=started + timedelta(seconds=seconds),
        max_input_tokens_per_call=per_call,
        max_total_tokens=total_tokens,
    )


class PlanValidator:
    _KNOWLEDGE_TOOLS = {
        "search_health_knowledge",
        "search_visual_knowledge",
        "describe_document_image",
        "answer_chart_question",
        "calibrate_chart_coordinates",
    }

    def __init__(self, registry: ToolRegistry) -> None:
        self.registry = registry
        self.privacy_guard = ExternalToolPrivacyGuard()
        self.external_routing = ExternalRoutingPolicy()

    def validate(
        self,
        decision: PlannerDecision,
        agent_input: AgentInput,
        *,
        intent: IntentBundle | None = None,
        external_route: ExternalRouteDecision | None = None,
        local_evidence: LocalEvidenceDecision | None = None,
    ) -> ValidationOutcome:
        errors: list[str] = []
        candidate = agent_input.reminder_candidate
        intent = intent or parse_intent(agent_input.task)
        external_route = external_route or self.external_routing.decide(
            agent_input.task, intent
        )
        local_evidence = local_evidence or LocalEvidenceDecision()
        pure_knowledge = bool(
            "knowledge_qa" in intent.intents
            and set(intent.intents) <= {"knowledge_qa", "explanation", "visual_qa"}
            and not intent.context_dependent
        )
        reminder_actions = {"notify_now", "defer", "suppress"}
        if decision.action in reminder_actions:
            if agent_input.mode != "reminder_candidate" or candidate is None:
                errors.append("reminder_action_requires_candidate")
            elif decision.action not in candidate.allowed_actions:
                errors.append("reminder_action_not_allowed")
        elif agent_input.mode == "reminder_candidate" and decision.action not in {
            "call_tools",
            "refuse",
        }:
            errors.append("candidate_requires_reminder_decision")

        for call in decision.tool_calls:
            definition = self.registry.definition(call.name)
            if definition is None or not definition.planner_enabled:
                errors.append(f"unknown_tool:{call.name}")
                continue
            authorized_knowledge_web = bool(
                definition.origin == "mcp"
                and definition.capability == "web_search"
                and (
                    external_route.mode == "direct_web"
                    or (
                        external_route.mode == "local_then_web"
                        and external_route.web_fallback_allowed
                        and local_evidence.status in {"review", "insufficient"}
                    )
                )
            )
            if (
                pure_knowledge
                and call.name not in self._KNOWLEDGE_TOOLS
                and not authorized_knowledge_web
            ):
                errors.append(f"personal_context_tool_blocked:{call.name}")
                continue
            if definition.effect != "read_only":
                errors.append(f"side_effect_tool_blocked:{call.name}")
                continue
            if definition.origin == "mcp":
                if definition.capability == "weather":
                    capability_allowed = external_route.mode == "weather"
                elif definition.capability in {"web_search", "generic_read_only"}:
                    capability_allowed = bool(
                        external_route.mode == "direct_web"
                        or (
                            external_route.mode == "local_then_web"
                            and external_route.web_fallback_allowed
                            and local_evidence.status in {"review", "insufficient"}
                        )
                    )
                else:
                    capability_allowed = False
                if not capability_allowed:
                    errors.append(f"external_capability_not_requested:{call.name}")
                    continue
            try:
                if definition.argument_validator is not None:
                    validated = definition.argument_validator(dict(call.arguments))
                else:
                    validated = definition.arguments_model.model_validate(
                        call.arguments
                    ).model_dump(exclude_none=True)
            except Exception:
                errors.append(f"invalid_arguments:{call.name}")
                continue
            if definition.privacy == "external_public":
                privacy = self.privacy_guard.authorize(
                    capability=definition.capability,
                    arguments=validated,
                    agent_input=agent_input,
                    intent=intent,
                )
                if not privacy.allowed:
                    errors.append(
                        f"external_privacy_blocked:{call.name}:{privacy.reason or 'blocked'}"
                    )
                    continue
                call.arguments = privacy.arguments

        effect = decision.effect
        if effect is not None and effect.effect_type == "proactive_notification":
            if candidate is None or effect.candidate_id != candidate.candidate_id:
                errors.append("effect_candidate_mismatch")
        if effect is not None and effect.effect_type == "reminder_policy_update":
            if agent_input.mode != "user_request":
                errors.append("policy_update_requires_user_request")
            if intent.side_effect != "set_reminder_policy":
                errors.append("policy_update_not_explicitly_requested")
            try:
                ReminderPolicyArguments.model_validate(effect.payload)
            except Exception:
                errors.append("invalid_reminder_policy_update")
        return ValidationOutcome(valid=not errors, errors=errors)


class EvidencePolicy:
    def assess(
        self,
        previous_evidence_ids: list[str],
        observations: list[ToolObservation],
        *,
        evidence_gaps: list[str] | None = None,
    ) -> EvidenceProgress:
        existing = set(previous_evidence_ids)
        all_ids = list(previous_evidence_ids)
        added: list[str] = []
        satisfied: list[str] = []
        missing: list[str] = []
        limitations: list[str] = []
        for observation in observations:
            limitations.extend(observation.limitations)
            if observation.status == "ok":
                satisfied.append(f"tool:{observation.tool_name}")
                for evidence_id in observation.evidence_ids:
                    if evidence_id not in existing:
                        existing.add(evidence_id)
                        all_ids.append(evidence_id)
                        added.append(evidence_id)
            else:
                missing.append(f"tool:{observation.tool_name}:{observation.status}")
        gaps = list(evidence_gaps or [])
        if observations and not added:
            status = "blocked"
            stop_reason = "no_progress"
        elif missing and not added:
            status = "blocked"
            stop_reason = "tool_unavailable"
        elif gaps:
            status = "need_more"
            stop_reason = None
        elif added:
            status = "sufficient"
            stop_reason = None
        else:
            status = "limited"
            stop_reason = None
        return EvidenceProgress(
            status=status,
            satisfied=list(dict.fromkeys(satisfied)),
            missing=list(dict.fromkeys([*gaps, *missing])),
            limitations=list(dict.fromkeys(limitations)),
            evidence_ids=all_ids,
            new_evidence_count=len(added),
            stop_reason=stop_reason,
        )


class LoopGuard:
    def check_plan(
        self,
        decision: PlannerDecision,
        called_fingerprints: set[str],
        budget: ExecutionBudget,
        *,
        now: datetime | None = None,
    ) -> GuardOutcome:
        budget_reason = self.budget_reason(budget, now=now)
        if budget_reason:
            return GuardOutcome(stop_reason=budget_reason)
        if decision.action != "call_tools":
            return GuardOutcome()
        fingerprints = [
            ToolExecutor.fingerprint(call.name, call.arguments) for call in decision.tool_calls
        ]
        duplicates = [value for value in fingerprints if value in called_fingerprints]
        if duplicates:
            return GuardOutcome(
                stop_reason="duplicate_action",
                duplicate_fingerprints=duplicates,
            )
        if len(set(fingerprints)) != len(fingerprints):
            return GuardOutcome(
                stop_reason="duplicate_action",
                duplicate_fingerprints=fingerprints,
            )
        return GuardOutcome()

    @staticmethod
    def budget_reason(
        budget: ExecutionBudget,
        *,
        now: datetime | None = None,
    ) -> str | None:
        if (now or utc_now()) >= budget.deadline_at:
            return "budget_exhausted"
        if budget.total_tokens >= budget.max_total_tokens:
            return "budget_exhausted"
        return None

    @staticmethod
    def progress_reason(progress: EvidenceProgress) -> str | None:
        if progress.new_evidence_count == 0 and progress.status in {"blocked", "need_more"}:
            return progress.stop_reason or "no_progress"
        return None


class SideEffectController:
    def __init__(self, repository: AgentRepository) -> None:
        self.repository = repository

    def authorize(
        self,
        decision: PlannerDecision,
        agent_input: AgentInput,
        trace_id: str,
        *,
        now: datetime | None = None,
    ) -> AuthorizationResult:
        current = now or utc_now()
        candidate = agent_input.reminder_candidate
        if decision.action == "suppress":
            if candidate is None:
                return AuthorizationResult(False, "candidate_required")
            decision_id = self.repository.save_reminder_decision(
                candidate.candidate_id,
                trace_id,
                "suppress",
                rationale=decision.rationale_summary,
                payload={"candidate": candidate.model_dump(mode="json")},
            )
            return AuthorizationResult(True, "suppressed", decision_id=decision_id)
        if decision.action == "defer":
            if candidate is None or decision.defer_seconds is None:
                return AuthorizationResult(False, "candidate_and_defer_seconds_required")
            if current >= candidate.expires_at:
                return AuthorizationResult(False, "candidate_expired")
            defer_until = min(current + timedelta(seconds=decision.defer_seconds), candidate.expires_at)
            decision_id = self.repository.save_reminder_decision(
                candidate.candidate_id,
                trace_id,
                "defer",
                rationale=decision.rationale_summary,
                defer_until=defer_until,
                payload={"candidate": candidate.model_dump(mode="json")},
            )
            return AuthorizationResult(
                True,
                "deferred",
                decision_id=decision_id,
                result={"defer_until": defer_until.isoformat()},
            )
        effect = decision.effect
        if effect is None:
            return AuthorizationResult(True, "no_effect")
        if effect.effect_type == "proactive_notification":
            if candidate is None or agent_input.mode != "reminder_candidate":
                return AuthorizationResult(False, "candidate_required")
            if effect.candidate_id != candidate.candidate_id:
                return AuthorizationResult(False, "candidate_mismatch")
            if current >= candidate.expires_at:
                return AuthorizationResult(False, "candidate_expired")
            if desktop_context.desktop_blocked(self.repository):
                return AuthorizationResult(False, "desktop_blocked")
            previous = self.repository.last_completed_effect(candidate.cooldown_key)
            if previous and previous.get("completed_at"):
                completed = datetime.fromisoformat(
                    str(previous["completed_at"]).replace("Z", "+00:00")
                )
                cooldown = self.repository.get_thresholds().proactive_cooldown_sec
                if (current - completed).total_seconds() < cooldown:
                    return AuthorizationResult(False, "cooldown_active")
            reserved = self.repository.reserve_effect(
                effect.idempotency_key,
                trace_id,
                effect.effect_type,
                effect.payload,
                candidate_id=candidate.candidate_id,
                cooldown_key=candidate.cooldown_key,
            )
            if not reserved:
                return AuthorizationResult(False, "duplicate_effect")
            return AuthorizationResult(
                True,
                "authorized",
                idempotency_key=effect.idempotency_key,
            )
        if effect.effect_type == "reminder_policy_update":
            if parse_intent(agent_input.task).side_effect != "set_reminder_policy":
                return AuthorizationResult(False, "policy_update_not_explicit")
            reserved = self.repository.reserve_effect(
                effect.idempotency_key,
                trace_id,
                effect.effect_type,
                effect.payload,
            )
            return AuthorizationResult(
                reserved,
                "authorized" if reserved else "duplicate_effect",
                idempotency_key=effect.idempotency_key if reserved else None,
            )
        return AuthorizationResult(False, "unsupported_effect")

    def commit(
        self,
        decision: PlannerDecision,
        authorization: AuthorizationResult,
        agent_input: AgentInput,
        trace_id: str,
    ) -> AuthorizationResult:
        if not authorization.allowed or authorization.idempotency_key is None:
            return authorization
        effect = decision.effect
        if effect is None:
            return authorization
        try:
            if effect.effect_type == "reminder_policy_update":
                change = ReminderPolicyArguments.model_validate(effect.payload)
                values = self.repository.get_reminder_policy().model_dump()
                values.update(change.model_dump(exclude_none=True))
                values.update({"source": "agent", "updated_at": utc_now()})
                policy = ReminderPolicy.model_validate(values)
                self.repository.set_reminder_policy(policy)
                result = {"reminder_policy": policy.model_dump(mode="json")}
            else:
                candidate = agent_input.reminder_candidate
                if candidate is None:
                    raise ValueError("candidate missing during effect commit")
                decision_id = self.repository.save_reminder_decision(
                    candidate.candidate_id,
                    trace_id,
                    "notify_now",
                    rationale=decision.rationale_summary,
                    payload={
                        "candidate": candidate.model_dump(mode="json"),
                        "effect": effect.model_dump(mode="json"),
                    },
                )
                result = {
                    "decision_id": decision_id,
                    "candidate_id": candidate.candidate_id,
                    "ready_to_publish": True,
                }
            self.repository.complete_effect(
                authorization.idempotency_key,
                status="completed",
                result=result,
            )
            authorization.result = result
            authorization.reason = "committed"
            return authorization
        except Exception as exc:
            self.repository.complete_effect(
                authorization.idempotency_key,
                status="failed",
                result={"error": type(exc).__name__},
            )
            return AuthorizationResult(
                False,
                "commit_failed",
                idempotency_key=authorization.idempotency_key,
                result={"error": str(exc)[:300]},
            )
