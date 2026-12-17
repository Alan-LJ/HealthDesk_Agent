"""Auditable constrained hybrid Agent built with LangGraph.

Deterministic workflow code owns sensing, quality, thresholds, safety, and side
effects.  The optional planner owns evidence selection, context decisions, and
interaction strategy, then a guarded reasoner renders the final response.
"""

from __future__ import annotations

import json
import os
import re
import sqlite3
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, TypedDict
from uuid import uuid4

from .agent_planner import AgentPlanner, OpenAICompatiblePlanner
from .agent_policy import (
    EvidencePolicy,
    LoopGuard,
    PlanValidator,
    SideEffectController,
    build_execution_budget,
)
from .disclaimer_policy import health_disclaimer_notice
from .external_routing import ExternalRoutingPolicy, LocalEvidenceGate
from .intent import (
    analysis_task_type,
    apply_personal_context,
    build_evidence_requirements,
    extract_weather_days,
    extract_weather_location,
    extract_weather_locations,
    history_hours,
    initial_tool_plan,
    parse_intent,
)
from .memory import ConversationMemoryManager, estimate_tokens
from .reasoner import OpenAICompatibleReasoner
from .repository import AgentRepository
from .schemas import (
    AgentInput,
    AgentFinalOutput,
    AgentRunResponse,
    AgentTraceEvent,
    EffectProposal,
    EvidenceProgress,
    EvidenceRequirement,
    EvidenceReport,
    ExecutionBudget,
    ExternalRouteDecision,
    IntentBundle,
    FeatureEnvelope,
    LocalEvidenceDecision,
    PetActionOutput,
    PlannerDecision,
    PlannedToolCall,
    ReminderCandidate,
    ResponseDraft,
    ToolObservation,
)
from .tools import HealthDeskTools, ToolExecutor
from .user_profile import load_active_profile, personalize_text

try:  # The fallback keeps core tests and offline setup usable before installation.
    from langgraph.graph import END, START, StateGraph
    from langgraph.errors import GraphRecursionError
except ImportError:  # pragma: no cover - exercised only in incomplete environments
    END = START = StateGraph = None
    GraphRecursionError = RuntimeError

try:  # SQLite checkpointing is optional only for incomplete/offline installations.
    from langgraph.checkpoint.sqlite import SqliteSaver
except ImportError:  # pragma: no cover
    SqliteSaver = None


class AgentGraphState(TypedDict, total=False):
    agent_input: dict[str, Any]
    task: str
    user_id: str
    thread_id: str
    user_message_id: str
    knowledge_response_mode: str
    trace_id: str
    intent_bundle: dict[str, Any]
    evidence_requirements: list[dict[str, Any]]
    evidence_report: dict[str, Any]
    selected_tools: list[str]
    tool_plan: list[dict[str, Any]]
    called_tool_specs: list[str]
    called_fingerprints: list[str]
    tool_observations: list[dict[str, Any]]
    latest_tool_observations: list[dict[str, Any]]
    tool_round: int
    evidence_sufficient: bool
    evidence_progress: dict[str, Any]
    external_route: dict[str, Any]
    local_evidence_decision: dict[str, Any]
    automatic_web_attempted: bool
    automatic_web_batches: int
    execution_budget: dict[str, Any]
    planner_decision: dict[str, Any]
    planner_mode: str
    planner_runtime: str
    planner_error: str
    stop_reason: str
    effect_result: dict[str, Any]
    conversation_context: dict[str, Any]
    recalled_memories: list[dict[str, Any]]
    context_stats: dict[str, Any]
    compressed: bool
    assistant_message_id: str
    extracted_memory_ids: list[str]
    observations: dict[str, Any]
    analysis: dict[str, Any]
    guarded: dict[str, Any]
    runtime_name: str
    trace: list[dict[str, Any]]
    output: dict[str, Any]


class _SequentialFallback:
    def __init__(self, runtime: "HealthDeskRuntime") -> None:
        self.runtime = runtime

    def invoke(self, state: AgentGraphState) -> AgentGraphState:
        current: AgentGraphState = dict(state)
        for node in (
            self.runtime._load_context_node,
            self.runtime._recall_memory_node,
            self.runtime._parse_intent_node,
            self.runtime._budget_context_node,
            self.runtime._execute_tools_node,
        ):
            current.update(node(current))
        while True:
            current.update(self.runtime._assess_evidence_node(current))
            if self.runtime._evidence_route(current) != "continue":
                break
            current.update(self.runtime._execute_tools_node(current))
        for node in (
            self.runtime._reason_node,
            self.runtime._guardrail_node,
            self.runtime._write_memory_node,
            self.runtime._compact_context_node,
            self.runtime._persist_node,
        ):
            current.update(node(current))
        return current


