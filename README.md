<div align="center">
  <img src="https://raw.githubusercontent.com/Alan-LJ/HealthDesk_Agent/0d8d450c9447bcc0b5d1200f0961d71b3b0ecf18/qi-wave.png" alt="齐先生手持书卷，挥手问好" width="106">
  <h1>HealthDesk Agent</h1>
  <p><strong><a href="https://healthdesk-companion.royalcupcake128.chatgpt.site/">访问 HealthDesk 产品官网</a></strong></p>
  <p><strong>以人为中心的多模态主动智能（Human-Centered Multimodal Proactive Intelligence）。</strong></p>
  <p>硬件赋予智能体感知现实的能力，大模型赋予它理解情境的能力，而人文社科帮助我们回答智能体应该如何对待人。</p>
  <p><strong>当 AI 越来越善于帮助人完成工作时，我也希望它越来越懂得关心正在工作的人。</strong></p>
  <h3>你专注工作，齐先生关心你的状态。</h3>
  <p><strong>HealthDesk remembers your routine, senses how you're doing, and proactively cares for you in ways that fit you.</strong></p>
  <p><strong>记住你的工作习惯，感知你的身心状态，在需要时，以你喜欢的方式主动关心。</strong></p>
  <p>多模态健康感知 · 主动式健康干预 · 个性化交互 · 长期记忆 · 健康知识增强</p>
  <p>
    <a href="#功能一览">功能介绍</a> ·
    <a href="#系统架构">系统架构</a> ·
    <a href="#效果展示">效果展示</a> ·
    <a href="#快速开始">快速开始</a> ·
    <a href="#数据与隐私">数据与隐私</a>
  </p>
</div>

## 当你专注于工作，谁在关注你的健康？

写代码、赶论文、处理文档、参加会议……当我们沉浸在工作中，往往很难察觉自己正逐渐靠近屏幕，已经长时间保持不良坐姿，或是办公室的空气变得越来越干燥。

**HealthDesk Agent 希望让健康关怀自然地融入每一个工作日。**

