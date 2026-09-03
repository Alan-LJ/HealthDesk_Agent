# HealthDesk 受约束混合 Agent 优化 Plan

## 架构概览

采用“增量改造现有 `StateGraph`”方案，不使用通用的无约束 ReAct 模板，也不重写已有采集、RAG、记忆和桌宠模块。

```text
用户问题                         确定性候选提醒
   │                                  │
   └──────────────┬───────────────────┘
                  ▼
        prepare_context
  会话、记忆、活动状态、候选事件
                  ▼
          agent_plan（LLM）
  判断证据缺口并选择工具或最终行动
                  ▼
        validate_action
 Schema、工具白名单、隐私与权限校验
          │                  │
    调用只读工具          最终行动
          ▼                  ▼
      execute_tools       guardrail
          ▼                  │
     assess_progress          │
  新证据/重复/预算/错误       │
          │                  │
          └──继续规划─────────┘
                             ▼
                    authorize_effect
               冷却、幂等、候选资格校验
                             ▼
                 commit_effect / respond
                             ▼
                  memory + trace + END
```

架构分为四层：

1. **确定性数据与安全层**：保留 Collector、传感器质量判断、阈值、持续时间、YKT 点测语义、融合评估和提醒冷却。该层只生成可信结构化状态或候选提醒。
2. **Agent 决策层**：LLM 根据用户目标、记忆和已有证据动态选择工具、回答、澄清、拒答，或对候选提醒选择 `notify_now`、`defer`、`suppress`。现有规则意图解析仅作为提示和离线回退，不再直接决定在线工具计划。
3. **策略与副作用层**：模型只能提出行动。工具参数、隐私边界、提醒资格、冷却和幂等性由确定性节点校验；修改提醒策略和发送桌宠提醒必须通过授权后才能提交。
4. **持久化与评测层**：保留 SQLite 会话检查点、长期记忆和运行记录，扩展为逐步 Trace；固定回放数据与真实硬件共用相同输入契约，用于 Agent、RAG、安全和端到端评测。

Agent Loop 不设置固定业务轮数。循环由证据充分、最终行动、无新证据、重复调用、执行预算或 32 个 LangGraph super-steps 终止。模型不可用时走明确标记的确定性 Workflow 回退。

## 核心数据结构与接口

### AgentInput

- `mode`: `user_request | reminder_candidate`
- `task`、`user_id`、`thread_id`
- `knowledge_response_mode`
- 可选 `reminder_candidate`

### ReminderCandidate

- `candidate_id`、`kind`、`observed_at`、`expires_at`
- 结构化指标、阈值、持续时间和质量结论
- `cooldown_key`、候选优先级
- 只表示“具备提醒资格”，不等同于已经发送

### PlanningContext

- 当前任务与输入模式
- 精简后的会话、长期记忆和用户偏好
- 已取得的工具观察、证据状态和剩余预算
- 当前允许调用的工具清单
- 经过隐私裁剪后才能发送给远程模型

### PlannerDecision

- `action`: `call_tools | answer | clarify | refuse | notify_now | defer | suppress`
- `evidence_gaps`: 当前待解决的证据缺口
- `tool_calls`: 本轮零到多个 `PlannedToolCall`
- `response`: 回答或桌宠交互草稿
- `effect`: 可选副作用提案
- `rationale_summary`: 可审计的简短决策依据，不记录模型隐藏推理

### PlannedToolCall

- `call_id`、`name`、`arguments`
- `purpose`: 该调用要解决的证据缺口

### ToolDefinition

- 名称、说明、Pydantic 参数模型
- 执行函数、超时配置
- `read_only | side_effect` 分类
- 隐私级别和是否允许远程模型规划

### ToolObservation

- 工具名、参数摘要、状态和耗时
- 结构化结果及其证据标识
- 新鲜度、质量、限制和错误类型
- 原始健康数据不进入该结构

### EvidenceProgress

- 已满足项、缺失项、限制项
- 新证据数量及证据指纹
- `sufficient | limited | need_more | blocked`
- 可选终止原因，但不替 Agent 选择下一工具

### ExecutionBudget

- 开始时间、截止时间
- 单次与累计 Token 使用量
- LangGraph super-step 使用量
- 不包含固定 Agent 轮数上限

### EffectProposal

- `reminder_policy_update | proactive_notification`
- 幂等键、候选事件引用和结构化载荷
- 必须经确定性授权后才能提交

### AgentTraceEvent

- 顺序号、节点、时间、耗时
- 决策、工具调用、证据增量和预算
- 校验结果、副作用结果与终止原因

