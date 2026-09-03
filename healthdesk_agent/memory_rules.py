"""Versioned Chinese memory triggers, aliases, weights and profile thresholds."""

from __future__ import annotations


RULESET_VERSION = "zh-CN-v2"

MEMORY_DECISION_PRIORITY = {
    "user_correction": 50,
    "safety_rule": 40,
    "explicit_rule": 30,
    "llm_review": 20,
    "frequency_inference": 10,
}

EXPLICIT_MEMORY_TRIGGERS = (
    "请记住",
    "帮我记住",
    "记一下",
    "记下来",
    "记着",
    "别忘了",
    "存一下",
    "保存一下",
    "加到记忆里",
    "你要记得",
    "记住",
)

TIME_CONTINUATION_TRIGGERS = (
    "以后",
    "今后",
    "从现在起",
    "往后",
    "之后",
    "后续",
    "接下来",
    "下次",
    "下回",
    "下一次",
)

REMINDER_TRIGGERS = (
    "提醒我",
    "记得提醒我",
    "到时提醒我",
    "别忘了提醒我",
)

POSITIVE_PREFERENCE_TRIGGERS = (
    "我喜欢",
    "我爱",
    "我很喜欢",
    "我挺喜欢",
    "我最喜欢",
    "我比较喜欢",
    "我偏爱",
    "我偏好",
    "我更喜欢",
    "我的爱好是",
    "我对",
)

NEGATIVE_PREFERENCE_TRIGGERS = (
    "我不喜欢",
    "我不爱",
    "我讨厌",
    "我不想",
    "我不吃",
    "我不做",
    "我需要避免",
)

HABIT_TRIGGERS = (
    "我习惯",
    "我通常",
    "我一般",
    "我经常",
    "我常常",
    "我平时",
    "我每天",
    "我每周",
    "我一直",
    "我最近",
    "我正在",
    "我开始",
    "我停止",
    "我坚持",
)

EXPLICIT_GOAL_TRIGGERS = (
    "我的目标是",
    "我的目标为",
    "我的计划是",
    "我打算",
    "我准备",
    "我想达到",
    "我想坚持",
)

AMBIGUOUS_INTENT_TRIGGERS = (
    "我希望",
    "我想要",
    "我期望",
    "我更希望",
    "我需要",
    "我得",
    "我必须",
    "我想",
    "我关注",
)

NEED_GOAL_TRIGGERS = tuple(
    dict.fromkeys(EXPLICIT_GOAL_TRIGGERS + AMBIGUOUS_INTENT_TRIGGERS)
)

MONITORING_INTENT_MARKERS = (
    "关注",
    "监测",
    "监控",
    "留意",
    "参数",
    "指标",
    "标准",
    "了解",
    "查询",
    "查看",
)

TRANSIENT_REQUEST_MARKERS = ("今天", "明天", "后天", "现在", "当前", "这次")
INFORMATION_REQUEST_MARKERS = ("知道", "查询", "查看", "告诉", "是什么", "多少")

DEVICE_TRIGGERS = (
    "我使用",
    "我正在使用",
    "我用",
    "我在用",
    "我常用",
    "我戴的是",
    "我的设备",
    "我的手表",
    "我的传感器",
)

IDENTITY_TRIGGERS = (
    "我是",
    "我叫",
    "我的名字是",
    "叫我",
    "我的职业是",
    "我的工作是",
)

HEALTH_TRIGGERS = (
    "我有",
    "我患有",
    "我被诊断为",
    "我过敏",
    "我曾经",
    "我以前",
    "我受伤",
    "我受过伤",
    "我骨折",
    "我骨折过",
    "我正在服用",
)

CORRECTION_TRIGGERS = (
    "纠正一下",
    "我不是",
    "不是每天",
    "只是关注",
    "不是偏好",
    "就是因为",
    "不再",
    "我不再",
    "我现在不",
    "现在不打",
    "改成",
    "现在不是",
    "之前说错了",
    "更正一下",
)

DELETION_TRIGGERS = (
    "忘掉",
    "删掉",
    "不要记",
    "取消这条",
)

THIRD_PERSON_MARKERS = (
    "朋友",
    "同事",
    "家人",
    "他喜欢",
    "她喜欢",
    "他们",
    "她们",
)

