# MCP 外部工具接入 Tasks

## 文件清单

| 操作 | 文件 | 职责 |
|---|---|---|
| 新建 | `healthdesk_agent/mcp/__init__.py` | MCP 子系统公开入口 |
| 新建 | `healthdesk_agent/mcp/models.py` | 配置、状态、调用、隐私和规范化合同 |
| 新建 | `healthdesk_agent/mcp/config.py` | 本机配置加载、环境检查和脱敏错误 |
| 新建 | `healthdesk_agent/mcp/client.py` | 事件循环线程、传输、会话、调用和重连 |
| 新建 | `healthdesk_agent/mcp/bridge.py` | 发现工具与现有工具注册表的桥接 |
| 新建 | `healthdesk_agent/mcp/privacy.py` | 外部工具参数隐私门控 |
| 新建 | `healthdesk_agent/mcp/normalization.py` | 搜索、天气和通用结果规范化 |
| 新建 | `healthdesk_agent/assets/mcp_servers.example.json` | 默认关闭的搜索与天气配置示例 |
| 新建 | `scripts/check_mcp_config.py` | 脱敏配置和连接检查入口 |
| 新建 | `healthdesk_agent/tests/fixtures/mcp_test_server.py` | 可控的标准输入输出与 HTTP MCP 测试服务 |
| 新建 | `healthdesk_agent/tests/test_mcp_config.py` | 配置与密钥边界测试 |
| 新建 | `healthdesk_agent/tests/test_mcp_normalization.py` | 结果规范化测试 |
| 新建 | `healthdesk_agent/tests/test_mcp_privacy.py` | 隐私门控测试 |
| 新建 | `healthdesk_agent/tests/test_mcp_client.py` | 会话、传输、超时和重连测试 |
| 新建 | `healthdesk_agent/tests/test_mcp_bridge.py` | 白名单、版本和动态注册测试 |
| 新建 | `healthdesk_agent/tests/test_mcp_runtime.py` | Agent、API 和桌宠路径集成测试 |
| 修改 | `healthdesk_agent/tools.py` | 工具来源、能力、动态参数校验与外部执行门控 |
| 修改 | `healthdesk_agent/schemas.py` | 外部信息意图、任务类型和工具观察字段 |
| 修改 | `healthdesk_agent/intent.py` | 搜索与天气语义解析 |
| 修改 | `healthdesk_agent/agent_planner.py` | MCP 工具选择、隐私和来源约束 |
| 修改 | `healthdesk_agent/agent_policy.py` | 外部工具只读、能力和可用性校验 |
| 修改 | `healthdesk_agent/runtime.py` | 请求上下文传递、执行、Trace、回退与来源合并 |
| 修改 | `healthdesk_agent/api.py` | MCP 生命周期和状态接口 |
| 修改 | `healthdesk_agent/tests/test_agent_planner.py` | 规划器 MCP 目录与选择回归 |
| 修改 | `healthdesk_agent/tests/test_agent_loop_safety.py` | 未批准工具和隐私拒绝回归 |
| 修改 | `healthdesk_agent/tests/test_runtime.py` | 外部意图与本地能力隔离回归 |
| 修改 | `healthdesk_agent/tests/test_desktop_pet.py` | 桌宠继续只连接本地 Agent 的回归 |
| 修改 | `pyproject.toml` | MCP SDK、JSON Schema 和包资源依赖 |
| 修改 | `requirements.txt` | Windows 标准安装依赖 |
| 修改 | `uv.lock` | 锁定 Python 依赖版本 |
| 修改 | `.env.example` | MCP 配置路径和搜索密钥名称示例 |
| 修改 | `.gitignore` | 忽略真实本机 MCP 配置和运行日志 |
| 修改 | `README.md` | 能力、配置、安装、安全边界和使用说明 |

## T1：加入 MCP Python 依赖

**文件：** `pyproject.toml`、`requirements.txt`、`uv.lock`
**依赖：** 无

