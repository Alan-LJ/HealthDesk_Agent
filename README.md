# HealthDesk Agent MVP

面向办公久坐人群的本地健康监测与情绪陪伴应用。它把 **Polar Verity Sense、BLE 温湿度、本地摄像头坐姿评分** 汇总为可审计的健康快照，再由单一 Agent 生成结构化建议和“小灵”桌宠动作。

这版刻意保持小而完整：不做多 Agent、VLM、情绪视觉识别或久坐/饮水监测。项目已加入本地健康 RAG：它为健康知识问答和风险标签解释提供带页码证据；传感器状态与风险标签仍由确定性 Python 规则计算，RAG 不直接诊断或改写测量事实。

## 面试演示主线

1. Collector 连接真实 Polar Verity Sense，显示心率/PPG 数据并推送派生特征。
2. 小灵开启本地坐姿评估，先记录个人正坐姿基线，再输出 0–100 分。
3. BLE ESS 温湿度模块上报环境数据；没有硬件时可明确使用演示脚本代替。
4. 用户点击“立即分析健康状态”，LangGraph 依次执行语义 Tool、确定性规则、安全校验。
5. 小灵用动作和短文字反馈；高心率、不舒适环境或持续不良坐姿可通过 SSE 主动触发。

```mermaid
flowchart LR
    P["Polar Verity Sense\nBLE HRS / PMD"] --> C["Local Collector"]
    E["温湿度模块\nBLE ESS 0x181A"] --> C
    C --> I["Feature Ingestion API"]
    W["摄像头\nMediaPipe Pose"] --> S["PositionDetect 风格评分\n个人基线 + 3秒中位数"]
    S --> I
    I --> DB["SQLite 最新状态与历史"]
    DB --> T["语义 Tools\nPPG / 环境 / 坐姿 / 设备状态"]
    K["本地健康 RAG\nFTS5 + 多语向量 + 页码证据"] --> T
    T --> G["LangGraph 单 Agent\n事实 → 建议 → Guardrail"]
    G --> X["SSE PetAction"]
    X --> L["小灵\n动作 + 气泡 + 聊天"]
```

## MVP 边界

| 能力 | 本版状态 | 说明 |
|---|---|---|
| Polar PPG/心率 | 已实现 | Verity Sense HRS、PMD PPG/PPI；原始 PPG 只在 Collector 本地保存/展示 |
| 环境温湿度 | 已实现 | 标准 BLE ESS；阈值可在小灵设置中修改 |
| 坐姿评估 | 已实现 | 本地 Pose Landmarker；画面不保存、不上传，Agent 只接收评分/角度 |
| Agent 编排 | 已实现 | 一个 LangGraph 顺序图，不使用多 Agent |
| 桌宠交互 | 已实现 | 小灵形象、动画、气泡、聊天、主动提醒、可选模型话术润色 |
| 久坐/饮水监测 | 不在本版 | 避免没有真实传感器却做能力宣称 |
| VLM/情绪识别 | 不在本版 | 摄像头仅做姿态关键点与坐姿评分 |
| 健康知识 RAG | 已实现 | PDF/HTML/MD 本地构建、OCR、图表资产、父子切块、混合召回和页码来源；不能替代实时传感器事实 |

## 为什么这样选型

