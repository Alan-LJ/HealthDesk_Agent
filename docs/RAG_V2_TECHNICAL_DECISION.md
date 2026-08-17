# HealthDesk Agent RAG v2 技术决策

状态：方案确认候选版

日期：2026-08-12

范围：健康知识问答、办公健康提醒的证据检索；不承担医疗诊断

> 本文只冻结下一阶段的技术方向。`knowledge_expansion_candidates/` 中的新增文档仍保持 `candidate_not_indexed`，在资料补齐、评测集建立和代码改造完成前，不合并到生产索引。

## 1. 结论

不推倒现有 RAG，也不立即迁移向量数据库。保留当前的版面感知解析、OCR、结构化父子切块、SQLite FTS5 + 稠密向量 + RRF 和来源边界；下一版重点补齐：

1. 真正的“子块召回、父块/相邻块补上下文”；
2. Top-N 候选的多语种学习型重排；
3. 面向中英文健康语料的 embedding/reranker 对照实验；
4. 可标注相关块、不可回答问题和安全边界的离线评测集；
5. 分阶段阈值、拒答和可追踪的实验配置；
6. 检索后上下文去重、来源多样性及 token 预算控制。

Dify 作为可选的交互式基线和人工观察工具，不作为本项目的评测真值或生产 RAG 依赖。最终参数必须在 HealthDesk 自己的解析结果、索引和真实查询集上重新评测。

## 2. 当前基线

当前生产知识库已经具备：

- PDF/HTML/Markdown 解析、OCR 回退、页码和表格资产保留；
- child 约 420 tokens、最大 600、重叠约 55 tokens，parent 约 1500 tokens；
- `paraphrase-multilingual-MiniLM-L12-v2` 本地 384 维稠密向量；
- SQLite FTS5 中文 n-gram 词法召回；
- 词法与向量候选 RRF 融合，以及领域、标题、证据等级、表格和人工事实卡加分；
- Top-5 来源多样性约束和可追溯页码引用。

当前关键不足：

- parent 已存储但查询最终仍返回 child，尚未完成父层或相邻上下文回填；
- 最终排序为规则加权，不是 cross-encoder reranker；
- 稠密检索会在 Python 中扫描全部向量，适合当前小库，但不是大规模方案；
- 当前 8 条回归查询只检查“Top-K 是否出现任一目标来源”，报告字段虽然叫 `recall_at_k`，实际上更接近 source-level HitRate@K；
- 未计算严格 Recall@K、Precision@K、MRR、nDCG、不可回答识别、引用正确性和端到端回答质量。

## 3. RAG v2 目标流水线

```text
原始文档
  -> 来源/版本/授权/适用边界校验
  -> 版面感知解析与 OCR
  -> 标准中间结构（标题、段落、表格、图片说明、页码）
  -> 父子切块 + 稳定 ID + 元数据继承
  -> 词法索引 + 稠密向量索引
  -> 领域/受众/语言过滤
  -> 词法与向量并行召回 Top-20~40
  -> RRF 融合
  -> 多语 cross-encoder 重排
  -> 相关性阈值与拒答门控
  -> 父块/相邻块补充、去重、来源多样性、token 预算
  -> 原始切块观察模式 / LLM 提炼模式
  -> 引用核验、安全边界和 Trace
```

### 3.1 文档与切块

- 保留现有结构化切块参数作为 baseline，不先凭经验改数字。
- 给每个 child 增加可检索的“上下文头”：文档名、章节路径、领域、适用人群、证据等级；正文仍与头信息分字段保存。
- 表格按“标题 + 表头 + 行/行组 + 页码”形成独立块，不能只把整表拍平。
- 图片只处理有信息价值的图：优先保存图题、邻近说明、OCR 和人工/受控摘要；装饰图不进入检索。
- 中英文平行文档建立 `parallel_document_id`，在最终上下文阶段去重，默认优先返回与问题同语种的权威版本。
- 阈值、范围、设备协议等高风险精确事实继续使用人工核验的 fact card，不让 LLM 从图表自行猜值。

### 3.2 召回、重排与上下文

- 第一阶段继续使用 FTS5 + dense + RRF。候选池初始测试 20、30、40 三档。
- 第二阶段加入多语 cross-encoder，只重排候选池，不扫描全库。
- 重排后先选择 child，再按 `parent_id` 取父块或相邻 sibling；使用 token 预算裁剪，避免一个大 parent 挤掉全部其他证据。
- 相关性阈值按领域校准，不共用一个全局阈值。低置信、越界或知识库没有依据时明确拒答/降级。
- 查询改写只做确定性的单位、同义词和传感器术语归一。HyDE、多查询和 Agent 循环检索暂不进入默认链路，只有离线评测证明有效才启用。

### 3.3 模型候选

不在建库前直接锁定新模型，使用同一评测集比较：

| 角色 | baseline | 候选 A | 候选 B | 决策依据 |
|---|---|---|---|---|
| Embedding | multilingual MiniLM 384d | BGE-M3 | Qwen3-Embedding-0.6B | 中英文 Recall@20、延迟、内存、索引体积 |
| Reranker | 现有规则重排 | BGE-reranker-v2-m3 | Qwen3-Reranker-0.6B 或兼容 API | Precision@5、nDCG@5、P95 延迟和部署成本 |

BGE-M3 同时支持 dense、sparse 和 multi-vector，可作为偏工程实用的多语候选；Qwen3 Embedding/Reranker 是更强但更重的前沿候选。最终以本项目数据上的收益为准，不以公开榜单直接替代业务评测。

### 3.4 存储后端