**步骤：**
1. 加入官方 `mcp>=1.12,<2` 与 `jsonschema>=4.23,<5`。
2. 更新锁文件，确认 Python 3.10～3.14 的解析结果没有引入冲突。
3. 验证现有 FastAPI、Pydantic、LangGraph 和 PySide6 仍可导入。

**验证：** 使用项目虚拟环境同步依赖后执行导入烟测，进程退出码为 0。

## T2：建立 MCP 配置合同

**文件：** `healthdesk_agent/mcp/models.py`、`healthdesk_agent/mcp/__init__.py`
**依赖：** T1

**步骤：**
1. 定义 `McpHostConfig`、两种传输配置、`McpServerConfig` 和 `McpToolBinding`。
2. 实现服务数量、名称、超时、结果大小、URL、只读效果和版本字段约束。
3. 导出配置类型，禁止额外字段。

**验证：** 运行配置模型单元测试，合法标准输入输出与 HTTP 配置通过，未知字段和非法范围被拒绝。

## T3：建立 MCP 运行状态合同

**文件：** `healthdesk_agent/mcp/models.py`
**依赖：** T2

**步骤：**
1. 定义发现工具、原始调用结果、规范化结果和调用上下文合同。
2. 定义 `McpServiceStatus`、`McpHostStatus`、配置问题和隐私决策合同。
3. 对错误文本、工具列表、内容大小和时间字段设置上限。

**验证：** 构造完整状态响应并序列化为 JSON，确认不允许出现任意密钥值字段。

## T4：实现本机配置路径与读取

**文件：** `healthdesk_agent/mcp/config.py`
**依赖：** T2、T3

**步骤：**
1. 默认读取 `%LOCALAPPDATA%/HealthDeskAgent/mcp_servers.json`，支持 `HDA_MCP_CONFIG` 覆盖。
2. 配置缺失时返回禁用状态；格式错误时返回脱敏问题而不抛出启动异常。
3. 解析 JSON 后完成 Pydantic 校验和重复编号检查。

**验证：** `test_mcp_config.py` 覆盖缺失、空文件、损坏 JSON、版本错误和合法配置。

## T5：实现环境变量与传输安全检查

**文件：** `healthdesk_agent/mcp/config.py`、`healthdesk_agent/tests/test_mcp_config.py`
**依赖：** T4

**步骤：**
1. 检查标准输入输出环境变量名称和 HTTP 请求头环境变量名称是否存在。
2. 拒绝 Shell 字符串、内联密钥、配置中的认证值和非 HTTP(S) 地址。
3. 错误信息只报告变量名称，不报告变量值。

**验证：** 在测试环境放入伪密钥，断言配置问题、日志字符串和序列化状态中都找不到伪密钥。

## T6：实现通用 MCP 内容提取

**文件：** `healthdesk_agent/mcp/normalization.py`
**依赖：** T3

**步骤：**
1. 优先读取结构化内容，文字内容支持 JSON 解析后再回退为普通文本。
2. 丢弃图片、音频、资源、二进制块和未知内容，记录限制标签。
3. 实现递归深度、列表长度、字符串长度和总字符预算。

**验证：** `test_mcp_normalization.py` 输入混合内容，输出只保留有界 JSON 和文字，限制标签正确。

## T7：实现联网搜索结果规范化

**文件：** `healthdesk_agent/mcp/normalization.py`、`healthdesk_agent/tests/test_mcp_normalization.py`
**依赖：** T6

**步骤：**
1. 实现 `web_search_v1`，兼容博查标签文本、结构化网页结果与普通文字兜底。
2. 仅接受 HTTP/HTTPS 来源，生成标题、摘要、链接、来源和获取时间。
3. 去重并限制为最多 10 条，裁剪超长摘要。

**验证：** 使用重复链接、非法协议、缺失标题和超长摘要样本，断言结果有界且来源可追溯。

