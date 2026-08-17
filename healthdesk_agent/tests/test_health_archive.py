import gzip
import json
import sqlite3
from datetime import date, datetime, timedelta, timezone

from healthdesk_agent.health_archive import HealthArchiveBuilder
from healthdesk_agent.repository import AgentRepository
from healthdesk_agent.schemas import AgentFinalOutput, FeatureEnvelope, PetActionOutput
from local_collector.storage.db import SQLiteStorage
from local_collector.storage.models import PolarVerityPpgFrame


def _ppg(at: datetime, bpm: int) -> FeatureEnvelope:
    return FeatureEnvelope(
        sensor_id="verity-test",
        sensor_kind="ppg_vital",
        observed_at=at,
        received_at=at,
        quality="high",
        confidence=0.95,
        payload={
            "source": "polar_verity_sense",
            "heart_rate_bpm": bpm,
            "rr_intervals_ms": [800, 810],
            "rr_count_60s": 2,
            "rmssd_ms": 10,
            "signal_quality": "high",
            "confidence": 0.95,
        },
    )


def _posture(at: datetime, score: int, distance: float) -> FeatureEnvelope:
    return FeatureEnvelope(
        sensor_id="camera-0",
        sensor_kind="posture",
        observed_at=at,
        received_at=at,
        quality="high",
        confidence=0.9,
        payload={
            "person_detected": True,
            "calibrated": True,
            "posture_state": "good" if score >= 80 else "bad",
            "score": score,
            "scoring_mode": "upper_body_v2",
            "hip_landmarks_required": False,
            "signal_quality": "high",
            "confidence": 0.9,
            "screen_distance_cm": distance,
            "screen_distance_calibrated": True,
            "screen_distance_quality": "high",
            "screen_distance_confidence": 0.9,
            "screen_distance_sample_count": 3,
            "screen_distance_too_close": distance < 50,
        },
    )


def test_archive_builds_daily_weekly_and_monthly_records(tmp_path):
    agent_db = tmp_path / "agent.db"
    collector_db = tmp_path / "collector.db"
    output = tmp_path / "health_records"
    repository = AgentRepository(agent_db)
    # 16:30 UTC belongs to the following day in Asia/Shanghai.
    start = datetime(2026, 8, 8, 16, 30, tzinfo=timezone.utc)
    repository.save_feature(_ppg(start, 70))
    repository.save_feature(_ppg(start + timedelta(seconds=5), 80))
    repository.save_feature(_posture(start, 70, 42))
    repository.save_feature(_posture(start + timedelta(seconds=5), 90, 60))
    repository.save_run(
        "分析当前办公健康状态",
        AgentFinalOutput(
            task_type="health_snapshot",
            risk_tags=["posture_bad", "screen_distance_too_close"],
            summary="坐姿和离屏距离需要关注。",
            recommendations=["调整坐姿"],
            pet_action=PetActionOutput(
                emotion="concerned",
                animation="stretch",
                message="坐直一点，也离屏幕远一点吧。",
                reason="posture_bad",
            ),
            confidence=0.9,
            tools_used=["get_posture_state"],
            trace_id="trace-archive-test",
        ),
        [{"node": "persist_trace", "status": "ok"}],
    )
    repository.close()
    connection = sqlite3.connect(agent_db)
    connection.execute(
        "UPDATE agent_runs SET created_at=? WHERE trace_id=?",
        ((start + timedelta(seconds=10)).isoformat(), "trace-archive-test"),
    )
    connection.commit()
    connection.close()

    collector = SQLiteStorage(collector_db)
    collector.insert_polar_verity_ppg_frame(
        PolarVerityPpgFrame(
            timestamp=start.isoformat(),
            pmd_timestamp_ns=2_000_000_000,
            sample_rate_hz=55,
            frame_type=0,
            compressed=True,
            channels=[[100, 200, 300], [101, 201, 301]],
            ambient=[10, 11],
            raw_payload_hex="0102",
        )
    )
    collector.close()

    result = HealthArchiveBuilder(
        agent_db=agent_db,
        collector_db=collector_db,
        output_root=output,
        user_id="tester",
    ).build()

    assert result["daily_records"] == 1
    assert result["weekly_summaries"] == 1
    assert result["monthly_summaries"] == 1
    daily = output / "users" / "tester" / "daily" / "2026" / "08" / "2026-08-09"
    summary = json.loads((daily / "summary.json").read_text(encoding="utf-8"))
    assert summary["ppg"]["heart_rate_bpm"]["mean"] == 75
    assert summary["ppg"]["raw_frame_count"] == 1
    assert summary["posture"]["score"]["mean"] == 80
    assert summary["posture"]["below_threshold_sample_count"] == 1
    assert summary["screen_distance"]["too_close_sample_count"] == 1
    assert summary["agent_activity"]["risk_tags"]["posture_bad"] == 1
    assert (daily / "summary.md").exists()
    assert (daily / "manifest.json").exists()

    with gzip.open(daily / "raw" / "features.jsonl.gz", "rt", encoding="utf-8") as stream:
        features = [json.loads(line) for line in stream]
    with gzip.open(daily / "raw" / "ppg_frames.jsonl.gz", "rt", encoding="utf-8") as stream:
        frames = [json.loads(line) for line in stream]
    assert len(features) == 4
    assert frames[0]["channels"] == [[100, 200, 300], [101, 201, 301]]
    assert frames[0]["timestamp_local"].startswith("2026-08-09T00:30:00")

    week = output / "users" / "tester" / "weekly" / "2026" / "2026-W32"
    month = output / "users" / "tester" / "monthly" / "2026" / "2026-08"
    assert json.loads((week / "summary.json").read_text(encoding="utf-8"))["period"][
        "days_with_data"
    ] == 1
    assert json.loads((month / "summary.json").read_text(encoding="utf-8"))["ppg"][
        "raw_frame_count"
    ] == 1


def test_archive_is_idempotent_and_skips_empty_days(tmp_path):
    agent_db = tmp_path / "agent.db"
    repository = AgentRepository(agent_db)
    at = datetime(2026, 8, 9, 2, tzinfo=timezone.utc)
    repository.save_feature(_ppg(at, 72))
    repository.close()
    builder = HealthArchiveBuilder(
        agent_db=agent_db,
        collector_db=tmp_path / "missing.db",
        output_root=tmp_path / "records",
    )

    first = builder.build(start_date=date(2026, 8, 9), end_date=date(2026, 8, 10))
    second = builder.build(start_date=date(2026, 8, 9), end_date=date(2026, 8, 10))

    assert first["daily_records"] == second["daily_records"] == 1
    index = json.loads(
        (tmp_path / "records" / "users" / "local-user" / "index.json").read_text(
            encoding="utf-8"
        )
    )
    assert [item["key"] for item in index["daily"]] == ["2026-08-09"]
    assert not (tmp_path / "records" / "users" / "local-user" / "daily" / "2026" / "08" / "2026-08-10").exists()
