# HealthDesk LLM 记忆语义复核 Tasks

## 文件清单

| 操作 | 文件 | 职责 |
|---|---|---|
| 新建 | `healthdesk_agent/memory_review.py` | 优先级策略、候选包装、LLM reviewer 和严格校验 |
| 修改 | `healthdesk_agent/memory_rules.py` | 明确/歧义/安全/瞬时规则及版本 |
| 修改 | `healthdesk_agent/memory_profile.py` | 候选层级标注、复核编排、澄清和重分类 |
| 修改 | `healthdesk_agent/schemas.py` | 复核 decision、outcome、审计和收据模型 |
| 修改 | `healthdesk_agent/repository.py` | 审计表、幂等事件和跨类别版本化事务 |
| 修改 | `healthdesk_agent/memory.py` | Reviewer/Reasoner 注入和回退保持 |
| 修改 | `healthdesk_agent/runtime.py` | 澄清回答和有限 Trace |
| 修改 | `healthdesk_agent/profile_graph.py` | 重分类后的图谱状态和时间线投影 |
| 修改 | `.env.example` | 复核开关、超时和置信度阈值 |
| 新建 | `healthdesk_agent/tests/test_memory_review.py` | 优先级、模型约束、阈值和失败降级测试 |
| 修改 | `healthdesk_agent/tests/test_memory_profile.py` | 实时/回填一致性和跨类别版本测试 |
| 修改 | `healthdesk_agent/tests/test_profile_graph.py` | 甲醛关注边、旧版本和证据测试 |
| 修改 | `healthdesk_agent/tests/test_runtime.py` | 澄清、不阻塞和 Trace 测试 |
| 修改 | `README.md` | 混合裁决策略和隐私边界 |
| 修改 | `docs/INTERVIEW_INCIDENT_MEMORY_2026-08-30.md` | 记录甲醛误分类原因与修复 |

## T1：定义复核 Schema

**文件：** `healthdesk_agent/schemas.py`
**依赖：** 无

1. 定义决策层级、模型决策、原因码和 outcome 的受限字面量。
2. 增加 `MemorySemanticReviewDecision`、`MemoryDecisionOutcome` 和有界审计响应模型。
3. 为 `MemoryExtractionResult`、`MemoryWriteReceipt` 增加兼容默认值的复核摘要字段。
4. 禁止额外字段，并限制实体、证据、原因和列表长度。

**验证：** 合法 JSON 可解析；未知类别、额外 ID/SQL 字段、超长证据、越界置信度和无效 decision 均失败。

## T2：拆分规则权限层级

**文件：** `healthdesk_agent/memory_rules.py`
**依赖：** T1

1. 定义固定优先级和版本化 `rule_id`。
2. 将目标触发词拆分为无歧义目标与歧义意图。
3. 定义监测/关注词、瞬时请求词和高风险安全词。
4. 保留现有偏好、健康史、否定、删除、第三人称和假设规则行为。

**验证：** 参数化测试确认“我的目标是”属于明确规则，“我需要关注”属于歧义规则，“需要避免”属于安全规则。

## T3：实现候选包装与本地决策策略

**文件：** `healthdesk_agent/memory_review.py`
**依赖：** T1, T2

1. 实现不含用户/数据库 ID 的 `MemoryCandidateEnvelope`。
2. 实现 `MemoryDecisionPolicy`，按固定层级决定接受、拒绝、澄清或送审。
3. 保证低层 outcome 无法覆盖高层候选。
4. 对高层异常只允许 `clarification`，禁止模型替代事实。

**验证：** 构造恶意低层结果，确认不能覆盖用户更正、安全规则和明确句式。

## T4：实现受约束的 LLM Reviewer

**文件：** `healthdesk_agent/memory_review.py`
**依赖：** T3

1. 复用 `AgentReasoner.complete_json`，温度为 0，使用独立短超时。
2. Payload 仅包含当前分句、有限上下文、初始候选和本体白名单。
3. 校验响应 Schema、证据子串、实体来源、类别、原因码和权限层级。
4. 实现接受、重分类、拒绝和澄清四种 outcome。
5. 记录运行时和错误类型，不记录 Key 或完整无关历史。

