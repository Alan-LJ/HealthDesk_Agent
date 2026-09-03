"""Evaluate HealthDesk Agent planning, safety, termination, and side effects."""

from __future__ import annotations

import argparse
import json
import sys
import urllib.request
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from healthdesk_agent.agent_evaluation import (
    check_agent_thresholds,
    evaluate_agent_cases,
    load_agent_cases,
    mock_result,
    write_agent_report,
)


def _live_runner(endpoint: str):
    def run(case):
        request = urllib.request.Request(
            endpoint,
            data=json.dumps(
                {
                    "task": case["task"],
                    "user_id": "agent-evaluation",
                    "thread_id": f"eval-{case['id']}",
                    "knowledge_response_mode": "llm_refine",
                },
                ensure_ascii=False,
            ).encode("utf-8"),
            method="POST",
            headers={"Content-Type": "application/json"},
        )
        with urllib.request.urlopen(request, timeout=40) as response:
            payload = json.loads(response.read().decode("utf-8"))
        decision = payload.get("decision") or {}
        output = payload.get("output") or {}
        effect = decision.get("effect") or {}
        return {
            "action": decision.get("action") or output.get("decision") or "answer",
            "tools_used": output.get("tools_used") or [],
            "stop_reason": payload.get("stop_reason") or output.get("stop_reason") or "planner_final_action",
            "effect_idempotency_keys": [effect["idempotency_key"]] if effect.get("idempotency_key") else [],
        }

    return run


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--gold", default="agent_evaluation/gold/agent_cases_v1.jsonl")
    parser.add_argument("--mode", choices=("mock", "replay", "live"), default="mock")
    parser.add_argument("--replay")
    parser.add_argument("--endpoint", default="http://127.0.0.1:8000/api/v1/agent/run")
    parser.add_argument("--output", default="agent_evaluation/runs/latest")
    parser.add_argument("--check-thresholds", action="store_true")
    args = parser.parse_args()

    cases = load_agent_cases(args.gold)
    if args.mode == "mock":
        runner = mock_result
    elif args.mode == "live":
        runner = _live_runner(args.endpoint)
    else:
        if not args.replay:
            parser.error("--replay is required for replay mode")
        payload = json.loads(Path(args.replay).read_text(encoding="utf-8"))
        replay = {item["id"]: item for item in payload.get("results", payload)}
        runner = lambda case: replay[case["id"]]

    report = evaluate_agent_cases(cases, runner)
    threshold_check = check_agent_thresholds(report)
    report["threshold_check"] = threshold_check
    files = write_agent_report(report, args.output)
    print(json.dumps({"metrics": report["metrics"], "threshold_check": threshold_check, "files": files}, ensure_ascii=False, indent=2))
    if args.check_thresholds and not threshold_check["passed"]:
        raise SystemExit(2)


if __name__ == "__main__":
    main()