class HealthDeskRuntime:
    """A constrained Agent graph with deterministic policy and effect boundaries."""

    _UNSAFE_REPLACEMENTS = {
        "确诊": "判断",
        "你患有": "当前数据可能提示",
        "已经患有": "当前数据可能提示",
        "保证治愈": "建议寻求专业评估",
    }
    _RISK_KNOWLEDGE_TERMS = {
        "ppg_high": "办公静息场景心率偏高的非诊断性处理建议",
        "ppg_low": "办公静息场景心率偏低的非诊断性处理建议",
        "heart_rate_attention_high": "心率读数偏高时的安全观察和就医提示",
        "heart_rate_elevated": "办公静息场景心率偏高的非诊断性处理建议",
        "heart_rate_attention_low": "心率读数偏低时的安全观察和就医提示",
        "temperature_low": "办公环境温度偏低舒适度建议",
        "temperature_high": "办公环境温度偏高舒适度建议",
        "humidity_low": "办公环境相对湿度偏低建议",
        "humidity_high": "办公环境相对湿度偏高建议",
        "posture_bad": "办公坐姿调整和短时活动建议",
        "posture_attention": "办公坐姿调整建议",
        "screen_distance_too_close": "办公用眼距离和屏幕工效学调整建议",
    }
    _RISK_KNOWLEDGE_DOMAINS = {
        "ppg_high": "cardiovascular",
        "ppg_low": "cardiovascular",
        "heart_rate_attention_high": "cardiovascular",
        "heart_rate_elevated": "cardiovascular",
        "heart_rate_attention_low": "cardiovascular",
        "temperature_low": "environment",
        "temperature_high": "environment",
        "humidity_low": "environment",
        "humidity_high": "environment",
        "posture_bad": "office_health",
        "posture_attention": "office_health",
        "screen_distance_too_close": "office_health",
    }

    def __init__(
        self,
        repository: AgentRepository,
        tools: HealthDeskTools | None = None,
        reasoner: OpenAICompatibleReasoner | None = None,
        planner: AgentPlanner | None = None,
        checkpoint_path: str | Path | None = None,
    ) -> None:
        self.repository = repository
        self.tools = tools or HealthDeskTools(repository)
        self.reasoner = reasoner or OpenAICompatibleReasoner()
        self.planner = planner or OpenAICompatiblePlanner(self.reasoner)
        self.tool_executor = ToolExecutor(self.tools.registry)
        self.plan_validator = PlanValidator(self.tools.registry)
        self.evidence_policy = EvidencePolicy()
        self.external_routing = ExternalRoutingPolicy()
        self.local_evidence_gate = LocalEvidenceGate()
        self.loop_guard = LoopGuard()
        self.side_effects = SideEffectController(repository)
        self.memory = ConversationMemoryManager(
            repository,
            reasoner=self.reasoner,
            graph_projector=getattr(self.tools, "profile_graph_projector", None),
            graph_query=getattr(self.tools, "profile_graph_query", None),
        )
        self.recursion_limit = max(
            8,
            min(int(os.getenv("HDA_AGENT_RECURSION_LIMIT", "32")), 128),
        )
        self._checkpoint_connection: sqlite3.Connection | None = None
        self.checkpointer: Any | None = None
        self._closed = False
        self._invoke_lock = threading.RLock()
        if StateGraph is not None and SqliteSaver is not None:
            os.environ.setdefault("LANGGRAPH_STRICT_MSGPACK", "true")
            target = Path(checkpoint_path) if checkpoint_path else repository.db_path.with_name(
                f"{repository.db_path.stem}_checkpoints.db"
            )
            target = target.resolve()
            target.parent.mkdir(parents=True, exist_ok=True)
            self._checkpoint_connection = sqlite3.connect(
                target,
                check_same_thread=False,
                timeout=10,
            )
            self.checkpointer = SqliteSaver(self._checkpoint_connection)
            self.checkpointer.setup()
        self.graph = self._build_graph()

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        if self._checkpoint_connection is not None:
            self._checkpoint_connection.close()
            self._checkpoint_connection = None

    def __del__(self) -> None:  # pragma: no cover - best effort for short scripts/tests
        try:
            self.close()
        except Exception:
            pass

    def _build_graph(self) -> Any:
        if StateGraph is None:
            return _SequentialFallback(self)
        builder = StateGraph(AgentGraphState)
        builder.add_node("load_context", self._load_context_node)
        builder.add_node("parse_intent", self._parse_intent_node)
        builder.add_node("recall_memory", self._recall_memory_node)
        builder.add_node("budget_context", self._budget_context_node)
        builder.add_node("agent_plan", self._agent_plan_node)
        builder.add_node("agent_execute_tools", self._agent_execute_tools_node)
        builder.add_node("agent_assess_progress", self._agent_assess_progress_node)
        builder.add_node("authorize_effect", self._authorize_effect_node)
        builder.add_node("execute_tools", self._execute_tools_node)
        builder.add_node("assess_evidence", self._assess_evidence_node)
        builder.add_node("reason", self._reason_node)
        builder.add_node("guardrail", self._guardrail_node)
        builder.add_node("write_memory", self._write_memory_node)
        builder.add_node("compact_context", self._compact_context_node)
        builder.add_node("persist_trace", self._persist_node)
        builder.add_edge(START, "load_context")
        builder.add_edge("load_context", "recall_memory")
        builder.add_edge("recall_memory", "parse_intent")
        builder.add_edge("parse_intent", "budget_context")
        builder.add_edge("budget_context", "agent_plan")
        builder.add_conditional_edges(
            "agent_plan",
            self._agent_plan_route,
            {
                "agent_tools": "agent_execute_tools",
                "offline_tools": "execute_tools",
                "authorize": "authorize_effect",
                "reason": "reason",
            },
        )
        builder.add_edge("agent_execute_tools", "agent_assess_progress")
        builder.add_conditional_edges(
            "agent_assess_progress",
            self._agent_progress_route,
            {"continue": "agent_plan", "reason": "reason"},
        )
        builder.add_edge("authorize_effect", "reason")
        builder.add_edge("execute_tools", "assess_evidence")
        builder.add_conditional_edges(
            "assess_evidence",
            self._evidence_route,
            {"continue": "execute_tools", "reason": "reason"},
        )
        builder.add_edge("reason", "guardrail")
        builder.add_edge("guardrail", "write_memory")
        builder.add_edge("write_memory", "compact_context")
        builder.add_edge("compact_context", "persist_trace")
        builder.add_edge("persist_trace", END)
        return builder.compile(checkpointer=self.checkpointer)

    @staticmethod
    def _trace(node: str, **details: Any) -> dict[str, Any]:
        return {"node": node, "at": datetime.now(timezone.utc).isoformat(), **details}

    @staticmethod
    def _structured_trace_events(
        trace: list[dict[str, Any]],
        *,
        start_sequence: int = 1,
    ) -> list[AgentTraceEvent]:
        events = []
        for sequence, value in enumerate(trace, start=start_sequence):
            details = {
                key: item
                for key, item in value.items()
                if key not in {"node", "at", "status", "elapsed_ms"}
            }
            events.append(
                AgentTraceEvent(
                    sequence=sequence,
                    node=str(value.get("node") or "unknown"),
                    recorded_at=datetime.fromisoformat(
                        str(value.get("at") or datetime.now(timezone.utc).isoformat()).replace(
                            "Z", "+00:00"
                        )
                    ),
                    status=str(value.get("status") or "ok"),
                    elapsed_ms=max(0, int(value.get("elapsed_ms") or 0)),
                    details=details,
                )
            )
        return events

    def _route_tools(self, task: str) -> list[str]:
        intent = parse_intent(task)
        route = self.external_routing.decide(task, intent)
        return [item["name"] for item in self._initial_tool_plan(intent, route)]

    def _initial_tool_plan(
        self,
        intent: IntentBundle,
        external_route: ExternalRouteDecision | None = None,
    ) -> list[dict[str, Any]]:
        route = external_route or self.external_routing.decide(intent.raw_task, intent)
        plan = [] if route.mode in {"weather", "direct_web"} else initial_tool_plan(intent)
        if route.mode == "weather":
            locations = extract_weather_locations(intent.raw_task)
            definitions = self.tools.registry.definitions_for_capability("weather")
            if locations and definitions:
                days = extract_weather_days(intent.raw_task)
                plan.extend(
                    {
                        "name": definitions[0].name,
                        "arguments": {
                            "location": location,
                            "days": days,
                            "units": "metric",
                        },
                    }
                    for location in locations
                )
        elif route.mode == "direct_web":
            definitions = self.tools.registry.definitions_for_capability("web_search")
            if definitions:
                arguments: dict[str, Any] = {
                    "query": intent.raw_task,
                    "max_results": 5,
                    "language": "zh",
                }
                if route.freshness:
                    arguments["freshness"] = route.freshness
                plan.append(
                    {
                        "name": definitions[0].name,
                        "arguments": arguments,
                    }
                )
        return plan

    def _web_fallback_plan(
        self,
        intent: IntentBundle,
        route: ExternalRouteDecision,
    ) -> list[dict[str, Any]]:
        if not route.web_fallback_allowed:
            return []
        definitions = self.tools.registry.definitions_for_capability("web_search")
        if not definitions:
            return []
        arguments: dict[str, Any] = {
            "query": intent.raw_task,
            "max_results": 5,
            "language": "zh",
        }
        if route.freshness:
            arguments["freshness"] = route.freshness
        return [{"name": definitions[0].name, "arguments": arguments}]

    @staticmethod
    def _is_knowledge_question(task: str) -> bool:
        return "knowledge_qa" in parse_intent(task).intents

    def _is_external_request(self, task: str) -> bool:
        intent = parse_intent(task)
        return self.external_routing.decide(task, intent).mode in {
            "weather",
            "direct_web",
        }

    @classmethod
    def _knowledge_domains(cls, task: str, risk_tags: list[str]) -> list[str]:
        domains = {
            cls._RISK_KNOWLEDGE_DOMAINS[tag]
            for tag in risk_tags
            if tag in cls._RISK_KNOWLEDGE_DOMAINS
        }
        lowered = task.lower()
        token_domains = {
            "cardiovascular": ("心率", "hrv", "rmssd", "rr", "heart rate"),
            "environment": ("温度", "湿度", "环境", "temperature", "humidity"),
            "office_health": (
                "坐姿",
                "久坐",
                "活动",
                "离屏",
                "视距",
                "屏幕距离",
                "posture",
                "sedentary",
                "screen distance",
            ),
            "wellbeing": ("情绪", "心理", "压力", "mental", "stress"),
            "device_protocols": ("polar", "verity", "ble", "gatt", "ppi"),
        }
        for domain, tokens in token_domains.items():
            if any(token in lowered for token in tokens):
                domains.add(domain)
        return sorted(domains)

    def _load_context_node(self, state: AgentGraphState) -> AgentGraphState:
        external_request = self._is_external_request(state["task"])
        context = (
            {
                "recent_messages": [],
                "thread_summary": {},
                "recent_message_tokens": 0,
                "recent_message_pages_loaded": 0,
                "recent_message_rows_loaded": 0,
                "recent_message_scan_limit_reached": False,
                "summary_tokens": 0,
            }
            if external_request
            else self.memory.recent_context(state["user_id"], state["thread_id"])
        )
        return {
            "conversation_context": context,
            "trace": [
                self._trace(
                    "load_context",
                    status="skipped_external_request" if external_request else "ok",
                    user_id=state["user_id"],
                    thread_id=state["thread_id"],
                    recent_messages=len(context.get("recent_messages", [])),
                    message_pages_loaded=context.get("recent_message_pages_loaded", 0),
                    message_rows_loaded=context.get("recent_message_rows_loaded", 0),
                    message_scan_limit_reached=context.get(
                        "recent_message_scan_limit_reached", False
                    ),
                    summary_loaded=bool(context.get("thread_summary")),
                ),
            ],
        }

    def _parse_intent_node(self, state: AgentGraphState) -> AgentGraphState:
        intent = apply_personal_context(
            parse_intent(state["task"]),
            list(state.get("recalled_memories", [])),
        )
        external_route = self.external_routing.decide(state["task"], intent)
        local_evidence = LocalEvidenceDecision()
        requirements = build_evidence_requirements(intent)
        plan = self._initial_tool_plan(intent, external_route)
        selected = [str(item["name"]) for item in plan]
        return {
            "intent_bundle": intent.model_dump(mode="json"),
            "external_route": external_route.model_dump(mode="json"),
            "local_evidence_decision": local_evidence.model_dump(mode="json"),
            "evidence_requirements": [
                requirement.model_dump(mode="json") for requirement in requirements
            ],
            "selected_tools": selected,
            "tool_plan": plan,
            "trace": [
                *state.get("trace", []),
                self._trace(
                    "parse_intent",
                    intents=intent.intents,
                    metrics=intent.metrics,
                    time_ranges=[item.model_dump(mode="json") for item in intent.time_ranges],
                    side_effect=intent.side_effect,
                    confidence=intent.confidence,
                ),
                self._trace(
                    "external_route",
                    status=external_route.mode,
                    reason_code=external_route.reason_code,
                    matched_cues=external_route.matched_cues,
                    freshness=external_route.freshness,
                    web_fallback_allowed=external_route.web_fallback_allowed,
                ),
                self._trace("route_tools", tools=selected),
            ],
        }

    def _recall_memory_node(self, state: AgentGraphState) -> AgentGraphState:
        external_request = self._is_external_request(state["task"])
        memories = (
            []
            if external_request
            else self.memory.search_memories(state["user_id"], state["task"], limit=5)
        )
        return {
            "recalled_memories": memories,
            "trace": [
                *state.get("trace", []),
                self._trace(
                    "recall_memory",
                    status="skipped_external_request" if external_request else "ok",
                    count=len(memories),
                    memory_ids=[item["memory_id"] for item in memories],
                    graph_path_ids=[
                        item["graph_path_id"]
                        for item in memories
                        if item.get("graph_path_id")
                    ],
                    graph_node_ids=list(
                        dict.fromkeys(
                            node_id
                            for item in memories
                            for node_id in item.get("graph_node_ids", [])
                        )
                    )[:40],
                    graph_edge_ids=list(
                        dict.fromkeys(
                            edge_id
                            for item in memories
                            for edge_id in item.get("graph_edge_ids", [])
                        )
                    )[:60],
                ),
            ],
        }

    def _budget_context_node(self, state: AgentGraphState) -> AgentGraphState:
        stats = self.memory.context_stats(
            state.get("conversation_context", {}),
            state.get("recalled_memories", []),
            state["task"],
        )
        stats["recalled_memory_count"] = len(state.get("recalled_memories", []))
        return {
            "context_stats": stats,
            "trace": [*state.get("trace", []), self._trace("budget_context", **stats)],
        }

    def _agent_plan_node(self, state: AgentGraphState) -> AgentGraphState:
        trace = list(state.get("trace", []))
        intent = IntentBundle.model_validate(state["intent_bundle"])
        external_route = ExternalRouteDecision.model_validate(
            state.get("external_route") or {}
        )
        local_evidence = LocalEvidenceDecision.model_validate(
            state.get("local_evidence_decision") or {}
        )
        agent_input = AgentInput.model_validate(state["agent_input"])
        budget = ExecutionBudget.model_validate(state["execution_budget"])
        if "desktop_activity" in intent.intents and agent_input.mode == "user_request":
            plan = initial_tool_plan(intent)
            return {"planner_mode": "offline", "planner_runtime": "desktop_local",
                    "tool_plan": plan, "selected_tools": [item["name"] for item in plan],
                    "trace": [*trace, self._trace("agent_plan", status="desktop_local")]}
        if "personal_context" in intent.intents and not intent.requires_knowledge:
            return {
                "planner_mode": "stopped",
                "planner_runtime": "personal_context_recall",
                "selected_tools": [],
                "trace": [
                    *trace,
                    self._trace(
                        "agent_plan",
                        status="personal_context_recall",
                        recalled_memory_count=len(state.get("recalled_memories", [])),
                    ),
                ],
            }
        budget_reason = self.loop_guard.budget_reason(budget)
        if budget_reason:
            return {
                "planner_mode": "stopped",
                "stop_reason": budget_reason,
                "trace": [*trace, self._trace("agent_plan", status=budget_reason)],
            }
        if (
            agent_input.mode == "user_request"
            and agent_input.knowledge_response_mode == "raw_chunks"
        ):
            plan = self._initial_tool_plan(intent, external_route)
            return {
                "planner_mode": "offline",
                "planner_runtime": "raw_chunks_workflow",
                "tool_plan": plan,
                "selected_tools": [str(item["name"]) for item in plan],
                "trace": [
                    *trace,
                    self._trace(
                        "agent_plan",
                        status="offline_fallback",
                        reason="raw_chunks_mode",
                    ),
                ],
            }
        if (
            self.planner.available
            and agent_input.mode == "user_request"
            and external_route.mode in {"weather", "direct_web"}
            and not state.get("tool_observations")
        ):
            plan = self._initial_tool_plan(intent, external_route)
            definitions = [
                self.tools.registry.definition(str(item["name"])) for item in plan
            ]
            if plan and all(
                definition is not None and definition.origin == "mcp"
                for definition in definitions
            ):
                decision = PlannerDecision(
                    action="call_tools",
                    tool_calls=[
                        PlannedToolCall(
                            name=str(item["name"]),
                            arguments=dict(item.get("arguments") or {}),
                            purpose="获取当前消息明确请求的实时公开信息",
                        )
                        for item in plan
                    ],
                    rationale_summary="明确外部信息意图使用确定性快速路由。",
                    confidence=1.0,
                )
                validation = self.plan_validator.validate(
                    decision,
                    agent_input,
                    intent=intent,
                    external_route=external_route,
                    local_evidence=local_evidence,
                )
                if validation.valid:
                    budget.supersteps += 1
                    return {
                        "planner_mode": "online",
                        "planner_runtime": "deterministic_external_route",
                        "planner_decision": decision.model_dump(mode="json"),
                        "selected_tools": [call.name for call in decision.tool_calls],
                        "execution_budget": budget.model_dump(mode="json"),
                        "trace": [
                            *trace,
                            self._trace(
                                "agent_plan",
                                status="deterministic_external_route",
                                action="call_tools",
                                planned_tools=[call.name for call in decision.tool_calls],
                                elapsed_ms=0,
                                input_tokens=0,
                                output_tokens=0,
                            ),
                        ],
                    }
            if not plan:
                return {
                    "planner_mode": "stopped",
                    "planner_runtime": "deterministic_external_route",
                    "stop_reason": "external_tool_unavailable",
                    "trace": [
                        *trace,
                        self._trace(
                            "agent_plan",
                            status="external_tool_unavailable",
                            route=external_route.mode,
                        ),
                    ],
                }
        if (
            self.planner.available
            and agent_input.mode == "user_request"
            and external_route.mode == "local_then_web"
            and not state.get("tool_observations")
        ):
            decision = PlannerDecision(
                action="call_tools",
                evidence_gaps=["local_health_knowledge"],
                tool_calls=[
                    PlannedToolCall(
                        name="search_health_knowledge",
                        arguments={"query": state["task"], "top_k": 5},
                        purpose="先检索本地健康知识并评估证据质量",
                    )
                ],
                rationale_summary="健康知识请求先使用本地知识库。",
                confidence=1.0,
            )
            validation = self.plan_validator.validate(
                decision,
                agent_input,
                intent=intent,
                external_route=external_route,
                local_evidence=local_evidence,
            )
            if validation.valid:
                budget.supersteps += 1
                return {
                    "planner_mode": "online",
                    "planner_runtime": "deterministic_local_knowledge_route",
                    "planner_decision": decision.model_dump(mode="json"),
                    "selected_tools": ["search_health_knowledge"],
                    "execution_budget": budget.model_dump(mode="json"),
                    "trace": [
                        *trace,
                        self._trace(
                            "agent_plan",
                            status="deterministic_local_knowledge_route",
                            action="call_tools",
                            planned_tools=["search_health_knowledge"],
                        ),
                    ],
                }
        if (
            external_route.mode == "local_then_web"
            and local_evidence.status == "insufficient"
            and not state.get("automatic_web_attempted", False)
            and int(state.get("automatic_web_batches", 0)) < 1
        ):
            fallback_plan = self._web_fallback_plan(intent, external_route)
            if fallback_plan:
                decision = PlannerDecision(
                    action="call_tools",
                    tool_calls=[
                        PlannedToolCall(
                            name=str(item["name"]),
                            arguments=dict(item.get("arguments") or {}),
                            purpose="本地健康知识证据不足，补充公开网页证据",
                        )
                        for item in fallback_plan
                    ],
                    rationale_summary="本地证据门判定不足，执行一次自动联网补充。",
                    confidence=1.0,
                )
                validation = self.plan_validator.validate(
                    decision,
                    agent_input,
                    intent=intent,
                    external_route=external_route,
                    local_evidence=local_evidence,
                )
                if validation.valid:
                    budget.supersteps += 1
                    return {
                        "planner_mode": "online",
                        "planner_runtime": "deterministic_web_fallback",
                        "planner_decision": decision.model_dump(mode="json"),
                        "selected_tools": list(
                            dict.fromkeys(
                                [
                                    *state.get("selected_tools", []),
                                    *(call.name for call in decision.tool_calls),
                                ]
                            )
                        ),
                        "execution_budget": budget.model_dump(mode="json"),
                        "trace": [
                            *trace,
                            self._trace(
                                "automatic_web_fallback",
                                status="authorized",
                                reason_code=local_evidence.reason_code,
                                local_evidence_status=local_evidence.status,
                                batch=1,
                            ),
                        ],
                    }
        if not self.planner.available:
            if agent_input.mode == "reminder_candidate":
                decision = self._offline_reminder_decision(state, agent_input)
                return {
                    "planner_mode": "offline_reminder",
                    "planner_runtime": "workflow_fallback:reminder",
                    "planner_decision": decision.model_dump(mode="json"),
                    "execution_budget": budget.model_dump(mode="json"),
                    "trace": [
                        *trace,
                        self._trace(
                            "agent_plan",
                            status="offline_reminder_fallback",
                            action=decision.action,
                        ),
                    ],
                }
            plan = self._initial_tool_plan(intent, external_route)
            return {
                "planner_mode": "offline",
                "planner_runtime": "model_unavailable",
                "tool_plan": plan,
                "selected_tools": [str(item["name"]) for item in plan],
                "trace": [
                    *trace,
                    self._trace(
                        "agent_plan",
                        status="offline_fallback",
                        reason="model_unavailable",
                    ),
                ],
            }
        invocation = self.planner.plan(
            agent_input,
            intent=intent,
            conversation_context=state.get("conversation_context", {}),
            recalled_memories=state.get("recalled_memories", []),
            evidence=EvidenceProgress.model_validate(state.get("evidence_progress") or {}),
            observations=[
                ToolObservation.model_validate(item)
                for item in state.get("tool_observations", [])
            ],
            tool_catalog=self.tools.planner_definitions(),
            budget=budget,
            external_route=external_route,
            local_evidence=local_evidence,
        )
        budget.model_calls += 1
        budget.supersteps += 1
        budget.total_input_tokens += invocation.input_tokens
        budget.total_output_tokens += invocation.output_tokens
        if not invocation.ok or invocation.decision is None:
            has_external_evidence = bool(
                any(
                    ToolObservation.model_validate(item).origin == "mcp"
                    and ToolObservation.model_validate(item).status == "ok"
                    for item in state.get("tool_observations", [])
                )
            )
            if has_external_evidence:
                return {
                    "planner_mode": "stopped",
                    "planner_runtime": invocation.runtime,
                    "planner_error": invocation.error_type or "planner_failed",
                    "stop_reason": "external_synthesis_failed",
                    "execution_budget": budget.model_dump(mode="json"),
                    "trace": [
                        *trace,
                        self._trace(
                            "agent_plan",
                            status="external_synthesis_fallback",
                            reason=invocation.error_type or "planner_failed",
                            elapsed_ms=invocation.elapsed_ms,
                            input_tokens=invocation.input_tokens,
                            output_tokens=invocation.output_tokens,
                        ),
                    ],
                }
            plan = self._initial_tool_plan(intent, external_route)
            return {
                "planner_mode": "offline",
                "planner_runtime": invocation.runtime,
                "planner_error": invocation.error_type or "planner_failed",
                "tool_plan": plan,
                "selected_tools": [str(item["name"]) for item in plan],
                "execution_budget": budget.model_dump(mode="json"),
                "trace": [
                    *trace,
                    self._trace(
                        "agent_plan",
                        status="offline_fallback",
                        reason=invocation.error_type or "planner_failed",
                        elapsed_ms=invocation.elapsed_ms,
                        input_tokens=invocation.input_tokens,
                        output_tokens=invocation.output_tokens,
                    ),
                ],
            }
        validation = self.plan_validator.validate(
            invocation.decision,
            agent_input,
            intent=intent,
            external_route=external_route,
            local_evidence=local_evidence,
        )
        web_calls = [
            call
            for call in invocation.decision.tool_calls
            if (
                (definition := self.tools.registry.definition(call.name)) is not None
                and definition.origin == "mcp"
                and definition.capability == "web_search"
            )
        ]
        if web_calls and (
            state.get("automatic_web_attempted", False)
            or int(state.get("automatic_web_batches", 0)) >= 1
        ):
            validation.errors.append("external_web_batch_limit")
            validation.valid = False
        guard = self.loop_guard.check_plan(
            invocation.decision,
            set(state.get("called_fingerprints", [])),
            budget,
        )
        if not validation.valid or guard.should_stop:
            stop_reason = guard.stop_reason or "invalid_plan"
            return {
                "planner_mode": "stopped",
                "planner_runtime": invocation.runtime,
                "planner_error": ",".join(validation.errors),
                "stop_reason": stop_reason,
                "execution_budget": budget.model_dump(mode="json"),
                "trace": [
                    *trace,
                    self._trace(
                        "agent_plan",
                        status=stop_reason,
                        validation_errors=validation.errors,
                        duplicate_fingerprints=guard.duplicate_fingerprints,
                        elapsed_ms=invocation.elapsed_ms,
                    ),
                ],
            }
        return {
            "planner_mode": "online",
            "planner_runtime": invocation.runtime,
            "planner_decision": invocation.decision.model_dump(mode="json"),
            "execution_budget": budget.model_dump(mode="json"),
            "trace": [
                *trace,
                self._trace(
                    "agent_plan",
                    status="ok",
                    action=invocation.decision.action,
                    evidence_gaps=invocation.decision.evidence_gaps,
                    planned_tools=[item.name for item in invocation.decision.tool_calls],
                    elapsed_ms=invocation.elapsed_ms,
                    input_tokens=invocation.input_tokens,
                    output_tokens=invocation.output_tokens,
                ),
            ],
        }

    def _offline_reminder_decision(
        self,
        state: AgentGraphState,
        agent_input: AgentInput,
    ) -> PlannerDecision:
        candidate = agent_input.reminder_candidate
        if candidate is None:
            return PlannerDecision(action="suppress", rationale_summary="candidate_missing")
        knowledge = state.get("observations", {}).get("search_health_knowledge")
        if candidate.knowledge_query and knowledge is None:
            return PlannerDecision(
                action="call_tools",
                evidence_gaps=["grounded_reminder_copy"],
                tool_calls=[
                    PlannedToolCall(
                        name="search_health_knowledge",
                        arguments={
                            "query": candidate.knowledge_query,
                            "top_k": 5,
                            "domains": candidate.knowledge_domains,
                        },
                        purpose="ground the deterministic reminder in local health evidence",
                    )
                ],
                rationale_summary="Use local evidence before the fallback reminder.",
            )
        policy = self.repository.get_reminder_policy()
        if policy.mute_proactive or datetime.now(timezone.utc) >= candidate.expires_at:
            return PlannerDecision(
                action="suppress",
                rationale_summary=(
                    "proactive_reminders_muted"
                    if policy.mute_proactive
                    else "candidate_expired"
                ),
            )
        messages = {
            "continuous_work": "已经连续工作一段时间了，起来活动一下肩颈再继续吧。",
            "posture_low_sustained": "坐姿评分持续偏低，先活动一下，再舒服地坐好吧。",
            "screen_distance_too_close_sustained": "离屏距离持续偏近，稍微坐远一些，让眼睛休息一下吧。",
            "heart_rate_attention": "当前心率读数需要留意，先暂停并安静休息后再观察。",
            "environment_attention": "当前环境温湿度不太舒适，可以通风或适当调整一下。",
            "wellness_break_priority": "综合状态提示休息优先级较高，五分钟内活动一下吧。",
        }
        sources = [
            str(hit.get("citation"))
            for hit in list((knowledge or {}).get("hits") or [])[:5]
            if hit.get("citation")
        ]
        message = messages.get(candidate.kind, "当前状态适合短暂休息一下。")
        return PlannerDecision(
            action="notify_now",
            response=ResponseDraft(
                summary=message,
                recommendations=[],
                sources=sources,
                pet_action=PetActionOutput(
                    emotion="encouraging",
                    animation="stretch",
                    message=message,
                    priority=candidate.priority,
                    reason=candidate.reason,
                ),
            ),
            effect=EffectProposal(
                effect_type="proactive_notification",
                idempotency_key=f"reminder:{candidate.candidate_id}",
                candidate_id=candidate.candidate_id,
                payload={"message": message, "kind": candidate.kind},
            ),
            rationale_summary="Deterministic eligible reminder fallback.",
            confidence=1.0,
        )

    @staticmethod
    def _agent_plan_route(state: AgentGraphState) -> str:
        mode = state.get("planner_mode")
        if mode == "offline":
            return "offline_tools"
        if mode == "stopped":
            return "reason"
        decision = PlannerDecision.model_validate(state["planner_decision"])
        if decision.action == "call_tools":
            return "agent_tools"
        return "authorize"

    def _agent_execute_tools_node(self, state: AgentGraphState) -> AgentGraphState:
        decision = PlannerDecision.model_validate(state["planner_decision"])
        results = self.tool_executor.execute(
            decision.tool_calls,
            agent_input=AgentInput.model_validate(state["agent_input"]),
            intent=IntentBundle.model_validate(state["intent_bundle"]),
            privacy_guard=self.plan_validator.privacy_guard,
        )
        observations = dict(state.get("observations", {}))
        selected = list(state.get("selected_tools", []))
        fingerprints = list(state.get("called_fingerprints", []))
        trace = list(state.get("trace", []))
        round_number = int(state.get("tool_round", 0)) + 1
        for call, result in zip(decision.tool_calls, results, strict=True):
            fingerprint = ToolExecutor.fingerprint(call.name, call.arguments)
            fingerprints.append(fingerprint)
            if call.name not in selected:
                selected.append(call.name)
            if result.status == "ok":
                if call.name == "query_metric_history":
                    history = dict(observations.get(call.name) or {})
                    history[str(call.arguments.get("metric") or "unknown")] = result.result
                    observations[call.name] = history
                else:
                    observations[call.name] = result.result
            else:
                observations[call.name] = {
                    "error": result.error_type or result.status,
                    "limitations": result.limitations,
                }
            retrieval_trace = self._retrieval_trace_details(
                result.result if result.status == "ok" else None
            ) if call.name in {
                "search_health_knowledge",
                "search_visual_knowledge",
            } else {}
            trace.append(
                self._trace(
                    "agent_tool",
                    tool=call.name,
                    call_id=call.call_id,
                    round=round_number,
                    status=result.status,
                    elapsed_ms=result.elapsed_ms,
                    evidence_ids=result.evidence_ids,
                    error_type=result.error_type,
                    origin=result.origin,
                    server_id=result.server_id,
                    remote_tool_name=result.remote_tool_name,
                    audit_tags=result.audit_tags,
                    **retrieval_trace,
                )
            )
        budget = ExecutionBudget.model_validate(state["execution_budget"])
        budget.tool_calls += len(results)
        budget.supersteps += 1
        web_batch = any(
            (
                (definition := self.tools.registry.definition(call.name)) is not None
                and definition.origin == "mcp"
                and definition.capability == "web_search"
            )
            for call in decision.tool_calls
        )
        all_observations = [*state.get("tool_observations", [])]
        all_observations.extend(item.model_dump(mode="json") for item in results)
        return {
            "observations": observations,
            "selected_tools": selected,
            "called_fingerprints": fingerprints,
            "tool_observations": all_observations,
            "latest_tool_observations": [item.model_dump(mode="json") for item in results],
            "tool_round": round_number,
            "automatic_web_attempted": bool(
                state.get("automatic_web_attempted", False) or web_batch
            ),
            "automatic_web_batches": int(state.get("automatic_web_batches", 0))
            + (1 if web_batch else 0),
            "execution_budget": budget.model_dump(mode="json"),
            "trace": trace,
        }

    def _agent_assess_progress_node(self, state: AgentGraphState) -> AgentGraphState:
        decision = PlannerDecision.model_validate(state["planner_decision"])
        external_route = ExternalRouteDecision.model_validate(
            state.get("external_route") or {}
        )
        local_evidence = LocalEvidenceDecision.model_validate(
            state.get("local_evidence_decision") or {}
        )
        latest = [
            ToolObservation.model_validate(item)
            for item in state.get("latest_tool_observations", [])
        ]
        if (
            external_route.mode == "local_then_web"
            and any(item.tool_name == "search_health_knowledge" for item in latest)
        ):
            knowledge_result = state.get("observations", {}).get(
                "search_health_knowledge"
            )
            local_evidence = self.local_evidence_gate.assess(
                knowledge_result if isinstance(knowledge_result, dict) else None
            )
        previous = EvidenceProgress.model_validate(state.get("evidence_progress") or {})
        progress = self.evidence_policy.assess(
            previous.evidence_ids,
            latest,
            evidence_gaps=decision.evidence_gaps,
        )
        stop_reason = self.loop_guard.progress_reason(progress)
        fallback_can_continue = bool(
            external_route.mode == "local_then_web"
            and local_evidence.status in {"review", "insufficient"}
            and external_route.web_fallback_allowed
            and not state.get("automatic_web_attempted", False)
            and int(state.get("automatic_web_batches", 0)) < 1
            and self.tools.registry.definitions_for_capability("web_search")
        )
        if fallback_can_continue:
            stop_reason = None
            if progress.status == "blocked":
                progress = progress.model_copy(
                    update={"status": "need_more", "stop_reason": None}
                )
        report = EvidenceReport(
            status=progress.status,
            satisfied=progress.satisfied,
            missing=progress.missing,
            limitations=progress.limitations,
            assessed_round=int(state.get("tool_round", 0)),
            evidence_ids=progress.evidence_ids,
            new_evidence_count=progress.new_evidence_count,
            stop_reason=stop_reason,
        )
        return {
            "evidence_progress": progress.model_dump(mode="json"),
            "evidence_report": report.model_dump(mode="json"),
            "local_evidence_decision": local_evidence.model_dump(mode="json"),
            "evidence_sufficient": progress.status in {"sufficient", "limited"},
            "stop_reason": stop_reason or state.get("stop_reason", ""),
            "trace": [
                *state.get("trace", []),
                self._trace(
                    "agent_assess_progress",
                    status=progress.status,
                    new_evidence_count=progress.new_evidence_count,
                    evidence_count=len(progress.evidence_ids),
                    stop_reason=stop_reason,
                ),
                self._trace(
                    "local_evidence_gate",
                    status=local_evidence.status,
                    reason_code=local_evidence.reason_code,
                    hit_count=local_evidence.hit_count,
                    best_score=local_evidence.best_score,
                    citations_available=local_evidence.citations_available,
                )
                if external_route.mode == "local_then_web"
                else self._trace("local_evidence_gate", status="not_applicable"),
            ],
        }

    @staticmethod
    def _agent_progress_route(state: AgentGraphState) -> str:
        return "reason" if state.get("stop_reason") else "continue"

    def _authorize_effect_node(self, state: AgentGraphState) -> AgentGraphState:
        decision = PlannerDecision.model_validate(state["planner_decision"])
        agent_input = AgentInput.model_validate(state["agent_input"])
        authorization = self.side_effects.authorize(
            decision,
            agent_input,
            state["trace_id"],
        )
        if authorization.allowed:
            authorization = self.side_effects.commit(
                decision,
                authorization,
                agent_input,
                state["trace_id"],
            )
        observations = dict(state.get("observations", {}))
        effect = decision.effect
        if (
            authorization.allowed
            and effect is not None
            and effect.effect_type == "reminder_policy_update"
        ):
            observations["set_reminder_policy"] = authorization.result.get(
                "reminder_policy", {}
            )
        return {
            "observations": observations,
            "effect_result": {
                "allowed": authorization.allowed,
                "reason": authorization.reason,
                "idempotency_key": authorization.idempotency_key,
                **authorization.result,
            },
            "stop_reason": (
                state.get("stop_reason", "")
                if authorization.allowed
                else authorization.reason
            ),
            "trace": [
                *state.get("trace", []),
                self._trace(
                    "authorize_effect",
                    status="ok" if authorization.allowed else "blocked",
                    action=decision.action,
                    reason=authorization.reason,
                    idempotency_key=authorization.idempotency_key,
                ),
            ],
        }

    @staticmethod
    def _tool_spec_key(name: str, arguments: dict[str, Any]) -> str:
        return json.dumps(
            {"name": name, "arguments": arguments},
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        )

    @staticmethod
    def _is_context_dependent(task: str) -> bool:
        return parse_intent(task).context_dependent

    def _contextual_task(self, state: AgentGraphState) -> str:
        task = state["task"]
        if not self._is_context_dependent(task):
            return task
        context = state.get("conversation_context", {})
        parts: list[str] = []
        summary = context.get("thread_summary") or {}
        if summary:
            parts.append(json.dumps(summary, ensure_ascii=False))
        for message in list(context.get("recent_messages") or [])[-5:]:
            if message.get("message_id") == state.get("user_message_id"):
                continue
            parts.append(f"{message.get('role')}: {message.get('content')}")
        for memory in state.get("recalled_memories", [])[:3]:
            parts.append(f"memory: {memory.get('content')}")
        if not parts:
            return task
        return f"{task}\n相关历史上下文：" + "\n".join(parts)[-2400:]

    def _execute_external_tool(
        self,
        name: str,
        arguments: dict[str, Any],
        state: AgentGraphState,
    ) -> ToolObservation:
        return self.tool_executor.execute(
            [
                PlannedToolCall(
                    name=name,
                    arguments=arguments,
                    purpose="retrieve public information requested in the current message",
                )
            ],
            agent_input=AgentInput.model_validate(state["agent_input"]),
            intent=IntentBundle.model_validate(state["intent_bundle"]),
            privacy_guard=self.plan_validator.privacy_guard,
        )[0]

    def _call_tool(
        self,
        name: str,
        arguments: dict[str, Any],
        state: AgentGraphState,
        observations: dict[str, Any],
    ) -> Any:
        definition = self.tools.registry.definition(name)
        if definition is not None and definition.privacy == "external_public":
            observation = self._execute_external_tool(name, arguments, state)
            if observation.status != "ok":
                raise RuntimeError(observation.error_type or observation.status)
            return observation.result
        if name == "analyze_current_health":
            return self.tools.call(
                name,
                task=state["task"],
                snapshot=observations.get("get_health_snapshot"),
                sensor_health=observations.get("get_sensor_health"),
                intent_bundle=state.get("intent_bundle"),
            )
        if name == "search_health_knowledge":
            analysis = observations.get("analyze_current_health", {})
            risk_tags = list(analysis.get("risk_tags", []))
            risk_terms = [
                self._RISK_KNOWLEDGE_TERMS[tag]
                for tag in risk_tags
                if tag in self._RISK_KNOWLEDGE_TERMS
            ]
            query = str(arguments.get("query") or "").strip()
            if not query:
                query = " ".join([state["task"], *risk_terms]).strip()
            intent = IntentBundle.model_validate(
                state.get("intent_bundle") or parse_intent(state["task"])
            )
            if risk_terms or intent.requires_knowledge or "检索主题：" in state["task"]:
                return self.tools.call(
                    name,
                    query=query,
                    top_k=int(arguments.get("top_k", 5)),
                    domains=list(
                        arguments.get("domains")
                        or self._knowledge_domains(self._contextual_task(state), risk_tags)
                    ),
                )
            return {"query": query, "retrieval_mode": "skipped", "hits": []}
        if name == "search_visual_knowledge":
            return self.tools.call(
                name,
                query=str(arguments.get("query") or state["task"]).strip(),
                top_k=int(arguments.get("top_k", 5)),
                domains=list(
                    arguments.get("domains")
                    or self._knowledge_domains(self._contextual_task(state), [])
                ),
                minimum_score=float(arguments.get("minimum_score", 0.2)),
            )
        if name in {"describe_document_image", "answer_chart_question"}:
            remote_enabled = os.getenv(
                "HDA_VISUAL_REMOTE_ENABLED", "0"
            ).strip().lower() in {"1", "true", "yes", "on"}
            return self.tools.call(
                name,
                asset_ids=list(arguments.get("asset_ids") or [])[:3],
                question=str(arguments.get("question") or state["task"]),
                allow_remote_processing=remote_enabled,
            )
        if name == "calibrate_chart_coordinates":
            return self.tools.call(
                name,
                asset_id=str(arguments.get("asset_id") or ""),
                question=str(arguments.get("question") or state["task"]),
                target_x_values=[
                    float(value) for value in list(arguments.get("target_x_values") or [])[:40]
                ],
                max_points=int(arguments.get("max_points", 80)),
            )
        return self.tools.call(name, **arguments)

    def _execute_tools_node(self, state: AgentGraphState) -> AgentGraphState:
        observations: dict[str, Any] = dict(state.get("observations", {}))
        trace = list(state.get("trace", []))
        called = list(state.get("called_tool_specs", []))
        selected = list(state.get("selected_tools", []))
        external_observations: list[ToolObservation] = []
        round_number = int(state.get("tool_round", 0)) + 1
        for spec in state.get("tool_plan", []):
            name = str(spec["name"])
            arguments = dict(spec.get("arguments") or {})
            definition = self.tools.registry.definition(name)
            spec_key = self._tool_spec_key(name, arguments)
            if spec_key in called:
                trace.append(self._trace("tool", tool=name, round=round_number, status="skipped_duplicate"))
                continue
            external_observation: ToolObservation | None = None
            try:
                if definition is not None and definition.privacy == "external_public":
                    external_observation = self._execute_external_tool(
                        name, arguments, state
                    )
                    external_observations.append(external_observation)
                    if external_observation.status != "ok":
                        raise RuntimeError(
                            external_observation.error_type
                            or external_observation.status
                        )
                    result = external_observation.result
                else:
                    result = self._call_tool(name, arguments, state, observations)
                if name == "query_metric_history":
                    metric = str(arguments.get("metric") or "unknown")
                    history = dict(observations.get(name) or {})
                    history[metric] = result
                    observations[name] = history
                else:
                    observations[name] = result
                status = "ok"
            except Exception as exc:  # keep the loop bounded and auditable
                observations[name] = {"error": str(exc)}
                if definition is None or definition.origin != "mcp":
                    observations[name]["arguments"] = arguments
                status = (
                    external_observation.status
                    if external_observation is not None
                    else "error"
                )
            called.append(spec_key)
            if name not in selected:
                selected.append(name)
            visual_trace: dict[str, Any] = {}
            if name in {
                "describe_document_image",
                "answer_chart_question",
                "calibrate_chart_coordinates",
            }:
                visual_result = observations.get(name) or {}
                visual_trace = {
                    "remote_processing_authorized": (
                        False
                        if name == "calibrate_chart_coordinates"
                        else os.getenv("HDA_VISUAL_REMOTE_ENABLED", "0").strip().lower()
                        in {"1", "true", "yes", "on"}
                    ),
                    "visual_processing_status": (
                        visual_result.get("status")
                        if isinstance(visual_result, dict)
                        else "invalid_result"
                    ),
                    "visual_model": (
                        visual_result.get("model") or visual_result.get("method")
                        if isinstance(visual_result, dict)
                        else None
                    ),
                    "numeric_values_available": (
                        bool(visual_result.get("numeric_values_available"))
                        if isinstance(visual_result, dict)
                        else False
                    ),
                }
            retrieval_trace = (
                self._retrieval_trace_details(observations.get(name))
                if name in {
                    "search_health_knowledge",
                    "search_visual_knowledge",
                }
                else {}
            )
            external_trace = (
                {
                    "origin": "mcp",
                    "server_id": definition.metadata.get("server_id"),
                    "remote_tool_name": definition.metadata.get("remote_name"),
                    "elapsed_ms": (
                        external_observation.elapsed_ms
                        if external_observation is not None
                        else 0
                    ),
                    "evidence_ids": (
                        external_observation.evidence_ids
                        if external_observation is not None
                        else []
                    ),
                    "error_type": (
                        external_observation.error_type
                        if external_observation is not None
                        else None
                    ),
                    "audit_tags": (
                        external_observation.audit_tags
                        if external_observation is not None
                        else []
                    ),
                }
                if definition is not None and definition.origin == "mcp"
                else {}
            )
            trace_arguments = (
                {key: value for key, value in arguments.items() if key != "query"}
                if name in {
                    "search_health_knowledge",
                    "search_visual_knowledge",
                } or external_trace
                else arguments
            )
            trace.append(
                self._trace(
                    "tool",
                    tool=name,
                    arguments=trace_arguments,
                    round=round_number,
                    status=status,
                    **visual_trace,
                    **retrieval_trace,
                    **external_trace,
                )
            )
        all_tool_observations = list(state.get("tool_observations", []))
        all_tool_observations.extend(
            item.model_dump(mode="json") for item in external_observations
        )
        web_batch = any(
            (
                (definition := self.tools.registry.definition(item.tool_name))
                is not None
                and definition.capability == "web_search"
            )
            for item in external_observations
        )
        return {
            "observations": observations,
            "selected_tools": selected,
            "called_tool_specs": called,
            "tool_round": round_number,
            "tool_plan": [],
            "tool_observations": all_tool_observations,
            "automatic_web_attempted": bool(
                state.get("automatic_web_attempted", False) or web_batch
            ),
            "automatic_web_batches": int(state.get("automatic_web_batches", 0))
            + (1 if web_batch else 0),
            "latest_tool_observations": [
                item.model_dump(mode="json") for item in external_observations
            ],
            "trace": trace,
        }

    @staticmethod
    def _retrieval_trace_details(value: Any) -> dict[str, Any]:
        if not isinstance(value, dict):
            return {}
        embedding = value.get("embedding")
        if not isinstance(embedding, dict):
            embedding = {}
        fingerprint = str(embedding.get("build_fingerprint") or "")
        return {
            "retrieval_mode": str(value.get("retrieval_mode") or "none"),
            "dense_used": bool(embedding.get("dense_used")),
            "dense_limitation": str(embedding.get("dense_limitation") or ""),
            "query_token_count": int(embedding.get("query_token_count") or 0),
            "embedding_fingerprint": fingerprint[:16],
        }

    @staticmethod
    def _history_metrics(task: str) -> list[str]:
        return parse_intent(task).metrics or ["heart_rate_bpm"]

    @staticmethod
    def _chart_target_x_values(task: str) -> list[float]:
        """Extract only explicitly x-qualified targets; do not treat every number as an axis value."""

        patterns = (
            r"(?:x|横轴)\s*(?:=|为|是|值)?\s*(-?\d+(?:\.\d+)?)",
            r"(-?\d+(?:\.\d+)?)\s*(?:时|处|位置)(?:的|对应)",
        )
        values: list[float] = []
        for pattern in patterns:
            for match in re.finditer(pattern, task, flags=re.I):
                value = float(match.group(1))
                if value not in values:
                    values.append(value)
        return values[:40]

    @staticmethod
    def _chart_calibration_summary(result: dict[str, Any]) -> str:
        series_values = list(result.get("series") or [])
        statements: list[str] = []
        for series in series_values[:4]:
            name = str(series.get("name") or "series")
            targets = list(series.get("target_points") or [])
            points = targets or list(series.get("points") or [])
            if not points:
                continue
            selected = points
            if not targets and len(points) > 3:
                selected = [points[0], points[len(points) // 2], points[-1]]
            values = ", ".join(
                f"x={float(point['x']):.6g} 时 y={float(point['y']):.6g}"
                for point in selected[:6]
                if "x" in point and "y" in point
            )
            if values:
                statements.append(f"{name}：{values}")
        return (
            "本地 OCR 与线性坐标标定已通过质量门控。" + "；".join(statements)
            if statements
            else "本地 OCR 与线性坐标标定已通过质量门控。"
        )

    def _assess_evidence_node(self, state: AgentGraphState) -> AgentGraphState:
        intent = IntentBundle.model_validate(
            state.get("intent_bundle") or parse_intent(state["task"])
        )
        external_route = ExternalRouteDecision.model_validate(
            state.get("external_route") or self.external_routing.decide(
                state["task"], intent
            ).model_dump(mode="json")
        )
        local_evidence = LocalEvidenceDecision.model_validate(
            state.get("local_evidence_decision") or {}
        )
        observations = state.get("observations", {})
        requirements = [
            EvidenceRequirement.model_validate(item)
            for item in state.get("evidence_requirements", [])
        ]
        requirements_by_intent = {item.intent: item for item in requirements}
        plan: list[dict[str, Any]] = []
        satisfied: list[str] = []
        missing: list[str] = []
        ignored: list[str] = []
        limitations: list[str] = []
        round_number = int(state.get("tool_round", 0))
        # The deterministic fallback has a finite candidate set and skips called
        # specifications, so it terminates on evidence progress rather than rounds.
        can_continue = True
        called_specs = state.get("called_tool_specs", [])

        for name, result in observations.items():
            if isinstance(result, dict) and result.get("error"):
                ignored.append(f"{name}:tool_error")

        intents = set(intent.intents)
        if external_route.mode == "weather":
            weather_results = [
                value
                for value in observations.values()
                if isinstance(value, dict) and value.get("kind") == "weather"
            ]
            if weather_results:
                satisfied.append("external_weather_loaded")
            else:
                missing.append("weather_tool_unavailable")
                if extract_weather_location(state["task"]) is None:
                    limitations.append("weather_location_missing_from_current_request")
        if external_route.mode == "direct_web":
            external_results = [
                value
                for value in observations.values()
                if isinstance(value, dict)
                and value.get("kind") in {"web_search", "generic"}
            ]
            if external_results:
                satisfied.append("external_public_information_loaded")
            else:
                missing.append("external_tool_unavailable")
        if "desktop_activity" in intents:
            if observations.get("get_desktop_context", {}).get("enabled"):
                satisfied.append("desktop_state_loaded")
            else:
                limitations.append("desktop_monitor_disabled_or_missing")
        if "reminder_policy_write" in intents:
            result = observations.get("set_reminder_policy")
            if isinstance(result, dict) and not result.get("error"):
                satisfied.append("reminder_policy_persisted")
            else:
                missing.append("reminder_policy_write_failed")
        elif "reminder_policy_read" in intents:
            result = observations.get("get_reminder_policy")
            if isinstance(result, dict) and not result.get("error"):
                satisfied.append("reminder_policy_loaded")
            else:
                missing.append("reminder_policy_unavailable")

        if "sensor_status" in intents:
            sensor_health = observations.get("get_sensor_health")
            if isinstance(sensor_health, dict) and not sensor_health.get("error"):
                satisfied.append("sensor_health_loaded")
            else:
                missing.append("sensor_health_unavailable")

        if intent.requires_current_state or {"metric_trend", "metric_comparison"} & intents:
            analysis = observations.get("analyze_current_health")
            if isinstance(analysis, dict) and not analysis.get("error"):
                satisfied.append("deterministic_analysis_available")
            else:
                missing.append("deterministic_analysis_unavailable")
            snapshot = observations.get("get_health_snapshot")
            if isinstance(snapshot, dict) and not snapshot.get("error"):
                satisfied.append("shared_health_snapshot_loaded")
                current_requirement = requirements_by_intent.get("current_state")
                minimum_quality = (
                    current_requirement.minimum_quality
                    if current_requirement is not None
                    else "medium"
                )
                minimum_confidence = (
                    current_requirement.minimum_confidence
                    if current_requirement is not None
                    else 0.4
                )
                freshness_seconds = (
                    current_requirement.freshness_seconds
                    if current_requirement is not None
                    else None
                )
                quality_rank = {"unknown": 0, "low": 1, "medium": 2, "high": 3}
                metric_sensor = {
                    "heart_rate_bpm": "ppg_vital",
                    "rmssd_ms": "ppg_vital",
                    "temperature_c": "environment",
                    "humidity_percent": "environment",
                    "posture_score": "posture",
                    "screen_distance_cm": "posture",
                }
                sensor_kinds = {
                    metric_sensor[metric]
                    for metric in intent.metrics
                    if metric in metric_sensor
                } or {"ppg_vital", "environment", "posture"}
                for sensor_kind in sorted(sensor_kinds):
                    feature = snapshot.get(sensor_kind)
                    if not feature:
                        limitations.append(f"{sensor_kind}:unavailable")
                    elif feature.get("stale"):
                        limitations.append(f"{sensor_kind}:stale")
                    elif (
                        freshness_seconds is not None
                        and float(feature.get("age_seconds") or 0) > freshness_seconds
                    ):
                        limitations.append(f"{sensor_kind}:evidence_freshness_insufficient")
                    elif (
                        quality_rank.get(str(feature.get("quality") or "unknown"), 0)
                        < quality_rank[minimum_quality]
                        or float(feature.get("confidence") or 0) < minimum_confidence
                    ):
                        limitations.append(f"{sensor_kind}:quality_insufficient")
                    else:
                        satisfied.append(f"{sensor_kind}:fresh_enough")
            else:
                missing.append("shared_health_snapshot_unavailable")

        if "wellness_forecast" in intents:
            forecast = observations.get("get_wellness_forecast")
            if isinstance(forecast, dict) and not forecast.get("error"):
                satisfied.append("wellness_forecast_available")
                if str((forecast.get("break_priority") or {}).get("status")) == "unknown":
                    limitations.append("wellness_forecast:unknown")
            else:
                missing.append("wellness_forecast_unavailable")

        if {"metric_trend", "metric_comparison"} & intents:
            metrics = intent.metrics or self._history_metrics(state["task"])
            histories = observations.get("query_metric_history") or {}
            requested_hours = history_hours(intent)
            for metric in metrics:
                history_requirement = requirements_by_intent.get("metric_comparison") or requirements_by_intent.get(
                    "metric_trend"
                )
                minimum_samples = (
                    history_requirement.minimum_samples
                    if history_requirement is not None
                    else 2
                )
                points = histories.get(metric) if isinstance(histories, dict) else None
                history_called = any(
                    '\"name\":\"query_metric_history\"' in key and f'\"metric\":\"{metric}\"' in key
                    for key in called_specs
                )
                if isinstance(points, list) and len(points) >= minimum_samples:
                    satisfied.append(f"history:{metric}:{len(points)}_samples")
                elif not history_called and can_continue:
                    plan.append(
                        {
                            "name": "query_metric_history",
                            "arguments": {
                                "metric": metric,
                                "hours": requested_hours,
                                "limit": 300,
                            },
                        }
                    )
                else:
                    missing.append(f"history:{metric}:insufficient_samples")

        if "visual_qa" in intents:
            visual = observations.get("search_visual_knowledge") or {}
            visual_hits = (
                list(visual.get("hits") or []) if isinstance(visual, dict) else []
            )
            exact_values = intent.requires_chart_calibration
            chart_question = any(
                cue in state["task"].lower()
                for cue in (
                    "图表",
                    "曲线",
                    "图例",
                    "坐标轴",
                    "趋势",
                    "chart",
                    "plot",
                    "legend",
                    "axis",
                )
            )
            analysis_tool = (
                "calibrate_chart_coordinates"
                if exact_values
                else "answer_chart_question"
                if chart_question
                else "describe_document_image"
            )
            visual_analysis = observations.get(analysis_tool) or {}
            analysis_completed = (
                isinstance(visual_analysis, dict)
                and visual_analysis.get("status") == "completed"
                and (
                    not exact_values
                    or bool(visual_analysis.get("numeric_values_available"))
                )
            )
            if analysis_completed:
                satisfied.append(
                    "chart_coordinate_calibration_completed"
                    if exact_values
                    else "visual_analysis_completed"
                )
                limitations.extend(
                    str(value)
                    for value in visual_analysis.get("limitations", [])
                    if str(value)
                )
            elif visual_hits:
                satisfied.append(f"visual_hits:{len(visual_hits)}")
                if exact_values:
                    threshold = max(
                        0.0,
                        min(
                            float(os.getenv("HDA_CHART_CALIBRATION_MIN_SCORE", "0.35")),
                            1.0,
                        ),
                    )
                    eligible = [
                        hit
                        for hit in visual_hits
                        if float(hit.get("score") or 0.0) >= threshold
                    ][:1]
                    tool_called = any(
                        '"name":"calibrate_chart_coordinates"' in key
                        for key in called_specs
                    )
                    if eligible and not tool_called and can_continue:
                        plan.append(
                            {
                                "name": "calibrate_chart_coordinates",
                                "arguments": {
                                    "asset_id": eligible[0]["asset_id"],
                                    "question": state["task"],
                                    "target_x_values": self._chart_target_x_values(
                                        state["task"]
                                    ),
                                    "max_points": 80,
                                },
                            }
                        )
                    elif not eligible:
                        limitations.append("visual_hits_below_calibration_threshold")
                    elif tool_called:
                        limitations.extend(
                            str(value)
                            for value in visual_analysis.get("limitations", [])
                            if str(value)
                        )
                        missing.append("chart_numeric_values_unavailable")
                else:
                    cached = [
                        hit
                        for hit in visual_hits
                        if hit.get("processing_status") == "completed"
                        and hit.get("visual_description")
                    ]
                    if cached:
                        satisfied.append(f"visual_analysis_cached:{len(cached)}")
                    else:
                        threshold = max(
                            0.0,
                            min(
                                float(os.getenv("HDA_VISUAL_VLM_MIN_SCORE", "0.35")),
                                1.0,
                            ),
                        )
                        eligible = [
                            hit
                            for hit in visual_hits
                            if float(hit.get("score") or 0.0) >= threshold
                        ][:3]
                        tool_called = any(
                            f'"name":"{analysis_tool}"' in key for key in called_specs
                        )
                        if (
                            eligible
                            and bool(visual.get("vlm_ready"))
                            and bool(visual.get("remote_processing_enabled"))
                            and not tool_called
                            and can_continue
                        ):
                            plan.append(
                                {
                                    "name": analysis_tool,
                                    "arguments": {
                                        "asset_ids": [hit["asset_id"] for hit in eligible],
                                        "question": state["task"],
                                    },
                                }
                            )
                        elif not bool(visual.get("vlm_ready")):
                            limitations.append("visual_vlm_unavailable_metadata_only")
                        elif not eligible:
                            limitations.append("visual_hits_below_vlm_threshold")
                        elif tool_called:
                            limitations.append(
                                f"visual_analysis:{visual_analysis.get('status') or 'failed'}"
                            )
            else:
                missing.append("visual_hits:unavailable")

        if intent.requires_knowledge:
            knowledge = observations.get("search_health_knowledge") or {}
            hits = list(knowledge.get("hits") or []) if isinstance(knowledge, dict) else []
            if external_route.mode == "local_then_web":
                local_evidence = self.local_evidence_gate.assess(
                    knowledge if isinstance(knowledge, dict) else None
                )
            if hits and local_evidence.status != "insufficient":
                satisfied.append(f"knowledge_hits:{len(hits)}")
            elif (
                external_route.mode == "local_then_web"
                and local_evidence.status == "insufficient"
                and not state.get("automatic_web_attempted", False)
                and int(state.get("automatic_web_batches", 0)) < 1
                and not plan
            ):
                plan.extend(self._web_fallback_plan(intent, external_route))
                if not plan:
                    missing.append("external_tool_unavailable")
            else:
                contextual = self._contextual_task(state)
                contextual_key = self._tool_spec_key(
                    "search_health_knowledge",
                    {"query": contextual, "top_k": 5},
                )
                if (
                    can_continue
                    and contextual != state["task"]
                    and contextual_key not in called_specs
                    and not plan
                ):
                    plan.append(
                        {
                            "name": "search_health_knowledge",
                            "arguments": {"query": contextual, "top_k": 5},
                        }
                    )
                else:
                    missing.append("knowledge_hits:unavailable")

        if "metric_relationship" in intents:
            limitations.append("metric_relationship_does_not_establish_personal_causality")

        pure_knowledge = intents <= {"knowledge_qa", "explanation", "visual_qa"}
        fatal = any(
            item in missing
            for item in (
                "reminder_policy_write_failed",
                "reminder_policy_unavailable",
                "sensor_health_unavailable",
                "deterministic_analysis_unavailable",
                "weather_tool_unavailable",
                "external_tool_unavailable",
            )
        )
        if plan:
            status = "need_more"
        elif fatal or (
            pure_knowledge
            and "knowledge_hits:unavailable" in missing
            and (
                "visual_qa" not in intents
                or "visual_hits:unavailable" in missing
            )
        ):
            status = "unavailable"
        elif missing or limitations:
            status = "limited"
        else:
            status = "sufficient"
        report = EvidenceReport(
            status=status,
            satisfied=list(dict.fromkeys(satisfied)),
            missing=list(dict.fromkeys(missing)),
            ignored=list(dict.fromkeys(ignored)),
            limitations=list(dict.fromkeys(limitations)),
            next_tools=plan,
            assessed_round=round_number,
        )
        return {
            "tool_plan": plan,
            "evidence_sufficient": status != "need_more",
            "evidence_report": report.model_dump(mode="json"),
            "local_evidence_decision": local_evidence.model_dump(mode="json"),
            "trace": [
                *state.get("trace", []),
                self._trace(
                    "assess_evidence",
                    sufficient=status in {"sufficient", "limited"},
                    status=status,
                    missing=report.missing,
                    limitations=report.limitations,
                    next_tools=[item["name"] for item in plan],
                    round=round_number,
                ),
                self._trace(
                    "local_evidence_gate",
                    status=local_evidence.status,
                    reason_code=local_evidence.reason_code,
                    hit_count=local_evidence.hit_count,
                    best_score=local_evidence.best_score,
                    citations_available=local_evidence.citations_available,
                )
                if external_route.mode == "local_then_web"
                else self._trace("local_evidence_gate", status="not_applicable"),
            ],
        }

    @staticmethod
    def _evidence_route(state: AgentGraphState) -> str:
        return "reason" if state.get("evidence_sufficient", True) else "continue"

    @staticmethod
    def _history_summary(history: dict[str, Any], hours: float = 1.0) -> str:
        labels = {
            "heart_rate_bpm": ("心率", "BPM"),
            "rmssd_ms": ("RMSSD", "ms"),
            "temperature_c": ("温度", "°C"),
            "humidity_percent": ("相对湿度", "%RH"),
            "posture_score": ("坐姿评分", "分"),
            "screen_distance_cm": ("屏幕距离", "cm"),
        }
        parts: list[str] = []
        period = "最近 1 小时" if abs(hours - 1.0) < 0.01 else f"最近 {hours:g} 小时"
        for metric, points in history.items():
            if not isinstance(points, list) or not points:
                continue
            values = [float(point["value"]) for point in points if isinstance(point.get("value"), (int, float))]
            if not values:
                continue
            label, unit = labels.get(metric, (metric, ""))
            newest = values[0]
            oldest = values[-1]
            delta = newest - oldest
            if abs(delta) < 0.01:
                direction = "整体持平"
            else:
                direction = f"较最早记录{'上升' if delta > 0 else '下降'} {abs(delta):.1f}"
            parts.append(
                f"{period}{label}共 {len(values)} 个有效点，"
                f"范围 {min(values):.1f}～{max(values):.1f} {unit}，"
                f"最新 {newest:.1f} {unit}，{direction}"
            )
        return "；".join(parts)

    def _budget_knowledge(
        self,
        knowledge: dict[str, Any] | None,
        token_limit: int | None = None,
    ) -> tuple[dict[str, Any] | None, int]:
        if not knowledge:
            return knowledge, 0
        maximum = (
            self.memory.budget.rag_visual_evidence
            if token_limit is None
            else max(0, int(token_limit))
        )
        remaining = maximum
        hits: list[dict[str, Any]] = []
        for raw in list(knowledge.get("hits") or [])[:5]:
            if remaining <= 0:
                break
            hit = dict(raw)
            snippet = str(hit.get("snippet") or "")
            cost = estimate_tokens(snippet)
            if cost > remaining:
                approximate_chars = max(80, int(len(snippet) * remaining / max(1, cost)))
                snippet = snippet[:approximate_chars].rstrip() + "…"
                cost = estimate_tokens(snippet)
            hit["snippet"] = snippet
            hits.append(hit)
            remaining -= cost
        result = dict(knowledge)
        result["hits"] = hits
        return result, maximum - remaining

    def _budget_visual(
        self,
        visual: dict[str, Any] | None,
        token_limit: int,
    ) -> tuple[dict[str, Any] | None, int]:
        if not visual or token_limit <= 0:
            return visual, 0
        remaining = token_limit
        hits: list[dict[str, Any]] = []
        for raw in list(visual.get("hits") or [])[:5]:
            hit = dict(raw)
            for key in ("visual_description", "ocr_text", "caption"):
                if remaining <= 0:
                    break
                value = str(hit.get(key) or "")
                cost = estimate_tokens(value)
                if cost > remaining:
                    approximate_chars = max(
                        40,
                        int(len(value) * remaining / max(1, cost)),
                    )
                    value = value[:approximate_chars].rstrip() + "…"
                    cost = estimate_tokens(value)
                hit[key] = value
                remaining = max(0, remaining - cost)
            hits.append(hit)
            if remaining <= 0:
                break
        result = dict(visual)
        result["hits"] = hits
        return result, token_limit - remaining

    def _external_result_analysis(
        self,
        state: AgentGraphState,
        intent: IntentBundle,
    ) -> AgentGraphState:
        external_route = ExternalRouteDecision.model_validate(
            state.get("external_route") or self.external_routing.decide(
                state["task"], intent
            ).model_dump(mode="json")
        )
        expected_kind = "weather" if external_route.mode == "weather" else "web_search"
        external_observations = [
            ToolObservation.model_validate(raw)
            for raw in state.get("tool_observations", [])
            if ToolObservation.model_validate(raw).origin == "mcp"
        ]
        external_results = [
            dict(observation.result)
            for observation in external_observations
            if (
                observation.status == "ok"
                and isinstance(observation.result, dict)
                and (
                    observation.result.get("kind") == expected_kind
                    or (
                        expected_kind == "web_search"
                        and observation.result.get("kind") == "generic"
                    )
                )
            )
        ]
        if not external_results:
            external_results = [
                value
                for value in state.get("observations", {}).values()
                if isinstance(value, dict)
                and (
                    value.get("kind") == expected_kind
                    or (expected_kind == "web_search" and value.get("kind") == "generic")
                )
            ]
        external = external_results[0] if external_results else None
        sources = list(
            dict.fromkeys(
                str(source)
                for result in external_results
                for source in list(result.get("sources") or [])
            )
        )[:20]
        retrieved_values = [
            str(result.get("retrieved_at") or "")
            for result in external_results
            if result.get("retrieved_at")
        ]
        retrieved_at = max(retrieved_values, default="")
        recommendations: list[str] = []
        if expected_kind == "weather" and external_results:
            weather_parts: list[str] = []
            requested_locations = extract_weather_locations(state["task"])
            for index, result in enumerate(external_results):
                data = dict(result.get("data") or {})
                fallback_location = (
                    requested_locations[index]
                    if index < len(requested_locations)
                    else "所查地点"
                )
                location = str(data.get("location") or fallback_location)
                weather_summary = str(data.get("summary") or "").strip()
                details: list[str] = []
                for label, key in (
                    ("温度", "temperature"),
                    ("湿度", "humidity"),
                    ("风况", "wind"),
                ):
                    value = data.get(key)
                    if value is not None and value != "":
                        details.append(f"{label} {value}")
                weather_parts.append(
                    f"{location}：{weather_summary or '；'.join(details) or '已取得天气数据'}"
                )
            summary = "；".join(weather_parts)
            if retrieved_at:
                summary = summary.rstrip("。") + f"。查询时间：{retrieved_at}。"
            confidence = 0.8
            pet_message = (
                "多个地点的室外天气查到了。"
                if len(weather_parts) > 1
                else "室外天气查到了。"
            )
        elif expected_kind == "web_search" and external:
            data = dict(external.get("data") or {})
            results = list(data.get("results") or [])[:5]
            if results:
                summary = f"已查询到 {len(results)} 条相关公开网页结果。"
                recommendations = [
                    f"{item.get('title') or '网页'}：{str(item.get('snippet') or '').strip()}".rstrip("：")
                    for item in results
                ]
            else:
                summary = "外部工具已返回公开信息，但没有可验证的网页链接。"
            if retrieved_at:
                summary = summary.rstrip("。") + f"。查询时间：{retrieved_at}。"
            confidence = 0.75 if results else 0.35
            pet_message = "公开信息查到了。" if results else "没有找到可验证的网页结果。"
        else:
            missing_location = (
                expected_kind == "weather"
                and extract_weather_location(state["task"]) is None
            )
            failure_types = [
                str(observation.error_type or "provider_error")
                for observation in external_observations
                if observation.status != "ok"
            ]
            failure_kind = next(
                (
                    kind
                    for kind in (
                        "privacy_blocked",
                        "not_configured",
                        "not_connected",
                        "quota_exhausted",
                        "rate_limited",
                        "timeout",
                        "provider_error",
                    )
                    if kind in failure_types
                ),
                "not_connected" if not external_observations else "provider_error",
            )
            failure_messages = {
                "not_configured": "外部搜索服务或访问密钥尚未配置，本地功能仍可继续使用。",
                "not_connected": "外部搜索服务当前未连接，请检查 MCP 服务状态后重试。",
                "quota_exhausted": "外部搜索服务额度不足，请补充套餐或额度后重试。",
                "rate_limited": "外部搜索服务请求频率受限，请稍后再试。",
                "timeout": "外部搜索服务本次调用超时，请稍后重试。",
                "provider_error": "外部天气或搜索服务本次调用失败，请稍后重试。",
                "privacy_blocked": "为保护本地隐私，本次查询未发送到外部服务。",
            }
            summary = (
                "请在当前消息中明确要查询的城市或地区，我不会从长期记忆中补全位置。"
                if missing_location
                else failure_messages[failure_kind]
            )
            confidence = 0.0
            pet_message = "外部工具暂时不可用。"
        analysis = {
            "task_type": (
                "weather"
                if expected_kind == "weather"
                else "knowledge_qa"
                if external_route.mode == "local_then_web"
                else "external_information"
            ),
            "risk_tags": [],
            "summary": summary,
            "recommendations": recommendations,
            "confidence": confidence,
            "sources": sources,
            "pet_action": {
                "emotion": "happy" if confidence >= 0.5 else "concerned",
                "animation": "wave",
                "message": pet_message,
                "priority": 1,
                "interruptible": True,
                "reason": "mcp_external_result" if external else "mcp_external_unavailable",
            },
        }
        return {
            "analysis": analysis,
            "runtime_name": "mcp_external" if external else "local_deterministic",
            "trace": [
                *state.get("trace", []),
                self._trace(
                    "reason",
                    runtime="mcp_external" if external else "local_deterministic",
                    intent=expected_kind,
                    external_sources=len(sources),
                    failure_kind=(failure_kind if not external_results and not missing_location else None),
                ),
            ],
        }

    def _reason_node(self, state: AgentGraphState) -> AgentGraphState:
        intent = IntentBundle.model_validate(
            state.get("intent_bundle") or parse_intent(state["task"])
        )
        intents = set(intent.intents)
        external_route = ExternalRouteDecision.model_validate(
            state.get("external_route") or self.external_routing.decide(
                state["task"], intent
            ).model_dump(mode="json")
        )
        planner_value = state.get("planner_decision")
        if state.get("planner_mode") in {"online", "offline_reminder"} and planner_value:
            decision = PlannerDecision.model_validate(planner_value)
            if decision.action != "call_tools":
                return self._planner_response_node(state, intent, decision)
        if external_route.mode in {"weather", "direct_web"} or any(
            ToolObservation.model_validate(raw).origin == "mcp"
            for raw in state.get("tool_observations", [])
        ):
            return self._external_result_analysis(state, intent)
        if "desktop_activity" in intents:
            from .desktop_context import describe_desktop
            observations = state.get("observations", {})
            summary = describe_desktop(observations)
            active = observations.get("get_desktop_context", {}).get("source") in {
                "windows", "activitywatch", "combined"
            }
            return {
                "analysis": {
                    "task_type": "desktop_activity", "summary": summary,
                    "confidence": 0.8 if active else 0.0, "sources": ["local:desktop_summary"],
                    "pet_action": {"emotion": "happy", "animation": "wave", "message": summary[:90],
                                   "priority": 1, "interruptible": True, "reason": "desktop_activity"},
                },
                "runtime_name": "local_deterministic",
                "trace": [*state.get("trace", []), self._trace("reason", runtime="desktop_local")],
            }
        if {"reminder_policy_read", "reminder_policy_write"} & intents:
            tool_name = (
                "set_reminder_policy"
                if "reminder_policy_write" in intents
                else "get_reminder_policy"
            )
            policy = dict(state.get("observations", {}).get(tool_name) or {})
            failed = bool(policy.get("error") or not policy)
            if failed:
                summary = "提醒策略暂时没有更新成功。"
                recommendations = ["请稍后重试，或在桌宠设置中手动修改活动提醒。"]
                message = "提醒设置暂时没改好，请稍后再试。"
            else:
                enabled = bool(policy.get("enabled", True))
                interval = int(policy.get("interval_minutes", 45))
                muted = bool(policy.get("mute_proactive", False))
                if enabled:
                    summary = f"工作状态下的定时活动提醒已设置为每 {interval} 分钟一次。"
                else:
                    summary = "工作状态下的定时活动提醒已关闭。"
                if muted:
                    summary = summary.rstrip("。") + "；传感器主动健康提醒当前已静音。"
                recommendations = []
                message = "提醒设置已经生效啦。"
            analysis = {
                "task_type": "reminder_policy",
                "risk_tags": [] if not failed else ["reminder_policy_update_failed"],
                "summary": summary,
                "recommendations": recommendations,
                "confidence": 0.0 if failed else 1.0,
                "sources": [] if failed else ["settings:reminder_policy"],
                "pet_action": {
                    "emotion": "concerned" if failed else "happy",
                    "animation": "wave",
                    "message": message,
                    "priority": 2 if failed else 1,
                    "interruptible": True,
                    "reason": "reminder_policy_failed" if failed else "reminder_policy_updated",
                },
            }
            return {
                "analysis": analysis,
                "runtime_name": "local_deterministic",
                "trace": [
                    *state.get("trace", []),
                    self._trace("reason", runtime="local_deterministic", intent="reminder_policy"),
                ],
            }

        if "personal_context" in intents and intents <= {"personal_context"}:
            memories = list(state.get("recalled_memories", []))[:5]
            contents = list(
                dict.fromkeys(
                    str(item.get("content") or "").strip()
                    for item in memories
                    if str(item.get("content") or "").strip()
                )
            )
            summary = (
                "我记得你明确提到过：" + "；".join(contents) + "。"
                if contents
                else "我暂时没有找到与你这句话直接相关的长期记忆。"
            )
            analysis = {
                "task_type": "personal_context",
                "risk_tags": [],
                "summary": summary,
                "recommendations": [],
                "confidence": max(
                    (float(item.get("confidence") or 0.0) for item in memories),
                    default=0.0,
                ),
                "sources": [
                    f"memory:{item.get('memory_id')}"
                    for item in memories
                    if item.get("memory_id")
                ],
                "pet_action": {
                    "emotion": "happy" if contents else "calm",
                    "animation": "wave",
                    "message": "我找到了相关记忆。" if contents else "这次没有找到相关记忆。",
                    "priority": 1,
                    "interruptible": True,
                    "reason": "personal_context_recalled" if contents else "personal_context_missing",
                },
            }
            return {
                "analysis": analysis,
                "runtime_name": "local_deterministic",
                "trace": [
                    *state.get("trace", []),
                    self._trace(
                        "reason",
                        runtime="local_deterministic",
                        intent="personal_context",
                        memory_ids=[item.get("memory_id") for item in memories],
                    ),
                ],
            }

        raw_analysis = state.get("observations", {}).get("analyze_current_health")
        pure_knowledge = intents <= {"knowledge_qa", "explanation", "visual_qa"}
        analysis = (
            dict(raw_analysis)
            if isinstance(raw_analysis, dict) and not raw_analysis.get("error")
            else {
                "task_type": "knowledge_qa" if pure_knowledge else "health_snapshot",
                "risk_tags": [],
                "summary": "当前没有足够的结构化事实可供分析。",
                "recommendations": [],
                "confidence": 0.0,
                "sources": [],
                "pet_action": {
                    "emotion": "concerned",
                    "animation": "wave",
                    "message": "这次证据还不够，我先不猜。",
                    "priority": 1,
                    "interruptible": True,
                    "reason": "evidence_unavailable",
                },
            }
        )
        history_summary = self._history_summary(
            dict(state["observations"].get("query_metric_history") or {}),
            history_hours(intent),
        )
        if history_summary:
            analysis["summary"] = history_summary + "。"
            analysis["sources"] = list(
                dict.fromkeys([*analysis.get("sources", []), "local_metric_history:1h"])
            )
        forecast = state["observations"].get("get_wellness_forecast")
        if forecast:
            analysis = self._apply_wellness_forecast(analysis, forecast)
        knowledge, rag_tokens = self._budget_knowledge(
            state["observations"].get("search_health_knowledge")
        )
        visual, visual_tokens = self._budget_visual(
            state["observations"].get("search_visual_knowledge"),
            self.memory.budget.rag_visual_evidence - rag_tokens,
        )
        rag_tokens += visual_tokens
        hits = list((knowledge or {}).get("hits") or [])
        visual_hits = list((visual or {}).get("hits") or [])
        if hits:
            analysis["sources"] = list(
                dict.fromkeys([*analysis.get("sources", []), *(hit["citation"] for hit in hits)])
            )
        if "visual_qa" in intents and visual_hits:
            exact_values = intent.requires_chart_calibration
            visual_analysis = (
                state["observations"].get("calibrate_chart_coordinates")
                if exact_values
                else state["observations"].get("answer_chart_question")
                or state["observations"].get("describe_document_image")
                or {}
            )
            cached_visual = bool(
                not exact_values
                and
                visual_hits[0].get("processing_status") == "completed"
                and visual_hits[0].get("visual_description")
            )
            completed = (
                (
                    visual_analysis.get("status") == "completed"
                    and (
                        not exact_values
                        or bool(visual_analysis.get("numeric_values_available"))
                    )
                )
                or cached_visual
            )
            limitations = list(visual_analysis.get("limitations") or [])
            if exact_values:
                summary = (
                    self._chart_calibration_summary(visual_analysis)
                    if completed
                    else "已找到相关图表，但本地 OCR/坐标标定没有通过质量门控，因此没有返回或猜测精确曲线数值。"
                )
                recommendations = (
                    []
                    if completed
                    else ["请使用坐标刻度清晰、线性坐标轴且曲线颜色可区分的原图。"]
                )
            else:
                summary = str(
                    visual_analysis.get("answer")
                    or visual_analysis.get("visual_description")
                    or visual_hits[0].get("visual_description")
                    or visual_hits[0].get("caption")
                    or "已检索到相关文档图片，但当前只有页码和相邻文本证据。"
                )
                if not completed:
                    summary = (
                        summary.rstrip("。")
                        + "；远程视觉精读未启用或不可用，因此没有补猜图片细节。"
                    )
                recommendations = (
                    ["可调用本地坐标标定工具读取线性彩色曲线的数值。"]
                    if any("coordinate_calibration" in str(value) for value in limitations)
                    else []
                )
            analysis.update(
                {
                    "task_type": "visual_qa",
                    "risk_tags": [],
                    "summary": summary,
                    "recommendations": recommendations,
                    "confidence": float(
                        visual_analysis.get("confidence")
                        or visual_hits[0].get("confidence")
                        or min(0.7, float(visual_hits[0].get("score") or 0.0))
                    ),
                    "sources": list(
                        dict.fromkeys(
                            hit.get("citation")
                            for hit in visual_hits
                            if hit.get("citation")
                        )
                    ),
                    "pet_action": {
                        "emotion": "happy" if completed else "concerned",
                        "animation": "wave",
                        "message": "我找到了对应图表和出处。"
                        if completed
                        else (
                            "我找到了图表，但坐标标定质量不够。"
                            if exact_values
                            else "我找到了图表，但没有启用远程精读。"
                        ),
                        "priority": 1,
                        "interruptible": True,
                        "reason": (
                            "chart_coordinate_calibration"
                            if exact_values and completed
                            else "visual_qa"
                        )
                        if completed
                        else (
                            "chart_calibration_quality_gate"
                            if exact_values
                            else "visual_metadata_only"
                        ),
                    },
                }
            )
        elif hits and pure_knowledge:
            analysis.update(
                {
                    "task_type": "visual_qa" if "visual_qa" in intents else "knowledge_qa",
                    "risk_tags": [],
                    "summary": (
                        "没有召回足够相关的图片资产，但找到了相邻文本资料。"
                        if "visual_qa" in intents
                        else "已从本地知识库检索到相关资料。"
                    ),
                    "recommendations": [],
                    "confidence": min(0.9, 0.55 + float(hits[0].get("score", 0.0)) / 4),
                    "sources": list(dict.fromkeys(hit["citation"] for hit in hits)),
                    "pet_action": {
                        "emotion": "happy",
                        "animation": "wave",
                        "message": (
                            "图片证据不足，我先给你相邻文字出处。"
                            if "visual_qa" in intents
                            else "我查到有出处的资料啦。"
                        ),
                        "priority": 1,
                        "interruptible": True,
                        "reason": "knowledge_qa",
                    },
                }
            )
        elif pure_knowledge:
            analysis.update(
                {
                    "task_type": "visual_qa" if "visual_qa" in intents else "knowledge_qa",
                    "risk_tags": [],
                    "summary": (
                        "本地知识库暂未检索到足够相关的图片或相邻文本，我先不凭空解释图表。"
                        if "visual_qa" in intents
                        else "本地知识库暂未检索到足够相关的资料，我先不凭空回答。"
                    ),
                    "recommendations": [],
                    "confidence": 0.0,
                    "sources": [],
                    "pet_action": {
                        "emotion": "concerned",
                        "animation": "wave",
                        "message": "这次没有找到可靠出处，我先不乱下结论。",
                        "priority": 1,
                        "interruptible": True,
                        "reason": "knowledge_not_found",
                    },
                }
            )
        if "metric_relationship" in intents:
            relationship_notice = (
                "目前只能结合分时读数和健康知识描述可能关联，"
                "不能据此判断两个指标在你个人身上的因果关系。"
            )
            analysis["summary"] = str(analysis.get("summary") or "").rstrip("。") + "；" + relationship_notice
        tool_tokens = estimate_tokens(
            json.dumps(
                {
                    "summary": analysis.get("summary"),
                    "risk_tags": analysis.get("risk_tags"),
                    "recommendations": analysis.get("recommendations"),
                },
                ensure_ascii=False,
            )
        )
        context_stats = dict(state.get("context_stats", {}))
        previous_extra = int(context_stats.get("tool_observation_tokens", 0)) + int(
            context_stats.get("rag_evidence_tokens", 0)
        )
        context_stats["tool_observation_tokens"] = min(
            tool_tokens,
            self.memory.budget.tool_observations,
        )
        context_stats["rag_evidence_tokens"] = rag_tokens
        projected = int(context_stats.get("projected_tokens", 0)) - previous_extra
        projected += context_stats["tool_observation_tokens"] + rag_tokens
        context_stats["projected_tokens"] = projected
        context_stats["remaining_tokens"] = max(
            0,
            int(context_stats.get("budget", self.memory.budget.total_input)) - projected,
        )
        refined, runtime_name = self.reasoner.refine(
            state["task"],
            analysis,
            knowledge,
            state.get("knowledge_response_mode", "llm_refine"),
            {
                "thread_summary": state.get("conversation_context", {}).get("thread_summary", {}),
                "recent_messages": state.get("conversation_context", {}).get("recent_messages", [])[-6:],
                "recalled_memories": [
                    {
                        "memory_type": item.get("memory_type"),
                        "content": item.get("content"),
                        "updated_at": item.get("updated_at"),
                    }
                    for item in state.get("recalled_memories", [])[:5]
                ],
            },
        )
        stop_reason = state.get("stop_reason") or None
        if state.get("planner_mode") == "offline":
            runtime_name = f"workflow_fallback:{runtime_name}"
            stop_reason = stop_reason or "workflow_fallback"
            refined = {**refined, "stop_reason": stop_reason}
        return {
            "analysis": refined,
            "runtime_name": runtime_name,
            "stop_reason": stop_reason or "",
            "context_stats": context_stats,
            "trace": [
                *state.get("trace", []),
                self._trace(
                    "reason",
                    runtime=runtime_name,
                    requested_knowledge_response_mode=state.get(
                        "knowledge_response_mode", "llm_refine"
                    ),
                ),
            ],
        }

    def _planner_response_node(
        self,
        state: AgentGraphState,
        intent: IntentBundle,
        decision: PlannerDecision,
    ) -> AgentGraphState:
        raw_analysis = state.get("observations", {}).get("analyze_current_health")
        base = (
            dict(raw_analysis)
            if isinstance(raw_analysis, dict) and not raw_analysis.get("error")
            else {}
        )
        response = decision.response
        if response is not None:
            summary = response.summary
            recommendations = response.recommendations
            sources = list(
                dict.fromkeys([*base.get("sources", []), *response.sources])
            )
        elif decision.action == "defer":
            summary = "这次提醒已延后，届时会根据最新状态重新评估。"
            recommendations = []
            sources = list(base.get("sources", []))
        elif decision.action == "suppress":
            summary = "这次主动提醒已抑制，不会打断当前工作。"
            recommendations = []
            sources = list(base.get("sources", []))
        else:
            summary = "本次请求已经完成。"
            recommendations = []
            sources = list(base.get("sources", []))

        if response is not None and response.pet_action is not None:
            pet_action = response.pet_action.model_dump(mode="json")
        elif isinstance(base.get("pet_action"), dict):
            pet_action = dict(base["pet_action"])
            pet_action["message"] = summary[:96]
        else:
            reminder = AgentInput.model_validate(state["agent_input"]).reminder_candidate
            priority = reminder.priority if reminder is not None else 1
            pet_action = PetActionOutput(
                emotion=(
                    "encouraging"
                    if decision.action == "notify_now"
                    else "concerned"
                    if decision.action in {"clarify", "refuse"}
                    else "calm"
                ),
                animation="stretch" if decision.action == "notify_now" else "wave",
                message=summary[:96],
                priority=priority,
                reason=decision.action,
            ).model_dump(mode="json")

        task_type = analysis_task_type(intent)
        external_route = ExternalRouteDecision.model_validate(
            state.get("external_route") or {}
        )
        if external_route.mode == "weather":
            task_type = "weather"
        elif external_route.mode == "direct_web":
            task_type = "external_information"
        if decision.effect and decision.effect.effect_type == "reminder_policy_update":
            task_type = "reminder_policy"
        analysis = {
            "task_type": task_type,
            "risk_tags": list(base.get("risk_tags", [])),
            "summary": summary,
            "recommendations": recommendations,
            "confidence": decision.confidence,
            "sources": sources,
            "pet_action": pet_action,
            "decision": decision.action,
            "stop_reason": state.get("stop_reason") or "planner_final_action",
        }
        return {
            "analysis": analysis,
            "runtime_name": state.get("planner_runtime") or "model_planner",
            "trace": [
                *state.get("trace", []),
                self._trace(
                    "reason",
                    runtime=state.get("planner_runtime") or "model_planner",
                    action=decision.action,
                    source="planner_response",
                ),
            ],
        }

    @staticmethod
    def _apply_wellness_forecast(
        analysis: dict[str, Any],
        forecast: dict[str, Any],
    ) -> dict[str, Any]:
        """Expose the deterministic forecast to the Agent without inventing probability."""

        result = dict(analysis)
        priority = dict(forecast.get("break_priority") or {})
        status = str(priority.get("status") or "unknown")
        label = {
            "unknown": "未知",
            "low": "低",
            "medium": "中",
            "high": "高",
        }.get(status, "未知")
        summary = str(result.get("summary") or "").rstrip("。")
        explanation = str(priority.get("explanation") or "")
        result["summary"] = (
            f"{summary}；未来 {forecast.get('horizon_minutes', 30)} 分钟的"
            f"综合休息优先级为{label}：{explanation}。"
        ).lstrip("；")

        risk_tags = list(result.get("risk_tags") or [])
        for name in ("musculoskeletal", "visual", "thermal", "physiological"):
            head_status = str((forecast.get(name) or {}).get("status") or "unknown")
            if head_status in {"medium", "high"}:
                risk_tags.append(f"wellness_{name}_{head_status}")
        if status == "unknown":
            risk_tags.append("wellness_forecast_unknown")
        result["risk_tags"] = list(dict.fromkeys(risk_tags))

        recommendation = str(forecast.get("recommendation") or "").strip()
        recommendations = list(result.get("recommendations") or [])
        if recommendation:
            recommendations.insert(0, recommendation)
        result["recommendations"] = list(dict.fromkeys(recommendations))

        sources = list(result.get("sources") or [])
        window_end = str(forecast.get("window_end") or "")
        for sensor_kind, sensor_ids in (forecast.get("source_sensor_ids") or {}).items():
            for sensor_id in sensor_ids:
                sources.append(f"fusion:{sensor_kind}:{sensor_id}@{window_end}")
        result["sources"] = list(dict.fromkeys(sources))
        result["confidence"] = float(priority.get("confidence") or 0.0)

        pet = dict(result.get("pet_action") or {})
        if status == "high":
            pet.update(
                emotion="encouraging",
                animation="stretch",
                message="综合状态提示休息优先级较高，五分钟内活动一下吧。",
                priority=max(3, int(pet.get("priority") or 1)),
                reason="wellness_break_priority_high",
            )
        elif status == "medium":
            pet.update(
                emotion="encouraging",
                animation="stretch",
                message="可以在十五分钟内安排一次短休息哦。",
                priority=max(2, int(pet.get("priority") or 1)),
                reason="wellness_break_priority_medium",
            )
        elif status == "unknown":
            pet.update(
                emotion="concerned",
                animation="wave",
                message="融合数据还不够，我先不猜休息风险。",
                priority=max(1, int(pet.get("priority") or 1)),
                reason="wellness_forecast_unknown",
            )
        result["pet_action"] = pet
        return result

    def _guardrail(self, value: dict[str, Any], task: str = "") -> dict[str, Any]:
        result = dict(value)
        profile = load_active_profile()
        text = str(result["summary"])
        raw_knowledge = result.get("pet_action", {}).get("reason") == "knowledge_raw_chunks"
        if not raw_knowledge:
            for unsafe, replacement in self._UNSAFE_REPLACEMENTS.items():
                text = text.replace(unsafe, replacement)
        result["summary"] = personalize_text(text, profile.pet_name)
        recommendations = []
        for item in result.get("recommendations", []):
            safe = str(item)
            for unsafe, replacement in self._UNSAFE_REPLACEMENTS.items():
                safe = safe.replace(unsafe, replacement)
            recommendations.append(personalize_text(safe, profile.pet_name))
        result["recommendations"] = recommendations[:8]
        pet = dict(result["pet_action"])
        for unsafe, replacement in self._UNSAFE_REPLACEMENTS.items():
            pet["message"] = str(pet["message"]).replace(unsafe, replacement)
        pet["message"] = personalize_text(str(pet["message"]), profile.pet_name)
        if "坐姿评分已连续" in task and "检索主题：" in task:
            thresholds = self.repository.get_thresholds()
            duration = thresholds.posture_reminder_duration_sec
            duration_text = "1 分钟" if duration == 60 else f"{duration} 秒"
            pet.update(
                {
                    "emotion": "encouraging",
                    "animation": "stretch",
                    "message": (
                        f"{profile.pet_name}提醒：坐姿评分连续 {duration_text}低于 "
                        f"{thresholds.posture_reminder_score} 分啦。"
                        "先暂停片刻、活动一下，再舒服地坐好吧～"
                    )[:72],
                    "priority": max(3, int(pet.get("priority", 1))),
                    "interruptible": True,
                    "reason": "posture_low_sustained",
                }
            )
        result["pet_action"] = pet
        result["guardrail_notice"] = health_disclaimer_notice(task, result)
        result["orchestration"] = "langgraph" if StateGraph is not None else "sequential_fallback"
        result["stop"] = True
        return result

    def _guardrail_node(self, state: AgentGraphState) -> AgentGraphState:
        guarded = self._guardrail(state["analysis"], state["task"])
        return {
            "guarded": guarded,
            "trace": [
                *state.get("trace", []),
                self._trace(
                    "guardrail",
                    status="passed",
                    disclaimer_status=(
                        "shown" if guarded.get("guardrail_notice") else "hidden"
                    ),
                ),
            ],
        }

    def _write_memory_node(self, state: AgentGraphState) -> AgentGraphState:
        receipt = self.memory.process_user_message(
            user_id=state["user_id"],
            thread_id=state["thread_id"],
            message_id=state["user_message_id"],
            text=state["task"],
        )
        guarded = dict(state["guarded"])
        guarded["memory_receipt"] = receipt.model_dump(mode="json")
        if receipt.message:
            guarded["summary"] = receipt.message
            guarded["recommendations"] = []
        recommendations = [str(item) for item in guarded.get("recommendations", [])]
        assistant_text = str(guarded.get("summary", "")).strip()
        if recommendations:
            assistant_text += "\n" + "\n".join(f"- {item}" for item in recommendations)
        assistant = self.repository.save_conversation_message(
            state["user_id"],
            state["thread_id"],
            "assistant",
            assistant_text or "状态已更新。",
            token_count=estimate_tokens(assistant_text),
            trace_id=state["trace_id"],
            metadata={
                "task_type": guarded.get("task_type"),
                "risk_tags": guarded.get("risk_tags", []),
                "sources": guarded.get("sources", []),
                "memory_receipt_status": receipt.status,
            },
        )
        memory_ids = [item.memory_id for item in receipt.stored_facts]
        return {
            "guarded": guarded,
            "assistant_message_id": assistant["message_id"],
            "extracted_memory_ids": memory_ids,
            "trace": [
                *state.get("trace", []),
                self._trace(
                    "write_memory",
                    assistant_message_id=assistant["message_id"],
                    extracted_memory_ids=memory_ids,
                    profile_item_ids=[
                        item.profile_item_id for item in receipt.stored_facts
                    ],
                    receipt_status=receipt.status,
                    extraction_runtime=receipt.extraction_runtime,
                    skipped_reasons=[item.reason for item in receipt.skipped_facts],
                    memory_review_event_ids=receipt.review_event_ids,
                    memory_review_decisions=[
                        {
                            "tier": item.tier,
                            "status": item.status,
                            "decision": item.decision,
                            "reason_code": item.reason_code,
                            "runtime": item.runtime,
                            "reviewed": item.reviewed,
                        }
                        for item in receipt.review_outcomes
                    ],
                ),
            ],
        }

    def _compact_context_node(self, state: AgentGraphState) -> AgentGraphState:
        before = self.repository.get_thread_summary(state["user_id"], state["thread_id"])
        summary = self.memory.compact_thread(
            state["user_id"],
            state["thread_id"],
            summarizer=self.reasoner.compress_history if self.reasoner.available else None,
        )
        compressed = bool(summary) and int(summary.get("version", 0)) > int((before or {}).get("version", 0))
        compaction = dict((summary or {}).get("_compaction") or {})
        stats = dict(state.get("context_stats", {}))
        stats["compressed"] = compressed
        return {
            "compressed": compressed,
            "context_stats": stats,
            "trace": [
                *state.get("trace", []),
                self._trace(
                    "compact_context",
                    compressed=compressed,
                    summary_version=(summary or {}).get("version"),
                    through_row_id=(summary or {}).get("through_row_id"),
                    compacted_messages=compaction.get("messages", 0),
                    compacted_tokens=compaction.get("tokens", 0),
                    compaction_pages_loaded=compaction.get("pages_loaded", 0),
                    compaction_backlog=compaction.get("remaining_backlog", False),
                ),
            ],
        }

    def _persist_node(self, state: AgentGraphState) -> AgentGraphState:
        trace = [
            *state.get("trace", []),
            self._trace("persist_trace", status="ok"),
        ]
        output = AgentFinalOutput(
            **state["guarded"],
            tools_used=state["selected_tools"],
            runtime=state["runtime_name"],
            trace_id=state["trace_id"],
        )
        self.repository.save_run(state["task"], output, trace)
        trace_events = self._structured_trace_events(trace)
        self.repository.save_trace_events(state["trace_id"], trace_events)
        return {"output": output.model_dump(mode="json"), "trace": trace}

    def run(
        self,
        task: str,
        user_id: str = "local-user",
        knowledge_response_mode: str = "llm_refine",
        thread_id: str = "default",
    ) -> AgentRunResponse:
        return self.run_input(
            AgentInput(
                task=str(task).strip(),
                user_id=str(user_id).strip(),
                thread_id=str(thread_id).strip(),
                knowledge_response_mode=knowledge_response_mode,
            )
        )

    def run_reminder_candidate(
        self,
        candidate: ReminderCandidate,
        *,
        thread_id: str = "proactive-reminders",
    ) -> AgentRunResponse:
        return self.run_input(
            AgentInput(
                mode="reminder_candidate",
                task=(
                    f"评估办公健康提醒候选 {candidate.kind}。"
                    "请根据结构化证据决定立即提醒、延迟后重评估或抑制。"
                ),
                user_id=candidate.user_id,
                thread_id=thread_id,
                reminder_candidate=candidate,
            )
        )

    def run_input(self, agent_input: AgentInput) -> AgentRunResponse:
        task = agent_input.task
        user_id = agent_input.user_id
        thread_id = agent_input.thread_id
        trace_id = uuid4().hex
        started = time.perf_counter()
        self.memory.ensure_thread(user_id, thread_id, title=task[:80])
        user_message = self.repository.save_conversation_message(
            user_id,
            thread_id,
            "user",
            task,
            token_count=estimate_tokens(task),
            trace_id=trace_id,
        )
        execution_budget = build_execution_budget(agent_input.mode)
        initial: AgentGraphState = {
            "agent_input": agent_input.model_dump(mode="json"),
            "task": task,
            "user_id": user_id,
            "thread_id": thread_id,
            "user_message_id": user_message["message_id"],
            "knowledge_response_mode": agent_input.knowledge_response_mode,
            "trace_id": trace_id,
            "intent_bundle": {},
            "evidence_requirements": [],
            "evidence_report": {},
            "selected_tools": [],
            "tool_plan": [],
            "called_tool_specs": [],
            "called_fingerprints": [],
            "tool_observations": [],
            "latest_tool_observations": [],
            "tool_round": 0,
            "evidence_sufficient": False,
            "evidence_progress": EvidenceProgress().model_dump(mode="json"),
            "external_route": ExternalRouteDecision().model_dump(mode="json"),
            "local_evidence_decision": LocalEvidenceDecision().model_dump(mode="json"),
            "automatic_web_attempted": False,
            "automatic_web_batches": 0,
            "execution_budget": execution_budget.model_dump(mode="json"),
            "planner_decision": {},
            "planner_mode": "",
            "planner_runtime": "",
            "planner_error": "",
            "stop_reason": "",
            "effect_result": {},
            "conversation_context": {},
            "recalled_memories": [],
            "context_stats": {},
            "compressed": False,
            "observations": {},
            "trace": [],
        }
        with self._invoke_lock:
            self.tools.set_active_user(user_id)
            try:
                if self.checkpointer is None or isinstance(self.graph, _SequentialFallback):
                    state = self.graph.invoke(initial)
                else:
                    try:
                        state = self.graph.invoke(
                            initial,
                            config={
                                "configurable": {"thread_id": f"{user_id}\x1f{thread_id}"},
                                "recursion_limit": self.recursion_limit,
                            },
                        )
                    except GraphRecursionError:
                        state = _SequentialFallback(self).invoke(initial)
                        state["stop_reason"] = "graph_recursion_limit"
                        guard_event = self._trace(
                            "graph_guard",
                            status="graph_recursion_limit",
                            recursion_limit=self.recursion_limit,
                        )
                        prior_trace = list(state.get("trace", []))
                        state["trace"] = [*prior_trace, guard_event]
                        self.repository.save_trace_events(
                            trace_id,
                            self._structured_trace_events(
                                [guard_event],
                                start_sequence=len(prior_trace) + 1,
                            ),
                        )
            finally:
                self.tools.set_active_user(None)
        context = dict(state.get("context_stats", {}))
        final_budget = ExecutionBudget.model_validate(
            state.get("execution_budget") or execution_budget
        )
        context.update(
            {
                "recalled_memory_count": len(state.get("recalled_memories", [])),
                "tool_rounds": int(state.get("tool_round", 0)),
                "model_calls": final_budget.model_calls,
                "tool_calls": final_budget.tool_calls,
                "supersteps": final_budget.supersteps,
                "total_model_tokens": final_budget.total_tokens,
                "automatic_web_attempted": bool(
                    state.get("automatic_web_attempted", False)
                ),
                "automatic_web_batches": int(state.get("automatic_web_batches", 0)),
                "elapsed_ms": round((time.perf_counter() - started) * 1000),
                "compressed": bool(state.get("compressed", False)),
            }
        )
        decision_value = state.get("planner_decision") or None
        return AgentRunResponse(
            output=AgentFinalOutput.model_validate(state["output"]),
            trace=state["trace"],
            thread_id=thread_id,
            context=context,
            intent=IntentBundle.model_validate(state.get("intent_bundle") or parse_intent(task)),
            requirements=[
                EvidenceRequirement.model_validate(item)
                for item in state.get("evidence_requirements", [])
            ],
            evidence=EvidenceReport.model_validate(state.get("evidence_report") or {}),
            decision=(
                PlannerDecision.model_validate(decision_value)
                if decision_value
                else None
            ),
            stop_reason=(
                state.get("stop_reason")
                or AgentFinalOutput.model_validate(state["output"]).stop_reason
                or None
            ),
            execution_budget=final_budget,
        )

    def graph_mermaid(self) -> str:
        """Return a lightweight diagram even when LangGraph is not installed."""
        if StateGraph is None:
            return (
                "graph LR; A[load_context]-->B[parse_intent]-->C[recall_memory]"
                "-->D[budget_context]-->E{agent_plan}; E--call_tools-->F[agent_execute_tools]"
                "-->G[agent_assess_progress]; G--new_evidence-->E; E--final_action-->H[authorize_effect]"
                "-->I[reason]-->J[guardrail]-->K[write_memory]-->L[compact_context]-->M[persist_trace]"
            )
        return self.graph.get_graph().draw_mermaid()

    def proactive_reason(self, feature: FeatureEnvelope) -> str | None:
        thresholds = self.repository.get_thresholds()
        payload = feature.payload
        if feature.quality == "low" or feature.confidence < 0.4:
            return None
        if feature.sensor_kind == "ppg_vital":
            heart_rate = payload.get("heart_rate_bpm")
            if heart_rate is not None and heart_rate >= thresholds.ppg_alert_high_bpm:
                return "ppg_high"
            if heart_rate is not None and heart_rate <= thresholds.ppg_attention_low_bpm:
                return "ppg_low"
        if feature.sensor_kind == "environment":
            temperature = payload.get("temperature_c")
            humidity = payload.get("humidity_percent")
            if temperature is not None and not (
                thresholds.temperature_low_c <= temperature <= thresholds.temperature_high_c
            ):
                return "temperature"
            if humidity is not None and not (
                thresholds.humidity_low_percent <= humidity <= thresholds.humidity_high_percent
            ):
                return "humidity"
        # Posture uses the Agent-level continuous window in PostureReminderMonitor.
        # The camera's legacy alert flag is intentionally not a user-facing trigger.
        return None
