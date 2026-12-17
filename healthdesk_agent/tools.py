"""Semantic tools and deterministic office-health analysis.

The Agent sees compact derived features. Raw PPG samples and camera frames stay in
their local acquisition processes and are never forwarded to an LLM.
"""

from __future__ import annotations

import hashlib
import json
import threading
import time
from dataclasses import dataclass, field
from datetime import date
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any, Callable, Literal

from pydantic import Field

from .desktop_context import desktop_summary, activity_history
from .environment_policy import describe_environment_freshness
from .fusion import WellnessForecastService
from .health_summary import HealthSummaryQuery, HealthSummaryService
from .intent import analysis_task_type, parse_intent
from .repository import AgentRepository
from .user_profile import DEFAULT_PET_NAME
from .profile_graph import ProfileGraphProjector, ProfileGraphQueryService
from .schemas import (
    IntentBundle,
    AgentInput,
    MetricName,
    PlannedToolCall,
    ReminderPolicy,
    StrictModel,
    ToolObservation,
)

if TYPE_CHECKING:
    from .mcp.privacy import ExternalToolPrivacyGuard
    from .rag.service import HealthKnowledgeService


class NoToolArguments(StrictModel):
    pass


class DesktopHistoryArguments(StrictModel):
    days: int = Field(default=1, ge=1, le=7)


class WellnessForecastArguments(StrictModel):
    minutes: int = Field(default=15, ge=1, le=120)
    consume_alert: Literal[False] = False


class ReminderPolicyArguments(StrictModel):
    interval_minutes: int | None = Field(default=None, ge=1, le=480)
    enabled: bool | None = None
    grace_seconds: int | None = Field(default=None, ge=1, le=600)
    mute_proactive: bool | None = None


class MetricHistoryArguments(StrictModel):
    metric: MetricName
    hours: float = Field(default=1.0, gt=0, le=168)
    limit: int = Field(default=300, ge=1, le=2000)


class HealthSummaryArguments(StrictModel):
    period: Literal["day", "week", "month"] = "day"
    anchor_date: date | None = None
    metrics: list[MetricName] = Field(default_factory=list, max_length=6)


class KnowledgeSearchArguments(StrictModel):
    query: str = Field(min_length=1, max_length=1000)
    top_k: int = Field(default=5, ge=1, le=10)
    domains: list[str] | None = Field(default=None, max_length=8)
    source_ids: list[str] | None = Field(default=None, max_length=20)


class VisualSearchArguments(KnowledgeSearchArguments):
    minimum_score: float = Field(default=0.2, ge=0.0, le=1.0)


class VisualDescribeArguments(StrictModel):
    asset_ids: list[str] = Field(min_length=1, max_length=3)
    question: str = Field(default="", max_length=1000)
    allow_remote_processing: bool = False


class ChartQuestionArguments(VisualDescribeArguments):
    question: str = Field(min_length=1, max_length=1000)


class ChartCalibrationArguments(StrictModel):
    asset_id: str = Field(min_length=1, max_length=200)
    question: str = Field(default="", max_length=1000)
    target_x_values: list[float] | None = Field(default=None, max_length=80)
    max_points: int = Field(default=80, ge=1, le=200)


class CurrentHealthArguments(StrictModel):
    task: str = Field(default="", max_length=1000)


class ProfileGraphQueryArguments(StrictModel):
    query: str = Field(min_length=1, max_length=1000)
    depth: int = Field(default=2, ge=1, le=3)
    node_limit: int = Field(default=80, ge=1, le=200)
    edge_limit: int = Field(default=160, ge=1, le=400)


@dataclass(frozen=True, slots=True)
class ToolDefinition:
    name: str
    description: str
    handler: Callable[..., Any]
    arguments_model: type[StrictModel] = NoToolArguments
    effect: Literal["read_only", "side_effect"] = "read_only"
    timeout_seconds: float = 8.0
    privacy: Literal[
        "structured_local", "knowledge_asset", "external_public"
    ] = "structured_local"
    planner_enabled: bool = True
    origin: Literal["local", "mcp"] = "local"
    capability: str | None = None
    arguments_schema: dict[str, Any] | None = None
    argument_validator: Callable[[dict[str, Any]], dict[str, Any]] | None = None
    metadata: dict[str, str] = field(default_factory=dict)


class ToolRegistry:
    """Injectable semantic-tool registry with reversible registrations."""

    def __init__(self) -> None:
        self._definitions: dict[str, ToolDefinition] = {}
        self._lock = threading.RLock()

    def register(self, definition: ToolDefinition) -> Callable[[], None]:
        if not definition.name:
            raise ValueError("Tool name must not be empty")
        with self._lock:
            if definition.name in self._definitions:
                raise ValueError(f"Tool already registered: {definition.name}")
            self._definitions[definition.name] = definition

        def dispose() -> None:
            with self._lock:
                if self._definitions.get(definition.name) is definition:
                    self._definitions.pop(definition.name, None)

        return dispose

    def definitions(self) -> list[dict[str, Any]]:
        with self._lock:
            values = tuple(self._definitions.values())
        return [{"name": item.name, "description": item.description} for item in values]

    def manifests(self) -> list[dict[str, Any]]:
        with self._lock:
            values = tuple(self._definitions.values())
        return [
            {
                "name": item.name,
                "description": item.description,
                "arguments_schema": (
                    item.arguments_schema or item.arguments_model.model_json_schema()
                ),
                "effect": item.effect,
                "timeout_seconds": item.timeout_seconds,
                "privacy": item.privacy,
                "planner_enabled": item.planner_enabled,
                "origin": item.origin,
                "capability": item.capability,
                "metadata": dict(item.metadata),
            }
            for item in values
        ]

    def call(self, name: str, **arguments: Any) -> Any:
        with self._lock:
            definition = self._definitions.get(name)
        if definition is None:
            raise ValueError(f"Unknown tool: {name}")
        return definition.handler(**arguments)

    def names(self) -> tuple[str, ...]:
        with self._lock:
            return tuple(self._definitions)

    def definition(self, name: str) -> ToolDefinition | None:
        with self._lock:
            return self._definitions.get(name)

    def definitions_for_capability(self, capability: str) -> tuple[ToolDefinition, ...]:
        with self._lock:
            return tuple(
                item
                for item in self._definitions.values()
                if item.capability == capability and item.planner_enabled
            )


