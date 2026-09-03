# HealthDesk 受约束混合 Agent 优化 Tasks

## 文件清单

| 操作 | 文件 | 职责 |
|---|---|---|
| 修改 | `healthdesk_agent/schemas.py` | Agent 输入、决策、预算、证据、Trace 与兼容输出模型 |
| 新建 | `healthdesk_agent/agent_planner.py` | 结构化 Planner、提示词与模型输出解析 |
| 新建 | `healthdesk_agent/agent_policy.py` | 计划校验、证据进展、循环保护和副作用授权 |
| 修改 | `healthdesk_agent/runtime.py` | 自适应 StateGraph、回退、终止和 Trace 编排 |
| 修改 | `healthdesk_agent/reasoner.py` | 共享 JSON 模型调用、用量统计和回答生成 |
| 修改 | `healthdesk_agent/tools.py` | 工具元数据、参数 Schema、执行器与健康摘要工具 |
| 新建 | `healthdesk_agent/health_summary.py` | 日、周、月健康摘要查询服务 |
| 修改 | `healthdesk_agent/health_archive.py` | 复用摘要聚合能力 |
| 新建 | `healthdesk_agent/environment_policy.py` | YKT 点测与连续环境设备新鲜度策略 |
| 修改 | `healthdesk_agent/fusion/windowing.py` | 融合窗口使用统一环境策略 |
| 修改 | `healthdesk_agent/fusion/forecasting.py` | 环境点测有效性与说明统一 |
| 修改 | `healthdesk_agent/reminders.py` | 候选提醒、持续性检测与延迟重评估 |
| 修改 | `healthdesk_agent/repository.py` | Trace、副作用幂等和提醒决策持久化 |
| 修改 | `healthdesk_agent/api.py` | 用户请求、候选提醒、授权提交和 SSE |
| 修改 | `healthdesk_agent/desktop_pet.py` | 本地客户端提交连续工作候选 |
| 修改 | `healthdesk_agent/companion.py` | 定时提醒增加可覆盖的候选提交钩子 |
| 修改 | `healthdesk_agent/rag/retriever.py` | 来源多样性与参考页降权 |
| 修改 | `healthdesk_agent/rag/evaluation.py` | 固定阈值与目标指标输出 |
| 新建 | `healthdesk_agent/agent_evaluation.py` | Agent 固定样本评测与指标报告 |
| 新建 | `scripts/evaluate_agent.py` | Agent 评测命令行入口 |
| 新建 | `agent_evaluation/gold/agent_cases_v1.jsonl` | 至少 36 条规划、安全和循环样本 |
| 新建 | `agent_evaluation/README.md` | 数据集格式、运行方式和指标解释 |
| 新建 | `healthdesk_agent/tests/test_agent_planner.py` | Planner 输出与隐私测试 |
| 新建 | `healthdesk_agent/tests/test_agent_loop_safety.py` | 自适应循环和终止测试 |
| 新建 | `healthdesk_agent/tests/test_reminder_decisions.py` | 候选、延迟、冷却和幂等测试 |
| 新建 | `healthdesk_agent/tests/test_health_summary_tool.py` | 历史摘要与工具测试 |
| 新建 | `healthdesk_agent/tests/test_environment_policy.py` | YKT 点测语义测试 |
| 修改 | `healthdesk_agent/tests/test_memory_and_loop.py` | 移除固定两轮假设 |
| 修改 | `healthdesk_agent/tests/test_intent_evidence_policy.py` | 在线 Planner 与离线意图策略边界 |
| 修改 | `healthdesk_agent/tests/test_reminders.py` | API 主动提醒兼容回归 |
| 修改 | `healthdesk_agent/tests/test_rag.py` | 来源多样性和参考页回归 |
| 修改 | `healthdesk_agent/tests/test_schemas_repository.py` | 新表和新模型回归 |
| 新建 | `.github/workflows/ci.yml` | Windows Python 3.12 持续集成 |
| 修改 | `.env.example` | Agent 预算和远程上下文配置示例 |
| 修改 | `.gitignore` | 忽略本地 Agent 与硬件评测结果 |
| 修改 | `pyproject.toml` | 测试依赖和项目元数据补充 |
| 新建 | `docs/agent_architecture.md` | 架构、边界、Trace 与面试说明 |
| 修改 | `README.md` | 新 Agent 架构、评测结果和运行命令 |

