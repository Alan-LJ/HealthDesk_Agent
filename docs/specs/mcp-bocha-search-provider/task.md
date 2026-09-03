# 博查搜索 MCP 提供方替换 Tasks

## 文件清单

| 操作 | 文件 | 职责 |
|---|---|---|
| 修改 | `healthdesk_agent/mcp/models.py` | 服务身份、参数值映射和错误前缀合同 |
| 修改 | `healthdesk_agent/mcp/client.py` | 传递并展示 MCP 服务实际名称 |
| 修改 | `healthdesk_agent/mcp/bridge.py` | 服务身份校验、参数过滤和值转换、错误文本拒绝 |
| 修改 | `healthdesk_agent/mcp/normalization.py` | 博查标签文本和字段别名解析 |
| 修改 | `healthdesk_agent/assets/mcp_servers.example.json` | 用博查替换 Brave 示例 |
| 修改 | `healthdesk_agent/tests/test_mcp_config.py` | 新配置字段验证 |
| 修改 | `healthdesk_agent/tests/test_mcp_client.py` | 服务名称回调和状态验证 |
| 修改 | `healthdesk_agent/tests/test_mcp_bridge.py` | 身份、参数和错误回退验证 |
| 修改 | `healthdesk_agent/tests/test_mcp_normalization.py` | 博查纯文本结果验证 |
| 修改 | `healthdesk_agent/tests/test_mcp_runtime.py` | Agent 搜索集成验证 |
| 修改 | `healthdesk_agent/tests/test_mcp_api_integration.py` | FastAPI 生命周期回归 |
| 修改 | `.env.example` | 博查环境变量名称 |
| 修改 | `README.md` | 固定安装、配置和排错说明 |
| 修改 | `docs/specs/mcp-external-tools/plan.md` | 初始搜索提供方技术决策 |
| 修改 | `docs/specs/mcp-external-tools/task.md` | 示例与烟测任务说明 |
| 修改 | `docs/specs/mcp-external-tools/checklist.md` | 真实服务烟测项 |

## T1：扩展 MCP 配置合同

**文件：** `healthdesk_agent/mcp/models.py`
**依赖：** 无

**步骤：**
1. 为服务配置增加可选的审核服务名称，保留旧配置默认行为。
2. 为工具绑定增加参数值映射和错误文本前缀字段。
3. 限制映射数量、键值长度、错误前缀数量及长度，拒绝空值、重复值和非法字段名。
4. 让非空 `allowed_argument_keys` 可用于稳定能力的外发参数白名单。

**验证：** 运行 MCP 配置模型测试，合法博查绑定通过；超量、空前缀、非法映射和未知字段被拒绝。

## T2：传递并记录 MCP 服务身份

**文件：** `healthdesk_agent/mcp/client.py`、`healthdesk_agent/mcp/models.py`
**依赖：** T1

**步骤：**
1. 扩展连接成功回调，使其同时接收服务实际名称和版本。
2. 在服务状态中增加实际服务名称字段。
3. 初始化成功时写入实际名称；断开和失败时保持状态脱敏。
4. 更新既有回调类型和调用位置。

**验证：** 运行客户端测试，断言模拟服务名称进入回调和状态接口，且状态中没有环境变量值。

## T3：增加服务名称校验

**文件：** `healthdesk_agent/mcp/bridge.py`、`healthdesk_agent/tests/test_mcp_bridge.py`
**依赖：** T1、T2

**步骤：**
1. 更新桥接回调签名以接收实际服务名称。
2. 配置存在审核名称时执行精确比较。
3. 名称不一致时不注册任何该服务工具，并返回脱敏身份错误。
4. 保留未填写审核名称的旧配置兼容路径。

**验证：** 测试正确名称成功注册、错误名称拒绝注册、旧配置仍按版本和工具白名单工作。

## T4：实现配置驱动的参数值映射

