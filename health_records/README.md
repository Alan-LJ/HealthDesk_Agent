# HealthDesk 本地健康档案

这个目录是 HealthDesk Agent 的文件化档案层。实时数据仍以 `data/*.db` 中的 SQLite
数据库为事实来源；归档脚本将分散的 PPG、心率、坐姿、离屏距离和 Agent Trace
整理为可以直接浏览、备份或交给后续 UI 使用的日、周、月文档。

## 目录结构

```text
health_records/
├─ README.md
├─ schemas/
│  ├─ daily-summary.schema.json
│  └─ period-summary.schema.json
└─ users/
   └─ <user-id>/                         # 本地隐私数据，默认不进入 Git
      ├─ index.json                      # 所有周期档案的统一索引
      ├─ daily/YYYY/MM/YYYY-MM-DD/
      │  ├─ manifest.json                # 数据来源、文件格式与记录数量
      │  ├─ summary.json                 # 供程序读取的确定性日摘要
      │  ├─ summary.md                   # 供用户阅读的日摘要
      │  └─ raw/
      │     ├─ ppg_frames.jsonl.gz       # Polar PMD 原始 PPG 帧
      │     ├─ features.jsonl.gz         # 心率、坐姿、离屏距离、环境特征
      │     └─ agent_runs.jsonl.gz       # Agent 输出、工具调用与 Trace
      ├─ weekly/YYYY/YYYY-Www/
      │  ├─ summary.json
      │  └─ summary.md
      └─ monthly/YYYY/YYYY-MM/
         ├─ summary.json
         └─ summary.md
```

日档案保留原始数据和摘要；周、月档案只聚合日摘要，不复制波形。坐姿与离屏距离
来自同一条 `posture` 特征，摄像头画面从不写入档案。

## 生成档案

归档全部现有数据：

```powershell
.\.venv\Scripts\python.exe .\scripts\build_health_records.py
```

只重建指定日期范围：

```powershell
.\.venv\Scripts\python.exe .\scripts\build_health_records.py `
  --start-date 2026-08-01 --end-date 2026-08-31
```

脚本可重复执行：同一周期的文件会被最新 SQLite 结果覆盖式重建，周报和月报会重新
聚合已有日摘要。当前摘要使用本地确定性统计，不调用 LLM，便于审计与复现。

## 当前数据边界

- `data/local_collector.db` 保存 Polar Verity Sense 原始 PPG 帧；
- `data/healthdesk_agent.db` 保存归一化特征和 Agent Trace；
- 当前系统是本地单用户模型，默认档案用户为 `local-user`；
- 原始摄像头画面、API Key 和知识库原文不进入健康档案；
- 日/周/月统计只描述实际采集覆盖区间，不能替代全天连续监测；
- 所有时间按北京时间 `Asia/Shanghai` 分日。

> 档案仅用于办公健康趋势整理，不用于医疗诊断。
