# HealthDesk Agent 开发指南

[返回项目首页](../README.md) · [Agent 架构](agent_architecture.md) · [插件约定](PLUGIN_ARCHITECTURE.md) · [头眼实验](head-eye-demo.md)

本页对应公开主分支。桌宠以「小加」为示例名。先按首页完成基础安装，再按需连接设备、构建知识库或启用外部服务。

## 从读数到提醒

```mermaid
flowchart LR
  A["Polar 与环境传感器"] --> C["本地采集器"]
  B["摄像头与个人校准"] --> C
  C -->|结构化特征| D["Agent 与 SQLite"]
  E["手动活动状态"] --> D
  D --> F["检查时间、质量和阈值"]
  F --> G["提醒候选"]
  G --> H["静音、冷却与去重"]
  H --> I["小加的动作与气泡"]
  J["用户提问"] --> K["工具选择与证据收集"]
  D --> K
  L["本地知识库和画像"] --> K
  K --> M["回答与来源"]
```

- **采集和存储**　[采集端](../local_collector/)负责蓝牙连接、波形解析和坐姿预览。Agent 入口使用 [FeatureEnvelope](../healthdesk_agent/schemas.py) 约束数据类型、来源、采样时间、质量、置信度和载荷。接入设备时，先实现采集和解析，再定义特征与工具，最后添加测试。
- **时间对齐**　[融合模块](../healthdesk_agent/fusion/)可按 1 至 1,440 分钟的窗口重采样并报告来源、覆盖率、缺失项和质量。综合休息优先级保留各项理由。缺少证据时可以返回 `unknown`。
- **触发和送达**　[提醒规则](../healthdesk_agent/reminders.py)先把有效读数转换成候选。例如工位温度 30 °C、湿度 25% RH 会产生一个环境候选，其中同时保留两个读数。主动提醒还要经过静音、冷却和去重检查，收到数据不保证出现气泡。
- **对话与证据**　[运行时](../healthdesk_agent/runtime.py)按问题选择工具，检查是否还需要证据，并限制时间、上下文和重复调用。可借助会话线程、工具记录和事件流排查一次回答。对个人偏好的检索使用有界的画像关系查询，可在图谱中查看证据和编辑记录。

### 接入与排查

| 遇到的情况 | 先检查 |
| --- | --- |
| 看到波形，但桌宠没有心率 | 采集器是否勾选「推送给 HealthDesk Agent」，服务地址是否一致，最新读数是否过期。以 `-WithCollector` 启动时，启动脚本会开启推送。 |
| 蓝牙已连接，但没有原始 PPG | 标准心率服务和 Polar PMD 数据流分开管理。确认已选择原始 PPG 或 PPI，并启动对应的数据流。 |
| 环境读数没有持续更新 | 查看测量时间和模式。连续读数默认有效 300 秒，点测默认有效 8 小时，定时快照取连续读数有效期和两倍刷新间隔中的较大值。详见[环境数据策略](../healthdesk_agent/environment_policy.py)。 |
| 温度或湿度超出设置，却没有提示 | 检查读数质量、置信度、静音和冷却。环境候选要求质量不为 low、置信度至少 0.4。已完成的点测还需同时有温度和湿度。 |
| 坐姿有评分，视距却是空白 | 检查测距校准、眼睛可见度、镜片反光和头部角度。先用尺子核实校准距离，再在采集面板重做校准。 |
| 桌宠找不到 | 检查屏幕两侧的热区。移入鼠标后，在设置的基础页调整自动隐身延迟，或取消贴边隐身。 |

Polar Verity Sense 支持标准心率、PMD PPG 和 PPI。YKT-S05 已用于标准 BLE ESS 联调。YKT-S06 的私有广播解析与实机验证范围见[设备适配说明](YKT_S06_INTEGRATION.md)。普通文件、串口或局域网上传的数据要经过相应解析，才能进入健康特征流。

## 可选配置

所有命令从仓库根目录执行。配置项见 [环境变量示例](../.env.example)。请在启动服务前设置所需变量。只把示例值放进仓库，个人密钥保存在本机。

### 对话模型和上下文

若已在本机配置 `DEEPSEEK_API_KEY`，可使用项目内置的对话配置。接入其他兼容服务时设置 `HDA_LLM_BASE_URL`、`HDA_LLM_API_KEY` 和 `HDA_LLM_MODEL`。通过 `GET /api/v1/reasoner/status` 检查模型状态。未配置模型时，可以查看本地指标和已建索引的检索原文。

| 变量 | 控制范围 |
| --- | --- |
| `HDA_REMOTE_CONTEXT_ENABLED` | 设为 `0` 可关闭附加上下文。当前问题仍可能提交给已启用的对话服务。 |
| `HDA_REMOTE_HISTORY_ENABLED` | 历史对话 |
| `HDA_REMOTE_HEALTH_SUMMARY_ENABLED` | 健康摘要 |
| `HDA_REMOTE_RAG_ENABLED` | 知识检索证据 |

首次设置桌宠时可以只使用本地风格模板。资料默认保存在 `%LOCALAPPDATA%\HealthDeskAgent\profile.json`。更改风格会清空当前聊天上下文，保留已有健康记录。

