"""Deterministic semantic intent normalization and evidence contracts.

This module centralizes task classification used by both the Agent graph and
deterministic health analysis.  It deliberately produces validated domain
intent rather than arbitrary model-selected tool calls.
"""

from __future__ import annotations

import re
from datetime import date
from typing import Any

from .schemas import (
    EvidenceRequirement,
    IntentBundle,
    IntentTimeRange,
    ReminderPolicyChange,
)


_METRIC_CUES: dict[str, tuple[str, ...]] = {
    "heart_rate_bpm": ("心率", "ppg", "heart rate", "bpm"),
    "rmssd_ms": ("rmssd", "hrv", "rr"),
    "temperature_c": ("环境", "温度", "室温", "environment", "temperature"),
    "humidity_percent": ("湿度", "humidity"),
    "posture_score": ("坐姿", "体态", "姿势", "posture", "slouch"),
    "screen_distance_cm": ("离屏", "视距", "屏幕距离", "screen distance"),
}

_CURRENT_CUES = ("现在", "当前", "此刻", "我的", "立即", "刚刚")
_TREND_CUES = ("趋势", "历史", "过去", "变化", "最近", "上午", "今天", "昨天", "trend", "history")
_FORECAST_CUES = (
    "健康预测",
    "风险预测",
    "休息优先级",
    "是否该休息",
    "需要休息",
    "该休息",
    "要不要休息",
    "wellness forecast",
    "break priority",
)
_SENSOR_CUES = ("传感器状态", "设备状态", "连接状态", "离线", "断了", "sensor status")
_EXPLANATION_CUES = (
    "为什么",
    "原因",
    "依据",
    "解释",
    "检索",
    "知识库",
    "什么意思",
    "是什么",
    "为何",
    "why",
    "explain",
    "what does",
)
_KNOWLEDGE_CUES = (
    "什么",
    "为什么",
    "如何",
    "多少",
    "标准",
    "指南",
    "依据",
    "解释",
    "影响",
    "建议",
    "适合",
    "what",
    "why",
    "how",
    "guideline",
    "recommend",
)
_RELATIONSHIP_CUES = ("关系", "相关", "关联", "一起升高", "correlation", "related")
_CONTEXT_CUES = (
    "它",
    "这个",
    "那个",
    "这种",
    "那和",
    "继续",
    "还有",
    "前面",
    "刚才",
    "然后呢",
    "what about",
    "that",
    "continue",
)
_VISUAL_CUES = (
    "图表",
    "图片",
    "图像",
    "曲线",
    "图例",
    "坐标轴",
    "这张图",
    "图中",
    "表格",
    "figure",
    "chart",
    "image",
    "plot",
    "legend",
    "axis",
)
_CHART_CALIBRATION_CUES = (
    "具体数值",
    "精确数值",
    "准确数值",
    "曲线数值",
    "读数是多少",
    "数值是多少",
    "对应值",
    "数据点",
    "exact value",
    "precise value",
    "data point",
)
_GENERAL_CHAT_CUES = (
    "你好",
    "您好",
    "嗨",
    "hello",
    "hi",
    "你是谁",
    "介绍一下自己",
    "你能做什么",
    "在吗",
    "谢谢",
    "再见",
)
_WEATHER_CUES = (
    "天气",
    "天气预报",
    "会下雨",
    "会不会下雨",
    "降雨预报",
    "室外气温",
    "室外温度",
    "weather",
    "rain forecast",
)
_EXTERNAL_SEARCH_CUES = (
    "联网搜索",
    "联网查",
    "上网查",
    "网上查",
    "网页搜索",
    "搜索网络",
    "查最新消息",
    "最新新闻",
    "最新发布",
    "近期公开信息",
    "实时公开信息",
    "web search",
    "search online",
)


def _contains(text: str, cues: tuple[str, ...]) -> bool:
    return any(cue in text for cue in cues)


def _append_once(values: list[str], value: str) -> None:
    if value not in values:
        values.append(value)


