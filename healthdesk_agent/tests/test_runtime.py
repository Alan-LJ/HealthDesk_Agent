from datetime import datetime, timezone

from healthdesk_agent.disclaimer_policy import HEALTH_DISCLAIMER
from healthdesk_agent.repository import AgentRepository
from healthdesk_agent.runtime import HealthDeskRuntime
from healthdesk_agent.schemas import FeatureEnvelope
from healthdesk_agent.tools import HealthDeskTools


def add_environment(repository: AgentRepository, temperature: float, humidity: float) -> FeatureEnvelope:
    feature = FeatureEnvelope(
        sensor_id="ess-test",
        sensor_kind="environment",
        observed_at=datetime.now(timezone.utc),
        quality="high",
        confidence=0.95,
        payload={
            "temperature_c": temperature,
            "humidity_percent": humidity,
            "signal_quality": "high",
            "confidence": 0.95,
        },
    )
    repository.save_feature(feature)
    return feature


def guardrail_input(task_type: str, *, summary: str = "已完成当前请求") -> dict:
    return {
        "task_type": task_type,
        "risk_tags": [],
        "summary": summary,
        "recommendations": [],
        "pet_action": {
            "emotion": "calm",
            "animation": "idle",
            "message": "已完成",
            "priority": 1,
            "interruptible": True,
            "reason": "test",
        },
    }


def test_runtime_works_without_llm_or_sensor_data(tmp_path, monkeypatch):
    monkeypatch.delenv("HDA_LLM_API_KEY", raising=False)
    repository = AgentRepository(tmp_path / "agent.db")
    result = HealthDeskRuntime(repository).run("分析当前状态")
    assert result.output.runtime == "workflow_fallback:local_deterministic"
    assert result.stop_reason == "workflow_fallback"
    assert "ppg_unavailable" in result.output.risk_tags
    assert result.output.guardrail_notice
    assert repository.count("agent_runs") == 1
    repository.close()


def test_environment_rule_creates_structured_pet_action(tmp_path):
    repository = AgentRepository(tmp_path / "agent.db")
    feature = add_environment(repository, 31.0, 25.0)
    runtime = HealthDeskRuntime(repository)
    result = runtime.run("环境温湿度怎么样")
    assert "temperature_high" in result.output.risk_tags
    assert "humidity_low" in result.output.risk_tags
    assert result.output.pet_action.priority >= 2
    assert runtime.proactive_reason(feature) == "temperature"
    repository.close()


def test_tools_do_not_claim_unimplemented_presence_capability(tmp_path):
    repository = AgentRepository(tmp_path / "agent.db")
    snapshot = HealthDeskTools(repository).get_health_snapshot()
    assert snapshot["capabilities"]["presence"] is False
    assert snapshot["capabilities"]["sitting_duration"] is False
    assert snapshot["capabilities"]["posture_assessment"] is True
    assert snapshot["capabilities"]["vlm"] is False
    assert snapshot["capabilities"]["camera_frame_forwarded_to_agent"] is False
    assert snapshot["capabilities"]["raw_ppg_forwarded_to_llm"] is False
    repository.close()


def test_sensor_status_is_not_replaced_by_rr_sample_warning(tmp_path):
    repository = AgentRepository(tmp_path / "agent.db")
    repository.save_feature(
        FeatureEnvelope(
            sensor_id="verity-test",
            sensor_kind="ppg_vital",
            observed_at=datetime.now(timezone.utc),
            quality="high",
            confidence=0.95,
            payload={
                "source": "polar_verity_sense",
                "heart_rate_bpm": 72,
                "rr_count_60s": 0,
                "signal_quality": "high",
                "confidence": 0.95,
            },
        )
    )
    result = HealthDeskRuntime(repository).run("请检查当前所有传感器状态")
    assert result.output.task_type == "sensor_status"
    assert "RR" not in result.output.summary
    assert "rr_samples_insufficient" not in result.output.risk_tags
    assert result.output.guardrail_notice == ""
    repository.close()