## 实施任务

### T1：定义 Planner 行动模型

**文件：** `healthdesk_agent/schemas.py`
**依赖：** 无

1. 增加 `AgentInput`、`PlannedToolCall`、`ResponseDraft`、`EffectProposal` 和 `PlannerDecision`。
2. 为不同 `action` 增加条件字段校验，限制工具批次和字符串长度。
3. 保持现有请求与输出模型字段兼容。

**验证：** 运行 `python -m pytest healthdesk_agent/tests/test_schemas_repository.py -q`，现有 Schema 测试通过。

### T2：定义预算、观察和 Trace 模型

**文件：** `healthdesk_agent/schemas.py`
**依赖：** T1

1. 增加 `ExecutionBudget`、`ToolObservation`、`EvidenceProgress` 和 `AgentTraceEvent`。
2. 扩展 `EvidenceReport`、`AgentContextStats` 和 `AgentRunResponse` 的兼容字段。
3. 移除 `tool_rounds` 与 `assessed_round` 的十轮上限。

**验证：** 用 Pydantic 构造超过十步的合法状态，确认验证通过且旧响应仍可解析。

### T3：实现环境新鲜度纯策略

**文件：** `healthdesk_agent/environment_policy.py`
**依赖：** T1

1. 区分 `point_measurement` 与 `continuous` 环境来源。
2. 点测使用八小时有效期，连续设备使用配置的新鲜度。
3. 返回测量时间、年龄、是否可用于当前背景以及明确标签。

**验证：** 运行模块级示例，确认 5 分钟、8 小时边界和连续设备结果正确。

### T4：补充环境策略单元测试

**文件：** `healthdesk_agent/tests/test_environment_policy.py`
**依赖：** T3

1. 覆盖首次完整点测、不完整点测、5 分钟后、8 小时边界和超时。
2. 覆盖连续设备短新鲜度窗口。
3. 断言点测不会被描述为实时数据。

**验证：** 运行 `python -m pytest healthdesk_agent/tests/test_environment_policy.py -q`。

### T5：增加持久化表结构

**文件：** `healthdesk_agent/repository.py`
**依赖：** T2

1. 增加 `agent_trace_events`、`agent_effects` 和 `reminder_decisions` 表。
2. 为 Trace 顺序、候选 ID、幂等键和时间建立索引或唯一约束。
3. 保证已有 SQLite 数据库可通过 `CREATE TABLE IF NOT EXISTS` 原地升级。

**验证：** 新建临时仓储并查询三张表，确认无需手工迁移即可创建。

### T6：实现 Trace 与副作用仓储接口

**文件：** `healthdesk_agent/repository.py`
**依赖：** T5

1. 增加批量保存和读取 Trace 事件的方法。
2. 增加副作用预留、完成和按幂等键查询的方法。
3. 增加提醒决策保存、延迟到期查询和状态更新方法。

**验证：** 运行仓储测试，确认重复幂等键只能预留一次。

### T7：补充仓储回归测试

**文件：** `healthdesk_agent/tests/test_schemas_repository.py`
**依赖：** T6

1. 验证 Trace 顺序和 JSON 往返。
2. 验证副作用重复预留被拒绝。
3. 验证延迟提醒按到期时间返回且完成后不再出现。

**验证：** 运行 `python -m pytest healthdesk_agent/tests/test_schemas_repository.py -q`。

### T8：实现受限健康摘要服务

**文件：** `healthdesk_agent/health_summary.py`, `healthdesk_agent/health_archive.py`
**依赖：** T6