class ToolExecutor:
    """Validate and execute allowlisted read-only semantic tools."""

    _PRIVATE_KEYS = {
        "raw_payload_hex",
        "raw_bytes",
        "channels",
        "ambient",
        "camera_path",
        "frame_path",
        "image_path",
    }

    def __init__(self, registry: ToolRegistry) -> None:
        self.registry = registry

    @classmethod
    def _sanitize(cls, value: Any) -> Any:
        if isinstance(value, dict):
            return {
                str(key): cls._sanitize(item)
                for key, item in value.items()
                if str(key).lower() not in cls._PRIVATE_KEYS
            }
        if isinstance(value, list):
            return [cls._sanitize(item) for item in value[:500]]
        return value

    @staticmethod
    def fingerprint(name: str, arguments: dict[str, Any]) -> str:
        serialized = json.dumps(
            {"name": name, "arguments": arguments},
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
            default=str,
        )
        return hashlib.sha256(serialized.encode("utf-8")).hexdigest()

    @staticmethod
    def _evidence_id(name: str, digest: str, result: Any) -> str:
        serialized = json.dumps(result, ensure_ascii=False, sort_keys=True, default=str)
        result_digest = hashlib.sha256(serialized.encode("utf-8")).hexdigest()[:16]
        return f"{name}:{digest[:12]}:{result_digest}"

    def execute(
        self,
        calls: list[PlannedToolCall],
        *,
        agent_input: AgentInput | None = None,
        intent: IntentBundle | None = None,
        privacy_guard: "ExternalToolPrivacyGuard | None" = None,
    ) -> list[ToolObservation]:
        observations: list[ToolObservation] = []
        for call in calls:
            definition = self.registry.definition(call.name)
            digest = self.fingerprint(call.name, call.arguments)
            if definition is None or not definition.planner_enabled:
                observations.append(
                    ToolObservation(
                        call_id=call.call_id,
                        tool_name=call.name,
                        arguments_digest=digest,
                        status="blocked",
                        error_type="unknown_tool",
                        limitations=["tool_not_allowlisted"],
                    )
                )
                continue
            if definition.effect != "read_only":
                observations.append(
                    ToolObservation(
                        call_id=call.call_id,
                        tool_name=call.name,
                        arguments_digest=digest,
                        status="blocked",
                        error_type="side_effect_requires_authorization",
                        limitations=["side_effect_not_executable_as_tool"],
                        origin=definition.origin,
                        server_id=definition.metadata.get("server_id"),
                        remote_tool_name=definition.metadata.get("remote_name"),
                    )
                )
                continue
            try:
                if definition.argument_validator is not None:
                    arguments = definition.argument_validator(dict(call.arguments))
                else:
                    arguments = definition.arguments_model.model_validate(
                        call.arguments
                    ).model_dump(exclude_none=True)
            except Exception as exc:
                observations.append(
                    ToolObservation(
                        call_id=call.call_id,
                        tool_name=call.name,
                        arguments_digest=digest,
                        status="blocked",
                        error_type="invalid_arguments",
                        limitations=[str(exc)[:300]],
                        origin=definition.origin,
                        server_id=definition.metadata.get("server_id"),
                        remote_tool_name=definition.metadata.get("remote_name"),
                    )
                )
                continue
            audit_tags: list[str] = []
            if definition.privacy == "external_public":
                if agent_input is None or intent is None or privacy_guard is None:
                    observations.append(
                        ToolObservation(
                            call_id=call.call_id,
                            tool_name=call.name,
                            arguments_digest=digest,
                            status="blocked",
                            error_type="external_privacy_context_missing",
                            limitations=["external_privacy_gate_unavailable"],
                            origin=definition.origin,
                            server_id=definition.metadata.get("server_id"),
                            remote_tool_name=definition.metadata.get("remote_name"),
                        )
                    )
                    continue
                decision = privacy_guard.authorize(
                    capability=definition.capability,
                    arguments=arguments,
                    agent_input=agent_input,
                    intent=intent,
                )
                audit_tags = decision.audit_tags
                if not decision.allowed:
                    observations.append(
                        ToolObservation(
                            call_id=call.call_id,
                            tool_name=call.name,
                            arguments_digest=digest,
                            status="blocked",
                            error_type="privacy_blocked",
                            limitations=["external_query_blocked_by_privacy_policy"],
                            origin=definition.origin,
                            server_id=definition.metadata.get("server_id"),
                            remote_tool_name=definition.metadata.get("remote_name"),
                            audit_tags=audit_tags,
                        )
                    )
                    continue
                arguments = decision.arguments
            started = time.perf_counter()
            try:
                result = self._sanitize(definition.handler(**arguments))
                elapsed = round((time.perf_counter() - started) * 1000)
                status = "timeout" if elapsed > definition.timeout_seconds * 1000 else "ok"
                observation = ToolObservation(
                    call_id=call.call_id,
                    tool_name=call.name,
                    arguments_digest=digest,
                    status=status,
                    result=result,
                    evidence_ids=[self._evidence_id(call.name, digest, result)],
                    fresh=(not bool(result.get("stale"))) if isinstance(result, dict) and "stale" in result else None,
                    limitations=["tool_timeout_budget_exceeded"] if status == "timeout" else [],
                    elapsed_ms=elapsed,
                    origin=definition.origin,
                    server_id=definition.metadata.get("server_id"),
                    remote_tool_name=definition.metadata.get("remote_name"),
                    audit_tags=audit_tags,
                )
            except Exception as exc:
                elapsed = round((time.perf_counter() - started) * 1000)
                stable_error = str(
                    getattr(exc, "kind", None)
                    or ("timeout" if isinstance(exc, TimeoutError) else type(exc).__name__)
                )
                timed_out = stable_error == "timeout"
                if definition.privacy == "external_public":
                    limitation = f"external_tool_failure:{stable_error}"
                else:
                    limitation = str(exc)[:300]
                observation = ToolObservation(
                    call_id=call.call_id,
                    tool_name=call.name,
                    arguments_digest=digest,
                    status="timeout" if timed_out else "error",
                    error_type=stable_error,
                    limitations=[limitation],
                    elapsed_ms=elapsed,
                    origin=definition.origin,
                    server_id=definition.metadata.get("server_id"),
                    remote_tool_name=definition.metadata.get("remote_name"),
                    audit_tags=audit_tags,
                )
            observations.append(observation)
        return observations


