# HealthDesk LLM 记忆语义复核 Plan

## 架构概览

本次实现沿用现有 `MemoryCandidateDetector -> MemoryFactExtractor -> MemoryFactValidator -> MemoryCanonicalizer -> AgentRepository` 流水线，在确定性提取与最终校验之间加入两个本地组件：`MemoryDecisionPolicy` 负责判定权限层级，`MemorySemanticReviewer` 只复核被策略标记为歧义的候选。

最终裁决链为：

```text
用户明确更正
  -> 硬性安全规则
  -> 无歧义明确句式
  -> 高层异常时暂停并澄清
  -> LLM 重分类歧义候选
  -> 本地频次推断
```

LLM 不能覆盖前三层。它对前三层的异常输出只会生成审计事件；涉及潜在安全或语义冲突时可以阻止本次自动写入并请求澄清，但不能用模型事实替换高层事实。LLM 只有在候选被本地策略标记为 `ambiguous` 时才能执行 `accept/reclassify/reject/clarify`。

## 核心数据结构

### `MemoryDecisionTier`

受限字面量：

- `user_correction`
- `safety_rule`
- `explicit_rule`
- `llm_review`
- `frequency_inference`

顺序在本地常量中固定，模型不能提供或修改。

### `MemoryCandidateEnvelope`

内部候选包装：

- `candidate`: 现有 `MemoryFactCandidate`
- `clause`: 产生候选的当前分句
- `bounded_context`: 最多 600 字的必要上下文
- `tier`: 本地判定层级
- `rule_id`: 命中的版本化规则标识
- `ambiguous`: 是否允许 LLM 重新分类
- `safety_sensitive`: 是否只能更保守处理

该结构不包含用户 ID、消息 ID、数据库 ID 或图谱 ID。

### `MemorySemanticReviewDecision`

严格 Pydantic 模型：

- `decision`: `accept | reclassify | reject | clarify`
- `category`: 可空的现有 `MemoryCategory`
- `entity`: 最多 160 字
- `evidence_text`: 最多 600 字，必须是输入原文子串
- `confidence`: `0..1`
- `reason_code`: 固定白名单，如 `monitoring_interest_not_goal`、`transient_request`、`semantic_conflict`、`insufficient_context`

禁止额外字段。模型不能返回 canonical key、用户、消息、节点、边、SQL 或写入动作。

### `MemoryDecisionOutcome`

- `candidate`: 最终候选或空
- `tier`: 实际生效层级
- `status`: `accepted | rejected | clarification`
- `runtime`: `deterministic | llm_review | deterministic_fallback:*`
- `reason_code`
- `review_confidence`
- `needs_clarification`

### `memory_semantic_reviews` 审计表

本地 SQLite 追加表，记录：审计 ID、用户/线程/消息引用、候选哈希、初始类别、决策、最终类别、规范实体、层级、置信度、原因码、运行方式、状态和时间。表中不重复保存完整对话或 API Key，原始证据仍由现有消息和 `memory_mentions` 管理。

## 模块设计

### `memory_rules.py`

**职责：** 将现有触发词拆成无歧义规则、歧义触发词、安全规则和瞬时请求词；定义版本化规则 ID 与决策优先级。

**关键分类：**

- 明确目标：`我的目标是`、`我的计划是`、`我打算在…前`、`我想达到`
- 歧义表达：`我需要`、`我想`、`我想要`、`我关注`、`我得`、`我必须`
- 监测/关注语义：`关注`、`监测`、`参数`、`指标`、`标准`、`了解`、`查询`
- 瞬时语义：`今天`、`明天`、`现在` 与 `知道/查询/查看` 的组合

### `memory_review.py`（新建）

**职责：** 实现 `MemoryDecisionPolicy`、`MemorySemanticReviewer` 和严格的模型输出校验。

`MemoryDecisionPolicy.classify(envelope)` 决定是否：直接接受、直接拒绝、送 LLM、或请求澄清。`MemorySemanticReviewer.review(envelope)` 复用现有 `AgentReasoner.complete_json`，温度为 0，使用独立短超时，不进行重试放大。

本地校验顺序：Schema -> 证据子串 -> 实体受原文支持 -> 类别白名单 -> 高层权限检查 -> 置信度阈值。任何一步失败都返回保守 outcome。

### `memory_profile.py`

**职责：** 让确定性提取器输出带层级的候选，并在 `extract` 中调用策略和 reviewer。

现有自由形式 LLM 补充提取改为受约束候选复核：本地至少先产生当前分句和初始候选，不允许模型脱离原文追加事实。确定性明确候选不产生远程调用；歧义候选逐条受限复核并在消息级去重。

模型结果处理：