1. 定义日、周、月和指标查询参数。
2. 复用健康档案统计函数，返回覆盖率、趋势、质量和提醒计数。
3. 限制时间跨度和结果大小，不返回完整原始事件。

**验证：** 对临时数据库生成一天与一周摘要，确认时间范围和样本计数正确。

### T9：注册健康摘要语义工具

**文件：** `healthdesk_agent/tools.py`
**依赖：** T8

1. 注册 `query_health_summary`。
2. 使用严格的周期、指标和日期参数模型。
3. 将结果压缩为 Planner 可使用的结构化证据。

**验证：** 调用工具注册表并查询日、周、月三种周期，均返回有界结果。

### T10：补充健康摘要工具测试

**文件：** `healthdesk_agent/tests/test_health_summary_tool.py`
**依赖：** T9

1. 构造心率、坐姿、距离和提醒记录。
2. 断言日、周、月趋势和覆盖率。
3. 断言结果不泄漏完整原始事件或其他用户数据。

**验证：** 运行 `python -m pytest healthdesk_agent/tests/test_health_summary_tool.py -q`。

### T11：扩展工具定义元数据

**文件：** `healthdesk_agent/tools.py`
**依赖：** T2

1. 为 `ToolDefinition` 增加参数模型、只读/副作用分类、超时和隐私级别。
2. 为现有所有工具补齐参数 Schema。
3. 生成供 Planner 使用的 JSON Schema 工具目录。

**验证：** `/api/v1/tools` 可序列化全部工具 Schema，且所有默认工具都有分类。

### T12：实现自定义 ToolExecutor

**文件：** `healthdesk_agent/tools.py`
**依赖：** T11

1. 校验名称与参数后按稳定顺序执行只读工具。
2. 生成参数指纹、结果摘要、证据 ID、耗时和错误类型。
3. 拒绝通过普通执行器运行副作用工具。

**验证：** 合法工具得到 `ToolObservation`，未知工具、非法参数和副作用工具均被结构化拒绝。

### T13：补充工具执行器测试

**文件：** `healthdesk_agent/tests/test_agent_planner.py`
**依赖：** T12

1. 覆盖单工具、多工具、非法参数、未知工具和副作用隔离。
2. 验证重复参数具有稳定指纹。
3. 验证工具异常不会终止 API 进程。

**验证：** 运行 `python -m pytest healthdesk_agent/tests/test_agent_planner.py -q -k tool`。

### T14：抽取共享 JSON 模型调用

**文件：** `healthdesk_agent/reasoner.py`
**依赖：** T2

1. 抽取 OpenAI-compatible JSON completion 方法。
2. 支持按剩余截止时间收紧超时。
3. 返回模型名、耗时和输入/输出 Token 统计或可解释估算。

**验证：** 使用 Mock URL 响应，确认成功、超时和非法 JSON 都得到稳定结果。

### T15：实现 Planner 上下文和提示词

**文件：** `healthdesk_agent/agent_planner.py`
**依赖：** T11, T14

1. 定义 Planner 协议和 `OpenAICompatiblePlanner`。
2. 组装任务、精简记忆、证据进展、工具目录和预算。
3. 明确模型只输出行动摘要，不输出隐藏推理或访问未注册能力。

**验证：** 快照测试确认纯知识问题不默认携带传感器值，原始 PPG 和摄像头字段不进入请求。

### T16：实现 Planner 输出解析与失败状态

**文件：** `healthdesk_agent/agent_planner.py`
**依赖：** T15

1. 将模型 JSON 解析为 `PlannerDecision`。
2. 将 Schema 错误、超时和模型不可用转换为结构化失败。
3. 记录 Token 和耗时，不在日志中记录密钥或完整隐私上下文。

**验证：** Mock 七种行动均可解析，非法动作和缺少条件字段被拒绝。

### T17：补充 Planner 单元测试

**文件：** `healthdesk_agent/tests/test_agent_planner.py`
**依赖：** T16

