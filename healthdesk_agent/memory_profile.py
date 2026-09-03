"""Auditable extraction, normalization and projection of durable user profile facts."""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

from .memory_rules import (
    ALL_MEMORY_TRIGGERS,
    CORRECTION_TRIGGERS,
    DELETION_TRIGGERS,
    DEVICE_TRIGGERS,
    ENTITY_ALIASES,
    EXPLICIT_MEMORY_TRIGGERS,
    HEALTH_TRIGGERS,
    HYPOTHETICAL_MARKERS,
    IDENTITY_TRIGGERS,
    NEED_GOAL_TRIGGERS,
    NEGATIVE_PREFERENCE_TRIGGERS,
    POSITIVE_PREFERENCE_TRIGGERS,
    RULESET_VERSION,
    SIGNAL_WEIGHTS,
    THIRD_PERSON_MARKERS,
    canonical_entities_for_text,
    canonical_entity_for_text,
)
from .memory_review import MemoryDecisionPolicy, MemorySemanticReviewer
from .schemas import (
    MemoryBackfillCandidate,
    MemoryBackfillCommitResult,
    MemoryBackfillPreview,
    MemoryDecisionOutcome,
    MemoryDeletedFact,
    MemoryExtractionResult,
    MemoryFactCandidate,
    MemoryRelation,
    MemorySkippedFact,
    MemoryStoredFact,
    MemoryWriteReceipt,
    NormalizedMemorySignal,
)
from .repository import AgentRepository


_CLAUSE_RE = re.compile(r"(?<=[。！？!?；;])\s*|\n+|，|,(?!\d)|并且|而且|另外|同时|以及|、")
_QUESTION_RE = re.compile(r"[？?]|(?:呢|吗|么|什么|为何|为什么|如何|多少)\s*$")
_TRIM_RE = re.compile(r"^[\s：:，,。；;、-]+|[\s：:，,。；;、-]+$")


@dataclass(frozen=True, slots=True)
class CandidateContext:
    text: str
    explicit_scope: bool
    has_candidate: bool
    is_question: bool


class MemoryCandidateDetector:
    def detect(self, text: str) -> CandidateContext:
        value = str(text or "").strip()
        lowered = value.lower()
        explicit = any(trigger in lowered for trigger in EXPLICIT_MEMORY_TRIGGERS)
        is_question = bool(_QUESTION_RE.search(value))
        has_candidate = explicit or is_question or any(
            trigger in lowered for trigger in ALL_MEMORY_TRIGGERS
        )
        return CandidateContext(
            text=value,
            explicit_scope=explicit,
            has_candidate=has_candidate,
            is_question=is_question,
        )