## T8：实现天气结果规范化

**文件：** `healthdesk_agent/mcp/normalization.py`、`healthdesk_agent/tests/test_mcp_normalization.py`
**依赖：** T6

**步骤：**
1. 实现 `weather_v1`，提取解析地点、当前状况、温度、湿度、风力、预报区间和更新时间。
2. 保留天气服务与上游公开数据来源，明确标记缺失字段。
3. 加入 `data_scope=outdoor_weather`，与本地办公环境传感器区分。

**验证：** 使用西安当前天气、未来三天、缺失湿度和错误地点样本，输出字段及限制说明符合合同。

## T9：实现外部工具隐私检测基础规则

**文件：** `healthdesk_agent/mcp/privacy.py`
**依赖：** T3

**步骤：**
1. 建立禁止参数键、原始传感器字段、文件路径、身份信息和健康测量模式集合。
2. 检测心率、PPG、RMSSD、伤病史等第一人称个人健康表达。
3. 定义稳定拒绝码和脱敏审计标签。

**验证：** `test_mcp_privacy.py` 对原始传感器、路径、完整画像和普通公开查询分别给出预期决定。

## T10：实现搜索查询通用化

**文件：** `healthdesk_agent/mcp/privacy.py`、`healthdesk_agent/tests/test_mcp_privacy.py`
**依赖：** T9

**步骤：**
1. 把“我的脂肪肝和心率 95”类查询改写为不含个人归属和测量值的通用主题。
2. 保留用户明确要求搜索的公开主题、语言和时间范围。
3. 无法可靠通用化时返回 `external_sensitive_query_blocked`。

**验证：** 测试改写前后文本，断言外部参数不含第一人称健康史、具体传感器值和用户姓名。

## T11：实现天气地点来源门控

**文件：** `healthdesk_agent/mcp/privacy.py`、`healthdesk_agent/tests/test_mcp_privacy.py`
**依赖：** T9

**步骤：**
1. 要求天气地点能在当前用户消息中找到明确依据。
2. 阻止从召回记忆、用户画像或默认隐藏位置补全地点。
3. 缺少地点时返回可供 Planner 生成澄清问题的稳定原因。

**验证：** “今天西安天气”允许，“我这里天气”且无当前地点时阻止并要求澄清。

## T12：扩展现有工具定义

**文件：** `healthdesk_agent/tools.py`
**依赖：** T1、T3

**步骤：**
1. 为 `ToolDefinition` 增加来源、能力、动态参数结构、验证器和有界元数据。
2. 保留现有 Pydantic 参数模型路径，未设置新字段时行为不变。
3. 将 `privacy` 扩展为支持 `external_public`。

**验证：** 运行现有工具测试，全部本地工具清单和参数结构与修改前一致。

## T13：扩展工具注册表能力索引

**文件：** `healthdesk_agent/tools.py`
**依赖：** T12

**步骤：**
1. 在注册、撤销时维护按能力和来源查询的线程安全索引。
2. 清单中加入来源、能力和脱敏元数据。
3. 保持重复名称原子拒绝和 disposer 幂等。

**验证：** 注入两个 MCP 定义后按能力查询，撤销一个服务后索引和清单同步更新。

## T14：加入动态 JSON Schema 参数校验

**文件：** `healthdesk_agent/tools.py`
**依赖：** T12

**步骤：**
1. 本地工具继续通过 Pydantic 校验。
2. 通用 MCP 工具通过 Draft 2020-12 JSON Schema 校验并拒绝额外未批准参数。
3. 把校验失败转换为现有 `invalid_arguments` 观察结果。

**验证：** 使用有效、缺字段、类型错误和额外字段参数执行动态工具，状态符合预期。

## T15：把隐私门控接入工具执行器

**文件：** `healthdesk_agent/tools.py`、`healthdesk_agent/tests/test_agent_loop_safety.py`
**依赖：** T10、T11、T14