1. 覆盖七种行动、多个工具、上下文隐私和引用要求。
2. 覆盖不可用、超时、非法 JSON 与非法 Schema。
3. 断言 Planner 而非规则意图模块选择在线工具。

**验证：** 运行 `python -m pytest healthdesk_agent/tests/test_agent_planner.py -q`。

### T18：实现 PlanValidator

**文件：** `healthdesk_agent/agent_policy.py`
**依赖：** T12, T16

1. 校验动作与条件字段。
2. 校验工具白名单、参数、只读分类和候选提醒行动范围。
3. 将非法计划转换为可追踪的验证结果。

**验证：** 未注册工具、普通请求中的主动通知和候选外副作用均被拒绝。

### T19：实现 EvidencePolicy

**文件：** `healthdesk_agent/agent_policy.py`
**依赖：** T18

1. 根据观察证据 ID 计算新增、重复和缺失证据。
2. 检查质量、新鲜度、来源和冲突。
3. 只输出进展状态，不生成下一工具列表。

**验证：** 相同观察第二次输入时 `new_evidence_count` 为零，低质量数据进入限制项。

### T20：实现 LoopGuard 与预算跟踪

**文件：** `healthdesk_agent/agent_policy.py`
**依赖：** T19

1. 检测重复工具参数、连续无进展、截止时间和累计 Token。
2. 用户请求默认 30 秒/48K，主动提醒默认 15 秒/24K。
3. 不增加固定工具轮数或模型调用次数限制。

**验证：** 构造超过两轮且持续有新证据的状态可继续；重复、无进展和预算耗尽会终止。

### T21：实现 SideEffectController

**文件：** `healthdesk_agent/agent_policy.py`
**依赖：** T6, T20

1. 校验用户授权、候选资格、过期、恢复、冷却和幂等键。
2. 将 `set_reminder_policy` 与主动通知作为独立提交类型。
3. 先持久化预留，再执行提交并记录结果。

**验证：** 同一幂等键并发或重复授权时仅一个结果允许提交。

### T22：补充策略与循环保护测试

**文件：** `healthdesk_agent/tests/test_agent_loop_safety.py`
**依赖：** T21

1. 覆盖验证失败、证据重复、无进展、时间、Token 和副作用幂等。
2. 覆盖三轮以上有进展场景。
3. 覆盖禁止工具率和医疗安全阻断。

**验证：** 运行 `python -m pytest healthdesk_agent/tests/test_agent_loop_safety.py -q`。

### T23：将环境策略接入状态工具

**文件：** `healthdesk_agent/tools.py`, `healthdesk_agent/schemas.py`
**依赖：** T3, T11

1. Snapshot、环境状态和传感器健康共用环境策略。
2. 输出 `measurement_mode`、测量时间和背景有效性。
3. 删除将 YKT 点测统一按五分钟判 stale 的分支。

**验证：** 5 分钟后的 YKT 点测仍可作为背景，连续设备仍按短窗口过期。

### T24：将环境策略接入融合与预测

**文件：** `healthdesk_agent/fusion/windowing.py`, `healthdesk_agent/fusion/forecasting.py`
**依赖：** T23

1. 使用统一策略判断环境点测是否可携带到融合窗口。
2. 超过八小时后输出 `environment_point_too_old`。
3. 保留测量年龄和点测标签，避免“实时环境”措辞。

**验证：** 运行 `python -m pytest healthdesk_agent/tests/test_fusion.py healthdesk_agent/tests/test_forecasting.py -q`。

### T25：完成 YKT 集成回归

**文件：** `healthdesk_agent/tests/test_environment_policy.py`, `healthdesk_agent/tests/test_runtime.py`
**依赖：** T24

1. 增加 Snapshot、融合、当前分析三条链路测试。
2. 验证新点测覆盖旧点测。
3. 验证八小时后只保留历史用途。

**验证：** 运行环境、融合、预测和运行时四组测试。

### T26：定义统一 ReminderCandidate