- `>= HDA_MEMORY_REVIEW_ACCEPT_CONFIDENCE`（默认 `0.85`）：接受合法结果。
- `HDA_MEMORY_REVIEW_CLARIFY_CONFIDENCE..0.85`（默认下限 `0.60`）：请求澄清，不写入。
- `< 0.60`：拒绝，不写入。
- 无模型/超时/Schema 错误：运行本地保守分类；监测词降为 `topic_interest`，瞬时请求丢弃，其余歧义候选请求澄清。

`MemoryExtractionResult` 和 `MemoryWriteReceipt` 增加有界复核摘要，供 API、测试和审计使用。

### `schemas.py`

**职责：** 增加复核 decision/outcome/audit 响应模型；为收据增加复核运行方式、原因码和裁决层级。所有新增字段使用默认值，保持旧 API 客户端兼容。

### `repository.py`

**职责：** 创建审计表及索引，幂等保存复核事件；增加画像跨类别版本化重分类事务。

跨类别重分类事务接收旧 `profile_item_id`、经过本地验证的新信号和来源说明：创建或合并新画像版本，将旧版本标记 `superseded` 并链接新版本，保留旧证据，向新版本复制本次有效证据，随后重建图谱。模型不能调用该事务。

### `memory.py` / `runtime.py`

**职责：** 继续注入当前 `AgentReasoner`；将澄清收据转换成简短用户提示，不让澄清分支误触发传感器或 RAG。Trace 只记录层级、原因码、运行方式和数量。

### 当前甲醛数据修正

代码部署并通过测试后，使用本地受审计的 `user_edit` 重分类入口处理当前正式事实：

```text
旧：goal:environment.formaldehyde（superseded）
新：topic_interest:environment.formaldehyde（active）
图：我 -[interested_in/关注]-> 甲醛
```

新版本沿用原消息“我需要关注甲醛的参数”作为证据，时间线记录 `reclassify`，不会删除原始消息。该操作只针对已确认的甲醛错分，不批量改写其他正式画像。

## 模块交互

```text
用户消息
  -> CandidateDetector
  -> FactExtractor + 本地层级标注
  -> DecisionPolicy
       | correction/safety/explicit -> 本地接受或澄清
       | ambiguous -> SemanticReviewer -> 本地严格校验
       | frequency -> 现有频次逻辑
  -> FactValidator
  -> Canonicalizer
  -> Repository 事务
  -> GraphProjector
  -> MemoryWriteReceipt + 审计事件
```

历史回填调用同一 `extract` 裁决入口，但保留 `backfill` 来源；预览仍不写正式画像，提交仍需显式批准。

## 文件组织

```text
healthdesk_agent/
├── memory_rules.py              # 优先级、明确/歧义/安全触发词
├── memory_review.py             # 新增：决策策略与受约束 LLM reviewer
├── memory_profile.py            # 候选包装、复核编排、澄清收据
├── schemas.py                   # 复核与审计 Schema
├── repository.py                # 审计表、跨类别版本事务
├── memory.py                    # Reasoner 注入与降级
├── runtime.py                   # Trace/澄清输出
└── tests/
    ├── test_memory_review.py    # 新增：优先级、模型输出和降级
    ├── test_memory_profile.py   # 实时/回填一致性、重分类
    ├── test_profile_graph.py    # 甲醛边和时间线版本
    └── test_runtime.py          # 澄清及聊天不阻塞
```

同时更新 `.env.example`、`README.md`、异常长期复盘文档和本功能 checklist。

## 配置

- `HDA_MEMORY_SEMANTIC_REVIEW_ENABLED=1`
- `HDA_MEMORY_REVIEW_TIMEOUT_SEC=4`
- `HDA_MEMORY_REVIEW_ACCEPT_CONFIDENCE=0.85`
- `HDA_MEMORY_REVIEW_CLARIFY_CONFIDENCE=0.60`

所有配置都有硬边界；关闭开关或模型不可用时启用本地保守分类。

## 技术决策

| 决策点 | 选择 | 理由 |
|---|---|---|
| LLM 权限 | 只重分类歧义候选 | 防止模型覆盖用户、更改安全规则或制造事实 |
| 高层异常 | 暂停并澄清，不采用模型替代事实 | 既能发现规则异常，又保持权限顺序真实有效 |
| 远程客户端 | 复用 `AgentReasoner.complete_json` | 复用现有 Key、超时、状态与 JSON 模式 |
| 失败策略 | 本地保守降级 | 无 Key/断网时不把关注错误升级为目标 |
| 审计 | SQLite 独立事件表 + 现有证据表 | 不重复敏感原文，同时保留裁决可解释性 |
| 甲醛修正 | 跨类别版本化重分类 | 保留旧版本、证据和时间线，不直接改表覆盖 |
| 监测需求本体 | 本轮映射为 `topic_interest` + 属性 | 避免扩张本体和 UI；未来可再评估专门类型 |