**步骤：**
1. `ToolExecutor.execute` 接收当前 `AgentInput` 和 `IntentBundle`。
2. 仅对 `external_public` 工具执行 `ExternalToolPrivacyGuard`，使用净化后参数调用处理器。
3. 阻止结果写为 `blocked`，记录稳定原因且不调用远端处理器。

**验证：** 用计数处理器证明被阻止调用次数为 0，普通本地工具执行路径不变。

## T16：建立可控 MCP 测试服务

**文件：** `healthdesk_agent/tests/fixtures/mcp_test_server.py`
**依赖：** T1

**步骤：**
1. 提供搜索、天气、未批准写工具、慢工具、错误工具和超长工具。
2. 支持标准输入输出和可流式 HTTP 两种启动方式。
3. 返回固定结构化结果并记录收到的脱敏参数，便于隐私断言。

**验证：** 分别启动两种传输，通过官方 MCP 客户端完成初始化、列工具和调用搜索工具。

## T17：实现单服务 MCP 会话连接

**文件：** `healthdesk_agent/mcp/client.py`
**依赖：** T3、T16

**步骤：**
1. 使用异步上下文栈实现标准输入输出与可流式 HTTP 传输选择。
2. 创建 `ClientSession`、初始化并读取服务信息和工具清单。
3. 将发现结果转换为内部合同并更新状态。

**验证：** `test_mcp_client.py` 分别连接两种测试服务，发现的工具名称和参数结构一致。

## T18：实现 MCP 调用与真实超时

**文件：** `healthdesk_agent/mcp/client.py`、`healthdesk_agent/tests/test_mcp_client.py`
**依赖：** T17

**步骤：**
1. 在会话事件循环内调用远端工具并传递 SDK 读取超时。
2. 同步入口使用线程安全 Future 等待，超时后取消协程。
3. 区分远端错误结果、协议异常、连接异常和本地等待超时。

**验证：** 慢工具在配置时间内返回 `timeout`，后续普通调用仍能成功，未遗留阻塞线程。

## T19：实现 MCP Host 事件循环线程

**文件：** `healthdesk_agent/mcp/client.py`
**依赖：** T17、T18

**步骤：**
1. 创建专用事件循环线程和线程安全启动、提交、状态读取、关闭接口。
2. 每个启用服务启动独立监督协程，禁用服务只生成状态。
3. `start` 立即返回，`wait_until_settled` 只供测试和诊断使用。

**验证：** 启动含一个正常和一个失效服务的 Host，主线程不阻塞，状态分别为 `ready` 与 `degraded`。

## T20：实现断线撤销与有界重连

**文件：** `healthdesk_agent/mcp/client.py`、`healthdesk_agent/tests/test_mcp_client.py`
**依赖：** T19

**步骤：**
1. 监督协程在会话退出时发出断线事件并进入指数退避。
2. 退避限制在配置范围内，关闭事件能立即打断等待。
3. 重连成功后重做初始化和能力发现，不重试上一笔用户调用。

**验证：** 测试服务中断后状态降级，恢复后重新就绪；关闭 Host 后线程和子进程均退出。

## T21：实现 MCP 工具绑定匹配

**文件：** `healthdesk_agent/mcp/bridge.py`
**依赖：** T13、T17

**步骤：**
1. 对服务发现清单与配置绑定做精确名称交集。
2. 检查服务版本、只读声明、本地名称冲突和参数结构有效性。
3. 为拒绝项生成脱敏状态问题，不注册任何部分失败的危险绑定。

**验证：** `test_mcp_bridge.py` 覆盖白名单命中、远端新增工具、版本变化、重名和无参数结构场景。

## T22：实现搜索与天气参数映射

**文件：** `healthdesk_agent/mcp/bridge.py`
**依赖：** T7、T8、T21

