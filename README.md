<div align="center">
  <img src="./docs/assets/demo/xiaoling-character.png" alt="HealthDesk Agent 桌宠小灵" width="150" />
  <h1>HealthDesk Agent</h1>
  <p><strong>HealthDesk remembers your workday, understands your wellbeing, and cares when it matters.</strong></p>
  <p><strong>HealthDesk 记住你的工作日，理解你的身心状态，在真正需要时主动关心。</strong></p>
  <p>真实 BLE 生理数据 · 本地坐姿评估 · 可审计 Agent · 健康知识 RAG · 桌宠主动交互</p>

  <p>
    <img alt="Python 3.12" src="https://img.shields.io/badge/Python-3.12-3776AB?logo=python&logoColor=white" />
    <img alt="Windows 11" src="https://img.shields.io/badge/Platform-Windows%2011-0078D4?logo=windows11&logoColor=white" />
    <img alt="HealthDesk Agent MVP 0.7.0" src="https://img.shields.io/badge/Status-MVP%200.7.0-0C4A6E" />
    <img alt="VLM and posture regression: 116 tests passed" src="https://img.shields.io/badge/VLM%20%2B%20Posture-116%20passed-059669" />
    <img alt="Local first" src="https://img.shields.io/badge/Privacy-Local--first-7C3AED" />
  </p>
</div>

> HealthDesk Agent 用于办公健康趋势观察与健康教育，不是医疗器械，不提供疾病诊断或治疗建议。

## HealthDesk-VLM：正面头眼视觉复核 Demo

**用本地几何估计“测到了什么”，用豆包多帧视觉描述“看到了什么”，再按时序与质量融合为可追溯事件。** 摄像头固定正面拍摄头肩，不依赖纸张、手机或桌面物品入镜。厘米值来自个人校准的双眼虹膜几何估算，VLM 负责头部朝向、上身外观、粗粒度注视线索与逐帧证据。

### 展示效果

![HealthDesk-VLM 脱敏证据回放：近距几何候选、豆包逐帧证据与融合判断](docs/assets/demo/head-eye-vlm-demo.png)

截图来自可运行的 Qt 桌面回放界面。中间人像为**脱敏示意图，并非原始画面或实测关键点**；数值、豆包文本与融合结果来自真实 API 实验记录。支持片段切换、逐帧播放、原因解释和结构化事件查看；本地可另外开启原始采集画面预览。

### 一条命令启动演示

已安装项目依赖时，在项目根目录运行：

```powershell
.\.venv\Scripts\python.exe scripts\run_head_eye_demo.py
```

默认读取仓库内的 [脱敏回放数据](examples/head_eye_demo/demo_run.json)，无需 Key、摄像头或网络，也不会发送提醒。新环境先执行 `py -3.12 -m venv .venv`，再用 `.\.venv\Scripts\python.exe -m pip install -e ".[dev]"` 安装到项目虚拟环境。

建议用三个片段完成约两分钟演示：

| 片段 | 展示重点 |
|---|---|
| 01 | 56.2 cm 的片段几何读数、四帧模型证据与完整窗口结论。 |
| 07 | 几何估距 42.4 cm，形成近距候选；模型无法确认看屏，融合保留判断。 |
| 06 | 转头时几何姿态偏离，模型仍描述上身直立；融合因证据冲突而弃权。 |

### 当前实测结果与边界

2026-12-08 的单人 Pilot 包含两档独立尺量位置（60 / 40 cm），每档六种头眼动作，共 12 段、48 帧。采集指令与距离参考未作为视觉模型输入。

| 项目 | 真实记录 |
|---|---|
| 模型 | `doubao-seed-2-1-turbo-260628`（火山方舟） |
| 图片调用 | 12 / 12 成功，每段四帧 |
| 注视输出 | 48 / 48 帧为 `unknown` |
| 视距融合 | 12 段均 `abstain`，尚不能可靠确认持续近距看主屏 |
| 坐姿融合 | 10 段无需提醒，2 段因几何 / 视觉证据冲突而弃权 |
| 评测状态 | 人工标签待复核，未计算识别准确率、召回率或测距误差 |

当前可演示采集、真实多模态调用、结构化校验、融合与证据回放。注视识别仍需屏幕区域/注视校准和更多参与者数据验证；VLM 事件尚未接入实时桌宠通知链路。

本次采集、方舟配置与接口、几何融合、脱敏导出及既有坐姿模块回归：**116 passed**；GUI 已离线遍历全部片段与帧，并检查本地原图预览。完整旧系统回归尚未重跑通过：当前环境缺少可选 RAG 依赖 `beautifulsoup4`，全量测试在收集阶段停止。

### 技术方案框图

```mermaid
flowchart LR
    subgraph Local[本地采集与几何]
        Camera["固定正面摄像头<br/>头肩画面"] --> Capture["逐动作采集<br/>个人基线与虹膜校准"]
        Capture --> Geometry["MediaPipe Pose / Face / Iris<br/>距离、头姿、评分、质量"]
        Capture --> Frames[原始多帧 + 相对时间]
    end
    subgraph VLM[显式授权的云端视觉复核]
        Frames --> Consent{allow-cloud-images}
        Consent -->|已授权| Doubao["豆包 Seed 2.1 Turbo<br/>仅图片、匿名帧 ID、相对时间"]
        Doubao --> Schema["严格 JSON 与帧 ID 校验<br/>头部 / 上身 / 注视 / 证据"]
    end
    Geometry --> Fusion["确定性融合<br/>质量门控、持续时间、证据冲突、弃权"]
    Schema --> Fusion
    Fusion --> Events[事件 JSONL + 特征 + 观测 + Trace]
    Events --> Demo["Qt 片段回放<br/>逐帧证据与原因解释"]
    Events -. 后续接入 .-> Agent[已有 Agent / SQLite / RAG / 桌宠]
    Events --> Export["白名单导出<br/>去除人像、身份与本地路径"]
    Export --> Public[公开离线 Demo / README 截图]
```

实线为当前链路，虚线为待接入部分。回放只读取已保存的结果；图中的云调用仅由独立 Pipeline 命令显式触发。实时 Collector 的默认姿态功能仍在本地处理。

### 运行自己的采集结果

```powershell
# 云端复核：从根目录 ark_config.local.json 自动读取 Key 和 Model
.\.venv\Scripts\python.exe scripts\run_head_eye_pipeline.py --mode ark --allow-cloud-images

# 本地回放：将路径替换为命令输出的运行目录
.\.venv\Scripts\python.exe scripts\run_head_eye_demo.py --run "data\vision_review\pipeline_runs\你的运行目录" --show-local-images
```

配置格式见 [ark_config.example.json](ark_config.example.json)。实际 Key 只保存在被 Git 忽略的 `ark_config.local.json`，不写入 README；本地文件优先于终端环境变量，命令行 `--model` 可覆盖模型配置。未加 `--show-local-images` 时始终使用脱敏示意图。详细采集、复核和复现实验方法见 [技术说明](docs/head-eye-demo.md)。

## 项目简介

HealthDesk 从电脑前的八小时开始，记录一个人的身体与行为变化，逐渐理解他的习惯、状态和需要。它不只是告诉用户发生了什么，而是在真正需要的时候出现，帮助他以更健康的方式工作和生活。今天它是一名工作日健康伴侣，长期则会成为用户拥有的 Personal Health Context Layer。

