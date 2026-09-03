from __future__ import annotations

from datetime import datetime, timedelta, timezone

from healthdesk_agent.agent_policy import (
    EvidencePolicy,
    LoopGuard,
    PlanValidator,
    SideEffectController,
    build_execution_budget,
)
from healthdesk_agent.agent_planner import PlannerInvocation
from healthdesk_agent.mcp.models import ExternalWebSearchArguments
from healthdesk_agent.repository import AgentRepository
from healthdesk_agent.runtime import GraphRecursionError, HealthDeskRuntime
from healthdesk_agent.schemas import (
    AgentInput,
    EffectProposal,
    PlannerDecision,
    PlannedToolCall,
    LocalEvidenceDecision,
    ReminderCandidate,
    ResponseDraft,
    ToolObservation,
)
from healthdesk_agent.tools import HealthDeskTools, ToolDefinition, ToolExecutor


class SequencePlanner:
    available = True

    def __init__(self, decisions):
        self.decisions = list(decisions)
        self.calls = 0

    def plan(self, *args, **kwargs):
        decision = self.decisions[self.calls]
        self.calls += 1
        return PlannerInvocation(
            decision=decision,
            runtime="test_planner",
            input_tokens=20,
            output_tokens=10,
        )


class OfflineReasoner:
    available = False

    @staticmethod
    def refine(task, analysis, knowledge, mode, conversation_context):
        return analysis, "local_deterministic"


class RecursingGraph:
    @staticmethod
    def invoke(*args, **kwargs):
        raise GraphRecursionError("forced recursion guard")


def _call(name: str = "get_health_snapshot", **arguments):
    return PlannedToolCall(name=name, arguments=arguments, purpose="fill current evidence")


def _candidate(now: datetime) -> ReminderCandidate:
    return ReminderCandidate(
        candidate_id="candidate-policy-1",
        kind="posture_low_sustained",
        reason="posture_low_sustained",
        observed_at=now,
        expires_at=now + timedelta(minutes=5),
        cooldown_key="posture:local-user",
        evidence={"score": 70, "threshold": 80},
    )


def test_plan_validator_blocks_unknown_side_effect_and_out_of_context_actions(tmp_path):
    repository = AgentRepository(tmp_path / "agent.db")
    tools = HealthDeskTools(repository)
    validator = PlanValidator(tools.registry)
    user_input = AgentInput(task="How am I doing?")

    unknown = PlannerDecision(action="call_tools", tool_calls=[_call("shell")])
    notify = PlannerDecision(
        action="notify_now",
        response=ResponseDraft(summary="stand"),
        effect=EffectProposal(
            effect_type="proactive_notification",
            idempotency_key="effect-policy-1",
            candidate_id="candidate-policy-1",
        ),
    )
    side_effect_tool = PlannerDecision(
        action="call_tools",
        tool_calls=[_call("set_reminder_policy", interval_minutes=10)],
    )

    assert not validator.validate(unknown, user_input).valid
    assert not validator.validate(notify, user_input).valid
    assert not validator.validate(side_effect_tool, user_input).valid
    tools.close()
    repository.close()


def test_plan_validator_blocks_personal_context_tools_for_pure_knowledge(tmp_path):
    repository = AgentRepository(tmp_path / "agent.db")
    tools = HealthDeskTools(repository)
    validator = PlanValidator(tools.registry)
    user_input = AgentInput(task="什么是健康的屏幕距离？")

    sensor_plan = PlannerDecision(
        action="call_tools",
        tool_calls=[_call("get_health_snapshot")],
    )
    rag_plan = PlannerDecision(
        action="call_tools",
        tool_calls=[_call("search_health_knowledge", query=user_input.task)],
    )

    blocked = validator.validate(sensor_plan, user_input)
    assert not blocked.valid
    assert blocked.errors == ["personal_context_tool_blocked:get_health_snapshot"]
    assert validator.validate(rag_plan, user_input).valid
    tools.close()
    repository.close()


def test_plan_validator_requires_external_route_or_local_evidence_gap(tmp_path):
    repository = AgentRepository(tmp_path / "agent.db")
    tools = HealthDeskTools(repository)
    dispose = tools.registry.register(
        ToolDefinition(
            name="search_external_web",
            description="查询公开网页",
            handler=lambda **_arguments: {},
            arguments_model=ExternalWebSearchArguments,
            privacy="external_public",
            origin="mcp",
            capability="web_search",
        )
    )
    validator = PlanValidator(tools.registry)

    def web_plan(query: str) -> PlannerDecision:
        return PlannerDecision(
            action="call_tools",
            tool_calls=[
                _call(
                    "search_external_web",
                    query=query,
                    max_results=5,
                    language="zh",
                )
            ],
        )

    assert not validator.validate(web_plan("讲个笑话"), AgentInput(task="讲个笑话")).valid
    assert validator.validate(
        web_plan("国际金价目前多少"),
        AgentInput(task="国际金价目前多少"),
    ).valid
    health_input = AgentInput(task="脂肪肝适合什么运动")
    assert validator.validate(
        web_plan(health_input.task),
        health_input,
        local_evidence=LocalEvidenceDecision(status="insufficient"),
    ).valid
    assert not validator.validate(
        web_plan(health_input.task),
        health_input,
        local_evidence=LocalEvidenceDecision(
            status="sufficient",
            hit_count=1,
            best_score=0.8,
            citations_available=True,
        ),
    ).valid
    dispose()
    tools.close()
    repository.close()


