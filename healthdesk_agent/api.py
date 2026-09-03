"""FastAPI application for Collector ingestion, Agent tools, SSE and pet actions."""

from __future__ import annotations

import asyncio
import os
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
from .reminders import DeferredReminderCoordinator, ReminderCandidateFactory
from .memory_profile import MemoryBackfillService
from .mcp.bridge import McpToolBridge
from .mcp.client import McpHost
from .mcp.config import McpConfigLoader
from .mcp.models import McpHostStatus
from .profile_graph import (
    ProfileGraphEditService,
    evidence_models,
)
from .runtime import HealthDeskRuntime
from .schemas import (
    AgentRunRequest,
    AgentRunResponse,
    AgentThresholds,
    FeatureEnvelope,
    FusionWindow,
    IngestionResponse,
    MemoryBackfillCommitRequest,
    MemoryBackfillCommitResult,
    MemoryBackfillPreview,
    MemoryBackfillPreviewRequest,
    ProfileEvidence,
    GraphEvidence,
    GraphSnapshot,
    ProfileItem,
    ProfileGraphEditReceipt,
    ProfileGraphEditRequest,
    ProfileGraphLayoutRequest,
    ProfileGraphQueryResult,
    ProfileGraphTimelineEvent,
    ReminderPolicy,
    RiskForecast,
    UserFeedback,
)
from .tools import HealthDeskTools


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
        self.mcp_config = McpConfigLoader().load()
        self.mcp_host = McpHost(self.mcp_config)
        self.mcp_bridge = McpToolBridge(self.mcp_host, self.tools.registry)
        self.runtime = HealthDeskRuntime(self.repository, self.tools)
        self.profile_graph_projector = self.runtime.memory.graph_projector
        self.profile_graph_query = self.runtime.memory.graph_query
        self.profile_graph_edit = ProfileGraphEditService(
            self.repository,
            self.profile_graph_projector,
            self.profile_graph_query,
        )
        self.memory_backfill = MemoryBackfillService(self.runtime.memory.profile)
        self.events = EventBroker()
        self.reminder_candidates = ReminderCandidateFactory()
        self.posture_reminders = self.reminder_candidates.posture
        self.deferred_reminders = DeferredReminderCoordinator(self.repository)