**验证：** Fake Reasoner 捕获 payload，确认没有 user/thread/message/node/database ID；幻觉实体和越权字段被拒绝。

## T5：实现置信度与离线降级

**文件：** `healthdesk_agent/memory_review.py`, `.env.example`
**依赖：** T4

1. 增加开关、超时、接受阈值和澄清阈值，配置值具有硬边界。
2. 高置信度合法决策可生效，中置信度请求澄清，低置信度拒绝。
3. 无 Key、超时、网络失败和无效 JSON 进入本地保守分类。
4. “关注/监测/参数”降为关注主题；瞬时查询不持久化；其他歧义候选请求澄清。

**验证：** 覆盖所有阈值边界和四类失败，确认均不会形成错误目标。

## T6：增加语义复核审计表

**文件：** `healthdesk_agent/repository.py`
**依赖：** T1

1. 可重复初始化 `memory_semantic_reviews` 表和用户/消息/时间索引。
2. 使用候选哈希与消息引用生成稳定审计 ID。
3. 幂等保存初始类别、最终类别、层级、决策、置信度、原因码、运行时和状态。
4. 将表加入仓储计数白名单，读取必须按用户隔离。

**验证：** 新旧数据库均可初始化；重复事件不增行；用户 A 不能读取用户 B 审计记录。

## T7：实现跨类别版本化重分类

**文件：** `healthdesk_agent/repository.py`, `healthdesk_agent/memory_profile.py`
**依赖：** T6

1. 增加本地服务专用重分类事务，模型不能直接调用。
2. 创建或合并新类别画像，将旧画像标记为 `superseded` 并链接新版本。
3. 保留旧 evidence，向新版本写入本次有效 evidence 和 `user_edit` 来源。
4. 对同一幂等键重复执行不创建第三个版本。
5. 重分类失败时回滚，旧画像仍保持当前可用。

**验证：** `goal:environment.formaldehyde -> topic_interest:environment.formaldehyde` 形成一旧一新两个版本和正确替代链。

## T8：重构确定性提取输出

**文件：** `healthdesk_agent/memory_profile.py`
**依赖：** T2, T3

1. 每个候选附带分句、有限上下文、tier、rule_id 和 ambiguity。
2. 明确偏好、身份、习惯、目标、健康史、受伤原因、更正和删除保持本地路径。
3. 将宽泛“我需要/想/关注/得/必须”候选标记为歧义，不直接形成目标。
4. 保持消息级候选去重和最多 24 条上限。

**验证：** 现有确定性测试无回归；甲醛句得到歧义候选而非正式目标。

## T9：接入复核编排

**文件：** `healthdesk_agent/memory_profile.py`, `healthdesk_agent/memory.py`
**依赖：** T4, T5, T8

1. 在最终事实校验前运行 `MemoryDecisionPolicy`。
2. 只对歧义候选调用 reviewer；明确候选不产生远程调用。
3. 将合法 reclassify 结果重新经过现有 validator 和 canonicalizer。
4. 合并运行时、错误、澄清和 review summary，不因 reviewer 失败把聊天写入收据改成系统失败。
5. 保留现有 Reasoner 配置和远程上下文开关。

**验证：** Fake Reasoner 调用次数与歧义候选数一致；明确消息调用次数为 0。

## T10：限制或替换自由形式 LLM 补充提取

**文件：** `healthdesk_agent/memory_profile.py`
**依赖：** T9

1. 移除模型脱离本地分句候选追加事实的路径。
2. 对显式“记住”但本地未知类别的分句创建 `unclassified` 审核 envelope。
3. 模型返回的实体和证据必须由该分句支持，仍经过本地校验和规范化。
4. 保持旧环境开关兼容，并将状态映射到新 semantic-review 开关。

**验证：** 模型尝试添加原文不存在的第二条事实时只保留受支持候选。

## T11：接入澄清和 Runtime Trace

**文件：** `healthdesk_agent/runtime.py`, `healthdesk_agent/schemas.py`
**依赖：** T9

1. 中置信度或高层异常产生 `needs_clarification` 收据和最多三个候选描述。
2. 澄清回复不调用传感器、RAG 或图谱检索。
3. Trace 仅包含 tier、reason code、runtime、接受/拒绝/澄清数量和审计 ID。
4. 用户后续明确更正走最高优先级并关闭歧义。