def test_evidence_progress_and_loop_guard_allow_more_than_two_useful_rounds():
    policy = EvidencePolicy()
    evidence_ids: list[str] = []
    for index in range(4):
        progress = policy.assess(
            evidence_ids,
            [
                ToolObservation(
                    call_id=str(index),
                    tool_name="query_metric_history",
                    arguments_digest=f"digest-{index}",
                    status="ok",
                    evidence_ids=[f"evidence-{index}"],
                )
            ],
            evidence_gaps=["more"] if index < 3 else [],
        )
        evidence_ids = progress.evidence_ids
        assert progress.new_evidence_count == 1
        assert LoopGuard.progress_reason(progress) is None
    assert len(evidence_ids) == 4

    duplicate = policy.assess(
        evidence_ids,
        [
            ToolObservation(
                call_id="duplicate",
                tool_name="query_metric_history",
                arguments_digest="duplicate-digest",
                status="ok",
                evidence_ids=["evidence-3"],
            )
        ],
        evidence_gaps=["more"],
    )
    assert LoopGuard.progress_reason(duplicate) == "no_progress"


def test_loop_guard_blocks_duplicate_action_and_expired_budget():
    now = datetime.now(timezone.utc)
    budget = build_execution_budget("user_request", now=now)
    decision = PlannerDecision(action="call_tools", tool_calls=[_call()])
    seen = {ToolExecutor.fingerprint("get_health_snapshot", {})}
    assert LoopGuard().check_plan(decision, seen, budget, now=now).stop_reason == "duplicate_action"
    assert (
        LoopGuard().check_plan(decision, set(), budget, now=budget.deadline_at).stop_reason
        == "budget_exhausted"
    )


def test_proactive_side_effect_is_idempotent_and_obeys_cooldown(tmp_path):
    repository = AgentRepository(tmp_path / "agent.db")
    controller = SideEffectController(repository)
    now = datetime.now(timezone.utc)
    candidate = _candidate(now)
    agent_input = AgentInput(
        mode="reminder_candidate",
        task="eligible posture reminder",
        thread_id="proactive-reminders",
        reminder_candidate=candidate,
    )
    decision = PlannerDecision(
        action="notify_now",
        response=ResponseDraft(summary="Please adjust your posture."),
        effect=EffectProposal(
            effect_type="proactive_notification",
            idempotency_key="effect-policy-notify-1",
            candidate_id=candidate.candidate_id,
            payload={"message": "Please adjust your posture."},
        ),
    )

    first = controller.authorize(decision, agent_input, "trace-1", now=now)
    assert first.allowed
    committed = controller.commit(decision, first, agent_input, "trace-1")
    assert committed.allowed and committed.reason == "committed"
    duplicate = controller.authorize(decision, agent_input, "trace-2", now=now)
    assert not duplicate.allowed
    assert duplicate.reason in {"cooldown_active", "duplicate_effect"}
    repository.close()


def test_langgraph_agent_can_make_more_than_two_useful_tool_rounds(tmp_path):
    repository = AgentRepository(tmp_path / "agent.db")
    planner = SequencePlanner(
        [
            PlannerDecision(
                action="call_tools",
                evidence_gaps=["current_snapshot"],
                tool_calls=[_call("get_health_snapshot")],
            ),
            PlannerDecision(
                action="call_tools",
                evidence_gaps=["daily_context"],
                tool_calls=[_call("query_health_summary", period="day")],
            ),
            PlannerDecision(
                action="call_tools",
                evidence_gaps=["heart_rate_history"],
                tool_calls=[
                    _call(
                        "query_metric_history",
                        metric="heart_rate_bpm",
                        hours=1,
                        limit=30,
                    )
                ],
            ),
            PlannerDecision(
                action="answer",
                response=ResponseDraft(summary="Evidence gathered safely."),
                rationale_summary="Three complementary evidence groups are available.",
                confidence=0.8,
            ),
        ]
    )
    runtime = HealthDeskRuntime(repository, planner=planner)
    result = runtime.run("综合分析当前状态和今天趋势")
    assert result.context.tool_rounds == 3
    assert result.context.model_calls == 4
    assert result.output.summary == "Evidence gathered safely."
    assert result.output.decision == "answer"
    assert result.stop_reason == "planner_final_action"
    assert repository.trace_events(result.output.trace_id)
    runtime.close()
    repository.close()


def test_langgraph_agent_stops_a_repeated_plan_without_fixed_round_limit(tmp_path):
    repository = AgentRepository(tmp_path / "agent.db")
    repeated = PlannerDecision(
        action="call_tools",
        evidence_gaps=["current_snapshot"],
        tool_calls=[_call("get_health_snapshot")],
    )
    planner = SequencePlanner([repeated, repeated])
    runtime = HealthDeskRuntime(repository, planner=planner)
    result = runtime.run("分析当前状态")
    assert result.context.tool_rounds == 1
    assert result.stop_reason == "duplicate_action"
    assert any(
        item["node"] == "agent_plan" and item.get("status") == "duplicate_action"
        for item in result.trace
    )
    runtime.close()
    repository.close()


def test_graph_recursion_guard_is_persisted_after_safe_fallback(tmp_path):
    repository = AgentRepository(tmp_path / "agent.db")
    runtime = HealthDeskRuntime(repository, reasoner=OfflineReasoner())
    runtime.graph = RecursingGraph()
    runtime.checkpointer = object()

    result = runtime.run("检查当前状态")

    assert result.stop_reason == "graph_recursion_limit"
    events = repository.trace_events(result.output.trace_id)
    assert events[-1]["node"] == "graph_guard"
    assert events[-1]["status"] == "graph_recursion_limit"
    assert events[-1]["details"]["recursion_limit"] == runtime.recursion_limit
    runtime.close()
    repository.close()
