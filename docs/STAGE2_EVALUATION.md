# 第二阶段：可解释规则模型与评测方案

## 第一阶段验收结论

第一阶段已经实现并通过自动回归。当前代码具备：

- `FusionWindow`、`RiskForecast`、`UserFeedback` 数据契约；
- 按事件时间范围查询和 1 分钟重采样；
- `activity_context.session_id`、`state_started_at` 与活动切换边界；
- 连续工作时长、距上次休息时间和当日累计活动时长；
- 每个窗口的质量、置信度、分钟覆盖率、缺失模态、来源设备和点测复用年龄；
- 温湿度点测复用，但不复用过期 PPG、坐姿或活动上下文。

第一阶段只构造可信模型输入，不输出健康风险概率。这个边界是有意设计的。

## 第二阶段实现

`wellness-rules-v1` 输出四个子风险和一个综合休息优先级：

| 风险头 | 主要输入 | 数据不足时 | 连续性与迟滞 |
|---|---|---|---|
| 肌肉骨骼 | 坐姿评分、连续工作时长、活动状态 | 缺活动上下文、坐姿或质量不足时 `unknown` | 中风险需 2 分钟；高风险需 1 分钟；恢复需 2 分钟 |
| 视觉 | 校准后离屏距离、测距置信度、连续工作时长 | 未校准、缺距离或质量不足时 `unknown` | 中风险需 3 分钟；高风险需 2 分钟；恢复需 2 分钟 |
| 热舒适 | 温度、湿度、点测年龄 | 无点测、质量不足或点测超过 8 小时时 `unknown` | 异常点测 1 分钟进入；恢复需 2 分钟 |
| 生理负荷 | 心率、PPG 质量、活动状态 | 缺心率/上下文、低质量或运动/吃饭状态时 `unknown` | 中高风险均需 2 分钟；恢复需 2 分钟 |
| 综合休息优先级 | 四个子风险、连续工作时长 | 缺活动上下文或少于两个子风险可判断时 `unknown` | 高优先级提醒进入本地冷却，默认 5 分钟 |

规则模型没有经过标签训练和概率校准，因此所有 `probability` 保持 `null`。`status` 是可解释的规则等级，不是疾病概率或医学诊断。

## 自动模拟评测

运行第二阶段专项测试：

```powershell
.\.venv\Scripts\python.exe -m pytest `
  healthdesk_agent\tests\test_forecasting.py `
  healthdesk_agent\tests\test_fusion.py `
  healthdesk_agent\tests\test_runtime.py -q
```

专项场景包括：

1. 完全缺失数据时五个风险头保持 `unknown`；
2. 正常多模态窗口输出低风险，且不生成伪概率；
3. 持续低坐姿、近屏、高温湿和高心率进入高优先级；
4. 单分钟近屏不越过连续性门槛；
5. 风险恢复一整分钟后仍由迟滞保持，第二分钟才降级；
6. 第一次高优先级提醒可发送，冷却期内第二次被抑制；
7. 超过 8 小时的温湿度点测返回未知；
8. 运动状态下不使用静息心率阈值；
9. API、语义工具与 Agent 路由均可访问预测结果。

## 真实传感器评测

### 1. 启动

```powershell
.\scripts\run_hda_stack.bat -WithCollector
```

在 Collector 中：

1. 连接 Polar Verity Sense，并启动心率或 PPI 数据流；
2. 连接 YKT 温湿度传感器，取得一次完整点测；
3. 启动坐姿评估，完成正坐和离屏距离校准；
4. 勾选“推送给 HealthDesk Agent”；
5. 在桌宠中把活动状态切换为“工作”。

### 2. 先检查融合输入

```powershell
$hdaApi = "http://127.0.0.1:8000"
Invoke-RestMethod -Uri "$hdaApi/api/v1/fusion/windows/latest?minutes=15" |
  ConvertTo-Json -Depth 8
```

至少确认：

- `present_sensor_kinds` 包含 `ppg_vital`、`environment`、`posture` 和 `activity_context`；
- `missing_sensor_kinds` 为空；
- PPG、坐姿和活动上下文不是过期复用数据；
- 点测温湿度可出现在 `carried_forward_sensor_kinds`，同时保留其真实年龄；
- 各风险相关指标的 `confidence` 不低于 0.45，心率不低于 0.55。

### 3. 自动记录实测结果

```powershell
powershell -ExecutionPolicy Bypass -File .\scripts\evaluate_wellness_forecast.ps1 `
  -DurationMinutes 20 -SampleEverySeconds 30 -WindowMinutes 15
```

脚本将结果写入 `data/evaluation/` 下的 CSV，包含四个子风险、综合优先级、缺失模态、质量、覆盖率、冷却状态和解释。

### 4. 推荐实测顺序

| 场景 | 建议时长 | 预期 |
|---|---:|---|
| 正常正坐、约 60 cm、舒适温湿度、安静工作 | 5 分钟 | 已知风险主要为 `low`；缺失模态必须有明确原因 |
| 将身体自然靠近屏幕到 35～45 cm | 1 分钟 | 不应立即变为视觉高风险 |
| 继续保持近屏 | 再 1～2 分钟 | 达到连续门槛后视觉风险升级 |
| 恢复到校准距离 | 1 分钟 | 迟滞期内保持原等级 |
| 继续保持校准距离 | 再 1 分钟 | 风险降级 |
| 坐姿评分低于 80 | 2 分钟内 | 肌肉骨骼风险按评分和连续工作时长升级 |
| 关闭 Polar 数据流 | 约 30 秒 | 生理风险变为 `unknown`，其他风险仍可判断 |
| 活动状态切换为“运动” | 1～2 分钟 | 生理风险变为 `unknown`，原因是静息阈值不适用 |

不要为了触发生理高风险而刻意升高心率，也不要人为制造危险温度。真实评测只验证正常/未知路径；高风险和冷却路径由自动模拟测试覆盖。

### 5. 单次查看与冷却验证

只读查看，不消耗提醒冷却：

```powershell
Invoke-RestMethod -Uri "$hdaApi/api/v1/wellness/forecast/latest?minutes=15" |
  ConvertTo-Json -Depth 8
```

只有在综合休息优先级自然达到 `high` 时，才测试提醒消费接口：

```powershell
Invoke-RestMethod -Method Post `
  -Uri "$hdaApi/api/v1/wellness/forecast/alert?minutes=15" |
  ConvertTo-Json -Depth 8
```

第一次应为 `alert_eligible=true`；冷却期内再次调用应为 `cooldown_active=true` 且 `alert_eligible=false`。

## 实测通过标准

- 缺数据、低质量、过旧点测和不适用活动上下文全部返回 `unknown`；
- 正常场景不得出现无解释的中高风险；
- 短暂单点异常不得越过连续门槛；
- 从休息等状态重新进入工作后，肌骨、视距和生理风险的连续证据从新活动会话重新累计；
- 风险恢复符合两分钟迟滞；
- 冷却期不重复允许高优先级提醒；
- 每个已知风险都有因素、解释、证据分钟数和置信度；
- 所有规则输出的 `probability` 都为 `null`；
- 关闭任一传感器不会阻塞其他风险头。