def _reminder_intent(task: str, lowered: str) -> IntentBundle | None:
    if not _contains(lowered, ("提醒", "remind", "定时")):
        return None
    if _contains(lowered, ("传感器触发", "坐姿评分已连续", "检索主题：")):
        return None
    read_cues = (
        "是什么",
        "为什么",
        "没有提醒",
        "没提醒",
        "多少",
        "查看",
        "当前设置",
        "偏好",
        "多久",
        "how often",
    )
    write_cues = (
        "每",
        "以后",
        "设置",
        "改成",
        "开启",
        "打开",
        "恢复",
        "关闭",
        "停止",
        "取消",
        "不要",
        "静音",
        "mute",
    )
    interval_match = re.search(r"(?:每(?:工作)?\s*)?(\d{1,3})\s*分钟", lowered)
    is_write = bool(interval_match or _contains(lowered, write_cues))
    if not is_write:
        if _contains(lowered, read_cues):
            return IntentBundle(
                raw_task=task,
                intents=["reminder_policy_read"],
                requires_current_state=False,
                matched_cues=["reminder_policy_read"],
            )
        return None

    enabled: bool | None = None
    if _contains(lowered, ("不要提醒", "关闭提醒", "停止提醒", "取消提醒")):
        enabled = False
    elif interval_match or _contains(lowered, ("开启提醒", "打开提醒", "恢复提醒")):
        enabled = True

    mute: bool | None = None
    if _contains(lowered, ("取消静音", "恢复主动提醒", "解除静音")):
        mute = False
    elif "静音" in lowered or "mute" in lowered:
        mute = True

    interval = int(interval_match.group(1)) if interval_match else None
    change = ReminderPolicyChange(
        enabled=enabled,
        interval_minutes=interval,
        mute_proactive=mute,
    )
    return IntentBundle(
        raw_task=task,
        intents=["reminder_policy_write"],
        requires_current_state=False,
        side_effect="set_reminder_policy",
        reminder_change=change,
        matched_cues=["reminder_policy_write", *( [f"interval:{interval}"] if interval else [])],
    )


def _time_ranges(lowered: str) -> list[IntentTimeRange]:
    result: list[IntentTimeRange] = []
    if "最近一周" in lowered or "过去一周" in lowered or "last 7 days" in lowered:
        result.append(IntentTimeRange(label="last_7_days", hours=168))
    elif "昨天" in lowered or "yesterday" in lowered:
        result.append(IntentTimeRange(label="yesterday", hours=48))
    elif "上午" in lowered or "this morning" in lowered:
        result.append(IntentTimeRange(label="this_morning", hours=12))
    elif "今天" in lowered or "today" in lowered:
        result.append(IntentTimeRange(label="today", hours=24))
    elif "最近" in lowered:
        result.append(IntentTimeRange(label="recent", hours=1))
    elif _contains(lowered, ("过去一小时", "最近一小时", "last hour")):
        result.append(IntentTimeRange(label="last_hour", hours=1))
    if _contains(lowered, _CURRENT_CUES):
        result.insert(0, IntentTimeRange(label="current", hours=1))
    return result