### 核心接口

```python
Planner.plan(context: PlanningContext) -> PlannerDecision
PlanValidator.validate(decision, state) -> ValidatedDecision
ToolExecutor.execute(calls, state) -> list[ToolObservation]
EvidencePolicy.assess(state, observations) -> EvidenceProgress
SideEffectController.authorize(effect, state) -> AuthorizationResult
SideEffectController.commit(effect, authorization) -> EffectResult
HealthSummaryService.query(query: HealthSummaryQuery) -> HealthSummaryResult
FallbackWorkflow.run(input: AgentInput) -> AgentRunResponse
TraceRecorder.append(event: AgentTraceEvent) -> None
```

### 兼容策略

- 保留现有 `HealthDeskRuntime.run()` 和 `AgentRunResponse` 主体契约。
- `IntentBundle` 保留为 Planner 提示和离线回退输入，不再决定在线工具顺序。
- `EvidenceReport` 扩展进度和终止信息。
- 删除 `max_tool_rounds`，同时移除 `tool_rounds <= 10`、`assessed_round <= 10` 等隐含限制。
- `set_reminder_policy` 从普通工具执行改为“模型提案 + 确定性授权提交”。
- API 可新增 `decision`、`stop_reason` 和预算统计字段，不删除现有字段。

## 模块设计与职责划分

### Graph Runtime

**职责：** 组装 LangGraph、管理状态转换、路由在线 Agent 与离线回退、传递运行预算。

**限制：** 不再包含具体工具选择规则，也不直接执行副作用。

**依赖：** Planner、Policy、ToolExecutor、Memory、TraceRecorder。

### Planner / Reasoner

**职责：**

- 将工具目录、任务、记忆和已有证据转换为严格的 `PlannerDecision`。
- 决定下一步调用工具还是回答、澄清、拒答或处理候选提醒。
- 保留现有回答润色和历史压缩能力。

**限制：**

- 不直接访问数据库、传感器或文件。
- 不执行工具和副作用。
- 输出必须通过 Pydantic Schema 校验。

### Agent Policy

包含纯确定性组件：

- `PlanValidator`：校验动作枚举、工具白名单、参数 Schema、隐私和副作用类型。
- `EvidencePolicy`：判断证据是否可用、是否新增、是否冲突或过期。
- `LoopGuard`：检测重复调用、无进展、超时、Token 超限和 super-step 上限。
- `SideEffectController`：执行授权、冷却、幂等和候选事件校验。
- `Guardrail`：过滤医疗诊断、无来源数值和不安全桌宠文案。

该模块不依赖 LLM，因此可独立单元测试。

### Semantic Tools

扩展现有工具注册表，为每个工具增加：

- 参数模型和结构化描述；
- 只读或副作用分类；
- 超时、隐私级别和结果摘要策略；
- 调用参数指纹和证据标识。

`set_reminder_policy` 不再由普通执行器直接提交。RAG、当前状态、历史指标、传感器健康和融合预测继续复用现有实现。

### Health Summary Service

从现有健康档案聚合逻辑中提取可查询服务：

- 支持日、周、月和指标筛选；
- 返回时间范围、覆盖率、趋势、质量和提醒统计；
- 限制返回条数，不加载完整原始事件；
- 同时供 Agent 工具和现有离线档案导出使用。

### Reminder Candidate Factory

扩展现有提醒监视器，统一生成以下确定性候选事件：

- 连续工作；
- 持续低坐姿评分；
- 持续离屏过近；
- 心率或环境关注项；
- 融合休息优先级。

候选生成只负责证明“可以考虑提醒”；Agent 决定立即提醒、延迟或静默。

### Environment Freshness Policy

建立唯一的环境新鲜度规则：

- YKT 首次完整温湿度作为点测记录；
- 点测记录八小时内可作为环境背景；
- 输出始终携带测量时间和 `point_measurement` 标记；
- 连续环境设备继续使用较短新鲜度窗口；
- Snapshot、融合、Agent 工具和提醒候选共用该策略。

### Repository / Trace

在现有 SQLite 仓储上增加：

- Agent 逐步 Trace 的结构化持久化；
- 副作用幂等记录和提醒决策历史；
- 按时间范围查询健康摘要所需的受限接口。

检查点数据库继续使用 `user_id + thread_id` 作为 LangGraph 线程标识。

### API / Desktop Pet