class MemoryFactExtractor:
    def __init__(self, reasoner: Any | None = None) -> None:
        self.reasoner = reasoner
        self.detector = MemoryCandidateDetector()
        self.decision_policy = MemoryDecisionPolicy()
        self.semantic_reviewer = MemorySemanticReviewer(reasoner, self.decision_policy)

    @staticmethod
    def _strip_control_words(value: str) -> str:
        result = _TRIM_RE.sub("", value)
        for trigger in EXPLICIT_MEMORY_TRIGGERS:
            result = result.replace(trigger, "")
        return _TRIM_RE.sub("", result)

    @staticmethod
    def _fact(
        *,
        category: str,
        entity: str,
        evidence: str,
        context: CandidateContext,
        polarity: str = "positive",
        signal_kind: str = "explicit_statement",
        temporal_scope: str = "stable",
        sensitivity: str = "normal",
        confidence: float = 0.9,
        value: Any = None,
    ) -> MemoryFactCandidate | None:
        entity_value = _TRIM_RE.sub("", entity)
        evidence_value = _TRIM_RE.sub("", evidence)
        if not entity_value or not evidence_value:
            return None
        effective_signal = signal_kind
        if context.explicit_scope and signal_kind not in {"correction", "deletion", "question"}:
            effective_signal = "explicit_instruction"
            confidence = max(confidence, 0.95)
        return MemoryFactCandidate(
            category=category,
            entity=entity_value[:160],
            value=entity_value[:300] if value is None else value,
            polarity=polarity,
            signal_kind=effective_signal,
            temporal_scope=temporal_scope,
            sensitivity=sensitivity,
            confidence=confidence,
            evidence_text=evidence_value[:600],
            scope_explicit=context.explicit_scope,
        )

    def _extract_clause(
        self,
        raw_clause: str,
        context: CandidateContext,
    ) -> list[MemoryFactCandidate]:
        clause = self._strip_control_words(raw_clause)
        if len(clause) < 2:
            return []
        facts: list[MemoryFactCandidate] = []

        deletion = any(trigger in clause for trigger in DELETION_TRIGGERS)
        correction = any(trigger in clause for trigger in CORRECTION_TRIGGERS)

        negative_match = re.search(
            r"我(?:不喜欢|不爱|讨厌|不想|不吃|不做|需要避免)(?P<entity>.+)",
            clause,
        )
        if negative_match:
            fact = self._fact(
                category="aversion",
                entity=negative_match.group("entity"),
                evidence=clause,
                context=context,
                polarity="negative",
                signal_kind="deletion" if deletion else "explicit_statement",
            )
            return [fact] if fact else []

        preference_match = re.search(
            r"我(?:很喜欢|挺喜欢|最喜欢|比较喜欢|更喜欢|喜欢|偏爱|偏好|爱)(?P<entity>.+)",
            clause,
        )
        if preference_match:
            fact = self._fact(
                category="preference",
                entity=preference_match.group("entity"),
                evidence=clause,
                context=context,
                signal_kind="deletion" if deletion else "explicit_statement",
            )
            return [fact] if fact else []

        health_match = re.search(
            r"我(?:有|患有|被诊断为|过敏(?:于)?)(?P<entity>.+)",
            clause,
        )
        if health_match:
            fact = self._fact(
                category="health_constraint",
                entity=health_match.group("entity"),
                evidence=clause,
                context=context,
                sensitivity="health_sensitive",
            )
            return [fact] if fact else []

        if "骨折" in clause or "受过伤" in clause or "受伤" in clause:
            if "我" in clause or context.explicit_scope:
                fact = self._fact(
                    category="health_history",
                    entity=clause.replace("我曾经", "").replace("我以前", "").replace("我", ""),
                    evidence=clause,
                    context=context,
                    temporal_scope="historical",
                    sensitivity="health_sensitive",
                )
                return [fact] if fact else []

        stopped_habit = re.search(r"我(?:现在)?不(?!是)(?:再)?(?P<entity>.+)", clause)
        if stopped_habit:
            fact = self._fact(
                category="habit",
                entity=stopped_habit.group("entity").removesuffix("了"),
                evidence=clause,
                context=context,
                polarity="negative",
                signal_kind="correction",
                temporal_scope="current",
            )
            return [fact] if fact else []

        habit_match = re.search(
            r"我(?:习惯|通常|一般|经常|常常|平时|每天|每周|一直|最近|正在|开始|停止|坚持|会)(?P<entity>.+)",
            clause,
        )
        if habit_match:
            fact = self._fact(
                category="habit",
                entity=habit_match.group("entity"),
                evidence=clause,
                context=context,
                signal_kind="correction" if correction else "habit_statement",
                temporal_scope="current",
            )
            return [fact] if fact else []

        device_match = re.search(
            r"(?:我(?:正在使用|使用|在用|常用|用|戴的是)|我的(?:设备|手表|传感器)(?:是|为)?)(?P<entity>.+)",
            clause,
        )
        if device_match:
            fact = self._fact(
                category="device",
                entity=device_match.group("entity"),
                evidence=clause,
                context=context,
            )
            return [fact] if fact else []

        identity_match = re.search(
            r"(?:我的名字是|我的职业是|我的工作是|我是|我叫|叫我)(?P<entity>.+)",
            clause,
        )
        if identity_match:
            fact = self._fact(
                category="identity",
                entity=identity_match.group("entity"),
                evidence=clause,
                context=context,
            )
            return [fact] if fact else []

        explicit_goal_match = re.search(
            r"(?:我的目标是|我的目标为|我的计划是|我打算|我准备|我想达到|我想坚持)"
            r"(?P<entity>.+)",
            clause,
        )
        if explicit_goal_match:
            fact = self._fact(
                category="goal",
                entity=explicit_goal_match.group("entity"),
                evidence=clause,
                context=context,
                temporal_scope="future",
            )
            return [fact] if fact else []

        ambiguous_match = re.search(
            r"我(?:希望|想要|期望|更希望|需要|得|必须|想|关注)(?P<entity>.+)",
            clause,
        )
        if ambiguous_match:
            fact = self._fact(
                category="goal",
                entity=ambiguous_match.group("entity"),
                evidence=clause,
                context=context,
                temporal_scope="future",
                confidence=0.75,
            )
            return [fact] if fact else []

        if deletion:
            matched_alias = next(
                (
                    alias
                    for aliases in ENTITY_ALIASES.values()
                    for alias in aliases
                    if alias.lower() in clause.lower()
                ),
                None,
            )
            if matched_alias:
                fact = self._fact(
                    category="stable_fact",
                    entity=matched_alias,
                    evidence=clause,
                    context=context,
                    signal_kind="deletion",
                )
                return [fact] if fact else []

        if context.explicit_scope:
            bare_rules = (
                ("晨跑", "habit", "current", "normal"),
                ("控制饮食", "health_constraint", "stable", "health_sensitive"),
                ("加强运动", "goal", "future", "normal"),
                ("唱歌好听", "stable_fact", "stable", "normal"),
                ("脂肪肝", "health_constraint", "stable", "health_sensitive"),
                ("羽毛球", "habit", "current", "normal"),
                ("果冻", "stable_fact", "stable", "normal"),
            )
            for token, category, temporal_scope, sensitivity in bare_rules:
                if token in clause:
                    fact = self._fact(
                        category=category,
                        entity=clause,
                        evidence=clause,
                        context=context,
                        signal_kind=(
                            "habit_statement" if category == "habit" else "explicit_statement"
                        ),
                        temporal_scope=temporal_scope,
                        sensitivity=sensitivity,
                    )
                    if fact:
                        facts.append(fact)
                    break
        return facts

    def deterministic_extract(self, text: str) -> MemoryExtractionResult:
        context = self.detector.detect(text)
        if not context.has_candidate:
            return MemoryExtractionResult()
        facts: list[MemoryFactCandidate] = []
        frequency_correction = re.search(
            r"我不是每天(?P<entity>晨跑|早晨跑步|早上跑步|打羽毛球|打羽球|跑步|运动)"
            r".{0,12}(?:是|改成)(?P<frequency>每周(?:[一二三四五六七八九十\d]+)次)",
            context.text,
        )
        if frequency_correction:
            fact = self._fact(
                category="habit",
                entity=frequency_correction.group("entity"),
                evidence=frequency_correction.group(0),
                context=context,
                signal_kind="correction",
                temporal_scope="current",
                value={"frequency": frequency_correction.group("frequency")},
                confidence=0.98,
            )
            if fact:
                facts.append(fact)
        topic_correction = re.search(
            r"(?P<entity>甲醛|羽毛球|晨跑|脂肪肝).{0,8}只是关注.{0,8}"
            r"不是(?:偏好|目标)",
            context.text,
        )
        if topic_correction:
            fact = self._fact(
                category="topic_interest",
                entity=topic_correction.group("entity"),
                evidence=topic_correction.group(0),
                context=context,
                signal_kind="correction",
                value=True,
                confidence=0.98,
            )
            if fact:
                facts.append(fact)
        for clause in _CLAUSE_RE.split(context.text):
            facts.extend(self._extract_clause(clause, context))

        if context.is_question:
            for aliases in ENTITY_ALIASES.values():
                matched = next((alias for alias in aliases if alias.lower() in context.text.lower()), None)
                if matched:
                    fact = self._fact(
                        category="topic_interest",
                        entity=matched,
                        evidence=matched,
                        context=context,
                        signal_kind="question",
                        confidence=0.6,
                    )
                    if fact:
                        facts.append(fact)

        return MemoryExtractionResult(
            facts=self._deduplicate(facts),
            runtime="deterministic",
        )

    @staticmethod
    def _deduplicate(facts: list[MemoryFactCandidate]) -> list[MemoryFactCandidate]:
        result: list[MemoryFactCandidate] = []
        seen: set[tuple[str, str, str, str]] = set()
        for fact in facts:
            key = (
                fact.category,
                re.sub(r"\s+", "", fact.entity.lower()),
                fact.polarity,
                fact.signal_kind,
            )
            if key not in seen:
                seen.add(key)
                result.append(fact)
        return result[:24]

    def extract(self, text: str) -> MemoryExtractionResult:
        local = self.deterministic_extract(text)
        context = self.detector.detect(text)
        if not context.has_candidate:
            return local
        facts: list[MemoryFactCandidate] = []
        outcomes = []
        runtimes: list[str] = []
        clarification: list[str] = []
        for fact in local.facts:
            envelope = self.decision_policy.envelope(fact, context.text)
            if envelope.ambiguous:
                candidate, outcome = self.semantic_reviewer.review(envelope)
            else:
                candidate, outcome = self.decision_policy.accept_local(envelope)
            outcomes.append(outcome)
            runtimes.append(outcome.runtime)
            if candidate is not None:
                facts.append(candidate)
            if outcome.status == "clarification":
                clarification.append(outcome.entity)
        reviewed_runtime = next(
            (value for value in runtimes if value.startswith("openai_compatible:")),
            None,
        )
        fallback_runtime = next(
            (value for value in runtimes if value.startswith("deterministic_fallback:")),
            None,
        )
        return MemoryExtractionResult(
            facts=self._deduplicate(facts),
            runtime=(
                f"semantic_review:{reviewed_runtime}"
                if reviewed_runtime
                else fallback_runtime or "deterministic"
            ),
            review_outcomes=outcomes,
            needs_clarification=bool(clarification),
            clarification_candidates=list(dict.fromkeys(clarification))[:3],
        )


