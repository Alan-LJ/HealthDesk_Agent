# HealthDesk 本地健康知识库：从原始文档到 Agent 证据

## 1. 本版目标与边界

知识库服务两类任务：

1. 健康知识问答：环境温湿度、身体活动与久坐、心率/HRV 基础知识、职场心理健康；
2. 状态解释：Python 规则先读取传感器派生指标并产生风险标签，RAG 再查找解释和低风险行动建议。

两种入口共用 `search_health_knowledge`，但输出策略不同：

- 主动提醒：坐姿评分连续 60 秒低于 80 分后，按异常类型限定 `office_health` 领域，先完成 Top-5 检索，再生成不超过 72 字的桌宠气泡；引用写入 Agent run，并随 `health_reminder` 事件记录。
- 健康问答：根据问题推断领域。原始模式展示 Top-5 未改写切块供召回评估；LLM 模式将 Top-5 交给 DeepSeek 提炼，并展示机构/标题/页码引用。

连续窗口和风险标签来自结构化传感器规则，而不是 RAG 或 LLM。若知识库暂不可用，提醒仍会使用明确标注的安全短模板，不能因为检索失败而漏掉已经满足条件的本地提醒。

RAG 不负责从一次心率、RMSSD、温湿度或坐姿分数诊断疾病、压力或疲劳。设备协议资料默认标记为 `developer`，不会混入面向用户的健康建议；AHA 目标心率资料描述运动场景，不能直接作为办公静息心率阈值。

## 2. 语料审计

原始资料保留在 `knowledge_base_sources/`，构建过程不改写原文件。`manifest.json` 提供下载时的来源信息，`rag_config.json` 对实际在磁盘上的最新版文件做显式覆盖与排除。

构建器会执行：

- 磁盘发现与 manifest 合并；
- SHA-256 去重；
- 排除 `.url`、目录说明、校验日志及显式禁用文件；
- 为每个来源记录机构、版本、领域、语言、证据等级、适用受众、原始 URL 和版权说明；
- 输出 `data/rag/reports/build_report.json`，记录入库、缺失、排除和重复项。

当前两个“健康素养释义”PDF 的哈希完全相同，因此只索引中文正式命名文件，旧 `draft` 文件仅在审计报告中保留排除原因。

## 3. PDF、HTML、Markdown 的预处理

### PDF

使用 PyMuPDF4LLM 按页提取 Markdown、标题、表格边界、图片和矢量图元，并保留 1-based 页码。清洗包括 Unicode NFKC、控制字符、英文断词连字符和跨页重复页眉/页脚。

构建器检测中文占比、私用区字符和替换字符。GB/T 18883-2022 的页面显示正常，但字体映射不能可靠复制，因此 `rag_config.json` 将其设为强制 OCR；RapidOCR 在本机 CPU 上重建正文，原 PDF 不上传网络。

### HTML

BeautifulSoup 选择 `main/article` 主体，移除脚本、样式、导航、页脚、Cookie、分享和广告区域；标题、段落、列表和 HTML 表格转换为结构化 Markdown。页面快照中的菜单文本不会参与召回。

### Markdown / TXT

保留标题、列表、代码和表格结构，统一 Unicode 与空白。Polar/Bluetooth 协议资料被标记为开发者受众。

## 4. 图与表的处理