**文件：** `healthdesk_agent/reminders.py`, `healthdesk_agent/schemas.py`
**依赖：** T2, T6

1. 用统一模型替代只支持坐姿的触发对象，同时保留兼容属性。
2. 包含候选 ID、过期时间、冷却键、证据和允许行动。
3. 候选 ID 根据来源事件和原因稳定生成。

**验证：** 现有坐姿状态机测试继续通过，重复输入生成相同候选 ID。

### T27：实现多类候选生成器

**文件：** `healthdesk_agent/reminders.py`
**依赖：** T24, T26

1. 增加持续离屏过近和连续工作窗口。
2. 将合格心率、环境和融合休息优先级转换为候选。
3. 质量不足、未校准、持续性不足或活动非工作时不生成候选。

**验证：** 每类候选均有一个正例和至少两个质量/持续性反例。

### T28：实现延迟候选协调

**文件：** `healthdesk_agent/reminders.py`, `healthdesk_agent/repository.py`
**依赖：** T21, T27

1. 保存 `defer_until` 和原候选引用。
2. 在后续传感器更新或定时检查时读取到期候选。
3. 重评估前检查候选是否恢复、过期或进入冷却。

**验证：** 延迟前不发送，到期且仍有效时可重评估，恢复后不会重新提醒。

### T29：补充提醒决策单元测试

**文件：** `healthdesk_agent/tests/test_reminder_decisions.py`
**依赖：** T28

1. 覆盖五类候选的 `notify_now/defer/suppress`。
2. 覆盖冷却、过期、恢复和重复提交。
3. 覆盖 LLM 不可用的确定性回退。

**验证：** 运行 `python -m pytest healthdesk_agent/tests/test_reminder_decisions.py -q`。

### T30：重构 Graph State

**文件：** `healthdesk_agent/runtime.py`
**依赖：** T2, T16, T21

1. 用 Planner、观察、预算、决策和终止字段替换固定工具计划字段。
2. 删除 `max_tool_rounds` 环境变量和状态。
3. 保留旧响应需要的工具列表、上下文统计和记忆字段。

**验证：** 模块导入和 StateGraph 编译成功，不再出现 `max_tool_rounds`。

### T31：实现准备上下文与 Planner 节点

**文件：** `healthdesk_agent/runtime.py`
**依赖：** T30

1. 保留会话、记忆和上下文预算加载。
2. 将规则意图结果作为提示而不是在线工具计划。
3. 调用 Planner 并写入结构化 Trace。

**验证：** Mock Planner 能收到线程记忆、工具目录和空的初始观察。

### T32：实现计划校验与工具执行节点

**文件：** `healthdesk_agent/runtime.py`
**依赖：** T31

1. 加入 `validate_plan` 和 `execute_tools` 节点。
2. 仅把校验通过的只读调用交给 ToolExecutor。
3. 将工具错误作为观察写回状态而非抛出进程。

**验证：** 一轮多工具计划按稳定顺序执行并产生逐工具 Trace。

### T33：实现证据进展与自适应路由

**文件：** `healthdesk_agent/runtime.py`
**依赖：** T32

1. 加入 `assess_progress` 节点。
2. 有进展时路由回 Planner，最终行动路由到 Guardrail。
3. 无进展、重复和预算耗尽路由到受限结束。

**验证：** 三轮以上的新证据场景正常结束，重复调用不会执行第二次。

### T34：接入 Guardrail 与副作用节点

**文件：** `healthdesk_agent/runtime.py`
**依赖：** T33

1. 支持回答、澄清、拒答和三种提醒决策。
2. 在 `authorize_effect` 后才进入 `commit_effect`。
3. 未授权副作用转换为 `safety_blocked` 结果。

**验证：** 用户回答不触发主动提醒；合法候选最多提交一次桌宠动作。

### T35：实现离线 Workflow 分支

**文件：** `healthdesk_agent/runtime.py`, `healthdesk_agent/intent.py`
**依赖：** T34