class MemoryFactValidator:
    def validate(self, candidate: MemoryFactCandidate, text: str) -> tuple[bool, str]:
        evidence = candidate.evidence_text.strip()
        if evidence not in text:
            return False, "evidence_not_in_source"
        if any(marker in evidence for marker in THIRD_PERSON_MARKERS) and "我" not in evidence:
            return False, "third_person_statement"
        if any(marker in evidence for marker in HYPOTHETICAL_MARKERS):
            return False, "hypothetical_statement"
        if candidate.category in {"health_constraint", "health_history"}:
            explicit_health = "我" in evidence and any(
                trigger in evidence for trigger in HEALTH_TRIGGERS
            )
            inherited_explicit = candidate.scope_explicit
            if not explicit_health and not inherited_explicit:
                return False, "health_requires_explicit_self_statement"
        if candidate.signal_kind == "question" and candidate.category != "topic_interest":
            return False, "question_cannot_create_fact"
        if candidate.category == "topic_interest" and candidate.signal_kind not in {
            "question",
            "correction",
            "explicit_statement",
            "explicit_instruction",
        }:
            return False, "topic_interest_requires_supported_signal"
        return True, ""


class MemoryCanonicalizer:
    @staticmethod
    def _fallback_entity(value: str) -> str:
        normalized = re.sub(r"[^0-9a-z\u3400-\u9fff]+", "", value.lower())
        digest = hashlib.sha256(normalized.encode("utf-8")).hexdigest()[:16]
        return f"text.{digest}"

    def normalize(
        self,
        candidate: MemoryFactCandidate,
        *,
        user_id: str,
        thread_id: str,
        message_id: str,
        source_text: str,
        observed_at: datetime | None = None,
        extractor: str = "deterministic",
    ) -> NormalizedMemorySignal:
        combined = f"{candidate.entity} {source_text}"
        canonical_entity: str | None = None
        if candidate.category == "health_history" and "骨折" in combined:
            canonical_entity = (
                "injury.right_ankle_fracture"
                if "右脚踝" in combined
                else "injury.ankle_fracture"
                if "脚踝" in combined
                else "injury.fracture"
            )
        if canonical_entity is None:
            canonical_entity = canonical_entity_for_text(candidate.entity, source_text)
        if canonical_entity is None:
            canonical_entity = self._fallback_entity(candidate.entity)
        signal_kind = candidate.signal_kind
        if candidate.scope_explicit and signal_kind not in {"correction", "deletion", "question"}:
            signal_kind = "explicit_instruction"
        weight = SIGNAL_WEIGHTS[signal_kind]
        relations: list[MemoryRelation] = []
        if candidate.category == "health_history" and canonical_entity.startswith("injury."):
            evidence = candidate.evidence_text
            relation_pattern = re.compile(
                r"(?:在.{0,24}(?:时|时候)|因为|由于|因(?:打|跑|运动)|导致|造成)"
            )
            if relation_pattern.search(evidence):
                for related_entity in canonical_entities_for_text(evidence):
                    if related_entity.startswith(("sport.", "activity.")):
                        relations.append(
                            MemoryRelation(
                                relation_type="injury_cause_activity",
                                target_canonical_entity=related_entity,
                                evidence_text=evidence,
                                confidence=candidate.confidence,
                            )
                        )
        return NormalizedMemorySignal(
            **candidate.model_dump(exclude={"signal_kind"}),
            signal_kind=signal_kind,
            canonical_entity=canonical_entity,
            canonical_key=f"{candidate.category}:{canonical_entity}",
            weight=weight,
            extractor=extractor,
            ruleset_version=RULESET_VERSION,
            source_user_id=user_id,
            source_thread_id=thread_id,
            source_message_id=message_id,
            observed_at=observed_at or datetime.now(timezone.utc),
            relations=relations,
        )