def parse_intent(task: str) -> IntentBundle:
    """Normalize a user task using bounded, auditable domain rules."""

    value = str(task).strip()
    lowered = value.lower()
    desktop_query = (
        _contains(lowered, ("桌面活动", "电脑活动", "办公活动", "现在适合打扰", "现在可以打扰",
                            "可打扰状态", "当前会议状态", "我在开会吗", "现在在开会吗", "现在能提醒吗",
                            "现在能打扰", "现在是否在开会", "现在是否在会议中", "现在在会议中吗",
                            "应用切换", "切换了几次应用", "会议时长", "编程时长", "为什么暂缓提醒"))
        or bool(re.search(r"(今天|近七天|近7天|这周).{0,8}(编程|开会|参会|办公|查资料|写代码).{0,6}(多久|多长|时间|时长)", lowered))
    )
    if desktop_query and not _contains(lowered, ("设置", "改为", "关闭", "开启", "取消", "以后每")):
        return IntentBundle(raw_task=value, intents=["desktop_activity"],
                            requires_current_state=False, matched_cues=["desktop_activity"])
    reminder = _reminder_intent(value, lowered)
    if reminder is not None:
        return reminder

    if _contains(lowered, _WEATHER_CUES):
        return IntentBundle(
            raw_task=value,
            intents=["weather_query"],
            requires_current_state=False,
            requires_knowledge=False,
            matched_cues=["weather_query"],
            confidence=0.95,
        )

    if _contains(lowered, _EXTERNAL_SEARCH_CUES):
        return IntentBundle(
            raw_task=value,
            intents=["external_search"],
            requires_current_state=False,
            requires_knowledge=False,
            matched_cues=["external_search"],
            confidence=0.95,
        )

    metrics = [metric for metric, cues in _METRIC_CUES.items() if _contains(lowered, cues)]
    intents: list[str] = []
    matched: list[str] = []
    context_dependent = _contains(lowered, _CONTEXT_CUES)
    visual = _contains(lowered, _VISUAL_CUES)
    chart_calibration = visual and (
        _contains(lowered, _CHART_CALIBRATION_CUES)
        or "精确" in lowered
        or "准确读" in lowered
    )

    if visual:
        intents.append("visual_qa")
        matched.append("visual_qa")
        if chart_calibration:
            matched.append("chart_calibration")

    if _contains(lowered, _SENSOR_CUES):
        intents.append("sensor_status")
        matched.append("sensor_status")

    if _contains(lowered, _FORECAST_CUES):
        intents.append("wellness_forecast")
        matched.append("wellness_forecast")

    trend = _contains(lowered, _TREND_CUES) and (
        not visual
        or _contains(
            lowered,
            (
                "最近",
                "过去",
                "上午",
                "今天",
                "昨天",
                "历史",
                "recent",
                "past",
                "history",
            ),
        )
    )
    if trend:
        intents.append("metric_trend")
        matched.append("metric_trend")

    relationship = _contains(lowered, _RELATIONSHIP_CUES)
    if relationship:
        intents.append("metric_relationship")
        matched.append("metric_relationship")

    comparison = relationship or _contains(lowered, ("相比", "比较", "比上午", "比昨天", "比之前", "对比"))
    if comparison:
        intents.append("metric_comparison")
        matched.append("metric_comparison")

    explanation = _contains(lowered, _EXPLANATION_CUES)
    if explanation:
        intents.append("explanation")
        matched.append("explanation")

    explicit_current = _contains(lowered, _CURRENT_CUES)
    personal_advice = _contains(lowered, ("适合", "能否", "可不可以", "建议"))
    knowledge = visual or relationship or explanation or (
        _contains(lowered, _KNOWLEDGE_CUES)
        and not trend
        and (not explicit_current or personal_advice)
        and "sensor_status" not in intents
        and "wellness_forecast" not in intents
    )
    if knowledge:
        intents.append("knowledge_qa")
        matched.append("knowledge_qa")

    if not intents and not metrics and _contains(lowered, _GENERAL_CHAT_CUES):
        intents = ["general_chat"]
        matched.append("general_chat")
        requires_current = False
    else:
        pure_knowledge = bool(
            knowledge
            and not trend
            and (not explicit_current or personal_advice)
            and not relationship
        )
        requires_current = not pure_knowledge and "sensor_status" not in intents
        if requires_current and "current_state" not in intents:
            intents.insert(0, "current_state")
        if not intents:
            intents = ["current_state"]
            matched.append("default_current_state")

    return IntentBundle(
        raw_task=value,
        intents=list(dict.fromkeys(intents)),
        metrics=metrics,
        time_ranges=_time_ranges(lowered),
        requires_current_state=requires_current,
        requires_knowledge=knowledge,
        requires_chart_calibration=chart_calibration,
        context_dependent=context_dependent,
        matched_cues=matched,
        confidence=0.9 if matched else 0.7,
    )


def apply_personal_context(
    intent: IntentBundle,
    recalled_memories: list[dict[str, Any]],
) -> IntentBundle:
    """Prefer recalled user context for short elliptical follow-ups."""

    if not recalled_memories or intent.metrics:
        return intent
    lowered = intent.raw_task.lower().strip()
    if _contains(lowered, _SENSOR_CUES + _FORECAST_CUES):
        return intent
    graph_context = any(
        item.get("source_kind") == "personal_profile" for item in recalled_memories
    )
    cue = (
        lowered.rstrip("？?").endswith("呢")
        or _contains(lowered, ("还记得", "记得我", "我的偏好", "我的习惯", "我喜欢"))
        or (
            graph_context
            and _contains(lowered, ("受伤", "骨折", "脚伤", "怎么来的", "原因", "适合", "画像"))
        )
    )
    if not cue or len(intent.raw_task) > 40:
        return intent
    best_score = max(float(item.get("score") or 0.0) for item in recalled_memories)
    if best_score < 0.18:
        return intent
    personalized_knowledge = intent.requires_knowledge and _contains(
        lowered, ("适合", "建议", "如何", "怎么")
    )
    return IntentBundle(
        raw_task=intent.raw_task,
        intents=(
            list(dict.fromkeys([*intent.intents, "personal_context"]))
            if personalized_knowledge
            else ["personal_context"]
        ),
        metrics=[],
        time_ranges=[],
        requires_current_state=False,
        requires_knowledge=personalized_knowledge,
        context_dependent=True,
        matched_cues=[*intent.matched_cues, "recalled_personal_context"],
        confidence=max(intent.confidence, min(0.98, best_score + 0.35)),
    )