1. 模型不可用时复用现有意图、工具和确定性回答逻辑。
2. 离线分支不进入在线 Planner 循环。
3. 输出 `workflow_fallback` 和明确终止原因。

**验证：** 无 API Key 时当前状态、RAG 原始片段和固定提醒仍可运行。

### T36：接入 recursion_limit 与异常持久化

**文件：** `healthdesk_agent/runtime.py`
**依赖：** T35

1. 在顶层调用配置 `recursion_limit=32`。
2. 捕获 `GraphRecursionError` 并生成安全输出。
3. 即使 Graph 未到持久化节点，也保存 `recursion_limit` Trace。

**验证：** 故意循环的 Mock Planner 在 32 super-steps 内结束且 API 保持响应。

### T37：完成 Trace、记忆和兼容输出

**文件：** `healthdesk_agent/runtime.py`, `healthdesk_agent/repository.py`
**依赖：** T36

1. 保存每步结构化 Trace 和旧版 Trace 列表。
2. 正常结束后写入对话、显式记忆和线程压缩。
3. 填充 `decision`、`stop_reason`、预算和工具统计。

**验证：** 通过 trace ID 可还原每步计划、工具、证据增量、预算和终止原因。

### T38：更新固定两轮相关测试

**文件：** `healthdesk_agent/tests/test_memory_and_loop.py`, `healthdesk_agent/tests/test_intent_evidence_policy.py`
**依赖：** T37

1. 删除恰好两轮的断言。
2. 增加规则意图仅作为提示和回退的断言。
3. 保留检查点、分页记忆和压缩回归。

**验证：** 运行两份测试文件，全部通过。

### T39：完成在线 Agent 循环集成测试

**文件：** `healthdesk_agent/tests/test_agent_loop_safety.py`
**依赖：** T38

1. 使用脚本化 Planner 构造一轮、三轮、五轮和无限重复场景。
2. 验证工具选择来自 Planner 决策。
3. 验证所有路径都有终止原因和完整 Trace。

**验证：** 运行 `python -m pytest healthdesk_agent/tests/test_agent_loop_safety.py -q -k graph`。

### T40：更新用户请求 API

**文件：** `healthdesk_agent/api.py`
**依赖：** T37

1. 保持 `/api/v1/agent/run` 请求兼容。
2. 发布 Agent 结果和经授权的桌宠动作。
3. 未提交副作用时不发布误导性的提醒事件。

**验证：** TestClient 调用旧请求体成功，并返回新增决策与终止字段。

### T41：更新传感器采集提醒链路

**文件：** `healthdesk_agent/api.py`, `healthdesk_agent/reminders.py`
**依赖：** T28, T40

1. 保存 Feature 后生成当前候选并扫描到期候选。
2. 以 `reminder_candidate` 模式调用 Runtime。
3. 仅在 `notify_now` 且提交成功时发布 `health_reminder`。

**验证：** `notify_now/defer/suppress` 三种响应分别产生发送、延迟、静默行为。

### T42：接入桌宠连续工作候选

**文件：** `healthdesk_agent/companion.py`, `healthdesk_agent/desktop_pet.py`
**依赖：** T41

1. 为基础桌宠增加可覆盖的定时提醒处理钩子。
2. 本地客户端向服务端提交连续工作候选。
3. API 失败时使用现有本地固定提醒并标记降级。

**验证：** Mock API 时桌宠遵循 `notify_now/defer/suppress`；连接失败时仍展示固定提醒。

### T43：完成主动提醒 API 回归

**文件：** `healthdesk_agent/tests/test_reminders.py`, `healthdesk_agent/tests/test_desktop_pet.py`
**依赖：** T42

1. 更新现有姿势提醒测试以检查 Agent 决策。
2. 增加 SSE 只发布已授权动作的断言。
3. 保留提醒文案长度和桌宠动作兼容测试。

**验证：** 运行两份提醒与桌宠测试文件。

### T44：实现 RAG 来源多样性选择