- **PySide6 + Bleak**：继续复用已验证的 Windows BLE Collector，不重写 Polar 链路。
- **FastAPI + Pydantic + SQLite**：接口、契约、历史和调试成本低，适合现场演示。
- **LangGraph 单图**：图中只有 `load_context → execute_tools → reason → guardrail → persist_trace`，能展示 Agent 编排与可观测性，又不会为了“多 Agent”增加不必要复杂度。
- **确定性 Tool + 可选 LLM**：阈值、数据质量和安全提醒由 Python 规则决定；未配置模型时应用仍完整可用。模型只润色小灵话术。
- **MediaPipe Pose 本地推理**：参考 [PositionDetect](https://github.com/Alan-LJ/PositionDetect) 的个人基线、加权评分、评估窗口和迟滞提醒；没有图片上传隐私成本。
- **SQLite FTS5 + FastEmbed**：小规模中英文知识库无需单独部署向量服务；精确术语与语义召回用 RRF 融合，结果保留机构、标题和页码。

Agent 流程参考 [HealthDesk_Agent 最新 main](https://github.com/Alan-LJ/HealthDesk_Agent) 的状态、Tool、结构化输出和 Guardrail 思路，但移除了当前 MVP 不需要的多步 ReAct、设备子 Agent、久坐和饮水模块。RAG 只作为一个证据检索 Tool 接入现有单图。

## Windows 11 安装

在 PowerShell 中进入项目根目录：

```powershell
powershell -ExecutionPolicy Bypass -File .\scripts\setup_windows.ps1
powershell -ExecutionPolicy Bypass -File .\scripts\install_posture.ps1
```

第二条命令安装 OpenCV/MediaPipe，并下载官方 `pose_landmarker_lite.task`。模型约数 MB，只用于本地 CPU 推理。

首次构建本地知识库：

```powershell
powershell -ExecutionPolicy Bypass -File .\scripts\install_rag.ps1
.\.venv\Scripts\python.exe .\scripts\build_knowledge_base.py
```

详细的清洗、OCR、图表、切块、混合检索与评测设计见 [docs/RAG_KNOWLEDGE_BASE.md](docs/RAG_KNOWLEDGE_BASE.md)。

## 启动完整演示

```powershell
powershell -ExecutionPolicy Bypass -File .\scripts\run_hda_stack.ps1 -WithCollector
```

它会启动：

- HealthDesk Agent API：`http://127.0.0.1:8000`
- 小灵桌宠
- Local Collector

API 文档：`http://127.0.0.1:8000/docs`

### 1. Polar 数据

1. 在 Collector 中扫描并连接 `Polar Sense ...`。
2. 选择心率/PPI 模式可获得心率和 RR；选择原始 PPG 模式时不虚构心率或 RR。
3. 勾选“推送给 HealthDesk Agent”。

### 2. 坐姿评估

1. 右键小灵 → `HealthDesk 健康` → `启用本地坐姿评估`。
2. 打开“坐姿评估面板”，让耳朵、肩膀和髋部进入画面。
3. 自然正坐约 3 秒完成个人基线。
4. 稍微前倾或歪肩，等待 3 秒评估窗口；持续低于 50 分 5 秒后触发提醒。

评分与 [PositionDetect](https://github.com/Alan-LJ/PositionDetect) 保持同一语义：

- 头部 35%、躯干 45%、肩线 20%；
- 相对个人基线按角度偏差扣分；
- 3 秒窗口取中位数，过滤单帧抖动；
- 低于 50 分进入不良状态，达到 60 分才恢复，避免临界值反复提醒。

### 3. 环境温湿度

Collector 支持 Bluetooth SIG Environmental Sensing Service：

- Service `0x181A`
- Temperature `0x2A6E`
- Humidity `0x2A6F`

若面试现场没有温湿度硬件，可明确说明使用模拟输入并运行：

```powershell
powershell -ExecutionPolicy Bypass -File .\scripts\demo_environment.ps1 -TemperatureC 30 -HumidityPercent 25
```

小灵设置 → “环境阈值”可以修改舒适温度和湿度上下限，保存后同步到 Agent API。

### 4. 展示 Agent

右键小灵 → `HealthDesk 健康`：

- “实时健康指标”：每 2 秒显示当前心率、30/60 秒均值、坐姿和环境状态；
- “立即分析健康状态”：综合 Polar、环境和坐姿；
- “检查传感器状态”：只报告三类数据源新鲜度，不会被 RR 样本不足提示替代；
- “坐姿评估面板”：展示校准进度、关键点质量、本地预览、分数和角度；
- “静音主动健康提醒”：保留手动分析，关闭 SSE 主动气泡。

双击小灵打开聊天，可问：

- “当前心率和坐姿怎么样？”
- “为什么现在没有 RMSSD？”
- “检查所有传感器状态。”
- “当前温湿度是否在我设置的舒适区？”

## API 与数据契约

- `POST /api/v1/ingestion/features`：接收 `ppg_vital`、`environment`、`posture` 特征；
- `GET /api/v1/state/current`：统一健康快照；
- `GET /api/v1/sensors/health`：三个数据源的新鲜度；
- `GET /api/v1/tools`：当前注册的语义 Tool；
- `GET /api/v1/knowledge/status`：本地知识库构建状态；
- `POST /api/v1/knowledge/search`：带领域/受众过滤的混合检索；
- `POST /api/v1/agent/run`：执行 Agent；
- `GET /api/v1/agent/graph`：返回可展示的 Mermaid 编排图；
- `GET/PUT /api/v1/config/thresholds`：本地提醒阈值；
- `GET /api/v1/events/stream`：小灵主动动作 SSE。

隐私边界：

- 原始 PPG 不发送给 LLM；
- 摄像头帧不写入 SQLite、不发送给 Agent 或模型；
- Agent 只读取心率/RR 派生值、温湿度、坐姿分数/角度及质量信息。

## 可选模型润色

不配置模型时，应用使用 `local_deterministic` 完成全部健康判断。若希望小灵话术更自然，可配置 OpenAI 兼容接口：

```powershell
$env:HDA_LLM_BASE_URL = "https://api.deepseek.com"
$env:HDA_LLM_API_KEY = "<your-key>"
$env:HDA_LLM_MODEL = "deepseek-chat"
```

模型不能新增传感器事实、诊断或因果结论；输出仍需通过 Pydantic 结构和 Guardrail。

## 测试

```powershell
.\.venv\Scripts\python.exe -m pytest
```

测试覆盖 BLE/Polar 解析、环境 ESS、SQLite、统一契约、坐姿评分窗口与迟滞、语义 Tool、LangGraph 运行轨迹、Guardrail、SSE 和桌宠动作映射。

更完整的面试讲述脚本见 [docs/MVP_INTERVIEW_DEMO.md](docs/MVP_INTERVIEW_DEMO.md)。