**步骤：**
1. 搜索将本地 `query/max_results/language/freshness` 映射为配置批准的远端字段。
2. 天气将 `location/days/units` 映射为 `city_name` 等远端字段。
3. 映射后再次按发现到的远端 JSON Schema 校验。

**验证：** 对博查和 Weather 示例结构执行参数映射，输出只含远端工具接受的字段。

## T23：实现结果桥接与动态注册

**文件：** `healthdesk_agent/mcp/bridge.py`、`healthdesk_agent/tests/test_mcp_bridge.py`
**依赖：** T18、T21、T22

**步骤：**
1. 为每个批准绑定创建同步处理器，调用 Host 后交给对应规范化器。
2. 构建 `origin=mcp`、`privacy=external_public` 的 `ToolDefinition`。
3. 按服务保存 disposer，支持断线原子撤销和重连恢复。

**验证：** 注册后可由现有 `ToolExecutor` 调用；断开服务后工具不再出现在 Planner 清单。

## T24：完成 MCP Host 与 Bridge 协作

**文件：** `healthdesk_agent/mcp/client.py`、`healthdesk_agent/mcp/bridge.py`、`healthdesk_agent/mcp/__init__.py`
**依赖：** T20、T23

**步骤：**
1. 连接成功、断线、重连和关闭事件驱动 Bridge 对应操作。
2. 保证回调异常只影响当前服务并进入状态错误。
3. 导出用于 API 组装的公开构造入口。

**验证：** 同时运行两个测试服务，停止其中一个只撤销该服务工具，另一个仍可调用。

## T25：扩展外部信息意图合同

**文件：** `healthdesk_agent/schemas.py`
**依赖：** 无

**步骤：**
1. 为 `AgentIntent` 增加 `external_search` 和 `weather_query`。
2. 为最终输出任务类型增加 `external_information` 和 `weather`。
3. 为 `ToolObservation` 增加来源、服务编号和远端工具名等有界字段。

**验证：** 现有 Schema 测试通过，新意图与观察可严格序列化，未知来源被拒绝。

## T26：实现搜索与天气确定性解析

**文件：** `healthdesk_agent/intent.py`、`healthdesk_agent/tests/test_runtime.py`
**依赖：** T25

**步骤：**
1. 识别联网搜索、最新公开信息、天气、预报、降雨等线索。
2. 区分室外天气与办公室温湿度、本地环境传感器问题。
3. 防止普通问候和用户画像问题误触发外部意图。

**验证：** 表格化测试至少覆盖 20 个正反例，“今天西安天气”命中天气，“办公室温度”命中本地环境。

## T27：把 MCP 工具加入规划上下文

**文件：** `healthdesk_agent/agent_planner.py`、`healthdesk_agent/tests/test_agent_planner.py`
**依赖：** T13、T25、T26

**步骤：**
1. 按当前意图筛选外部公开工具，不向无关问题展示 MCP 工具。
2. Planner 提示加入实时信息、地点澄清、最少参数、禁止外发记忆和来源引用规则。
3. 外部观察只保留规范化后的有界结果。

**验证：** 固定 Planner 上下文断言天气工具只在天气意图可见，个人上下文和当前心率问题不可见。

## T28：扩展计划校验策略

**文件：** `healthdesk_agent/agent_policy.py`、`healthdesk_agent/tests/test_agent_loop_safety.py`
**依赖：** T13、T25

**步骤：**
1. 外部工具必须为已注册、只读且能力与当前意图相符。
2. 已断线、未批准、写操作或跨意图工具调用返回稳定错误。
3. 保持现有提醒副作用授权优先级不变。

**验证：** 模型尝试调用搜索服务的写工具、天气意图调用健康快照及断线工具时均被拒绝。

## T29：接入在线 Agent 工具执行

**文件：** `healthdesk_agent/runtime.py`
**依赖：** T15、T24、T27、T28

