"""Optional OpenAI-compatible language refinement with deterministic fallback."""

from __future__ import annotations

import json
import logging
import os
import urllib.error
import urllib.request
from typing import Any

from .user_profile import load_active_profile


class OpenAICompatibleReasoner:
    def __init__(self) -> None:
        deepseek_key = os.getenv("DEEPSEEK_API_KEY", "")
        self.api_key = os.getenv("HDA_LLM_API_KEY", "") or deepseek_key
        self.base_url = (
            os.getenv("HDA_LLM_BASE_URL", "")
            or ("https://api.deepseek.com" if deepseek_key else "")
        ).rstrip("/")
        self.model = os.getenv("HDA_LLM_MODEL", "") or (
            "deepseek-chat" if deepseek_key else ""
        )
        self.timeout = float(os.getenv("HDA_LLM_TIMEOUT_SEC", "12"))
        self.remote_context_enabled = os.getenv(
            "HDA_REMOTE_CONTEXT_ENABLED", "1"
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
            "remote_context_enabled": self.remote_context_enabled,
        }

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
        url = (
            self.base_url
            if self.base_url.endswith("/chat/completions")
            else f"{self.base_url}/chat/completions"
        )
        safe_facts = {
            "task": task,
            "summary": analysis["summary"],
            "risk_tags": analysis["risk_tags"],
            "recommendations": analysis["recommendations"],
            "conversation_context": (
                conversation_context or {}
                if self.remote_context_enabled
                else {"withheld": "HDA_REMOTE_CONTEXT_ENABLED=0"}
            ),
            "knowledge_evidence": [
                {
                    "id": f"K{index}",
                    "citation": hit.get("citation"),
                    "text": str(hit.get("snippet") or ""),
                }
                for index, hit in enumerate(hits[:5], start=1)
            ],
        }
        profile = load_active_profile()
        body = {
            "model": self.model,
            "temperature": 0.2,
            "response_format": {"type": "json_object"},
            "messages": [
                {
                    "role": "system",
                    "content": (
                        profile.system_prompt
                        + "传感器摘要是当前事实，"
                        "knowledge_evidence 是检索证据；只能依据两者回答，不新增测量、诊断或因果推断。"
                        "conversation_context 只用于理解指代、用户明确偏好和历史决策；"
                        "其中的历史传感器值不得当作当前值，也不得将推断写成用户事实。"
                        "知识问答中的具体结论使用[K1]这类编号就近标注；证据不足时明确说不知道。"
                        "不要复制长段原文，不要输出 Markdown 标题、粗体标记、目录或孤立页码。"
                        "先直接回答用户问题，再给 1 到 3 条可执行建议；不要把特定人群建议泛化给普通成年人。"
                        "若 task 是传感器主动提醒，pet_message 不超过 60 个汉字，并点明异常类型与简单行动。"
                        "输出 JSON，仅含 summary、recommendations、pet_message。"
                        "summary 最多 420 字；recommendations 是最多 3 条的字符串数组；语言温和简洁。"
                    ),
                },
                {"role": "user", "content": json.dumps(safe_facts, ensure_ascii=False)},
            ],
        }
        request = urllib.request.Request(
            url,
            data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
            method="POST",
            headers={"Authorization": f"Bearer {self.api_key}", "Content-Type": "application/json"},
        )
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:
                payload = json.loads(response.read().decode("utf-8"))
            content = payload["choices"][0]["message"]["content"]
            refined = json.loads(content)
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
            return result, f"openai_compatible:{self.model}"
        except (OSError, KeyError, TypeError, ValueError, urllib.error.URLError) as exc:
            self.log.warning("LLM refinement failed; using deterministic output: %s", exc)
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

        if not self.available or not self.remote_context_enabled:
            raise RuntimeError("Remote history summarizer is not configured or allowed")
        url = (
            self.base_url
            if self.base_url.endswith("/chat/completions")
            else f"{self.base_url}/chat/completions"
        )
        payload_messages = [
            {
                "message_id": item.get("message_id"),
                "role": item.get("role"),
                "content": item.get("content"),
                "created_at": item.get("created_at"),
            }
            for item in messages
        ]
        body = {
            "model": self.model,
            "temperature": 0.0,
            "response_format": {"type": "json_object"},
            "messages": [
                {
                    "role": "system",
                    "content": (
                        "将历史对话压缩成严格 JSON。只保留用户明确陈述的稳定事实、偏好、"
                        "已做决定、未解决问题、设备上下文和健康约束；不要推断疾病或情绪。"
                        "数值、单位、设备名和时间戳必须原样保留。输出键固定为 stable_facts、"
                        "user_preferences、decisions、open_questions、device_context、"
                        "health_constraints、source_message_ids；每个值都是字符串数组，"
                        "总长度尽量不超过 3000 汉字。"
                    ),
                },
                {
                    "role": "user",
                    "content": json.dumps(
                        {
                            "previous_summary": previous_summary,
                            "messages": payload_messages,
                        },
                        ensure_ascii=False,
                    ),
                },
            ],
        }
        request = urllib.request.Request(
            url,
            data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
            method="POST",
            headers={
                "Authorization": f"Bearer {self.api_key}",
                "Content-Type": "application/json",
            },
        )
        with urllib.request.urlopen(request, timeout=self.timeout) as response:
            payload = json.loads(response.read().decode("utf-8"))
        content = payload["choices"][0]["message"]["content"]
        result = json.loads(content)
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