def analysis_task_type(intent: IntentBundle | dict[str, Any]) -> str:
    bundle = intent if isinstance(intent, IntentBundle) else IntentBundle.model_validate(intent)
    intents = set(bundle.intents)
    if "desktop_activity" in intents:
        return "desktop_activity"
    if "weather_query" in intents:
        return "weather"
    if "external_search" in intents:
        return "external_information"
    if "personal_context" in intents:
        return "personal_context"
    if "general_chat" in intents:
        return "general_chat"
    if "reminder_policy_read" in intents or "reminder_policy_write" in intents:
        return "reminder_policy"
    if "sensor_status" in intents:
        return "sensor_status"
    if "wellness_forecast" in intents:
        return "wellness_forecast"
    if "visual_qa" in intents:
        return "visual_qa"
    if intents <= {"knowledge_qa", "explanation"}:
        return "knowledge_qa"
    metric_groups = {
        "ppg_analysis": {"heart_rate_bpm", "rmssd_ms"},
        "environment_analysis": {"temperature_c", "humidity_percent"},
        "posture_analysis": {"posture_score", "screen_distance_cm"},
    }
    matched = [name for name, values in metric_groups.items() if set(bundle.metrics) & values]
    return matched[0] if len(matched) == 1 else "health_snapshot"


def initial_tool_plan(intent: IntentBundle | dict[str, Any]) -> list[dict[str, Any]]:
    """Return a deterministic first-round plan with a single shared snapshot."""

    bundle = intent if isinstance(intent, IntentBundle) else IntentBundle.model_validate(intent)
    intents = set(bundle.intents)
    if "desktop_activity" in intents:
        plan = [{"name": "get_desktop_context", "arguments": {}}]
        if _contains(bundle.raw_task, ("今天", "近七天", "近7天", "这周", "累计", "时长", "统计")):
            days = 7 if _contains(bundle.raw_task, ("近七天", "近7天")) else 1
            if "这周" in bundle.raw_task:
                days = date.today().weekday() + 1
            plan.append({"name": "get_desktop_activity_summary", "arguments": {"days": days}})
        return plan
    if "reminder_policy_write" in intents:
        change = bundle.reminder_change or ReminderPolicyChange()
        return [{"name": "set_reminder_policy", "arguments": change.model_dump(exclude_none=True)}]
    if "reminder_policy_read" in intents:
        return [{"name": "get_reminder_policy", "arguments": {}}]

    plan: list[dict[str, Any]] = []
    if "sensor_status" in intents:
        plan.extend(
            [
                {"name": "get_sensor_health", "arguments": {}},
                {"name": "analyze_current_health", "arguments": {}},
            ]
        )
    elif bundle.requires_current_state or {"metric_trend", "metric_comparison"} & intents:
        plan.extend(
            [
                {"name": "get_health_snapshot", "arguments": {}},
                {"name": "analyze_current_health", "arguments": {}},
            ]
        )
        if "wellness_forecast" in intents:
            plan.insert(1, {"name": "get_wellness_forecast", "arguments": {}})
    if bundle.requires_knowledge:
        plan.append({"name": "search_health_knowledge", "arguments": {}})
    if "visual_qa" in intents:
        plan.append({"name": "search_visual_knowledge", "arguments": {}})
    return plan


def build_evidence_requirements(
    intent: IntentBundle | dict[str, Any],
) -> list[EvidenceRequirement]:
    bundle = intent if isinstance(intent, IntentBundle) else IntentBundle.model_validate(intent)
    requirements: list[EvidenceRequirement] = []
    for name in bundle.intents:
        if name == "current_state":
            requirements.append(
                EvidenceRequirement(
                    intent=name,
                    required_tools=["get_health_snapshot", "analyze_current_health"],
                    required_metrics=bundle.metrics,
                    minimum_quality="medium",
                    minimum_confidence=0.4,
                )
            )
        elif name == "wellness_forecast":
            requirements.append(
                EvidenceRequirement(intent=name, required_tools=["get_wellness_forecast"])
            )
        elif name in {"metric_trend", "metric_comparison"}:
            requirements.append(
                EvidenceRequirement(
                    intent=name,
                    required_tools=["query_metric_history"],
                    required_metrics=bundle.metrics or ["heart_rate_bpm"],
                    minimum_samples=2,
                )
            )
        elif name == "metric_relationship":
            requirements.append(
                EvidenceRequirement(
                    intent=name,
                    required_tools=["search_health_knowledge"],
                    optional_tools=["query_metric_history"],
                    required_metrics=bundle.metrics,
                )
            )
        elif name in {"explanation", "knowledge_qa"}:
            requirements.append(
                EvidenceRequirement(intent=name, required_tools=["search_health_knowledge"])
            )
        elif name == "visual_qa":
            requirements.append(
                EvidenceRequirement(
                    intent=name,
                    required_tools=["search_visual_knowledge"],
                    optional_tools=[
                        "describe_document_image",
                        "answer_chart_question",
                        "calibrate_chart_coordinates",
                    ],
                )
            )
        elif name == "sensor_status":
            requirements.append(
                EvidenceRequirement(intent=name, required_tools=["get_sensor_health"])
            )
        elif name == "desktop_activity":
            requirements.append(EvidenceRequirement(intent=name, required_tools=["get_desktop_context"]))
        elif name == "reminder_policy_read":
            requirements.append(
                EvidenceRequirement(intent=name, required_tools=["get_reminder_policy"])
            )
        elif name == "reminder_policy_write":
            requirements.append(
                EvidenceRequirement(
                    intent=name,
                    required_tools=["set_reminder_policy"],
                    allow_limited_answer=False,
                )
            )
        elif name in {"external_search", "weather_query"}:
            requirements.append(EvidenceRequirement(intent=name))
    return requirements


