<div align="center">
  <img src="healthdesk_agent/assets/frames/waving/03.png" alt="桌宠小加挥手问好" width="106">
  <h1>HealthDesk Agent</h1>
  <p><strong>小加，你的桌面办公健康助手</strong></p>
  <p>Windows 桌宠 · 工位监测 · 主动提醒 · 健康问答</p>
  <p>
    <a href="#功能一览">功能</a> ·
    <a href="#环境感知与提醒">环境提醒</a> ·
    <a href="#今日电脑使用情况">今日统计</a> ·
    <a href="#快速开始">上手</a> ·
    <a href="#数据与隐私">隐私</a>
  </p>
</div>

**「我离屏幕有多远？办公室是不是太干了？」** 双击小加，随时查看最近一次有效读数。忙起来没空查看时，她也能根据你设置的工作间隔、坐姿评分、心率和温湿度主动提醒。

<table>
  <tr>
    <td width="40%" align="center"><img src="docs/assets/demo/xiaojia-dashboard.png" alt="实时健康指标，含当前心率、短时平均心率、坐姿、视距和温湿度"><br><strong>看读数</strong> · 数据来源和更新时间</td>
    <td width="60%" align="center"><img src="docs/assets/demo/xiaojia-work-break.png" alt="工作约 45 分钟后，小加提醒起身活动"><br><strong>收提醒</strong> · 工作间隔由你设置</td>
  </tr>
</table>

> **版本说明**　当前 `main` 可运行桌宠、采集器、健康问答和头眼回放。今日电脑使用情况、会议勿扰、独立屏幕守护和四套主题已在开发版实现，尚未随 `main` 发布。本文统一使用「小加」作为桌宠名，公开版可在首次设置时填写。界面配图使用示例数据，头眼实验单独标注。

## 功能一览

