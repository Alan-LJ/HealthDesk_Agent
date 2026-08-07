from healthdesk_agent.desktop_pet import (
    PetAction,
    build_health_dashboard_view,
    calculate_bubble_placement,
    knowledge_response_mode_label,
    normalize_knowledge_response_mode,
)


def test_pet_action_maps_health_state_to_xiao_ling_animation():
    assert PetAction(animation="wave").frame_state() == "waving"
    assert PetAction(animation="breathe").frame_state() == "waiting"
    assert PetAction(animation="stretch").frame_state() == "jumping"
    assert PetAction(emotion="alert", priority=5).frame_state() == "review"
    assert PetAction(reason="api_offline").frame_state() == "failed"


def test_bubble_placement_remains_visible():
    x, y, side = calculate_bubble_placement(1700, 800, 192, 208, 260, 100, 1920, 1080)
    assert side in {"left", "above"}
    assert 12 <= x <= 1920 - 260 - 12
    assert 12 <= y <= 1080 - 100 - 12


def test_knowledge_response_mode_maps_ui_labels_and_safe_default():
    assert normalize_knowledge_response_mode("原始切块") == "raw_chunks"
    assert normalize_knowledge_response_mode("LLM 提炼") == "llm_refine"
    assert normalize_knowledge_response_mode("unknown") == "llm_refine"
    assert knowledge_response_mode_label("raw_chunks") == "原始切块"


def test_health_dashboard_shows_current_heart_rate_without_llm():
    view = build_health_dashboard_view(
        {
            "generated_at": "2026-08-06T04:57:54+00:00",
            "ppg_vital": {
                "observed_at": "2026-08-06T04:57:53+00:00",
                "quality": "medium",
                "age_seconds": 1.2,
                "stale": False,
                "payload": {
                    "heart_rate_bpm": 67,
                    "avg_hr_30s": 68.7,
                    "avg_hr_60s": 67.5,
                    "raw_ppg_available": False,
                },
            },
            "environment": None,
            "posture": {
                "payload": {"posture_state": "good", "score": 92},
            },
        }
    )
    assert view["heart_rate"] == "67"
    assert view["averages"] == "68.7 / 67.5"
    assert view["posture"] == "92"
    assert view["updated_at"] == "北京时间 12:57:53"


def test_health_dashboard_explains_raw_ppg_without_heart_rate():
    view = build_health_dashboard_view(
        {
            "ppg_vital": {
                "quality": "high",
                "age_seconds": 1,
                "stale": False,
                "payload": {
                    "heart_rate_bpm": None,
                    "raw_ppg_available": True,
                    "ppg_sample_rate_hz": 55,
                },
            }
        }
    )
    assert view["heart_rate"] == "—"
    assert "当前模式不输出心率" in view["heart_detail"]


def test_health_dashboard_keeps_recent_valid_posture_score_during_brief_dropout():
    view = build_health_dashboard_view(
        {
            "posture": {
                "payload": {
                    "posture_state": "no_pose",
                    "score": None,
                    "quality_hint": "请让双肩完整进入画面。",
                },
                "last_valid_score": 86,
                "last_valid_score_age_seconds": 4.2,
            }
        }
    )

    assert view["posture"] == "86"
    assert "最近有效评分" in view["posture_detail"]
    assert "4 秒前" in view["posture_detail"]
