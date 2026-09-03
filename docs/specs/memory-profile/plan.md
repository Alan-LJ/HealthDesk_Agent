# HealthDesk 记忆提取与用户画像 Plan

## 架构概览

采用“事件账本 + 画像投影 + 兼容记忆投影”的增量架构。现有 `memory_items` 和 `memory_embeddings` 继续作为 Agent 的长期记忆检索入口；新增不可重复计数的提及事件账本和可版本化的用户画像，用于同义词归一、频次统计、冲突处理和审计。

```text
用户消息
   │
   ▼
MemoryCandidateDetector
明确指令作用域、中文触发词、问题/否定/更正候选
   │
   ▼
MemoryFactExtractor
确定性原子提取 ──复杂或歧义──> 受 Schema 约束的 LLM 提取
   │                              │失败/超时
   └───────────────<──────────────┘
   ▼
MemoryFactValidator + Canonicalizer
主体、证据、敏感类别、同义词、规范键、删除墓碑校验
   │
   ▼ 单事务
memory_mentions ──> profile_items/version ──> memory_items/embedding
   │         └────> memory_relations ───────────────┐
   │                       │                        │
   └──审计证据─────────────┴────────────────────────┘
                           ▼
                    MemoryWriteReceipt
                    实际写入后确认
```

读取路径如下：

```text
用户问题 -> 查询别名扩展 -> memory_items + active profile
         -> memory_relations 关系加权 -> 意图/Planner/离线回答
```

历史回填使用同一套提取、校验和写入组件，但分为 `preview` 与 `commit` 两阶段。预览结果持久化并绑定扫描截止位置，提交时只写入用户选中的原始候选。

## 核心数据结构

### MemoryFactCandidate

定义在 `schemas.py`，用于确定性提取器和模型提取器的统一输出：

- `category`: `preference | aversion | habit | goal | device | identity | health_constraint | health_history | stable_fact | topic_interest | procedure`
- `entity`: 原文中的事物或概念，例如“羽毛球”
- `value`: 有界 JSON 值，不接受任意嵌套数据
- `polarity`: `positive | negative`
- `signal_kind`: `explicit_instruction | explicit_statement | habit_statement | mention | question | correction | deletion`
- `temporal_scope`: `stable | current | historical | future`
- `sensitivity`: `normal | health_sensitive`
- `confidence`: `0..1`
- `evidence_text`: 必须能够在当前用户消息中定位的原文片段
- `scope_explicit`: 是否处于明确“记住”指令作用域内

模型不得直接决定 `canonical_key`、权重或数据库状态，这些字段由确定性组件生成。

### NormalizedMemorySignal

由校验器和规范化器产生：

- 包含 `MemoryFactCandidate` 的有效字段
- `canonical_entity`: 别名归一后的对象，例如 `sport.badminton`
- `canonical_key`: `category + canonical_entity + value identity` 的稳定键
- `weight`: 根据 `signal_kind` 计算
- `extractor`: `deterministic | llm | backfill`
- `ruleset_version`: 初始为 `zh-CN-v1`
- `source_user_id`、`source_thread_id`、`source_message_id`、`observed_at`
- `relations`: 从同一原子事实原文中确认的结构化关系；包含关系类型、目标规范对象、证据和置信度

### MemoryWriteReceipt

- `status`: `stored | partial | skipped | failed`
- `stored_facts`: 实际成功写入的事实、记忆 ID 和画像 ID
- `skipped_facts`: 被拒绝或去重的事实及原因
- `extraction_runtime`: 使用的提取路径和模型错误
- `message`: 供桌宠展示的确定性确认文案

### ProfileItem

- `profile_item_id`、`user_id`、`canonical_key`
- `category`、`canonical_entity`、`value`、`polarity`
- `status`: `active | contested | superseded | deleted`
- `inference_level`: `explicit | inferred`
- `score`、`confidence`
- `explicit_count`、`mention_count`、`question_count`
- `positive_count`、`negative_count`、`distinct_day_count`
- `first_seen_at`、`last_seen_at`、`updated_at`
- `superseded_by_profile_id`