### 知识库和文档图片

[本地知识库](RAG_KNOWLEDGE_BASE.md)接入 PDF、HTML 和 Markdown。检索可结合全文索引与多语向量，记录命中的来源、页码和片段。在聊天窗口选择「原始切块」即可核对原文。

文档图片检索和远程精读分开控制。若要启用远程精读，配置 `HDA_VLM_BASE_URL`、`HDA_VLM_API_KEY`、`HDA_VLM_MODEL` 并设 `HDA_VISUAL_REMOTE_ENABLED=1`。单次请求还需要 `allow_remote_processing=true`。该入口仅允许知识库中选定的 1 至 3 张文档图片。图片向量服务另有 `HDA_VISUAL_EMBEDDING_*` 配置。

[视觉 RAG](VISUAL_RAG_NEXT_PHASE.md)支持表格、图片与图表检索，也可在本地标定符合要求的线性彩色折线图。独立的摄像头研究使用另一条[采集与云端复核流程](head-eye-demo.md)，复核前应确认画面中的人和工位内容可用于该实验。

### 只读外部工具

MCP 默认关闭。启动前检查 [MCP 示例](../healthdesk_agent/assets/mcp_servers.example.json) 的服务路径、版本和工具白名单。个人配置位于 `%LOCALAPPDATA%\HealthDeskAgent\mcp_servers.json`，也可通过 `HDA_MCP_CONFIG` 指定路径。已有配置时先备份，按需合并。

项目以[博查搜索 MCP](https://github.com/Bocha-Labs/bocha-search-mcp) 为搜索示例。在独立目录安装示例配置匹配的版本，设置服务的 `command` 和 `cwd`，将密钥放在 `BOCHA_API_KEY`，仅开启需要的服务和工具。确认配置后运行以下检查，命令会尝试连接已启用的服务。

```powershell
.\.venv\Scripts\python.exe .\scripts\check_mcp_config.py --connect
```

握手成功表示服务已连接，实际请求还取决于提供方的凭据和额度。稳定健康知识优先检索本地资料。联网查询从当前问题提取参数，隐私检查可能阻止外发。可通过 `GET /api/v1/mcp/status` 检查注册信息。

## 接口速查

默认服务地址为 `http://127.0.0.1:8000`。完整请求和返回结构见本机 `/docs` 及 [API 定义](../healthdesk_agent/api.py)。下表除 `/health` 外均省略路径前缀 `/api/v1`。

| 方法 | 路径 | 用途 |
| --- | --- | --- |
| GET | `/health` | 服务健康检查 |
| POST | `/ingestion/features` | 写入结构化特征，可能触发提醒判断 |
| GET | `/state/current`、`/sensors/health` | 当前指标、数据源质量和新鲜度 |
| GET | `/fusion/windows/latest`、`/fusion/windows` | 最新窗口或指定范围的时间对齐结果 |
| GET | `/wellness/forecast/latest` | 只读查看风险与休息优先级 |
| POST | `/wellness/forecast/alert` | 消费一次可发送的高优先级提醒并进入冷却 |
| GET / POST | `/feedback` | 查询或记录主观反馈 |
| GET | `/tools`、`/agent/graph` | 检查工具与工作流 |
| POST | `/agent/run` | 按会话执行请求 |
| GET | `/conversations/threads`、`/memories`、`/profile` | 查看线程、记忆与资料 |
| GET | `/profile-graph`、`/profile-graph/timeline` | 查看关系和变更 |
| POST | `/profile-graph/edits` | 提交画像确认、更正或删除操作 |
| GET | `/knowledge/status` | 检查知识库是否可用 |
| POST | `/knowledge/search`、`/knowledge/visual/search` | 按文本或视觉资产检索 |
| POST | `/knowledge/visual/describe`、`/knowledge/visual/chart`、`/knowledge/visual/calibrate` | 图片描述、图表解释与曲线标定 |
| GET / PUT | `/config/thresholds`、`/config/reminder-policy` | 读取或修改阈值与提醒设置 |
| GET | `/events/stream` | 通过 SSE 订阅更新、提醒和桌宠动作 |

## 测试与评测

在独立开发环境安装测试和检索依赖。下面的 Agent 命令使用模拟模型。RAG 评测需先按首页步骤建立本地索引。

```powershell
.\.venv\Scripts\python.exe -m pip install -e ".[rag,dev]"
.\.venv\Scripts\python.exe -m pytest
.\.venv\Scripts\python.exe scripts\evaluate_agent.py --mode mock --check-thresholds
.\.venv\Scripts\python.exe scripts\evaluate_rag.py --db data\rag\healthdesk_knowledge.db --gold rag_evaluation\gold\local_gold_v1.jsonl --mode hybrid --split test --check-thresholds
```

[Agent 用例与指标](../agent_evaluation/README.md) · [知识库评测指南](RAG_EVALUATION_GUIDE.md) · [既往 RAG 基线](RAG_EVALUATION_BASELINE_2026-08-13.md) · [融合规则验证](STAGE2_EVALUATION.md)

自动测试可以核对数据解析、阈值、来源和提醒策略。要评估视距误差、提醒准确率及实际打扰程度，还需独立参考测量和用户场景验证。