HYPOTHETICAL_MARKERS = ("如果", "假如", "要是", "可能", "也许", "假设")

ALL_MEMORY_TRIGGERS = tuple(
    dict.fromkeys(
        EXPLICIT_MEMORY_TRIGGERS
        + TIME_CONTINUATION_TRIGGERS
        + REMINDER_TRIGGERS
        + POSITIVE_PREFERENCE_TRIGGERS
        + NEGATIVE_PREFERENCE_TRIGGERS
        + HABIT_TRIGGERS
        + NEED_GOAL_TRIGGERS
        + DEVICE_TRIGGERS
        + IDENTITY_TRIGGERS
        + HEALTH_TRIGGERS
        + CORRECTION_TRIGGERS
        + DELETION_TRIGGERS
    )
)

SIGNAL_WEIGHTS = {
    "explicit_instruction": 3.0,
    "explicit_statement": 2.0,
    "habit_statement": 1.5,
    "mention": 1.0,
    "question": 0.25,
    "correction": 2.0,
    "deletion": 3.0,
}

TOPIC_INTEREST_MIN_MESSAGES = 3
TOPIC_INTEREST_MIN_DAYS = 2
TOPIC_INTEREST_CONFIDENCE_CAP = 0.65
CURRENT_ACTIVITY_HALF_LIFE_DAYS = 30.0

ENTITY_ALIASES: dict[str, tuple[str, ...]] = {
    "sport.badminton": ("羽毛球", "打羽毛球", "打羽球"),
    "activity.morning_run": ("晨跑", "早晨跑步", "早上跑步"),
    "food.jelly": ("果冻",),
    "health.fatty_liver": ("脂肪肝",),
    "injury.right_ankle_fracture": ("右脚踝骨折", "右脚踝受伤"),
    "injury.ankle_fracture": ("脚踝骨折", "脚踝受伤"),
    "injury.fracture": ("骨折", "受伤"),
    "skill.singing": ("唱歌好听", "唱歌", "歌唱"),
    "health.diet_control": ("控制饮食", "饮食控制"),
    "health.exercise_more": ("加强运动", "增加运动"),
    "environment.formaldehyde": ("甲醛",),
    "device.polar_verity_sense": ("polar verity sense", "verity sense"),
}

AMBIGUOUS_ALIASES: dict[str, tuple[str, ...]] = {
    "打球": ("sport.badminton",),
}


def aliases_for_entity(canonical_entity: str) -> tuple[str, ...]:
    return ENTITY_ALIASES.get(canonical_entity, ())


def canonical_entity_for_text(value: str, context: str = "") -> str | None:
    lowered = value.strip().lower()
    combined = f"{context} {value}".lower()
    for canonical, aliases in ENTITY_ALIASES.items():
        if any(alias.lower() in lowered for alias in aliases):
            if canonical == "injury.ankle_fracture" and "右脚踝" in combined:
                return "injury.right_ankle_fracture"
            return canonical
    for alias, candidates in AMBIGUOUS_ALIASES.items():
        if alias in lowered:
            for candidate in candidates:
                if any(item.lower() in combined for item in aliases_for_entity(candidate)):
                    return candidate
            return None
    return None


def canonical_entities_for_text(value: str, context: str = "") -> list[str]:
    """Return every unambiguous canonical entity mentioned in the text."""

    combined = f"{context} {value}".lower()
    matched: list[str] = []
    right_ankle = "右脚踝" in combined
    for canonical, aliases in ENTITY_ALIASES.items():
        if not any(alias.lower() in combined for alias in aliases):
            continue
        if canonical == "injury.ankle_fracture" and right_ankle:
            continue
        if canonical == "injury.fracture" and any(
            item.startswith("injury.") for item in matched
        ):
            continue
        matched.append(canonical)
    for alias, candidates in AMBIGUOUS_ALIASES.items():
        if alias not in combined:
            continue
        for candidate in candidates:
            if any(item.lower() in combined for item in aliases_for_entity(candidate)):
                matched.append(candidate)
    return list(dict.fromkeys(matched))


def query_aliases(value: str) -> list[str]:
    lowered = value.lower()
    expanded = [value]
    for aliases in ENTITY_ALIASES.values():
        if any(alias.lower() in lowered for alias in aliases):
            expanded.extend(aliases)
    return list(dict.fromkeys(expanded))