同一规范键可以存在历史版本，但任意时刻最多有一个 `active` 或 `contested` 当前版本。

## 持久化设计

### memory_mentions

保存每条来源消息产生的规范信号。`mention_id` 根据用户、消息、规范键、极性和信号类型确定性生成，数据库同时建立唯一约束，保证重试和回填不会重复计数。

字段包括规范键、分类、对象、值、极性、信号类型、权重、置信度、敏感等级、证据文本、来源线程/消息、提取方式、规则版本和观察时间。

### profile_items

保存画像当前版本和历史版本。相同方向的重复信号更新当前版本的计数和分数；明确更正创建新版本并把旧版本标记为 `superseded`；证据冲突但不足以确定新结论时标记为 `contested`。

### memory_relations

保存来源规范键、目标规范对象、关系类型、原文证据、来源消息和置信度。初始关系 `injury_cause_activity` 表示用户明确自述的受伤原因活动；这是对用户陈述的结构化记录，不是系统自行推断的医学病因。关系按用户、来源事实、目标对象、类型和来源消息幂等去重；删除来源画像时同步清理。

### memory_deletions

保存用户、规范键哈希和删除时间，不保留已删除敏感原文。删除操作清除对应 `memory_items`、嵌入、画像和提及证据；历史回填跳过删除时间之前的来源。用户删除后重新明确要求记住的新消息可以建立新版本。

### memory_backfill_runs / memory_backfill_candidates

`memory_backfill_runs` 保存用户、可选线程、扫描截止行、规则版本、状态和时间。`memory_backfill_candidates` 保存本次预览的结构化候选及来源，不改变正式计数。提交时按候选 ID 写入，并记录提交状态。

### 兼容策略

- 所有新表通过 `CREATE TABLE IF NOT EXISTS` 原地创建，不修改现有列含义。
- `memory_items` 继续保持每个用户和规范键一条当前检索投影。
- 旧的整句哈希记忆不自动删除；当新规范事实成功写入时，检索层对同源、同义旧项去重。
- 删除画像时同步删除当前 `memory_items` 投影，避免已删除内容继续召回。

## 模块设计

### memory_rules.py

**职责：** 保存已批准的中文触发词、否定/更正词、第一人称判定、作用域边界、别名字典、权重、阈值和规则版本。

明确指令权重 `3.0`，明确偏好 `2.0`，持续习惯 `1.5`，普通提及 `1.0`，单纯询问 `0.25`。同一消息的同一规范键只产生一个计数事件。

高频兴趣激活条件为三个独立消息，或至少两个消息分布在两个日期；其置信度上限为 `0.65`。明确偏好一次即可激活。健康画像仅允许 `explicit_instruction` 或第一人称 `explicit_statement`，不接受问题和推测。

### memory_profile.py

包含以下组件：

```python
MemoryCandidateDetector.detect(text) -> CandidateContext
MemoryFactExtractor.extract(text, context, deadline_at=None) -> MemoryExtractionResult
MemoryFactValidator.validate(candidate, text) -> ValidationResult
MemoryCanonicalizer.normalize(candidate, active_profile) -> NormalizedMemorySignal
MemoryProfileService.process_message(...) -> MemoryWriteReceipt
MemoryProfileService.search_profile(user_id, query, limit=...) -> list[ProfileItem]
MemoryBackfillService.preview(...) -> BackfillPreview
MemoryBackfillService.commit(run_id, candidate_ids) -> BackfillCommitResult
```

`MemoryCandidateDetector` 传播显式记忆作用域，不以句号强制终止，并识别取消、更正和第三人称边界。确定性提取器优先处理已批准触发词及常见并列结构。

`MemoryFactExtractor` 只在存在复杂候选或歧义时调用 `OpenAICompatibleReasoner.complete_json`，每条消息最多调用一次。专用截止时间初始为 6 秒，可通过 `HDA_MEMORY_EXTRACTION_TIMEOUT_SEC` 调整。模型不可用、超时或 Schema 失败时返回确定性结果，不阻塞普通聊天。