class HealthDeskTools:
    """Expose a small set of health-domain tools, not one tool per BLE device."""

    def __init__(
        self,
        repository: AgentRepository,
        knowledge: "HealthKnowledgeService | None" = None,
        registry: ToolRegistry | None = None,
        wellness: WellnessForecastService | None = None,
        *,
        install_defaults: bool = True,
    ) -> None:
        self.repository = repository
        self.knowledge = knowledge
        self.wellness = wellness or WellnessForecastService(repository)
        self.health_summary = HealthSummaryService(repository)
        self.profile_graph_projector = ProfileGraphProjector(repository)
        self.profile_graph_query = ProfileGraphQueryService(
            repository, self.profile_graph_projector
        )
        self._agent_context = threading.local()
        self.registry = registry or ToolRegistry()
        self._registration_disposers: list[Callable[[], None]] = []
        defaults = {
            "get_desktop_context": ToolDefinition(
                "get_desktop_context",
                "按需查询本机前台类别、持续时间、近5分钟切换次数、独立会议状态和是否允许打扰。切换次数不代表分心或疲劳。",
                self.get_desktop_context,
            ),
            "get_desktop_activity_summary": ToolDefinition(
                "get_desktop_activity_summary",
                "查询含今天在内的1至7个自然日的本机分类活跃时长及会议时长。会议与前台可重叠，不能相加。无窗口或网页内容。",
                self.get_desktop_activity_summary,
                DesktopHistoryArguments,
            ),
            "get_health_snapshot": ToolDefinition(
                "get_health_snapshot",
                "获取最新的 Polar 派生生命体征、环境温湿度、本地坐姿、离屏距离和用户声明的活动上下文。",
                self.get_health_snapshot,
            ),
            "get_ppg_state": ToolDefinition(
                "get_ppg_state",
                "获取当前心率、RR/RMSSD 可用性、PPG 模式和数据质量。",
                self.get_ppg_state,
            ),
            "get_environment_state": ToolDefinition(
                "get_environment_state",
                "获取当前温湿度、舒适区判断和数据新鲜度。",
                self.get_environment_state,
            ),
            "get_posture_state": ToolDefinition(
                "get_posture_state",
                "获取本地摄像头产生的坐姿评分、离屏距离、头部姿态和校准状态；不返回图像。",
                self.get_posture_state,
            ),
            "get_sensor_health": ToolDefinition(
                "get_sensor_health",
                "检查 Polar、温湿度和坐姿数据源的在线状态、新鲜度与质量。",
                self.get_sensor_health,
            ),
            "get_wellness_forecast": ToolDefinition(
                "get_wellness_forecast",
                "基于最近融合窗口返回肌肉骨骼、视觉、热舒适、生理负荷和综合休息优先级；数据不足时明确返回 unknown。",
                self.get_wellness_forecast,
                WellnessForecastArguments,
            ),
            "get_reminder_policy": ToolDefinition(
                "get_reminder_policy",
                "读取当前工作状态下的定时活动提醒间隔、启用状态和主动提醒静音状态。",
                self.get_reminder_policy,
            ),
            "set_reminder_policy": ToolDefinition(
                "set_reminder_policy",
                "以结构化参数更新工作状态定时活动提醒；修改会持久化并同步到桌宠。",
                self.set_reminder_policy,
                ReminderPolicyArguments,
                "side_effect",
            ),
            "query_metric_history": ToolDefinition(
                "query_metric_history",
                "查询心率、RMSSD、温度、湿度、坐姿评分或离屏距离的短期结构化历史。",
                self.query_metric_history,
                MetricHistoryArguments,
            ),
            "query_health_summary": ToolDefinition(
                "query_health_summary",
                "按日、周或月读取有界健康趋势、数据覆盖率、质量和提醒记录；不返回完整原始事件。",
                self.query_health_summary,
                HealthSummaryArguments,
            ),
            "query_profile_graph": ToolDefinition(
                "query_profile_graph",
                "按需查询当前用户已确认的偏好、经历、健康约束及其有限关系路径。",
                self.query_profile_graph,
                ProfileGraphQueryArguments,
                "read_only",
                8.0,
                "structured_local",
            ),
            "analyze_current_health": ToolDefinition(
                "analyze_current_health",
                f"基于本地阈值汇总当前办公健康状态，并为{DEFAULT_PET_NAME}生成安全的动作。",
                self.analyze_current_health,
                CurrentHealthArguments,
            ),
            "search_health_knowledge": ToolDefinition(
                "search_health_knowledge",
                "检索本地权威健康、环境、身体活动、心理健康和 Polar/BLE 协议资料，返回带页码的证据。",
                self.search_health_knowledge,
                KnowledgeSearchArguments,
            ),
            "search_visual_knowledge": ToolDefinition(
                "search_visual_knowledge",
                "独立检索知识库构建期提取的图片、表格和图表资产，返回页码、相邻文本和处理状态；不读取摄像头帧。",
                self.search_visual_knowledge,
                VisualSearchArguments,
                "read_only",
                12.0,
                "knowledge_asset",
            ),
            "describe_document_image": ToolDefinition(
                "describe_document_image",
                "对已检索到的 1～3 张文档图片做隐私门控的视觉描述；仅在明确启用远程视觉处理时调用模型 API。",
                self.describe_document_image,
                VisualDescribeArguments,
                "read_only",
                20.0,
                "knowledge_asset",
            ),
            "answer_chart_question": ToolDefinition(
                "answer_chart_question",
                "对已检索到的图表识别标题、图例、坐标轴、单位、系列和趋势；精确曲线数值仍要求 OCR 与坐标标定。",
                self.answer_chart_question,
                ChartQuestionArguments,
                "read_only",
                20.0,
                "knowledge_asset",
            ),
            "calibrate_chart_coordinates": ToolDefinition(
                "calibrate_chart_coordinates",
                "对已检索到的单张文档折线图做本地带框 OCR、线性坐标轴标定和 OpenCV 曲线取点；质量门控不通过时不返回数值。",
                self.calibrate_chart_coordinates,
                ChartCalibrationArguments,
                "read_only",
                20.0,
                "knowledge_asset",
            ),
        }
        if install_defaults:
            try:
                for definition in defaults.values():
                    self._registration_disposers.append(self.registry.register(definition))
            except Exception:
                while self._registration_disposers:
                    self._registration_disposers.pop()()
                raise

    def definitions(self) -> list[dict[str, Any]]:
        return self.registry.definitions()

    def planner_definitions(self) -> list[dict[str, Any]]:
        return self.registry.manifests()

    def call(self, name: str, **arguments: Any) -> Any:
        return self.registry.call(name, **arguments)

    def close(self) -> None:
        """Undo registrations owned by this tool facade."""

        while self._registration_disposers:
            self._registration_disposers.pop()()

    def get_desktop_context(self):
        return desktop_summary(self.repository)

    def get_desktop_activity_summary(self, days: int = 1):
        return activity_history(self.repository, days)

    def query_profile_graph(
        self,
        query: str,
        depth: int = 2,
        node_limit: int = 80,
        edge_limit: int = 160,
    ) -> dict[str, Any]:
        user_id = str(getattr(self._agent_context, "user_id", "local-user"))
        return self.profile_graph_query.query(
            user_id,
            query,
            depth=depth,
            node_limit=node_limit,
            edge_limit=edge_limit,
        ).model_dump(mode="json")

    def set_active_user(self, user_id: str | None) -> None:
        if user_id:
            self._agent_context.user_id = str(user_id)
        elif hasattr(self._agent_context, "user_id"):
            del self._agent_context.user_id

    @staticmethod
    def _age_seconds(feature: dict[str, Any] | None) -> float | None:
        if not feature:
            return None
        observed = datetime.fromisoformat(str(feature["observed_at"]).replace("Z", "+00:00"))
        if observed.tzinfo is None:
            observed = observed.replace(tzinfo=timezone.utc)
        return max(0.0, (datetime.now(timezone.utc) - observed).total_seconds())

    def _decorate(
        self, feature: dict[str, Any] | None, stale_after: int
    ) -> dict[str, Any] | None:
        if not feature:
            return None
        value = dict(feature)
        value["age_seconds"] = self._age_seconds(feature)
        value["stale"] = value["age_seconds"] is None or value["age_seconds"] > stale_after
        return value

    def get_health_snapshot(self) -> dict[str, Any]:
        thresholds = self.repository.get_thresholds()
        ppg = self._decorate(
            self.repository.latest("ppg_vital"), thresholds.ppg_stale_after_sec
        )
        environment = describe_environment_freshness(
            self.repository.latest("environment"), thresholds
        )
        posture = self._decorate(
            self.repository.latest("posture"), thresholds.posture_stale_after_sec
        )
        activity_context = self._decorate(
            self.repository.latest("activity_context"),
            thresholds.activity_stale_after_sec,
        )
        if posture is not None and posture.get("payload", {}).get("score") is None:
            recent_scores = self.repository.metric_history(
                "posture_score", hours=1.0, limit=300
            )
            if recent_scores:
                latest_score = recent_scores[0]
                score_age = self._age_seconds(latest_score)
                # Preserve a score only across a brief landmark dropout. It is
                # explicitly labelled as historical and never treated as current.
                if (
                    score_age is not None
                    and score_age <= max(30, thresholds.posture_stale_after_sec * 2)
                ):
                    posture["last_valid_score"] = latest_score["value"]
                    posture["last_valid_score_at"] = latest_score["observed_at"]
                    posture["last_valid_score_age_seconds"] = score_age
        return {
            "generated_at": datetime.now(timezone.utc).isoformat(),
            "ppg_vital": ppg,
            "environment": environment,
            "posture": posture,
            "activity_context": activity_context,
            "capabilities": {
                "polar_ppg": True,
                "environment": True,
                "posture_assessment": True,
                "declared_activity_context": True,
                "continuous_work_duration": True,
                "explainable_wellness_forecast": True,
                "presence": False,
                "sitting_duration": False,
                "hydration": False,
                "rag": bool(self.knowledge and self.knowledge.ready),
                "vlm": False,
                "raw_ppg_forwarded_to_llm": False,
                "camera_frame_forwarded_to_agent": False,
                "raw_ppg_available_locally": bool(
                    ppg and ppg.get("payload", {}).get("raw_ppg_available")
                ),
            },
        }

    def get_ppg_state(self) -> dict[str, Any]:
        thresholds = self.repository.get_thresholds()
        value = self._decorate(
            self.repository.latest("ppg_vital"), thresholds.ppg_stale_after_sec
        )
        return {"available": value is not None, "feature": value}

    # Backward-compatible public name used by the first MVP tests and clients.
    get_ppg_trend = get_ppg_state

    def get_environment_state(self) -> dict[str, Any]:
        thresholds = self.repository.get_thresholds()
        value = describe_environment_freshness(
            self.repository.latest("environment"), thresholds
        )
        comfort = "unknown"
        reasons: list[str] = []
        if value and not value["stale"]:
            payload = value["payload"]
            temperature = payload.get("temperature_c")
            humidity = payload.get("humidity_percent")
            if temperature is not None:
                if temperature < thresholds.temperature_low_c:
                    reasons.append("temperature_low")
                elif temperature > thresholds.temperature_high_c:
                    reasons.append("temperature_high")
            if humidity is not None:
                if humidity < thresholds.humidity_low_percent:
                    reasons.append("humidity_low")
                elif humidity > thresholds.humidity_high_percent:
                    reasons.append("humidity_high")
            if temperature is not None or humidity is not None:
                comfort = "comfortable" if not reasons else "attention"
        return {
            "available": value is not None,
            "comfort": comfort,
            "reasons": reasons,
            "thresholds": {
                "temperature_c": [thresholds.temperature_low_c, thresholds.temperature_high_c],
                "humidity_percent": [
                    thresholds.humidity_low_percent,
                    thresholds.humidity_high_percent,
                ],
            },
            "feature": value,
        }

    def get_posture_state(self) -> dict[str, Any]:
        thresholds = self.repository.get_thresholds()
        value = self._decorate(
            self.repository.latest("posture"), thresholds.posture_stale_after_sec
        )
        return {
            "available": value is not None,
            "feature": value,
            "thresholds": {
                "attention_score": thresholds.posture_attention_score,
                "recovery_score": thresholds.posture_recovery_score,
                "reminder_score": thresholds.posture_reminder_score,
                "reminder_duration_sec": thresholds.posture_reminder_duration_sec,
                "screen_distance_attention_cm": thresholds.screen_distance_attention_cm,
            },
            "privacy": {
                "frame_retained": False,
                "frame_forwarded_to_agent": False,
            },
        }

    def get_sensor_health(self) -> dict[str, Any]:
        thresholds = self.repository.get_thresholds()
        stale_map = {
            "ppg_vital": thresholds.ppg_stale_after_sec,
            "environment": thresholds.environment_stale_after_sec,
            "posture": thresholds.posture_stale_after_sec,
            "sensor_health": thresholds.environment_stale_after_sec,
        }
        labels = {
            "ppg_vital": "Polar PPG",
            "environment": "环境温湿度",
            "posture": "本地坐姿评估",
        }
        current = self.repository.current_features()
        by_kind: dict[str, dict[str, Any]] = {}
        for feature in current:
            if feature["sensor_kind"] not in by_kind:
                by_kind[feature["sensor_kind"]] = feature
        sensors = []
        for sensor_kind in ("ppg_vital", "environment", "posture"):
            feature = by_kind.get(sensor_kind)
            decorated = (
                describe_environment_freshness(feature, thresholds)
                if sensor_kind == "environment"
                else self._decorate(feature, stale_map[sensor_kind])
            )
            measurement_mode = decorated.get("measurement_mode") if decorated else None
            sensors.append(
                {
                    "sensor_kind": sensor_kind,
                    "label": labels[sensor_kind],
                    "sensor_id": feature["sensor_id"] if feature else None,
                    "observed_at": feature["observed_at"] if feature else None,
                    "age_seconds": decorated["age_seconds"] if decorated else None,
                    "connected": bool(
                        decorated
                        and not decorated["stale"]
                        and measurement_mode != "point_measurement"
                    ),
                    "available_as_context": bool(decorated and not decorated["stale"]),
                    "measurement_mode": measurement_mode,
                    "quality": feature["quality"] if feature else "unknown",
                    "confidence": feature["confidence"] if feature else 0.0,
                }
            )
        return {
            "sensors": sensors,
            "connected_count": sum(1 for item in sensors if item["connected"]),
            "expected_count": len(sensors),
            "all_fresh": all(item["connected"] for item in sensors),
        }

    def get_wellness_forecast(
        self,
        minutes: int = 15,
        consume_alert: bool = False,
    ) -> dict[str, Any]:
        """Return explainable rules only; no trained probability is claimed."""

        return self.wellness.latest(
            minutes,
            consume_alert=consume_alert,
        ).model_dump(mode="json")

    def get_reminder_policy(self) -> dict[str, Any]:
        return self.repository.get_reminder_policy().model_dump(mode="json")

    def set_reminder_policy(
        self,
        interval_minutes: int | None = None,
        enabled: bool | None = None,
        grace_seconds: int | None = None,
        mute_proactive: bool | None = None,
    ) -> dict[str, Any]:
        current = self.repository.get_reminder_policy()
        values = current.model_dump()
        updates = {
            "interval_minutes": interval_minutes,
            "enabled": enabled,
            "grace_seconds": grace_seconds,
            "mute_proactive": mute_proactive,
        }
        values.update({key: value for key, value in updates.items() if value is not None})
        values["source"] = "agent"
        values["updated_at"] = datetime.now(timezone.utc)
        policy = ReminderPolicy.model_validate(values)
        self.repository.set_reminder_policy(policy)
        return policy.model_dump(mode="json")

    def query_metric_history(
        self, metric: str, hours: float = 1.0, limit: int = 300
    ) -> list[dict[str, Any]]:
        return self.repository.metric_history(metric, hours, limit)

    def query_health_summary(
        self,
        period: str = "day",
        anchor_date: date | None = None,
        metrics: list[MetricName] | None = None,
    ) -> dict[str, Any]:
        query = HealthSummaryQuery(
            period=period,
            anchor_date=anchor_date,
            metrics=metrics or [],
        )
        return self.health_summary.query(query).model_dump(mode="json")

    def search_health_knowledge(
        self,
        query: str,
        top_k: int = 5,
        domains: list[str] | None = None,
        source_ids: list[str] | None = None,
    ) -> dict[str, Any]:
        if not self.knowledge or not self.knowledge.ready:
            return {
                "query": query,
                "retrieval_mode": "unavailable",
                "hits": [],
                "safety_notice": "本地知识库尚未构建。",
            }
        lowered = query.lower()
        device_query = any(
            token in lowered
            for token in (
                "ppi",
                "ble",
                "gatt",
                "0x2a37",
                "协议",
                "字段",
                "编码",
                "characteristic",
                "sdk mode",
            )
        )
        return self.knowledge.search(
            query,
            top_k=top_k,
            domains=domains,
            source_ids=source_ids,
            audience="developer" if device_query else "health",
        )

    def search_visual_knowledge(
        self,
        query: str,
        top_k: int = 5,
        domains: list[str] | None = None,
        source_ids: list[str] | None = None,
        minimum_score: float = 0.2,
    ) -> dict[str, Any]:
        if not self.knowledge or not self.knowledge.ready:
            return {
                "query": query,
                "retrieval_mode": "unavailable",
                "hits": [],
                "vlm_ready": False,
                "remote_processing_enabled": False,
                "privacy_notice": "本地知识库尚未构建。",
            }
        return self.knowledge.search_visual(
            query,
            top_k=top_k,
            domains=domains,
            source_ids=source_ids,
            minimum_score=minimum_score,
        )

    def describe_document_image(
        self,
        asset_ids: list[str],
        question: str = "",
        allow_remote_processing: bool = False,
    ) -> dict[str, Any]:
        if not self.knowledge or not self.knowledge.ready:
            return {
                "status": "asset_unavailable",
                "mode": "describe",
                "asset_ids": asset_ids,
                "limitations": ["knowledge_database_unavailable"],
            }
        return self.knowledge.describe_document_image(
            asset_ids,
            question,
            allow_remote_processing,
        )

    def answer_chart_question(
        self,
        asset_ids: list[str],
        question: str,
        allow_remote_processing: bool = False,
    ) -> dict[str, Any]:
        if not self.knowledge or not self.knowledge.ready:
            return {
                "status": "asset_unavailable",
                "mode": "chart",
                "asset_ids": asset_ids,
                "limitations": ["knowledge_database_unavailable"],
            }
        return self.knowledge.answer_chart_question(
            asset_ids,
            question,
            allow_remote_processing,
        )

    def calibrate_chart_coordinates(
        self,
        asset_id: str,
        question: str = "",
        target_x_values: list[float] | None = None,
        max_points: int = 80,
    ) -> dict[str, Any]:
        if not self.knowledge or not self.knowledge.ready:
            return {
                "status": "unavailable",
                "mode": "coordinate_calibration",
                "asset_id": asset_id,
                "numeric_values_available": False,
                "limitations": ["knowledge_database_unavailable"],
            }
        return self.knowledge.calibrate_chart_coordinates(
            asset_id,
            question,
            target_x_values,
            max_points,
        )

    @staticmethod
    def _task_type(task: str) -> str:
        return analysis_task_type(parse_intent(task))

    def _analyze_sensor_status(
        self,
        status: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        status = status or self.get_sensor_health()
        lines: list[str] = []
        recommendations: list[str] = []
        risk_tags: list[str] = []
        for sensor in status["sensors"]:
            if sensor["connected"]:
                age = sensor["age_seconds"] or 0
                lines.append(f"{sensor['label']}在线（最近更新 {age:.0f} 秒前）")
            else:
                lines.append(f"{sensor['label']}暂无新鲜数据")
                risk_tags.append(f"{sensor['sensor_kind']}_offline")
        if risk_tags:
            recommendations.append("只需启动本次演示会使用的数据源；未启用模块不会阻塞其他能力。")
            emotion, animation, priority = "concerned", "wave", 2
        else:
            recommendations.append("三个数据源都在持续更新，可以开始完整场景演示。")
            emotion, animation, priority = "happy", "wave", 1
        return {
            "task_type": "sensor_status",
            "risk_tags": risk_tags,
            "summary": "；".join(lines) + "。",
            "recommendations": recommendations,
            "pet_action": {
                "emotion": emotion,
                "animation": animation,
                "message": f"当前 {status['connected_count']}/{status['expected_count']} 个数据源在线。",
                "priority": priority,
                "interruptible": True,
                "reason": "sensor_status",
            },
            "confidence": 1.0,
            "sources": ["sensor_health"],
        }

    def analyze_current_health(
        self,
        task: str = "",
        snapshot: dict[str, Any] | None = None,
        sensor_health: dict[str, Any] | None = None,
        intent_bundle: dict[str, Any] | IntentBundle | None = None,
    ) -> dict[str, Any]:
        intent = (
            intent_bundle
            if isinstance(intent_bundle, IntentBundle)
            else IntentBundle.model_validate(intent_bundle)
            if intent_bundle is not None
            else parse_intent(task)
        )
        task_type = analysis_task_type(intent)
        if task_type == "sensor_status":
            return self._analyze_sensor_status(sensor_health)

        snapshot = snapshot or self.get_health_snapshot()
        thresholds = self.repository.get_thresholds()
        selected = {
            "ppg_analysis": ("ppg_vital",),
            "environment_analysis": ("environment",),
            "posture_analysis": ("posture",),
            "wellness_forecast": ("ppg_vital", "environment", "posture"),
            "health_snapshot": ("ppg_vital", "environment", "posture"),
        }[task_type]
        risk_tags: list[str] = []
        summary_parts: list[str] = []
        recommendations: list[str] = []
        sources: list[str] = []
        confidence_values: list[float] = []
        priority = 1
        emotion = "calm"
        animation = "idle"

        ppg = snapshot["ppg_vital"]
        if "ppg_vital" in selected:
            if not ppg:
                risk_tags.append("ppg_unavailable")
                summary_parts.append("尚未收到 Polar 生命体征数据")
                recommendations.append("请确认 Verity Sense 已连接，并开启心率或 PPI 数据流。")
            elif ppg["stale"]:
                risk_tags.append("ppg_stale")
                summary_parts.append(f"Polar 数据已 {ppg['age_seconds']:.0f} 秒未更新")
                recommendations.append("请检查 Verity Sense 佩戴、电量和 BLE 连接。")
            else:
                payload = ppg["payload"]
                confidence_values.append(float(ppg["confidence"]))
                sources.append(f"ppg_vital:{ppg['sensor_id']}@{ppg['observed_at']}")
                heart_rate = payload.get("heart_rate_bpm")
                if heart_rate is None and payload.get("raw_ppg_available"):
                    summary_parts.append(
                        f"Polar 原始 PPG 在线（SDK Mode，{payload.get('ppg_sample_rate_hz') or '未知'} Hz，"
                        f"{payload.get('ppg_channel_count') or '未知'} 通道），当前模式不提供心率"
                    )
                elif heart_rate is None:
                    summary_parts.append("Polar 在线，但当前没有可用心率值")
                elif heart_rate >= thresholds.ppg_alert_high_bpm:
                    risk_tags.append("heart_rate_attention_high")
                    summary_parts.append(f"当前心率 {heart_rate} BPM，超过本地高关注阈值")
                    recommendations.extend(
                        [
                            "先暂停手头活动并安静休息，确认是否刚运动或传感器接触不稳。",
                            "若读数持续异常或伴有胸痛、晕厥、呼吸困难等症状，请及时寻求医疗帮助。",
                        ]
                    )
                    priority, emotion, animation = 5, "alert", "alert"
                elif heart_rate >= thresholds.ppg_attention_high_bpm:
                    risk_tags.append("heart_rate_elevated")
                    summary_parts.append(f"当前心率 {heart_rate} BPM，处于本地关注区间")
                    recommendations.append("坐稳后做一分钟缓慢呼吸，再观察趋势是否回落。")
                    priority, emotion, animation = max(priority, 3), "concerned", "breathe"
                elif heart_rate <= thresholds.ppg_attention_low_bpm:
                    risk_tags.append("heart_rate_attention_low")
                    summary_parts.append(f"当前心率 {heart_rate} BPM，低于本地关注阈值")
                    recommendations.append("先检查佩戴和信号质量；若持续异常或不适，请咨询专业人员。")
                    priority, emotion, animation = max(priority, 4), "concerned", "alert"
                else:
                    summary_parts.append(f"当前心率 {heart_rate} BPM，未触发本地关注阈值")

                wants_hrv = any(word in task.lower() for word in ("hrv", "rmssd", "rr", "压力", "疲劳"))
                rr_count = int(payload.get("rr_count_60s") or 0)
                rmssd = payload.get("rmssd_ms")
                if rr_count >= 5 and rmssd is not None:
                    summary_parts.append(
                        f"最近一分钟有 {rr_count} 个 RR 样本，RMSSD {rmssd:.1f} ms"
                    )
                elif wants_hrv:
                    risk_tags.append("rr_samples_insufficient")
                    summary_parts.append("当前 RR 样本不足，暂不据此推断压力或疲劳")
                    recommendations.append("如需 HRV 分析，请切换 Polar PPI 模式并连续采集至少一分钟。")

        environment = snapshot["environment"]
        if "environment" in selected:
            if not environment:
                risk_tags.append("environment_unavailable")
                summary_parts.append("尚未收到环境温湿度数据")
                recommendations.append("请启动支持标准 BLE ESS 的温湿度模块。")
            elif environment["stale"]:
                risk_tags.append("environment_stale")
                summary_parts.append(f"温湿度数据已 {environment['age_seconds']:.0f} 秒未更新")
                recommendations.append("请检查环境传感器电量和 BLE 连接。")
            else:
                payload = environment["payload"]
                confidence_values.append(float(environment["confidence"]))
                sources.append(f"environment:{environment['sensor_id']}@{environment['observed_at']}")
                temperature = payload.get("temperature_c")
                humidity = payload.get("humidity_percent")
                values = []
                if temperature is not None:
                    values.append(f"温度 {temperature:.1f} °C")
                    if temperature > thresholds.temperature_high_c:
                        risk_tags.append("temperature_high")
                        recommendations.append("环境偏热，可适当通风或降低室温。")
                        priority, emotion, animation = max(priority, 2), "encouraging", "wave"
                    elif temperature < thresholds.temperature_low_c:
                        risk_tags.append("temperature_low")
                        recommendations.append("环境偏冷，可适当保暖并避免冷风直吹。")
                        priority, emotion, animation = max(priority, 2), "concerned", "wave"
                if humidity is not None:
                    values.append(f"相对湿度 {humidity:.1f}%")
                    if humidity < thresholds.humidity_low_percent:
                        risk_tags.append("humidity_low")
                        recommendations.append("空气偏干，可适度加湿。")
                        priority, emotion, animation = max(priority, 2), "encouraging", "wave"
                    elif humidity > thresholds.humidity_high_percent:
                        risk_tags.append("humidity_high")
                        recommendations.append("湿度偏高，可通风或除湿改善体感。")
                        priority, emotion, animation = max(priority, 2), "concerned", "wave"
                environment_text = "环境" + "，".join(values) if values else "环境传感器在线"
                if environment.get("measurement_mode") == "point_measurement":
                    measured_at = environment.get("measured_at") or environment.get("observed_at")
                    environment_text += f"（点测，测量时间 {measured_at}，非实时连续数据）"
                summary_parts.append(environment_text)

        posture = snapshot["posture"]
        if "posture" in selected:
            if not posture:
                risk_tags.append("posture_unavailable")
                summary_parts.append("本地坐姿评估尚未启用")
                recommendations.append(f"可在{DEFAULT_PET_NAME}右键菜单中启动坐姿评估并完成正坐姿校准。")
            elif posture["stale"]:
                risk_tags.append("posture_stale")
                summary_parts.append(f"坐姿评估已 {posture['age_seconds']:.0f} 秒未更新")
                recommendations.append("请检查摄像头是否被其他应用占用。")
            else:
                payload = posture["payload"]
                confidence_values.append(float(posture["confidence"]))
                sources.append(f"posture:{posture['sensor_id']}@{posture['observed_at']}")
                state = payload.get("posture_state")
                score = payload.get("score")
                if state == "calibrating":
                    summary_parts.append("坐姿评估正在校准，请保持自然正坐")
                elif state == "no_pose":
                    summary_parts.append("摄像头当前未获得可评分的上半身关键点")
                elif state == "bad":
                    risk_tags.append("posture_bad")
                    summary_parts.append(f"坐姿评分 {score} 分，持续低于提醒阈值")
                    recommendations.append("轻轻收下巴、放松肩膀，让耳朵回到肩膀上方。")
                    priority, emotion, animation = max(priority, 3), "encouraging", "stretch"
                elif state == "attention":
                    risk_tags.append("posture_attention")
                    summary_parts.append(f"坐姿评分 {score} 分，建议留意头颈与躯干位置")
                    recommendations.append("把屏幕抬到舒适视线高度，并让背部自然靠稳。")
                    priority, emotion, animation = max(priority, 2), "encouraging", "stretch"
                elif score is not None and score < thresholds.posture_reminder_score:
                    risk_tags.append("posture_attention")
                    summary_parts.append(
                        f"坐姿评分 {score} 分，低于主动提醒关注线 "
                        f"{thresholds.posture_reminder_score} 分"
                    )
                    recommendations.append("先暂停片刻、活动一下，再重新坐到舒适姿势。")
                    priority, emotion, animation = max(priority, 2), "encouraging", "stretch"
                elif score is not None:
                    summary_parts.append(f"坐姿评分 {score} 分，当前评分状态良好")
                else:
                    summary_parts.append("坐姿评估在线，等待下一评估窗口")

                distance = payload.get("screen_distance_cm")
                distance_quality = payload.get("screen_distance_quality")
                distance_confidence = float(
                    payload.get("screen_distance_confidence") or 0.0
                )
                distance_usable = (
                    isinstance(distance, (int, float))
                    and payload.get("screen_distance_calibrated")
                    and distance_quality in {"medium", "high"}
                    and distance_confidence >= 0.45
                )
                if distance_usable:
                    distance_threshold = thresholds.screen_distance_attention_cm
                    if float(distance) < distance_threshold:
                        risk_tags.append("screen_distance_too_close")
                        summary_parts.append(
                            f"办公离屏距离约 {float(distance):.1f} cm，低于关注线 "
                            f"{distance_threshold:g} cm"
                        )
                        recommendations.append(
                            "把身体和屏幕轻轻拉开一点，同时保持下巴微收、肩膀放松。"
                        )
                        priority, emotion, animation = (
                            max(priority, 3),
                            "encouraging",
                            "stretch",
                        )
                    else:
                        summary_parts.append(
                            f"办公离屏距离约 {float(distance):.1f} cm，未触发过近关注线"
                        )
                elif any(
                    token in task.lower()
                    for token in ("离屏", "视距", "屏幕距离", "screen distance")
                ):
                    if not payload.get("screen_distance_calibrated"):
                        summary_parts.append("离屏距离尚未完成一次个人虹膜基线校准")
                        recommendations.append(
                            "请在坐姿设置中填写实际校准距离，再正对屏幕执行重新校准。"
                        )
                    else:
                        summary_parts.append("当前虹膜或头部姿态质量不足，暂不输出离屏距离")
                        recommendations.append("请正对屏幕片刻，等待双眼测距窗口稳定。")

        if not summary_parts:
            summary_parts.append("当前没有足够的数据可供分析")
        if not recommendations:
            recommendations.append(f"继续保持现在的节奏。{DEFAULT_PET_NAME}会在状态变化时再提醒你。")
            emotion, animation = "happy", "wave"

        unique_risks = list(dict.fromkeys(risk_tags))
        unique_recommendations = list(dict.fromkeys(recommendations))
        message = (
            unique_recommendations[0]
            if unique_risks
            else "现在的办公健康状态很平稳，继续舒服地工作吧。"
        )
        return {
            "task_type": task_type,
            "risk_tags": unique_risks,
            "summary": "；".join(summary_parts) + "。",
            "recommendations": unique_recommendations,
            "pet_action": {
                "emotion": emotion,
                "animation": animation,
                "message": message,
                "priority": priority,
                "interruptible": priority < 5,
                "reason": ",".join(unique_risks) or "routine_update",
            },
            "confidence": min(confidence_values) if confidence_values else 0.15,
            "sources": sources,
        }