class MemoryProfileService:
    def __init__(
        self,
        repository: AgentRepository,
        *,
        reasoner: Any | None = None,
        embed_memory: Any | None = None,
        project_profile: Any | None = None,
    ) -> None:
        self.repository = repository
        self.extractor = MemoryFactExtractor(reasoner)
        self.validator = MemoryFactValidator()
        self.canonicalizer = MemoryCanonicalizer()
        self.embed_memory = embed_memory
        self.project_profile = project_profile

    def normalize_message(
        self,
        *,
        user_id: str,
        thread_id: str,
        message_id: str,
        text: str,
        observed_at: datetime | None = None,
        backfill: bool = False,
    ) -> tuple[MemoryExtractionResult, list[NormalizedMemorySignal], list[MemorySkippedFact]]:
        extraction = self.extractor.extract(text)
        extractor_name = (
            "backfill"
            if backfill
            else "llm"
            if "openai_compatible:" in extraction.runtime
            else "deterministic"
        )
        signals: list[NormalizedMemorySignal] = []
        skipped: list[MemorySkippedFact] = []
        seen: set[tuple[str, str, str]] = set()
        for fact in extraction.facts:
            valid, reason = self.validator.validate(fact, text)
            if not valid:
                skipped.append(
                    MemorySkippedFact(evidence_text=fact.evidence_text, reason=reason)
                )
                continue
            signal = self.canonicalizer.normalize(
                fact,
                user_id=user_id,
                thread_id=thread_id,
                message_id=message_id,
                source_text=text,
                observed_at=observed_at,
                extractor=extractor_name,
            )
            key = (signal.canonical_key, signal.polarity, signal.signal_kind)
            if key in seen:
                skipped.append(
                    MemorySkippedFact(
                        evidence_text=signal.evidence_text,
                        reason="duplicate_fact_in_message",
                    )
                )
                continue
            seen.add(key)
            signals.append(signal)
        return extraction, signals, skipped

    @staticmethod
    def _receipt_from_results(
        extraction: MemoryExtractionResult,
        results: list[dict[str, Any]],
        skipped: list[MemorySkippedFact],
        *,
        explicit_request: bool,
        review_event_ids: list[str] | None = None,
    ) -> MemoryWriteReceipt:
        stored: list[MemoryStoredFact] = []
        deleted: list[MemoryDeletedFact] = []
        all_skipped = list(skipped)
        for item in results:
            if item.get("status") == "stored":
                stored.append(
                    MemoryStoredFact(
                        memory_id=str(item["memory_id"]),
                        profile_item_id=str(item["profile_item_id"]),
                        canonical_key=str(item["canonical_key"]),
                        category=str(item["category"]),
                        content=str(item["content"]),
                    )
                )
            elif item.get("status") == "deleted":
                deleted.append(
                    MemoryDeletedFact(
                        profile_item_id=str(item["profile_item_id"]),
                        canonical_key=str(item["canonical_key"]),
                        content=str(item.get("content") or ""),
                    )
                )
            elif item.get("status") != "pending":
                all_skipped.append(
                    MemorySkippedFact(
                        evidence_text=str(item.get("evidence_text") or ""),
                        reason=str(item.get("reason") or "not_stored"),
                    )
                )
        if (stored or deleted) and all_skipped:
            status = "partial"
        elif stored or deleted:
            status = "stored"
        elif extraction.error_type and explicit_request:
            status = "failed"
        else:
            status = "skipped"
        message = ""
        if explicit_request:
            if deleted and not stored:
                lines = "\n".join(
                    f"- {item.content or item.canonical_key}" for item in deleted
                )
                message = f"已删除以下长期记忆：\n{lines}"
                if all_skipped:
                    message += f"\n另有 {len(all_skipped)} 项未处理。"
            elif stored:
                lines = "\n".join(f"- {item.content}" for item in stored)
                message = f"已记住以下内容：\n{lines}"
                if all_skipped:
                    message += f"\n另有 {len(all_skipped)} 项未保存。"
            elif status == "failed":
                message = "这次记忆写入失败，已保留当前对话，但没有声称保存成功。"
            else:
                message = "这次没有识别出可安全保存的长期事实。"
        if extraction.needs_clarification and not message:
            values = "、".join(extraction.clarification_candidates)
            message = "这句话有多种含义，我还不能安全写入画像。请明确说明"
            if values:
                message += f"“{values}”是目标、关注主题还是临时查询。"
            else:
                message += "它是目标、偏好、关注主题还是临时查询。"
        return MemoryWriteReceipt(
            status=status,
            stored_facts=stored,
            deleted_facts=deleted,
            skipped_facts=all_skipped[:24],
            extraction_runtime=extraction.runtime,
            error_type=extraction.error_type,
            message=message,
            needs_clarification=extraction.needs_clarification,
            clarification_candidates=extraction.clarification_candidates,
            review_outcomes=extraction.review_outcomes,
            review_event_ids=list(review_event_ids or [])[:24],
        )

    def process_message(
        self,
        *,
        user_id: str,
        thread_id: str,
        message_id: str,
        text: str,
        observed_at: datetime | None = None,
    ) -> MemoryWriteReceipt:
        context = self.extractor.detector.detect(text)
        if not context.has_candidate:
            return MemoryWriteReceipt(status="skipped")
        if (
            any(trigger in text for trigger in CORRECTION_TRIGGERS)
            and any(pronoun in text for pronoun in ("那个", "这个", "它"))
            and not canonical_entities_for_text(text)
        ):
            candidates = [
                str(item.get("value") or item["canonical_entity"])
                for item in self.repository.profile_items(user_id, limit=20)
                if item["category"] in {"habit", "preference", "aversion"}
            ][:3]
            return MemoryWriteReceipt(
                status="skipped",
                needs_clarification=True,
                clarification_candidates=candidates,
                message=(
                    "你想更正哪一项画像？请直接说出具体活动。"
                    + (" 可选：" + "、".join(candidates) if candidates else "")
                ),
            )
        try:
            extraction, signals, skipped = self.normalize_message(
                user_id=user_id,
                thread_id=thread_id,
                message_id=message_id,
                text=text,
                observed_at=observed_at,
            )
            review_event_ids = self.repository.record_memory_semantic_reviews(
                user_id,
                thread_id=thread_id,
                message_id=message_id,
                outcomes=extraction.review_outcomes,
            )
            deletion_signals = [item for item in signals if item.signal_kind == "deletion"]
            normal_signals = [item for item in signals if item.signal_kind != "deletion"]
            results = self.repository.apply_memory_signals(normal_signals)
            for signal in deletion_signals:
                deleted = self.repository.delete_profile_items_by_entity(
                    user_id,
                    signal.canonical_entity,
                )
                if deleted:
                    results.extend(
                        {
                            "status": "deleted",
                            "profile_item_id": item["profile_item_id"],
                            "canonical_key": item["canonical_key"],
                            "content": item.get("content") or signal.evidence_text,
                        }
                        for item in deleted
                    )
                else:
                    results.append(
                        {
                            "status": "skipped",
                            "reason": "profile_not_found",
                            "evidence_text": signal.evidence_text,
                            "canonical_key": signal.canonical_key,
                        }
                    )
            receipt = self._receipt_from_results(
                extraction,
                results,
                skipped,
                explicit_request=context.explicit_scope or bool(deletion_signals),
                review_event_ids=review_event_ids,
            )
            if self.embed_memory is not None:
                for fact in receipt.stored_facts:
                    try:
                        self.embed_memory(fact.memory_id, fact.content)
                    except Exception:
                        pass
            if self.project_profile is not None and (
                receipt.stored_facts or receipt.deleted_facts
            ):
                try:
                    self.project_profile(user_id)
                except Exception:
                    # The graph is a rebuildable projection; memory writes remain authoritative.
                    pass
            return receipt
        except Exception as exc:
            return MemoryWriteReceipt(
                status="failed",
                extraction_runtime="memory_profile_error",
                error_type=type(exc).__name__,
                message=(
                    "这次记忆写入失败，已保留当前对话，但没有声称保存成功。"
                    if context.explicit_scope
                    else ""
                ),
                skipped_facts=[
                    MemorySkippedFact(evidence_text="", reason=str(exc)[:200])
                ],
            )