HealthDesk starts with the eight hours a person spends at a computer. It records changes in their body and behavior, gradually learning their habits, state, and needs. Rather than merely telling users what happened, it shows up when it matters to help them work and live more healthily. Today, it is a workday wellbeing companion; over time, it aims to become a user-owned Personal Health Context Layer.

普通久坐提醒只看时间，容易被忽略，也无法理解用户当下的生理和行为状态。HealthDesk Agent 将真实传感器数据、本地视觉评估和健康知识检索接入同一条可解释工作流，再由桌宠“小灵”以动作、气泡和对话完成低打扰反馈。

当前 MVP 聚焦三个问题：

1. 如何稳定接收并解析真实 Polar Verity Sense 的 BLE 心率、PPI 和原始 PPG 数据；
2. 如何在不上传摄像头画面的前提下，用普通笔记本摄像头完成实时坐姿评分与离屏距离估计；
3. 如何让 Agent 基于结构化事实和可追溯知识给出简洁、安全、具有陪伴感的反馈。

项目采用可审计的受约束混合 Agent：Workflow 负责传感器质量、阈值、安全和副作用，Agent 负责开放问题中的证据规划、上下文决策与交互策略。实时状态、工具调用、知识证据、终止原因、Guardrail 和桌宠动作均可回溯。

## Demo

