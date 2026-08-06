# HealthDesk Agent 官方知识来源

本目录保存用于本地健康知识库建设的官方原始资料快照。资料按主题分类，
下载状态、版本、来源地址、文件校验值及许可注意事项见 `manifest.json`。

## 目录说明

- `device_protocols/`：Polar Verity Sense、PPI 和 Bluetooth Heart Rate Service。
- `environment/`：室内空气质量与办公环境来源。
- `cardiovascular/`：心率区间和 HRV 基础来源。
- `office_health/`：身体活动、久坐、工位人体工学与公众健康素养。
- `wellbeing/`：职场心理健康与情绪支持边界。

`.url` 文件表示官方站点拒绝非交互式下载，双击可访问原始发布页；这些文件不应
直接进入向量库。`manifest.json` 中 `recommended_indexing: true` 的资料可作为
首批候选，但仍建议先做人工摘要卡片、适用人群和证据等级标注。

国家卫健委释义 PDF 是公开征求意见稿，已在文件名和清单中明确标为 `draft`，
默认不作为正式规则来源；正式版以同目录官方 `.url` 发布页为准。

这些资料仅用于健康信息解释、办公环境建议和桌宠交互依据，不用于医疗诊断。
知识库构建时应优先索引人工审核后的摘要卡片，不应让模型直接依据单个文档或
单次传感器读数作出疾病、压力或疲劳结论。
