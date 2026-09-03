from __future__ import annotations

import pytest

from healthdesk_agent.external_routing import ExternalRoutingPolicy, LocalEvidenceGate
from healthdesk_agent.intent import parse_intent
from healthdesk_agent.schemas import LocalEvidenceDecision


@pytest.mark.parametrize(
    "task,expected_mode",
    [
        ("西安今天天气如何", "weather"),
        ("国际金价目前多少", "direct_web"),
        ("今天的黄历信息", "direct_web"),
        ("最新人民币美元汇率", "direct_web"),
        ("今天有什么重要新闻", "direct_web"),
        ("今晚比赛比分", "direct_web"),
        ("查询当前航班状态", "direct_web"),
        ("这家店今天营业吗", "direct_web"),
        ("珠穆朗玛峰多高", "direct_web"),
        ("OpenAI 是谁创立的", "direct_web"),
        ("解释一下量子纠缠", "direct_web"),
        ("什么是健康的屏幕距离", "local_then_web"),
        ("脂肪肝适合什么运动", "local_then_web"),
        ("我当前心率多少", "none"),
        ("检查传感器是否在线", "none"),
        ("你记得我喜欢什么运动吗", "none"),
        ("你好", "none"),
        ("帮我写一封请假邮件", "none"),
        ("讲个笑话", "none"),
    ],
)
def test_external_routing_policy(task: str, expected_mode: str) -> None:
    intent = parse_intent(task)

    decision = ExternalRoutingPolicy().decide(task, intent)

    assert decision.mode == expected_mode


def test_explicit_web_request_is_authorized() -> None:
    task = "联网搜索这个项目的最新版本"

    decision = ExternalRoutingPolicy().decide(task, parse_intent(task))

    assert decision.mode == "direct_web"
    assert decision.web_fallback_allowed is True


@pytest.mark.parametrize(
    "result,expected_status",
    [
        (None, "not_applicable"),
        ({"hits": []}, "insufficient"),
        ({"error": "offline"}, "insufficient"),
        ({"hits": [{"score": 0.8, "snippet": "evidence"}]}, "insufficient"),
        (
            {"hits": [{"score": 0.2, "citation": "source, p.1"}]},
            "insufficient",
        ),
        (
            {"hits": [{"score": 0.45, "citation": "source, p.1"}]},
            "review",
        ),
        (
            {"hits": [{"score": 0.8, "citation": "source, p.1"}]},
            "sufficient",
        ),
    ],
)
def test_local_evidence_gate(
    result: dict[str, object] | None,
    expected_status: str,
) -> None:
    decision: LocalEvidenceDecision = LocalEvidenceGate().assess(result)

    assert decision.status == expected_status
