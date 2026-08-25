"""FastAPI application for Collector ingestion, Agent tools, SSE and pet actions."""

from __future__ import annotations

import asyncio
import os
import time
import threading
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import StreamingResponse

from .events import EventBroker
from .fusion import FusionWindowService, WellnessForecastService
from .repository import AgentRepository
from .rag.models import (
    ChartCalibrationRequest,
    ChartCalibrationResponse,
    KnowledgeSearchRequest,
    KnowledgeSearchResponse,
    VisualAnalysisResponse,
    VisualAssetRequest,
    VisualSearchRequest,
    VisualSearchResponse,
)
from .rag.service import HealthKnowledgeService
from .reminders import PostureReminderMonitor, compact_posture_message
from .runtime import HealthDeskRuntime
from .schemas import (
    AgentRunRequest,
    AgentRunResponse,
    AgentThresholds,
    FeatureEnvelope,
    FusionWindow,
    IngestionResponse,
    ReminderPolicy,
    RiskForecast,
    UserFeedback,
)
from .tools import HealthDeskTools
from .user_profile import load_active_profile


class HealthDeskService:
    def __init__(self, db_path: str | Path) -> None:
        self.repository = AgentRepository(db_path)
        self.knowledge = HealthKnowledgeService(
            os.getenv("HDA_RAG_DB", "data/rag/healthdesk_knowledge.db")
        )
        self.fusion = FusionWindowService(self.repository)
        self.forecast = WellnessForecastService(self.repository, fusion=self.fusion)
        self.tools = HealthDeskTools(
            self.repository,
            self.knowledge,
            wellness=self.forecast,
        )
        self.runtime = HealthDeskRuntime(self.repository, self.tools)
        self.events = EventBroker()
        self.posture_reminders = PostureReminderMonitor()
        self._last_proactive: dict[str, float] = {}
        self._cooldown_lock = threading.RLock()

    def should_emit_proactive(self, reason: str) -> bool:
        cooldown = self.repository.get_thresholds().proactive_cooldown_sec
        now = time.monotonic()
        with self._cooldown_lock:
            last = self._last_proactive.get(reason, 0.0)
            if now - last < cooldown:
                return False
            self._last_proactive[reason] = now
        return True