HealthDesk 是一款面向个人办公场景的**主动式健康智能体（Proactive Health Agent）**。你可以从七位 Windows 桌面伙伴中[选择喜欢的形象](#切换桌宠形象)。HealthDesk 结合可穿戴设备、计算机视觉、工位环境传感器和活动记录，持续感知你的办公状态。

你可以告诉桌宠希望多久休息一次，也可以设置适合自己的温湿度范围。当坐姿评分持续偏低、离屏幕太近或工位环境超出舒适区时，桌宠会主动提醒。双击桌宠，就能查看最近的有效读数和测量时间。

> **主页示例**　下文由「齐先生」演示办公场景。图中的动作仅用于本页展示。公开版默认桌宠是「小加」，[七款可选形象](#切换桌宠形象)中不含齐先生。

<table>
  <tr>
    <td width="40%" align="center"><img src="docs/assets/demo/xiaojia-dashboard.png" alt="实时健康指标，含当前心率、短时平均心率、坐姿、视距和温湿度"><br><strong>看读数</strong> · 数据来源和更新时间</td>
    <td width="60%" align="center"><img src="https://raw.githubusercontent.com/Alan-LJ/HealthDesk_Agent/0d8d450c9447bcc0b5d1200f0961d71b3b0ecf18/qi-work-break.png" alt="专注 45 分钟后，齐先生伸个懒腰，邀请你起身走动两三分钟"><br><strong>收提醒</strong> · 工作间隔由你设置</td>
  </tr>
</table>

> **版本说明**　当前 `main` 支持七款桌宠、今日电脑使用情况、会议勿扰、独立屏幕守护和四套主题。公开版保留小加的动画，六款新增形象仅使用原创替代图。[查看桌宠素材与版权说明](#桌宠素材与版权)

## 功能一览

### 🌱 感知你的状态，主动关心你的健康

| 感知维度 | 桌宠能为你做什么 |
| --- | --- |
| ❤️ 生理状态 | 通过可穿戴设备获取心率及其变化趋势，在读数达到关注条件时提醒你留意。 |
| 🪑 坐姿健康 | 结合摄像头和个人校准基线，持续评估坐姿，提醒你及时调整。 |
| 👀 视觉健康 | 估计眼睛与屏幕之间的距离，在持续靠近屏幕时主动提醒。 |
| 🌡️ 办公环境 | 感知工位温湿度，根据个人舒适区提供针对性的环境改善建议。 |
| ⏱️ 工作节奏 | 结合你选择的工作状态和提醒间隔，提醒你适时起身活动。 |
| 🧠 个性化陪伴 | 记住你在对话中表达的偏好和目标，支持查看、更正或删除个人记忆。 |

<details>
<summary><strong>查看各项功能的操作入口与设备要求</strong></summary>

| 想做什么 | 在哪里使用 | 需要什么 |
| --- | --- | --- |
| 切换桌宠形象 | 右键桌宠 → 切换形象 → 选择角色 | 离线可用，自动记住上次选择 |
| 立即获得一句关怀 | 右键菜单或聊天输入框上方 → 现在关心我一下 | 不需要传感器或模型 |
| 记录工作、休息、运动和吃饭 | 右键桌宠 → 活动状态 → 查看今日状态记录 | 手动切换状态，无需外设 |
| 调整定时提醒、自动隐身和说话风格 | 右键桌宠 → 设置 / 用户资料与桌宠风格 | 本地模板可用，模型可选 |
| 查看心率趋势和原始脉搏波形 | HealthDesk 健康 → 打开数据采集面板 | 蓝牙适配器和兼容设备，如 Polar Verity Sense |
| 检查环境并接收温湿度提醒 | 实时健康指标 / 设置 → 环境阈值 | 兼容的温湿度传感器，或[模拟环境读数](#模拟环境读数) |
| 评估坐姿、估计眼屏距离 | 数据采集面板 → 启动坐姿评估 → 重新校准 | 普通摄像头、视觉依赖和个人校准 |
| 问健康问题，查阅资料来源 | 双击桌宠 → 聊天窗口 | 需先建立本地知识索引，模型可选 |
| 检查或修改桌宠记住的内容 | HealthDesk 健康 → 打开用户画像 | 本机保存的偏好、目标和相关证据 |
| 逐帧查看头眼判断过程 | [离线实验回放](#头眼实验回放) | 自带脱敏样例，无需摄像头或 API Key |

</details>

### 💬 一位能够感知、记忆和主动交流的桌面伙伴

**当你专注工作，逐渐靠近屏幕时**

> **齐先生**　离屏幕有些近了。往后坐一点，让肩膀也松一松吧。

**当办公室温度偏高、空气干燥时**

> **齐先生**　屋里有些热，空气也干。喝口水，再开窗通风或调低空调温度吧。

**当你希望调整自己的工作节奏时**

> **你**　以后每工作 50 分钟提醒我起来活动一下。
>
> **齐先生**　记下了。以后每工作 50 分钟，我就提醒你起来走走。

**当你想了解自己的身体状态时**

> **你**　我现在的心率怎么样？最近坐姿如何？

齐先生可以调用传感器工具，结合有效读数和坐姿评估结果回答。需要了解相关健康知识时，建好本地索引后还可以查阅检索到的原文、来源与页码。

*以上为典型交互示例。实际监测和回复取决于设备、校准、模型与知识库配置。部分提醒使用本地模板。*

## 系统架构

### ✨ What makes HealthDesk different?

| 核心能力 | 技术与价值 |
| --- | --- |
| **多模态感知 Perception** | 将蓝牙生理信号、视觉特征、环境读数与活动记录按观测时间对齐，综合评估休息优先级。 |
| **主动式智能 Proactivity** | 当读数或工作时长达到提醒条件时，Agent 可结合当前状态，决定立即提醒、延后复核或跳过本次提醒。 |
| **个性化记忆 Personalization** | 通过可查看、可修正的用户画像保留偏好与目标，在相关对话中按需检索。 |
| **知识增强 Grounding** | 按问题调用传感器工具或检索本地健康知识库，让读数和专业资料各有出处。 |
| **可信与隐私 Trust & Privacy** | 在本机处理日常坐姿画面，保留数据来源、工具调用和决策记录，方便核对提醒依据。 |

**齐先生为什么现在提醒我？** 即使还没到休息时间，持续离屏幕太近也可能触发提醒。询问「我现在需要休息吗？」时，综合评估还可以把同一时段的心率、坐姿、视距、温湿度与活动状态放在一起看。例如，用户声明正在运动时，综合评估会将静息心率这一项标为「未知」，并说明原因。

### 传感器与扩展方向

**温湿度和心率分别是环境感知和生理体征感知的接入示例。** HealthDesk 关注的是用户所处的环境、身体状态及人与屏幕的相对位置。随着设备开放更多测量能力，同一类感知任务可以采用不同的传感器与算法。

| 感知任务 | 当前公开版的实现 | 未来可扩展的能力 |
| --- | --- | --- |
| 环境感知 | 以 YKT-S05 为例，通过蓝牙读取工位温度和相对湿度。 | 接入二氧化碳（CO₂）传感器，记录工位空气中 CO₂ 浓度的变化。 |
| 生理体征感知 | 以 Polar Verity Sense 为例，读取心率，并可采集脉搏波（PPG）和脉搏间期（PPI）。 | 接入支持相应测量的可穿戴设备或专用仪器，获取血氧饱和度（SpO₂）、皮电活动（EDA）、血压等指标。 |
| 坐姿与视距感知 | 使用普通 RGB 摄像头，结合人体关键点、虹膜几何和个人校准，评估坐姿并估计眼屏距离。 | 将深度相机与视觉算法结合，利用深度信息估计三维坐姿，并在标定屏幕位置后测量眼睛到屏幕平面的距离。 |

右栏为后续研究与设备接入方向。接入新设备时，需要确认设备开放的协议或 API，适配数据格式、单位与时间戳，验证信号质量、校准方法和提醒规则。

[Agent 架构](docs/agent_architecture.md) · [传感器插件与数据路径](docs/PLUGIN_ARCHITECTURE.md) · [设备接入说明](docs/engineering-guide.md) · [本地知识库](docs/RAG_KNOWLEDGE_BASE.md)

### 一个更长远的愿景

**让 AI 从等待用户提问的助手，逐渐成为能够感知现实世界、理解个人需求、在适当时机主动提供帮助的智能伙伴。**

HealthDesk 从办公健康场景出发，探索个人 AI 智能体与可穿戴设备、环境传感器及未来智能硬件之间的协同方式。

*HealthDesk 用于日常办公健康管理与科研探索，不提供医疗诊断。*

## 效果展示

[环境感知与提醒](#环境感知与提醒) · [齐先生怎样陪你工作](#齐先生怎样陪你工作) · [今日电脑使用情况](#今日电脑使用情况) · [会议勿扰与屏幕守护](#会议勿扰与屏幕守护) · [四套主题](#四套主题与昼夜切换) · [头眼实验回放](#头眼实验回放)

### 环境感知与提醒

桌宠把工位实测的**温度**和**相对湿度**分别与个人设置比较。两间办公室即使一样热，空气偏干和湿度偏高时，提醒的内容也会不同。

<table>
  <tr>
    <td width="50%" align="center"><img src="https://raw.githubusercontent.com/Alan-LJ/HealthDesk_Agent/0d8d450c9447bcc0b5d1200f0961d71b3b0ecf18/qi-dry-air.png" alt="室温偏高、空气偏干，齐先生捧杯提醒补水，建议通风或调低空调温度"><br><strong>偏热、偏干</strong> · 提醒通风、调整空调和补水</td>
    <td width="50%" align="center"><img src="https://raw.githubusercontent.com/Alan-LJ/HealthDesk_Agent/0d8d450c9447bcc0b5d1200f0961d71b3b0ecf18/qi-environment-reminder.png" alt="室温偏高、湿度较大，齐先生摇着折扇，建议开窗通风或打开除湿机"><br><strong>偏热、偏湿</strong> · 提醒通风或除湿</td>
  </tr>
</table>

- **舒适区可改。** 右键桌宠 → **设置 → 环境阈值**。产品默认范围为 **22–26 °C**、**40–60% RH**。任一项超出范围，且读数质量合格，就进入提醒判断。静音和冷却会影响是否实际弹出。
- **先看测量时间。** 连续数据默认超过 5 分钟就标为过期。单次点测保留测量时间，默认最多 8 小时内用作环境背景。定时快照按设备刷新周期判断有效期。
- **随时查询。** 打开「实时健康指标」，或问齐先生「这个湿度是什么时候测的？」如果读数长时间没有更新，请检查设备连接。

<details>
<summary><strong>查看环境阈值、提醒间隔和坐姿设置</strong></summary>

<table>
  <tr>
    <td width="50%" align="center"><img src="https://raw.githubusercontent.com/Alan-LJ/HealthDesk_Agent/0d8d450c9447bcc0b5d1200f0961d71b3b0ecf18/qi-settings-environment.png" alt="环境阈值设置，可分别调整温度和相对湿度上下限"><br>温湿度上下限</td>
    <td width="50%" align="center"><img src="https://raw.githubusercontent.com/Alan-LJ/HealthDesk_Agent/0d8d450c9447bcc0b5d1200f0961d71b3b0ecf18/qi-settings-general.png" alt="工作提醒间隔、提醒确认宽限、自动隐身和静音开关"><br>提醒、静音和贴边隐身</td>
  </tr>
</table>

[查看坐姿评估设置](docs/assets/demo/xiaojia-settings-posture.png) · [YKT-S06 私有广播适配说明](docs/YKT_S06_INTEGRATION.md)

</details>

### 齐先生怎样陪你工作

#### 切换桌宠形象

右键桌宠，选择 **切换形象**。默认的小加保留动画，下面六款使用静态插画。切换即刻生效，重启后保留上次选择。默认称呼和语气跟随角色变化，你自定义的称呼、说话风格、聊天草稿和提醒设置会保留。

> **角色扩展**（可为用户提供获得版权后的动漫或影视角色形象）

<p align="center">
  <img src="healthdesk_agent/assets/characters/companions.png" width="600" alt="六款原创替代图。上排从左至右为暖芽、青砚、柚柚，下排为阿松、麦团、星羽。">
</p>

| 暖芽 · 花房小管家 | 青砚 · 书店店长 | 柚柚 · 水豚搭子 |
| --- | --- | --- |
| **阿松 · 耳机同桌** | **麦团 · 窗台狸花** | **星羽 · 抱星猫头鹰** |

点击右键菜单或聊天输入框上方的 **现在关心我一下**，即可收到符合当前活动状态的一条本地关怀气泡。勿扰期间也可以主动点击，自动提醒仍按原设置暂缓。

如果右键菜单缺少 **切换形象**，请先右键退出旧桌宠。不同目录的桌宠共用一个运行实例。已有 Agent 和采集器时，在本仓库根目录单独启动桌宠即可。

```powershell
.\scripts\run_hda_stack.bat -PetOnly
```

启动窗口会列出项目目录、桌宠实际 PID 和七款形象。桌宠会暂时显示两分钟。要让后端回复也使用新的角色设定，请确保 Agent 同样已更新。

#### 活动记录与休息提醒

选择「工作」后，默认每 **45 分钟**检查一次是否需要提醒。切换到「休息」「运动」或「吃饭」后，工作提醒暂停。可以在设置中修改间隔，也可以对齐先生说「以后每工作 50 分钟提醒我一下」。

<table>
  <tr>
    <td width="49%" align="center"><img src="docs/assets/demo/xiaojia-activity.png" alt="今日活动状态及工作、休息、运动和吃饭的累计时长"><br><strong>今日活动状态</strong>记录你手动选定的状态</td>
    <td width="51%" align="center"><img src="https://raw.githubusercontent.com/Alan-LJ/HealthDesk_Agent/0d8d450c9447bcc0b5d1200f0961d71b3b0ecf18/qi-health-menu.png" alt="齐先生伸手指引右键菜单，左侧展开 HealthDesk 健康子菜单"><br><strong>右键菜单</strong>集中打开常用窗口，图为交互示意</td>
  </tr>
</table>

你可以拖动桌宠。开启自动隐身后，默认闲置 5 秒就会贴到屏幕边缘。将鼠标移到边缘细条即可唤回。想让桌宠常驻，可在 **设置 → 基础** 中取消「闲置后贴边隐身」。

#### 心率、坐姿和视距

打开采集面板，可以在一处连接蓝牙设备、查看心率和信号质量、展开原始波形，也可以单独启动摄像头评估。采集器还提供蓝牙文件接收、串口和局域网上传入口。

![采集面板示意，左侧管理蓝牙设备和坐姿评估，右侧显示心率、环境读数和三通道 PPG 波形](docs/assets/demo/xiaojia-collector.png)

| 信号 | 桌宠如何使用 |
| --- | --- |
| 心率与脉搏波 | 读取当前心率、30 秒和 60 秒均值。Polar Verity Sense 可采集光电容积脉搏波（PPG）及脉搏间期（PPI）。心率读数达到设置的关注条件时，桌宠会提示留意。原始波形留在采集端。 |
| 坐姿 | 正对摄像头自然坐好，建立个人基线。采集面板的默认提醒条件为有效评分连续 60 秒低于 80 分，采样中断会重置累计。 |
| 眼屏距离 | 用尺子确认校准距离，再由双眼虹膜几何估计。默认关注线为 50 cm，连续 60 秒过近才进入提醒判断。遮挡、反光或角度过大时可能没有读数。 |

这些数值是可调整的产品参数。更换用户、摄像头位置或屏幕角度后，请重新校准。[查看齐先生舒展肩背的坐姿提醒示意](https://raw.githubusercontent.com/Alan-LJ/HealthDesk_Agent/0d8d450c9447bcc0b5d1200f0961d71b3b0ecf18/qi-posture-low-score-reminder.png)

#### 健康问答与个人记忆

“现在的心率是多少？”需要最近一次有效读数。“久坐后可以怎样活动？”适合查阅办公健康资料。齐先生能调用不同工具回答这两类问题。聊天窗口可切换「原始切块」和「LLM + 自动 RAG」，检查检索到的原文、来源和可用页码。

<table>
  <tr>
    <td width="41%" align="center"><img src="https://raw.githubusercontent.com/Alan-LJ/HealthDesk_Agent/0d8d450c9447bcc0b5d1200f0961d71b3b0ecf18/qi-chat-rag-mode-switch.png" alt="与齐先生对话，查看健康快照和切换回答模式"><br>查看回答依据</td>
    <td width="59%" align="center"><img src="docs/assets/demo/xiaojia-graph.png" alt="示例用户画像图谱展示偏好和目标，右侧可确认、更正、失效或删除"><br>在画像图谱中核对偏好、目标和证据</td>
  </tr>
</table>

在「用户资料与桌宠风格」中可以更改称呼和表达方式，例如「温柔简洁，提醒时直接告诉我原因」。未配置模型时可用本地模板预览。[查看资料设置](https://raw.githubusercontent.com/Alan-LJ/HealthDesk_Agent/0d8d450c9447bcc0b5d1200f0961d71b3b0ecf18/qi-profile.png) · [了解本地知识库](docs/RAG_KNOWLEDGE_BASE.md)

## 办公活动与桌面设置

### 今日电脑使用情况

右键桌宠 → **HealthDesk 健康 → 今日电脑使用情况**。窗口从当地零点统计到最近一次有效采样，每 10 秒更新，也可按 **F5**。需要先在「办公活动与勿扰」中启用本地桌面活动判断。

![今日电脑使用情况截图，累计活跃 5 小时 44 分钟，编程开发占活跃时间的 50%，并展示近七天趋势、今日时间轴和四类提醒](docs/assets/demo/xiaojia-desktop-usage.png)

截至 **17:25:45**，当天已记录 **17 小时 25 分钟**，其中累计活跃 **5 小时 44 分钟**，空闲或锁屏 **11 小时 41 分钟**。编程开发用时 **2 小时 52 分钟**，占活跃时间的 **50%**。会议可能与活跃时段重叠，不能重复相加。把鼠标移到图表上，可以查看每个时段或应用类别的具体时长。

- **最长连续活跃**允许在应用之间切换。空闲、锁屏、状态未知和采样中断会分段。它与手动「工作」状态的提醒计时分开计算。
- **全天时间轴**每格 15 分钟，分别显示活跃、空闲或锁屏、状态未知和无记录。空闲不代表已经休息。升级前只有日汇总的时段不会补画。
- **今日提醒**按坐姿、视距、健康和环境计次。同一弹窗同时提示两种风险时，两类各记一次。模拟提醒不计入。

### 会议勿扰与屏幕守护

右键桌宠，选择 **HealthDesk 健康 → 屏幕守护（启动或恢复监测）…**。首次使用请先校准坐姿与距离，再开始监测。暂停后再次选择该菜单项，有效校准可以直接复用。若摄像头仍在释放或勿扰尚未结束，窗口会提示等待原因。等待时再次暂停即可取消恢复。只想查看状态时，可在托盘选择 **显示屏幕守护**。

开会或共享屏幕时，桌宠可以暂缓主动提醒。会议结束后，先重新检查读数和活动状态。比如开会时温度偏高，散会时已回到舒适区，之前那条提醒就会取消。重要演示前也可以手动开启会议模式。[查看办公活动与勿扰设置](docs/assets/demo/xiaojia-preferences.png)

独立屏幕守护默认每 **20 秒**测量一次，连续异常才提醒。它使用独立的判断条件。桌宠也会为通过提醒规则的坐姿、视距、健康或环境风险说明具体原因。[查看守护控制台](docs/assets/demo/screen-guard-demo.png)

![模拟桌面同时出现坐姿与视距风险，右上角给出数值和关闭本次按钮，背景短暂变色](https://raw.githubusercontent.com/Alan-LJ/HealthDesk_Agent/0d8d450c9447bcc0b5d1200f0961d71b3b0ecf18/qi-alert-preview.png)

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

启动后会打开桌宠并在本机运行 Agent。首次填写名称和说话风格，保存后双击桌宠开始对话。可在本机浏览器访问 `http://127.0.0.1:8000/docs` 查看接口。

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
| 电脑使用统计 | 在本机按类别和时段汇总，保留最近 7 个自然日。统计库不保存窗口标题、网页地址或聊天内容。可选的 ActivityWatch 有独立的存储设置。 |
| 对话与知识检索 | 配置远程模型后，当前问题、允许的上下文和提醒候选中的结构化读数可能发给服务商。历史、健康摘要和知识证据可分别关闭传输。外部工具默认关闭。 |
| 独立视觉实验 | 采集脚本可能把原始帧保存到本地。主动选择云端视觉复核时会发送选定的画面。只想查看结果时使用上面的离线回放。 |

HealthDesk 用于办公习惯记录和健康趋势参考，不提供医疗诊断。空闲时长、应用切换次数和单次生理读数都不能用来判定疲劳、情绪或工作质量。

## 开发与贡献

- [开发指南](docs/engineering-guide.md) · [Agent 架构](docs/agent_architecture.md) · [传感器插件](docs/PLUGIN_ARCHITECTURE.md)
- [知识检索](docs/RAG_KNOWLEDGE_BASE.md) · [视觉 RAG](docs/VISUAL_RAG_NEXT_PHASE.md) · [Agent 评测](agent_evaluation/README.md)
- [反馈问题](https://github.com/Alan-LJ/HealthDesk_Agent/issues) 时请注明运行版本和复现步骤，移除密钥、个人健康记录和原始摄像头画面。

坐姿评分参考 [PositionDetect](https://github.com/Alan-LJ/PositionDetect) 和 [LearnOpenCV](https://github.com/spmallick/learnopencv/tree/master/Posture-analysis-system-using-MediaPipe-Pose)。模型及素材使用范围见[素材说明](healthdesk_agent/assets/ATTRIBUTION.md)。

### 桌宠素材与版权

小加的动画和基础交互沿用项目作者的 [DeskPet-CompaniomAgent](https://github.com/Alan-LJ/DeskPet-CompaniomAgent)。**公开版的六款新增形象仅使用为本项目独立设计、由 AI 辅助绘制的原创替代图**。公开版程序和安装包不附带第三方角色原图或选角参考稿，程序也不会自动下载这些素材。

本页「齐先生」的形象取材于《剑来》齐静春，由 AI 辅助绘制。挥手、伸展、捧杯、摇扇、引导菜单和舒展肩背是为主页设计的静态交互示意。页面只引用排版后的成品图，未提供角色原图或动作素材包。

第三方作品、角色形象及商标的权利归各自权利人所有。项目用于展示和学术交流，未获得或转授第三方素材的公开分发许可。免费使用、注明出处或附加免责声明均不能替代必要的授权。发布截图、演示视频或自行打包的版本时，请使用随附替代图或已获相应授权的素材。

已有合法使用权的本地素材包可通过环境变量 `HDA_PET_ART_DIR` 指定仓库外的绝对目录。程序只在本机读取匹配的图片，保留公开版角色名。未配置或图片缺失时使用随附替代图。取消该变量并重启即可恢复默认形象。请勿把本机素材目录提交到公开仓库。

## License & Copyright

Copyright © 2026 Alan-LJ. All rights reserved.

HealthDesk Agent is publicly available for demonstration
and academic exchange purposes.

No commercial license is granted for the original code
of this project. Commercial use, redistribution, and
integration into commercial products require prior
written permission from the copyright holder.

Third-party software, models, datasets, and assets remain
subject to their respective licenses.

For academic collaboration and commercial licensing,
please contact the author（plusl@qq.com）.
