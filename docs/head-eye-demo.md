# HealthDesk-VLM：正面头眼视觉复核与演示

当前目标是打通普通摄像头采集、豆包多帧复核、几何融合与事件回放，为视觉多模态算法实验提供可复现的起点。摄像头固定在主屏附近、正面拍摄脸和双肩；当前方案不使用纸张、手机或桌面物品线索。

## 当前完成的链路

1. `capture_desk_session.py` 逐动作采集，按 Enter 开始下一动作。每段由独立子进程启动摄像头，结束后释放；同一机位、同一人复用个人基线。
2. `posture.py` 在本地用 Pose / Face / Iris 提取头肩评分、头姿、双眼虹膜估距和质量。厘米值是个人校准后的几何估算，不能由 VLM 文本替代。
3. `run_head_eye_pipeline.py` 读取采集清单，校验图片路径、格式、大小和几何输入，计算输入指纹；支持 geometry、replay、ark 三种模式。
4. `ark_head_eye_vision.py` 将匿名帧 ID、相对时间与原图交给豆包，逐帧返回头部、上身、粗粒度注视和解释。采集任务名、参与者、独立尺量参考、评分、距离与标签不进入视觉请求。
5. `head_eye_review.py` 分别融合坐姿和视距。近距且有持续看屏证据才产生近距提醒候选；证据不可得或冲突时弃权。默认使用五秒持续窗口和四秒最大帧间隔，质量与时间连续性均参与判断。
6. `run_head_eye_demo.py` 离线展示已保存事件、逐帧解释与几何观测，无需再次调用 API。当前事件未接入实时桌宠提醒。

当前距离定义依赖相机与屏幕的固定安装关系；单目虹膜估距尚不是已标定的眼睛到屏幕平面精确垂距。相机、屏幕角度、人物、分辨率改变后应重新检查校准。大幅低头、转头、反光或遮挡时允许无读数。

## 一条命令展示

在项目根目录运行，使用现有项目虚拟环境：

```powershell
.\.venv\Scripts\python.exe scripts\run_head_eye_demo.py
```

默认公开数据来自 2026-12-08 的真实豆包实验输出，移除了原始图片、参与者标识、绝对路径和服务商请求 ID。示意头像只帮助定位帧，不代表真实关键点。可以点击左侧片段、播放四帧、查看解释或事件 JSON。

推荐演示顺序：片段 01 查看基本链路；片段 07 展示“几何近距但注视不确定”；片段 06 展示“几何与视觉姿态冲突”。解释由保存的字段直接生成，并非新增模型回答。片段结论使用完整窗口，逐帧页面展示当前帧。

## 实测记录：链路成功，注视尚未解决

单人、固定机位和屏幕，两档由用户独立尺量的 60 / 40 cm 位置，每档六种动作：看屏中心、仅眼睛看屏下部、仅眼睛看屏外下方、轻微低头仍看屏、低头看屏外、转头看屏外。每段四帧，共 12 段 48 帧；另有独立校准段。

| 项目 | 2026-12-08 记录 |
|---|---|
| 模型与提示词 | `doubao-seed-2-1-turbo-260628` / `frontal-head-eye-v1` |
| 图片 API | 12 / 12 成功 |
| 注视类别 | 48 帧均 `unknown` |
| 视距融合 | 12 段弃权 |
| 坐姿融合 | 10 段无需提醒，2 段证据冲突弃权 |
| 标签 | `pending_review`，未计算准确率、召回率或测距误差 |

接口成功不等于注视识别成功。正面头部朝向不能证明在看主屏，低头不能证明看屏外；当前画面缺少屏幕位置与个体注视校准，模型选择 unknown。任务名称只描述采集指令，不能直接当作人工真值。保留这些输出便于后续迭代有据可查。

## 本地配置与真实 API 调用

项目依赖安装在 `.venv` 中。新环境执行：

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e ".[vision,dev]"
```

真实配置保存到项目根目录 `ark_config.local.json`，格式参考 [ark_config.example.json](../ark_config.example.json)。填写方舟 Key 和账号已开通的模型 ID。该文件和原始 `data/` 已被 Git 忽略。

如果当前终端已经设置了正确的 `ARK_API_KEY`，可用下列命令写入本地配置，不会回显 Key：

```powershell
.\.venv\Scripts\python.exe scripts\configure_ark.py --from-env --model doubao-seed-2-1-turbo-260628
```

Key 优先级：交互输入 > 非空项目配置 > 终端环境变量。Model 优先级：`--model` > 非空项目配置 > 环境变量 > 默认模型。不需要每次使用 `--key-dialog`；该参数是临时覆盖输入。

```powershell
# 仅文本连通性检查，不发送图片
.\.venv\Scripts\python.exe scripts\check_ark_connection.py

