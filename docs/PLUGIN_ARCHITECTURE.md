# HealthDesk 内置能力插件架构

## 目标与边界

HealthDesk 借鉴能力注册、依赖解析、类型化事件和可撤销 Effect 的设计思想，但不把通用 Harness 作为运行时依赖。当前原则是：

> 大部分设备与智能能力可组合；安全、隐私、数据契约和审计属于可信内核。

本阶段只允许随项目发布、经过代码审查的内置 Python 插件。`PluginCatalog` 默认拒绝 `trusted_builtin=False` 的 Manifest；项目不会扫描插件目录、动态导入第三方模块或热重载代码。

可信内核包括：

- `FeatureEnvelope` 及各 Payload 的 Pydantic 校验；
- 原始摄像头画面和原始高频 PPG 的隔离规则；
- 医疗诊断禁区、最终 Guardrail 与审计 Trace；
- SQLite 持久化边界和 Agent 可见事实的筛选；
- 内置插件清单与静态能力 Profile 的解析。

## 数据路径

```text
Bleak Scanner
  → BleAdvertisementFrame
  → DecoderRegistry
  → FeatureEnvelope（可信契约校验）
  → SQLite SensorSample + feature/environment 事件
  → 环境聚合 → Agent 适配器 → 语义 Tool → 桌宠

Bleak GATT read/notify
  → GattDecodeContext
  → GattDecoderRegistry
  → Polar / Heart Rate / ESS 结构化结果
  → 既有持久化、趋势聚合与 UI 事件
```

广播发现、设备名称变化、RSSI 波动和 UI 刷新是瞬时事件。只有成功解码并通过 `FeatureEnvelope` 校验的环境、生命体征或传感器状态才是持久事实。相同广播 Payload 在 30 秒内会去重，避免扫描回调重复写库。

## 稳定能力接口

### 广播帧与 DecoderRegistry

`BleAdvertisementFrame` 正式保留以下字段：

- 地址、Local Name、RSSI 和 Tx Power；
- 统一为 128 位小写形式的 Service UUID；
- `manufacturer_data: dict[int, bytes]`；
- `service_data: dict[str, bytes]`；
- 带 UTC 时区的 `observed_at`。

广播 Decoder 提供 `id`、`priority`、`match(frame)` 和 `decode(frame)`。注册返回 `dispose()`；一个 Decoder 的匹配或解析异常会记录到结果中，不阻断其他 Decoder。

当前广播插件：

| 插件 | 输入 | 输出 |
|---|---|---|
| `hda.ble.bthome-v2` | Service UUID `0xFCD2` 的未加密 BTHome v2 Service Data | `environment`；存在电量对象时另输出 `sensor_health` |
| `hda.ble.ykt-s06` | Company ID `0x594B` 的 YKT-S06 私有广播 1 | `environment`；同时输出电量、探头状态、记录状态和报警信息 |
| `hda.ble.polar-pmd` | Polar 名称或 PMD Service | 只标识发现，不把名称或连接猜测持久化为健康事实 |
| `hda.ble.demo-advertisement` | HealthDesk 固定 Demo Service Data | 离线确定性的 `environment` |

BTHome MVP 支持包序号 `0x00`、电量 `0x01`、温度 `0x02`、精细湿度 `0x03` 和整数湿度 `0x2E`；加密广播会被明确拒绝。标准 Bluetooth ESS 没有在本项目中被假定为某种广播 Payload，它仍通过 GATT Characteristic 读取或通知。

### GATT DecoderRegistry

`GattDecodeContext` 提供设备、Characteristic UUID、原始 Payload 和 Polar PPG 采样率。注册表按优先级选择一个 Decoder，返回统一的 `GattDecodeResult`，其中同时包含：

- 用于 SQLite 和事件的紧凑 `parsed` 字典；
- 现有业务逻辑需要的原生 Polar Frame 或 Control Point Response；
- 稳定的 `parser_name` 和 Decoder ID。

标准 Heart Rate、Polar PMD、ESS 的纯解析函数仍可独立单元测试，但 `BLETransport` 不再直接选择这些 Parser。

### 语义 ToolRegistry

`HealthDeskTools` 接受外部 `ToolRegistry`，注册操作返回 `dispose()`。默认工具仍按健康领域命名，例如：

- `get_health_snapshot`；
- `get_ppg_state`；
- `get_environment_state`；
- `get_sensor_health`。

设备插件只负责 `厂商 Payload → FeatureEnvelope`，不会增加 `get_xiaomi_sensor` 或 `get_vendor_a_sensor` 一类硬件 Tool。

## Manifest 与 Profile

`PluginManifest` 包含：

| 字段 | 含义 |
|---|---|
| `plugin_id` / `version` / `name` | 稳定身份与版本 |
| `capabilities` | 广播 Decoder、GATT Decoder、语义 Tool 等能力 |
| `permissions` | BLE 扫描、GATT 读写、健康事实读取等审计声明 |
| `dependencies` | 依赖的可信契约或其他内置能力 |
| `output_feature_types` | 允许输出的 `FeatureEnvelope.sensor_kind` |
| `trusted_builtin` | 是否为随项目发布并经过审核的内置实现 |

Catalog 会按依赖拓扑排序，拒绝缺失依赖、循环依赖、重复注册和未受信任 Manifest。

| Profile | 用途 | BLE 能力 |
|---|---|---|
| `polar-office` | 默认办公场景 | 标准 HR、Polar PMD、ESS、BTHome v2、YKT-S06 |
| `generic-ble` | 不依赖 Polar 私有协议 | 标准 HR、ESS、BTHome v2、YKT-S06 |
| `ykt-s06` | YKT-S06 单设备部署 | YKT-S06 私有广播、标准 ESS GATT |
| `demo` | 无真实硬件的确定性演示 | Demo 广播 Decoder |

通过环境变量选择 Collector 能力组合：

```powershell
$env:HDA_CAPABILITY_PROFILE = "polar-office"
```

这里的 Capability Profile 是部署能力组合，与用户首次引导中保存的桌宠名称和对话风格资料不是同一概念。

## 生命周期

Decoder、Tool、Manifest 和 Profile 的注册都会返回幂等的撤销函数。`BLETransport.stop()` 会停止连接与事件循环，并按注册的逆序撤销自己安装的内置 Decoder。未来若引入包含轮询任务或 GATT Notification 的更复杂内置插件，任务取消、退订和客户端关闭必须归入同一个撤销生命周期。

## 新增审核过的设备协议

1. 保存真实广播/GATT 样本与公开协议出处，不先修改扫描器。
2. 实现纯 Decoder，并让输出通过既有 `FeatureEnvelope` Payload 校验。
3. 声明 Manifest 的权限、依赖和输出 Feature 类型。
4. 把插件加入合适的静态 Profile；不要创建设备专属 Agent Tool。
5. 增加畸形 Payload、边界值、异常隔离、注册撤销和端到端持久化测试。
6. 用真实设备验证丢包、重复广播、RSSI 波动、断连和恢复行为。

## 暂缓的外部插件与热重载

至少接入并实机验证两到三个不同厂商协议后，再根据重复模式决定是否设计外部插件 API。评审前置条件包括：

- Manifest 签名或明确的安装信任流程；
- 进程隔离或最小权限执行，而不是让第三方 Python 直接获得主进程权限；
- API/Schema 兼容策略、版本迁移和依赖锁定；
- 卸载时可证明的任务、Notification、连接和事件订阅清理；
- 针对隐私、恶意 Payload、资源耗尽和 Guardrail 绕过的安全测试。

在这些条件满足前，外部安装和热重载保持关闭。
