# 博查搜索 MCP 提供方替换 Plan

## 依据与已核对合同

本设计基于已批准的 `spec.md`，并对博查官方仓库当前版本做了本地只读核对：

- 提供方包版本：`bocha-search-mcp 0.1.1`。
- 审阅源码提交：`5a29697fc2aa49435b7961e43ce0e65e2ecf8351`。
- Python 要求：`>=3.12`；当前电脑为 Python `3.12.6`。
- 官方锁文件使用 `mcp 1.6.0`；服务握手实际报告 `name=Bocha Search`、`version=1.6.0`。
- 允许工具：`bocha_web_search(query, freshness="noLimit", count=10)`。
- 拒绝工具：`bocha_ai_search`，即使服务发现清单中存在也不注册。
- 官方工具当前返回带 `Title / URL / Description / Published date / Site name` 标签的纯文本，而不是结构化 JSON。

由于服务握手版本来自其 MCP SDK 而非提供方包版本，部署时同时固定源码提交和官方锁文件；运行期再校验服务名称、握手版本、工具名称及参数结构。

## 架构概览

### 1. 独立安装与配置

博查 MCP 安装在 HealthDesk 主虚拟环境之外。安装说明固定官方源码提交，并要求使用仓库自带锁文件创建独立虚拟环境。HealthDesk 仍只读取用户本地的 `mcp_servers.json`，启动时不执行下载或升级。

示例配置将 Brave 条目替换为默认关闭的博查条目。标准输入输出进程直接使用博查独立环境中的 Python 解释器运行模块，配置只传递 `BOCHA_API_KEY` 变量名，不保存密钥值。

### 2. 身份、版本与白名单校验

连接初始化后，MCP 主机把服务实际名称、握手版本和发现工具交给桥接层。桥接层依次校验：

1. 服务名称等于配置中的审核名称 `Bocha Search`。
2. 握手版本等于审核版本 `1.6.0`。
3. 发现清单包含 `bocha_web_search`，其参数结构含必需的 `query` 及可选的 `freshness/count`。
4. 工具未声明破坏性行为，且配置只允许本地 `search_external_web`。

任一条件不满足时不注册工具，并在 MCP 状态中保留脱敏错误。

### 3. 参数名称、值与最小化

现有稳定参数合同保持不变：`query / max_results / language / freshness`。配置新增受限的参数值映射能力，先过滤允许外发的本地参数，再完成参数改名和值转换：

```text
query       -> query
max_results -> count
freshness.day   -> oneDay
freshness.week  -> oneWeek
freshness.month -> oneMonth
freshness.year  -> oneYear
```

`language` 不在博查绑定的允许外发参数中，因此始终丢弃。映射后继续使用服务发现到的 JSON Schema 做第二次校验，避免配置错误绕过远端合同。

### 4. 文本结果解析与规范化

`web_search_v1` 增加标签文本解析器，将每个以 `Title` 开始的结果块转换为统一字段：

```python
{
    "title": str,
    "snippet": str,
    "url": str,
    "source": str,
    "published_at": str | None,
}
```

原有结构化结果解析优先级保持最高；标签文本解析位于通用 URL 文本兜底之前。统一规范化仍执行 HTTP/HTTPS 校验、URL 去重、最多 10 条和总字符预算。

### 5. 上游错误识别与回退

博查 MCP 当前会把无效参数、缺少密钥、HTTP 错误和网络错误作为普通文本返回。工具绑定新增受限错误前缀清单。桥接层发现匹配前缀时，将结果转为统一的提供方调用失败，不把上游响应正文送入模型。

失败进入现有 `ToolObservation` 错误路径，Agent 返回“外部工具暂不可用”，桌宠输入恢复，本地功能继续运行。密钥、授权头、上游响应正文和 `log_id` 不进入回答或状态接口。

## 核心数据结构

### `McpServerConfig`

```python
class McpServerConfig(StrictModel):
    server_id: str
    display_name: str
    enabled: bool = False
    reviewed_server_name: str | None = None
    transport: McpTransportConfig
    tools: list[McpToolBinding]
```

`reviewed_server_name` 可选以兼容旧配置；博查示例必须填写。启用且填写后，连接名称不一致即拒绝注册。

### `McpToolBinding`

```python
class McpToolBinding(StrictModel):
    remote_name: str
    local_name: str
    capability: Literal["web_search", "weather", "generic_read_only"]
    effect: Literal["read_only"]
    argument_map: dict[str, str]
    argument_value_maps: dict[str, dict[str, str]] = {}
    allowed_argument_keys: list[str]
    error_text_prefixes: list[str] = []
    output_profile: Literal["web_search_v1", "weather_v1", "generic_json_v1"]
    timeout_seconds: float | None
    reviewed_server_version: str
```

约束：映射字段名继续满足工具命名规则；值映射、错误前缀和总数量均设上限；配置序列化不得出现密钥值。

### MCP 连接回调

```python
ConnectedCallback = Callable[
    [McpServerConfig, str, str | None, list[McpDiscoveredTool]],
    list[str],
]

def reconcile_server(
    server: McpServerConfig,
    server_name: str,
    server_version: str | None,
    discovered: list[McpDiscoveredTool],
) -> list[str]: ...
```

