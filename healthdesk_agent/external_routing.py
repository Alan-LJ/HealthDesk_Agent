"""Deterministic policy for direct public lookup and local-evidence fallback."""

from __future__ import annotations

import os

from .schemas import ExternalRouteDecision, IntentBundle, LocalEvidenceDecision


_EXPLICIT_WEB_CUES = (
    "联网搜索",
    "联网查",
    "上网查",
    "网上查",
    "网页搜索",
    "搜索网络",
    "查最新",
    "核实来源",
    "web search",
    "search online",
)
_TEMPORAL_CUES = (
    "今天",
    "今日",
    "当前",
    "目前",
    "现在",
    "实时",
    "最新",
    "近期",
    "近日",
    "本周",
    "本月",
    "今年",
    "today",
    "current",
    "latest",
    "recent",
)
_PUBLIC_DOMAINS: dict[str, tuple[str, ...]] = {
    "market_price": (
        "金价",
        "黄金价格",
        "银价",
        "油价",
        "股价",
        "股票价格",
        "币价",
        "期货价格",
        "现货价格",
    ),
    "exchange_rate": ("汇率", "外汇牌价"),
    "news": ("新闻", "热搜", "热点事件", "最新消息"),
    "sports": ("比分", "赛程", "积分榜", "比赛结果", "赛事结果"),
    "transport": ("航班", "列车", "高铁", "路况", "交通状况", "公交", "地铁"),
    "policy": ("政策", "法规", "新规", "利率", "税率"),
    "business": ("营业时间", "是否营业", "营业吗", "开门吗", "票价", "库存"),
    "calendar": ("黄历", "农历", "节气", "宜忌"),
    "software_release": ("最新版本", "稳定版本", "稳定版", "版本发布"),
}
_INTRINSIC_CURRENT_DOMAINS = {
    "market_price",
    "exchange_rate",
    "news",
    "sports",
    "transport",
    "business",
    "calendar",
}
_HEALTH_DOMAIN_CUES = (
    "健康",
    "心率",
    "血压",
    "血糖",
    "血氧",
    "rmssd",
    "ppg",
    "rr间期",
    "坐姿",
    "久坐",
    "视距",
    "疲劳",
    "压力",
    "脂肪肝",
    "疾病",
    "症状",
    "疼痛",
    "受伤",
    "骨折",
    "甲醛",
    "温湿度",
    "运动",
    "睡眠",
    "营养",
    "用药",
    "诊断",
    "就医",
    "heart rate",
    "health",
    "medical",
)
_FACT_QUESTION_CUES = (
    "是什么",
    "为什么",
    "如何",
    "怎么",
    "多少",
    "多高",
    "多大",
    "有多",
    "哪些",
    "哪里",
    "哪个",
    "哪位",
    "谁",
    "谁是",
    "何时",
    "介绍",
    "解释",
    "资料",
    "信息",
    "what",
    "why",
    "how",
    "when",
    "where",
)
_LOCAL_ONLY_INTENTS = {
    "desktop_activity",
    "wellness_forecast",
    "metric_trend",
    "metric_comparison",
    "sensor_status",
    "reminder_policy_read",
    "reminder_policy_write",
    "personal_context",
    "visual_qa",
}
_NON_LOOKUP_CUES = (
    "写一封",
    "写邮件",
    "写文案",
    "改写",
    "润色",
    "翻译",
    "总结这段",
    "讲个笑话",
    "陪我聊",
    "创作",
    "记得我",
    "我的偏好",
    "我的习惯",
    "我喜欢",
    "用户画像",
)


def _matched(text: str, cues: tuple[str, ...]) -> list[str]:
    return [cue for cue in cues if cue in text]


def _freshness(text: str) -> str | None:
    if any(cue in text for cue in ("今天", "今日", "当前", "目前", "现在", "实时", "最新", "today", "current", "latest")):
        return "day"
    if any(cue in text for cue in ("近期", "近日", "本周", "recent")):
        return "week"
    if "本月" in text:
        return "month"
    if "今年" in text:
        return "year"
    return None


