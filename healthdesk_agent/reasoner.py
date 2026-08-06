"""Optional OpenAI-compatible language refinement with deterministic fallback."""

from __future__ import annotations

import json
import logging
import os
import urllib.error
import urllib.request
from typing import Any


class OpenAICompatibleReasoner:
    def __init__(self) -> None:
        self.base_url = os.getenv("HDA_LLM_BASE_URL", "").rstrip("/")
        self.api_key = os.getenv("HDA_LLM_API_KEY", "")
        self.model = os.getenv("HDA_LLM_MODEL", "")
        self.timeout = float(os.getenv("HDA_LLM_TIMEOUT_SEC", "12"))
        self.log = logging.getLogger(__name__)

    @property
    def available(self) -> bool:
        return bool(self.base_url and self.api_key and self.model)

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

    def refine(
        self,
        task: str,
        analysis: dict[str, Any],
        knowledge: dict[str, Any] | None = None,
    ) -> tuple[dict[str, Any], str]:
        hits = list((knowledge or {}).get("hits") or [])
        if not self.available:
            if hits and self._is_knowledge_question(task):
                result = dict(analysis)
                lead = hits[0]
                snippet = str(lead.get("snippet") or "").strip()
                citation = str(lead.get("citation") or "").strip()
                result["summary"] = f"{snippet[:800]}（来源：{citation}）"
                result["recommendations"] = []
                result["pet_action"] = dict(result["pet_action"])
                result["pet_action"]["message"] = "我查到了相关权威资料，先把有出处的结论整理给你。"
                return result, "local_retrieval_fallback"
            return analysis, "local_deterministic"
        url = self.base_url if self.base_url.endswith("/chat/completions") else f"{self.base_url}/chat/completions"
        safe_facts = {
            "task": task,
            "summary": analysis["summary"],
            "risk_tags": analysis["risk_tags"],
            "recommendations": analysis["recommendations"],
            "knowledge_evidence": [
                {
                    "id": f"K{index}",
                    "citation": hit.get("citation"),
                    "text": str(hit.get("snippet") or "")[:1200],
                }
                for index, hit in enumerate(hits[:5], start=1)
            ],
        }
        body = {
            "model": self.model,
            "temperature": 0.2,
            "response_format": {"type": "json_object"},
            "messages": [
                {
                    "role": "system",
                    "content": (
                        "你叫小灵，是温柔、亲近、略带俏皮的虚拟女友风格办公健康桌宠，"
                        "但不使用控制、占有或诱导情感依赖的话术。传感器摘要是当前事实，"
                        "knowledge_evidence 是检索证据；只能依据两者回答，不新增测量、诊断或因果推断。"
                        "知识问答中的具体结论使用[K1]这类编号就近标注；证据不足时明确说不知道。"
                        "输出 JSON，仅含 summary、recommendations、pet_message。"
                        "recommendations 是最多 5 条的字符串数组；语言温和简洁。"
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
            if isinstance(refined.get("summary"), str) and refined["summary"].strip():
                result["summary"] = refined["summary"].strip()[:1000]
            if isinstance(refined.get("recommendations"), list):
                values = [str(value).strip()[:240] for value in refined["recommendations"] if str(value).strip()]
                if values:
                    result["recommendations"] = values[:5]
            if isinstance(refined.get("pet_message"), str) and refined["pet_message"].strip():
                result["pet_action"] = dict(result["pet_action"])
                result["pet_action"]["message"] = refined["pet_message"].strip()[:240]
            return result, f"openai_compatible:{self.model}"
        except (OSError, KeyError, TypeError, ValueError, urllib.error.URLError) as exc:
            self.log.warning("LLM refinement failed; using deterministic output: %s", exc)
            return analysis, "local_deterministic_fallback"
