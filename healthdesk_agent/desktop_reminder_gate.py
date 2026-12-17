"""Serialize proactive delivery and recheck deferred needs independently of sensor traffic."""

from __future__ import annotations

import logging
import threading
from datetime import datetime, timedelta, timezone
from typing import TYPE_CHECKING

from . import desktop_context
from .schemas import IngestionResponse, ReminderCandidate
from .screen_guard import RISK_KINDS

if TYPE_CHECKING:
    from .api import HealthDeskService

log = logging.getLogger(__name__)


class DesktopReminderGate:
    """One broker per local service. Model calls never run on the collection thread."""

    def __init__(self, service: HealthDeskService) -> None:
        self.service = service
        self.repository = service.repository
        self._lock = threading.Lock()
        self._until: dict[str, datetime] = {}
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        self._stop.clear()
        self._thread = threading.Thread(target=self._poll, name="desktop-review", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread:
            self.repository.reminders_pending.set()  # Wake a sleeping worker on shutdown.
            self._thread.join()

    def _poll(self) -> None:
        while not self._stop.is_set():
            self.repository.reminders_pending.wait()
            if self._stop.wait(4):
                return
            try:
                self.dispatch()
            except Exception:
                log.exception("Failed to review pending reminders")

    def _blocked(self) -> bool:
        return desktop_context.desktop_blocked(self.repository)

    def dispatch(
        self, incoming: list[ReminderCandidate] | None = None, event_id: int = 0,
    ) -> IngestionResponse:
        result = IngestionResponse(event_id=event_id)
        if not incoming and not self.repository.due_reminder_decisions(limit=1):
            return result
        # Do not hold the SQLite lock during model execution. Another update can
        # change the desktop state or report that the user already took a break.
        with self._lock:
            new = incoming or []
            if self._blocked():
                for candidate in new:
                    self.repository.defer_desktop_need(candidate)
                if new:
                    result.reminder_decision = "defer"
                return result

            now = datetime.now(timezone.utc)
            cooldown = timedelta(seconds=self.repository.get_thresholds().proactive_cooldown_sec)
            grouped: dict[str, ReminderCandidate] = {}
            pending: dict[str, list[str]] = {}
            for row_id, candidate in self.service.deferred_reminders.due_reviews(now):
                grouped[candidate.cooldown_key] = candidate
                pending.setdefault(candidate.cooldown_key, []).append(row_id)
            for candidate in new:
                key = candidate.cooldown_key
                if key not in grouped or grouped[key].observed_at <= candidate.observed_at:
                    grouped[key] = candidate

            choices = sorted(grouped.values(), key=lambda c: c.priority, reverse=True)
            for index, candidate in enumerate(choices):
                key = candidate.cooldown_key
                row_ids = pending.get(key, [])
                user = candidate.user_id
                if self._blocked() or self._until.get(user, now) > now:
                    for item in choices[index:]:
                        if item.cooldown_key not in pending:
                            self.repository.defer_desktop_need(item)
                    result.reminder_decision = "defer"
                    break
                previous = self.repository.last_completed_effect(key)
                if previous and previous["completed_at"]:
                    last_at = datetime.fromisoformat(previous["completed_at"])
                    if now - last_at < cooldown:
                        # No model calls during cooldown. Keep a pending review for
                        # newer evidence and acknowledge only actual duplicates.
                        if previous["candidate_id"] == candidate.candidate_id:
                            self._ack(row_ids)
                        result.reminder_decision = "defer" if row_ids else "suppress"
                        continue

                try:
                    response = self.service.runtime.run_reminder_candidate(candidate)
                except Exception:
                    for item in choices[index:]:
                        if item.cooldown_key not in pending:
                            self.repository.defer_desktop_need(item)
                    self._until[user] = now + timedelta(seconds=60)
                    raise
                decision = response.decision
                result.trace_id = response.output.trace_id
                result.reminder_decision = decision.action if decision is not None else "suppress"
                if response.stop_reason == "desktop_blocked":
                    if not row_ids:
                        self.repository.defer_desktop_need(candidate)
                    result.reminder_decision = "defer"
                    continue
                if not decision or decision.action != "notify_now":
                    # A proposal is not a decision. Close old rows only after a
                    # persisted suppression or a newly scheduled planner deferral.
                    if (decision and decision.action in {"defer", "suppress"}
                            and self.repository.has_reminder_action(
                                result.trace_id, candidate.candidate_id, decision.action,
                            )):
                        self._ack(row_ids)
                    elif row_ids:
                        self._until[user] = now + timedelta(seconds=60)
                    continue
                token = decision.effect.idempotency_key if decision.effect else ""
                effect = self.repository.effect(token) if token else None
                if not (effect and effect["trace_id"] == result.trace_id
                        and effect["status"] == "completed"
                        and effect["result"].get("ready_to_publish")):
                    result.reminder_decision = "suppress"
                    if (response.stop_reason == "duplicate_effect" and effect
                            and effect["status"] == "completed"
                            and effect["candidate_id"] == candidate.candidate_id):
                        self._ack(row_ids)
                    elif row_ids:
                        self._until[user] = now + timedelta(seconds=60)
                    continue

                # A meeting can begin, or the user can recover, during slow planning.
                current = datetime.now(timezone.utc)
                if row_ids:
                    status, checked = self.service.deferred_reminders.review(candidate, current)
                else:
                    status, checked = "ready", candidate
                if not checked or self._blocked() or self.repository.get_reminder_policy().mute_proactive:
                    self.repository.withhold_notification(
                        result.trace_id, token, effect["result"]["decision_id"]
                    )
                    if not checked and status != "pending":
                        for row_id in row_ids:
                            self.repository.update_reminder_decision(row_id, status)
                        result.reminder_decision = "suppress"
                    else:
                        if not row_ids:
                            self.repository.defer_desktop_need(candidate)
                        result.reminder_decision = "defer"
                    continue

                result.proactive_action = response.output.pet_action
                self.service.events.publish(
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
                        "message": result.proactive_action.message,
                        "trace_id": result.trace_id,
                    },
                )
                # Only the committed notification knows which assessment triggered it.
                # Model-generated text and regular /agent/run events cannot opt in.
                action = result.proactive_action.model_dump(mode="json")
                if candidate.kind in RISK_KINDS:
                    action.update(reminder_kind=candidate.kind, candidate_id=candidate.candidate_id)
                self.service.events.publish("pet_action", action)
                self._ack(row_ids)
                if pending or index + 1 < len(choices):
                    self._until[user] = current + cooldown
                for item in choices[index + 1:]:
                    if item.cooldown_key not in pending:
                        self.repository.defer_desktop_need(item)
                break
        return result

    def _ack(self, row_ids: list[str]) -> None:
        for row_id in row_ids:
            self.repository.update_reminder_decision(row_id, "completed")
