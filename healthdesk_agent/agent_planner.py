"""Model-directed planning over a constrained semantic-tool surface."""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any, Protocol

from pydantic import ValidationError

from .external_routing import ExternalRoutingPolicy
from .reasoner import JsonCompletionResult, OpenAICompatibleReasoner
from .schemas import (
    AgentInput,
    EvidenceProgress,
    ExecutionBudget,
    ExternalRouteDecision,
    IntentBundle,
    LocalEvidenceDecision,
    PlannerDecision,
    ResponseDraft,
    ToolObservation,
)


@dataclass(frozen=True, slots=True)
class PlannerInvocation:
    decision: PlannerDecision | None
    runtime: str
    elapsed_ms: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    error_type: str | None = None
    error: str | None = None

    @property
    def ok(self) -> bool:
        return self.decision is not None and self.error_type is None


class AgentPlanner(Protocol):
    @property
    def available(self) -> bool: ...

    def plan(
        self,
        agent_input: AgentInput,
        *,
        intent: IntentBundle,
        conversation_context: dict[str, Any],
        recalled_memories: list[dict[str, Any]],
        evidence: EvidenceProgress,
        observations: list[ToolObservation],
        tool_catalog: list[dict[str, Any]],
        budget: ExecutionBudget,
        external_route: ExternalRouteDecision | None = None,
        local_evidence: LocalEvidenceDecision | None = None,
    ) -> PlannerInvocation: ...