**文件：** `healthdesk_agent/mcp/bridge.py`、`healthdesk_agent/tests/test_mcp_bridge.py`
**依赖：** T1

**步骤：**
1. 在参数映射前按非空 `allowed_argument_keys` 过滤本地参数。
2. 依次执行字段改名和值映射。
3. 为博查转换 `day/week/month/year` 到 `oneDay/oneWeek/oneMonth/oneYear`。
4. 保留现有 Brave 和天气配置在未声明值映射时的兼容行为。
5. 映射后继续按远端 JSON Schema 校验。

**验证：** 对四种时间范围逐项断言；确认 `language` 未外发、`max_results` 转为 `count`、未知参数被丢弃。

## T5：识别博查包装为文本的调用错误

**文件：** `healthdesk_agent/mcp/bridge.py`、`healthdesk_agent/tests/test_mcp_bridge.py`
**依赖：** T1、T3

**步骤：**
1. 在规范化前读取有界文本内容，不处理二进制内容。
2. 按配置批准的错误前缀识别缺密钥、无效参数、HTTP、网络和未知错误。
3. 命中时抛出统一、无上游正文的提供方错误。
4. 确认普通搜索正文中偶然出现“Error”单词不会误判。

**验证：** 逐个错误前缀返回模拟结果，断言工具观察为错误且不包含密钥、授权信息、响应正文或 `log_id`。

## T6：解析博查标签文本结果

**文件：** `healthdesk_agent/mcp/normalization.py`、`healthdesk_agent/tests/test_mcp_normalization.py`
**依赖：** 无

**步骤：**
1. 增加对 `Title / URL / Description / Published date / Site name` 结果块的有界解析。
2. 将纯文本结果转换为标题、摘要、链接、来源和可选发布时间。
3. 为结构化结果补充 `summary/siteName/datePublished` 等字段别名。
4. 保持结构化优先、标签文本次之、普通 URL 文本兜底的顺序。
5. 复用现有协议、去重、条目数和字符预算限制。

**验证：** 使用多条中文结果、重复链接、空字段、非法协议和超长摘要样本，断言输出有界且来源正确。

## T7：更新博查 MCP 示例配置

**文件：** `healthdesk_agent/assets/mcp_servers.example.json`
**依赖：** T1、T4、T5

**步骤：**
1. 删除 Brave 搜索示例，新增默认关闭的博查搜索条目。
2. 配置审核名称 `Bocha Search`、握手版本 `1.6.0` 和远端工具 `bocha_web_search`。
3. 配置 `max_results -> count`、四种时间值映射和允许外发参数。
4. 配置 `BOCHA_API_KEY` 环境变量透传和审核错误前缀。
5. 保持天气示例不变，确保本地工具名全局唯一。

**验证：** 使用配置加载器读取示例，断言无结构错误、两个服务默认关闭且配置中不存在密钥值。

## T8：补齐配置与客户端测试

**文件：** `healthdesk_agent/tests/test_mcp_config.py`、`healthdesk_agent/tests/test_mcp_client.py`
**依赖：** T1、T2、T7

**步骤：**
1. 增加完整博查配置样本。
2. 覆盖缺少 `BOCHA_API_KEY` 的脱敏警告。
3. 覆盖服务实际名称和握手版本进入状态的路径。
4. 确认旧版配置未包含新增字段时仍能加载。

**验证：** 单独运行两个测试文件，全部通过且输出不含伪密钥值。

## T9：补齐桥接与规范化测试

**文件：** `healthdesk_agent/tests/test_mcp_bridge.py`、`healthdesk_agent/tests/test_mcp_normalization.py`
**依赖：** T3、T4、T5、T6

**步骤：**
1. 用已核对的博查工具 Schema 建立模拟发现结果。
2. 验证只注册 `bocha_web_search`，发现的 `bocha_ai_search` 保持不可见。
3. 覆盖服务名、版本、工具名和 Schema 任一变化时的拒绝行为。
4. 覆盖正常文本、错误文本、空结果和超长结果。