- 保持现有 Agent 请求与 SSE 接口兼容。
- 采集接口先保存数据和生成候选，再把候选交给 Agent。
- 只有 `notify_now` 且授权成功才发布桌宠提醒。
- `defer` 保存延迟计划，`suppress` 只保存决策记录。
- LLM 不可用时发布确定性回退文案并标记 Workflow 模式。

### Evaluation

新增 Agent 评测运行器和固定 JSONL 数据集：

- 统计必要工具召回、禁止工具调用、终止率、重复副作用和安全通过率；
- 支持 Mock Planner、固定传感器回放和真实硬件输入；
- 复用现有 RAG 评测并增加排序、重复来源和拒答指标；
- GitHub Actions 只运行软件回放和单元测试，真实硬件报告保留在本地。

依赖方向保持单向：

```text
API/Desktop Pet
      ↓
Runtime → Planner
      ↓
Policy → ToolExecutor
      ↓
Tools / Memory / Health Summary / RAG / Fusion
      ↓
Repository
```

## 模块交互与完整数据流

### 用户问题链路

```text
POST /api/v1/agent/run
  → 保存用户消息
  → 加载线程摘要、相关长期记忆和预算
  → Planner 识别证据缺口并选择行动
  → 校验 PlannerDecision
```

当行动为 `call_tools`：

1. 执行器按稳定顺序调用本轮只读工具。
2. 每个结果转换为 `ToolObservation`。
3. `EvidencePolicy` 计算新增证据、缺失项和限制。
4. 有新证据且预算充足时回到 Planner。
5. 重复调用、无新证据或预算耗尽时进入受限回答或安全回退。

当行动为 `answer | clarify | refuse`：

1. 校验证据是否支撑回答中的具体结论。
2. Guardrail 处理医疗边界、引用、数值来源和桌宠文案。
3. 保存回复、记忆、Trace 和检查点。
4. 返回兼容的 `AgentRunResponse`。

### 主动提醒链路

```text
真实硬件结构化数据
  → 保存 FeatureEnvelope
  → 确定性质量、阈值、持续性和冷却预检查
  → ReminderCandidate
  → Agent 根据活动状态、记忆、近期提醒和证据选择策略
```

- `notify_now`：授权成功后记录幂等键，再发布 `health_reminder` 和 `pet_action`。
- `defer`：保存 `defer_until`；后续传感器更新或桌宠定时检查时重新验证候选。
- `suppress`：不发布提醒，只保存原因和 Trace。
- 候选已经过期、恢复正常或进入冷却期时，即使模型请求通知也会被拒绝。
- 同一候选最多提交一次副作用。

桌宠连续工作提醒改为提交候选事件，由服务端验证 `continuous_work_sec` 和提醒策略；API 不可用时保留现有本地固定提醒作为降级。

### 历史与知识证据链路

Planner 按问题动态选择：

- 一般健康知识：仅调用本地 RAG。
- “我现在怎么样”：读取相关当前指标，不默认加载全部设备。
- “结合今天/本周”：调用健康摘要工具。
- 趋势或对比：调用受限指标历史。
- 需要引用：保留实际召回来源和页码。
- 需要视觉文档：先检索视觉资产，再决定是否执行描述或图表标定。

历史值始终标记时间范围，不得转换成当前状态。

### YKT 点测链路

```text
YKT 首次完整温度+湿度
  → 保存 point_measurement
  → 统一新鲜度策略
  → Snapshot / Fusion / Agent Tool
```

五分钟后仍可作为八小时内的环境背景，但输出必须包含测量时间和点测标签；超过八小时后只进入历史摘要，不参与当前判断或候选提醒。

### 在线失败与离线回退

- 启动时没有 LLM：直接进入确定性 Workflow。
- Planner 超时、格式持续非法或远程请求失败：停止 Agent 循环，使用已验证证据生成受限结果。
- RAG 或单个工具失败：作为错误观察返回 Planner；有替代证据时可继续规划。
- LangGraph 达到 32 个 super-steps：捕获 `GraphRecursionError`，持久化 `recursion_limit` Trace 并安全返回。
- 所有回退结果明确标记 `workflow_fallback`，不宣称为模型自主决策。

LangGraph 调用配置：

```python
{
    "configurable": {"thread_id": "<user_id>:<thread_id>"},
    "recursion_limit": 32,
}
```

### 循环终止

正常终止原因：

- `answered`
- `clarification_requested`
- `refused`
- `notified`
- `deferred`
- `suppressed`

保护性终止原因：

- `no_progress`
- `duplicate_action`
- `budget_exhausted`
- `tool_unavailable`
- `model_unavailable`
- `recursion_limit`
- `safety_blocked`