# 使用最新采集会话；显式授权将所选原图上传到方舟，按账户计费
.\.venv\Scripts\python.exe scripts\run_head_eye_pipeline.py --mode ark --allow-cloud-images

# 首次只处理一个片段
.\.venv\Scripts\python.exe scripts\run_head_eye_pipeline.py --mode ark --allow-cloud-images --limit-clips 1
```

Pipeline 也可在位置参数指定某个 `session.json`。输出到一个新的 `data/vision_review/pipeline_runs/head_eye_*` 目录，保留 `run.json`、`features.jsonl`、`observations.jsonl`、`events.jsonl`、`trace.jsonl` 和 `summary.json`。Trace 记录提示词版本、输入指纹、状态、耗时与模型 usage；不记录 Key。云端错误时记录失败状态并保留弃权，不能把失败冒充成功观测。

## 回放私有实验与导出公开演示

下面的“你的运行目录”需替换为 Pipeline 实际输出的目录名。

```powershell
# 只回放结果，仍隐藏原图
.\.venv\Scripts\python.exe scripts\run_head_eye_demo.py --run "data\vision_review\pipeline_runs\你的运行目录"

# 本机查看自己的采集画面，不发送网络请求
.\.venv\Scripts\python.exe scripts\run_head_eye_demo.py --run "data\vision_review\pipeline_runs\你的运行目录" --show-local-images

# 导出数值与模型文本；发布前检查文本是否包含个人信息
.\.venv\Scripts\python.exe scripts\export_head_eye_demo.py --run "data\vision_review\pipeline_runs\你的运行目录" --output "data\vision_review\public_demo.json"

# 导出脱敏界面截图；该参数禁止同时使用原图预览
.\.venv\Scripts\python.exe scripts\run_head_eye_demo.py --clip 7 --snapshot "data\vision_review\demo.png"
```

导出使用字段白名单，不复制图片或本地路径。模型自由文本仍需人工检查后再公开。默认仓库演示数据已经检查。运行中的 GUI 可直接关闭，不会保持摄像头或模型会话。

## 下一步实验

本版验证：采集、方舟配置/接口、几何融合、公开导出与既有坐姿模块共 116 条测试通过；GUI 自检遍历 12 段 48 帧。受限环境的 pytest 缓存写入会停滞，复现时使用 `-p no:cacheprovider`。全量旧系统测试因缺少可选 RAG 依赖 `beautifulsoup4` 在收集阶段停止，不能把历史 477 条结果当成本次全量验证。

```powershell
$demoTests = Get-ChildItem healthdesk_agent\tests\test_*.py | Where-Object { $_.Name -match '^test_(ark_|capture_desk|desk_|head_eye|vision_review|posture)' } | ForEach-Object { $_.FullName }
.\.venv\Scripts\python.exe -m pytest -o addopts= -p no:cacheprovider -q @demoTests
.\.venv\Scripts\python.exe scripts\run_head_eye_demo.py --self-check
```

1. **补足注视证据**：固定相机与屏幕，记录屏幕区域及中心、上下、左右、屏外的个体注视校准。用眼角归一化虹膜位置、头姿与时间序列建立本地注视基线，再与豆包复核对照；当前尚未实现眼角归一化分类器。
2. **人工标签与独立测距**：先复核现有 12 段的实际动作、可判定性和有效时间，保留任务指令与观察真值的区别。报告测距误差时排除校准点泄漏并统计有效返回率。
3. **扩充参与者**：增加不同眼镜、光照、头姿与机位，按参与者隔离开发和测试。同一会话相邻帧不能跨集合。
4. **评测再接提醒**：比较几何、视觉与融合的误提醒、漏报、弃权、有效读数率、延迟与调用量。验证后再把事件接入 Agent 的只读取证工具与桌宠持续时间/冷却策略。

## 历史对照工具

`benchmark_desk_clips.py`、`desk_context_pairs.py` 和 `examples/vision_review/` 保留了早期桌面活动合成对照，用于规则和评测协议检查。其手写“看屏 / 读纸”样例不是当前正面头眼算法，也不是豆包识别精度证据；当前演示与采集请使用上述 head-eye 入口。