- 表格是原子语义单元，优先整体成块；超过最大长度时按行组切分，并重复表头。
- 会影响产品阈值解释的关键数字表额外生成审校事实卡，仍引用原始来源和页码；`review_status` 明示当前审核程度，正式上线前需由人复核。GB/T 18883 表1的温湿度行已按可视页面交叉检查并写入 `reviewed_facts.json`。
- PDF 表格所在区域另存 JPEG，并在 `assets` 表记录来源、页码、类型、caption 和 bbox；`asset_analysis` 保存相邻文本、视觉描述、OCR、图表结构、模型版本、处理状态和置信度。
- 含大量矢量图元或嵌入图像、同时又有有效文字的信息图页保存整页快照；封面和装饰图不做向量索引。
- 图中关键文字若 PDF 文本层不可用，则由 OCR 进入对应页文本。`asset_fts` 对 caption、相邻文本、OCR 和视觉描述建立独立词法索引；`asset_embeddings` 区分 `description` 与 `image` 两类向量。
- 图生文文本向量默认复用本地 FastEmbed。独立图片向量只在 `HDA_VISUAL_EMBEDDING_REMOTE_ENABLED=1` 时通过所配置的多模态 Embedding API 构建；该开关与 VLM 精读开关相互独立。
- VLM 生成的描述不会自动提升来源证据等级；它仍绑定原始机构、文档和页码。精确曲线数值不采用 VLM 猜测，而由本地 `calibrate_chart_coordinates` 执行带框 OCR、刻度配对、轴线/颜色曲线提取与线性像素坐标映射。
- 精确值硬门槛为每轴至少 3 个可靠数值刻度、拟合 `R² >= 0.96`、曲线覆盖率和综合置信度达标；否则只返回刻度/限制项，`numeric_values_available=false`。结果独立写入 `chart_calibrations`，不会覆盖语义图表缓存。

## 5. 父子切块

本项目不采用固定 500 字盲切：

- 先按标题路径、段落、列表、表格和页码形成语义单元；
- child 目标约 420 tokens、上限 600、同一标题内约 55 tokens 重叠；
- parent 约 1500 tokens，用于后续需要更宽上下文时扩展；
- 中英文 token 用轻量估算：中文字符约 1 token，英文约 4 字符 1 token；
- chunk ID 由来源、顺序、标题和正文稳定哈希得到，支持重复构建和回归测试。

每个 child 保存 `source_id / page_start / page_end / heading_path / content_type / language`，因此回答可以回溯到原文页码。

## 6. Embedding、召回和重排

### Embedding

默认 `sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2`，由 FastEmbed 使用 ONNX 在本地 CPU 推理：约 0.22 GB、384 维、支持约 50 种语言，适合这批中英文资料和 Windows 本地演示。模型只需首次下载，文档文本不会发送给第三方 API。

更大的 `multilingual-e5-large` 可能提高复杂跨语种检索质量，但约 2.24 GB；在当前语料规模和笔记本演示场景中不划算。

### 混合召回

1. SQLite FTS5：标题、章节、正文分别进行中文二/三字 gram 与英文词项预切分，独立写入 FTS 字段，避免标题/章节在正文中重复加权；
2. Dense cosine：补充中英文同义表达和自然语言问法；
3. RRF：词法权重 1.0、向量权重 1.15，避免直接比较不同分值体系；
4. 本地重排：查询覆盖率、标题/标题路径命中、领域意图和证据等级加权；
5. 来源多样性：最终上下文每个来源最多两块，减少同一长文档霸榜。

视觉查询另行融合 `asset_fts`、图生文文本向量和可选图片向量。纯文本问题不会调用 VLM；视觉意图命中高相关资产后，受控 Agent 才在第二轮选择最多 3 张图片调用 `describe_document_image` 或 `answer_chart_question`。若 `IntentBundle.requires_chart_calibration=true`，第二轮改为只对最高相关的一张资产执行本地 `calibrate_chart_coordinates`，不触发 VLM。

MVP 不默认安装 1 GB 级多语 CrossEncoder。语料扩展到数万块或离线评测显示 Top-5 精度不足时，再把多语 reranker 加在 Top-24 候选之后；不要对全库逐块重排。

## 7. 构建、查询和评测

安装 RAG 依赖：

```powershell
powershell -ExecutionPolicy Bypass -File .\scripts\install_rag.ps1
```

安装脚本会检测坐姿模块是否已经提供 `cv2`：若已有 `opencv-contrib-python`，RapidOCR 使用现有 OpenCV；若没有，才安装普通 `opencv-python`。手动安装时可用：

```powershell
.\.venv\Scripts\python.exe -m pip install --no-deps "rapidocr-onnxruntime>=1.4,<2"
```

构建数据库：

```powershell
.\.venv\Scripts\python.exe .\scripts\build_knowledge_base.py
```

查询：

```powershell
.\.venv\Scripts\python.exe .\scripts\query_knowledge_base.py "室内相对湿度有什么要求？"
.\.venv\Scripts\python.exe .\scripts\query_knowledge_base.py "PPI 包含哪些字段？" --audience developer --domain device_protocols
```

