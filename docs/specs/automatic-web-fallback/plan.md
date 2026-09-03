# 本地知识不足时自动联网检索 Plan

## 设计依据

本设计以已批准的 `spec.md` 为约束，复用现有 `IntentBundle → Agent Planner → PlanValidator → ToolExecutor → MCP → ToolObservation → Trace` 链路。自动联网只改变工具选择策略，不绕过现有工具白名单、隐私门、预算和结果规范化。

## 架构概览

### 1. 外部信息路由策略

新增确定性的 `ExternalRoutingPolicy`，根据当前消息和已解析意图生成外部路由决策：

- `weather`：天气问题，直接调用天气 MCP。
- `direct_web`：当前价格、汇率、新闻、赛事、交通、政策、营业状态、当日历法等强时效公开信息，直接调用网页搜索。
- `local_then_web`：本地健康知识可能覆盖的稳定问题，先查本地知识库，证据不足时允许联网补充。
- `none`：问候、陪伴聊天、写作类请求、用户画像确认、传感器状态、提醒设置和仅涉及本机状态的请求，不自动联网。

路由决策同时记录命中的时效线索、领域线索、是否允许本地失败后联网以及建议的搜索时间范围。天气优先级高于网页搜索，个人健康实时状态优先级高于公开时效词。

### 2. 本地证据门控

新增 `LocalEvidenceGate` 评估本地知识工具结果：

- 无检索结果、缺少可引用来源或最高相关度低于配置门槛时，判定为 `insufficient`。
- 命中数量和相关度明确充足时，判定为 `sufficient`，禁止额外联网。
- 处于边界区间时标记为 `review`，允许 Agent 根据证据缺口决定是否调用网页搜索。

该判断只评估知识检索结果，不把传感器暂时离线、画像未命中或普通聊天误认为联网理由。

### 3. Agent 循环集成

`parse_intent` 后保存外部路由决策。`agent_plan` 按以下顺序执行：

1. 天气和 `direct_web` 使用确定性快速路由，跳过无意义的本地检索和首次模型规划。
2. `local_then_web` 先执行本地知识检索。
3. 本地证据明确不足且尚未尝试网页搜索时，确定性追加一次 `search_external_web`。
4. 边界证据交给 Agent 复核；Agent 只能在路由策略已授权时请求网页搜索。
5. 一旦存在成功的外部证据，进入现有精简模型整理路径；模型失败时使用规范化结果生成简洁回退回答。

运行状态增加“已尝试自动联网”和“自动联网批次”标记。循环守卫禁止同一请求重复搜索，工具预算继续限制总调用次数和截止时间。

### 4. 隐私与授权

`PlanValidator` 接收本轮已解析意图和外部路由决策，不再仅凭工具名称授权。网页工具必须满足以下任一条件：

- 用户当前消息明确要求联网；
- 路由策略判定为强时效公开信息；
- 本地证据门已判定不足并允许自动补充；
- 边界证据经 Agent 复核后提出可审计的证据缺口。

实际执行前继续由 `ExternalToolPrivacyGuard` 做最终校验。查询只从当前消息构造；第一人称、具体生命体征、身份信息、本机路径和记忆内容必须删除或泛化。净化后无有效公开主题时阻止调用。

### 5. 外部错误分类

MCP 桥接层把脱敏后的失败归一为稳定类别：

- `not_configured`：服务或密钥未配置。
- `not_connected`：服务未连接或工具未注册。
- `quota_exhausted`：余额、套餐或调用额度不足。
- `rate_limited`：调用频率受限。
- `timeout`：调用超时。
- `provider_error`：供应商返回其他错误。
- `privacy_blocked`：本地隐私门拒绝外发。

回答只显示安全、可操作的原因，不展示密钥、授权头、完整上游响应或本机路径。错误类别和工具状态写入 Trace。

### 6. 回答与桌宠展示

网页结果继续由 `McpResultNormalizer` 转为统一标题、摘要、链接、发布时间和查询时间。DeepSeek 只接收规范化外部证据，负责综合而非补造事实。

桌宠对 `external_information`、`weather` 以及使用外部证据的健康知识回答显示最多三个来源。模型不可用时，界面显示本地生成的简洁摘要和来源，不显示 MCP Markdown 标题或分隔线。

## 核心数据结构

### `ExternalRouteDecision`

```python
class ExternalRouteDecision(StrictModel):
    mode: Literal["none", "weather", "direct_web", "local_then_web"]
    reason_code: str
    matched_cues: list[str] = []
    freshness: Literal["day", "week", "month", "year"] | None = None
    web_fallback_allowed: bool = False
```

该结构只描述授权边界和路由理由，不包含历史消息、记忆、传感器值或外部查询结果。

### `LocalEvidenceDecision`

```python
class LocalEvidenceDecision(StrictModel):
    status: Literal["not_applicable", "sufficient", "review", "insufficient"]
    reason_code: str
    hit_count: int = 0
    best_score: float | None = None
    citations_available: bool = False
```

### Agent 图状态扩展

```python
external_route: dict[str, Any]
local_evidence_decision: dict[str, Any]
automatic_web_attempted: bool
automatic_web_batches: int
```

