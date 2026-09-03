# HealthDesk 记忆提取与用户画像 Tasks

## 文件清单

| 操作 | 文件 | 职责 |
|---|---|---|
| 新增 | `healthdesk_agent/memory_rules.py` | 中文触发词、作用域、别名、权重、阈值和规则版本 |
| 新增 | `healthdesk_agent/memory_profile.py` | 候选检测、原子提取、校验、规范化、画像和回填服务 |
| 修改 | `healthdesk_agent/schemas.py` | 事实、信号、收据、画像和回填模型 |
| 修改 | `healthdesk_agent/repository.py` | 新表、提及账本、画像版本、删除墓碑和回填事务 |
| 修改 | `healthdesk_agent/memory.py` | 新服务兼容入口、别名查询和画像召回 |
| 修改 | `healthdesk_agent/reasoner.py` | 记忆结构化抽取提示和记忆确认约束 |
| 修改 | `healthdesk_agent/runtime.py` | 写入顺序、收据、Trace 和个人上下文路由 |
| 修改 | `healthdesk_agent/intent.py` | `personal_context` 意图及无传感器默认路由 |
| 修改 | `healthdesk_agent/api.py` | 画像查询、证据、删除和回填 API |
| 修改 | `healthdesk_agent/tests/test_memory_and_loop.py` | 记忆作用域、召回和模型回退测试 |
| 修改 | `healthdesk_agent/tests/test_schemas_repository.py` | 新表、幂等、冲突和删除测试 |
| 修改 | `healthdesk_agent/tests/test_runtime.py` | 写入确认和个人上下文集成测试 |
| 修改 | `healthdesk_agent/tests/test_events_api.py` | 画像和回填 API 测试 |
| 新增 | `healthdesk_agent/tests/test_memory_profile.py` | 规则、提取、归一、计数和回填测试 |
| 修改 | `docs/INTERVIEW_INCIDENT_MEMORY_2026-08-30.md` | 补充修复结果和验收证据 |

## T1：定义记忆事实与写入收据模型

**文件：** `healthdesk_agent/schemas.py`
**依赖：** 无

1. 增加记忆类别、极性、信号类型、时间范围和敏感等级的受限枚举。
2. 增加 `MemoryFactCandidate`、`NormalizedMemorySignal` 和 `MemoryExtractionResult`。
3. 增加 `MemoryStoredFact`、`MemorySkippedFact` 和 `MemoryWriteReceipt`。
4. 限制证据、实体、字符串和 JSON 值大小，拒绝合同外字段。

**验证：** 运行 Schema 测试，合法中文事实可解析，未知类别、越界置信度和额外字段被拒绝。

## T2：定义画像与回填 API 模型

**文件：** `healthdesk_agent/schemas.py`
**依赖：** T1

1. 增加 `ProfileItem`、`ProfileEvidence` 和状态/推断等级模型。
2. 增加回填预览请求、候选、响应、提交请求和提交结果。
3. 为 `AgentFinalOutput` 增加可选 `memory_receipt`，保持旧响应默认值兼容。

**验证：** 旧版 `AgentFinalOutput` 样本仍能解析，回填提交最多接受有界候选 ID 列表。

## T3：建立版本化中文规则表

**文件：** `healthdesk_agent/memory_rules.py`
**依赖：** 无

1. 写入批准的明确记忆、时间、提醒、偏好、习惯、活动、需求、设备、身份、健康和更正删除表达。
2. 将强触发、弱触发、否定词、第三人称词和作用域终止词分组。
3. 定义 `zh-CN-v1`、五档权重、兴趣门槛、置信度上限和活动半衰期。
4. 增加羽毛球、晨跑、果冻、脂肪肝、脚踝骨折等首批领域别名，保留歧义标记。

**验证：** 运行规则测试，批准词全部存在且无重复；“打球”被标记为需要语境消歧。

## T4：实现显式指令作用域检测

**文件：** `healthdesk_agent/memory_profile.py`
**依赖：** T1, T3

1. 实现 `MemoryCandidateDetector`，识别第一人称、显式记忆和弱触发候选。
2. 让显式指令跨句号、分号和换行传播到同一消息后续内容。
3. 在取消、更正、明确话题切换和第三人称边界终止或调整作用域。
4. 返回带原文位置的候选上下文，不直接写库。

**验证：** 原始“请记住”多句消息的全部后续句处于显式作用域；“请记住我喜欢羽毛球。朋友喜欢跑步”不把朋友事实归给用户。

## T5：实现确定性原子事实提取

**文件：** `healthdesk_agent/memory_profile.py`
**依赖：** T4

1. 按并列连词、主谓结构和已批准表达拆分原子事实。
2. 提取正负偏好、习惯、目标、身份、设备、健康史、稳定事实和问题主题。
3. 继承显式指令作用域内省略的第一人称主语。
4. 对不能安全拆分的片段保留为复杂候选，不编造事实。

