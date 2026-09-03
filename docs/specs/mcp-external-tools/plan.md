# MCP 外部工具接入 Plan

## 设计依据

本设计以已批准的 `spec.md` 为约束，并复用现有 `ToolRegistry → Planner → PlanValidator → ToolExecutor → ToolObservation → Trace` 链路。MCP 只作为新的工具来源，不绕过现有规划、预算、安全校验和回答生成。

协议客户端采用官方 [Model Context Protocol Python SDK](https://github.com/modelcontextprotocol/python-sdk)。首批示例服务选择：

- 搜索：[博查搜索 MCP](https://github.com/Bocha-Labs/bocha-search-mcp)，固定源码提交 `5a29697fc2aa49435b7961e43ce0e65e2ecf8351` 和官方锁文件，只允许 `bocha_web_search`，密钥从 `BOCHA_API_KEY` 读取；其握手版本为 `1.6.0`。
- 天气：[Weather MCP Server](https://github.com/weather-mcp/weather-mcp)，固定审阅版本 `1.25.14`，只允许 `get_weather_summary`，默认不需要密钥并支持全球地点。

示例配置默认关闭，且只引用已经由用户单独安装的固定版本入口。HealthDesk 不使用 `npx -y`、不在启动时下载第三方服务，也不自动信任注册表内容。

## 架构概览

### 1. 配置层

`McpConfigLoader` 从本机持久配置读取服务定义。默认路径位于用户本地应用数据目录，可通过 `HDA_MCP_CONFIG` 覆盖。配置只保存服务地址、进程入口、工具绑定和环境变量名称，不保存密钥值。

配置加载后先完成严格结构校验，再完成安全校验：版本必须受支持、服务编号和本地工具名必须唯一、标准输入输出命令不得经过 Shell、HTTP 地址必须固定在配置中、所有绑定必须显式声明为只读。

### 2. MCP 运行层

`McpHost` 在独立后台线程中持有一个异步事件循环。每个服务由独立 `McpConnection` 管理，连接、初始化、工具发现和调用都在该事件循环中执行。这样可以让官方 SDK 的异步会话长期存活，同时保持现有同步 LangGraph 节点和 `ToolExecutor` 接口稳定。

标准输入输出连接使用 SDK 的进程传输；可流式 HTTP 连接使用 SDK 的 HTTP 传输和独立 HTTP 客户端。会话由异步上下文栈统一关闭，不跨事件循环使用。

### 3. 工具桥接层

`McpToolBridge` 将“配置中批准的绑定”与“服务实际发现的工具”做交集。只有名称匹配、参数结构有效、安全检查通过且本地名称无冲突的工具，才转换为现有 `ToolDefinition` 并注册到 `ToolRegistry`。

服务断开时立即撤销该服务注册的工具；后台监督任务按有界退避重新连接。重连只恢复配置中原有白名单，不接受服务端新出现的工具。

### 4. 参数与隐私层

`ExternalToolPrivacyGuard` 在 MCP 调用前执行第二道确定性检查。它只接收当前用户任务、已解析意图、工具定义和本次参数，不接收召回记忆、传感器快照或数据库对象。

搜索和天气使用稳定的本地参数合同，再映射为远端参数：

- 搜索只允许查询文本、结果数量、语言和时间范围。
- 天气只允许当前消息明确提供的地点、日期范围和单位。
- 搜索查询中的第一人称健康描述、传感器数值和用户画像内容会被改写为不含个人信息的通用主题；无法安全改写时阻止调用。
- 天气地点不得从长期记忆或隐藏配置中补全；当前消息没有明确地点时由 Agent 澄清。
- 通用 MCP 工具只能使用配置中批准的参数键，并再次按发现到的参数结构校验。

### 5. 结果规范化层

`McpResultNormalizer` 优先读取结构化结果，其次读取文字内容。图片、音频、嵌入资源、二进制数据和未知内容类型不进入模型上下文，只记录被忽略的限制原因。

内置三个输出配置：

- `web_search_v1`：转换为标题、摘要、链接、来源和获取时间，最多 10 条。
- `weather_v1`：转换为解析地点、天气摘要、温度、湿度、风力、预报区间、来源和更新时间。
- `generic_json_v1`：递归裁剪只读结构化数据，限制深度、条目数和总字符数。

规范化结果进入现有 `ToolObservation`。证据编号继续由调用参数摘要和规范化结果摘要生成，外部链接进入最终回答的 `sources`。

### 6. Agent 与 API 集成层

现有规划器增加“实时公开信息”和“室外天气”语义约束。工具目录会标记工具来源、能力类型和外部隐私级别。模型可以选择已注册 MCP 工具，但不能构造服务地址、远端工具名或认证信息。

新增 MCP 状态接口，返回总开关、配置路径是否存在、服务状态、连接方式、允许工具、已注册本地工具、最近错误和更新时间。API 响应、日志和 Trace 都只显示环境变量名称，不显示值。

桌宠仍只调用本地 Agent API。它不持有 MCP 会话或外部密钥，也不需要新的网络实现；当回答使用 MCP 时，现有聊天结果显示外部来源链接和简短限制说明。

## 核心数据结构

### `McpHostConfig`

```python
class McpHostConfig(StrictModel):
    version: Literal[1]
    enabled: bool = False
    connect_timeout_seconds: float = 5.0
    default_call_timeout_seconds: float = 15.0
    max_result_chars: int = 12_000
    reconnect_min_seconds: float = 5.0
    reconnect_max_seconds: float = 60.0
    servers: list[McpServerConfig]
```

约束：最多 8 个服务；调用超时限制在 1～30 秒；结果上限限制在 1,000～30,000 字符；退避参数必须单调且有界。

### `StdioTransportConfig`

```python
class StdioTransportConfig(StrictModel):
    type: Literal["stdio"]
    command: str
    args: list[str] = []
    cwd: str | None = None
    env_passthrough: list[str] = []
```

`command` 直接交给进程创建接口，不经过 Shell；`env_passthrough` 只声明允许传给子进程的环境变量名称。

### `StreamableHttpTransportConfig`

```python
class StreamableHttpTransportConfig(StrictModel):
    type: Literal["streamable_http"]
    url: str
    headers_from_env: dict[str, str] = {}
```

`headers_from_env` 的键是请求头名称，值是本机环境变量名称。状态和错误输出只保留环境变量名称。

### `McpServerConfig`

```python
class McpServerConfig(StrictModel):
    server_id: str
    display_name: str
    enabled: bool = False
    transport: StdioTransportConfig | StreamableHttpTransportConfig
    tools: list[McpToolBinding]
```

`server_id` 只允许小写字母、数字、短横线和下划线，且全局唯一。

### `McpToolBinding`

```python
class McpToolBinding(StrictModel):
    remote_name: str
    local_name: str
    capability: Literal["web_search", "weather", "generic_read_only"]
    effect: Literal["read_only"]
    argument_map: dict[str, str] = {}
    allowed_argument_keys: list[str] = []
    output_profile: Literal["web_search_v1", "weather_v1", "generic_json_v1"]
    timeout_seconds: float | None = None
    reviewed_server_version: str
```

`local_name` 采用现有工具命名约束并全局唯一。配置版本与服务报告版本不一致时，工具保持不可用并提示重新审阅，避免静默接受变化后的远端实现。

### 稳定参数合同

```python
class ExternalWebSearchArguments(StrictModel):
    query: str = Field(min_length=2, max_length=400)
    max_results: int = Field(default=5, ge=1, le=10)
    language: str = Field(default="zh", max_length=16)
    freshness: Literal["day", "week", "month", "year"] | None = None


class ExternalWeatherArguments(StrictModel):
    location: str = Field(min_length=1, max_length=120)
    days: int = Field(default=1, ge=1, le=7)
    units: Literal["metric", "imperial"] = "metric"
```

### `McpServiceStatus`

```python
class McpServiceStatus(StrictModel):
    server_id: str
    display_name: str
    transport: Literal["stdio", "streamable_http"]
    status: Literal["disabled", "connecting", "ready", "degraded", "stopped"]
    configured_tools: list[str]
    registered_tools: list[str]
    server_version: str | None
    last_error_type: str | None
    last_error: str | None
    updated_at: datetime
```

错误文本先脱敏并限制长度。状态响应不返回命令环境、请求头值或完整远端响应。

### `ToolDefinition` 扩展

现有结构增加：

```python
origin: Literal["local", "mcp"] = "local"
capability: str | None = None
arguments_schema: dict[str, Any] | None = None
argument_validator: Callable[[dict[str, Any]], dict[str, Any]] | None = None
metadata: dict[str, str] = field(default_factory=dict)
privacy: Literal["structured_local", "knowledge_asset", "external_public"]
```

本地工具继续使用 Pydantic 参数模型。通用 MCP 工具使用发现到的 JSON Schema 与 `jsonschema` 校验；现有调用方无需改变注册方式。

## 核心接口

### `McpConfigLoader`

```python
class McpConfigLoader:
    def load(self) -> McpHostConfig: ...
    def validate_environment(self, config: McpHostConfig) -> list[ConfigIssue]: ...
    def describe_path(self) -> str: ...
```

配置缺失返回禁用配置，不抛出启动异常；文件存在但格式错误时记录具体问题并保持 MCP 禁用。

### `McpHost`

```python
class McpHost:
    def start(self) -> None: ...
    def wait_until_settled(self, timeout: float) -> bool: ...
    def call_tool(
        self,
        server_id: str,
        remote_name: str,
        arguments: dict[str, Any],
        timeout_seconds: float,
    ) -> McpRawResult: ...
    def status(self) -> McpHostStatus: ...
    def close(self) -> None: ...
```

`start` 只启动后台监督线程，不阻塞 FastAPI 健康端点。`call_tool` 使用线程安全 Future 把同步调用提交到 MCP 事件循环，并在超时后取消对应任务。

### `McpToolBridge`

```python
class McpToolBridge:
    async def reconcile_server(
        self,
        server: McpServerConfig,
        discovered: list[McpDiscoveredTool],
    ) -> list[str]: ...
    def dispose_server(self, server_id: str) -> None: ...
    def dispose_all(self) -> None: ...
```

每次连接成功后重新做白名单交集和版本校验。注册 disposer 按服务保存，断线或关闭时可原子撤销。

### `ExternalToolPrivacyGuard`

```python
class ExternalToolPrivacyGuard:
    def authorize(
        self,
        definition: ToolDefinition,
        arguments: dict[str, Any],
        agent_input: AgentInput,
        intent: IntentBundle,
    ) -> ExternalCallDecision: ...
```

返回允许、净化后参数、阻止原因和审计标签。该接口在规划校验和实际执行前分别调用一次；执行阶段的结果具有最终效力。

### `McpResultNormalizer`

```python
class McpResultNormalizer:
    def normalize(
        self,
        raw: McpRawResult,
        binding: McpToolBinding,
        called_at: datetime,
    ) -> NormalizedExternalResult: ...
```

归一化器不执行网络请求，不读取本地数据库，仅处理 MCP 返回值。

## 模块设计

### `healthdesk_agent/mcp/config.py`

**职责：** 配置模型、路径选择、JSON 读取、版本校验、环境变量名称检查和脱敏问题报告。

**依赖：** Pydantic、`pet_environment.read_environment_variable`。

### `healthdesk_agent/mcp/client.py`

**职责：** 后台事件循环、标准输入输出和可流式 HTTP 连接、SDK 会话生命周期、发现、调用、超时、重连和状态快照。

**依赖：** 官方 `mcp` Python SDK、`asyncio`、`httpx`。

### `healthdesk_agent/mcp/bridge.py`

**职责：** 将服务工具与白名单绑定做交集，生成 `ToolDefinition`，完成参数映射，注册和撤销工具。

**依赖：** `McpHost`、`ToolRegistry`、参数模型、结果规范化器。

### `healthdesk_agent/mcp/privacy.py`

**职责：** 外部参数最小化、个人健康信息检测、通用化改写、地点来源检查和阻止理由生成。

**依赖：** 当前 `AgentInput` 和 `IntentBundle`；禁止依赖 Repository、Memory 或传感器服务。

### `healthdesk_agent/mcp/normalization.py`

**职责：** 提取结构化内容、丢弃不支持内容、搜索和天气适配、递归裁剪、URL 校验、来源与更新时间生成。

### `healthdesk_agent/mcp/models.py`

**职责：** MCP 配置、发现结果、调用结果、状态和隐私决策的 Pydantic 合同。

### 现有模块改动

#### `healthdesk_agent/tools.py`

- 扩展 `ToolDefinition` 的来源、能力、参数结构与验证器。
- `ToolExecutor.execute` 接收当前 `AgentInput` 和 `IntentBundle`，对 `external_public` 工具执行隐私门控。
- 工具超时由 MCP Host 真正中止，而不是只在调用完成后标记超时。
- `ToolRegistry` 增加按能力查询和带来源的清单能力。

#### `healthdesk_agent/schemas.py`

- 增加 `external_search` 与 `weather_query` 意图。
- 最终任务类型增加 `external_information` 与 `weather`。
- `ToolObservation` 增加工具来源和外部服务编号等有界审计字段。

#### `healthdesk_agent/intent.py`

- 增加“天气、气温预报、下雨”和“联网搜索、最新、近期公开信息”等确定性线索。
- 天气线索不得误判为本地环境温度查询；“办公室温度”继续使用本地传感器。
- 只有明确联网线索才允许离线规划器选择搜索工具；普通稳定知识仍优先本地 RAG。

#### `healthdesk_agent/agent_planner.py`

- 把外部公开信息工具加入适用的知识工具集合，但与本地健康 RAG 分组展示。
- 提示模型仅为实时公开信息调用 MCP，不得把召回记忆或传感器值写入参数。
- 要求外部回答引用规范化结果中的链接和更新时间。

#### `healthdesk_agent/agent_policy.py`

- 校验 MCP 工具仍为只读、来源已注册、能力与当前意图相符。
- 未批准、已断线或隐私门控失败的调用返回稳定拒绝码。

#### `healthdesk_agent/runtime.py`

- 在线工具执行把当前请求与意图传给 `ToolExecutor`。
- 离线规划器只在明确天气或联网搜索意图下，通过注册表的能力索引选择可用工具；不可用时直接给出限制说明。
- Trace 的工具事件增加 `origin=mcp`、服务编号、远端工具名和脱敏错误类型。
- 最终回答合并外部来源，不把外部工具结果传给长期记忆提取器。

#### `healthdesk_agent/api.py`

- `HealthDeskService` 创建 MCP 配置、Host 和 Bridge。
- FastAPI 生命周期启动后台 Host；关闭顺序为 MCP Bridge → MCP Host → Runtime → Knowledge → Repository。
- 新增 `GET /api/v1/mcp/status`。
- 根能力清单增加 `mcp_external_tools`，但只有状态为可用时才标记已连接。

#### 桌宠

`desktop_pet.py` 不创建 MCP 连接。聊天继续调用 Agent API；最终回答中的 HTTP/HTTPS 来源按现有文本方式展示。后续若增加 MCP 配置界面，应作为独立功能重新走 Spec。

## 模块交互

### 启动与发现

```text
FastAPI lifespan
  → McpConfigLoader.load
  → McpHost.start（立即返回）
  → 后台为每个启用服务创建连接
  → session.initialize
  → session.list_tools
  → McpToolBridge.reconcile_server
  → ToolRegistry.register
```

失败服务进入 `degraded`，健康端点和本地 Agent 不受影响。后台监督任务等待有界退避后重连。

### 用户天气问题

```text
桌宠：“今天西安天气怎么样？”
  → Agent API
  → parse_intent = weather_query
  → Planner 选择 get_external_weather
  → PlanValidator 校验只读与意图匹配
  → ExternalToolPrivacyGuard 校验地点来自当前消息
  → ToolExecutor
  → McpHost.call_tool
  → 远端 get_weather_summary(city_name="西安")
  → McpResultNormalizer.weather_v1
  → ToolObservation + Trace
  → Planner 生成带来源和更新时间的回答
  → Guardrail
  → 桌宠显示
```

### 联网搜索问题

```text
桌宠：“联网查一下这个月公开发布的相关信息”
  → external_search 意图
  → Planner 选择 search_external_web
  → 隐私门控将查询限制为当前消息中的公开主题
  → 博查 MCP 的 bocha_web_search
  → web_search_v1 最多保留 10 条
  → 回答引用原始链接
```

### 服务断线

```text
MCP 会话异常
  → 状态改为 degraded
  → 撤销该服务所有 ToolDefinition
  → 当前调用返回受控 error/timeout observation
  → Agent 说明外部工具暂不可用
  → 后台有界退避重连
```

## 文件组织

```text
healthdesk_agent/
├── mcp/
│   ├── __init__.py
│   ├── models.py              # 配置、状态、调用和隐私合同
│   ├── config.py              # 本机配置加载与校验
│   ├── client.py              # SDK 会话、传输、事件循环和重连
│   ├── bridge.py              # MCP 工具到 ToolRegistry 的桥接
│   ├── privacy.py             # 外部参数隐私门控
│   └── normalization.py       # 搜索、天气和通用结果规范化
├── tools.py                   # 动态参数验证、来源和能力索引
├── schemas.py                 # 外部信息意图与观察字段
├── intent.py                  # 搜索、天气语义解析
├── agent_planner.py           # MCP 选择约束
├── agent_policy.py            # 只读与意图校验
├── runtime.py                 # 执行、Trace、离线回退和来源合并
├── api.py                     # 生命周期与状态接口
└── assets/
    └── mcp_servers.example.json

healthdesk_agent/tests/
├── fixtures/
│   └── mcp_test_server.py     # 可控的 stdio/HTTP 测试服务
├── test_mcp_config.py
├── test_mcp_client.py
├── test_mcp_bridge.py
├── test_mcp_privacy.py
├── test_mcp_normalization.py
└── test_mcp_runtime.py

scripts/
└── check_mcp_config.py        # 脱敏配置与连接检查

docs/specs/mcp-external-tools/
├── spec.md
├── plan.md
├── task.md
└── checklist.md
```

同时修改 `pyproject.toml`、`requirements.txt`、`.env.example`、`.gitignore`、`README.md` 和包资源清单。

## 配置示例原则

示例文件包含两个默认关闭的服务：

1. 博查搜索只绑定 `bocha_web_search → search_external_web`，使用 `web_search_v1`，传递 `BOCHA_API_KEY` 环境变量，并校验服务名称 `Bocha Search` 与握手版本 `1.6.0`。
2. 全球天气只绑定 `get_weather_summary → get_external_weather`，使用 `weather_v1`，不开放保存地点、删除地点、图像、历史或灾害工具。

示例只展示字段格式并保持服务关闭；用户启用前必须填写本机已安装服务的绝对入口。示例不使用自动下载命令，真实本机配置默认加入 `.gitignore`。

## 技术决策

| 决策点 | 选择 | 理由 |
|---|---|---|
| MCP SDK | 官方 Python SDK `mcp>=1.12,<2` | 原生支持初始化、工具发现、调用、标准输入输出和可流式 HTTP，避免自行实现协议 |
| JSON Schema 校验 | `jsonschema>=4.23,<5` | MCP 工具参数由 JSON Schema 描述，不能可靠地全部转换为静态 Pydantic 类型 |
| 异步集成 | 独立事件循环线程 + 同步桥接 | 官方会话必须留在同一事件循环；现有 LangGraph 工具节点保持同步且已在线程池运行 |
| 注册方式 | 动态注入现有 `ToolRegistry` | 复用白名单、预算、Trace、循环终止和测试体系，不建立第二套工具执行器 |
| 工具授权 | 配置白名单与发现结果取交集 | 远端新增工具不会自动进入 Agent，服务端变化不能扩大权限 |
| 工具效果 | 首版只读 | 写操作需要用户确认、幂等与副作用授权，超出本轮范围 |
| 服务版本 | 绑定中记录固定审阅版本 | 防止第三方工具参数或语义升级后静默继续调用 |
| 外部服务安装 | 用户单独安装固定版本 | 遵守“不自动安装或下载 MCP 服务”的 Spec 边界 |
| 初始搜索服务 | 博查搜索 MCP | 中文搜索适配较好；固定源码与锁文件，只开放网页搜索并解析带标签的文本结果 |
| 初始天气服务 | Weather MCP 的全球摘要工具 | 无必需密钥、支持中国城市和全球地点；只开放一站式天气摘要 |
| 结果处理 | 结构化优先、文本兜底、丢弃二进制 | 控制上下文体积，避免图片或调试输出污染模型输入 |
| 隐私控制 | 规划校验 + 执行前门控 | 模型决策不能单独授予外发权限，最终调用参数由确定性规则约束 |
| 启动行为 | 后台连接、失败隔离 | 外部服务故障不能阻塞 `/health`、桌宠或本地健康功能 |
| 重试策略 | 后台有界退避，单次请求不重试 | 避免桌宠卡顿、重复调用和外部服务雪崩 |
| 配置热更新 | 首版不支持 | 启动时加载更容易审计；热更新留给后续独立功能 |

## Spec 覆盖检查

| Spec | 设计归属 |
|---|---|
| F1 | 配置层、两种传输配置 |
| F2 | MCP 运行层、连接监督和能力发现 |
| F3 | 工具桥接层、版本校验和白名单交集 |
| F4 | Agent 集成、意图与规划约束 |
| F5 | 搜索参数合同与 `web_search_v1` |
| F6 | 天气参数合同与 `weather_v1` |
| F7 | `ExternalToolPrivacyGuard` 与执行前双重门控 |
| F8 | `McpResultNormalizer` 与输出上限 |
| F9 | 真正超时、撤销工具、受控错误和后台重连 |
| F10 | 状态接口、来源字段和现有 Trace |

所有功能需求均已有负责模块和可观察输出；没有引入写工具、自动安装、资源、提示模板或图形化配置等 Spec 明确排除的内容。