_WEATHER_TIME_SCOPE = (
    r"(?:今天|明天|后天|未来\s*(?:[1-7]|[一二三四五六七两])\s*[天日]|"
    r"未来\s*(?:一|1)?\s*周)"
)


def extract_weather_days(task: str) -> int:
    """Read a bounded forecast horizon from the current request."""

    value = str(task)
    match = re.search(
        r"未来\s*([1-7一二三四五六七两])\s*[天日]",
        value,
        flags=re.I,
    )
    if match:
        token = match.group(1)
        return {
            "一": 1,
            "二": 2,
            "两": 2,
            "三": 3,
            "四": 4,
            "五": 5,
            "六": 6,
            "七": 7,
        }.get(token, int(token) if token.isdigit() else 1)
    if re.search(r"未来\s*(?:一|1)?\s*周", value, flags=re.I):
        return 7
    return 1


def extract_weather_locations(task: str) -> list[str]:
    """Extract up to four locations explicitly present in one weather request."""

    value = str(task).strip()
    chinese_pattern = (
        rf"(?:{_WEATHER_TIME_SCOPE}\s*)?"
        rf"([\u4e00-\u9fff、，,]{{2,48}}?)"
        rf"(?:\s*{_WEATHER_TIME_SCOPE})?\s*(?:的|什么)?\s*"
        r"(?:天气预报|天气情况|天气|会不会下雨|会下雨)"
    )
    match = re.search(chinese_pattern, value, flags=re.I)
    candidates: list[str] = []
    if match:
        location_group = match.group(1).strip(" ，,。.!！?？")
        location_group = re.sub(
            r"^(?:请问|麻烦|帮我|帮忙|查一下|查询|看看|我想知道|想知道)",
            "",
            location_group,
        ).strip()
        location_group = re.sub(
            rf"{_WEATHER_TIME_SCOPE}$", "", location_group, flags=re.I
        ).strip()
        has_inner_separator = bool(
            re.search(r".(?:以及|和|与|、|及).", location_group)
        )
        if has_inner_separator:
            candidates = re.split(r"(?:以及|和|与|、|及)", location_group)
        else:
            candidates = [location_group]
    else:
        english_match = re.search(
            r"(?:weather|forecast)\s+(?:in|for)\s+"
            r"([A-Za-z][A-Za-z .,'-]{1,100})",
            value,
            flags=re.I,
        )
        if english_match:
            candidates = re.split(
                r"\s*(?:,|\band\b|\b&\b)\s*",
                english_match.group(1),
                flags=re.I,
            )

    locations: list[str] = []
    ignored = {"今天", "明天", "后天", "什么", "未来", "天气"}
    for candidate in candidates:
        location = candidate.strip(" ，,。.!！?？")
        if not location or location in ignored or location in locations:
            continue
        locations.append(location[:120])
        if len(locations) >= 4:
            break
    return locations


def extract_weather_location(task: str) -> str | None:
    """Return the first explicit location for callers that only need one."""

    locations = extract_weather_locations(task)
    return locations[0] if locations else None


def history_hours(intent: IntentBundle | dict[str, Any]) -> float:
    bundle = intent if isinstance(intent, IntentBundle) else IntentBundle.model_validate(intent)
    return max((scope.hours for scope in bundle.time_ranges), default=1.0)