**验证：** 单独运行桥接与规范化测试，博查场景和原有提供方回归全部通过。

## T10：更新 Agent 与 API 集成测试

**文件：** `healthdesk_agent/tests/test_mcp_runtime.py`、`healthdesk_agent/tests/test_mcp_api_integration.py`
**依赖：** T4、T5、T6、T9

**步骤：**
1. 将搜索模拟服务绑定改为博查工具合同。
2. 验证“联网搜索今天西安的公开新闻”触发搜索并产生来源。
3. 验证含个人健康信息的查询仍被通用化后外发。
4. 验证博查错误文本进入现有外部工具不可用回答。
5. 确认天气和本地 RAG 路由不受影响。

**验证：** 运行两个集成测试文件，检查响应、来源和 Trace 中的服务编号及远端工具名。

## T11：更新环境变量和项目文档

**文件：** `.env.example`、`README.md`、`docs/specs/mcp-external-tools/plan.md`、`docs/specs/mcp-external-tools/task.md`、`docs/specs/mcp-external-tools/checklist.md`
**依赖：** T7

**步骤：**
1. 将搜索密钥示例从 `BRAVE_API_KEY` 改为 `BOCHA_API_KEY`。
2. 记录固定源码提交、`0.1.1` 包版本、`1.6.0` 握手版本及 Python 3.12 要求。
3. 给出独立目录克隆、固定提交检出、`uv sync --frozen` 和本地配置步骤。
4. 明确不能使用运行时 `uvx --from ...` 自动下载方式。
5. 更新错误码排查、状态检查和真实服务烟测说明。

**验证：** 全仓搜索 Brave 配置引用；除历史说明外不再把 Brave 作为推荐提供方，所有命令和当前文件路径一致。

## T12：完成固定版本本机部署检查

**文件：** 用户本地 MCP 安装目录与 `%LOCALAPPDATA%\HealthDeskAgent\mcp_servers.json`
**依赖：** T7、T11

**步骤：**
1. 将博查官方源码安装到独立目录并固定到审核提交，不覆盖已有未知目录。
2. 按官方锁文件创建独立虚拟环境。
3. 使用占位环境变量只完成握手和工具发现，不发出真实搜索请求。
4. 生成或更新本机配置，使博查条目保持关闭，直到用户自行配置真实 `BOCHA_API_KEY`。
5. 检查实际服务名称、版本和工具 Schema 与审核记录一致。

**验证：** 诊断脚本能够发现 `Bocha Search/1.6.0` 和 `bocha_web_search`；仓库及配置文件中不存在真实密钥。

## T13：执行完整回归与静态安全检查

**文件：** 全项目
**依赖：** T8、T9、T10、T11、T12

**步骤：**
1. 运行全部自动化测试。
2. 运行 MCP 专项测试至少三次，排除连接生命周期偶发问题。
3. 扫描仓库中的密钥字面量、Brave 遗留配置和未批准的博查增强搜索绑定。
4. 在无 MCP 配置环境下验证 Agent 和桌宠仍可启动。
5. 按 `checklist.md` 记录实际验收证据。

**验证：** 全量测试通过；三次 MCP 专项测试结果一致；静态扫描无真实密钥和越权工具绑定。

## 执行顺序

```text
T1 -> T2 -> T3
 |           |
 +-> T4 ----+-> T5
 |
 +-> T7 -> T8

T6 -------> T9 -> T10
T7 -------> T11 -> T12
T8 + T9 + T10 + T11 + T12 -> T13
```

## 覆盖检查

- F1、F5、F6：T7、T11、T12。
- F2、F8：T2、T3、T7、T9、T10。
- F3：T1、T4、T8、T9。
- F4：T6、T9、T10。
- F7：T5、T10、T13。
- 隐私、安全默认、可测试性和可诊断性：T1、T2、T5、T8、T10、T11、T13。