**验证：** 无模型时原始消息至少得到果冻、脂肪肝、控制饮食/运动、羽毛球、晨跑和唱歌相关候选。

## T6：接入受约束的 LLM 复杂提取

**文件：** `healthdesk_agent/memory_profile.py`, `healthdesk_agent/reasoner.py`
**依赖：** T1, T4, T5

1. 为复杂候选建立只包含当前消息、分类和 JSON 合同的提示词。
2. 复用 `complete_json`，每条消息最多调用一次，使用独立 6 秒截止时间。
3. 合并模型与确定性候选，按原文证据和类别去重。
4. 模型不可用、超时、非法 JSON 或 Schema 错误时返回确定性结果和错误类型。

**验证：** Mock 成功时补充分句事实；四类失败均不抛出到聊天主流程，且没有第二次模型调用。

## T7：实现事实安全校验

**文件：** `healthdesk_agent/memory_profile.py`
**依赖：** T5, T6

1. 实现第一人称主体和原文证据定位校验。
2. 拒绝第三人称、引用、假设、未发生事件和模型新增内容。
3. 健康类别仅接受明确第一人称陈述或显式指令作用域。
4. 问句只允许生成 `topic_interest`，不得生成偏好或健康史。

**验证：** “朋友有脂肪肝”“脂肪肝是什么”“如果我骨折”均不建立健康画像；“我有脂肪肝”通过。

## T8：实现同义词规范化

**文件：** `healthdesk_agent/memory_profile.py`, `healthdesk_agent/memory_rules.py`
**依赖：** T3, T7

1. 实现精确别名、语境别名和规范实体生成。
2. 由类别、规范实体和值生成稳定 `canonical_key`，禁止模型提供键。
3. 将“羽毛球”“打羽球”归为 `sport.badminton`。
4. “打球”无消歧证据时保持未解析，不计入羽毛球。
5. 从同一受伤事实证据中识别活动对象和关系标记，生成带原文证据的 `injury_cause_activity` 关系。
6. 受伤与活动只在相邻独立事实中出现、但没有关系标记时，不建立关系。

**验证：** 同义词得到相同规范键，歧义词在有/无上下文时分别合并和跳过。

## T9：创建画像持久化表

**文件：** `healthdesk_agent/repository.py`
**依赖：** T1, T2

1. 增加 `memory_mentions`、`profile_items`、`memory_deletions`。
2. 增加来源消息、规范键、当前画像和删除墓碑索引。
3. 增加 `memory_backfill_runs` 和 `memory_backfill_candidates`。
4. 将新表加入仓储允许计数列表，保证重复初始化成功。
5. 增加 `memory_relations`，保存来源规范键、目标对象、关系类型、原文证据、来源消息和置信度，并建立来源与目标索引。

**验证：** 对新数据库和已有结构数据库各初始化两次，所有表与约束存在且旧数据不变。

## T10：实现提及事件幂等写入

**文件：** `healthdesk_agent/repository.py`
**依赖：** T8, T9

1. 根据用户、消息、规范键、极性和信号类型生成确定性 `mention_id`。
2. 在事务内写入提及事件，重复事件返回已存在而不增加计数。
3. 提供按用户、规范键和来源消息查询提及的方法。
4. 对证据 JSON 和时间字段进行稳定往返。

**验证：** 同一消息重复处理两次后只有一条提及；不同消息的同义表达产生两条同规范键提及。

## T11：实现画像计数与激活

**文件：** `healthdesk_agent/repository.py`, `healthdesk_agent/memory_profile.py`
**依赖：** T10

1. 从有效提及重算权重、各类计数、独立日期和时间范围。
2. 明确偏好一次激活 `explicit` 画像。
3. 三个独立问题或跨两个日期的问题激活低置信度 `topic_interest`。
4. 健康问题不产生画像；明确健康陈述产生敏感画像。

**验证：** 羽毛球明确偏好立即激活；三次甲醛询问只产生推测关注；一次甲醛询问不激活画像。

## T12：实现冲突、更正与画像版本

**文件：** `healthdesk_agent/repository.py`, `healthdesk_agent/memory_profile.py`
**依赖：** T11

1. 相同方向信号更新当前画像计数，不创建重复版本。
2. 明确更正创建新版本，将旧版本标为 `superseded` 并互相链接。
3. 方向冲突但缺乏明确更正时将当前画像标为 `contested`。
4. 当前活动按 30 天半衰期计算分数，稳定类别不自动过期。

**验证：** “我喜欢羽毛球”后再说“我现在不打了”生成可追溯替代；弱冲突得到 `contested`。

## T13：实现兼容记忆投影

**文件：** `healthdesk_agent/repository.py`, `healthdesk_agent/memory_profile.py`
**依赖：** T11, T12