**验证：** 运行时测试确认澄清内容有限、工具列表为空、后续明确确认可以写入。

## T12：统一历史回填策略

**文件：** `healthdesk_agent/memory_profile.py`
**依赖：** T9, T10

1. 回填预览调用与实时消息相同的裁决入口。
2. 保留 `backfill` extractor/source kind 和预览只读边界。
3. 重复预览、提交和 Agent 重试不增加画像、关系或图谱证据。
4. Reviewer 不可用时使用相同本地保守降级。

**验证：** 同一句实时/回填得到相同类别和规范实体；预览前后正式计数不变。

## T13：投影重分类与时间线

**文件：** `healthdesk_agent/profile_graph.py`, `healthdesk_agent/repository.py`
**依赖：** T7

1. 重分类后只投影当前 active 画像。
2. 旧目标边进入历史/替代状态，新关注边为当前状态。
3. 时间线记录 `reclassify`、before/after、来源和旧新主体 ID。
4. 节点证据继续指向原始消息，默认图不显示重复甲醛节点。

**验证：** 当前图只有“我 -> 关注 -> 甲醛”，历史时间线仍能审计旧目标。

## T14：补充策略与 Reviewer 测试

**文件：** `healthdesk_agent/tests/test_memory_review.py`
**依赖：** T3-T5

1. 参数化覆盖五层优先级。
2. 覆盖 accept/reclassify/reject/clarify。
3. 覆盖 Schema 注入、幻觉、证据不匹配、超长和未知类型。
4. 覆盖无 Key、超时、异常和阈值边界。
5. 检查请求 Payload 不含任何用户或数据库 ID。

**验证：** 新测试文件全部通过且不使用网络。

## T15：补充集成与回归测试

**文件：** `test_memory_profile.py`, `test_profile_graph.py`, `test_runtime.py`
**依赖：** T9-T13

1. 覆盖 spec AC1-AC11 的句式、回填、重分类、图谱和澄清场景。
2. 确认明确句式不调用 LLM、安全规则不可被模型推翻。
3. 确认审计幂等、用户隔离和跨类别替代链。
4. 运行 `healthdesk_agent/tests` 完整测试集。

**验证：** 专项和完整测试均通过，无新增回归。

## T16：更新文档与长期复盘

**文件：** `.env.example`, `README.md`, `docs/INTERVIEW_INCIDENT_MEMORY_2026-08-30.md`
**依赖：** T15

1. 记录五层优先级、LLM 权限和离线行为。
2. 记录配置项与隐私边界。
3. 记录甲醛误分类的规则原因、修复设计和测试结论。
4. 扫描文档、日志和测试产物，确保没有真实 Key。

**验证：** 文档与代码配置一致，敏感扫描无命中。

## T17：修正正式甲醛画像

**文件：** 本机 `data/healthdesk_agent.db`（通过服务事务，不直接改 SQL）
**依赖：** T7, T13, T15

1. 读取当前 `goal:environment.formaldehyde` 及原消息证据。
2. 通过 `user_edit` 重分类入口创建关注主题新版本。
3. 重建 `desktop-pet-chat` 图谱。
4. 核对旧目标 superseded、新关注 active、证据原文和时间线。
5. 重复执行一次确认幂等。

**验证：** 当前图只有一条甲醛关注边；画像、图谱和时间线计数符合预期。

## T18：生产重载与端到端验收

**文件：** 无
**依赖：** T16, T17

1. 仅重启 Agent 与桌宠，不影响采集器。
2. 检查 `/health` 和 Reasoner 状态。
3. 使用真实 Key 隔离验证“我需要关注室内甲醛参数”被复核为关注主题。
4. 验证明确目标不调用 reviewer、安全规则不被模型推翻、超时可降级。
5. 清理隔离测试数据并再次核对正式用户图谱。

**验证：** 服务健康、桌宠画像刷新正确、正式数据无测试污染。

## 实施顺序

```text
T1 -> T2 -> T3 -> T4 -> T5
          |           |
          +-> T8 -> T9 -> T10 -> T11 -> T12
T1 -> T6 -> T7 ---------------------> T13
T3-T5 -> T14
T7-T13 -> T15 -> T16 -> T17 -> T18
```
