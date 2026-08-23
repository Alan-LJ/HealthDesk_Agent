"""Auditable single-Agent workflow built with LangGraph.

Sensor interpretation stays deterministic.  The optional language model only
rewrites an already validated analysis into Xiao Ling's concise companion tone.
"""

from __future__ import annotations

import json
import os
import sqlite3
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, TypedDict
from uuid import uuid4

from .memory import ConversationMemoryManager, estimate_tokens
from .reasoner import OpenAICompatibleReasoner
from .repository import AgentRepository
from .schemas import AgentFinalOutput, AgentRunResponse, FeatureEnvelope
from .tools import HealthDeskTools
from .user_profile import load_active_profile, personalize_text

try:  # The fallback keeps core tests and offline setup usable before installation.
    from langgraph.graph import END, START, StateGraph
except ImportError:  # pragma: no cover - exercised only in incomplete environments
    END = START = StateGraph = None

try:  # SQLite checkpointing is optional only for incomplete/offline installations.
    from langgraph.checkpoint.sqlite import SqliteSaver
except ImportError:  # pragma: no cover
    SqliteSaver = None


class AgentGraphState(TypedDict, total=False):
    task: str
    user_id: str
    thread_id: str
    user_message_id: str
    knowledge_response_mode: str
    trace_id: str
    selected_tools: list[str]
    tool_plan: list[dict[str, Any]]
    called_tool_specs: list[str]
    tool_round: int
    max_tool_rounds: int
    evidence_sufficient: bool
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
    """A compact, explainable graph: context -> tools -> reason -> guard -> trace."""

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
        checkpoint_path: str | Path | None = None,
    ) -> None:
        self.repository = repository
        self.tools = tools or HealthDeskTools(repository)
        self.reasoner = reasoner or OpenAICompatibleReasoner()
        self.memory = ConversationMemoryManager(repository)
        self.max_tool_rounds = max(
            1,
            min(int(os.getenv("HDA_AGENT_MAX_TOOL_ROUNDS", "2")), 3),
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
        builder.add_node("recall_memory", self._recall_memory_node)
        builder.add_node("budget_context", self._budget_context_node)
        builder.add_node("execute_tools", self._execute_tools_node)
        builder.add_node("assess_evidence", self._assess_evidence_node)
        builder.add_node("reason", self._reason_node)
        builder.add_node("guardrail", self._guardrail_node)
        builder.add_node("write_memory", self._write_memory_node)
        builder.add_node("compact_context", self._compact_context_node)
        builder.add_node("persist_trace", self._persist_node)
        builder.add_edge(START, "load_context")
        builder.add_edge("load_context", "recall_memory")
        builder.add_edge("recall_memory", "budget_context")
        builder.add_edge("budget_context", "execute_tools")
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

    def _route_tools(self, task: str) -> list[str]:
        lowered = task.lower()
        if any(
            word in lowered
            for word in ("传感器状态", "设备状态", "连接状态", "离线", "sensor status")
        ):
            return ["get_sensor_health", "analyze_current_health"]

        selected = ["get_health_snapshot"]
        if any(word in lowered for word in ("心率", "ppg", "hrv", "rmssd", "heart rate", "rr")):
            selected.append("get_ppg_state")
        if any(
            word in lowered
            for word in ("环境", "温度", "湿度", "environment", "temperature", "humidity")
        ):
            selected.append("get_environment_state")
        if any(
            word in lowered
            for word in (
                "坐姿",
                "体态",
                "姿势",
                "离屏",
                "视距",
                "屏幕距离",
                "posture",
                "slouch",
                "screen distance",
            )
        ):
            selected.append("get_posture_state")
        selected.append("analyze_current_health")
        if (
            (self.tools.knowledge and self.tools.knowledge.ready)
            or self._is_knowledge_question(task)
            or "检索主题：" in task
        ):
            selected.append("search_health_knowledge")
        return list(dict.fromkeys(selected))

    @staticmethod
    def _is_knowledge_question(task: str) -> bool:
        lowered = task.lower()
        if any(
            token in lowered
            for token in (
                "当前", "我的", "传感器状态", "检测状态", "立即分析",
                "趋势", "历史", "过去", "变化", "最近", "last hour", "trend",
            )
        ):
            return False
        return any(
            token in lowered
            for token in (
                "什么", "为什么", "如何", "多少", "标准", "指南", "依据", "解释",
                "what", "why", "how", "guideline", "recommend", "?", "？",
            )
        )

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
        selected = self._route_tools(state["task"])
        context = self.memory.recent_context(state["user_id"], state["thread_id"])
        return {
            "selected_tools": selected,
            "tool_plan": [{"name": name, "arguments": {}} for name in selected],
            "conversation_context": context,
            "trace": [
                self._trace(
                    "load_context",
                    user_id=state["user_id"],
                    thread_id=state["thread_id"],
                    recent_messages=len(context.get("recent_messages", [])),
                    summary_loaded=bool(context.get("thread_summary")),
                ),
                self._trace("route_tools", tools=selected),
            ],
        }

    def _recall_memory_node(self, state: AgentGraphState) -> AgentGraphState:
        memories = self.memory.search_memories(state["user_id"], state["task"], limit=5)
        return {
            "recalled_memories": memories,
            "trace": [
                *state.get("trace", []),
                self._trace(
                    "recall_memory",
                    count=len(memories),
                    memory_ids=[item["memory_id"] for item in memories],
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
        lowered = task.lower().strip()
        return len(lowered) <= 16 or any(
            token in lowered
            for token in (
                "它", "这个", "那个", "继续", "还有", "前面", "刚才", "为什么",
                "然后呢", "what about", "that", "continue",
            )
        )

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

    def _call_tool(
        self,
        name: str,
        arguments: dict[str, Any],
        state: AgentGraphState,
        observations: dict[str, Any],
    ) -> Any:
        if name == "analyze_current_health":
            return self.tools.call(name, task=state["task"])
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
            if risk_terms or self._is_knowledge_question(state["task"]):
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
        return self.tools.call(name, **arguments)

    def _execute_tools_node(self, state: AgentGraphState) -> AgentGraphState:
        observations: dict[str, Any] = dict(state.get("observations", {}))
        trace = list(state.get("trace", []))
        called = list(state.get("called_tool_specs", []))
        selected = list(state.get("selected_tools", []))
        round_number = int(state.get("tool_round", 0)) + 1
        for spec in state.get("tool_plan", []):
            name = str(spec["name"])
            arguments = dict(spec.get("arguments") or {})
            spec_key = self._tool_spec_key(name, arguments)
            if spec_key in called:
                trace.append(self._trace("tool", tool=name, round=round_number, status="skipped_duplicate"))
                continue
            try:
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
                observations[name] = {"error": str(exc), "arguments": arguments}
                status = "error"
            called.append(spec_key)
            if name not in selected:
                selected.append(name)
            trace.append(
                self._trace(
                    "tool",
                    tool=name,
                    arguments=arguments,
                    round=round_number,
                    status=status,
                )
            )
        return {
            "observations": observations,
            "selected_tools": selected,
            "called_tool_specs": called,
            "tool_round": round_number,
            "tool_plan": [],
            "trace": trace,
        }

    @staticmethod
    def _history_metrics(task: str) -> list[str]:
        lowered = task.lower()
        metrics: list[str] = []
        mapping = {
            "heart_rate_bpm": ("心率", "heart rate", "bpm"),
            "rmssd_ms": ("rmssd", "hrv"),
            "temperature_c": ("温度", "temperature"),
            "humidity_percent": ("湿度", "humidity"),
            "posture_score": ("坐姿", "体态", "posture"),
            "screen_distance_cm": ("离屏", "视距", "屏幕距离", "screen distance"),
        }
        for metric, tokens in mapping.items():
            if any(token in lowered for token in tokens):
                metrics.append(metric)
        return metrics or ["heart_rate_bpm"]

    def _assess_evidence_node(self, state: AgentGraphState) -> AgentGraphState:
        plan: list[dict[str, Any]] = []
        reason = "sufficient"
        round_number = int(state.get("tool_round", 0))
        if round_number < int(state.get("max_tool_rounds", self.max_tool_rounds)):
            lowered = state["task"].lower()
            trend_intent = any(
                token in lowered
                for token in ("趋势", "历史", "过去", "变化", "最近", "trend", "history")
            )
            history_called = any(
                '\"name\":\"query_metric_history\"' in key
                for key in state.get("called_tool_specs", [])
            )
            if trend_intent and not history_called:
                plan.extend(
                    {
                        "name": "query_metric_history",
                        "arguments": {"metric": metric, "hours": 1.0, "limit": 300},
                    }
                    for metric in self._history_metrics(state["task"])
                )
                reason = "metric_history_required"

            knowledge = state.get("observations", {}).get("search_health_knowledge") or {}
            contextual = self._contextual_task(state)
            contextual_key = self._tool_spec_key(
                "search_health_knowledge",
                {"query": contextual, "top_k": 5},
            )
            if (
                not plan
                and self._is_knowledge_question(state["task"])
                and not list(knowledge.get("hits") or [])
                and contextual != state["task"]
                and contextual_key not in state.get("called_tool_specs", [])
            ):
                plan.append(
                    {
                        "name": "search_health_knowledge",
                        "arguments": {"query": contextual, "top_k": 5},
                    }
                )
                reason = "contextual_knowledge_retry"
        sufficient = not plan
        return {
            "tool_plan": plan,
            "evidence_sufficient": sufficient,
            "trace": [
                *state.get("trace", []),
                self._trace(
                    "assess_evidence",
                    sufficient=sufficient,
                    reason=reason,
                    next_tools=[item["name"] for item in plan],
                    round=round_number,
                ),
            ],
        }

    @staticmethod
    def _evidence_route(state: AgentGraphState) -> str:
        return "reason" if state.get("evidence_sufficient", True) else "continue"

    @staticmethod
    def _history_summary(history: dict[str, Any]) -> str:
        labels = {
            "heart_rate_bpm": ("心率", "BPM"),
            "rmssd_ms": ("RMSSD", "ms"),
            "temperature_c": ("温度", "°C"),
            "humidity_percent": ("相对湿度", "%RH"),
            "posture_score": ("坐姿评分", "分"),
            "screen_distance_cm": ("屏幕距离", "cm"),
        }
        parts: list[str] = []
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
                f"最近 1 小时{label}共 {len(values)} 个有效点，"
                f"范围 {min(values):.1f}～{max(values):.1f} {unit}，"
                f"最新 {newest:.1f} {unit}，{direction}"
            )
        return "；".join(parts)

    def _budget_knowledge(
        self,
        knowledge: dict[str, Any] | None,
    ) -> tuple[dict[str, Any] | None, int]:
        if not knowledge:
            return knowledge, 0
        remaining = self.memory.budget.rag_visual_evidence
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
        return result, self.memory.budget.rag_visual_evidence - remaining

    def _reason_node(self, state: AgentGraphState) -> AgentGraphState:
        analysis = dict(state["observations"]["analyze_current_health"])
        history_summary = self._history_summary(
            dict(state["observations"].get("query_metric_history") or {})
        )
        if history_summary:
            analysis["summary"] = history_summary + "。"
            analysis["sources"] = list(
                dict.fromkeys([*analysis.get("sources", []), "local_metric_history:1h"])
            )
        knowledge, rag_tokens = self._budget_knowledge(
            state["observations"].get("search_health_knowledge")
        )
        hits = list((knowledge or {}).get("hits") or [])
        if hits:
            analysis["sources"] = list(
                dict.fromkeys([*analysis.get("sources", []), *(hit["citation"] for hit in hits)])
            )
        if hits and self._is_knowledge_question(state["task"]):
            analysis.update(
                {
                    "task_type": "knowledge_qa",
                    "risk_tags": [],
                    "summary": "已从本地知识库检索到相关资料。",
                    "recommendations": [],
                    "confidence": min(0.9, 0.55 + float(hits[0].get("score", 0.0)) / 4),
                    "sources": list(dict.fromkeys(hit["citation"] for hit in hits)),
                    "pet_action": {
                        "emotion": "happy",
                        "animation": "wave",
                        "message": "我查到有出处的资料啦。",
                        "priority": 1,
                        "interruptible": True,
                        "reason": "knowledge_qa",
                    },
                }
            )
        elif self._is_knowledge_question(state["task"]):
            analysis.update(
                {
                    "task_type": "knowledge_qa",
                    "risk_tags": [],
                    "summary": "本地知识库暂未检索到足够相关的资料，我先不凭空回答。",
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
        return {
            "analysis": refined,
            "runtime_name": runtime_name,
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
        result["guardrail_notice"] = "仅用于办公健康趋势参考，不用于医疗诊断。"
        result["orchestration"] = "langgraph" if StateGraph is not None else "sequential_fallback"
        result["stop"] = True
        return result

    def _guardrail_node(self, state: AgentGraphState) -> AgentGraphState:
        return {
            "guarded": self._guardrail(state["analysis"], state["task"]),
            "trace": [
                *state.get("trace", []),
                self._trace("guardrail", status="passed"),
            ],
        }

    def _write_memory_node(self, state: AgentGraphState) -> AgentGraphState:
        guarded = state["guarded"]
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
            },
        )
        memories = self.memory.extract_explicit_memories(
            state["user_id"],
            state["thread_id"],
            state["user_message_id"],
            state["task"],
        )
        return {
            "assistant_message_id": assistant["message_id"],
            "extracted_memory_ids": [item["memory_id"] for item in memories],
            "trace": [
                *state.get("trace", []),
                self._trace(
                    "write_memory",
                    assistant_message_id=assistant["message_id"],
                    extracted_memory_ids=[item["memory_id"] for item in memories],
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
        return {"output": output.model_dump(mode="json"), "trace": trace}

    def run(
        self,
        task: str,
        user_id: str = "local-user",
        knowledge_response_mode: str = "llm_refine",
        thread_id: str = "default",
    ) -> AgentRunResponse:
        task = str(task).strip()
        user_id = str(user_id).strip()
        thread_id = str(thread_id).strip()
        if not task or not user_id or not thread_id:
            raise ValueError("task, user_id and thread_id are required")
        trace_id = uuid4().hex
        self.memory.ensure_thread(user_id, thread_id, title=task[:80])
        user_message = self.repository.save_conversation_message(
            user_id,
            thread_id,
            "user",
            task,
            token_count=estimate_tokens(task),
            trace_id=trace_id,
        )
        initial: AgentGraphState = {
            "task": task,
            "user_id": user_id,
            "thread_id": thread_id,
            "user_message_id": user_message["message_id"],
            "knowledge_response_mode": knowledge_response_mode,
            "trace_id": trace_id,
            "selected_tools": [],
            "tool_plan": [],
            "called_tool_specs": [],
            "tool_round": 0,
            "max_tool_rounds": self.max_tool_rounds,
            "evidence_sufficient": False,
            "conversation_context": {},
            "recalled_memories": [],
            "context_stats": {},
            "compressed": False,
            "observations": {},
            "trace": [],
        }
        with self._invoke_lock:
            if self.checkpointer is None or isinstance(self.graph, _SequentialFallback):
                state = self.graph.invoke(initial)
            else:
                state = self.graph.invoke(
                    initial,
                    config={"configurable": {"thread_id": f"{user_id}\x1f{thread_id}"}},
                )
        context = dict(state.get("context_stats", {}))
        context.update(
            {
                "recalled_memory_count": len(state.get("recalled_memories", [])),
                "tool_rounds": int(state.get("tool_round", 0)),
                "compressed": bool(state.get("compressed", False)),
            }
        )
        return AgentRunResponse(
            output=AgentFinalOutput.model_validate(state["output"]),
            trace=state["trace"],
            thread_id=thread_id,
            context=context,
        )

    def graph_mermaid(self) -> str:
        """Return a lightweight diagram even when LangGraph is not installed."""
        if StateGraph is None:
            return (
                "graph LR; A[load_context]-->B[recall_memory]-->C[budget_context]"
                "-->D[execute_tools]-->E{assess_evidence}; E--补充证据-->D;"
                "E--充分或到达上限-->F[reason]-->G[guardrail]-->H[write_memory]"
                "-->I[compact_context]-->J[persist_trace]"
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