1. 将当前有效画像投影到现有 `memory_items`，使用规范键去重。
2. 生成可读内容并保留来源消息、重要性、置信度和敏感标记所需元数据。
3. 在数据库事务成功后更新嵌入；嵌入失败不撤销事实。
4. 同源旧整句记忆与新原子记忆在检索时只保留更精确结果。

**验证：** 旧 `/api/v1/memories` 仍能读取新事实；重复同义表达更新同一投影而不是新增多条。

## T14：实现删除和墓碑

**文件：** `healthdesk_agent/repository.py`, `healthdesk_agent/memory_profile.py`
**依赖：** T10, T12, T13

1. 在单事务内清理画像版本、提及、记忆投影和嵌入。
2. 写入仅含规范键哈希和删除时间的墓碑。
3. 让回填和旧消息重试跳过删除时间前的来源。
4. 允许删除后的新显式消息重新建立事实。

**验证：** 删除后查询和召回均无原文；旧消息不能恢复，新消息可重新记住。

## T15：实现画像服务主入口

**文件：** `healthdesk_agent/memory_profile.py`
**依赖：** T6-T14

1. 实现 `process_message` 的检测、提取、校验、规范化和事务写入编排。
2. 对同消息同规范键去重并收集跳过原因。
3. 生成 `stored/partial/skipped/failed` 收据。
4. 异常记录日志和结构化结果，不抛出到普通聊天。

**验证：** 混合有效/无效事实返回 `partial`；仓储失败返回 `failed` 且收据不声称成功。

## T16：接入 ConversationMemoryManager

**文件：** `healthdesk_agent/memory.py`
**依赖：** T8, T13, T15

1. 注入画像服务并让旧 `extract_explicit_memories` 转发到新入口。
2. 对查询进行别名扩展并合并画像投影、原子记忆和旧记忆。
3. 过滤删除、替代项并按规范键去重。
4. 保持现有 token 预算、向量回退和 API 返回字段兼容。
5. 查询命中关系目标对象时，对关系来源记忆增加召回权重，并在结果中返回关系证据。

**验证：** “打羽毛球呢？”能召回偏好和含羽毛球语境的脚踝经历；不相关健康记忆不进入结果。

## T17：绑定真实写入收据与助手回答

**文件：** `healthdesk_agent/runtime.py`, `healthdesk_agent/reasoner.py`
**依赖：** T2, T15, T16

1. 在保存助手消息前处理记忆和画像。
2. 明确记忆请求由收据生成成功、部分成功或失败文案。
3. 更新 `guarded` 和最终 `AgentFinalOutput.memory_receipt`，保证 UI 输出与存储一致。
4. 提示模型不得提前声称“已记住”，Trace 记录实际 ID 和跳过原因。

**验证：** 注入部分写入和失败时，最终输出、会话消息、收据和数据库四者一致。

## T18：实现个人上下文意图路由

**文件：** `healthdesk_agent/runtime.py`, `healthdesk_agent/intent.py`, `healthdesk_agent/schemas.py`
**依赖：** T16

1. 增加 `personal_context` 意图和空默认工具计划。
2. 将记忆召回移动到最终意图路由之前。
3. 短句/省略式问题高相关命中个人画像时选择个人上下文路径。
4. 用户明确询问当前心率、坐姿或传感器状态时仍走当前状态工具。

**验证：** “打羽毛球呢？”不调用传感器；“我现在的心率呢？”仍调用当前状态工具。

## T19：实现画像查询与删除 API

**文件：** `healthdesk_agent/api.py`
**依赖：** T2, T12, T14

1. 增加画像列表、历史版本和证据查询端点。
2. 增加画像删除端点并返回删除墓碑结果。
3. 让旧记忆删除端点在有关联画像时使用统一清理逻辑。
4. 使用 `asyncio.to_thread` 包装可能的数据库和嵌入操作。

**验证：** API 测试覆盖查看依据、包含历史、删除成功、跨用户 404 和旧端点兼容。

## T20：实现历史回填预览

**文件：** `healthdesk_agent/memory_profile.py`, `healthdesk_agent/repository.py`, `healthdesk_agent/api.py`
**依赖：** T9, T15

1. 固定扫描截止行并分页读取用户消息。
2. 跳过已有提及和墓碑覆盖的旧来源。
3. 保存并返回候选、冲突、置信度和来源，不写正式画像。
4. 限制单次扫描数量并允许按线程筛选。

**验证：** 预览能发现历史羽毛球、晨跑和脚踝事实，正式三张表计数保持不变。

## T21：实现历史回填提交

**文件：** `healthdesk_agent/memory_profile.py`, `healthdesk_agent/repository.py`, `healthdesk_agent/api.py`
**依赖：** T20

