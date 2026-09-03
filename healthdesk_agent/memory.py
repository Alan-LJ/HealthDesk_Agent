"""Thread-scoped context, durable user memory and token-budget compaction.

The conversation database is the auditable source of truth.  LangGraph
checkpoints keep resumable execution state, while this module builds a small,
model-facing projection without deleting the original messages.
"""

from __future__ import annotations

import hashlib
import json
import logging
import math
import os
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

import numpy as np

from .rag.embeddings import (
    MEMORY_DEFAULT_EMBEDDING_MODEL,
    FastEmbedder,
    memory_embedding_profile,
)
from .memory_profile import MemoryProfileService
from .profile_graph import ProfileGraphProjector, ProfileGraphQueryService
from .graph_rules import RELATION_LABELS
from .memory_rules import canonical_entities_for_text, query_aliases
from .repository import AgentRepository
from .schemas import MemoryWriteReceipt


_CJK_RE = re.compile(r"[\u3400-\u9fff]")
_WORD_RE = re.compile(r"[A-Za-z0-9_]+|[\u3400-\u9fff]")
_SENTENCE_RE = re.compile(r"(?<=[。！？!?；;])\s*|\n+")
_MEMORY_TRIGGERS = (
    "请记住",
    "记住",
    "以后",
    "后续",
    "下次",
    "提醒我",
    "我喜欢",
    "我偏好",
    "我习惯",
    "我希望",
    "我需要",
    "我使用",
    "我正在使用",
    "我的设备",
    "我的目标",
    "i prefer",
    "i like",
    "remember",
    "remind me",
    "my device",
    "my goal",
)


def _bounded_environment_int(name: str, default: int, minimum: int, maximum: int) -> int:
    try:
        value = int(os.getenv(name, str(default)))
    except ValueError:
        value = default
    return max(minimum, min(value, maximum))


def estimate_tokens(value: str) -> int:
    """Cheap, deterministic estimate suitable for mixed Chinese/English text."""

    value = value or ""
    cjk = len(_CJK_RE.findall(value))
    non_cjk = len(_CJK_RE.sub("", value))
    return max(1, cjk + math.ceil(non_cjk / 4)) if value else 0


@dataclass(frozen=True, slots=True)
class ContextBudget:
    total_input: int = 12_000
    current_request: int = 1_000
    recent_messages: int = 2_500
    thread_summary: int = 1_200
    recalled_memories: int = 1_200
    tool_observations: int = 1_000
    rag_visual_evidence: int = 3_200
    fixed_and_margin: int = 1_900

    @classmethod
    def from_environment(cls) -> "ContextBudget":
        total = _bounded_environment_int(
            "HDA_CONTEXT_TOKEN_BUDGET", 12_000, 4_000, 200_000
        )
        scale = total / 12_000
        values = {
            "current_request": max(1, round(1_000 * scale)),
            "recent_messages": max(1, round(2_500 * scale)),
            "thread_summary": max(1, round(1_200 * scale)),
            "recalled_memories": max(1, round(1_200 * scale)),
            "tool_observations": max(1, round(1_000 * scale)),
            "rag_visual_evidence": max(1, round(3_200 * scale)),
            "fixed_and_margin": max(1, round(1_900 * scale)),
        }
        values["fixed_and_margin"] += total - sum(values.values())
        return cls(total_input=total, **values)


def _clip_text(value: str, token_limit: int) -> str:
    value = (value or "").strip()
    if estimate_tokens(value) <= token_limit:
        return value
    low, high = 0, len(value)
    while low < high:
        middle = (low + high + 1) // 2
        if estimate_tokens(value[:middle]) <= token_limit:
            low = middle
        else:
            high = middle - 1
    return value[:low].rstrip() + "…"


