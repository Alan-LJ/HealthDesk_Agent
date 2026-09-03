import pytest

from healthdesk_agent.disclaimer_policy import (
    HEALTH_DISCLAIMER,
    HEALTH_TASK_TYPES,
    NON_HEALTH_TASK_TYPES,
    health_disclaimer_notice,
    should_show_health_disclaimer,
)


@pytest.mark.parametrize("task_type", sorted(HEALTH_TASK_TYPES))
def test_health_task_types_show_disclaimer(task_type):
    assert should_show_health_disclaimer(
        "请处理当前请求",
        task_type=task_type,
    )


@pytest.mark.parametrize("task_type", sorted(NON_HEALTH_TASK_TYPES))
def test_non_health_task_types_hide_disclaimer(task_type):
    assert not should_show_health_disclaimer(
        "请处理当前请求",
        task_type=task_type,
    )


@pytest.mark.parametrize(
    "task",
    [
        "我有心脏病，深圳天气适合运动吗",
        "腿受伤了，今天适合出门吗",
        "当前心率高，室外温度适合散步吗",
        "治疗期间需要去医院，天气如何",
        "医生建议就医，今天会下雨吗",
    ],
)
def test_health_semantics_override_weather_default(task):
    assert should_show_health_disclaimer(task, task_type="weather")


def test_health_semantics_in_summary_override_non_health_type():
    assert should_show_health_disclaimer(
        "深圳天气如何",
        task_type="weather",
        summary="当前气温较高，有胸闷症状时不要勉强活动。",
    )


def test_sensor_status_summary_can_name_vitals_without_showing_disclaimer():
    assert not should_show_health_disclaimer(
        "请检查当前所有传感器状态",
        task_type="sensor_status",
        summary="Polar PPG 已连接，心率字段可用。",
    )


def test_weather_not_suitable_phrase_is_not_mistaken_for_discomfort():
    assert not should_show_health_disclaimer(
        "深圳天气不适合出门吗",
        task_type="weather",
        summary="今天有强降雨，不适合户外活动。",
    )


def test_actual_discomfort_still_overrides_weather_default():
    assert should_show_health_disclaimer(
        "我感觉不适，深圳天气适合外出吗",
        task_type="weather",
    )


def test_unknown_task_type_uses_risk_tags_or_health_semantics():
    assert not should_show_health_disclaimer(
        "解释这个结果",
        task_type="future_task",
    )
    assert should_show_health_disclaimer(
        "解释这个结果",
        task_type="future_task",
        risk_tags=["wellness_attention"],
    )
    assert should_show_health_disclaimer(
        "解释这个心率结果",
        task_type="future_task",
    )


@pytest.mark.parametrize(
    ("task", "result", "expected"),
    [
        (
            "段奕宏最新的电视剧是什么",
            {
                "task_type": "external_information",
                "summary": "已找到最新公开信息。",
                "risk_tags": [],
            },
            "",
        ),
        (
            "分析当前 PPG",
            {
                "task_type": "ppg_analysis",
                "summary": "当前信号质量良好。",
                "risk_tags": [],
            },
            HEALTH_DISCLAIMER,
        ),
    ],
)
def test_notice_returns_only_fixed_disclaimer_or_empty(task, result, expected):
    assert health_disclaimer_notice(task, result) == expected
