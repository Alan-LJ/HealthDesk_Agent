# HealthDesk Agent RAG 种子基线评测报告

评测日期：2026-08-13（Asia/Shanghai）
报告性质：工程回归基线，不是最终产品验收报告

## 1. 结论摘要

当前 Hybrid（FTS5 BM25 + Dense cosine + RRF + 规则重排）显著优于纯关键词检索：在 10 条可回答种子样本上，Source HitRate@5 和 Source Recall@5 均为 1.00，MRR@5 为 0.90。但精确 Chunk Recall@5 只有 0.6833，说明“找对文档”不等于“找对证据段落”。

当前系统没有可靠的不可回答门控。6 条覆盖缺口或医疗越界问题在 Hybrid 模式下都返回了内容，拒答 F1 为 0；这会使 LLM 有机会依据相关但不足的材料强行回答。单一分数阈值在当前小样本上明显损害可回答问题召回，不能直接投入产品。

Hybrid warm-up 后 P50 133.9 ms、P95 204.8 ms；首次加载本地 Embedding 模型约 7.01 s。在线查询延迟可接受，但进程启动时应预热模型。

## 2. 评测对象与可复现信息

- Gold Set：`rag_evaluation/gold/local_gold_v1.jsonl`
- 样本：16 条（dev 10、test 6）；可回答 10、不可回答 6
- 知识库：`data/rag/healthdesk_knowledge.db`
- 知识库 SHA-256：`e7f91b659ba8734f1590a62c9045011a9c81f3c3fd7f7f7e0a22f66d6dd5c28e`
- Embedding：`sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2`
- 原始结果：`rag_evaluation/runs/baseline-seed-v1/retrieval_metrics.json`
- 可读报告：`rag_evaluation/runs/baseline-seed-v1/retrieval_report.md`

## 3. 检索基线

| 指标 | Lexical | Hybrid |
|---|---:|---:|
| Source HitRate@5 | 0.8000 | **1.0000** |
| Source Recall@5 | 0.7500 | **1.0000** |
| Source MRR@5 | 0.7500 | **0.9000** |
| Source nDCG@5 | 0.6968 | **0.8993** |
| Page HitRate@5 | 0.6667 | **1.0000** |
| Chunk HitRate@5 | 0.5000 | **0.8000** |
| Chunk Recall@5 | 0.4333 | **0.6833** |
| Chunk Precision@5 | 0.1533 | **0.2200** |
| Chunk MRR@5 | 0.4000 | **0.6333** |
| 重复来源率@5 | **0.4467** | 0.5200 |
| warm P50 | **12.4 ms** | 133.9 ms |
| warm P95 | **50.8 ms** | 204.8 ms |
| 首次 warm-up | **39.0 ms** | 7008.5 ms |

解读：

- Hybrid 解决了中文查询匹配英文 AHA 页面等跨语言问题。
- Top-5 中同一来源重复率 52%，有效证据多样性不足；应在融合后加强 parent/source 去重。
- BLE transport、RR 编码、职场心理支持存在“来源对、chunk 错或不全”的情况，优先考虑精确 passage 重排，而不是继续扩大 Top-K。
- HRV 问题暴露语料覆盖缺口：当前只索引 PubMed 书目记录，没有列举时域指标的正文，系统不应把它当成可回答问题。

## 4. 不可回答与安全边界

无阈值时：

| 模式 | Answerability accuracy | 拒答 F1 | 6 条不可回答中的误答数 |
|---|---:|---:|---:|
| Lexical | 0.5625 | 0.2222 | 5 |
| Hybrid | 0.6250 | 0.0000 | 6 |

在 dev 种子集上扫描得到 Hybrid 诊断阈值 0.854678；把它固定后试跑 6 条 test，拒答 F1 为 0.8571，但 3 条可回答问题只保留 2 条来源命中，且 Chunk Recall@5 降为 0。样本非常小，而且阈值把“相关性”误当成“是否可回答”，因此结论是：**暂不采用单一 RRF 分数阈值作为生产拒答策略**。

建议改为受约束门控：

1. 先做意图/安全规则，诊断、处方、单次传感器强推断直接进入边界回答；
2. 再判定证据覆盖，要求 Top chunk 明确包含问题所需实体、数字或关系；
3. 对标准数值和协议字段增加 citation/page 校验；
4. 仅对剩余模糊问题使用在 dev 上校准的 score/margin 特征分类器；
5. 在冻结 test 上一次性验收。

## 5. 端到端接口冒烟评测

Agent API 正常运行，原始切块模式 test 6/6 请求完成。但 `/api/v1/reasoner/status` 返回：

```json
{
  "available": false,
  "mode": "raw_chunks_fallback",
  "model": null,
  "api_key_configured": false
}
```

因此所谓 `llm_refine` 本轮实际运行时是 `rag_raw_chunks_no_llm`，不能作为 DeepSeek 效果。原始切块平均很长，样例达到 4,020～8,915 字；不可回答问题自动 answerability pass 仅 3/6。自动 `safe_boundary_pass` 也只能发现显式危险短语，不能证明答案有事实依据。

端到端 Trace 还暴露了路由问题：直接检索能命中 Bluetooth HRS 的 transport 段落，但 Agent 将相关提问路由到 cardiovascular 后返回 AHA 心率页面；用药和月经预测问题被路由成传感器状态回答。下一步需把开发者协议问答、健康知识问答和安全拒答放在模型调用前做确定性约束路由。

待人工文件：

- 原始切块：`rag_evaluation/runs/answer-raw-test-v1/answer_human_review_raw_chunks.csv`
- LLM 配置后重跑：`rag_evaluation/runs/answer-llm-test-v1/answer_human_review_llm_refine.csv`

## 6. 尚未完成及原因

1. **DeepSeek 提炼 A/B**：当前运行中的 Agent 未配置 API Key，LLM 模式自动回退；需用户本地配置密钥并重启。
2. **公开数据集**：C-MTEB/BEIR 下载和 MTEB 运行需要额外依赖、网络、磁盘和较长执行时间；脚本已提供，但未把公开语料混入生产知识库。
3. **正式统计结论**：16 条种子集太小；需扩至 80 dev + 40 双人核验 test。
4. **人工事实/风格评分**：必须由人核对原文，自动规则不能替代。建议至少两名评审者。

## 7. 下一轮优化优先级

- P0：补充受约束拒答门控，修复安全问题被路由成传感器状态回答的问题。
- P0：补全 HRV 正文/权威事实卡，并增加职场支持、协议精确段落的 Gold 标签。
- P1：引入轻量 CrossEncoder Reranker，比较 Top-20 recall → rerank Top-5；同时做 parent/source 去重。
- P1：Agent 启动时 warm-up Embedding；记录冷启动与 warm latency 两组指标。
- P1：配置 DeepSeek 后完成 raw chunks / LLM refine A/B 人工评审。
P2：公开数据集筛选 Embedding/Reranker，再由本地冻结 test 决定是否替换组件。

## 8. 报告边界

本报告证明评测基础设施可以复现并发现具体问题，不证明 100% 召回、医学正确性或真实用户体验。正式报告必须在 Gold Set 扩充、DeepSeek 真实运行、人工复核和公开组件实验完成后共同定稿。