快速定位：[桌宠设置与阈值](#桌宠设置与阈值) · [用户画像知识图谱](#用户画像知识图谱) · [RAG 健康问答示例](#基于-rag-的健康问答示例)

<table>
  <tr>
    <td width="28%" align="center">
      <img src="./docs/assets/demo/xiaoling-character.png" alt="桌宠小灵" width="180" />
      <br />
      <strong>小灵桌宠</strong><br />
      <sub>拖拽、动画、气泡、聊天与主动关怀</sub>
    </td>
    <td width="72%" align="center">
      <img src="./docs/assets/demo/health-dashboard.png" alt="实时健康指标面板" />
      <br />
      <strong>实时健康指标</strong><br />
      <sub>心率、30/60 秒趋势、坐姿评分、环境状态与数据新鲜度</sub>
    </td>
  </tr>
</table>

### 当前最新实现：数据采集面板

<p align="center">
  <img src="./docs/assets/demo/collector-latest-posture-fusion.png" alt="HealthDesk Local Data Collector 最新数据采集面板：BLE、Polar、温湿度与本地坐姿评估" />
  <br />
  <strong>图一：当前最新实现——数据采集面板</strong><br />
  <sub>Windows 实机联调：已连接 Polar Verity Sense 与 YKT-S05；统一展示 BLE 设备、心率与环境数据，并在 Collector 内启动、预览和校准本地坐姿评估。结构化结果可写入 SQLite 并推送给 HealthDesk Agent。</sub>
</p>

### 小灵主动健康提醒

<table>
  <tr>
    <td width="50%" align="center">
      <img src="./docs/assets/demo/xiaoling-posture-low-score-reminder.png" alt="小灵在坐姿评分连续一分钟低于 80 分时主动提醒" />
      <br />
      <strong>图二：连续低分坐姿提醒</strong><br />
      <sub>坐姿评分连续 1 分钟低于 80 分后，小灵建议暂停片刻、活动身体并重新坐好。</sub>
    </td>
    <td width="50%" align="center">
      <img src="./docs/assets/demo/xiaoling-environment-reminder.png" alt="小灵在室温偏高且湿度较大时主动提醒" />
      <br />
      <strong>图三：温湿度异常提醒</strong><br />
      <sub>检测到室温偏高且湿度较大时，小灵建议开窗通风或开启除湿设备。</sub>
    </td>
  </tr>
</table>

### 桌宠设置与阈值

桌宠右键菜单的“设置”窗口集中管理提醒策略与健康阈值，保存后立即同步到 Agent，并在后续启动时继续生效。

<table>
  <tr>
    <td width="50%" align="center">
      <img src="./docs/assets/demo/desktop-pet-settings-reminders.png" alt="桌宠基础设置：活动提醒、确认宽限、自动隐身和主动提醒静音" />
      <br />
      <strong>提醒与低打扰设置</strong><br />
      <sub>活动提醒间隔、确认宽限、主动提醒静音、动画与贴边隐身</sub>
    </td>
    <td width="50%" align="center">
      <img src="./docs/assets/demo/desktop-pet-settings-environment-thresholds.png" alt="桌宠环境阈值设置：温度与湿度舒适区间" />
      <br />
      <strong>温湿度舒适区间</strong><br />
      <sub>温度 22–26 °C、湿度 40%–60% RH，保存后同步到 Agent</sub>
    </td>
  </tr>
</table>

| 设置页 | 可配置项 | 默认值与行为 |
|---|---|---|
| 基础 | 活动提醒间隔、提醒确认宽限 | 每工作 45 分钟提醒；提醒后保留 60 秒确认宽限 |
| 基础 | 工作状态活动提醒、主动健康提醒静音 | 可分别启停定时活动提醒和传感器主动提醒 |
| 基础 | 自动贴边隐身、减少动画 | 默认 5 秒后进入低打扰状态；健康提醒到达时自动唤醒 |
| 环境阈值 | 舒适温度下限与上限 | 默认 22–26 °C，低于或高于区间时进入环境风险判断 |
| 环境阈值 | 舒适湿度下限与上限 | 默认 40%–60% RH，保存时校验下限必须小于上限 |
| 坐姿评估 | 连续低分阈值、持续时间、恢复分数 | 结合有效评分、持续时间、恢复状态和冷却机制降低误提醒 |

这些值用于办公健康趋势提醒，不改变传感器原始数据；阈值更新、提醒冷却和实际触发结果均保留结构化记录。

### 本地坐姿评估

<table>
  <tr>
    <td width="68%" align="center">
      <img src="./docs/assets/demo/posture-assessment.png" alt="MediaPipe 本地坐姿评估面板" />
      <br />
      <sub>MediaPipe Pose + Face Landmarker、个人基线、坐姿评分与双眼虹膜离屏测距</sub>
    </td>
    <td width="32%" align="center">
      <img src="./docs/assets/demo/xiaoling-health-menu.png" alt="小灵 HealthDesk 健康菜单" />
      <br />
      <sub>桌宠读取结构化坐姿结果；摄像头启动、预览与重新校准统一由 Collector 管理</sub>
    </td>
  </tr>
</table>

#### 四种典型工位场景实测

以下截图来自同一笔记本摄像头和个人校准基线。系统同时输出坐姿评分与办公离屏距离，用于区分“姿态异常”和“距离过近”两类不同风险。

<table>
  <tr>
    <td width="50%" align="center">
      <img src="./docs/assets/demo/posture-normal-office.png" alt="规范办公坐姿实测：坐姿 95 分，离屏 60.7 cm" />
      <br />
      <strong>规范办公坐姿</strong><br />
      <sub>坐姿 95 分 · 离屏 60.7 cm · 坐姿良好</sub>
    </td>
    <td width="50%" align="center">
      <img src="./docs/assets/demo/posture-too-close-slanted.png" alt="离屏过近且斜坐实测：坐姿 26 分，离屏 36.8 cm" />
      <br />
      <strong>离屏过近且斜坐</strong><br />
      <sub>坐姿 26 分 · 离屏 36.8 cm · 双重风险</sub>
    </td>
  </tr>
  <tr>
    <td width="50%" align="center">
      <img src="./docs/assets/demo/posture-too-close.png" alt="离屏过近实测：坐姿 88 分，离屏 40.5 cm" />
      <br />
      <strong>离屏过近</strong><br />
      <sub>坐姿 88 分 · 离屏 40.5 cm · 距离过近</sub>
    </td>
    <td width="50%" align="center">
      <img src="./docs/assets/demo/posture-slanted.png" alt="斜坐实测：坐姿 26 分，离屏 60.7 cm" />
      <br />
      <strong>斜坐</strong><br />
      <sub>坐姿 26 分 · 离屏 60.7 cm · 姿态异常</sub>
    </td>
  </tr>
</table>

> 场景实测用于验证分类逻辑与交互效果；厘米值是固定摄像头和个人校准条件下的办公工效学近似值，不是医疗测量结果。

### 用户画像知识图谱

<p align="center">
  <img src="./docs/assets/demo/user-profile-knowledge-graph-latest.png" alt="最新版用户画像知识图谱：关系图、筛选、证据与节点关系编辑" />
  <br />
  <strong>最新版用户画像关系图与编辑界面</strong><br />
  <sub>图中使用匿名示例数据，展示 14 个节点、14 条关系、因果关联、推断标记和节点编辑能力。</sub>
</p>

已确认的偏好、习惯、健康约束、经历、目标和设备信息会从现有 SQLite 记忆账本投影为本地属性图。图谱不仅保存孤立标签，也保存“受伤经历由某项活动导致”等有证据支撑的因果关系。桌宠聊天顶部或右键菜单的“画像”入口可打开关系图、时间线和证据视图；节点和关系支持点击查看、版本化更正、失效与彻底删除。Agent 只在个人事实、经历、原因或个性化建议问题中查询最多三跳的相关路径，实时传感器问题仍使用实时工具，通用健康依据仍来自 RAG。

用户也可以直接在对话中澄清画像，例如“我喜欢的是羽毛球，不是跑步”或“甲醛只是我关注的环境指标，不是个人目标”。明确更正会优先于历史推断，保留原始证据与变更时间，并同步更新图谱投影，避免错误关系继续参与个性化回答。

图谱不是新的事实源：删除投影后可从有效画像和证据确定性重建。历史回填继续采用“预览 → 用户批准 → 提交”，候选未经批准不会进入正式画像或 Agent 召回。持久化使用 SQLite；NetworkX 只对受限快照计算布局，不需要 Neo4j、Kùzu 或额外常驻服务。

记忆写入采用五级裁决顺序：`用户明确更正 > 硬性安全规则 > 无歧义明确句式 > LLM 复核歧义候选 > 频次推断`。LLM 只接收当前分句、有限相邻语境、初始候选和本体白名单，不能访问用户 ID、数据库 ID 或完整画像；输出必须通过六字段 Schema、原文证据、实体来源和置信度校验。无 Key、超时或无效输出时使用本地保守降级，关注/监测需求不会升级成个人目标。

### Agent 对话与可观测 RAG

<table>
  <tr>
    <td width="33%" align="center">
      <img src="./docs/assets/demo/chat-health-snapshot.png" alt="Agent 综合健康快照" />
      <br />
      <sub>综合心率、坐姿和环境状态</sub>
    </td>
    <td width="33%" align="center">
      <img src="./docs/assets/demo/chat-sensor-status.png" alt="Agent 传感器状态检查" />
      <br />
      <sub>检查数据源在线状态与新鲜度</sub>
    </td>
    <td width="33%" align="center">
      <img src="./docs/assets/demo/chat-rag-mode-switch.png" alt="原始切块和 LLM 提炼模式切换" />
      <br />
      <sub>原始 Top-5 切块 / DeepSeek 提炼</sub>
    </td>
  </tr>
</table>

#### 基于 RAG 的健康问答示例

用户在桌宠聊天窗口询问“请问办公健康状态是什么”，系统检索本地健康知识库，由 DeepSeek 基于 Top-5 检索证据提炼回答，并展示参考资料及页码，便于追溯回答依据。

<p align="center">
  <img src="./docs/assets/demo/chat-rag-health-qa.png" alt="用户与桌宠进行基于 RAG 的办公健康问答，回答包含参考来源与页码" width="600" />
  <br />
  <strong>用户与桌宠的 RAG 健康问答实机示例</strong><br />
  <sub>自然语言提问 → 检索健康知识 → 提炼回答 → 展示来源与页码</sub>
</p>

<details>
  <summary><strong>查看更多桌宠与聊天效果图</strong></summary>
  <br />
  <table>
    <tr>
      <td width="33%" align="center"><img src="./docs/assets/demo/xiaoling-main-menu.png" alt="小灵主菜单" /><br /><sub>主菜单</sub></td>
      <td width="33%" align="center"><img src="./docs/assets/demo/xiaoling-care-menu.png" alt="小灵主动关怀菜单" /><br /><sub>主动关怀</sub></td>
      <td width="33%" align="center"><img src="./docs/assets/demo/xiaoling-care-reminder.png" alt="小灵健康关怀气泡" /><br /><sub>动作与关怀气泡</sub></td>
    </tr>
    <tr>
      <td width="50%" align="center"><img src="./docs/assets/demo/chat-posture-analysis.png" alt="坐姿分析对话" /><br /><sub>坐姿 Tool 分析</sub></td>
      <td width="50%" align="center"><img src="./docs/assets/demo/chat-posture-score.png" alt="坐姿低分建议" /><br /><sub>低分坐姿建议</sub></td>
    </tr>
  </table>
</details>

## 当前完成度

| 模块 | 状态 | 当前实现 |
|---|---|---|
| Polar Verity Sense | 已完成并实机验证 | Windows BLE 扫描与 GATT 连接；标准 Heart Rate Service；Polar PMD PPG/PPI 控制、订阅与解析 |
| Local Data Collector | 已完成 | PySide6 桌面端；BLE 设备管理、实时指标、SQLite、Agent 周期推送，以及坐姿评估的启动、预览与重新校准；支持从小灵菜单启动或唤醒 |
| 本地坐姿评估 | 四种办公场景已实机验证；绝对误差待量化 | MediaPipe Pose + Face Landmarker；上半身评分；双眼虹膜离屏测距；个人基线；质量门控与摄像头自动恢复 |
| 健康状态 Agent | 已完成 | FastAPI + Pydantic + LangGraph；模型驱动 Planner；自适应证据循环；`thread_id` Checkpoint；跨会话记忆与本地用户画像知识图谱；Token/时间预算；重复与无进展终止；确定性 Guardrail |
| 桌宠“小灵” | 已完成 | Windows 透明桌宠、状态动画、拖拽、菜单、聊天、主动气泡、健康面板；支持闲置贴边隐身与鼠标移入唤醒 |
| 用户画像图谱 | 已完成 | SQLite 可重建属性图投影、NetworkX 有界布局、三跳关系召回、证据与时间线、桌宠可视化编辑和对话澄清 |
| 用户活动状态 | 已完成 | “工作 / 休息 / 运动 / 吃饭”互斥切换；状态气泡与动画反馈；30 秒检查点；北京时间每日区间和累计时长本地记录 |
| 传感器融合基础 | 第一阶段已完成 | 活动上下文进入 `FeatureEnvelope`；SQLite 事件范围查询；1～1440 分钟时间窗口、来源、覆盖率、缺失模态与质量统计；EMA 标签契约与本地接口 |
| 可解释健康规则 | 第二阶段已完成，待真实传感器场景评测 | 四个子风险与综合休息优先级；连续证据、迟滞、持久化冷却；数据不足返回 `unknown`；`get_wellness_forecast` 语义 Tool |
| 坐姿主动提醒 | 已完成 | 有效评分连续 60 秒低于 80 分时触发；断流/丢点重置；恢复后重新布防；阈值可配置 |
| 本地健康 RAG | 已完成 | PDF/HTML/Markdown 预处理、OCR、父子切块、文本与视觉资产独立索引、FTS5 + 多语向量混合召回、来源与页码追踪 |
| MCP 外部工具 | 已完成，默认关闭 | 支持标准输入输出与可流式 HTTP；只注册配置白名单中的只读工具；提供联网搜索、室外天气、隐私门控、超时、重连、来源和状态审计 |
| 环境温湿度 | 标准 ESS 实机验证通过；YKT-S06 私有广播适配完成 | 已使用 YKT-S05 验证标准 BLE ESS `0x181A` 与 Polar PPG 并行采集；YKT 点测采用首次合格值并保留测量时间，八小时内仅作为非实时环境背景；连续设备使用短新鲜度窗口 |
| 其他 BLE 传感器 | 扩展接口已预留 | 通过统一 `FeatureEnvelope`、Payload Schema 和 Tool 注册机制扩展，不把每个设备写成独立 Agent |

暂未实现且不会在 Demo 中伪装为已完成的能力：疲劳识别、情绪视觉识别和饮水监测。

## 系统架构

```mermaid
flowchart TB
    subgraph Edge[本地感知与采集]
        Polar[Polar Verity Sense<br/>HRS / PMD PPG / PPI]
        Env[YKT-S06 / BLE 温湿度<br/>私有广播 · ESS 0x181A]
        Camera[笔记本摄像头]
        Collector[Local Data Collector<br/>Bleak + PySide6]
        Posture[本地坐姿与离屏距离<br/>Pose + Face Landmarker]
        Polar --> Collector
        Env -.标准 BLE.-> Collector
        Camera --> Posture
    end

    Collector -->|心率、RR、质量、环境特征| API[FastAPI Feature Ingestion]
    Posture -->|评分、离屏距离、头部姿态、置信度<br/>不上传画面| API
    API --> State[(SQLite<br/>最新状态、历史、Trace)]

    subgraph Agent[受约束混合 Agent]
        Context[load_context / parse_intent / recall_memory<br/>budget_context]
        Plan{agent_plan<br/>证据缺口与下一步}
        Tools[agent_execute_tools<br/>只读白名单 / Pydantic 参数]
        Assess[agent_assess_progress<br/>新证据 / 重复 / 无进展 / 预算]
        Effect[authorize_effect<br/>冷却 / 幂等 / 授权]
        Reason[reason / guardrail]
        Memory[write_memory / compact_context]
        Trace[persist_trace / checkpoint]
        Context --> Plan
        Plan -->|call_tools| Tools --> Assess -->|有新证据| Plan
        Assess -->|保护性终止| Reason
        Plan -->|回答 / 澄清 / 拒答 / 提醒策略| Effect --> Reason
        Reason --> Memory --> Trace
    end

    State --> Context
    KB[(本地健康知识库<br/>FTS5 + FastEmbed + RRF)] --> Tools
    DeepSeek[OpenAI-compatible LLM<br/>可选] -.结构化 Planner 与受证据约束的回答.-> Plan
    DeepSeek -.-> Reason
    Trace --> SSE[SSE PetAction]
    SSE --> Pet[桌宠小灵<br/>动作、气泡、聊天、面板]
```

### Agent 工作流

```text
load_context → parse_intent → recall_memory → budget_context → agent_plan
       ↑                       call_tools ↓
       └── agent_assess_progress ← agent_execute_tools
agent_plan → authorize_effect → reason → guardrail
→ write_memory → compact_context → persist_trace
```

- `parse_intent`：将原始问题规范化为经过 Pydantic 校验的 `IntentBundle`，包含多意图、指标、时间范围、指代依赖和允许的提醒策略副作用；
- `load_context / recall_memory`：恢复 `thread_id` 会话并召回同一用户的跨会话记忆；
- `budget_context`：按 12K 默认输入预算裁剪最近消息、摘要、记忆和 RAG 证据；最近消息窗口默认最多 2,500 tokens，SQLite 按 50 条一页游标读取，500 条仅作为极短消息的扫描安全上限；
- `agent_plan`：模型根据证据缺口在七类结构化动作中选择下一步；纯知识问题默认不读取个人传感器数据；
- `agent_execute_tools`：只执行注册的只读白名单 Tool，所有参数先经 Pydantic 校验，并记录超时、隐私级别和证据 ID；
- `agent_assess_progress`：按新证据、重复指纹、工具可用性、时间与 Token 预算决定继续或保护性终止；不存在固定业务轮数；
- `authorize_effect`：提醒先经过确定性候选、冷却、幂等和持久化授权，模型不能直接发送通知；
- `reason`：规则负责阈值、质量和状态判断，LLM 只使用经过边界控制的结构化事实与检索证据；
- `guardrail`：限制诊断性语言，保留非医疗边界和结构化输出；
- `write_memory / compact_context`：保存完整对话，仅提取用户明确表达的长期偏好、设备、目标和后续事项；旧上下文按最多 200 条/6,000 tokens 的批次增量摘要，不再每轮加载 10,000 条，原始消息不删除；
- `persist_trace`：保存输入、工具序列、证据来源、运行模式和最终动作；LangGraph SQLite Checkpointer 同时保存节点状态，支持恢复和检查。

选择单个受约束 Agent，是因为当前数据源共享同一份用户上下文、健康事实和安全边界，拆成多 Agent 会增加状态一致性与评测成本。简单问题通常一次检索即可结束；复杂问题可在每轮产生新证据时继续规划，重复调用、无进展、30 秒截止时间、累计 Token 预算或 LangGraph `recursion_limit` 会终止循环。API 同时返回决策、证据、预算和终止原因，便于恢复、审计与评测。完整设计与面试问答见 [Agent 架构说明](./docs/agent_architecture.md)。

## 核心设计

### 1. 真实 Polar BLE 数据链路

Collector 基于 Bleak 接入 Polar Verity Sense：

- 标准 Heart Rate Service `0x180D / 0x2A37`：心率及设备提供的 RR 间期；
- Polar Measurement Data：PMD 控制点与数据通知；
- 原始 PPG：解析压缩帧、采样率、通道和环境光数据；
- PPI：聚合脉搏间期、心率和数据质量；
- 30/60 秒心率均值、RR 数量与 RMSSD 可用性判断。

原始 PPG 波形不会直接交给通用 LLM。Collector 先完成协议解析和确定性聚合，Agent 只读取适合决策的派生特征。

### 2. 无需髋部入镜的坐姿评分与离屏测距

坐姿模块保留 [PositionDetect](https://github.com/Alan-LJ/PositionDetect) 的个人正坐基线、时间窗口和迟滞思路，并适配普通笔记本摄像头的上半身场景：

- 使用眼睛、鼻子、耳部和双肩关键点，不要求髋部进入画面；
- 综合颈部倾斜、头部前移、头部倾斜和肩线倾斜得到 0–100 分；
- 3 秒窗口取中位数，降低单帧抖动；
- 同一摄像头帧同时送入 Face Landmarker，以双眼虹膜直径结合一次个人距离校准估算办公离屏距离；
- 距离结果经过双眼测量一致性、头部 yaw/pitch/roll、异常跳变和 1.6 秒时间窗口门控；低质量帧不进入 Agent；
- 校准、人体存在、关键点质量和采样连续性共同决定评分是否有效；
- 实时 Collector 的摄像头只在本机推理，画面不写入数据库、不发送给 Agent 或 LLM。独立的 HealthDesk-VLM 研究脚本可在显式开启 `--save-frames` 时保存本地采集图片，并在 `--allow-cloud-images` 授权后提交所选片段给豆包。

离屏距离是固定笔记本摄像头和单次个人校准下的办公工效学近似值，不作为眼科或医疗测量结果。更换摄像头、分辨率或典型使用位置后应重新校准。

### 3. 确定性规则与 LLM 分工

模型不会重新解释或改写传感器数值：

| 确定性 Python 逻辑 | 可选 DeepSeek |
|---|---|
| BLE 协议解析、数据质量、新鲜度、阈值、连续时间窗口、提醒候选、冷却与幂等提交 | 规划证据获取、判断是否澄清/回答/拒答/延迟提醒，并基于已验证事实生成话术 |
| 无 API Key 也能运行完整健康快照、传感器检查和主动提醒 | API 未配置或调用失败时自动回退，不阻塞主流程 |

### 4. 可观测的本地健康 RAG

知识库用于两个场景：

1. 主动提醒前，根据异常类型检索可靠健康教育依据；
2. 用户与小灵进行健康知识对话时提供可追溯来源。

当前流水线支持 PDF、HTML、Markdown、中英文文档、OCR 和表格原子切块。检索采用 SQLite FTS5、FastEmbed 多语向量、RRF 融合和本地轻量重排，并保留机构、标题、页码和 Chunk ID。

视觉 RAG 会在构建期把 PDF 表格和信息图页保存为独立资产，同时建立 caption、相邻文本、OCR、视觉描述和图表结构索引。视觉问题先并行执行文本与图片召回；只有高相关图片命中、远程配置已显式启用且仍有执行预算时，才选择 1～3 张调用 VLM。`Qwen3-VL-2B` 只负责图片精读和图表语义。精确曲线请求走另一条完全本地的带框 OCR → 刻度定位 → OpenCV 轴线/彩色曲线提取 → 像素到数据坐标映射链路；每轴少于 3 个可靠数值刻度、非线性拟合、曲线不可区分或总置信度不足时不返回数值。

聊天窗口提供两种可切换模式：

- `原始切块`：不调用 LLM，展示 Top-5 检索分数、Chunk ID、来源和未改写正文，用于观察 RAG 效果；
- `LLM 提炼`：把 Top-5 证据交给 DeepSeek，禁止复制长原文；调用失败时回退到原始切块。

详细设计见 [RAG 知识库文档](./docs/RAG_KNOWLEDGE_BASE.md)。

### 5. BLE 传感器扩展方式

Collector 与 Agent 之间使用统一特征契约，而不是为每个硬件单独创建 Agent：

```json
{
  "schema_version": "1.0",
  "sensor_id": "device-or-logical-id",
  "sensor_kind": "ppg_vital | environment | posture | activity_context | sensor_health",
  "observed_at": "2026-08-07T08:00:00+00:00",
  "quality": "high",
  "confidence": 0.95,
  "payload": {}
}
```

当前扩展链路已拆成两类可注入能力：

- `BleAdvertisementFrame → DecoderRegistry`：保留厂商数据、Service Data、RSSI、Tx Power 和观测时间；内置 BTHome v2 与 YKT-S06 私有广播解码器；
- `GattDecodeContext → GattDecoderRegistry`：标准 Heart Rate、Polar PMD 和标准 ESS 解析均作为审核过的内置插件注册；
- `ToolRegistry`：允许注入或撤销领域语义 Tool，但仍保持 `get_environment_state`、`get_ppg_state` 等设备无关接口；
- `PluginManifest + CapabilityProfile`：声明版本、能力、权限、依赖和输出特征类型，并提供 `polar-office`、`generic-ble`、`ykt-s06`、`demo` 四种静态组合。

Collector 默认使用 `polar-office`。可在启动前选择其他能力组合：

```powershell
$env:HDA_CAPABILITY_PROFILE = "ykt-s06"  # 也可使用 polar-office / generic-ble / demo
.\scripts\run_hda_stack.bat -WithCollector
```

发现事件和 RSSI 波动保持为瞬时事件；通过可信 `FeatureEnvelope` 校验的广播特征才会写入 SQLite，并复用现有环境聚合、Agent 推送和桌宠链路。当前只加载随项目发布、经过审核的内置插件，不扫描外部目录，也不支持动态安装或热重载。

接口、Manifest、Profile、生命周期和新增设备步骤见 [内置能力插件架构](./docs/PLUGIN_ARCHITECTURE.md)。

### 6. 传感器融合基础

桌宠声明的“工作 / 休息 / 运动 / 吃饭”状态现在每 30 秒通过
`activity_context` 特征推送到 Agent，包含当前状态持续时间、连续工作时间、距最近休息时间和
当天累计。该状态是用户声明的上下文，不等同于摄像头存在检测或真实坐姿时长。

`FusionWindowService` 将不同频率的 PPG、温湿度、坐姿、离屏距离和活动上下文按事件时间
汇总为统一窗口。窗口支持 1～1440 分钟，包含最新值、均值、分位数、每分钟斜率、分钟覆盖率、
信号质量、来源设备以及缺失模态。第一阶段只建立模型输入，不输出未经验证的健康概率。

YKT 温湿度当前按“点测”处理：每次 ESS 连接后取得的第一组完整温湿度会冻结为环境快照，
同一连接的后续轮询只保留在 Collector 本地记录中；融合窗口持续复用该快照，直到下一次连接
产生新点测。复用不会改写原始采集时间，API 会通过
`carried_forward_sensor_kinds` 和 `carried_forward_age_seconds` 明确标记沿用状态；PPG 与坐姿等
实时模态仍必须在窗口内产生新事件，不会沿用历史值。

本地 `UserFeedback` 契约与 API 已预留颈肩不适、眼疲劳、精神疲劳、热感觉、休息需求和
干预效果等 EMA 标签。当前不会自动弹出问卷；标签采集界面属于后续阶段。

### 7. 可解释健康规则

第二阶段的 `wellness-rules-v1` 基于融合窗口输出肌肉骨骼、视觉、热舒适、生理负荷四个
子风险，以及综合休息优先级。每个风险头都携带触发因素、解释、连续证据分钟数、所需分钟数
和置信度；缺少关键输入、传感器质量不足、温湿度点测超过 8 小时，或运动状态不适合使用静息
心率阈值时，明确返回 `unknown`。

风险升级需要连续证据，恢复需要两分钟迟滞；综合高优先级提醒使用持久化冷却，避免进程重启后
立即重复提醒。规则等级不是经过标签训练的疾病概率，因此所有 `probability` 保持 `null`。
语义 Tool 为 `get_wellness_forecast`，同时提供只读预测和提醒消费 API。自动模拟与真实传感器
评测步骤见 [第二阶段评测方案](./docs/STAGE2_EVALUATION.md)。

## 技术栈

| 层级 | 技术 |
|---|---|
| BLE 与桌面采集 | Python、PySide6、Bleak、WinRT、SQLite |
| 本地视觉 | MediaPipe Pose Landmarker、OpenCV |
| Agent 服务 | FastAPI、Pydantic v2、LangGraph、Uvicorn |
| 数据与事件 | SQLite、NetworkX（受限布局/路径分析）、SSE、结构化 Trace |
| RAG | PyMuPDF4LLM、RapidOCR、BeautifulSoup、SQLite FTS5、FastEmbed、RRF |
| LLM | DeepSeek API / OpenAI-compatible API，可选 |
| 桌宠 | Tkinter、透明窗口、状态动画、上下文菜单、聊天窗口 |
| 测试 | Pytest、FastAPI TestClient |

## 快速开始

### 环境要求

- Windows 11；
- Python 3.12，且 `py -3.12` 可用；
- 支持 BLE 的蓝牙适配器；
- 本地坐姿评估需要摄像头；
- Polar Verity Sense 和 BLE 温湿度模块均为可选硬件。

### 1. 克隆与安装

```powershell
git clone https://github.com/Alan-LJ/HealthDesk_Agent.git
cd HealthDesk_Agent

powershell -ExecutionPolicy Bypass -File .\scripts\setup_windows.ps1
powershell -ExecutionPolicy Bypass -File .\scripts\install_posture.ps1
```

启用本地知识库：

```powershell
powershell -ExecutionPolicy Bypass -File .\scripts\install_rag.ps1
.\.venv\Scripts\python.exe .\scripts\build_knowledge_base.py
```

### 2. 启动完整 Demo

```powershell
.\scripts\run_hda_stack.bat -WithCollector
```

启动后包含：

- HealthDesk Agent API：`http://127.0.0.1:8000`；
- Swagger API 文档：`http://127.0.0.1:8000/docs`；
- HealthDesk Local Data Collector；
- 用户自定义名称与对话风格的桌宠。

### 3. 首次设置桌宠资料

首次启动桌宠时会自动打开本地资料向导，可填写桌宠名字和自然语言风格描述。配置了
LLM 时，程序会让模型改写风格并生成人格 Prompt；没有 API Key、网络不可用或模型返回
异常时，会自动使用离线模板，启动过程不会被阻塞。

保存后，桌宠窗口、聊天角色、健康 Agent 和主动提醒会统一使用新名称与风格。之后可在
桌宠右键菜单选择 `用户资料与桌宠风格…` 重新设置；切换人格时会清空当前聊天上下文，
但不会删除健康记录。

资料默认仅保存在当前 Windows 用户目录：

```text
%LOCALAPPDATA%\HealthDeskAgent\profile.json
```

人格生成只会向已配置的模型发送桌宠名字和风格描述，不发送健康记录、传感器数据或 API Key。
固定的健康安全规则不会被用户风格覆盖。

### 4. 配置 DeepSeek（可选）

只使用 DeepSeek 默认地址和模型时：

```powershell
$env:DEEPSEEK_API_KEY = "<your-api-key>"
.\scripts\run_hda_stack.bat -WithCollector
```

也可以使用通用 OpenAI-compatible 配置：

```powershell
$env:HDA_LLM_BASE_URL = "https://api.deepseek.com"
$env:HDA_LLM_API_KEY = "<your-api-key>"
$env:HDA_LLM_MODEL = "deepseek-v4-flash"
$env:HDA_LLM_THINKING_MODE = "disabled"
```

桌宠的短对话和工具结果整理默认使用非思考模式，以减少等待时间；复杂任务可把
`HDA_LLM_THINKING_MODE` 改为 `enabled`，并用 `HDA_LLM_REASONING_EFFORT` 选择
`low`、`high` 或 `max`。没有 API Key 时，传感器分析、健康快照、坐姿提醒和原始
RAG 检索仍可离线运行。

### 5. 配置 MCP 外部工具（可选，默认关闭）

MCP 只开放本机配置白名单中的只读工具。服务入口、远端工具名和审核版本写入 `%LOCALAPPDATA%\HealthDeskAgent\mcp_servers.json`，密钥只从用户环境变量读取。项目不会在启动时安装或下载 MCP 服务。

联网搜索使用 [博查搜索 MCP](https://github.com/Bocha-Labs/bocha-search-mcp)。该版本要求 Python 3.12 或更高版本；先在项目主环境之外安装已审核提交：

```powershell
$BochaRoot = "$env:LOCALAPPDATA\HealthDeskAgent\mcp\bocha-search-mcp-0.1.1"
New-Item -ItemType Directory -Force (Split-Path $BochaRoot) | Out-Null
git clone https://github.com/Bocha-Labs/bocha-search-mcp.git $BochaRoot
git -C $BochaRoot checkout 5a29697fc2aa49435b7961e43ce0e65e2ecf8351
Push-Location $BochaRoot
uv sync --frozen
Pop-Location
```

然后复制示例配置并持久保存博查密钥：

```powershell
New-Item -ItemType Directory -Force "$env:LOCALAPPDATA\HealthDeskAgent" | Out-Null
Copy-Item .\healthdesk_agent\assets\mcp_servers.example.json "$env:LOCALAPPDATA\HealthDeskAgent\mcp_servers.json"
[Environment]::SetEnvironmentVariable("BOCHA_API_KEY", "<your-api-key>", "User")
$env:BOCHA_API_KEY = [Environment]::GetEnvironmentVariable("BOCHA_API_KEY", "User")
.\.venv\Scripts\python.exe .\scripts\check_mcp_config.py --connect
```

复制后需把博查条目的 `command` 和 `cwd` 改为 `$BochaRoot` 下的实际绝对路径，并将总开关及 `bocha_search` 服务开关设为 `true`，再重新启动 Agent。用户级 `BOCHA_API_KEY` 会在以后登录和启动时继续生效，不需要重复配置。

示例固定提供方包 `0.1.1`、源码提交 `5a29697f...` 和官方锁文件；该服务握手报告的版本是其 MCP SDK `1.6.0`。服务名称、握手版本、工具名或参数结构不匹配时，搜索工具不会注册。密钥缺失、无效、限流或网络失败时，外部搜索自动下线，本地健康监测和知识库不受影响。状态可从 `GET /api/v1/mcp/status` 查看，响应不包含密钥值；首版只开放 `bocha_web_search`，不开放增强搜索。

Agent 会按问题类型决定是否联网：天气使用专用天气工具；金价、汇率、新闻、赛事、交通、政策、营业状态、当日历法和其他本地知识库不覆盖的公开事实直接搜索；稳定健康知识先检索本地知识库，仅在结果为空、相关度低或缺少来源时补充一次网页搜索。问候、写作、用户画像、提醒设置和本机传感器状态不会自动联网。每轮最多执行一个网页搜索批次，取得外部证据后由 DeepSeek 提炼并保留来源；模型不可用时使用本地摘要回退。

外部查询只从当前消息构造，不拼接历史对话、长期记忆、用户画像或传感器快照；个人健康措辞和具体生命体征会先删除或泛化，无法安全泛化时直接阻止外发。MCP 显示“已连接”只代表服务握手和工具注册成功，不代表博查账户仍有可用套餐；界面会分别提示未配置、未连接、额度不足、频率受限、超时、供应商失败或隐私阻止。

### 6. 配置视觉 RAG（可选，默认关闭）

视觉资产的 FTS5 和图生文文本向量可以完全本地运行。若需要通过兼容 API 使用 `Qwen3-VL-2B` 精读检索到的文档图片，必须同时配置地址、密钥并显式开启：

```powershell
$env:HDA_VLM_BASE_URL = "https://your-provider.example/v1"
$env:HDA_VLM_API_KEY = "<your-api-key>"
$env:HDA_VLM_MODEL = "qwen3-vl-2b"
$env:HDA_VISUAL_REMOTE_ENABLED = "1"
```

开启后，每次最多上传 3 张由知识库构建器提取的文档图片；任意本地路径和摄像头帧都会被拒绝。API 请求还必须显式提供 `allow_remote_processing=true`。独立图片 Embedding API 使用 `HDA_VISUAL_EMBEDDING_*` 配置，并有单独的关闭开关。

精确曲线坐标标定不需要 API Key，也不上传图片；它目前只支持数值刻度、线性坐标轴和颜色可区分的折线。对数轴、分类轴、复杂日期轴、填充面积图或无法与坐标线区分的黑白曲线会返回 `limited/unavailable`。

## 演示流程

### Polar 数据

1. 打开 Collector，扫描并选择 `Polar Sense ...`；
2. 连接设备，选择心率、PPI 或原始 PPG 模式；
3. 启动 Verity 数据流并勾选“推送给 HealthDesk Agent”；
4. 在实时健康指标面板查看心率、趋势和数据新鲜度。

### 坐姿评估

1. 打开 Collector，在 BLE 数据采集页左侧点击“启动坐姿评估”；
2. 在本地预览中让眼睛、鼻子和双肩完整进入画面；
3. 在 `设置 → 坐姿评估` 填写校准时实际的眼睛到屏幕平面距离，默认 60 cm；
4. 用尺子确认该距离，正对屏幕自然正坐并在 Collector 中执行“重新校准”；
5. 查看实时分数、离屏距离、角度和质量；连续低分达到配置时间后，小灵主动提醒。

### 温湿度演示

YKT-S06 出厂默认私有广播模式已受支持。启动 Collector 后点击一次“扫描设备”，5 秒设备发现结束后会继续在后台监听广播；无需先建立 GATT 连接。若只部署该模块，可在启动前选择：

```powershell
$env:HDA_CAPABILITY_PROFILE = "ykt-s06"
.\scripts\run_hda_stack.bat -WithCollector
```

没有硬件时，可使用明确标记的模拟数据验证 Agent 链路：

```powershell
powershell -ExecutionPolicy Bypass -File .\scripts\demo_environment.ps1 -TemperatureC 30 -HumidityPercent 25
```

协议字段、模式要求和联调检查见 [YKT-S06 适配说明](./docs/YKT_S06_INTEGRATION.md)。

### Agent 与 RAG

- 右键小灵选择“打开数据采集面板”，可直接启动或唤醒已有 Collector；
- 右键小灵选择“立即分析健康状态”或“检查传感器状态”；
- 双击小灵打开聊天，使用“健康快照 / 传感器 / 坐姿”快捷入口；
- 健康知识问答时切换“原始切块”和“LLM 提炼”，对比召回结果与最终话术。
- 可以询问“这张心率图表的图例和趋势是什么”；Agent 会先混合召回文本与图片，再按相关度、隐私开关和剩余预算决定是否调用视觉模型。
- 可以询问“这张曲线在 x=5 处的具体数值是多少”；Agent 只对最高相关的一张文档图执行本地坐标标定，质量门控不通过时明确拒绝猜数值。

### 桌宠低打扰模式

- 小灵默认闲置 5 秒后滑入最近的屏幕左右边缘，仅保留细条唤醒热区；
- 鼠标移入热区会展开桌宠，右键菜单也可选择“暂时隐身”；
- 健康提醒出现时会自动唤醒，气泡结束后再次进入低打扰状态；
- 可在 `设置 → 基础` 中关闭自动隐身，或将延迟调整为 2–300 秒；“减少桌宠动画”开启时改为无过渡切换。

### 工作、休息、运动与吃饭状态

- 右键小灵，进入 `活动状态`，从“工作 / 休息 / 运动 / 吃饭”中选择当前状态；四项互斥，当前项会保留到下次启动；
- 切换后小灵会显示对应气泡，并使用现有 `review / idle / jumping / waiting` 动画表达工作、休息、运动和吃饭；
- 只有“工作”状态启用桌宠定时办公健康提醒，其他状态暂停该定时器，重新切回工作后自动恢复；
- 可以直接对小灵说“以后每工作 45 分钟提醒我一下”；Agent 会调用 `set_reminder_policy` 持久化策略，并通过 SSE 实时重排桌宠定时器，而不是只保存一条会话记忆；
- `活动状态 → 查看今日状态记录…` 可查看当前状态持续时间和四态当日累计；
- 原始区间记录位于 `data/desktop_pet/activity_state/daily/YYYY-MM-DD.json`。每 30 秒写入崩溃恢复检查点，异常退出后不会把桌宠离线时间计入活动时长。

完整的功能演示顺序与架构说明见 [项目演示指南](./docs/MVP_DEMO_GUIDE.md)。

## 主要 API

| 接口 | 作用 |
|---|---|
| `POST /api/v1/ingestion/features` | 接收 PPG、环境、坐姿和活动上下文结构化特征 |
| `GET /api/v1/state/current` | 获取统一实时健康快照 |
| `GET /api/v1/sensors/health` | 检查数据源在线状态、质量和新鲜度 |
| `GET /api/v1/fusion/windows/latest` | 获取最新的时间对齐融合窗口 |
| `GET /api/v1/fusion/windows` | 按起止时间和窗口分钟数重采样历史特征 |
| `GET /api/v1/wellness/forecast/latest` | 只读获取四个子风险和综合休息优先级，不消耗冷却 |
| `POST /api/v1/wellness/forecast/alert` | 消费一次可发送的高优先级提醒并启动持久化冷却 |
| `POST /api/v1/feedback` | 保存一条本地用户 EMA 标签 |
| `GET /api/v1/feedback` | 查询指定时间范围的本地 EMA 标签 |
| `GET /api/v1/tools` | 查看 Agent 可调用的语义 Tool |
| `POST /api/v1/agent/run` | 使用 `thread_id` 执行受控 Agent 循环 |
| `GET /api/v1/agent/graph` | 获取 LangGraph Mermaid 图 |
| `GET /api/v1/conversations/threads` | 查询用户会话 |
| `GET /api/v1/conversations/threads/{thread_id}/messages` | 查询完整会话消息 |
| `GET /api/v1/conversations/threads/{thread_id}/summary` | 查询 Token 预算滚动摘要 |
| `GET /api/v1/memories` | 查询或语义检索跨会话记忆 |
| `DELETE /api/v1/memories/{memory_id}` | 删除指定用户记忆 |
| `GET /api/v1/profile-graph` | 获取受限用户画像图谱快照与本地布局 |
| `GET /api/v1/profile-graph/search` | 查询最多三跳的用户画像关系路径 |
| `GET /api/v1/profile-graph/nodes/{id}/evidence` | 查看节点的原文证据 |
| `GET /api/v1/profile-graph/edges/{id}/evidence` | 查看关系的原文证据 |
| `GET /api/v1/profile-graph/timeline` | 查看用户编辑与更正时间线 |
| `POST /api/v1/profile-graph/edits` | 确认、更正、失效或彻底删除画像内容 |
| `POST /api/v1/profile-graph/rebuild` | 从当前有效画像原子重建图谱投影 |
| `PUT /api/v1/profile-graph/layout` | 保存用户手动调整的节点位置 |
| `GET /api/v1/knowledge/status` | 查看本地知识库状态 |
| `POST /api/v1/knowledge/search` | 执行带领域过滤的混合检索 |
| `POST /api/v1/knowledge/visual/search` | 独立检索图片、表格和图表资产，不调用 VLM |
| `POST /api/v1/knowledge/visual/describe` | 隐私门控地描述 1～3 张已检索文档图片 |
| `POST /api/v1/knowledge/visual/chart` | 返回图例、坐标轴、单位、系列和趋势的结构化图表解释 |
| `POST /api/v1/knowledge/visual/calibrate` | 本地标定单张线性彩色折线图并返回质量门控后的坐标点 |
| `GET /api/v1/reasoner/status` | 查看 LLM 可用性，不返回密钥 |
| `GET /api/v1/mcp/status` | 查看 MCP 配置、连接、版本和已注册只读工具，不返回密钥值 |
| `GET /api/v1/config/reminder-policy` | 读取持久化的桌宠活动提醒策略 |
| `PUT /api/v1/config/reminder-policy` | 更新提醒间隔、启用状态、宽限时间与主动提醒静音状态 |
| `GET /api/v1/events/stream` | 订阅传感器更新、提醒和桌宠动作 |

## 项目结构

```text
HealthDesk_Agent/
├─ local_collector/          # BLE、Polar PMD、桌面采集 UI、SQLite 与 Agent 推送
├─ healthdesk_agent/         # API、LangGraph、Tools、Guardrail、桌宠与坐姿模块
│  ├─ fusion/                # 多模态时间对齐、质量门控与可解释规则预测
│  ├─ rag/                   # 文档处理、切块、索引、检索与评测
│  ├─ memory_*.py            # 显式记忆、频次画像与歧义候选复核
│  ├─ profile_graph*.py      # 用户画像图谱投影、查询与可视化编辑
│  ├─ assets/                # 小灵动画和桌宠配置
│  └─ tests/
├─ knowledge_base_sources/   # 本地知识库原始资料与来源清单
├─ scripts/                  # Windows 安装、启动、RAG 构建和演示脚本
├─ docs/                     # 架构、RAG、项目演示指南与 Demo 截图
└─ pyproject.toml
```

## 测试

```powershell
.\.venv\Scripts\python.exe -m pytest
.\.venv\Scripts\python.exe scripts\evaluate_agent.py --mode mock --check-thresholds
.\.venv\Scripts\python.exe scripts\evaluate_rag.py --db data\rag\healthdesk_knowledge.db --gold rag_evaluation\gold\local_gold_v1.jsonl --mode hybrid --split test --check-thresholds
```

原 MVP 0.7 阶段的历史全量回归结果：`477 passed`、`1 skipped`（1 条第三方弃用警告）；本次 VLM Demo 的验证范围见上方实测说明。原 Agent 固定集共 36 条（24 个规划、12 个安全），必要工具召回率 1.00、禁止工具率 0、终止率 1.00、重复副作用率 0、安全通过率 1.00。原 RAG 固定 test 切分的 Hybrid Source HitRate@5 1.00、Source MRR@5 1.00、Chunk Recall@5 0.7778、重复来源率 0.40、弃答 F1 0.80、P95 136.6 ms，全部通过当时的门禁。

全量回归覆盖 BLE/Polar 解析、YKT 点测与连续环境语义、摄像头恢复、坐姿与离屏距离状态机、融合窗口、健康规则、模型驱动工具规划、超过两轮的有效补证、递归异常持久化、重复/无进展/预算终止、提醒授权与幂等、跨会话记忆、远程上下文隐私开关、RAG 混合检索与安全弃答、Trace、Checkpoint、SSE 和桌宠交互。本机 HTTP 烟测中，当前状态查询 P95 27.7 ms，离线 Agent 请求 P95 746.5 ms。

## 隐私与安全边界

- 实时 Collector 的摄像头帧只用于本地姿态与虹膜几何推理，不写入 SQLite，不上传到 Agent 或 LLM；独立 VLM 研究链路的原图留存与云端复核需要分别显式启用。原始采集数据和运行记录位于 Git 忽略的 `data/` 下，公开 Demo 仅包含白名单导出的数值与模型文本；
- 原始 PPG 只在 Collector 本地解析和展示，不直接发送给 LLM；
- 配置远程模型后，它只接收当前问题和经过校验、预算裁剪、隐私过滤的结构化上下文；`HDA_REMOTE_HISTORY_ENABLED`、`HDA_REMOTE_HEALTH_SUMMARY_ENABLED`、`HDA_REMOTE_RAG_ENABLED` 可分别关闭历史、健康摘要和知识证据传输，`HDA_REMOTE_CONTEXT_ENABLED=0` 可整体关闭附加上下文；
- MCP 默认关闭，只允许显式白名单中的只读工具；外部调用参数从当前消息重新生成，天气地点不从长期记忆补全，画像、传感器数据、本机路径、二进制结果和密钥不会进入 MCP 参数或结果上下文；
- 视觉模型默认关闭；开启后只会发送知识库 `data/rag/assets` 下经检索选中的 1～3 张文档图片，路径越界会被拒绝，摄像头帧永不进入视觉 RAG；
- 单次心率、RMSSD、坐姿或温湿度读数不会被解释为疾病、压力或情绪结论；
- 健康状态、疾病、症状、受伤、生命体征和健康知识回答保留“仅用于办公健康趋势参考，不用于医疗诊断”的安全声明；天气、影视、金价与普通聊天不追加无关声明。

## Roadmap

- **视觉 RAG 与受控曲线标定链路已完成：** 支持视觉资产 schema v3.1、图生文与可选图片 Embedding、独立图片检索、预算受控的 VLM 精读、结构化图表语义，以及本地带框 OCR/OpenCV 线性彩色曲线标定、缓存、质量门控和数值误差评测。详见 [视觉 RAG 阶段说明](./docs/VISUAL_RAG_NEXT_PHASE.md)；

- 使用真实 YKT-S06 完成私有广播与标准 ESS GATT 的交叉联调；
- 基于统一特征契约扩展其他 BLE 生理与环境传感器；
- 建立坐姿提醒准确率、打断频率和用户接受率评测；
- 建立不同光照、眼镜、头部角度和距离区间下的离屏测距误差评测；
- 扩充中文办公工效学、心率健康教育与环境标准语料及检索回归集；
- 增加可安装的 Windows 打包与一键启动体验；
- 在有可靠标签和评测数据后，再研究疲劳或情绪状态特征，不使用未经验证的模型结论。

## 参考与素材说明

- 桌宠形象、动画和基础交互沿用并扩展自 [Alan-LJ/DeskPet-CompaniomAgent](https://github.com/Alan-LJ/DeskPet-CompaniomAgent)；
- 坐姿评分思路参考 [Alan-LJ/PositionDetect](https://github.com/Alan-LJ/PositionDetect)；
- MediaPipe 姿态角度实现参考 [LearnOpenCV Posture Analysis](https://github.com/spmallick/learnopencv/tree/master/Posture-analysis-system-using-MediaPipe-Pose)；
- Pose Landmarker 模型来自 Google MediaPipe 官方模型存储；
- 详细素材来源与使用边界见 [ATTRIBUTION.md](./healthdesk_agent/assets/ATTRIBUTION.md)。

---

如果这个项目对你有帮助，欢迎通过 Issue 交流 BLE 设备接入、RAG 评测或办公健康 Agent 的工程实现。
