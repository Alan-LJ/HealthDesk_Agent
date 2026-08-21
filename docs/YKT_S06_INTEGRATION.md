# YKT-S06 温湿度传感器适配说明

## 适配依据与范围

实现依据为项目附件 `3640856124YKT-S06系列 蓝牙温湿度传感器用户开发接口文档.pdf`，文档版本 `26.0716.184`。

本阶段已经实现：

- 出厂默认“私有广播 1”（`AT+PROTOCOL=3`）的持续采集；
- 内置温湿度、外置 SHT4x、双路 DS18B20、双路 PT100、双路 NTC 五种采样通道；
- 电量、探头状态、记录状态和温湿度报警位解析；
- 标准 ESS GATT 温度 `0x2A6E`、湿度 `0x2A6F` 的现有链路复用；
- `FeatureEnvelope` 校验、SQLite 持久化、Collector 环境卡片和 Agent 推送。

尚未实现设备 AT 参数配置、登录密码管理和历史记录 `AT+FETCH`/`AT+POLL` 下载。这些操作不是实时温湿度采集的前置条件。

## 私有广播数据结构

文档中的 Manufacturer Data 包含两字节公司 ID 和 16 字节私有数据。Bleak 会把公司 ID 提取为 `manufacturer_data` 的字典键，因此代码入口为：

```python
frame.manufacturer_data[0x594B]  # 值恰好是后续 16 字节
```

| Bleak Value 偏移 | 长度 | 含义 | 编码 |
|---:|---:|---|---|
| 0 | 1 | 协议版本 | 当前必须为 `0x0A` |
| 1 | 6 | 信标 MAC | 大端显示顺序 |
| 7 | 1 | 电量百分比 | 无符号，0–100 |
| 8 | 1 | 采样通道 | 0–4 |
| 9 | 1 | 传感器状态 | 0 正常；1/2 单路异常；3 双路异常 |
| 10 | 2 | 数据源 1 | 有符号大端整数，缩放 `0.01` |
| 12 | 2 | 数据源 2 | 有符号大端整数，缩放 `0.01` |
| 14 | 1 | 记录状态 | 0 停止；1 记录中 |
| 15 | 1 | 报警状态 | bit0–3 分别为温高、温低、湿高、湿低 |

文档示例：

```text
Company ID bytes: 4B 59
Private value:    0A D9 4B 54 00 00 01 64 00 00 09 C4 17 70 01 00
```

解析结果为内置温湿度、电量 100%、温度 25.00°C、湿度 60.00%RH、记录中、无报警。

`0x8000` 按有符号大端解释为 `-32768`，代表该路读取失败，不会作为真实温度或湿度进入 Agent。

## 采样通道映射

| 值 | 传感器 | 数据源 1 | 数据源 2 |
|---:|---|---|---|
| 0 | 内置温湿度 | 温度 | 湿度 |
| 1 | 外置 SHT4x | 温度 | 湿度 |
| 2 | DS18B20 | 第一探头温度 | 第二探头温度 |
| 3 | PT100 | 第一探头温度 | 第二探头温度 |
| 4 | NTC | 第一探头温度 | 第二探头温度 |

通道 0/1 输出一个 `environment` 特征。通道 2/3/4 输出 `probe-1` 和 `probe-2` 两个逻辑环境传感器，避免把两路温度压缩为一个值。探头异常时只跳过失败通道，同时输出带机器可读错误码的 `sensor_health`。

## 启动与采集

YKT-S06 已加入默认 `polar-office` 和 `generic-ble` Profile。只部署该模块时，可使用精简 Profile：

```powershell
cd D:\AI\Pet-BLE
$env:HDA_CAPABILITY_PROFILE = "ykt-s06"
.\scripts\run_hda_stack.bat -WithCollector
```

打开 Collector 后点击一次“扫描设备”。前 5 秒用于更新设备列表，之后同一个 Bleak Scanner 会继续在后台监听广播并更新温湿度；关闭 Collector 时会停止 Scanner。

如果设备曾被改为其他广播协议，需要先通过厂商配置方式恢复 `AT+PROTOCOL=3`。仅名称广播、iBeacon、Eddystone 和“私有广播 2”不包含实时双数据源，不能用于本适配器采集温湿度。

## GATT 交叉验证

设备支持标准 Environmental Sensing Service：

- Service UUID：`0x181A`；
- Temperature Characteristic：`0x2A6E`，有符号小端，单位 0.01°C；
- Humidity Characteristic：`0x2A6F`，无符号小端，单位 0.01%RH。

连接设备后，Collector 会沿用内置 ESS Decoder 自动读取、订阅或轮询这些 Characteristic。实机联调时建议同时对照广播值和 GATT 值，确认固件版本、当前采样通道与传感器接线。

## 实机验收清单

1. 扫描列表出现 YKT-S06，环境卡片持续更新，而不是只更新一次。
2. 广播 Manufacturer Data 的 Company ID 为 `0x594B`，私有值首字节为 `0x0A`。
3. 室温下广播温湿度与设备显示/参考仪表一致。
4. 拔掉单路探头后，不写入 `-327.68`；`sensor_health.error` 显示对应通道不可用。
5. 改变报警阈值后，四类 `alarm_flags` 与设备报警状态一致。
6. 连接 GATT 后，ESS 读数与同一时刻广播读数一致。
7. 关闭 Collector 后，后台 Scanner 正常停止且进程可以退出。
