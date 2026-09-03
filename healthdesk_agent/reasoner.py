"""Optional OpenAI-compatible language refinement with deterministic fallback."""

from __future__ import annotations

import json
import logging
import os
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

from .intent import parse_intent
from .pet_environment import read_environment_variable
from .user_profile import load_active_profile


@dataclass(frozen=True, slots=True)
class JsonCompletionResult:
    content: dict[str, Any] | None
    runtime: str
    elapsed_ms: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    error_type: str | None = None
    error: str | None = None

    @property
    def ok(self) -> bool:
        return self.content is not None and self.error_type is None


class OpenAICompatibleReasoner:
    def __init__(self) -> None:
        deepseek_key = read_environment_variable("DEEPSEEK_API_KEY")
        self.api_key = read_environment_variable("HDA_LLM_API_KEY") or deepseek_key
        self.base_url = (
            read_environment_variable("HDA_LLM_BASE_URL")
            or ("https://api.deepseek.com" if deepseek_key else "")
        ).rstrip("/")
        self.model = read_environment_variable("HDA_LLM_MODEL") or (
            "deepseek-v4-flash" if deepseek_key else ""
        )
        self.timeout = float(read_environment_variable("HDA_LLM_TIMEOUT_SEC") or "12")
        configured_thinking = read_environment_variable("HDA_LLM_THINKING_MODE").lower()
        is_deepseek = self.model.startswith("deepseek-") or "deepseek.com" in self.base_url
        self.thinking_mode = configured_thinking or ("disabled" if is_deepseek else "")
        if self.thinking_mode not in {"", "enabled", "disabled"}:
            self.thinking_mode = "disabled" if is_deepseek else ""
        configured_effort = (
            read_environment_variable("HDA_LLM_REASONING_EFFORT") or "low"
        ).lower()
        self.reasoning_effort = (
            configured_effort if configured_effort in {"low", "high", "max"} else "low"
        )
        self.max_output_tokens = max(
            128,
            min(
                int(read_environment_variable("HDA_LLM_MAX_OUTPUT_TOKENS") or "1200"),
                4096,
            ),
        )
        self.remote_context_enabled = os.getenv(
            "HDA_REMOTE_CONTEXT_ENABLED", "1"
        ).strip().lower() not in {"0", "false", "no"}
        self.remote_history_enabled = self.remote_context_enabled and os.getenv(
            "HDA_REMOTE_HISTORY_ENABLED", "1"
        ).strip().lower() not in {"0", "false", "no"}
        self.remote_health_summary_enabled = self.remote_context_enabled and os.getenv(
            "HDA_REMOTE_HEALTH_SUMMARY_ENABLED", "1"
        ).strip().lower() not in {"0", "false", "no"}
        self.remote_rag_enabled = self.remote_context_enabled and os.getenv(
            "HDA_REMOTE_RAG_ENABLED", "1"
        ).strip().lower() not in {"0", "false", "no"}
        self.log = logging.getLogger(__name__)

    @property
    def available(self) -> bool:
        return bool(self.base_url and self.api_key and self.model)

    def status(self) -> dict[str, Any]:
        return {
            "available": self.available,
            "mode": "llm_refinement" if self.available else "raw_chunks_fallback",
            "model": self.model or None,
            "base_url": self.base_url or None,
            "api_key_configured": bool(self.api_key),
            "thinking_mode": self.thinking_mode or None,
            "reasoning_effort": (
                self.reasoning_effort if self.thinking_mode == "enabled" else None
            ),
            "max_output_tokens": self.max_output_tokens,
            "remote_context_enabled": self.remote_context_enabled,
            "remote_history_enabled": self.remote_history_enabled,
            "remote_health_summary_enabled": self.remote_health_summary_enabled,
            "remote_rag_enabled": self.remote_rag_enabled,
        }

    @staticmethod
    def _estimate_tokens(value: Any) -> int:
        serialized = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
        return max(1, (len(serialized) + 3) // 4)

    def complete_json(
        self,
        *,
        system_prompt: str,
        payload: dict[str, Any],
        deadline_at: datetime | None = None,
        temperature: float = 0.1,
    ) -> JsonCompletionResult:
        """Call one OpenAI-compatible JSON completion with bounded accounting."""

        if not self.available:
            return JsonCompletionResult(
                content=None,
                runtime="model_unavailable",
                error_type="model_unavailable",
                error="No OpenAI-compatible model is configured",
            )
        timeout = self.timeout
        if deadline_at is not None:
            normalized = deadline_at
            if normalized.tzinfo is None:
                normalized = normalized.replace(tzinfo=timezone.utc)
            remaining = (normalized.astimezone(timezone.utc) - datetime.now(timezone.utc)).total_seconds()
            if remaining <= 0:
                return JsonCompletionResult(
                    content=None,
                    runtime=f"openai_compatible:{self.model}",
                    error_type="deadline_exceeded",
                    error="Execution deadline reached before model call",
                )
            timeout = min(timeout, max(0.1, remaining))
        url = (
            self.base_url
            if self.base_url.endswith("/chat/completions")
            else f"{self.base_url}/chat/completions"
        )
        body = {
            "model": self.model,
            "temperature": temperature,
            "max_tokens": self.max_output_tokens,
            "response_format": {"type": "json_object"},
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": json.dumps(payload, ensure_ascii=False)},
            ],
        }
        if self.thinking_mode:
            body["thinking"] = {"type": self.thinking_mode}
        if self.thinking_mode == "enabled":
            body["reasoning_effort"] = self.reasoning_effort
        request = urllib.request.Request(
            url,
            data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
            method="POST",
            headers={
                "Authorization": f"Bearer {self.api_key}",
                "Content-Type": "application/json",
            },
        )
        started = time.perf_counter()
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                response_payload = json.loads(response.read().decode("utf-8"))
            content = response_payload["choices"][0]["message"]["content"]
            parsed = json.loads(content)
            if not isinstance(parsed, dict):
                raise TypeError("JSON completion must be an object")
            usage = response_payload.get("usage") or {}
            input_tokens = int(
                usage.get("prompt_tokens")
                or self._estimate_tokens([system_prompt, payload])
            )
            output_tokens = int(
                usage.get("completion_tokens") or self._estimate_tokens(content)
            )
            return JsonCompletionResult(
                content=parsed,
                runtime=f"openai_compatible:{self.model}",
                elapsed_ms=round((time.perf_counter() - started) * 1000),
                input_tokens=input_tokens,
                output_tokens=output_tokens,
            )
        except TimeoutError as exc:
            error_type = "timeout"
            error = str(exc)
        except urllib.error.URLError as exc:
            error_type = "timeout" if isinstance(exc.reason, TimeoutError) else "network_error"
            error = str(exc)
        except (OSError, KeyError, TypeError, ValueError, json.JSONDecodeError) as exc:
            error_type = "invalid_json" if isinstance(exc, json.JSONDecodeError) else type(exc).__name__
            error = str(exc)
        return JsonCompletionResult(
            content=None,
            runtime=f"openai_compatible:{self.model}",
            elapsed_ms=round((time.perf_counter() - started) * 1000),
            input_tokens=self._estimate_tokens([system_prompt, payload]),
            error_type=error_type,
            error=error[:300],
        )

    @staticmethod
    def _is_knowledge_question(task: str) -> bool:
        intents = set(parse_intent(task).intents)
        return bool("knowledge_qa" in intents and intents <= {"knowledge_qa", "explanation"})

    @staticmethod
    def _raw_knowledge_answer(
        analysis: dict[str, Any],
        hits: list[dict[str, Any]],
    ) -> dict[str, Any]:
        """Expose the ranked retrieval chunks verbatim for RAG evaluation."""

        result = dict(analysis)
        result["pet_action"] = dict(result["pet_action"])
        chunks: list[str] = []
        for index, hit in enumerate(hits[:5], start=1):
            metadata = [f"score={float(hit.get('score', 0.0)):.6f}"]
            if hit.get("chunk_id"):
                metadata.append(f"chunk={hit['chunk_id']}")
            if hit.get("domain"):
                metadata.append(f"domain={hit['domain']}")
            if hit.get("content_type"):
                metadata.append(f"type={hit['content_type']}")
            chunks.append(
                "\n".join(
                    (
                        f"【K{index}｜{'｜'.join(metadata)}】",
                        f"来源：{hit.get('citation') or '未标注来源'}",
                        str(hit.get("snippet") or "").strip(),
                    )
                )
            )
        result["summary"] = "\n\n".join(chunks)
        result["recommendations"] = []
        result["pet_action"].update(
            {
                "message": "已展示 Top-5 原始检索切块，方便你检查召回与排序效果。",
                "reason": "knowledge_raw_chunks",
            }
        )
        return result

    def refine(
        self,
        task: str,
        analysis: dict[str, Any],
        knowledge: dict[str, Any] | None = None,
        knowledge_response_mode: str = "llm_refine",
        conversation_context: dict[str, Any] | None = None,
    ) -> tuple[dict[str, Any], str]:
        hits = list((knowledge or {}).get("hits") or [])
        is_knowledge_question = bool(hits and self._is_knowledge_question(task))
        if is_knowledge_question and knowledge_response_mode == "raw_chunks":
            return self._raw_knowledge_answer(analysis, hits), "rag_raw_chunks"
        if not self.available:
            if is_knowledge_question:
                return self._raw_knowledge_answer(analysis, hits), "rag_raw_chunks_no_llm"
            return analysis, "local_deterministic"
        safe_facts = {
            "task": task,
            "summary": analysis["summary"],
            "risk_tags": analysis["risk_tags"],
            "recommendations": analysis["recommendations"],
            "conversation_context": (
                conversation_context or {}
                if self.remote_history_enabled
                else {"withheld": "HDA_REMOTE_HISTORY_ENABLED=0"}
            ),
            "knowledge_evidence": [
                {
                    "id": f"K{index}",
                    "citation": hit.get("citation"),
                    "text": str(hit.get("snippet") or ""),
                }
                for index, hit in enumerate(hits[:5], start=1)
            ] if self.remote_rag_enabled else [],
        }
        profile = load_active_profile()
        completion = self.complete_json(
            system_prompt=(
                profile.system_prompt
                + "传感器摘要是当前事实，"
                "knowledge_evidence 是检索证据；只能依据两者回答，不新增测量、诊断或因果推断。"
                "普通问候、身份介绍和能力说明可以依据角色设定直接回答，无需检索证据；"
                "不要在这类回答中主动插入无关的传感器状态。"
                "conversation_context 只用于理解指代、用户明确偏好和历史决策；"
                "其中的历史传感器值不得当作当前值，也不得将推断写成用户事实。"
                "不要声称长期记忆已经写入；记忆成功或失败由本地存储收据在回答后确定。"
                "知识问答中的具体结论使用[K1]这类编号就近标注；证据不足时明确说不知道。"
                "不要复制长段原文，不要输出 Markdown 标题、粗体标记、目录或孤立页码。"
                "先直接回答用户问题，再给 1 到 3 条可执行建议；不要把特定人群建议泛化给普通成年人。"
                "若 task 是传感器主动提醒，pet_message 不超过 60 个汉字，并点明异常类型与简单行动。"
                "输出 JSON，仅含 summary、recommendations、pet_message。"
                "summary 最多 420 字；recommendations 是最多 3 条的字符串数组；语言温和简洁。"
            ),
            payload=safe_facts,
            temperature=0.2,
        )
        if completion.ok:
            refined = completion.content or {}
            result = dict(analysis)
            if (
                isinstance(refined.get("summary"), str)
                and refined["summary"].strip()
            ):
                result["summary"] = refined["summary"].strip()[:480]
            if isinstance(refined.get("recommendations"), list):
                values = [
                    str(value).strip()[:240]
                    for value in refined["recommendations"]
                    if str(value).strip()
                ]
                if values:
                    result["recommendations"] = values[:3]
            if (
                isinstance(refined.get("pet_message"), str)
                and refined["pet_message"].strip()
            ):
                result["pet_action"] = dict(result["pet_action"])
                result["pet_action"]["message"] = refined["pet_message"].strip()[:96]
            return result, completion.runtime
        self.log.warning(
            "LLM refinement failed; using deterministic output: %s",
            completion.error_type,
        )
        if is_knowledge_question:
            return (
                self._raw_knowledge_answer(analysis, hits),
                "rag_raw_chunks_after_llm_error",
            )
        return analysis, "local_deterministic_fallback"

    def compress_history(
        self,
        previous_summary: dict[str, Any],
        messages: list[dict[str, Any]],
    ) -> dict[str, Any]:
        """Create a bounded, source-linked semantic summary when an LLM is available.

        Callers retain a deterministic extractive fallback, so conversation
        persistence and compaction remain available offline.
        """

        if not self.available or not self.remote_history_enabled:
            raise RuntimeError("Remote history summarizer is not configured or allowed")
        payload_messages = [
            {
                "message_id": item.get("message_id"),
                "role": item.get("role"),
                "content": item.get("content"),
                "created_at": item.get("created_at"),
            }
            for item in messages
        ]
        completion = self.complete_json(
            system_prompt=(
                "将历史对话压缩成严格 JSON。只保留用户明确陈述的稳定事实、偏好、"
                "已做决定、未解决问题、设备上下文和健康约束；不要推断疾病或情绪。"
                "数值、单位、设备名和时间戳必须原样保留。输出键固定为 stable_facts、"
                "user_preferences、decisions、open_questions、device_context、"
                "health_constraints、source_message_ids；每个值都是字符串数组，"
                "总长度尽量不超过 3000 汉字。"
            ),
            payload={
                "previous_summary": previous_summary,
                "messages": payload_messages,
            },
            temperature=0.0,
        )
        if not completion.ok:
            raise RuntimeError(completion.error_type or "history_summary_failed")
        result = completion.content or {}
        allowed = (
            "stable_facts",
            "user_preferences",
            "decisions",
            "open_questions",
            "device_context",
            "health_constraints",
            "source_message_ids",
        )
        return {
            key: [str(value)[:500] for value in result.get(key, []) if str(value).strip()][-20:]
            for key in allowed
        }