1. 只接受属于指定预览运行的候选 ID。
2. 通过与在线消息相同的写入路径提交选定候选。
3. 记录运行状态，拒绝重复提交或跨用户提交。
4. 依靠提及唯一约束保证再次扫描不重复计数。

**验证：** 选定提交、空提交、重复提交和非法候选均返回稳定结果；正式画像只包含选中项。

## T22：补充规则、提取和规范化测试

**文件：** `healthdesk_agent/tests/test_memory_profile.py`
**依赖：** T3-T8

1. 覆盖批准触发词、跨句作用域、否定、更正和第三人称。
2. 覆盖原始多事实消息的在线与离线提取。
3. 覆盖模型成功、超时、非法 JSON 和新增证据拒绝。
4. 覆盖精确同义词与歧义词。

**验证：** 运行 `python -m pytest healthdesk_agent/tests/test_memory_profile.py -q -k "rules or extract or canonical"`。

## T23：补充仓储和画像聚合测试

**文件：** `healthdesk_agent/tests/test_schemas_repository.py`, `healthdesk_agent/tests/test_memory_profile.py`
**依赖：** T9-T14

1. 覆盖新旧数据库初始化和全部唯一约束。
2. 覆盖权重、计数、兴趣门槛、冲突、替代和时间衰减。
3. 覆盖删除、墓碑和删除后重新明确记住。
4. 验证重复消息及重复事务不会放大频次。
5. 覆盖受伤活动关系的幂等写入、画像/证据读取和来源删除清理。

**验证：** 运行两个测试文件中 `repository/profile/delete` 相关用例。

## T24：补充运行时和召回测试

**文件：** `healthdesk_agent/tests/test_memory_and_loop.py`, `healthdesk_agent/tests/test_runtime.py`
**依赖：** T16-T18

1. 覆盖成功、部分成功和失败收据。
2. 断言助手确认与实际写入 ID 一致。
3. 覆盖羽毛球省略式追问与当前心率对照场景。
4. 覆盖无模型离线回退和现有上下文预算。
5. 覆盖关系目标查询召回受伤来源，并以无关系标记样本验证不会误建因果关系。

**验证：** 运行 `python -m pytest healthdesk_agent/tests/test_memory_and_loop.py healthdesk_agent/tests/test_runtime.py -q`。

## T25：补充 API 和回填测试

**文件：** `healthdesk_agent/tests/test_events_api.py`, `healthdesk_agent/tests/test_memory_profile.py`
**依赖：** T19-T21

1. 覆盖画像列表、证据、删除和用户隔离。
2. 覆盖回填预览不写库、选择提交和重复提交。
3. 覆盖扫描上限、线程筛选和删除墓碑跳过。
4. 验证响应不包含嵌入向量和模型密钥。

**验证：** 运行 API 和 backfill 相关测试。

## T26：完整回归与静态检查

**文件：** 全部改动文件
**依赖：** T22-T25

1. 运行记忆画像专项测试。
2. 运行 `healthdesk_agent/tests` 全套测试。
3. 运行编译检查和 `git diff --check`。
4. 检查日志、测试夹具和 diff 中没有 API Key 或个人数据库内容。

**验证：** 全部测试通过，仅保留已知非阻断警告；静态和敏感信息检查无新增问题。

## T27：真实 Key 联调与历史回填试运行

**文件：** 本机运行数据库，不修改测试夹具
**依赖：** T26

1. 使用已配置的真实 Key 发送原始多句记忆消息，记录实际收据和耗时，不输出 Key。
2. 新线程询问“打羽毛球呢？”，确认召回偏好和脚踝经历且不调用传感器。
3. 对当前用户历史消息运行回填 `preview`，整理候选及冲突报告。
4. 不提交历史候选，等待用户对预览结果再次批准。

**验证：** 在线结果、Trace、数据库和 UI 文案一致；回填预览前后正式画像计数不变。

## T28：更新复盘档案

**文件：** `docs/INTERVIEW_INCIDENT_MEMORY_2026-08-30.md`
**依赖：** T27

1. 补充最终架构、关键技术决策和修复文件。
2. 记录专项测试、完整回归、真实联调和回填预览证据。
3. 明确哪些历史候选尚未提交。
4. 保留面试恢复关键词和隐私范围说明。

**验证：** 文档状态与实际实现和测试结果一致，不包含 API Key。

## 执行顺序

```text
T1 -> T2
T3 -> T4 -> T5 -> T6 -> T7 -> T8
T2 + T8 -> T9 -> T10 -> T11 -> T12 -> T13 -> T14 -> T15
T15 -> T16 -> T17 -> T18
T14 -> T19
T15 -> T20 -> T21
T3-T8 -> T22
T9-T14 -> T23
T16-T18 -> T24
T19-T21 -> T25
T22-T25 -> T26 -> T27 -> T28
```
