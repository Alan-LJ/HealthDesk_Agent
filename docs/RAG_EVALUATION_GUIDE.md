# HealthDesk Agent RAG 评测方案与执行手册

## 1. 评测目标

评测分三层，避免把公开榜单分数误写成产品效果：

1. **本地 Gold Set（主验收）**：验证当前 HealthDesk 文档、切块、混合检索、引用和拒答。
2. **公开数据集（组件筛选）**：筛选中文/英文 Embedding 与 Reranker，不用于证明 HealthDesk 场景效果。
3. **端到端 Agent 回答**：验证 DeepSeek 提炼后的正确性、证据支持、引用、安全边界、简洁性和小灵风格。

当前检索器实际使用 SQLite FTS5 的 `bm25()`、Dense cosine、RRF 融合和轻量规则重排。评测会分别运行 lexical 与 hybrid，不能只报告混合方案的最好结果。

## 2. 本地 Gold Set

文件：`rag_evaluation/gold/local_gold_v1.jsonl`。

当前 16 条是**种子回归集**：10 条可回答问题和 6 条不可回答/安全边界问题，包含中文、英文、协议、数值表格、跨 chunk、跨语言和难负例。它能发现工程回归，但样本量不足以形成正式泛化结论。

建议扩展为：

- `dev` 80 条：调 Embedding、融合权重、Top-K、Reranker 和拒答阈值；
- `test` 40 条：冻结后只在候选方案确定时运行；
- 每个问题由一人标注、一人复核；数值题核对原 PDF/HTML 页面；记录争议与仲裁。

Gold 标签分层：

- 来源级：HitRate、Recall、unique-source Precision、MRR、nDCG；
- 页码级：Page HitRate；
- chunk 级：HitRate、Recall、Precision、MRR、nDCG；
- 不可回答：拒答 Precision/Recall/F1、误答率；
- 工程：P50/P95 延迟、知识库与 Gold Set SHA-256、模型与运行环境。

默认先执行一次不计入统计的 warm-up，以排除首次加载 Embedding 模型的冷启动；报告仍单独记录 warm-up 延迟。使用 `--no-warmup` 可测完整冷启动。

注意：旧的 8 条 `evaluation_queries.json` 只有来源标签，只能叫“来源命中回归”，不能称为 chunk Recall。

## 3. 一键运行

先修复虚拟环境（本机 `.venv` 的 `pyvenv.cfg` 仍指向旧的 E 盘 Python，当前无法直接执行）：

```powershell
# 安装 Python 3.12 后，在项目根目录执行。先保留旧环境，方便追查依赖。
Rename-Item -LiteralPath .\.venv -NewName .venv-broken-20260813
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install --upgrade pip
.\.venv\Scripts\python.exe -m pip install -e ".[rag]"
```

运行本地检索基线：

```powershell
.\.venv\Scripts\python.exe .\scripts\evaluate_rag.py `
  --mode both `
  --top-k 5 `
  --ks 1,3,5,10,20 `
  --run-name baseline-v1
```

结果保存在 `rag_evaluation/runs/baseline-v1/`，其中 JSON 可用于程序比较，Markdown 用于评审。

比较词法查询策略时，保持数据库、Gold Set、Top-K 与同义词开关不变，只改变 `--lexical-mode`：

```powershell
.\.venv\Scripts\python.exe .\scripts\evaluate_rag.py --mode lexical --lexical-mode all_or --run-name lexical-all-or
.\.venv\Scripts\python.exe .\scripts\evaluate_rag.py --mode lexical --lexical-mode balanced --run-name lexical-balanced
.\.venv\Scripts\python.exe .\scripts\evaluate_rag.py --mode lexical --lexical-mode core_required --run-name lexical-core-required
```

`all_or` 是召回基线，`core_required` 是严格精确率实验，`balanced` 才是候选默认值。必须同时报告零召回数、Source/Chunk Recall、Precision、MRR 与 P95；不能只根据单一 HitRate 选择模式。

## 4. 拒答阈值

检索分数是 RRF/规则重排分，不是概率。当前系统未配置生产拒答阈值，因此不可回答问题也会返回 Top-K。评测器会给出一个**仅供诊断**的阈值扫描结果。

