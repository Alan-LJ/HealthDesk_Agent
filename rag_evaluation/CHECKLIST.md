# 与用户共同完成正式评测的检查清单

## A. 用户执行

- [ ] 修复项目 `.venv`，安装 `requirements-rag-eval.txt`。
- [ ] 审阅 `local_gold_v1.jsonl` 的参考答案、chunk、页码和 answerable 标签。
- [ ] 将本地 Gold Set 扩展为至少 80 条 dev + 40 条冻结 test。
- [ ] 配置 `HDA_LLM_BASE_URL`、`HDA_LLM_API_KEY`、`HDA_LLM_MODEL` 并重启 Agent。
- [ ] 确认 `/api/v1/reasoner/status` 中 `available=true`。
- [ ] 重跑 `answer-llm-v1`，确认结果 runtime 不是 `rag_raw_chunks_no_llm`。
- [ ] 两名评审者独立填写 raw/LLM JSONL 的六项人工分数。
- [ ] 选择是否下载并运行 C-MTEB/BEIR 公开组件基准。

## B. Codex 下一轮执行

- [ ] 校验新增 Gold 标签和重复/泄漏问题。
- [ ] 汇总两位评审结果、分歧和失败案例。
- [ ] 比较 raw chunks 与 DeepSeek refine 的质量、延迟和成本。
- [ ] 比较 Lexical、Hybrid、Hybrid + Reranker 候选配置。
- [ ] 在 dev 选定参数后，对冻结 test 只运行一次。
- [ ] 更新 `docs/RAG_EVALUATION_BASELINE_2026-08-13.md` 为正式评测报告。

## C. 不得混淆的结论

- 公开数据集分数只说明通用组件能力，不是 HealthDesk 的场景效果。
- 来源命中不能代替 chunk 召回；自动安全正则不能代替人工事实核验。
- `llm_refine` 请求成功不代表 LLM 实际启用，必须检查 reasoner status 与 runtime。
- 16 条种子集结果只能作为回归基线，不作为正式准确率声明。