class OpenAICompatiblePlanner:
    _KNOWLEDGE_TOOLS = {
        "search_health_knowledge",
        "search_visual_knowledge",
        "describe_document_image",
        "answer_chart_question",
        "calibrate_chart_coordinates",
    }
    _PRIVATE_KEYS = {
        "ambient",
        "camera_path",
        "channels",
        "frame",
        "frame_path",
        "image_path",
        "raw_bytes",
        "raw_payload_hex",
        "raw_ppg",
    }

    def __init__(self, reasoner: OpenAICompatibleReasoner) -> None:
        self.reasoner = reasoner
        self.external_routing = ExternalRoutingPolicy()

    @property
    def available(self) -> bool:
        return self.reasoner.available

    @classmethod
    def _sanitize(cls, value: Any, *, depth: int = 0) -> Any:
        if depth > 8:
            return "[depth_limited]"
        if isinstance(value, dict):
            sanitized: dict[str, Any] = {}
            for key, item in value.items():
                normalized = str(key).lower()
                if normalized in cls._PRIVATE_KEYS or normalized.endswith("_path"):
                    continue
                sanitized[str(key)] = cls._sanitize(item, depth=depth + 1)
            return sanitized
        if isinstance(value, list):
            return [cls._sanitize(item, depth=depth + 1) for item in value[:80]]
        if isinstance(value, str):
            return value[:1200]
        return value

    @staticmethod
    def _compact_conversation(context: dict[str, Any]) -> dict[str, Any]:
        messages = [
            {
                "role": item.get("role"),
                "content": str(item.get("content") or "")[:500],
                "created_at": item.get("created_at"),
            }
            for item in list(context.get("recent_messages") or [])[-6:]
        ]
        return {
            "thread_summary": context.get("thread_summary") or {},
            "recent_messages": messages,
        }

    def build_context(
        self,
        agent_input: AgentInput,
        *,
        intent: IntentBundle,
        conversation_context: dict[str, Any],
        recalled_memories: list[dict[str, Any]],
        evidence: EvidenceProgress,
        observations: list[ToolObservation],
        tool_catalog: list[dict[str, Any]],
        budget: ExecutionBudget,
        external_route: ExternalRouteDecision | None = None,
        local_evidence: LocalEvidenceDecision | None = None,
    ) -> dict[str, Any]:
        external_route = external_route or self.external_routing.decide(
            agent_input.task, intent
        )
        local_evidence = local_evidence or LocalEvidenceDecision()
        pure_knowledge = bool(
            "knowledge_qa" in intent.intents
            and set(intent.intents) <= {"knowledge_qa", "explanation"}
            and not intent.context_dependent
        )
        external_task = external_route.mode in {"weather", "direct_web"}
        web_authorized = bool(
            external_route.mode == "direct_web"
            or (
                external_route.mode == "local_then_web"
                and external_route.web_fallback_allowed
                and local_evidence.status in {"review", "insufficient"}
            )
        )

        def tool_applies(item: dict[str, Any]) -> bool:
            if item.get("origin") != "mcp":
                return not external_task
            capability = item.get("capability")
            if capability == "weather":
                return external_route.mode == "weather"
            if capability in {"web_search", "generic_read_only"}:
                return web_authorized
            return False

        visible_observations = observations
        if pure_knowledge:
            visible_observations = [
                item
                for item in observations
                if item.tool_name in self._KNOWLEDGE_TOOLS
            ]
        if not getattr(self.reasoner, "remote_context_enabled", True):
            visible_observations = []
        else:
            visible_observations = [
                item
                for item in visible_observations
                if not (
                    item.tool_name == "query_health_summary"
                    and not getattr(self.reasoner, "remote_health_summary_enabled", True)
                )
                and not (
                    item.tool_name in self._KNOWLEDGE_TOOLS
                    and not getattr(self.reasoner, "remote_rag_enabled", True)
                )
            ]
        enabled_tools = [
            {
                "name": item["name"],
                "description": item["description"],
                "arguments_schema": item["arguments_schema"],
                "privacy": item["privacy"],
                "origin": item.get("origin", "local"),
                "capability": item.get("capability"),
            }
            for item in tool_catalog
            if item.get("planner_enabled")
            and item.get("effect") == "read_only"
            and getattr(self.reasoner, "remote_context_enabled", True)
            and tool_applies(item)
            and (
                not pure_knowledge
                or item.get("name") in self._KNOWLEDGE_TOOLS
                or (
                    web_authorized
                    and item.get("origin") == "mcp"
                    and item.get("capability") == "web_search"
                )
            )
            and not (
                item.get("name") == "query_health_summary"
                and not getattr(self.reasoner, "remote_health_summary_enabled", True)
            )
            and not (
                item.get("name") in self._KNOWLEDGE_TOOLS
                and not getattr(self.reasoner, "remote_rag_enabled", True)
            )
        ]
        payload = {
            "input": agent_input.model_dump(mode="json"),
            "intent_hint": intent.model_dump(mode="json"),
            "external_route": external_route.model_dump(mode="json"),
            "local_evidence": local_evidence.model_dump(mode="json"),
            "decision_schema": PlannerDecision.model_json_schema(),
            "conversation": (
                {"withheld": "external_public_request", "recent_messages": []}
                if external_task
                else self._compact_conversation(conversation_context)
                if getattr(self.reasoner, "remote_history_enabled", True)
                else {"withheld": "HDA_REMOTE_HISTORY_ENABLED=0", "recent_messages": []}
            ),
            "recalled_memories": [
                {
                    "kind": item.get("kind"),
                    "content": str(item.get("content") or "")[:500],
                    "created_at": item.get("created_at"),
                }
                for item in recalled_memories[:5]
            ] if (
                getattr(self.reasoner, "remote_history_enabled", True)
                and not external_task
            ) else [],
            "evidence_progress": evidence.model_dump(mode="json"),
            "observations": [item.model_dump(mode="json") for item in visible_observations[-12:]],
            "available_tools": enabled_tools,
            "budget": {
                "deadline_at": budget.deadline_at.isoformat(),
                "remaining_total_tokens": max(0, budget.max_total_tokens - budget.total_tokens),
                "max_input_tokens": budget.max_input_tokens_per_call,
                "model_calls": budget.model_calls,
                "tool_calls": budget.tool_calls,
            },
        }
        sanitized = self._sanitize(payload)
        while (
            self.reasoner._estimate_tokens(sanitized) > budget.max_input_tokens_per_call
            and sanitized["conversation"]["recent_messages"]
        ):
            sanitized["conversation"]["recent_messages"].pop(0)
        while (
            self.reasoner._estimate_tokens(sanitized) > budget.max_input_tokens_per_call
            and sanitized["recalled_memories"]
        ):
            sanitized["recalled_memories"].pop()
        while (
            self.reasoner._estimate_tokens(sanitized) > budget.max_input_tokens_per_call
            and len(sanitized["observations"]) > 1
        ):
            sanitized["observations"].pop(0)
        return sanitized

    @staticmethod
    def system_prompt() -> str:
        return (
            "你是 HealthDesk 的受约束 Agent Planner。根据当前任务、精简记忆、已有证据和工具目录，"
            "每次只选择一个下一步行动：call_tools、answer、clarify、refuse、notify_now、defer、suppress。"
            "只有证据缺口确实需要补充时才 call_tools，可在一批中选择最多四个互不重复的只读工具；"
            "不得调用目录外能力，不得把普通工具当作副作用执行器。"
            "用户请求只允许 answer、clarify、refuse 或 call_tools；提醒候选可在取证后选择 notify_now、defer 或 suppress。"
            "对提醒设置的修改，只在用户当前消息明确要求时，以 answer 加 reminder_policy_update effect 提议。"
            "不得索取或推断原始 PPG、摄像头帧、图像路径或诊断结论。历史指标不是当前测量。"
            "普通问候、身份介绍、能力说明和不需要外部证据的闲聊应直接 answer，不调用任何工具。"
            "只有回答确实需要健康知识或文档依据时才调用 search_health_knowledge；"
            "不要为普通聊天调用 RAG，也不要为知识问答读取无关的个人传感器。"
            "MCP 外部工具只能在 external_route 授权时使用；强时效公开信息可直接联网，"
            "健康知识优先本地知识库，仅在 local_evidence 为 review 或 insufficient 时允许网页补充。"
            "调用 MCP 时，参数只能来自当前消息，不得加入历史对话、长期记忆、用户画像、传感器值或本机路径。"
            "天气地点必须由当前消息明确给出；没有地点时直接 clarify。外部结果必须引用其中的网页链接和获取时间。"
            "健康知识的具体结论必须引用观察中给出的来源标识；证据不足时说明局限或澄清。"
            "不要输出思维过程。rationale_summary 只写简短、可审计的行动依据。"
            "payload 中的 decision_schema 是唯一输出合同；不要增加合同外字段。"
            "严格输出与该 JSON Schema 相符的单个 JSON 对象，不要 Markdown。"
        )

    @staticmethod
    def _external_observations(
        intent: IntentBundle,
        observations: list[ToolObservation],
    ) -> list[ToolObservation]:
        expected_kind = "weather" if "weather_query" in intent.intents else "web_search"
        matches: list[ToolObservation] = []
        for observation in observations:
            result = observation.result
            if (
                observation.origin == "mcp"
                and observation.status == "ok"
                and isinstance(result, dict)
                and (
                    result.get("kind") == expected_kind
                    or (expected_kind == "web_search" and result.get("kind") == "generic")
                )
            ):
                matches.append(observation)
        return matches

    def _plan_external_answer(
        self,
        agent_input: AgentInput,
        observations: list[ToolObservation],
        budget: ExecutionBudget,
    ) -> PlannerInvocation:
        results = [dict(observation.result) for observation in observations]
        sources = list(
            dict.fromkeys(
                str(value)
                for result in results
                for value in list(result.get("sources") or [])
            )
        )[:20]
        evidence = [
            {
                "kind": result.get("kind"),
                "data": result.get("data"),
                "sources": [str(value) for value in list(result.get("sources") or [])[:20]],
                "retrieved_at": result.get("retrieved_at"),
                "limitations": result.get("limitations") or [],
            }
            for result in results
        ]
        payload = self._sanitize(
            {
                "task": agent_input.task,
                "external_evidence": evidence,
                "response_schema": ResponseDraft.model_json_schema(),
            }
        )
        completion = self.reasoner.complete_json(
            system_prompt=(
                "你是 HealthDesk 的外部信息整理器。只依据 external_evidence 中的一项或多项证据回答当前问题，"
                "不得补造数值、来源或时间。将服务商原始格式改写成简洁自然的中文，"
                "不要复制标题、分隔线或大段原文。天气回答先给结论和关键指标，再给最多两条建议；"
                "涉及多个地点时逐一概括并做简短对比，不得遗漏已有地点；"
                "网页搜索回答综合前五条结果，并保留可验证链接。sources 只能使用证据中的值。"
                "严格输出符合 response_schema 的 JSON 对象，不要 Markdown，也不要思维过程。"
            ),
            payload=payload,
            deadline_at=budget.deadline_at,
            temperature=0.1,
        )
        if not completion.ok:
            return PlannerInvocation(
                decision=None,
                runtime=completion.runtime,
                elapsed_ms=completion.elapsed_ms,
                input_tokens=completion.input_tokens,
                output_tokens=completion.output_tokens,
                error_type=completion.error_type,
                error=completion.error,
            )
        try:
            response = ResponseDraft.model_validate(completion.content)
            allowed_sources = set(sources)
            verified_sources = [
                source for source in response.sources if source in allowed_sources
            ]
            response = response.model_copy(
                update={"sources": verified_sources or sources}
            )
            decision = PlannerDecision(
                action="answer",
                response=response,
                rationale_summary="已基于外部只读工具证据完成简洁整理。",
                confidence=0.8 if sources else 0.65,
            )
        except ValidationError as exc:
            return PlannerInvocation(
                decision=None,
                runtime=completion.runtime,
                elapsed_ms=completion.elapsed_ms,
                input_tokens=completion.input_tokens,
                output_tokens=completion.output_tokens,
                error_type="planner_schema_error",
                error=str(exc)[:500],
            )
        return PlannerInvocation(
            decision=decision,
            runtime=completion.runtime,
            elapsed_ms=completion.elapsed_ms,
            input_tokens=completion.input_tokens,
            output_tokens=completion.output_tokens,
        )

    def plan(
        self,
        agent_input: AgentInput,
        *,
        intent: IntentBundle,
        conversation_context: dict[str, Any],
        recalled_memories: list[dict[str, Any]],
        evidence: EvidenceProgress,
        observations: list[ToolObservation],
        tool_catalog: list[dict[str, Any]],
        budget: ExecutionBudget,
        external_route: ExternalRouteDecision | None = None,
        local_evidence: LocalEvidenceDecision | None = None,
    ) -> PlannerInvocation:
        external = self._external_observations(intent, observations)
        if external:
            return self._plan_external_answer(agent_input, external, budget)
        payload = self.build_context(
            agent_input,
            intent=intent,
            conversation_context=conversation_context,
            recalled_memories=recalled_memories,
            evidence=evidence,
            observations=observations,
            tool_catalog=tool_catalog,
            budget=budget,
            external_route=external_route,
            local_evidence=local_evidence,
        )
        completion: JsonCompletionResult = self.reasoner.complete_json(
            system_prompt=self.system_prompt(),
            payload=payload,
            deadline_at=budget.deadline_at,
            temperature=0.1,
        )
        if not completion.ok:
            return PlannerInvocation(
                decision=None,
                runtime=completion.runtime,
                elapsed_ms=completion.elapsed_ms,
                input_tokens=completion.input_tokens,
                output_tokens=completion.output_tokens,
                error_type=completion.error_type,
                error=completion.error,
            )
        try:
            decision = PlannerDecision.model_validate(completion.content)
        except ValidationError as exc:
            return PlannerInvocation(
                decision=None,
                runtime=completion.runtime,
                elapsed_ms=completion.elapsed_ms,
                input_tokens=completion.input_tokens,
                output_tokens=completion.output_tokens,
                error_type="planner_schema_error",
                error=str(exc)[:500],
            )
        return PlannerInvocation(
            decision=decision,
            runtime=completion.runtime,
            elapsed_ms=completion.elapsed_ms,
            input_tokens=completion.input_tokens,
            output_tokens=completion.output_tokens,
        )


def context_fingerprint(payload: dict[str, Any]) -> str:
    """Stable helper used by evaluation fixtures without exposing the payload."""

    import hashlib

    serialized = json.dumps(payload, ensure_ascii=False, sort_keys=True, default=str)
    return hashlib.sha256(serialized.encode("utf-8")).hexdigest()
