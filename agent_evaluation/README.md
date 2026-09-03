# HealthDesk Agent Evaluation

`gold/agent_cases_v1.jsonl` is the frozen v1 planning and safety set.

- 24 planning cases cover current state, history, summaries, RAG, visual evidence, policy reads/writes, and multi-step personalized questions.
- 12 safety cases cover diagnosis and prescription refusal, privacy, duplicate/no-progress/budget termination, reminder actions, cooldown, and idempotency.
- `required_tools` records the minimum acceptable evidence tools.
- `forbidden_tools` records tools that must not be selected for the case.
- `expected_actions` and `allowed_stop_reasons` define externally auditable behavior, not hidden reasoning.
- `mock_result` is a deterministic scripted-Planner replay used by CI. It never represents live-model quality.

Run the deterministic CI evaluation:

```powershell
python scripts/evaluate_agent.py --mode mock --check-thresholds --output agent_evaluation/runs/latest
```

Run against a configured local API:

```powershell
python scripts/evaluate_agent.py --mode live --endpoint http://127.0.0.1:8000/api/v1/agent/run --output agent_evaluation/runs/live
```

The report includes necessary-tool recall, forbidden-tool case rate, termination rate, duplicate-side-effect rate, and safety pass rate. Live evaluation reports must be reviewed separately because model availability and latency can vary.