**步骤：**
1. 在线执行节点把当前 `AgentInput` 和 `IntentBundle` 传给工具执行器。
2. Trace 工具事件记录来源、服务编号、远端工具、耗时、状态和证据编号。
3. 外部错误转换为有界限制，不覆盖其他成功观察。

**验证：** `test_mcp_runtime.py` 使用固定 Planner 调用天气工具，响应、观察和 Trace 字段完整。

## T30：实现模型不可用时的外部能力回退

**文件：** `healthdesk_agent/runtime.py`、`healthdesk_agent/tests/test_mcp_runtime.py`
**依赖：** T13、T26、T29

**步骤：**
1. 明确天气意图按能力索引选择一个已就绪天气工具。
2. 只有明确“联网搜索”线索才允许离线规划选择搜索工具。
3. 工具不可用或地点不明确时直接说明限制或要求澄清，不回退为用户画像复述。

**验证：** 模型不可用时，“今天西安天气”调用天气工具；无 MCP 时返回外部能力不可用且不读取无关记忆。

## T31：合并外部来源并隔离长期记忆

**文件：** `healthdesk_agent/runtime.py`、`healthdesk_agent/tests/test_mcp_runtime.py`
**依赖：** T29

**步骤：**
1. 从规范化搜索和天气结果提取去重后的 HTTP/HTTPS 来源。
2. 最终回答保留来源和更新时间，健康外部信息标记为未审核公开来源。
3. 确保工具观察、网页摘要和天气结果不进入长期记忆提取输入。

**验证：** 完成一次搜索后回答含来源，但数据库中没有把搜索结果写为用户记忆或画像节点。

## T32：接入 FastAPI 生命周期

**文件：** `healthdesk_agent/api.py`
**依赖：** T4、T24、T29

**步骤：**
1. `HealthDeskService` 创建配置加载器、Host 和 Bridge，并复用现有 `ToolRegistry`。
2. lifespan 启动后台 Host，不等待外部服务后再开放健康端点。
3. 按 Bridge、Host、Runtime、Knowledge、Repository 顺序关闭。

**验证：** 配置一个失效服务启动测试 API，`/health` 可用且关闭后无 MCP 子进程或后台线程。

## T33：实现 MCP 状态接口

**文件：** `healthdesk_agent/api.py`、`healthdesk_agent/tests/test_mcp_runtime.py`
**依赖：** T32

**步骤：**
1. 新增 `GET /api/v1/mcp/status` 并返回严格响应模型。
2. 根能力清单区分“支持 MCP”和“当前已有 MCP 服务可用”。
3. 对配置路径、错误、环境变量和服务命令做脱敏。

**验证：** 正常、禁用、配置错误和服务断线状态响应正确，伪密钥不出现在响应正文。

## T34：建立示例配置与诊断脚本

**文件：** `healthdesk_agent/assets/mcp_servers.example.json`、`scripts/check_mcp_config.py`、`pyproject.toml`
**依赖：** T4、T24、T33

**步骤：**
1. 写入默认关闭的博查搜索 MCP（固定提交、握手版本 `1.6.0`）和 Weather MCP `1.25.14` 示例绑定。
2. 诊断脚本支持仅校验配置和可选连接检查，输出始终脱敏。
3. 将示例配置加入包资源。

**验证：** 示例配置通过静态校验；未填写本机入口时保持禁用且不启动任何外部进程。

## T35：更新环境与忽略规则

**文件：** `.env.example`、`.gitignore`
**依赖：** T34

**步骤：**
1. 增加 `HDA_MCP_CONFIG`、`BOCHA_API_KEY` 和 MCP 总开关说明，只写变量名。
2. 忽略本机真实 MCP 配置、状态缓存和子进程日志。
3. 保留示例配置可被版本控制。

**验证：** `git check-ignore` 能忽略真实配置路径但不忽略示例文件，仓库搜索不到真实密钥。

## T36：更新项目文档

**文件：** `README.md`
**依赖：** T33、T34、T35