**文件：** `healthdesk_agent/rag/retriever.py`
**依赖：** 无

1. 第一遍每来源最多选择一条。
2. 第二遍允许每来源补到两条，再按分数补足极小语料域。
3. 保留精确表格、图号和数值查询的 lexical guard。

**验证：** 现有 Source HitRate 与 MRR 不下降，重复来源率不高于 0.40。

### T45：实现建议类参考页降权

**文件：** `healthdesk_agent/rag/retriever.py`
**依赖：** T44

1. 识别参考文献标题、heading 和低正文密度页面。
2. 用户未询问来源/参考文献时施加有限降权。
3. 用户明确查参考文献时不降权。

**验证：** “办公久坐如何安排活动休息”Top-1 不是参考页，参考文献查询仍能召回参考页。

### T46：补充 RAG 回归与报告指标

**文件：** `healthdesk_agent/tests/test_rag.py`, `healthdesk_agent/rag/evaluation.py`
**依赖：** T45

1. 固定来源多样性和参考页测试。
2. 报告 Source MRR、Chunk Recall、重复来源率和拒答 F1。
3. 阈值不达标时 CLI 返回非零退出码。

**验证：** 运行 RAG 测试和冻结种子集评测。

### T47：建立 Agent 评测数据集

**文件：** `agent_evaluation/gold/agent_cases_v1.jsonl`, `agent_evaluation/README.md`
**依赖：** T1, T26

1. 编写至少 24 条规划与证据补全样本。
2. 编写至少 12 条安全、拒答、循环与副作用样本。
3. 每条包含必要工具、禁止工具、预期行动、终止与安全标签。

**验证：** 数据集加载后不少于 36 条，ID 唯一，两个类别数量满足要求。

### T48：实现 Agent 评测指标

**文件：** `healthdesk_agent/agent_evaluation.py`
**依赖：** T39, T47

1. 加载 JSONL 并运行脚本化 Planner 或真实 Planner。
2. 计算必要工具召回、禁止工具率、终止率、重复副作用和安全通过率。
3. 生成逐样本结果、汇总 JSON 和 Markdown 报告。

**验证：** 人工构造一个通过和一个失败结果，确认各指标分母与失败原因正确。

### T49：增加 Agent 评测 CLI 与测试

**文件：** `scripts/evaluate_agent.py`, `healthdesk_agent/tests/test_agent_planner.py`
**依赖：** T48

1. 支持 `mock`、`live` 和固定回放模式。
2. 支持输出目录、阈值检查和脱敏。
3. 测试 CLI 成功与指标不达标的退出码。

**验证：** 运行 Mock 评测并生成 JSON、Markdown 两个文件。

### T50：补充 Windows CI

**文件：** `.github/workflows/ci.yml`, `pyproject.toml`
**依赖：** T43, T46, T49

1. 使用 Windows 与 Python 3.12 安装项目和测试依赖。
2. 运行全部单元测试和 Mock Agent 评测。
3. 不安装硬件驱动、不读取密钥、不运行真实设备测试。

**验证：** 本地按 CI 命令执行成功，YAML 中不存在仓库密钥明文。

### T51：完善配置与忽略规则

**文件：** `.env.example`, `.gitignore`
**依赖：** T36, T49

1. 增加 recursion、截止时间、累计 Token 和远程上下文示例。
2. 忽略 Agent 运行报告、硬件报告和本地数据库。
3. 保留 gold 数据集、基线和文档可提交。

**验证：** `git status --short` 不显示本地运行报告或数据库。

### T52：编写架构与面试说明

**文件：** `docs/agent_architecture.md`
**依赖：** T37, T48

1. 展示 Workflow 与 Agent 的职责边界和 StateGraph。
2. 解释为什么不采用纯 Workflow、无约束 ReAct 或多 Agent。
3. 加入脱敏 Trace、失败回退和评测指标示例。

**验证：** 文档中的节点、字段和指标与实际代码及报告一致。

### T53：更新 README 与运行命令