class ExternalRoutingPolicy:
    """Classify whether public information should be fetched and when."""

    def decide(self, task: str, intent: IntentBundle) -> ExternalRouteDecision:
        text = str(task).strip().lower()
        intents = set(intent.intents)
        if "weather_query" in intents:
            return ExternalRouteDecision(
                mode="weather",
                reason_code="explicit_weather_request",
                matched_cues=["weather_query"],
                freshness=_freshness(text),
            )

        explicit = _matched(text, _EXPLICIT_WEB_CUES)
        if "external_search" in intents or explicit:
            return ExternalRouteDecision(
                mode="direct_web",
                reason_code="explicit_web_request",
                matched_cues=explicit or ["external_search"],
                freshness=_freshness(text),
                web_fallback_allowed=True,
            )

        temporal = _matched(text, _TEMPORAL_CUES)
        domain_matches = {
            name: _matched(text, cues) for name, cues in _PUBLIC_DOMAINS.items()
        }
        matched_domains = [name for name, cues in domain_matches.items() if cues]
        direct_domains = [
            name
            for name in matched_domains
            if name in _INTRINSIC_CURRENT_DOMAINS or temporal
        ]
        if direct_domains:
            cues = [
                cue
                for name in direct_domains
                for cue in domain_matches[name]
            ]
            return ExternalRouteDecision(
                mode="direct_web",
                reason_code=f"time_sensitive_{direct_domains[0]}",
                matched_cues=list(dict.fromkeys([*cues, *temporal]))[:20],
                freshness=_freshness(text) or "day",
                web_fallback_allowed=True,
            )

        if intent.context_dependent or "visual_qa" in intents:
            return ExternalRouteDecision(
                mode="none",
                reason_code="local_context_or_visual_request",
            )

        health_cues = _matched(text, _HEALTH_DOMAIN_CUES)
        local_state_request = bool(
            intent.metrics
            or intents & _LOCAL_ONLY_INTENTS
            or (
                "current_state" in intents
                and (
                    health_cues
                    or any(cue in text for cue in ("我当前", "我现在", "我的状态"))
                )
            )
        )
        if local_state_request and not intent.requires_knowledge:
            return ExternalRouteDecision(
                mode="none",
                reason_code="local_state_or_control_request",
            )

        if any(cue in text for cue in _NON_LOOKUP_CUES) or "general_chat" in intents:
            return ExternalRouteDecision(mode="none", reason_code="conversation_or_creation")

        if intent.requires_knowledge:
            if health_cues and "visual_qa" not in intents:
                return ExternalRouteDecision(
                    mode="local_then_web",
                    reason_code="local_health_knowledge_first",
                    matched_cues=health_cues[:20],
                    freshness=_freshness(text),
                    web_fallback_allowed=True,
                )
        fact_cues = _matched(text, _FACT_QUESTION_CUES)
        if fact_cues or intent.requires_knowledge:
            return ExternalRouteDecision(
                mode="direct_web",
                reason_code="public_fact_outside_local_health_domain",
                matched_cues=fact_cues[:20],
                freshness=_freshness(text),
                web_fallback_allowed=True,
            )

        return ExternalRouteDecision(mode="none", reason_code="not_external")


class LocalEvidenceGate:
    """Assess whether local RAG evidence is useful enough to stop escalation."""

    def __init__(self) -> None:
        low = float(os.getenv("HDA_WEB_FALLBACK_LOW_SCORE", "0.35"))
        sufficient = float(os.getenv("HDA_WEB_FALLBACK_SUFFICIENT_SCORE", "0.60"))
        self.low_score = max(0.0, min(low, 1.0))
        self.sufficient_score = max(self.low_score, min(sufficient, 1.0))

    def assess(self, result: dict[str, object] | None) -> LocalEvidenceDecision:
        if result is None:
            return LocalEvidenceDecision()
        if not isinstance(result, dict) or result.get("error"):
            return LocalEvidenceDecision(
                status="insufficient",
                reason_code="local_knowledge_error",
            )
        hits = [item for item in list(result.get("hits") or []) if isinstance(item, dict)]
        if not hits:
            return LocalEvidenceDecision(
                status="insufficient",
                reason_code="local_knowledge_no_hits",
            )
        scores = [
            float(item["score"])
            for item in hits
            if isinstance(item.get("score"), (int, float))
        ]
        best_score = max(scores, default=None)
        citations_available = any(
            str(item.get("citation") or item.get("source_url") or "").strip()
            for item in hits
        )
        if not citations_available:
            return LocalEvidenceDecision(
                status="insufficient",
                reason_code="local_knowledge_sources_missing",
                hit_count=len(hits),
                best_score=best_score,
            )
        if best_score is not None and best_score >= self.sufficient_score:
            return LocalEvidenceDecision(
                status="sufficient",
                reason_code="local_knowledge_supported",
                hit_count=len(hits),
                best_score=best_score,
                citations_available=True,
            )
        if best_score is None or best_score >= self.low_score:
            return LocalEvidenceDecision(
                status="review",
                reason_code="local_knowledge_needs_review",
                hit_count=len(hits),
                best_score=best_score,
                citations_available=True,
            )
        return LocalEvidenceDecision(
            status="insufficient",
            reason_code="local_knowledge_low_score",
            hit_count=len(hits),
            best_score=best_score,
            citations_available=True,
        )