这些字段进入结构化 Trace；查询正文仍按现有规则隐藏，避免在运行审计中重复保存外发文本。

### 外部失败类别

```python
ExternalFailureKind = Literal[
    "not_configured",
    "not_connected",
    "quota_exhausted",
    "rate_limited",
    "timeout",
    "provider_error",
    "privacy_blocked",
]
```

`ToolObservation.error_type` 保存稳定类别，`limitations` 只保存脱敏说明。

## 核心接口

### `ExternalRoutingPolicy`

```python
class ExternalRoutingPolicy:
    def decide(self, task: str, intent: IntentBundle) -> ExternalRouteDecision: ...
```

### `LocalEvidenceGate`

```python
class LocalEvidenceGate:
    def assess(self, knowledge_result: dict[str, Any] | None) -> LocalEvidenceDecision: ...
```

### `PlanValidator`

```python
def validate(
    self,
    decision: PlannerDecision,
    agent_input: AgentInput,
    *,
    intent: IntentBundle | None = None,
    external_route: ExternalRouteDecision | None = None,
    local_evidence: LocalEvidenceDecision | None = None,
) -> ValidationOutcome: ...
```

新增参数均可选，以保持现有调用和测试兼容；运行时传入本轮真实决策，网页搜索没有明确授权依据时继续拒绝。

## 模块交互

### 强时效公开信息

```text
当前消息
  -> 意图解析
  -> ExternalRoutingPolicy: direct_web
  -> 隐私门净化当前查询
  -> search_external_web（一次）
  -> MCP 结果规范化
  -> DeepSeek 综合并保留来源
  -> 桌宠展示
```

### 本地知识不足

```text
当前消息
  -> 意图解析: local_then_web
  -> search_health_knowledge
  -> LocalEvidenceGate
     -> sufficient: 本地回答并停止
     -> insufficient: 自动网页搜索一次
     -> review: Agent 判断证据缺口
  -> 隐私门
  -> MCP 搜索与结果规范化
  -> DeepSeek 综合并保留来源
```

### 异常路径

```text
配置缺失 / 未连接 / 额度不足 / 限流 / 超时 / 隐私拒绝
  -> 稳定错误类别
  -> 停止重复搜索
  -> 给出准确提示
  -> 本地健康与知识库能力继续可用
```

## 文件组织

```text
healthdesk_agent/
├── external_routing.py                 # 外部路由策略与本地证据门
├── intent.py                           # 时效公开信息与领域线索
├── schemas.py                          # 路由、证据和错误合同
├── runtime.py                          # 快速路由、自动回退及循环限制
├── agent_policy.py                     # 网页工具授权条件
├── agent_planner.py                    # 边界证据复核与外部结果整理约束
├── desktop_pet.py                      # 外部来源与失败提示展示
├── mcp/
│   ├── bridge.py                       # 供应商错误归类
│   └── privacy.py                      # 当前消息查询净化与最终拦截
└── tests/
    ├── test_external_routing.py         # 路由与证据门单元测试
    ├── test_intent_evidence_policy.py   # 时效意图回归
    ├── test_agent_planner.py            # Agent 复核和整理
    ├── test_mcp_privacy.py              # 自动外发隐私边界
    ├── test_mcp_runtime.py              # 自动联网循环集成
    ├── test_mcp_api_integration.py      # 错误分类与 API 回退
    └── test_desktop_pet.py              # 来源显示

README.md                                # 自动联网策略、隐私和失败说明
```

## 技术决策

| 决策点 | 选择 | 理由 |
|---|---|---|
| 强时效识别 | 确定性领域词与时间词组合 | 快速、可测试，避免模型遗漏明显实时问题 |
| 本地后联网 | 证据门先判断，边界情况交给 Agent | 兼顾速度、召回与语义判断能力 |
| 非健康事实问题 | 直接网页搜索 | 本地知识库限定为健康领域，先查本地没有收益 |
| 搜索次数 | 每轮最多一个搜索批次 | 控制等待、额度和循环风险 |
| 联网授权 | 路由策略授权 + 规划校验 + 执行前隐私门 | 保留双重校验并防止模型扩大外发范围 |
| 查询来源 | 仅当前消息 | 防止历史、画像和传感器信息隐式外泄 |
| 外部回答 | 规范化后由模型整理，失败时本地简洁回退 | 保证自然语言质量且不依赖模型始终可用 |
| 接口兼容 | 扩展内部状态，保持现有 API 和 MCP 工具名 | 降低桌宠和配置迁移成本 |

## Spec 覆盖

| Spec | 设计归属 |
|---|---|
| F1 | 外部信息路由策略、Agent 循环集成 |
| F2-F3 | `direct_web` 快速路由 |
| F4-F5 | `local_then_web` 与 `LocalEvidenceGate` |
| F6-F7 | 隐私与授权 |
| F8 | 回答与桌宠展示 |
| F9 | 外部错误分类 |
| F10 | Agent 图状态与循环守卫 |
| N1-N4 | 快速路由、Trace、接口兼容和白名单约束 |