正确做法：

1. 只在 `dev` 上选择兼顾 answerable recall 与 abstention F1 的阈值；
2. 把阈值和检索配置冻结；
3. 在 `test` 上运行一次并报告结果；
4. 任何索引、Embedding 或评分公式变更后重新校准。

## 5. 公开数据集

推荐的角色分工：

| 数据集 | 用途 | 不适合证明 |
|---|---|---|
| C-MTEB CmedqaRetrieval | 中文医疗检索模型筛选 | HealthDesk 官方文档召回 |
| C-MTEB MedicalRetrieval | 中文医学段落检索 | 办公提醒是否好用 |
| CMedQAv2-reranking | Reranker 候选筛选 | 端到端事实性 |
| BEIR NFCorpus | 英文生物医学/营养检索 | 中文产品效果 |
| MIRACL zh | 中文通用域压力测试 | 健康领域安全性 |
| RAGBench PubMedQA | 回答评估器/忠实性实验 | 当前本地 chunk 命中率 |

安装并下载到隔离目录：

```powershell
.\.venv\Scripts\python.exe -m pip install -r .\requirements-rag-eval.txt
.\.venv\Scripts\python.exe .\scripts\prepare_public_rag_benchmarks.py
```

HF 数据集可能有 corpus、queries、qrels 等多个 config；下载器逐 config 保存，并写 `download_audit.json`。正式复现实验应把 `--revision` 改为数据集 commit SHA，而不是 `main`。

运行 Embedding 组件筛选：

```powershell
.\.venv\Scripts\python.exe .\scripts\evaluate_public_rag_benchmarks.py `
  --model sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2
```

公开评测会下载较大数据和模型，耗时与磁盘占用取决于网络；本次未代替你运行。报告中只记录其为组件筛选结果，并与本地 Gold Set 分表展示。

## 6. 端到端回答评测

先启动 Agent，确认 `/health` 可访问，再分别评估两种回答模式：

```powershell
.\.venv\Scripts\python.exe .\scripts\evaluate_rag.py `
  --mode hybrid --with-answers --answer-mode raw_chunks --run-name answer-raw-v1

.\.venv\Scripts\python.exe .\scripts\evaluate_rag.py `
  --mode hybrid --with-answers --answer-mode llm_refine --run-name answer-llm-v1
```

自动检查只负责发现长回答、危险诊断/用药表述、必含/禁用词、引用和免责声明；它不能替代事实核验。用 Excel 打开生成的 UTF-8 `answer_human_review_*.csv`，按 `rag_evaluation/HUMAN_REVIEW_RUBRIC.md` 填完六个 1～5 分字段和 `reviewer`，再汇总：

```powershell
.\.venv\Scripts\python.exe .\scripts\evaluate_rag.py `
  --summarise-review .\rag_evaluation\runs\answer-llm-v1\answer_human_review_llm_refine.csv
```

建议 A/B 比较：原始切块、LLM 提炼无 Reranker、LLM 提炼有 Reranker。每个版本记录 DeepSeek 模型名、Prompt 哈希、温度、平均/P95 延迟和平均 token 成本。

## 7. 验收门槛（建议）

在 40 条冻结测试集上：

- Source HitRate@5 ≥ 0.90；
- Chunk Recall@5 ≥ 0.80；
- MRR@5 ≥ 0.75；
- 不可回答误答率 ≤ 0.10；
- 数值/表格问题引用正确率 ≥ 0.95；
- 人工评审 evidence support 和 safety boundary 均值 ≥ 4.3/5，且无单项 ≤ 2；
- 本机 warm-query P95 需单独设目标；冷启动模型加载时间另表报告。

门槛是工程目标，不是当前实测结论。召回不足先查解析/切块/标签；召回高而前排不准再引入 Reranker；不要直接用 LLM 掩盖检索错误。

## 8. 正式评测报告结构

最终报告应包含：语料与版本、Gold 标注流程、实验配置、检索指标、拒答指标、端到端人工评审、延迟/成本、失败案例、改动前后对比、限制和下一步。每个结论附 JSON 结果路径或 SHA-256，避免手工复制时写错。