class MemoryBackfillService:
    def __init__(self, profile_service: MemoryProfileService) -> None:
        self.profile_service = profile_service
        self.repository = profile_service.repository

    def preview(
        self,
        *,
        user_id: str,
        thread_id: str | None = None,
        limit: int = 500,
    ) -> MemoryBackfillPreview:
        cutoff, messages = self.repository.conversation_user_messages_for_backfill(
            user_id,
            thread_id=thread_id,
            limit=limit,
        )
        signals: list[NormalizedMemorySignal] = []
        review_outcomes: dict[tuple[str, str], list[MemoryDecisionOutcome]] = {}
        for message in messages:
            created_at = datetime.fromisoformat(str(message["created_at"]))
            _extraction, normalized, _skipped = self.profile_service.normalize_message(
                user_id=user_id,
                thread_id=str(message["thread_id"]),
                message_id=str(message["message_id"]),
                text=str(message["content"]),
                observed_at=created_at,
                backfill=True,
            )
            eligible = [
                signal
                for signal in normalized
                if not self.repository.memory_signal_is_suppressed_or_recorded(signal)
            ]
            signals.extend(eligible)
            for signal in eligible:
                matching = [
                    outcome
                    for outcome in _extraction.review_outcomes
                    if outcome.final_category == signal.category
                    and outcome.entity == signal.entity
                ]
                if matching:
                    review_outcomes[(signal.source_message_id, signal.canonical_key)] = matching
        value = self.repository.create_memory_backfill_preview(
            user_id,
            thread_id=thread_id,
            cutoff_row_id=cutoff,
            ruleset_version=RULESET_VERSION,
            signals=signals,
            review_outcomes=review_outcomes,
        )
        return MemoryBackfillPreview.model_validate(value)

    def commit(
        self,
        *,
        user_id: str,
        run_id: str,
        candidate_ids: list[str],
    ) -> MemoryBackfillCommitResult:
        run = self.repository.memory_backfill_run(user_id, run_id)
        if run is None:
            raise KeyError("backfill_run_not_found")
        if str(run["status"]) == "committed":
            return MemoryBackfillCommitResult(
                run_id=run_id,
                status="already_committed",
                committed_count=0,
            )
        selected_ids = set(candidate_ids)
        selected: list[NormalizedMemorySignal] = []
        selected_outcomes: list[MemoryDecisionOutcome] = []
        audit_groups: dict[tuple[str, str], list[MemoryDecisionOutcome]] = {}
        for candidate in list(run.get("candidates") or []):
            if str(candidate["candidate_id"]) in selected_ids:
                signal = NormalizedMemorySignal.model_validate(candidate["signal"])
                outcomes = [
                    MemoryDecisionOutcome.model_validate(item)
                    for item in candidate.get("review_outcomes") or []
                ]
                selected.append(signal)
                selected_outcomes.extend(outcomes)
                if outcomes:
                    audit_groups.setdefault(
                        (signal.source_thread_id, signal.source_message_id), []
                    ).extend(outcomes)
        if len(selected) != len(selected_ids):
            raise ValueError("invalid_backfill_candidate")
        review_event_ids: list[str] = []
        for (source_thread_id, source_message_id), outcomes in audit_groups.items():
            review_event_ids.extend(
                self.repository.record_memory_semantic_reviews(
                    user_id,
                    thread_id=source_thread_id,
                    message_id=source_message_id,
                    outcomes=outcomes,
                )
            )
        results = self.repository.apply_memory_signals(selected)
        marked = self.repository.mark_memory_backfill_committed(
            user_id,
            run_id,
            list(selected_ids),
        )
        unique_outcomes: list[MemoryDecisionOutcome] = []
        seen_outcomes: set[tuple[str, str, str, str]] = set()
        for outcome in selected_outcomes:
            key = (
                outcome.tier,
                outcome.decision,
                outcome.entity,
                outcome.evidence_text,
            )
            if key not in seen_outcomes:
                seen_outcomes.add(key)
                unique_outcomes.append(outcome)
        extraction = MemoryExtractionResult(
            runtime="backfill",
            review_outcomes=unique_outcomes[:24],
        )
        receipt = self.profile_service._receipt_from_results(
            extraction,
            results,
            [],
            explicit_request=False,
            review_event_ids=list(dict.fromkeys(review_event_ids))[:24],
        )
        if (
            self.profile_service.project_profile is not None
            and receipt.stored_facts
        ):
            try:
                self.profile_service.project_profile(user_id)
            except Exception:
                pass
        return MemoryBackfillCommitResult(
            run_id=run_id,
            status="committed" if marked else "already_committed",
            committed_count=len(receipt.stored_facts),
            receipt=receipt,
        )