无论以哪种原因结束，都必须经过 Guardrail、Trace 持久化和兼容输出组装。

## 文件组织

```text
healthdesk_agent/
├── runtime.py                 # 修改：新 StateGraph 与兼容运行入口
├── schemas.py                 # 修改：Agent 状态、决策、预算、Trace 模型
├── agent_planner.py           # 新增：OpenAI-compatible 结构化 Planner
├── agent_policy.py            # 新增：校验、循环保护、授权与 Guardrail
├── tools.py                   # 修改：工具 Schema、分类和执行器
├── health_summary.py          # 新增：日/周/月健康摘要查询
├── health_archive.py          # 修改：复用摘要聚合逻辑
├── environment_policy.py      # 新增：YKT 点测与连续设备新鲜度
├── reminders.py               # 修改：统一候选事件与持续状态机
├── repository.py              # 修改：Trace、幂等和提醒决策持久化
├── reasoner.py                # 修改：共享 JSON 调用与回答生成
├── api.py                     # 修改：候选提醒、Agent 决策和 SSE 提交
├── agent_evaluation.py        # 新增：Agent 指标计算与报告
└── tests/
    ├── test_agent_planner.py
    ├── test_agent_loop_safety.py
    ├── test_reminder_decisions.py
    ├── test_health_summary_tool.py
    └── test_environment_policy.py

agent_evaluation/
├── gold/agent_cases_v1.jsonl  # 至少 36 条固定样本
└── README.md

scripts/
└── evaluate_agent.py

.github/workflows/
└── ci.yml                     # Windows + Python 3.12

docs/
└── agent_architecture.md      # 架构、边界、Trace 示例与面试说明
```

同时定向修改 RAG 排序与现有相关测试，不重建知识库架构。

## 技术决策

| 决策点 | 选择 | 理由 |
|---|---|---|
| LangGraph 用法 | 自定义低层 `StateGraph` | 保留现有状态、检查点、离线回退和安全节点 |
| Agent 定义 | 模型决定证据缺口、工具和终止行动 | 能清楚区别于预设工具顺序的 Workflow |
| Planner 输出 | JSON + Pydantic 严格校验 | OpenAI-compatible 模型通用，便于 Mock 和评测 |
| 工具执行 | 自定义执行器 | 现有工具不是标准 LangChain Tool，且需要隐私、幂等和副作用隔离 |
| 多工具调用 | 单轮可规划多个，只读工具按稳定顺序执行 | 保持可审计性并避免共享 SQLite 并发问题 |
| EvidencePolicy | 只验证证据，不替 Planner 指定下一工具 | 保留 Agent 的动态规划价值 |
| 循环限制 | 无固定业务轮数 | 通过进展、重复、时间、Token 和 32 super-steps 终止 |
| 用户请求预算 | 30 秒、单次输入 12K、累计 Token 默认 48K | 满足响应时间并允许超过两轮 |
| 主动提醒预算 | 15 秒、单次输入 12K、累计 Token 默认 24K | 超时立即使用确定性提醒回退 |
| 副作用 | 模型提案，SQLite 幂等授权后提交 | 防止重复提醒和越权配置修改 |
| 健康摘要 | 从受限数据库查询按需聚合 | 不依赖预先导出的文件，也不加载完整原始记录 |
| YKT | 统一点测策略，当前背景有效期八小时 | 消除现有五分钟与八小时语义冲突 |
| RAG 优化 | 保留 FTS5 + Dense + RRF，增加来源多样性和参考页降权 | 以最小改动满足当前回归指标 |
| 模型不可用 | 明确的确定性 Workflow 分支 | 保证本地功能可用，不伪装 Agent 决策 |
| CI | Windows Python 3.12 软件回放 | 与本地目标平台一致，硬件不进入 CI |

RAG 排序采用两阶段来源选择：第一遍优先每来源一条，第二遍允许补到每来源两条；除非用户明确查询参考文献，否则参考页不得成为建议类问题 Top-1。

## 需求覆盖

| Spec 需求 | 设计归属 |
|---|---|
| F1 | 隐私过滤、工具结果摘要 |
| F2-F4 | Planner、StateGraph、EvidencePolicy、LoopGuard |
| F5 | RAG 工具、引用校验和回答 Guardrail |
| F6 | Health Summary Service |
| F7-F8 | Reminder Candidate、SideEffectController |
| F9 | Environment Freshness Policy |
| F10 | Fallback Workflow |
| F11 | AgentTraceEvent 与 Repository |
| F12 | Agent Evaluation、回放数据与硬件报告 |