词法召回提供三种可复现实验模式：

- `balanced`（默认）：核心实体、缩写、数值和单位先执行严格查询，不足候选再用 OR 查询补召回；
- `all_or`：保留原始全 OR 基线，便于量化新策略是否真正有效；
- `core_required`：只返回满足严格条件的候选，用于观察精确率与零召回风险，不作为默认线上模式。

可用 `--no-synonym-expansion` 单独关闭受控领域同义词扩展：

```powershell
.\.venv\Scripts\python.exe .\scripts\query_knowledge_base.py "HRV 的含义是什么？" --lexical-only --lexical-mode balanced
.\.venv\Scripts\python.exe .\scripts\query_knowledge_base.py "HRV 的含义是什么？" --lexical-only --lexical-mode all_or --no-synonym-expansion
```

运行检索回归集：

```powershell
.\.venv\Scripts\python.exe .\scripts\query_knowledge_base.py --evaluate
```

视觉检索 gold set 使用 JSON/JSONL，每条包含 `query` 和 `relevant_asset_ids`。评测不会调用 VLM，也不会上传图片：

```powershell
.\.venv\Scripts\python.exe .\scripts\evaluate_visual_rag.py .\path\to\visual_cases.json --lexical-only
```

仓库内置 22 条真实文档视觉检索 gold set：

```powershell
.\.venv\Scripts\python.exe .\scripts\evaluate_visual_rag.py .\knowledge_base_sources\visual_evaluation_cases.json --lexical-only
```

曲线数值 gold set 每条使用 `asset_id`、`target_x_values` 和人工审校的 `expected_points`，通过同一脚本执行本地误差评测：

```powershell
.\.venv\Scripts\python.exe .\scripts\evaluate_visual_rag.py .\path\to\curve_cases.json --mode calibration --y-tolerance 1.0
```

API：

- `GET /api/v1/knowledge/status`
- `POST /api/v1/knowledge/search`
- `POST /api/v1/knowledge/visual/search`
- `POST /api/v1/knowledge/visual/describe`
- `POST /api/v1/knowledge/visual/chart`
- `POST /api/v1/knowledge/visual/calibrate`
- Agent Tool：`search_health_knowledge`、`search_visual_knowledge`、`describe_document_image`、`answer_chart_question`、`calibrate_chart_coordinates`

设置 `HDA_RAG_DB` 可切换数据库路径。聊天窗口提供两种可持久化模式：

- `原始切块 / raw_chunks`：完全跳过 LLM，按检索排名展示 Top-5 的 score、chunk ID、领域、内容类型、来源和未改写 snippet，用于观察切块、召回与排序效果；
- `LLM 提炼 / llm_refine`：只把 Top-5 检索证据交给 DeepSeek，提示词禁止复制长原文，要求简洁回答、1～3 条行动建议和 `[K1]` 式证据标记。

默认使用 `llm_refine`。未配置 LLM 或调用失败时自动回退到原始 Top-5，并在聊天窗口标明回退原因，避免把确定性本地文本拼接误认为模型提炼结果。

## 8. 上线前质量门槛

- 所有可执行建议必须能定位到来源与页码；
- OCR 页抽样检查，尤其是表格中的小数点、上下限、单位和不等号；
- 为每个领域维护至少 10 个真实问法，记录 Recall@5 和错误来源；
- 新文档先做哈希、版本、权利和适用人群审核，再进入生产索引；
- 将“运动目标心率”“静息心率”“设备协议字段”设置为不同意图，禁止跨场景套用；
- LLM 输出不得把相关性写成因果性，也不得根据消费级传感器作医疗诊断。
- 视觉检索使用 `evaluate_visual_retrieval` 记录 Recall@K、Hit Rate、MRR 和延迟；`score_chart_contract` 只评估标题、类型、坐标轴单位、系列和趋势字段；通过质量门控的精确值另由 `score_curve_calibration` / `evaluate_curve_calibration` 记录绝对误差和容差命中率。
- VLM Trace 必须记录远程授权、处理状态和模型；API 返回 latency、token usage 与可选成本估算。隐私回归必须验证 `data/rag/assets` 外路径和摄像头帧无法进入视觉调用。