def create_app(db_path: str | Path | None = None) -> FastAPI:
    service = HealthDeskService(
        db_path or os.getenv("HDA_DB_PATH", "data/healthdesk_agent.db")
    )

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        service.mcp_host.start()
        try:
            yield
        finally:
            service.mcp_bridge.dispose_all()
            service.mcp_host.close()
            service.runtime.close()
            service.knowledge.close()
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
        mcp_status = service.mcp_host.status()
        capabilities = [
            "polar_ppg",
            "ble_environment",
            "local_posture_assessment",
            "local_screen_distance",
            "time_aligned_fusion_windows",
            "explainable_wellness_forecast",
            "declared_activity_context",
            "langgraph_constrained_adaptive_agent",
            "thread_scoped_checkpoints",
            "cross_session_memory",
            "local_profile_knowledge_graph",
            "token_budget_context_compression",
            "desktop_pet_sse",
            "local_health_rag",
            "privacy_gated_visual_rag",
            "mcp_external_tools",
        ]
        if mcp_status.status == "ready":
            capabilities.append("mcp_external_tools_connected")
        return {
            "name": "HealthDesk Agent",
            "version": app.version,
            "docs": "/docs",
            "health": "/health",
            "capabilities": capabilities,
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
        reminder_decision = None
        reminder_trace_id = None
        thresholds = service.repository.get_thresholds()
        policy = service.repository.get_reminder_policy()
        candidates = service.reminder_candidates.observe(
            feature,
            thresholds,
            policy,
        )
        candidates.extend(service.deferred_reminders.due_candidates())
        candidates.sort(key=lambda item: item.priority, reverse=True)
        for candidate in candidates:
            response = await asyncio.to_thread(
                service.runtime.run_reminder_candidate,
                candidate,
            )
            reminder_trace_id = response.output.trace_id
            decision = response.decision
            reminder_decision = decision.action if decision is not None else "suppress"
            effect_committed = False
            if decision is not None and decision.effect is not None:
                effect = service.repository.effect(decision.effect.idempotency_key)
                effect_committed = bool(
                    effect
                    and effect.get("status") == "completed"
                    and (effect.get("result") or {}).get("ready_to_publish")
                )
            if decision is not None and decision.action == "notify_now" and effect_committed:
                proactive_action = response.output.pet_action
                service.events.publish(
                    "health_reminder",
                    {
                        "candidate_id": candidate.candidate_id,
                        "kind": candidate.kind,
                        "reason": candidate.reason,
                        "observed_at": candidate.observed_at.isoformat(),
                        "evidence": candidate.evidence,
                        "knowledge_query": candidate.knowledge_query,
                        "knowledge_domains": candidate.knowledge_domains,
                        "knowledge_grounded": bool(response.output.sources),
                        "evidence_sources": response.output.sources[:5],
                        "message": proactive_action.message,
                        "trace_id": response.output.trace_id,
                    },
                )
                service.events.publish(
                    "pet_action", proactive_action.model_dump(mode="json")
                )
                break
            if decision is not None and decision.action == "notify_now":
                reminder_decision = "suppress"
        return IngestionResponse(
            event_id=event_id,
            proactive_action=proactive_action,
            reminder_decision=reminder_decision,
            trace_id=reminder_trace_id,
        )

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
    async def tool_definitions() -> list[dict[str, Any]]:
        return service.tools.planner_definitions()

    @app.get("/api/v1/mcp/status", response_model=McpHostStatus)
    async def mcp_status() -> McpHostStatus:
        return service.mcp_host.status()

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

    @app.get("/api/v1/profile", response_model=list[ProfileItem])
    async def user_profile_items(
        user_id: str = Query(default="local-user", min_length=1, max_length=100),
        include_inactive: bool = False,
        limit: int = Query(default=100, ge=1, le=1000),
    ) -> list[ProfileItem]:
        values = await asyncio.to_thread(
            service.repository.profile_items,
            user_id,
            include_inactive=include_inactive,
            limit=limit,
        )
        return [ProfileItem.model_validate(item) for item in values]

    @app.get(
        "/api/v1/profile/{profile_item_id}/evidence",
        response_model=list[ProfileEvidence],
    )
    async def user_profile_evidence(
        profile_item_id: str,
        user_id: str = Query(default="local-user", min_length=1, max_length=100),
    ) -> list[ProfileEvidence]:
        values = await asyncio.to_thread(
            service.repository.profile_evidence,
            user_id,
            profile_item_id,
        )
        if not values:
            raise HTTPException(status_code=404, detail="Profile item not found")
        return [ProfileEvidence.model_validate(item) for item in values]

    @app.delete("/api/v1/profile/{profile_item_id}")
    async def delete_user_profile_item(
        profile_item_id: str,
        user_id: str = Query(default="local-user", min_length=1, max_length=100),
    ) -> dict[str, Any]:
        deleted = await asyncio.to_thread(
            service.repository.delete_profile_item,
            user_id,
            profile_item_id,
        )
        if not deleted:
            raise HTTPException(status_code=404, detail="Profile item not found")
        await asyncio.to_thread(service.profile_graph_projector.rebuild_user, user_id)
        return {"deleted": True, "profile_item_id": profile_item_id}

    @app.get("/api/v1/profile-graph", response_model=GraphSnapshot)
    async def profile_graph_snapshot(
        user_id: str = Query(default="local-user", min_length=1, max_length=100),
        include_inactive: bool = False,
        node_limit: int = Query(default=500, ge=1, le=500),
        edge_limit: int = Query(default=1000, ge=1, le=1000),
        calculate_layout: bool = True,
    ) -> GraphSnapshot:
        return await asyncio.to_thread(
            service.profile_graph_query.snapshot,
            user_id,
            include_inactive=include_inactive,
            node_limit=node_limit,
            edge_limit=edge_limit,
            calculate_layout=calculate_layout,
        )

    @app.get("/api/v1/profile-graph/search", response_model=ProfileGraphQueryResult)
    async def search_profile_graph(
        query: str = Query(min_length=1, max_length=1000),
        user_id: str = Query(default="local-user", min_length=1, max_length=100),
        depth: int = Query(default=2, ge=1, le=3),
        node_limit: int = Query(default=80, ge=1, le=200),
        edge_limit: int = Query(default=160, ge=1, le=400),
    ) -> ProfileGraphQueryResult:
        return await asyncio.to_thread(
            service.profile_graph_query.query,
            user_id,
            query,
            depth=depth,
            node_limit=node_limit,
            edge_limit=edge_limit,
        )

    @app.get(
        "/api/v1/profile-graph/candidate-preview",
        response_model=GraphSnapshot,
    )
    async def profile_graph_candidate_preview(
        user_id: str = Query(default="local-user", min_length=1, max_length=100),
    ) -> GraphSnapshot:
        return await asyncio.to_thread(
            service.profile_graph_query.candidate_snapshot, user_id
        )

    @app.get(
        "/api/v1/profile-graph/nodes/{node_id}/evidence",
        response_model=list[GraphEvidence],
    )
    async def profile_graph_node_evidence(
        node_id: str,
        user_id: str = Query(default="local-user", min_length=1, max_length=100),
    ) -> list[GraphEvidence]:
        values = await asyncio.to_thread(
            service.repository.profile_graph_evidence, user_id, "node", node_id
        )
        if not values:
            subject = service.repository.profile_graph_subject(user_id, "node", node_id)
            if subject is None:
                raise HTTPException(status_code=404, detail="Graph node not found")
        return evidence_models(values)

    @app.get(
        "/api/v1/profile-graph/edges/{edge_id}/evidence",
        response_model=list[GraphEvidence],
    )
    async def profile_graph_edge_evidence(
        edge_id: str,
        user_id: str = Query(default="local-user", min_length=1, max_length=100),
    ) -> list[GraphEvidence]:
        values = await asyncio.to_thread(
            service.repository.profile_graph_evidence, user_id, "edge", edge_id
        )
        if not values:
            subject = service.repository.profile_graph_subject(user_id, "edge", edge_id)
            if subject is None:
                raise HTTPException(status_code=404, detail="Graph edge not found")
        return evidence_models(values)

    @app.get(
        "/api/v1/profile-graph/timeline",
        response_model=list[ProfileGraphTimelineEvent],
    )
    async def profile_graph_timeline(
        user_id: str = Query(default="local-user", min_length=1, max_length=100),
        limit: int = Query(default=200, ge=1, le=500),
    ) -> list[ProfileGraphTimelineEvent]:
        values = await asyncio.to_thread(
            service.repository.profile_graph_timeline, user_id, limit=limit
        )
        return [ProfileGraphTimelineEvent.model_validate(item) for item in values]

    @app.get("/api/v1/profile-graph/last-agent-paths")
    async def latest_profile_graph_paths(
        user_id: str = Query(default="local-user", min_length=1, max_length=100),
    ) -> dict[str, list[str]]:
        return await asyncio.to_thread(
            service.repository.latest_profile_graph_paths, user_id
        )

    @app.post(
        "/api/v1/profile-graph/edits",
        response_model=ProfileGraphEditReceipt,
    )
    async def edit_profile_graph(
        request: ProfileGraphEditRequest,
    ) -> ProfileGraphEditReceipt:
        receipt = await asyncio.to_thread(service.profile_graph_edit.edit, request)
        if receipt.status == "failed":
            raise HTTPException(status_code=404, detail=receipt.message)
        return receipt

    @app.post("/api/v1/profile-graph/rebuild")
    async def rebuild_profile_graph(
        user_id: str = Query(default="local-user", min_length=1, max_length=100),
    ) -> dict[str, Any]:
        return await asyncio.to_thread(
            service.profile_graph_projector.rebuild_user, user_id
        )

    @app.put("/api/v1/profile-graph/layout")
    async def save_profile_graph_layout(
        request: ProfileGraphLayoutRequest,
    ) -> dict[str, Any]:
        saved = await asyncio.to_thread(
            service.repository.save_profile_graph_layout,
            request.user_id,
            request.positions,
        )
        return {"saved": saved}

    @app.post("/api/v1/memory-backfill/preview", response_model=MemoryBackfillPreview)
    async def preview_memory_backfill(
        request: MemoryBackfillPreviewRequest,
    ) -> MemoryBackfillPreview:
        return await asyncio.to_thread(
            service.memory_backfill.preview,
            user_id=request.user_id,
            thread_id=request.thread_id,
            limit=request.limit,
        )

    @app.post(
        "/api/v1/memory-backfill/{run_id}/commit",
        response_model=MemoryBackfillCommitResult,
    )
    async def commit_memory_backfill(
        run_id: str,
        request: MemoryBackfillCommitRequest,
    ) -> MemoryBackfillCommitResult:
        try:
            return await asyncio.to_thread(
                service.memory_backfill.commit,
                user_id=request.user_id,
                run_id=run_id,
                candidate_ids=request.candidate_ids,
            )
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="Backfill run not found") from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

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
