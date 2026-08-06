from datetime import datetime, timezone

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


def test_runtime_works_without_llm_or_sensor_data(tmp_path, monkeypatch):
    monkeypatch.delenv("HDA_LLM_API_KEY", raising=False)
    repository = AgentRepository(tmp_path / "agent.db")
    result = HealthDeskRuntime(repository).run("分析当前状态")
    assert result.output.runtime == "local_deterministic"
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
