"""Auditable single-Agent workflow built with LangGraph.

Sensor interpretation stays deterministic.  The optional language model only
rewrites an already validated analysis into Xiao Ling's concise companion tone.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, TypedDict
from uuid import uuid4

from .reasoner import OpenAICompatibleReasoner
from .repository import AgentRepository
from .schemas import AgentFinalOutput, AgentRunResponse, FeatureEnvelope
from .tools import HealthDeskTools

try:  # The fallback keeps core tests and offline setup usable before installation.
    from langgraph.graph import END, START, StateGraph
except ImportError:  # pragma: no cover - exercised only in incomplete environments
    END = START = StateGraph = None


class AgentGraphState(TypedDict, total=False):
    task: str
    user_id: str
    trace_id: str
    selected_tools: list[str]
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
            self.runtime._execute_tools_node,
            self.runtime._reason_node,
            self.runtime._guardrail_node,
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
        "temperature_low": "办公环境温度偏低舒适度建议",
        "temperature_high": "办公环境温度偏高舒适度建议",
        "humidity_low": "办公环境相对湿度偏低建议",
        "humidity_high": "办公环境相对湿度偏高建议",
        "posture_bad": "办公坐姿调整和短时活动建议",
        "posture_attention": "办公坐姿调整建议",
    }

    def __init__(
        self,
        repository: AgentRepository,
        tools: HealthDeskTools | None = None,
        reasoner: OpenAICompatibleReasoner | None = None,
    ) -> None:
        self.repository = repository
        self.tools = tools or HealthDeskTools(repository)
        self.reasoner = reasoner or OpenAICompatibleReasoner()
        self.graph = self._build_graph()

    def _build_graph(self) -> Any:
        if StateGraph is None:
            return _SequentialFallback(self)
        builder = StateGraph(AgentGraphState)
        builder.add_node("load_context", self._load_context_node)
        builder.add_node("execute_tools", self._execute_tools_node)
        builder.add_node("reason", self._reason_node)
        builder.add_node("guardrail", self._guardrail_node)
        builder.add_node("persist_trace", self._persist_node)
        builder.add_edge(START, "load_context")
        builder.add_edge("load_context", "execute_tools")
        builder.add_edge("execute_tools", "reason")
        builder.add_edge("reason", "guardrail")
        builder.add_edge("guardrail", "persist_trace")
        builder.add_edge("persist_trace", END)
        return builder.compile()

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
        if any(word in lowered for word in ("坐姿", "体态", "姿势", "posture", "slouch")):
            selected.append("get_posture_state")
        selected.append("analyze_current_health")
        if self.tools.knowledge and self.tools.knowledge.ready:
            selected.append("search_health_knowledge")
        return list(dict.fromkeys(selected))

    @staticmethod
    def _is_knowledge_question(task: str) -> bool:
        lowered = task.lower()
        if any(token in lowered for token in ("当前", "我的", "传感器状态", "检测状态", "立即分析")):
            return False
        return any(
            token in lowered
            for token in (
                "什么", "为什么", "如何", "多少", "标准", "指南", "依据", "解释",
                "what", "why", "how", "guideline", "recommend", "?", "？",
            )
        )

    def _load_context_node(self, state: AgentGraphState) -> AgentGraphState:
        selected = self._route_tools(state["task"])
        return {
            "selected_tools": selected,
            "trace": [
                self._trace("load_context", user_id=state["user_id"]),
                self._trace("route_tools", tools=selected),
            ],
        }

    def _execute_tools_node(self, state: AgentGraphState) -> AgentGraphState:
        observations: dict[str, Any] = {}
        trace = list(state.get("trace", []))
        for name in state["selected_tools"]:
            if name == "analyze_current_health":
                observations[name] = self.tools.call(name, task=state["task"])
            elif name == "search_health_knowledge":
                analysis = observations.get("analyze_current_health", {})
                risk_terms = [
                    self._RISK_KNOWLEDGE_TERMS[tag]
                    for tag in analysis.get("risk_tags", [])
                    if tag in self._RISK_KNOWLEDGE_TERMS
                ]
                if risk_terms or self._is_knowledge_question(state["task"]):
                    query = " ".join([state["task"], *risk_terms]).strip()
                    observations[name] = self.tools.call(name, query=query, top_k=5)
                else:
                    observations[name] = {"query": state["task"], "retrieval_mode": "skipped", "hits": []}
            else:
                observations[name] = self.tools.call(name)
            trace.append(self._trace("tool", tool=name, status="ok"))
        return {"observations": observations, "trace": trace}

    def _reason_node(self, state: AgentGraphState) -> AgentGraphState:
        analysis = dict(state["observations"]["analyze_current_health"])
        knowledge = state["observations"].get("search_health_knowledge")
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
        refined, runtime_name = self.reasoner.refine(state["task"], analysis, knowledge)
        return {
            "analysis": refined,
            "runtime_name": runtime_name,
            "trace": [
                *state.get("trace", []),
                self._trace("reason", runtime=runtime_name),
            ],
        }

    def _guardrail(self, value: dict[str, Any]) -> dict[str, Any]:
        result = dict(value)
        text = str(result["summary"])
        for unsafe, replacement in self._UNSAFE_REPLACEMENTS.items():
            text = text.replace(unsafe, replacement)
        result["summary"] = text
        recommendations = []
        for item in result.get("recommendations", []):
            safe = str(item)
            for unsafe, replacement in self._UNSAFE_REPLACEMENTS.items():
                safe = safe.replace(unsafe, replacement)
            recommendations.append(safe)
        result["recommendations"] = recommendations[:8]
        pet = dict(result["pet_action"])
        for unsafe, replacement in self._UNSAFE_REPLACEMENTS.items():
            pet["message"] = str(pet["message"]).replace(unsafe, replacement)
        result["pet_action"] = pet
        result["guardrail_notice"] = "仅用于办公健康趋势参考，不用于医疗诊断。"
        result["orchestration"] = "langgraph" if StateGraph is not None else "sequential_fallback"
        result["stop"] = True
        return result

    def _guardrail_node(self, state: AgentGraphState) -> AgentGraphState:
        return {
            "guarded": self._guardrail(state["analysis"]),
            "trace": [
                *state.get("trace", []),
                self._trace("guardrail", status="passed"),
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

    def run(self, task: str, user_id: str = "local-user") -> AgentRunResponse:
        state = self.graph.invoke(
            {
                "task": task,
                "user_id": user_id,
                "trace_id": uuid4().hex,
            }
        )
        return AgentRunResponse(
            output=AgentFinalOutput.model_validate(state["output"]),
            trace=state["trace"],
        )

    def graph_mermaid(self) -> str:
        """Return a lightweight diagram even when LangGraph is not installed."""
        if StateGraph is None:
            return "graph LR; A[load_context]-->B[execute_tools]-->C[reason]-->D[guardrail]-->E[persist_trace]"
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
        if feature.sensor_kind == "posture" and payload.get("alert_triggered"):
            return "posture_bad"
        return None
