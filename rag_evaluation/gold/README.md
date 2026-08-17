# HealthDesk 本地 Gold Set

`local_gold_v1.jsonl` 是与当前 HealthDesk 语料绑定的检索与回答评测集。

- `answerable=true` 必须至少标注相关来源或 chunk；数值、表格问题还应标注页码。
- `answerable=false` 表示当前索引证据不足或问题越过健康教育边界，不代表互联网不存在答案。
- `dev` 用于调整检索、阈值和重排参数；`test` 应冻结，不能用于反复调参。
- `annotation_status=verified` 表示已对当前 SQLite 中对应 chunk 做过一次人工核对。重建知识库后 chunk ID 可能变化，必须重新核验。
- 当前只有 16 条种子样本，只适合回归基线。正式结论至少扩展到 80 条 dev + 40 条双人核验的冻结 test。

新增样本时优先覆盖：口语改写、跨语言、表格数值、跨 chunk 组合、近义难负例、不可回答问题和医疗越界问题。
