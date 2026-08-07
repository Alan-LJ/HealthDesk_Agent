# 小灵动画素材说明

`frames/` 中的 PNG 动画帧按项目所有者的明确要求，沿用自：

- `Alan-LJ/DeskPet-CompaniomAgent`
- https://github.com/Alan-LJ/DeskPet-CompaniomAgent
- 获取时提交：`143adf1b33303b45c35dc09564a1649bf6a4584c`

参考仓库当前未提供独立的公开 LICENSE 文件，因此这些素材不应脱离项目所有者的授权，被当作通用第三方素材再次分发。

HDA 将角色命名为“小灵”，并保留 192×208 透明帧、拖拽、双击聊天、右键菜单、独立气泡和状态动画的交互风格；健康分析与传感器逻辑由 HealthDesk Agent 提供。

以下运行能力也按项目所有者要求从同一参考仓库的 `main` 分支适配：

- 定时关怀、聊天窗口和动画状态映射；
- Windows 持久化环境变量读取与 OpenAI 兼容接口对话。

对应适配代码位于 `companion.py`、`desktop_pet.py` 和 `pet_environment.py`。MVP 没有接入 VLM、手机识别或情绪视觉推断。

本地坐姿评分算法保留项目所有者 `Alan-LJ/PositionDetect` 的个人基线、3 秒中位数窗口与迟滞提醒逻辑，并参考约 2.3 万 Star 的 `spmallick/learnopencv` MediaPipe 坐姿示例所采用的肩部—头部倾角思路，重新实现为无需髋部入镜的正面上半身评分；对应实现位于 `posture.py`。

- https://github.com/spmallick/learnopencv/tree/master/Posture-analysis-system-using-MediaPipe-Pose

`models/pose_landmarker_lite.task` 来自 Google MediaPipe 官方模型存储，用于本地 Pose Landmarker 推理：

- https://storage.googleapis.com/mediapipe-models/pose_landmarker/pose_landmarker_lite/float16/latest/pose_landmarker_lite.task