| 想做什么 | 在哪里使用 | 需要什么 |
| --- | --- | --- |
| 记录工作、休息、运动和吃饭 | 右键小加 → 活动状态 → 查看今日状态记录 | 手动切换状态，无需外设 |
| 调整定时提醒、自动隐身和说话风格 | 右键小加 → 设置 / 用户资料与桌宠风格 | 本地模板可用，模型可选 |
| 查看心率趋势和原始脉搏波形 | HealthDesk 健康 → 打开数据采集面板 | 蓝牙适配器和兼容设备，如 Polar Verity Sense |
| 检查环境并接收温湿度提醒 | 实时健康指标 / 设置 → 环境阈值 | 兼容的温湿度传感器，或[模拟环境读数](#模拟环境读数) |
| 评估坐姿、估计眼屏距离 | 数据采集面板 → 启动坐姿评估 → 重新校准 | 普通摄像头、视觉依赖和个人校准 |
| 问健康问题，查阅资料来源 | 双击小加 → 聊天窗口 | 本地知识库可独立检索，模型可选 |
| 检查或修改小加记住的内容 | HealthDesk 健康 → 打开用户画像 | 本机保存的偏好、目标和相关证据 |
| 逐帧查看头眼判断过程 | [离线实验回放](#头眼实验回放) | 自带脱敏样例，无需摄像头或 API Key |

## 环境感知与提醒

小加把工位实测的**温度**和**相对湿度**分别与个人设置比较。两间办公室即使一样热，空气偏干和湿度偏高时，提醒的内容也会不同。

<table>
  <tr>
    <td width="50%" align="center"><img src="docs/assets/demo/xiaojia-dry-air.png" alt="室温偏高、空气偏干，建议通风或调低空调，并注意补水。"><br><strong>偏热、偏干</strong> · 提醒通风、调整空调和补水</td>
    <td width="50%" align="center"><img src="docs/assets/demo/xiaojia-environment-reminder.png" alt="室温偏高、湿度较大，小加提醒开窗通风或开启除湿机"><br><strong>偏热、偏湿</strong> · 提醒通风或除湿</td>
  </tr>
</table>

- **舒适区可改。** 右键小加 → **设置 → 环境阈值**。产品默认范围为 **22–26 °C**、**40–60% RH**。任一项超出范围，且读数质量合格，就进入提醒判断。静音和冷却会影响是否实际弹出。
- **先看测量时间。** 连续数据默认超过 5 分钟就标为过期。单次点测保留测量时间，默认最多 8 小时内用作环境背景。定时快照按设备刷新周期判断有效期。
- **随时查询。** 打开「实时健康指标」，或问小加「这个湿度是什么时候测的？」如果读数长时间没有更新，请检查设备连接。

<details>
<summary><strong>查看环境阈值、提醒间隔和坐姿设置</strong></summary>

<table>
  <tr>
    <td width="50%" align="center"><img src="docs/assets/demo/xiaojia-settings-environment.png" alt="环境阈值设置，可分别调整温度和相对湿度上下限"><br>温湿度上下限</td>
    <td width="50%" align="center"><img src="docs/assets/demo/xiaojia-settings-general.png" alt="工作提醒间隔、提醒确认宽限、自动隐身和静音开关"><br>提醒、静音和贴边隐身</td>
  </tr>
</table>

[查看坐姿评估设置](docs/assets/demo/xiaojia-settings-posture.png) · [温湿度传感器适配说明](docs/YKT_S06_INTEGRATION.md)

</details>

## 小加怎样陪你工作

### 活动记录与休息提醒

选择「工作」后，默认每 **45 分钟**检查一次是否需要提醒。切换到「休息」「运动」或「吃饭」后，工作提醒暂停。可以在设置中修改间隔，也可以对小加说「以后每工作 50 分钟提醒我一下」。

<table>
  <tr>
    <td width="49%" align="center"><img src="docs/assets/demo/xiaojia-activity.png" alt="今日活动状态及工作、休息、运动和吃饭的累计时长"><br><strong>今日活动状态</strong>记录你手动选定的状态</td>
    <td width="51%" align="center"><img src="docs/assets/demo/xiaojia-health-menu.png" alt="小加右键菜单及开发版 HealthDesk 健康子菜单"><br><strong>右键菜单</strong>集中打开常用窗口，图为开发版</td>
  </tr>
</table>

小加可以拖动。开启自动隐身后，默认闲置 5 秒就会贴到屏幕边缘。将鼠标移到边缘细条即可唤回。想让她常驻，可在 **设置 → 基础** 中取消「闲置后贴边隐身」。

### 心率、坐姿和视距

打开采集面板，可以在一处连接蓝牙设备、查看心率和信号质量、展开原始波形，也可以单独启动摄像头评估。采集器还提供蓝牙文件接收、串口和局域网上传入口。

![采集面板示意，左侧管理蓝牙设备和坐姿评估，右侧显示心率、环境读数和三通道 PPG 波形](docs/assets/demo/xiaojia-collector.png)

| 信号 | 小加如何使用 |
| --- | --- |
| 心率与脉搏波 | 读取当前心率、30 秒和 60 秒均值。Polar Verity Sense 可采集光电容积脉搏波（PPG）及脉搏间期（PPI）。心率读数达到设置的关注条件时，小加会提示留意。原始波形留在采集端。 |
| 坐姿 | 正对摄像头自然坐好，建立个人基线。采集面板的默认提醒条件为有效评分连续 60 秒低于 80 分，采样中断会重置累计。 |
| 眼屏距离 | 用尺子确认校准距离，再由双眼虹膜几何估计。默认关注线为 50 cm，连续 60 秒过近才进入提醒判断。遮挡、反光或角度过大时可能没有读数。 |

这些数值是可调整的产品参数。更换用户、摄像头位置或屏幕角度后，请重新校准。[查看坐姿提醒示意](docs/assets/demo/xiaojia-posture-low-score-reminder.png)

### 健康问答与个人记忆

“现在的心率是多少？”需要最近一次有效读数。“久坐后可以怎样活动？”适合查阅办公健康资料。小加能调用不同工具回答这两类问题。聊天窗口可切换「原始切块」和「LLM + 自动 RAG」，检查检索到的原文、来源和可用页码。

<table>
  <tr>
    <td width="41%" align="center"><img src="docs/assets/demo/xiaojia-chat-rag-mode-switch.png" alt="聊天窗口中的健康快照和回答模式切换"><br>查看回答依据</td>
    <td width="59%" align="center"><img src="docs/assets/demo/xiaojia-graph.png" alt="示例用户画像图谱展示偏好和目标，右侧可确认、更正、失效或删除"><br>在画像图谱中核对偏好、目标和证据</td>
  </tr>
</table>

小加还能把同一时段的心率、坐姿、环境和活动放在一起分析，给出休息优先级和判断理由。数据不足时会标明缺失的证据。

在「用户资料与桌宠风格」中可以更改称呼和表达方式，例如「温柔简洁，提醒时直接告诉我原因」。未配置模型时可用本地模板预览。[查看资料设置](docs/assets/demo/xiaojia-profile.png) · [了解本地知识库](docs/RAG_KNOWLEDGE_BASE.md)

## 开发版预览

### 今日电脑使用情况

右键小加 → **HealthDesk 健康 → 今日电脑使用情况**。窗口从当地零点统计到最近一次有效采样，每 10 秒更新，也可按 **F5**。需要先在「办公活动与勿扰」中启用本地桌面活动判断。

![今日电脑使用情况，展示累计活跃、空闲与锁屏、最长连续活跃、应用分类、近七天趋势、分时时间轴和四类提醒](docs/assets/demo/xiaojia-desktop-usage.png)

图中记录了 **9 小时 21 分钟**，其中前台活跃 **6 小时 34 分钟**，空闲或锁屏 **2 小时 47 分钟**。会议可能与活跃时段重叠，不能重复相加。把鼠标移到图表上，可以查看每个时段或应用类别的具体时长。

- **最长连续活跃**允许在应用之间切换。空闲、锁屏、状态未知和采样中断会分段。它与手动「工作」状态的提醒计时分开计算。
- **全天时间轴**每格 15 分钟，分别显示活跃、空闲或锁屏、状态未知和无记录。空闲不代表已经休息。升级前只有日汇总的时段不会补画。
- **今日提醒**按坐姿、视距、健康和环境计次。同一弹窗同时提示两种风险时，两类各记一次。模拟提醒不计入。

### 会议勿扰与屏幕守护

开会或共享屏幕时，小加可以暂缓主动提醒。会议结束后，先重新检查读数和活动状态。比如开会时温度偏高，散会时已回到舒适区，之前那条提醒就会取消。重要演示前也可以手动开启会议模式。[查看办公活动与勿扰设置](docs/assets/demo/xiaojia-preferences.png)

独立屏幕守护默认每 **20 秒**测量一次，连续异常才提醒。它使用独立的判断条件。小加也会为通过提醒规则的坐姿、视距、健康或环境风险说明具体原因。[查看守护控制台](docs/assets/demo/screen-guard-demo.png)

![模拟桌面同时出现坐姿与视距风险，右上角给出数值和关闭本次按钮，背景短暂变色](docs/assets/demo/xiaojia-alert-preview.png)

**弹窗显示 3 秒，屏幕在第 5 秒恢复原色。** 点击「关闭本次」可提前结束提醒，监测继续。弹窗消失后仍可通过右键菜单或守护托盘关闭本次变色。图中为模拟桌面。

### 四套主题与昼夜切换

按电脑当地时间，07:00 启用「林间薄荷」，19:00 切换为「极夜星河」。右键进入「界面主题」可手动选择任一配色，独立 Qt 窗口可按 `Ctrl+Shift+T`。手动选择持续到再次切换或下一个昼夜分界。

<details>
<summary><strong>对比晨光暖杏、林间薄荷、晴海脉动和极夜星河</strong></summary>

![四款主题下同一健康看板的日间与夜间配色对照](docs/assets/demo/xiaojia-themes.png)

</details>

## 快速开始

推荐 **Windows 11、Python 3.12、Git**。在 PowerShell 中执行以下命令。安装依赖需要联网，基础桌宠和离线回放无需购买传感器或配置云端密钥。

```powershell
git clone https://github.com/Alan-LJ/HealthDesk_Agent.git
Set-Location HealthDesk_Agent
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e .
.\scripts\run_hda_stack.bat
```

启动后会打开桌宠并在本机运行 Agent。首次填写名称和说话风格，保存后双击小加开始对话。可在本机浏览器访问 `http://127.0.0.1:8000/docs` 查看接口。

### 模拟环境读数

没有温湿度传感器也能体验环境提醒。在**测试环境**中启动上述服务，再在项目目录运行以下命令。脚本会向本机 Agent **写入一条模拟记录**，温度为 30 °C，相对湿度为 25%。请避免与正式采集记录混用。

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\demo_environment.ps1 -TemperatureC 30 -HumidityPercent 25
```

打开「实时健康指标」检查温湿度，再问「现在办公室的温湿度怎么样？」按默认设置，温度高于上限，湿度低于下限。如果没有出现气泡，请检查主动提醒是否静音或仍在冷却。

<details>
<summary><strong>接入真实设备、安装坐姿评估或建立本地知识库</strong></summary>

**采集器**　已启动桌宠时，直接从「HealthDesk 健康 → 打开数据采集面板」进入。需要从头同时启动服务、桌宠和采集器时，改用以下启动命令，避免重复启动服务。

```powershell
.\scripts\run_hda_stack.bat -WithCollector
```

**坐姿与视距**　安装视觉依赖，重新打开采集面板，再点击「启动坐姿评估」。首次使用请正对摄像头，让头部和双肩入镜。

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\install_posture.ps1
```

**本地知识库**　安装文档解析和检索依赖，再从仓库资料建立索引。首次运行可能需要下载模型。

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\install_rag.ps1
.\.venv\Scripts\python.exe .\scripts\build_knowledge_base.py
```

[模型、外部工具和 API 配置](docs/engineering-guide.md) · [RAG 评测方法](docs/RAG_EVALUATION_GUIDE.md)

</details>

## 头眼实验回放

**为什么测到 42.4 cm，却没有发出近距提醒？** 打开片段 07，左侧是整段的距离估计，中央是当前帧，右侧说明证据是否充分。这个例子中，几何测距提示距离偏近，但画面无法确认使用者正在看主屏，实验系统保留判断。

```powershell
.\.venv\Scripts\python.exe .\scripts\run_head_eye_demo.py
```

![头眼回放片段 07，距离估计与注视证据分别列出，最终因证据不足保留判断](docs/assets/demo/head-eye-vlm-demo.png)

公开样例包含 **12 段、48 帧**的单人实验结果。中间的人像为脱敏示意，数值和模型文本来自历史实验。48 帧的注视方向均未能确认。回放不会打开摄像头、调用云端或向桌宠发送提醒。[实验方法与局限](docs/head-eye-demo.md)

## 数据与隐私

| 场景 | 数据如何处理 |
| --- | --- |
| 日常坐姿评估 | 摄像头画面在本机处理，给 Agent 的是评分、距离、角度和质量等结构化信息。 |
| 电脑使用统计（开发版） | 在本机按类别和时段汇总，保留最近 7 个自然日。统计库不保存窗口标题、网页地址或聊天内容。可选的 ActivityWatch 有独立的存储设置。 |
| 对话与知识检索 | 配置远程模型后，当前问题及允许的上下文可能发给服务商。可分别关闭历史、健康摘要和知识证据的传输。外部工具默认关闭。 |
| 独立视觉实验 | 采集脚本可能把原始帧保存到本地。主动选择云端视觉复核时会发送选定的画面。只想查看结果时使用上面的离线回放。 |

HealthDesk 用于办公习惯记录和健康趋势参考，不提供医疗诊断。空闲时长、应用切换次数和单次生理读数都不能用来判定疲劳、情绪或工作质量。

## 开发与贡献

- [开发指南](docs/engineering-guide.md) · [Agent 架构](docs/agent_architecture.md) · [传感器插件](docs/PLUGIN_ARCHITECTURE.md)
- [知识检索](docs/RAG_KNOWLEDGE_BASE.md) · [视觉 RAG](docs/VISUAL_RAG_NEXT_PHASE.md) · [Agent 评测](agent_evaluation/README.md)
- [反馈问题](https://github.com/Alan-LJ/HealthDesk_Agent/issues) 时请注明运行版本和复现步骤，移除密钥、个人健康记录和原始摄像头画面。

桌宠形象与交互沿用 [DeskPet-CompaniomAgent](https://github.com/Alan-LJ/DeskPet-CompaniomAgent)。坐姿评分参考 [PositionDetect](https://github.com/Alan-LJ/PositionDetect) 和 [LearnOpenCV](https://github.com/spmallick/learnopencv/tree/master/Posture-analysis-system-using-MediaPipe-Pose)。模型及素材使用范围见[素材说明](healthdesk_agent/assets/ATTRIBUTION.md)。