def create_app(db_path: str | Path = "data/healthdesk_agent.db") -> FastAPI:
    service = HealthDeskService(db_path)

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        yield
        service.knowledge.close()
        service.runtime.close()
        service.repository.close()

    app = FastAPI(
        title="HealthDesk Agent API",
        version="0.7.0",
        description=(
            "Local-first office health Agent for Polar PPG, BLE environment data, "
            "local posture assessment and Xiao Ling companion actions."
        ),
        lifespan=lifespan,
    )
    app.state.healthdesk = service

    @app.get("/")
    async def root() -> dict[str, Any]:
        return {
            "name": "HealthDesk Agent",
            "version": app.version,
            "docs": "/docs",
            "health": "/health",
            "capabilities": [
                "polar_ppg",
                "ble_environment",
                "local_posture_assessment",
                "local_screen_distance",
                "time_aligned_fusion_windows",
                "explainable_wellness_forecast",
                "declared_activity_context",
                "langgraph_bounded_agent_loop",
                "thread_scoped_checkpoints",
                "cross_session_memory",
                "token_budget_context_compression",
                "desktop_pet_sse",
                "local_health_rag",
                "privacy_gated_visual_rag",
            ],
        }

    @app.get("/health")
    async def health() -> dict[str, Any]:
        return {"status": "ok", "time": datetime.now(timezone.utc).isoformat()}

    @app.post("/api/v1/ingestion/features", response_model=IngestionResponse)
    async def ingest_feature(feature: FeatureEnvelope) -> IngestionResponse:
        if feature.observed_at > datetime.now(timezone.utc) + timedelta(minutes=5):
            raise HTTPException(status_code=422, detail="observed_at cannot be more than 5 minutes in the future")
        event_id = service.repository.save_feature(feature)
        service.events.publish(
            "sensor_update",
            {
                "event_id": event_id,
                "sensor_kind": feature.sensor_kind,
                "sensor_id": feature.sensor_id,
                "observed_at": feature.observed_at.isoformat(),
                "quality": feature.quality,
            },
        )
        proactive_action = None
        thresholds = service.repository.get_thresholds()
        posture_trigger = service.posture_reminders.observe(feature, thresholds)
        reason = posture_trigger.reason if posture_trigger else service.runtime.proactive_reason(feature)
        should_emit = bool(
            posture_trigger or (reason and service.should_emit_proactive(reason))
        )
        if reason and should_emit:
            task = (
                posture_trigger.task()
                if posture_trigger
                else f"传感器触发主动办公健康提醒：{reason}"
            )
            response = await asyncio.to_thread(
                service.runtime.run,
                task,
                "local-user",
                "llm_refine",
                "proactive-reminders",
            )
            proactive_action = response.output.pet_action
            if posture_trigger:
                proactive_action.message = compact_posture_message(
                    proactive_action.message,
                    posture_trigger,
                    load_active_profile().pet_name,
                )
                proactive_action.emotion = "encouraging"
                proactive_action.animation = "stretch"
                proactive_action.priority = max(3, proactive_action.priority)
                proactive_action.reason = posture_trigger.reason
                sensor_prefixes = ("ppg_vital:", "environment:", "posture:")
                evidence = [
                    source
                    for source in response.output.sources
                    if not source.startswith(sensor_prefixes)
                ]
                service.events.publish(
                    "health_reminder",
                    {
                        "reason": posture_trigger.reason,
                        "sensor_kind": posture_trigger.sensor_kind,
                        "sensor_id": posture_trigger.sensor_id,
                        "observed_at": posture_trigger.observed_at.isoformat(),
                        "value": posture_trigger.value,
                        "threshold": posture_trigger.threshold,
                        "duration_sec": round(posture_trigger.duration_sec, 1),
                        "required_duration_sec": posture_trigger.required_duration_sec,
                        "knowledge_query": posture_trigger.knowledge_query,
                        "knowledge_domains": list(posture_trigger.knowledge_domains),
                        "knowledge_grounded": bool(evidence),
                        "evidence_sources": evidence[:5],
                        "message": proactive_action.message,
                        "trace_id": response.output.trace_id,
                    },
                )
            service.events.publish("pet_action", proactive_action.model_dump(mode="json"))
        return IngestionResponse(event_id=event_id, proactive_action=proactive_action)

    @app.post("/sensors/vital/update", response_model=IngestionResponse, deprecated=True)
    async def legacy_vital_update(payload: dict[str, Any]) -> IngestionResponse:
        observed_at = payload.get("last_update_time") or datetime.now(timezone.utc).isoformat()
        feature = FeatureEnvelope(
            sensor_id=str(payload.get("source") or "legacy-vital"),
            sensor_kind="ppg_vital",
            observed_at=observed_at,
            quality=payload.get("signal_quality", "unknown"),
            confidence=payload.get("confidence", 0.0),
            payload=payload,
        )
        return await ingest_feature(feature)

    @app.get("/api/v1/state/current")
    @app.get("/state/current", include_in_schema=False)
    async def current_state() -> dict[str, Any]:
        return service.tools.get_health_snapshot()

    @app.get("/api/v1/sensors/health")
    async def sensor_health() -> dict[str, Any]:
        return service.tools.get_sensor_health()

    @app.get("/api/v1/history/{metric}")
    async def metric_history(
        metric: str,
        hours: float = Query(default=1.0, gt=0, le=168),
        limit: int = Query(default=300, ge=1, le=2000),
    ) -> list[dict[str, Any]]:
        try:
            return service.tools.query_metric_history(metric, hours, limit)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/api/v1/fusion/windows/latest", response_model=FusionWindow)
    async def latest_fusion_window(
        minutes: int = Query(default=1, ge=1, le=1440),
    ) -> FusionWindow:
        return service.fusion.latest(minutes)

    @app.get("/api/v1/fusion/windows", response_model=list[FusionWindow])
    async def fusion_windows(
        started_at: datetime,
        ended_at: datetime,
        window_minutes: int = Query(default=1, ge=1, le=1440),
    ) -> list[FusionWindow]:
        try:
            return service.fusion.series(
                started_at,
                ended_at,
                window_minutes=window_minutes,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/api/v1/wellness/forecast/latest", response_model=RiskForecast)
    async def latest_wellness_forecast(
        minutes: int = Query(default=15, ge=1, le=120),
    ) -> RiskForecast:
        """Read the latest rule result without consuming reminder cooldown."""

        return service.forecast.latest(minutes)

    @app.post("/api/v1/wellness/forecast/alert", response_model=RiskForecast)
    async def consume_wellness_alert(
        minutes: int = Query(default=15, ge=1, le=120),
    ) -> RiskForecast:
        """Record an eligible high-priority reminder and start its cooldown."""

        return service.forecast.latest(minutes, consume_alert=True)

    @app.post("/api/v1/feedback", status_code=201)
    async def save_feedback(feedback: UserFeedback) -> dict[str, Any]:
        if feedback.observed_at > datetime.now(timezone.utc) + timedelta(minutes=5):
            raise HTTPException(
                status_code=422,
                detail="observed_at cannot be more than 5 minutes in the future",
            )
        feedback_id = service.repository.save_user_feedback(feedback)
        service.events.publish(
            "user_feedback",
            {
                "feedback_id": feedback_id,
                "user_id": feedback.user_id,
                "observed_at": feedback.observed_at.isoformat(),
                "trigger": feedback.trigger,
            },
        )
        return {"accepted": True, "feedback_id": feedback_id}

    @app.get("/api/v1/feedback", response_model=list[UserFeedback])
    async def feedback_history(
        started_at: datetime,
        ended_at: datetime,
        user_id: str = Query(default="local-user", min_length=1, max_length=100),
        limit: int = Query(default=2000, ge=1, le=10000),
    ) -> list[dict[str, Any]]:
        try:
            return service.repository.feedback_range(
                started_at,
                ended_at,
                user_id=user_id,
                limit=limit,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/api/v1/tools")
    async def tool_definitions() -> list[dict[str, str]]:
        return service.tools.definitions()

    @app.get("/api/v1/knowledge/status")
    async def knowledge_status() -> dict[str, Any]:
        return service.knowledge.status()

    @app.post("/api/v1/knowledge/search", response_model=KnowledgeSearchResponse)
    async def knowledge_search(request: KnowledgeSearchRequest) -> KnowledgeSearchResponse:
        if not service.knowledge.ready:
            raise HTTPException(status_code=503, detail="Local knowledge database has not been built")
        result = await asyncio.to_thread(
            service.knowledge.search,
            request.query,
            top_k=request.top_k,
            domains=request.domains,
            source_ids=request.source_ids,
            audience=request.audience,
            use_dense=request.use_dense,
            lexical_mode=request.lexical_mode,
            expand_synonyms=request.expand_synonyms,
        )
        return KnowledgeSearchResponse.model_validate(result)

    @app.post(
        "/api/v1/knowledge/visual/search",
        response_model=VisualSearchResponse,
    )
    async def visual_knowledge_search(
        request: VisualSearchRequest,
    ) -> VisualSearchResponse:
        if not service.knowledge.ready:
            raise HTTPException(
                status_code=503,
                detail="Local knowledge database has not been built",
            )
        result = await asyncio.to_thread(
            service.knowledge.search_visual,
            request.query,
            top_k=request.top_k,
            domains=request.domains,
            source_ids=request.source_ids,
            audience=request.audience,
            use_dense=request.use_dense,
            minimum_score=request.minimum_score,
        )
        return VisualSearchResponse.model_validate(result)

    @app.post(
        "/api/v1/knowledge/visual/describe",
        response_model=VisualAnalysisResponse,
    )
    async def describe_visual_asset(
        request: VisualAssetRequest,
    ) -> VisualAnalysisResponse:
        if not service.knowledge.ready:
            raise HTTPException(
                status_code=503,
                detail="Local knowledge database has not been built",
            )
        result = await asyncio.to_thread(
            service.knowledge.describe_document_image,
            request.asset_ids,
            request.question,
            request.allow_remote_processing,
        )
        return VisualAnalysisResponse.model_validate(result)

    @app.post(
        "/api/v1/knowledge/visual/chart",
        response_model=VisualAnalysisResponse,
    )
    async def answer_visual_chart(
        request: VisualAssetRequest,
    ) -> VisualAnalysisResponse:
        if not service.knowledge.ready:
            raise HTTPException(
                status_code=503,
                detail="Local knowledge database has not been built",
            )
        result = await asyncio.to_thread(
            service.knowledge.answer_chart_question,
            request.asset_ids,
            request.question,
            request.allow_remote_processing,
        )
        return VisualAnalysisResponse.model_validate(result)

    @app.post(
        "/api/v1/knowledge/visual/calibrate",
        response_model=ChartCalibrationResponse,
    )
    async def calibrate_visual_chart(
        request: ChartCalibrationRequest,
    ) -> ChartCalibrationResponse:
        if not service.knowledge.ready:
            raise HTTPException(
                status_code=503,
                detail="Local knowledge database has not been built",
            )
        result = await asyncio.to_thread(
            service.knowledge.calibrate_chart_coordinates,
            request.asset_id,
            request.question,
            request.target_x_values,
            request.max_points,
        )
        return ChartCalibrationResponse.model_validate(result)

    @app.get("/api/v1/agent/graph")
    async def agent_graph() -> dict[str, str]:
        return {"format": "mermaid", "diagram": service.runtime.graph_mermaid()}

    @app.get("/api/v1/reasoner/status")
    async def reasoner_status() -> dict[str, Any]:
        return service.runtime.reasoner.status()

    @app.post("/api/v1/agent/run", response_model=AgentRunResponse)
    @app.post("/agent/run", response_model=AgentRunResponse, include_in_schema=False)
    async def run_agent(request: AgentRunRequest) -> AgentRunResponse:
        response = await asyncio.to_thread(
            service.runtime.run,
            request.task,
            request.user_id,
            request.knowledge_response_mode,
            request.thread_id,
        )
        service.events.publish("agent_result", response.output.model_dump(mode="json"))
        if "set_reminder_policy" in response.output.tools_used:
            service.events.publish(
                "reminder_policy",
                service.repository.get_reminder_policy().model_dump(mode="json"),
            )
        service.events.publish("pet_action", response.output.pet_action.model_dump(mode="json"))
        return response

    @app.get("/api/v1/conversations/threads")
    async def conversation_threads(
        user_id: str = Query(default="local-user", min_length=1, max_length=100),
        include_archived: bool = False,
        limit: int = Query(default=100, ge=1, le=1000),
    ) -> list[dict[str, Any]]:
        return service.repository.conversation_threads(
            user_id,
            include_archived=include_archived,
            limit=limit,
        )

    @app.get("/api/v1/conversations/threads/{thread_id}/messages")
    async def conversation_messages(
        thread_id: str,
        user_id: str = Query(default="local-user", min_length=1, max_length=100),
        limit: int = Query(default=500, ge=1, le=10_000),
    ) -> list[dict[str, Any]]:
        return service.repository.conversation_messages(user_id, thread_id, limit=limit)

    @app.get("/api/v1/conversations/threads/{thread_id}/summary")
    async def conversation_summary(
        thread_id: str,
        user_id: str = Query(default="local-user", min_length=1, max_length=100),
    ) -> dict[str, Any]:
        return service.repository.get_thread_summary(user_id, thread_id) or {}

    @app.get("/api/v1/memories")
    async def user_memories(
        user_id: str = Query(default="local-user", min_length=1, max_length=100),
        query: str = Query(default="", max_length=1000),
        limit: int = Query(default=20, ge=1, le=100),
    ) -> list[dict[str, Any]]:
        if query.strip():
            return await asyncio.to_thread(
                service.runtime.memory.search_memories,
                user_id,
                query,
                limit=limit,
            )
        values = service.repository.user_memories(user_id, limit=limit)
        return [
            {key: value for key, value in item.items() if key != "embedding"}
            for item in values
        ]

    @app.delete("/api/v1/memories/{memory_id}")
    async def delete_user_memory(
        memory_id: str,
        user_id: str = Query(default="local-user", min_length=1, max_length=100),
    ) -> dict[str, Any]:
        deleted = service.repository.delete_memory(user_id, memory_id)
        if not deleted:
            raise HTTPException(status_code=404, detail="Memory not found")
        return {"deleted": True, "memory_id": memory_id}

    @app.get("/api/v1/config/thresholds", response_model=AgentThresholds)
    async def get_thresholds() -> AgentThresholds:
        return service.repository.get_thresholds()

    @app.put("/api/v1/config/thresholds", response_model=AgentThresholds)
    async def put_thresholds(settings: AgentThresholds) -> AgentThresholds:
        service.repository.set_thresholds(settings)
        service.events.publish("configuration", {"thresholds": settings.model_dump(mode="json")})
        return settings

    @app.get("/api/v1/config/reminder-policy", response_model=ReminderPolicy)
    async def get_reminder_policy() -> ReminderPolicy:
        return service.repository.get_reminder_policy()

    @app.put("/api/v1/config/reminder-policy", response_model=ReminderPolicy)
    async def put_reminder_policy(policy: ReminderPolicy) -> ReminderPolicy:
        updated = policy.model_copy(
            update={"source": "api", "updated_at": datetime.now(timezone.utc)}
        )
        service.repository.set_reminder_policy(updated)
        service.events.publish("reminder_policy", updated.model_dump(mode="json"))
        return updated

    @app.get("/api/v1/events/stream")
    async def event_stream() -> StreamingResponse:
        subscriber = service.events.subscribe()

        async def generate():
            try:
                yield "retry: 3000\n\n"
                while True:
                    try:
                        event = await asyncio.wait_for(subscriber.queue.get(), timeout=15)
                        yield service.events.encode(event)
                    except asyncio.TimeoutError:
                        yield ": keep-alive\n\n"
            finally:
                service.events.unsubscribe(subscriber)

        return StreamingResponse(
            generate(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    return app