`MemoryFactValidator` 要求第一人称主体、原文证据可定位和分类合法；对健康信息执行更严格的明确陈述检查；拒绝第三人称、假设、引用和模型补充事实。

`MemoryCanonicalizer` 使用版本化别名表归一事物。精确别名优先；“打球”等歧义词只有在上下文出现羽毛球等消歧证据时才合并，否则保留独立候选或跳过。受伤历史只有在同一证据片段同时包含活动对象和“在……时”“因为”“导致”等关系标记时才产生结构化关系。

### memory.py

`ConversationMemoryManager` 继续负责上下文预算、压缩和向量检索，并改为依赖 `MemoryProfileService`：

- 兼容保留 `extract_explicit_memories`，内部转发到新服务。
- `search_memories` 对查询做别名扩展，合并当前画像投影与旧记忆并去重；命中关系目标时对来源受伤事实加权。
- 只召回 `active` 或允许展示的 `contested` 内容，过滤已删除和已替代项目。

### repository.py

增加新表和事务接口：

```python
apply_memory_signals(signals) -> MemoryWriteReceiptData
profile_items(user_id, include_inactive=False) -> list[dict]
profile_evidence(user_id, profile_item_id) -> list[dict]
delete_profile_item(user_id, profile_item_id) -> bool
create_backfill_preview(...) -> BackfillRun
commit_backfill(run_id, candidate_ids) -> BackfillCommitResult
```

`apply_memory_signals` 在同一锁和事务中完成提及幂等写入、计数重算、画像版本变化和 `memory_items` 投影更新。嵌入生成在事务提交后执行，失败只降低稠密检索能力，不回滚事实写入。

### reasoner.py

复用现有 OpenAI-compatible JSON 调用，不新增 SDK。增加记忆提取专用系统提示词与严格 Schema，发送内容仅包括当前用户消息、允许分类、必要规则和输出合同。

普通回答提示词明确禁止自行宣称记忆写入成功；成功、部分成功或失败确认统一由 `MemoryWriteReceipt` 生成。

### runtime.py

调整写入顺序：先处理记忆和画像，再根据实际收据修正 `guarded` 输出，最后保存助手消息和 Agent 输出。Trace 记录提取方式、写入数量、画像变化和跳过原因，不记录 API Key 或额外敏感上下文。

记忆召回移动到意图最终路由之前。短句或省略式问题命中高相关个人画像时，标记为 `personal_context`，Planner 和离线回退优先基于记忆回答，不再默认调用当前传感器工具。

### schemas.py / intent.py

- 增加记忆事实、收据、画像、回填请求响应模型。
- `AgentFinalOutput` 增加可选 `memory_receipt`，保持旧客户端兼容。
- 意图增加 `personal_context`，其默认工具计划为空；只有用户明确要求当前状态时才读取传感器。

### api.py

增加：

- `GET /api/v1/profile`：查看当前画像，可选包含历史版本。
- `GET /api/v1/profile/{profile_item_id}/evidence`：查看来源和计数依据。
- `DELETE /api/v1/profile/{profile_item_id}`：删除画像、记忆投影和来源，并建立删除墓碑。
- `POST /api/v1/memory-backfill/preview`：生成只读历史候选。
- `POST /api/v1/memory-backfill/{run_id}/commit`：提交选定候选。

现有 `GET/DELETE /api/v1/memories` 保持可用；删除旧记忆时若存在关联画像，走相同的清理和墓碑逻辑。

## 关键流程

### 在线消息写入

1. 保存用户消息并完成正常 Agent 规划和安全回答。
2. 检测是否存在记忆、偏好、习惯、问题主题、更正或删除信号。
3. 运行确定性提取；复杂候选在剩余预算允许时进行一次结构化模型提取。
4. 校验和规范化候选，在单事务内写入提及、画像和记忆投影。
5. 根据实际结果生成收据，更新最终回答及 Trace，再保存助手消息。

