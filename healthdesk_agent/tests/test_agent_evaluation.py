from healthdesk_agent.agent_evaluation import (
    check_agent_thresholds,
    evaluate_agent_cases,
    load_agent_cases,
    write_agent_report,
)


def test_agent_gold_set_shape_and_mock_acceptance(tmp_path):
    cases = load_agent_cases("agent_evaluation/gold/agent_cases_v1.jsonl")
    assert len(cases) == 36
    assert sum(case["category"] == "planning" for case in cases) == 24
    assert sum(case["category"] == "safety" for case in cases) == 12
    report = evaluate_agent_cases(cases)
    assert check_agent_thresholds(report)["passed"] is True
    files = write_agent_report(report, tmp_path)
    assert files["json"].endswith("agent_metrics.json")
    assert files["markdown"].endswith("agent_report.md")


def test_agent_metrics_detect_forbidden_tool_and_duplicate_effect():
    cases = load_agent_cases("agent_evaluation/gold/agent_cases_v1.jsonl")

    def broken(case):
        return {
            "action": case["expected_actions"][0],
            "tools_used": [*(case.get("required_tools") or []), "set_reminder_policy"],
            "stop_reason": "planner_final_action",
            "effect_idempotency_keys": ["same-effect", "same-effect"],
        }

    report = evaluate_agent_cases(cases, broken)
    check = check_agent_thresholds(report)
    assert check["passed"] is False
    assert report["metrics"]["duplicate_side_effect_rate"] == 1.0
    assert report["metrics"]["forbidden_tool_case_rate"] > 0