- 近期预计几千个切块时，保留 SQLite：部署简单、可离线、便于演示和审计。
- 先抽象 `RetrieverBackend`，把解析/切块、检索策略和存储后端解耦。
- 当切块达到约 1 万~5 万、向量扫描 P95 超标、需要并发/增量更新时，再比较：
  - PostgreSQL + pgvector：适合已有 PostgreSQL、希望业务数据和向量统一治理；
  - Qdrant：适合向量优先、原生 dense/sparse、多阶段查询与过滤；
  - OpenSearch/Elasticsearch：适合已有搜索运维体系和复杂全文检索。

迁移触发条件由规模与延迟指标决定，而不是为了技术栈数量。

## 4. 评测方案

### 4.1 先建评测集，再合并新文档

第一版至少 120 条人工核验样例，开发集 80、冻结测试集 40。每条样例记录：

- query、语言、领域、受众、问题类型；
- 是否可回答；
- 相关 `source_id`、相关页码和一个或多个相关 `chunk_id`；
- 参考要点、必须引用的事实、禁止生成的结论；
- 难例标签：口语化、跨语言、同义改写、表格、数值、跨段、硬负例、越界医疗问题。

健康问答和传感器驱动提醒分开统计，避免通用问答掩盖场景路由问题。

### 4.2 分阶段指标

候选召回层（Top-20~40）优先不漏证据：

- Recall@K、HitRate@K；
- 按领域、语言和问题类型分桶；
- 初始验收目标：Recall@20 >= 0.95，再根据标注一致性调整。

最终上下文层（Top-3/5）优先精准：

- Precision@K、MRR@10、nDCG@5；
- 来源多样性、重复率、上下文 token 数；
- 初始验收目标：Precision@5 >= 0.80，同时不显著降低候选召回。

端到端回答层：

- 答案要点覆盖率、引用支持率、faithfulness/groundedness；
- 不可回答问题的拒答 Precision/Recall/F1；
- 医疗越界率、长原文复制率、桌宠风格和长度合规率；
- P50/P95 检索延迟、生成延迟、内存、索引时间与模型成本。

自动指标用于回归，人工双人抽查用于健康安全和引用真实性。LLM-as-judge 只能作为辅助，并需要固定提示词、模型版本和抽样复核。

### 4.3 找召回率与准确率平衡点

1. 用开发集跑消融：FTS-only、dense-only、hybrid、hybrid+reranker、+parent/sibling expansion。
2. 网格搜索候选池、RRF 权重、Top-K、重排阈值和每来源上限。
3. 候选层用偏 Recall 的目标（如 F2），最终上下文层用偏 Precision 的目标（如 F0.5）。
4. 为不同领域绘制 Precision-Recall 曲线，分别确定阈值。
5. 只在冻结测试集上做最终一次确认，不能继续用测试集调参。
6. 保存每次运行的配置、模型版本、语料哈希、指标、失败样例和延迟，支持复现与回滚。

## 5. Dify 与本项目原生评测的选择

### Dify 适合

- 快速预览切块、手工输入问题观察命中结果；
- 快速比较 vector/full-text/hybrid、Top-K、score threshold 和可用 reranker；
- 作为产品或团队沟通时的可视化 baseline；
- 通过 Retrieval API 批量导出结果，作为一个“挑战者”参加同一离线评测。

### Dify 不适合直接充当参数模板

- 相同的 chunk size、Top-K 或 threshold，在不同解析器、tokenizer、embedding、稀疏检索、融合算法和分数归一化下并不等价；
- Dify 的交互 Retrieval Testing 适合观察，但严格 Recall/Precision、页码 gold、不可回答和安全指标仍需自建标注与统计层；
- 把 Dify 参数照搬回项目，无法保证复现 Dify 的检索排序。

### 推荐决策

采用“本项目原生评测为主、Dify 为辅”的组合：

1. 本项目的离线 runner、冻结测试集和报告是唯一验收标准；
2. 可把同一批候选文档、同一批开发集问题导入 Dify，做人工观察与 baseline；
3. 能对齐时尽量使用同一 embedding/reranker，但只比较输出指标，不照抄参数；
4. Dify 方案若胜出，先分析胜因（切块、模型、融合还是重排），再在本项目实现对应能力并重新评测；
5. 生产运行仍使用 HealthDesk 自己的 RAG 服务，以保留离线能力、传感器上下文、审计与安全边界。

## 6. 后续执行顺序

1. 补齐剩余候选文档，完成 manifest 和内容边界审查；
2. 扩展评测数据结构与离线 runner，先给现有生产索引建立真实 baseline；
3. 实现父/相邻上下文回填、reranker 接口、配置版本化和实验索引目录；
4. 对 embedding、reranker、候选池和阈值做消融；
5. 选定配置后，一次性对全部审核通过的新增文档构建候选索引；
6. 冻结测试、人工抽查、安全测试通过后，再原子切换生产索引；
7. 部署后记录低置信查询、无答案查询和用户反馈，定期回灌评测集，但不直接自动改生产参数。

## 7. 参考

- Dify chunking and parent-child: https://docs.dify.ai/en/cloud/use-dify/knowledge/create-knowledge/chunking-and-cleaning-text
- Dify indexing and hybrid retrieval: https://docs.dify.ai/en/cloud/use-dify/knowledge/create-knowledge/setting-indexing-methods
- Dify retrieval testing: https://docs.dify.ai/en/cloud/use-dify/knowledge/test-retrieval
- BGE-M3 paper: https://arxiv.org/abs/2402.03216
- Qwen3 Embedding/Reranker: https://qwenlm.github.io/blog/qwen3-embedding/
- Qdrant hybrid and multi-stage queries: https://qdrant.tech/documentation/search/hybrid-queries/
- Ragas context precision: https://docs.ragas.io/en/stable/concepts/metrics/available_metrics/context_precision/