### 参数映射

```python
def _map_arguments(
    arguments: dict[str, Any],
    binding: McpToolBinding,
    remote_schema: dict[str, Any],
) -> dict[str, Any]: ...
```

处理顺序为：允许键过滤、名称映射、配置值映射、旧提供方兼容转换、远端字段过滤、远端 Schema 校验。

## 模块设计

### `healthdesk_agent/mcp/models.py`

**职责：** 增加审核服务名称、参数值映射和错误文本前缀配置；限制字段规模并保持旧配置兼容。

### `healthdesk_agent/mcp/client.py`

**职责：** 把握手获得的服务名称传给桥接回调；状态对象记录实际服务名称，但不记录环境变量值。

### `healthdesk_agent/mcp/bridge.py`

**职责：** 校验博查服务身份，按白名单过滤参数，完成通用值映射，识别配置批准的上游错误文本，并继续执行远端 Schema 校验。

### `healthdesk_agent/mcp/normalization.py`

**职责：** 解析博查标签文本，兼容结构化结果中的 `siteName/datePublished/summary` 别名，输出统一来源和可选发布时间。

### 示例与文档

**职责：** 将搜索示例、环境变量、安装步骤和真实服务烟测从 Brave 改为博查；记录提供方包版本、固定提交、独立环境和握手版本之间的区别。

### 测试

**职责：** 使用模拟 MCP 服务覆盖服务名称校验、参数值映射、语言字段丢弃、纯文本解析、错误文本回退、白名单拒绝和端到端联网搜索，不调用真实公网。

## 模块交互

```text
用户明确要求联网搜索
  -> Agent 选择 search_external_web
  -> 隐私门控删除个人健康信息
  -> MCP 桥接过滤 language
  -> max_results 改名为 count
  -> freshness 转为博查枚举值
  -> 远端 Schema 再校验
  -> bocha_web_search
  -> 标签文本解析与 URL 校验
  -> 统一 web_search_v1 结果
  -> Agent 基于来源生成回答与 Trace
```

异常路径：

```text
缺密钥 / 401 / 403 / 429 / 网络错误
  -> 博查返回错误文本
  -> 桥接按审核前缀识别
  -> 生成脱敏工具错误
  -> Agent 有界回退
  -> 本地健康与 RAG 保持可用
```

## 文件组织

```text
healthdesk_agent/
├── assets/mcp_servers.example.json     # 博查默认关闭示例
├── mcp/
│   ├── models.py                       # 新增审核名称和值映射合同
│   ├── client.py                       # 传递服务名称并更新状态
│   ├── bridge.py                       # 身份、参数和错误文本适配
│   └── normalization.py                # 博查文本结果解析
└── tests/
    ├── test_mcp_config.py              # 新配置字段边界
    ├── test_mcp_client.py              # 服务名称传递
    ├── test_mcp_bridge.py              # 参数与白名单
    ├── test_mcp_normalization.py       # 标签文本和字段别名
    └── test_mcp_runtime.py             # Agent 集成回归

.env.example                            # BOCHA_API_KEY 名称
README.md                               # 固定安装和配置说明
docs/specs/mcp-external-tools/          # 更新初始提供方与烟测项
docs/specs/mcp-bocha-search-provider/   # 本轮规格、计划、任务和验收
```

## 技术决策

| 决策点 | 选择 | 理由 |
|---|---|---|
| 搜索工具 | 仅 `bocha_web_search` | 通用网页结果已满足需求，避免增强搜索权限和模态卡扩大边界 |
| 部署方式 | 固定源码提交 + `uv sync --frozen` + 独立虚拟环境 | 官方未提供稳定 PyPI 安装入口，且握手版本不是提供方包版本 |
| 运行入口 | 独立环境 Python 执行 `-m bocha_search_mcp` | 不使用运行时 `uvx` 下载，不污染 HealthDesk 主环境 |
| 身份校验 | 服务名称 + 握手版本 + 工具名 + Schema | 单独校验 `1.6.0` 无法区分使用同版 MCP SDK 的其他服务 |
| 参数转换 | 配置驱动的通用值映射 | 避免在 Agent 或工具桥中写死博查枚举，同时可复用于后续提供方 |
| 语言参数 | 显式白名单丢弃 | 博查工具合同不接受语言字段，中文语义由查询文本表达 |
| 结果解析 | 结构化优先、标签文本次之、URL 兜底 | 兼容博查当前纯文本输出并保持其他提供方兼容性 |
| 错误处理 | 审核前缀识别后统一脱敏失败 | 博查把 HTTP 错误包装为普通文本，需要阻止错误正文进入模型 |
| 自动故障转移 | 不实现 | 遵守本轮 Spec 边界，避免同时注册重名搜索工具 |

## Spec 覆盖

| 需求 | 设计归属 |
|---|---|
| F1 | 独立安装与配置、示例与文档 |
| F2 | 身份、版本与白名单校验 |
| F3 | 参数名称、值与最小化 |
| F4 | 文本结果解析与规范化 |
| F5 | 独立配置、环境变量白名单 |
| F6 | 固定提交、锁文件和多因子身份校验 |
| F7 | 上游错误识别与回退 |
| F8 | 保持 `search_external_web` 与旧配置兼容 |