def test_high_heart_rate_uses_safety_language(tmp_path):
    repository = AgentRepository(tmp_path / "agent.db")
    feature = FeatureEnvelope(
        sensor_id="verity-test",
        sensor_kind="ppg_vital",
        observed_at=datetime.now(timezone.utc),
        quality="high",
        confidence=0.95,
        payload={
            "source": "polar_verity_sense",
            "device_type": "optical_ppg",
            "heart_rate_bpm": 130,
            "signal_quality": "high",
            "confidence": 0.95,
        },
    )
    repository.save_feature(feature)
    runtime = HealthDeskRuntime(repository)
    result = runtime.run("看一下心率")
    assert "heart_rate_attention_high" in result.output.risk_tags
    assert result.output.pet_action.priority == 5
    assert "医疗" in "".join(result.output.recommendations)
    assert result.output.guardrail_notice == HEALTH_DISCLAIMER
    assert runtime.proactive_reason(feature) == "ppg_high"
    repository.close()


def test_raw_ppg_sdk_mode_is_reported_without_inventing_heart_rate(tmp_path):
    repository = AgentRepository(tmp_path / "agent.db")
    repository.save_feature(
        FeatureEnvelope(
            sensor_id="verity-test",
            sensor_kind="ppg_vital",
            observed_at=datetime.now(timezone.utc),
            quality="high",
            confidence=0.9,
            payload={
                "source": "polar_verity_sense",
                "device_type": "optical_ppg",
                "raw_ppg_available": True,
                "ppg_stream_mode": "ppg",
                "ppg_sample_rate_hz": 55,
                "ppg_channel_count": 3,
                "signal_quality": "high",
                "confidence": 0.9,
            },
        )
    )
    tools = HealthDeskTools(repository)
    snapshot = tools.get_health_snapshot()
    result = tools.analyze_current_health("查看原始 PPG")
    assert snapshot["capabilities"]["raw_ppg_available_locally"] is True
    assert snapshot["capabilities"]["raw_ppg_forwarded_to_llm"] is False
    assert "SDK Mode" in result["summary"]
    assert "ppg_unavailable" not in result["risk_tags"]
    repository.close()


def test_guardrail_hides_disclaimer_for_external_information_and_weather(tmp_path):
    repository = AgentRepository(tmp_path / "agent.db")
    runtime = HealthDeskRuntime(repository)

    external = runtime._guardrail(
        guardrail_input("external_information", summary="已找到最新电视剧信息。"),
        "段奕宏最新的电视剧是什么",
    )
    weather = runtime._guardrail(
        guardrail_input("weather", summary="深圳未来三天以多云为主。"),
        "深圳未来三天天气如何",
    )

    assert external["guardrail_notice"] == ""
    assert weather["guardrail_notice"] == ""
    runtime.close()
    repository.close()


def test_guardrail_keeps_disclaimer_for_health_snapshot_and_ppg(tmp_path):
    repository = AgentRepository(tmp_path / "agent.db")
    runtime = HealthDeskRuntime(repository)

    health = runtime._guardrail(
        guardrail_input("health_snapshot"),
        "分析当前状态",
    )
    ppg = runtime._guardrail(
        guardrail_input("ppg_analysis"),
        "分析当前数据",
    )

    assert health["guardrail_notice"] == HEALTH_DISCLAIMER
    assert ppg["guardrail_notice"] == HEALTH_DISCLAIMER
    runtime.close()
    repository.close()


def test_guardrail_health_semantics_override_weather_and_trace_status(tmp_path):
    repository = AgentRepository(tmp_path / "agent.db")
    runtime = HealthDeskRuntime(repository)

    state = runtime._guardrail_node(
        {
            "analysis": guardrail_input(
                "weather",
                summary="深圳今天温度适宜，可以结合自身状态安排活动。",
            ),
            "task": "我有心脏病，深圳天气适合运动吗",
            "trace": [],
        }
    )

    assert state["guarded"]["guardrail_notice"] == HEALTH_DISCLAIMER
    assert state["trace"][-1]["disclaimer_status"] == "shown"
    assert "心脏病" not in state["trace"][-1]
    runtime.close()
    repository.close()


def test_guardrail_trace_marks_hidden_for_non_health_answer(tmp_path):
    repository = AgentRepository(tmp_path / "agent.db")
    runtime = HealthDeskRuntime(repository)

    state = runtime._guardrail_node(
        {
            "analysis": guardrail_input("external_information"),
            "task": "最近有哪些新电视剧",
            "trace": [],
        }
    )

    assert state["guarded"]["guardrail_notice"] == ""
    assert state["trace"][-1]["disclaimer_status"] == "hidden"
    runtime.close()
    repository.close()