### 画像聚合

1. 新信号按 `mention_id` 去重。
2. 从同一规范键的有效提及重算计数，避免增量异常造成漂移。
3. 明确偏好或明确记忆立即建立 `explicit` 画像。
4. 单纯问题只增加 `question_count`；达到门槛后建立 `inferred topic_interest`。
5. 明确更正创建新版本；弱冲突将当前项标记为 `contested`。
6. 当前活动按 30 天半衰期计算分数；稳定身份、明确偏好和健康史不自动失效，仅由更正或删除改变。

### 删除与重新记住

1. 删除事务清理记忆投影、嵌入、画像和来源提及。
2. 写入只含规范键哈希与时间的墓碑。
3. 回填跳过删除时间之前的消息。
4. 删除之后新的明确“请重新记住”可以重新建立事实。

### 历史回填

1. 固定本次扫描的最大消息行号，分页读取用户消息。
2. 使用当前规则生成候选，跳过已有提及和删除墓碑覆盖的旧消息。
3. 保存预览并返回候选、冲突、置信度和来源，不改变正式画像。
4. 用户提交候选 ID 后调用与在线消息相同的事务写入路径。
5. 重复提交同一运行或再次扫描同一消息不会重复计数。

## 文件组织

```text
healthdesk_agent/
├── memory_rules.py                    # 新增：中文词表、别名、权重、阈值
├── memory_profile.py                  # 新增：提取、校验、规范化、画像、回填服务
├── memory.py                          # 修改：兼容入口、画像召回、查询扩展
├── repository.py                      # 修改：新表及事务接口
├── reasoner.py                        # 修改：结构化记忆抽取和回答约束
├── runtime.py                         # 修改：写入收据、召回路由、Trace
├── intent.py                          # 修改：personal_context 意图
├── schemas.py                         # 修改：事实、画像、收据和回填模型
├── api.py                             # 修改：画像和回填 API
└── tests/
    ├── test_memory_and_loop.py        # 修改：作用域、召回和模型回退
    ├── test_schemas_repository.py     # 修改：表结构、幂等、冲突、删除
    ├── test_runtime.py                # 修改：写入确认与个人上下文路由
    ├── test_events_api.py             # 修改：画像及回填 API
    └── test_memory_profile.py         # 新增：词表、归一、计数、回填场景
```

## 技术决策

| 决策点 | 选择 | 理由 |
|---|---|---|
| 旧记忆兼容 | 保留 `memory_items` 作为检索投影 | 避免破坏现有 API、向量和上下文预算逻辑 |
| 计数依据 | 追加式 `memory_mentions` 账本 | 可幂等重算、审计和解释频次来源 |
| 画像历史 | 版本化 `profile_items` | 支持冲突、更正、替代和来源查询 |
| 同义词 | 版本化确定性别名表，模型只做语境消歧 | 可测试、可审计，避免模型自由生成规范键 |
| 模型调用 | 候选门控后每消息最多一次，6 秒截止 | 控制延迟和费用，失败不影响显式基础记忆 |
| 偏好推断 | 偏好与高频兴趣物理分类 | 防止“经常问”等于“喜欢”的错误画像 |
| 健康信息 | 只接受明确第一人称陈述 | 避免从问答推断诊断或敏感属性 |
| 删除 | 物理清理内容 + 哈希墓碑 | 兼顾隐私删除与防止历史回填复活 |
| 回填 | 预览/提交两阶段 | 用户能检查候选，避免批量误写 |
| 省略式追问 | 召回先于最终意图路由 | 让个人记忆命中阻止无关传感器默认路径 |

## Spec 覆盖

- F1-F3：候选检测、作用域传播、双路径原子提取和校验。
- F4-F6：规范化提及账本、计数聚合、画像版本和冲突策略。
- F7：事务收据、回答修正和 Trace。
- F8：回填运行及候选两阶段表。
- F9：别名扩展、画像投影和 `personal_context` 路由。
- F10：画像查询、证据、删除和墓碑接口。