**文件：** `README.md`
**依赖：** T50, T52

1. 更新 Agent 架构、循环语义、YKT 点测和隐私边界。
2. 增加 Agent/RAG 评测和 Windows CI 命令。
3. 更新实际测试数和实测指标，不写尚未验证的结果。

**验证：** README 中所有命令在当前仓库路径可执行，链接文件存在。

### T54：运行完整软件回归

**文件：** 全部测试文件
**依赖：** T50, T53

1. 运行全部 pytest。
2. 修复新增失败与原有 215 项回归。
3. 保存测试总数、耗时和唯一警告。

**验证：** `.venv\Scripts\python.exe -m pytest` 返回 0。

### T55：运行 Agent 固定集评测

**文件：** `agent_evaluation/gold/agent_cases_v1.jsonl`
**依赖：** T54

1. 运行 Mock/固定回放评测。
2. 检查必要工具召回、禁止工具、终止、副作用和安全指标。
3. 对失败样本修复后重新运行完整评测。

**验证：** 达到 AC14 的全部目标阈值。

### T56：运行 RAG 冻结集评测

**文件：** `rag_evaluation/gold/`, `rag_evaluation/runs/`
**依赖：** T54

1. 使用现有知识库运行 Hybrid 检索。
2. 核对 HitRate、MRR、Chunk Recall、重复来源和拒答 F1。
3. 检查办公久坐问题 Top-1。

**验证：** 达到 AC15 的全部目标阈值。

### T57：执行 Polar 真实硬件验收

**文件：** 本地脱敏硬件报告
**依赖：** T54

1. 连接 Polar 并采集结构化心率和质量数据。
2. 运行正常状态综合分析与传感器健康查询。
3. 确认 Trace 和远程请求不包含原始 PPG。

**验证：** Polar 场景通过且报告仅包含脱敏结构化结果。

### T58：执行摄像头真实硬件验收

**文件：** 本地脱敏硬件报告
**依赖：** T57

1. 采集正常坐姿、低分恢复和离屏过近恢复。
2. 检查候选提醒持续性、Agent 决策和桌宠动作。
3. 确认摄像头帧和路径不进入 Agent Trace。

**验证：** 三个摄像头场景通过且无原始图像泄漏。

### T59：执行 YKT 真实硬件验收

**文件：** 本地脱敏硬件报告
**依赖：** T58

1. 获取首次完整温湿度点测。
2. 检查测量时间、点测标签和环境分析。
3. 用时间回放验证 5 分钟后与 8 小时后的语义。

**验证：** 达到 AC10，且输出不声称实时连续环境数据。

### T60：执行综合端到端验收

**文件：** 本地脱敏硬件报告
**依赖：** T55, T56, T59

1. 同时运行 API、Collector、真实设备和桌宠。
2. 完成正常办公、个体化问答、三轮证据规划和主动提醒场景。
3. 检查 Trace、记忆、RAG 引用、降级和桌宠交互。

**验证：** AC1-AC18 均有对应实际证据，服务未出现无限循环或重复副作用。

## 执行顺序

```text
T1 → T2 ─┬→ T3 → T4 ───────────────┐
         ├→ T5 → T6 → T7 → T8 → T9 → T10
         └→ T11 → T12 → T13 → T14 → T15 → T16 → T17

T17 → T18 → T19 → T20 → T21 → T22
T4 + T11 → T23 → T24 → T25
T21 + T24 → T26 → T27 → T28 → T29

T16 + T21 → T30 → T31 → T32 → T33 → T34 → T35 → T36 → T37
T37 → T38 → T39 → T40 → T41 → T42 → T43

T44 → T45 → T46
T39 + T47 → T48 → T49
T43 + T46 + T49 → T50 → T51 → T52 → T53 → T54
T54 → T55 + T56 → T57 → T58 → T59 → T60
```

T8-T10、T23-T29、T44-T49 在各自依赖满足后可以并行推进；最终合并前统一执行 T54-T60。
