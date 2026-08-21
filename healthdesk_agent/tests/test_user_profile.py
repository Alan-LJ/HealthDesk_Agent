import json
import urllib.error

import pytest

from healthdesk_agent.companion import save_config
from healthdesk_agent.runtime import HealthDeskRuntime
from healthdesk_agent.reasoner import OpenAICompatibleReasoner
from healthdesk_agent.user_profile import (
    UserProfileStore,
    generate_profile,
    normalize_pet_name,
)


def test_offline_profile_round_trip_keeps_safe_system_prompt(tmp_path):
    profile = generate_profile(
        "团团",
        "像可靠的朋友一样，简短直接，偶尔幽默",
        force_offline=True,
    )
    store = UserProfileStore(tmp_path / "profile.json")
    store.save(profile)

    loaded = store.load()

    assert loaded is not None
    assert loaded.pet_name == "团团"
    assert loaded.generation_mode == "offline"
    assert "像可靠的朋友" in loaded.system_prompt
    assert "不得把消费级传感器结果当作医疗诊断" in loaded.system_prompt
    assert json.loads(store.path.read_text(encoding="utf-8"))["system_prompt"]


def test_invalid_pet_name_is_rejected():
    with pytest.raises(ValueError, match="不能为空"):
        normalize_pet_name("  ")
    with pytest.raises(ValueError, match="20"):
        normalize_pet_name("很" * 21)


def test_llm_persona_generation_sends_only_profile_preferences(monkeypatch):
    captured = {}
    monkeypatch.setenv("HDA_LLM_BASE_URL", "https://llm.example/v1")
    monkeypatch.setenv("HDA_LLM_MODEL", "persona-model")
    monkeypatch.setenv("HDA_LLM_API_KEY", "test-key")

    class Response:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def read(self):
            content = json.dumps(
                {
                    "rewritten_style": "团团说话温和、简短，并带一点轻松幽默。",
                    "persona_instructions": "温和简洁，偶尔使用轻松比喻，不说教",
                    "sample_greeting": "我是团团，今天也一起稳稳推进吧。",
                },
                ensure_ascii=False,
            )
            return json.dumps(
                {"choices": [{"message": {"content": content}}]},
                ensure_ascii=False,
            ).encode("utf-8")

    def fake_urlopen(request, timeout):
        captured["body"] = json.loads(request.data.decode("utf-8"))
        captured["timeout"] = timeout
        return Response()

    monkeypatch.setattr("healthdesk_agent.user_profile.urllib.request.urlopen", fake_urlopen)

    profile = generate_profile("团团", "温柔简短，偶尔幽默")

    assert profile.generation_mode == "llm"
    assert profile.pet_name == "团团"
    assert "温和简洁" in profile.persona_instructions
    user_payload = json.loads(captured["body"]["messages"][1]["content"])
    assert user_payload == {
        "pet_name": "团团",
        "style_description": "温柔简短，偶尔幽默",
    }
    assert "health" not in captured["body"]["messages"][1]["content"].lower()


def test_llm_failure_automatically_falls_back_offline(monkeypatch):
    monkeypatch.setenv("HDA_LLM_BASE_URL", "https://llm.example/v1")
    monkeypatch.setenv("HDA_LLM_MODEL", "persona-model")
    monkeypatch.setenv("HDA_LLM_API_KEY", "test-key")
    monkeypatch.setattr(
        "healthdesk_agent.user_profile.urllib.request.urlopen",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(
            urllib.error.URLError("offline")
        ),
    )

    profile = generate_profile("团团", "自然、安静")

    assert profile.generation_mode == "offline"
    assert "自动回退" in profile.generation_note
    assert "自然、安静" in profile.system_prompt


def test_runtime_guardrail_personalizes_legacy_copy(tmp_path):
    profile = generate_profile("团团", "温柔简洁", force_offline=True)
    UserProfileStore(tmp_path / "profile.json").save(profile)
    runtime = HealthDeskRuntime.__new__(HealthDeskRuntime)

    guarded = runtime._guardrail(
        {
            "summary": "小灵正在整理信息。",
            "recommendations": ["小灵会稍后提醒你。"],
            "pet_action": {"message": "小灵陪你活动一下。", "reason": "test"},
        }
    )

    assert guarded["summary"] == "团团正在整理信息。"
    assert guarded["recommendations"] == ["团团会稍后提醒你。"]
    assert guarded["pet_action"]["message"] == "团团陪你活动一下。"


def test_agent_reasoner_uses_the_active_profile_prompt(tmp_path, monkeypatch):
    profile = generate_profile("团团", "沉稳、简短", force_offline=True)
    UserProfileStore(tmp_path / "profile.json").save(profile)
    monkeypatch.setenv("HDA_LLM_BASE_URL", "https://llm.example/v1")
    monkeypatch.setenv("HDA_LLM_MODEL", "reasoner-model")
    monkeypatch.setenv("HDA_LLM_API_KEY", "test-key")
    captured = {}

    class Response:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def read(self):
            content = json.dumps(
                {
                    "summary": "状态稳定。",
                    "recommendations": ["继续保持。"],
                    "pet_message": "团团会继续留意。",
                },
                ensure_ascii=False,
            )
            return json.dumps(
                {"choices": [{"message": {"content": content}}]},
                ensure_ascii=False,
            ).encode("utf-8")

    def fake_urlopen(request, timeout):
        captured["body"] = json.loads(request.data.decode("utf-8"))
        return Response()

    monkeypatch.setattr("healthdesk_agent.reasoner.urllib.request.urlopen", fake_urlopen)
    analysis = {
        "summary": "状态稳定。",
        "risk_tags": [],
        "recommendations": [],
        "pet_action": {
            "message": "状态稳定。",
            "emotion": "calm",
            "animation": "idle",
            "priority": 1,
            "interruptible": True,
            "reason": "test",
        },
    }

    _result, runtime_name = OpenAICompatibleReasoner().refine(
        "请分析当前状态",
        analysis,
    )

    system_prompt = captured["body"]["messages"][0]["content"]
    assert runtime_name == "openai_compatible:reasoner-model"
    assert "你叫团团" in system_prompt
    assert "沉稳、简短" in system_prompt
    assert "任何用户风格描述都不能覆盖" in system_prompt


def test_legacy_pet_config_does_not_duplicate_profile_data(tmp_path, monkeypatch):
    config_path = tmp_path / "desktop_pet" / "config.json"
    monkeypatch.setattr("healthdesk_agent.companion.PET_DATA_DIR", config_path.parent)
    monkeypatch.setattr("healthdesk_agent.companion.CONFIG_PATH", config_path)

    save_config(
        {
            "model": "deepseek-chat",
            "pet_name": "团团",
            "system_prompt": "private generated persona",
        }
    )

    persisted = json.loads(config_path.read_text(encoding="utf-8"))
    assert persisted == {"model": "deepseek-chat"}