**步骤：**
1. 更新能力矩阵、架构图、技术栈和 Agent 工具数量表述。
2. 增加固定版本外部服务的手动安装、配置、状态检查和卸载说明。
3. 明确只读白名单、隐私外发、健康信息边界、失败回退和不自动下载规则。

**验证：** 按 README 从无配置启动，MCP 禁用但项目正常；配置检查命令与实际脚本参数一致。

## T37：完成桌宠到 MCP 的端到端测试

**文件：** `healthdesk_agent/tests/test_mcp_runtime.py`、`healthdesk_agent/tests/test_desktop_pet.py`
**依赖：** T29～T36

**步骤：**
1. 模拟桌宠聊天请求“今天西安天气怎么样”，验证 Agent 选择天气工具并返回室外天气来源。
2. 模拟“联网搜索近期公开信息”，验证搜索来源和 Trace。
3. 模拟当前心率、办公室温度和用户画像问题，验证不调用 MCP。

**验证：** 端到端用例全部通过，测试不使用真实网络、真实搜索服务或真实密钥。

## T38：完成故障与隐私端到端测试

**文件：** `healthdesk_agent/tests/test_mcp_runtime.py`
**依赖：** T37

**步骤：**
1. 覆盖超时、协议错误、远端错误、超长内容、断线和未批准工具。
2. 覆盖包含心率、伤病史和画像内容的天气或搜索请求。
3. 验证桌宠请求有界结束、输入可恢复、外部服务收到的参数不含被禁止信息。

**验证：** 所有场景返回稳定状态和限制说明，无无限重试、敏感数据外发或未处理异常。

## T39：运行 MCP 分层测试

**文件：** 所有 MCP 新增与修改文件
**依赖：** T1～T38

**步骤：**
1. 运行配置、规范化、隐私、客户端、桥接和运行时测试。
2. 单独运行 Agent Planner、循环安全、Runtime 和桌宠回归测试。
3. 修复资源泄漏、线程未退出和偶发端口冲突。

**验证：** MCP 测试与受影响回归测试全部通过，重复运行三次无随机失败。

## T40：运行整仓回归与验收准备

**文件：** 整个项目
**依赖：** T39

**步骤：**
1. 运行 `healthdesk_agent` 和 `local_collector` 全部自动化测试。
2. 启动本机 Agent 与桌宠，检查 `/health` 和 `/api/v1/mcp/status`。
3. 更新 `checklist.md` 的实际结果位置，但不提前标记未验证项目。

**验证：** 整仓测试通过；若存在与本功能无关的既有失败，记录精确用例、复现命令和隔离证据。

## 执行顺序

```text
T1
 ├─ T2 → T3 → T4 → T5
 ├─ T6 → T7 → T8
 └─ T16 → T17 → T18 → T19 → T20

T3 → T9 → T10 → T11
T1 → T12 → T13 → T14
T10 + T11 + T14 → T15
T7 + T8 + T13 + T17 → T21 → T22 → T23
T20 + T23 → T24

T25 → T26
T13 + T25 + T26 → T27
T13 + T25 → T28
T15 + T24 + T27 + T28 → T29 → T30 → T31
T4 + T24 + T29 → T32 → T33 → T34 → T35 → T36
T29～T36 → T37 → T38 → T39 → T40
```

## 覆盖检查

- 配置、两种传输、发现和生命周期：T2～T5、T16～T20。
- 白名单、版本、动态注册和只读限制：T12～T15、T21～T24、T28。
- 联网搜索与天气：T7、T8、T22、T26、T27、T30、T37。
- 隐私、输出边界和健康安全：T6、T9～T11、T15、T31、T38。
- 状态、Trace、故障回退和关闭：T18～T20、T29、T32、T33、T38。
- 配置示例、依赖、文档和完整回归：T1、T34～T40。

`plan.md` 中的每个组件均有对应任务，每个任务均包含独立验证方式，依赖链无循环。