def _lexical_similarity(left: str, right: str) -> float:
    left_tokens = set(token.lower() for token in _WORD_RE.findall(left))
    right_tokens = set(token.lower() for token in _WORD_RE.findall(right))
    if not left_tokens or not right_tokens:
        return 0.0
    return len(left_tokens & right_tokens) / math.sqrt(len(left_tokens) * len(right_tokens))


class ConversationMemoryManager:
    """Build bounded context and manage explicit, user-scoped durable memories."""

    def __init__(
        self,
        repository: AgentRepository,
        *,
        budget: ContextBudget | None = None,
        embedder: Any | None = None,
        reasoner: Any | None = None,
        graph_projector: ProfileGraphProjector | None = None,
        graph_query: ProfileGraphQueryService | None = None,
    ) -> None:
        self.repository = repository
        self.log = logging.getLogger(__name__)
        self.budget = budget or ContextBudget.from_environment()
        self._embedder = embedder
        self._embedder_attempted = embedder is not None
        self._context_page_size = _bounded_environment_int(
            "HDA_CONTEXT_PAGE_SIZE", 50, 10, 200
        )
        self._max_recent_messages = _bounded_environment_int(
            "HDA_CONTEXT_MAX_RECENT_MESSAGES", 500, 50, 5_000
        )
        self._compaction_batch_messages = _bounded_environment_int(
            "HDA_CONTEXT_COMPACTION_BATCH_MESSAGES", 200, 20, 1_000
        )
        self._compaction_batch_tokens = _bounded_environment_int(
            "HDA_CONTEXT_COMPACTION_BATCH_TOKENS", 6_000, 1_000, 20_000
        )
        self.graph_projector = graph_projector or ProfileGraphProjector(repository)
        self.graph_query = graph_query or ProfileGraphQueryService(
            repository, self.graph_projector
        )
        self.profile = MemoryProfileService(
            repository,
            reasoner=reasoner,
            embed_memory=self._embed_memory,
            project_profile=self.graph_projector.rebuild_user,
        )

    def _graph_memory_results(
        self, user_id: str, query: str, *, limit: int
    ) -> list[dict[str, Any]]:
        cues = (
            "画像", "偏好", "喜欢", "习惯", "经历", "受伤", "骨折", "脚伤",
            "怎么来的", "原因", "适合", "记得", "remember", "preference",
        )
        if not canonical_entities_for_text(query) and not any(
            cue in query.lower() for cue in cues
        ):
            return []
        try:
            result = self.graph_query.query(user_id, query, depth=3)
        except Exception as exc:
            self.log.warning("Profile graph query unavailable; memory fallback active: %s", exc)
            return []
        node_map = {node.node_id: node for node in result.snapshot.nodes}
        edge_map = {edge.edge_id: edge for edge in result.snapshot.edges}
        values: list[dict[str, Any]] = []
        now = datetime.now(timezone.utc).isoformat()
        for path in result.paths[: max(1, min(limit, 5))]:
            pieces: list[str] = []
            for index, edge_id in enumerate(path.edge_ids):
                edge = edge_map.get(edge_id)
                if edge is None or index + 1 >= len(path.node_ids):
                    continue
                source = node_map.get(edge.source_node_id)
                target = node_map.get(edge.target_node_id)
                if source is None or target is None:
                    continue
                label = RELATION_LABELS.get(edge.relation_type, edge.relation_type)
                pieces.append(f"{source.label} {label} {target.label}")
            content = "；".join(pieces)
            if not content:
                continue
            values.append(
                {
                    "memory_id": f"graph:{path.path_id}",
                    "memory_type": "semantic",
                    "canonical_key": f"profile_graph:{path.path_id}",
                    "content": content,
                    "importance": 0.95,
                    "confidence": min(
                        (edge_map[item].confidence for item in path.edge_ids if item in edge_map),
                        default=0.0,
                    ),
                    "updated_at": now,
                    "score": path.score + 0.25,
                    "relations": [],
                    "source_kind": "personal_profile",
                    "graph_path_id": path.path_id,
                    "graph_node_ids": path.node_ids,
                    "graph_edge_ids": path.edge_ids,
                    "evidence_ids": path.evidence_ids,
                }
            )
        return values

    def _get_embedder(self) -> Any | None:
        if os.getenv("HDA_MEMORY_DENSE", "1").strip().lower() in {"0", "false", "no"}:
            return None
        if not self._embedder_attempted:
            self._embedder_attempted = True
            try:
                cache = Path(os.getenv("HDA_MEMORY_MODEL_DIR", "data/rag/models"))
                model_name = os.getenv(
                    "HDA_MEMORY_EMBEDDING_MODEL",
                    MEMORY_DEFAULT_EMBEDDING_MODEL,
                )
                self._embedder = FastEmbedder(
                    memory_embedding_profile(model_name),
                    cache,
                )
            except Exception as exc:  # pragma: no cover - depends on optional model cache
                self.log.warning("Memory embedding unavailable; lexical fallback active: %s", exc)
                self._embedder = None
        return self._embedder

    def ensure_thread(self, user_id: str, thread_id: str, *, title: str = "") -> None:
        self.repository.ensure_conversation_thread(user_id, thread_id, title=title)

    @staticmethod
    def _message_token_cost(message: dict[str, Any]) -> int:
        return int(message.get("token_count") or estimate_tokens(str(message["content"])))

    def _recent_message_window(self, user_id: str, thread_id: str) -> dict[str, Any]:
        selected_newest_first: list[dict[str, Any]] = []
        used = 0
        pages_loaded = 0
        rows_loaded = 0
        before_row_id: int | None = None
        stopped = False
        reached_scan_limit = False
        while len(selected_newest_first) < self._max_recent_messages:
            page_limit = min(
                self._context_page_size,
                self._max_recent_messages - len(selected_newest_first),
            )
            page = self.repository.conversation_message_page(
                user_id,
                thread_id,
                limit=page_limit,
                before_row_id=before_row_id,
                newest_first=True,
            )
            pages_loaded += 1
            rows_loaded += len(page)
            if not page:
                break
            for message in page:
                cost = self._message_token_cost(message)
                if selected_newest_first and used + cost > self.budget.recent_messages:
                    stopped = True
                    break
                clipped = dict(message)
                if cost > self.budget.recent_messages:
                    clipped["content"] = _clip_text(
                        str(clipped["content"]), self.budget.recent_messages
                    )
                    cost = estimate_tokens(str(clipped["content"]))
                selected_newest_first.append(clipped)
                used += cost
                if used >= self.budget.recent_messages:
                    stopped = True
                    break
            if stopped or len(page) < page_limit:
                break
            before_row_id = int(page[-1]["row_id"])
        if len(selected_newest_first) >= self._max_recent_messages and not stopped:
            reached_scan_limit = True
        selected = list(reversed(selected_newest_first))
        return {
            "messages": selected,
            "tokens": used,
            "pages_loaded": pages_loaded,
            "rows_loaded": rows_loaded,
            "scan_limit_reached": reached_scan_limit,
        }

    def recent_context(self, user_id: str, thread_id: str) -> dict[str, Any]:
        window = self._recent_message_window(user_id, thread_id)
        selected = list(window["messages"])
        summary = self.repository.get_thread_summary(user_id, thread_id)
        summary_value = dict((summary or {}).get("summary") or {})
        if summary_value:
            encoded = json.dumps(summary_value, ensure_ascii=False)
            if estimate_tokens(encoded) > self.budget.thread_summary:
                summary_value = {"summary": _clip_text(encoded, self.budget.thread_summary)}
        return {
            "recent_messages": [
                {
                    "message_id": item["message_id"],
                    "role": item["role"],
                    "content": item["content"],
                    "created_at": item["created_at"],
                }
                for item in selected
            ],
            "thread_summary": summary_value,
            "recent_message_tokens": int(window["tokens"]),
            "recent_message_pages_loaded": int(window["pages_loaded"]),
            "recent_message_rows_loaded": int(window["rows_loaded"]),
            "recent_message_scan_limit_reached": bool(window["scan_limit_reached"]),
            "summary_tokens": estimate_tokens(json.dumps(summary_value, ensure_ascii=False)),
        }

    def _embed_memory(self, memory_id: str, content: str) -> None:
        embedder = self._get_embedder()
        if embedder is None:
            return
        try:
            vector = np.asarray(embedder.passages([content])[0], dtype=np.float32)
            self.repository.save_memory_embedding(
                memory_id,
                getattr(embedder, "model_name", MEMORY_DEFAULT_EMBEDDING_MODEL),
                vector,
            )
        except Exception as exc:  # pragma: no cover - defensive optional fallback
            self.log.warning("Unable to embed memory %s: %s", memory_id, exc)

    @staticmethod
    def _memory_type(sentence: str) -> str:
        lowered = sentence.lower()
        if any(token in lowered for token in ("提醒", "下次", "以后", "后续", "remind")):
            return "procedural"
        if any(token in lowered for token in ("喜欢", "偏好", "习惯", "设备", "目标", "prefer", "device", "goal")):
            return "semantic"
        return "episodic"

    def extract_explicit_memories(
        self,
        user_id: str,
        thread_id: str,
        message_id: str,
        text: str,
    ) -> list[dict[str, Any]]:
        """Compatibility wrapper around the structured profile pipeline."""

        receipt = self.process_user_message(
            user_id=user_id,
            thread_id=thread_id,
            message_id=message_id,
            text=text,
        )
        return [item.model_dump(mode="json") for item in receipt.stored_facts]

    def process_user_message(
        self,
        *,
        user_id: str,
        thread_id: str,
        message_id: str,
        text: str,
    ) -> MemoryWriteReceipt:
        return self.profile.process_message(
            user_id=user_id,
            thread_id=thread_id,
            message_id=message_id,
            text=text,
        )

    def search_memories(
        self,
        user_id: str,
        query: str,
        *,
        limit: int = 5,
    ) -> list[dict[str, Any]]:
        expanded_query = " ".join(query_aliases(query))
        candidates = self.repository.user_memories(user_id, limit=1000)
        graph_results = self._graph_memory_results(user_id, query, limit=limit)
        related_keys = self.repository.related_memory_keys(
            user_id,
            canonical_entities_for_text(query),
        )
        query_vector: np.ndarray | None = None
        embedder = self._get_embedder()
        if embedder is not None:
            try:
                query_vector = np.asarray(embedder.query(expanded_query), dtype=np.float32)
            except Exception as exc:  # pragma: no cover - optional model failure
                self.log.warning("Memory query embedding failed: %s", exc)
        now = datetime.now(timezone.utc)
        general_memory_query = any(
            token in query.lower()
            for token in ("记得", "记忆", "偏好", "习惯", "提醒", "remember", "memory", "preference")
        )
        scored: list[tuple[float, dict[str, Any]]] = []
        for item in candidates:
            semantic = _lexical_similarity(expanded_query, str(item["content"]))
            vector = item.get("embedding")
            if query_vector is not None and isinstance(vector, np.ndarray):
                current_model = str(getattr(embedder, "model_name", "") or "")
                stored_model = str(item.get("embedding_model") or "")
                stored_dimensions = int(item.get("embedding_dimensions") or 0)
                compatible = (
                    vector.shape == query_vector.shape
                    and bool(current_model)
                    and stored_model == current_model
                    and stored_dimensions == int(query_vector.size)
                )
                if compatible:
                    denominator = float(
                        np.linalg.norm(query_vector) * np.linalg.norm(vector)
                    )
                    if denominator:
                        semantic = max(
                            semantic,
                            float(np.dot(query_vector, vector) / denominator),
                        )
            relation_match = str(item["canonical_key"]) in related_keys
            if semantic < 0.05 and not general_memory_query and not relation_match:
                continue
            updated = datetime.fromisoformat(str(item["updated_at"]))
            if updated.tzinfo is None:
                updated = updated.replace(tzinfo=timezone.utc)
            age_days = max(0.0, (now - updated.astimezone(timezone.utc)).total_seconds() / 86400)
            recency = math.exp(-age_days / 180)
            entity = 1.0 if _lexical_similarity(expanded_query, str(item["content"])) > 0 else 0.0
            score = (
                0.55 * max(0.0, semantic)
                + 0.20 * recency
                + 0.15 * float(item["importance"])
                + 0.10 * entity
                + (0.25 if relation_match else 0.0)
            )
            scored.append((score, item))
        result = []
        used_tokens = 0
        for score, item in sorted(scored, key=lambda value: value[0], reverse=True):
            if score < 0.18:
                continue
            cost = estimate_tokens(str(item["content"]))
            if result and used_tokens + cost > self.budget.recalled_memories:
                break
            public = {key: value for key, value in item.items() if key != "embedding"}
            public["score"] = round(score, 6)
            public["relations"] = self.repository.memory_relations(
                user_id,
                source_canonical_key=str(item["canonical_key"]),
            )
            result.append(public)
            used_tokens += cost
            if len(result) >= max(1, min(limit, 12)):
                break
        combined: list[dict[str, Any]] = []
        seen_keys: set[str] = set()
        for item in sorted(
            [*graph_results, *result],
            key=lambda value: float(value.get("score") or 0.0),
            reverse=True,
        ):
            dedupe_key = str(item.get("canonical_key") or item.get("content"))
            if dedupe_key in seen_keys:
                continue
            seen_keys.add(dedupe_key)
            combined.append(item)
            if len(combined) >= max(1, min(limit, 12)):
                break
        memory_ids = [
            str(item["memory_id"])
            for item in combined
            if item.get("memory_id") and not str(item["memory_id"]).startswith("graph:")
        ]
        if memory_ids:
            self.repository.touch_memories(memory_ids)
        return combined

    @staticmethod
    def _local_summary(previous: dict[str, Any], messages: list[dict[str, Any]]) -> dict[str, Any]:
        result = {
            "stable_facts": list(previous.get("stable_facts") or []),
            "user_preferences": list(previous.get("user_preferences") or []),
            "decisions": list(previous.get("decisions") or []),
            "open_questions": list(previous.get("open_questions") or []),
            "device_context": list(previous.get("device_context") or []),
            "health_constraints": list(previous.get("health_constraints") or []),
            "source_message_ids": list(previous.get("source_message_ids") or []),
        }
        for message in messages:
            content = str(message["content"]).strip()
            if not content:
                continue
            role = str(message["role"])
            lowered = content.lower()
            target = "stable_facts"
            if role == "user" and any(token in lowered for token in ("喜欢", "偏好", "习惯", "希望", "prefer")):
                target = "user_preferences"
            elif role == "user" and any(token in lowered for token in ("设备", "polar", "ble", "传感器")):
                target = "device_context"
            elif any(token in lowered for token in ("决定", "采用", "批准", "方案")):
                target = "decisions"
            elif role == "user" and ("？" in content or "?" in content):
                target = "open_questions"
            excerpt = _clip_text(content, 180)
            if excerpt not in result[target]:
                result[target].append(excerpt)
            message_id = str(message["message_id"])
            if message_id not in result["source_message_ids"]:
                result["source_message_ids"].append(message_id)
        for key in result:
            result[key] = result[key][-20:]
        return result

    def compact_thread(
        self,
        user_id: str,
        thread_id: str,
        *,
        summarizer: Callable[[dict[str, Any], list[dict[str, Any]]], dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        existing = self.repository.get_thread_summary(user_id, thread_id) or {}
        through_row_id = int(existing.get("through_row_id") or 0)
        window = self._recent_message_window(user_id, thread_id)
        retained = list(window["messages"])
        if not retained:
            return existing
        retain_from_row_id = int(retained[0]["row_id"])
        pending: list[dict[str, Any]] = []
        used = 0
        pages_loaded = 0
        after_row_id = through_row_id
        stop = False
        while len(pending) < self._compaction_batch_messages:
            page_limit = min(
                self._context_page_size,
                self._compaction_batch_messages - len(pending),
            )
            page = self.repository.conversation_message_page(
                user_id,
                thread_id,
                limit=page_limit,
                before_row_id=retain_from_row_id,
                after_row_id=after_row_id,
                newest_first=False,
            )
            pages_loaded += 1
            if not page:
                break
            for item in page:
                cost = self._message_token_cost(item)
                if pending and used + cost > self._compaction_batch_tokens:
                    stop = True
                    break
                pending.append(item)
                used += cost
                after_row_id = int(item["row_id"])
                if used >= self._compaction_batch_tokens:
                    stop = True
                    break
            if stop or len(page) < page_limit:
                break
        if not pending:
            return existing
        cutoff = int(pending[-1]["row_id"])
        previous_summary = dict(existing.get("summary") or {})
        try:
            summary = (
                summarizer(previous_summary, pending)
                if summarizer is not None
                else self._local_summary(previous_summary, pending)
            )
        except Exception as exc:  # pragma: no cover - network summarizer fallback
            self.log.warning("Semantic history compression failed; using local fallback: %s", exc)
            summary = self._local_summary(previous_summary, pending)
        encoded = json.dumps(summary, ensure_ascii=False)
        if estimate_tokens(encoded) > self.budget.thread_summary:
            source_message_ids = [
                *list(previous_summary.get("source_message_ids") or []),
                *[item["message_id"] for item in pending],
            ]
            summary = {
                "summary": _clip_text(encoded, self.budget.thread_summary),
                "source_message_ids": list(dict.fromkeys(source_message_ids))[-40:],
            }
        remaining = self.repository.conversation_message_page(
            user_id,
            thread_id,
            limit=1,
            before_row_id=retain_from_row_id,
            after_row_id=cutoff,
            newest_first=False,
        )
        pages_loaded += 1
        result = self.repository.save_thread_summary(
            user_id,
            thread_id,
            summary,
            through_row_id=cutoff,
        )
        result["_compaction"] = {
            "messages": len(pending),
            "tokens": used,
            "pages_loaded": pages_loaded,
            "remaining_backlog": bool(remaining),
        }
        return result

    def context_stats(
        self,
        context: dict[str, Any],
        memories: list[dict[str, Any]],
        task: str,
    ) -> dict[str, Any]:
        recent_tokens = int(context.get("recent_message_tokens") or 0)
        summary_tokens = int(context.get("summary_tokens") or 0)
        memory_tokens = estimate_tokens(
            json.dumps([item.get("content") for item in memories], ensure_ascii=False)
        )
        request_tokens = estimate_tokens(task)
        projected = (
            self.budget.fixed_and_margin
            + request_tokens
            + recent_tokens
            + summary_tokens
            + memory_tokens
        )
        return {
            "budget": self.budget.total_input,
            "projected_tokens": projected,
            "current_request_tokens": request_tokens,
            "recent_message_tokens": recent_tokens,
            "recent_message_pages_loaded": int(
                context.get("recent_message_pages_loaded") or 0
            ),
            "recent_message_rows_loaded": int(
                context.get("recent_message_rows_loaded") or 0
            ),
            "recent_message_scan_limit_reached": bool(
                context.get("recent_message_scan_limit_reached", False)
            ),
            "thread_summary_tokens": summary_tokens,
            "recalled_memory_tokens": memory_tokens,
            "tool_observation_tokens": 0,
            "rag_evidence_tokens": 0,
            "fixed_and_margin_tokens": self.budget.fixed_and_margin,
            "remaining_tokens": max(0, self.budget.total_input - projected),
        }
