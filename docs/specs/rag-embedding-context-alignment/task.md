# HealthDesk RAG Embedding 上下文对齐 Tasks

## 文件清单

| 操作 | 文件 | 职责 |
|---|---|---|
| 修改 | `healthdesk_agent/rag/embeddings.py` | E5 Profile、实际能力、无截断计数、前缀、向量校验和指纹 |
| 修改 | `healthdesk_agent/rag/chunking.py` | 结构草稿与最终 child/parent 两阶段切块 |
| 新建 | `healthdesk_agent/rag/embedding_alignment.py` | Tokenizer 感知文本、表格、事实卡与视觉描述再切分 |
| 新建 | `healthdesk_agent/rag/telemetry.py` | Token 分位数、耗时、吞吐和进程 RSS 峰值 |
| 修改 | `healthdesk_agent/rag/models.py` | 资产段、Dense 诊断及响应数据契约 |
| 修改 | `healthdesk_agent/rag/builder.py` | 模型预检、输入对齐、批量编码、报告和激活门控 |
| 修改 | `healthdesk_agent/rag/store.py` | schema 3.3、Token 数、多段资产向量和候选校验 |
| 修改 | `healthdesk_agent/rag/retriever.py` | 两阶段兼容检查、查询限长、显式降级和资产段聚合 |
| 修改 | `healthdesk_agent/rag/service.py` | 检索诊断和 Dense 状态输出 |
| 修改 | `healthdesk_agent/memory.py` | Memory 模型隔离和模型/维度保护 |
| 修改 | `healthdesk_agent/tools.py` | 传递知识检索诊断 |
| 修改 | `healthdesk_agent/runtime.py` | 将非敏感 Dense 诊断写入 Trace |
| 修改 | `healthdesk_agent/rag/evaluation.py` | 模型、指纹、降级与性能评测字段 |
| 修改 | `scripts/build_knowledge_base.py` | 模型本地模式和报告参数 |
| 修改 | `scripts/query_knowledge_base.py` | 展示检索诊断 |
| 修改 | `scripts/evaluate_rag.py` | 旧基线与新 Hybrid 对比输入 |
| 修改 | `pyproject.toml` | `psutil` 直接依赖和真实模型测试 marker |
| 修改 | `uv.lock` | 同步依赖锁定 |
| 新建 | `healthdesk_agent/tests/test_rag_embedding_alignment.py` | 替身模型、前缀、计数和再切分专项测试 |
| 新建 | `healthdesk_agent/tests/test_rag_embedding_integration.py` | 显式真实 E5 集成测试 |
| 修改 | `healthdesk_agent/tests/test_rag.py` | Builder、Store、旧库降级和原子失败测试 |
| 修改 | `healthdesk_agent/tests/test_visual_rag.py` | 视觉文本多段向量与资产级聚合测试 |
| 修改 | `healthdesk_agent/tests/test_rag_evaluation.py` | 评测诊断和报告测试 |
| 修改 | `healthdesk_agent/tests/test_memory_and_loop.py` | RAG/Memory 隔离和 Agent Trace 测试 |

## T1：冻结 MiniLM 迁移基线

**文件：** 当前活动知识库、`rag_evaluation/runs/e5-migration-minilm-baseline/`

**依赖：** 无，必须在任何实现代码修改前执行。

**步骤：**
1. 记录当前活动知识库 SHA-256、schema、模型、维度、向量数和构建时间。
2. 在不修改活动库的前提下保存一个带哈希命名的 MiniLM 基线副本或只读快照。
3. 对冻结 test split 运行 FTS-only 与真实旧 Hybrid，保存完整 JSON/Markdown 报告和延迟数据。
4. 确认旧 Hybrid 的检索模式实际包含 Dense，而非已有降级结果。

**验证：** 运行基线报告检查，期望报告包含 MiniLM、384 维、数据库哈希、`hybrid_rrf` 模式计数及 Source/Chunk 指标；活动数据库哈希与运行前一致。

## T2：定义独立 Profile 与能力契约

**文件：** `healthdesk_agent/rag/embeddings.py`

**依赖：** T1

**步骤：**
1. 定义 `EmbeddingProfile`、`EmbeddingCapabilities`、`PreparedEmbeddingInput` 和 `EmbeddingBatchResult`。
2. 增加 `RAG_E5_PROFILE`，固定 E5-large、1024 维、512 Token 及两个前缀。
3. 将 Memory 默认模型拆成独立常量，保留原 MiniLM 值。
4. 保持模块导入阶段不加载或下载任何模型。

**验证：** 运行 Embedding 契约单元测试，期望两个默认配置相互独立，导入模块时替身下载调用次数为 0。

## T3：实现 FastEmbed 实际能力探测

**文件：** `healthdesk_agent/rag/embeddings.py`

**依赖：** T2

**步骤：**
1. 用 Profile 初始化 FastEmbed，并取得底层模型目录和运行 Tokenizer。
2. 读取运行 Tokenizer 截断上限，克隆 Tokenizer 后禁用截断。
3. 用短 passage 探针取得实际输出维度并校验有限 `float32`。
4. 记录 FastEmbed/ONNX Runtime 版本、模型快照 revision、Tokenizer SHA-256 和制品身份。
5. 声明能力与实际能力不一致时抛出不含输入正文的明确异常。

**验证：** 使用 1024/512 替身运行时测试能力探测成功；分别注入错误维度、错误上限和不可读 Tokenizer，期望均在正式批量编码前失败。

## T4：实现前缀、完整 Token 计数和批量校验

**文件：** `healthdesk_agent/rag/embeddings.py`

**依赖：** T3

**步骤：**
1. 实现 passage/query 的唯一格式化入口，显式添加 E5 前缀。
2. 使用无截断克隆 Tokenizer 对完整格式化输入计数，并包含特殊 Token。
3. 实现 `prepare_passage()`、`prepare_query()` 和超限异常。
4. 实现默认 batch 8 的 `embed_prepared()`，逐项核对推理 Token 数、向量数量、1024 维、`float32`、有限值和零截断。
5. 实现单查询向量生成并复用相同校验逻辑。

**验证：** 使用可观察替身对中文、英文、中英混合和边界长度输入运行测试，期望 passage/query 前缀正确、512 可通过、513 被拒绝，并能捕获数量错误、NaN、Infinity 和错误维度。

## T5：实现指纹和两阶段兼容检查

**文件：** `healthdesk_agent/rag/embeddings.py`

**依赖：** T3、T4

**步骤：**
1. 将 Profile、实际能力和 `ChunkingConfig` 转成字段排序的规范 JSON。
2. 用 SHA-256 生成完整构建指纹。
3. 实现无模型加载的元数据初检，识别旧 MiniLM、缺字段、错误维度、前缀和切块配置。
4. 实现模型加载后的 Tokenizer/制品完整指纹复检。
5. 返回稳定原因代码，不在异常或状态中写入完整输入。

**验证：** 运行兼容矩阵测试，期望相同配置指纹稳定；模型、Tokenizer、前缀、维度或切块配置任一变化均不兼容，旧库初检不加载模型。

## T6：拆分结构草稿与最终父子切块

**文件：** `healthdesk_agent/rag/chunking.py`

**依赖：** T2

**步骤：**
1. 定义 `ChunkingConfig`、`ChunkDraft` 和 `ChunkAlignmentResult`。
2. 将当前页码、标题、普通文本、表格和图像区域逻辑迁入 `structure_document()`。
3. 将稳定 child ID、连续 ordinal、parent 分组和 parent ID 迁入 `finalize_document_chunks()`。
4. 让稳定 ID 使用来源、结构位置、split path 和规范化文本，不使用时间或随机数。
5. 保留 `chunk_document()` 兼容包装及现有 FTS-only 行为。

**验证：** 运行现有 chunking 测试和新增重复构建测试，期望标题、页码、表格类型、约 55 重叠、parent 关系及 ID 确定性保持一致。

## T7：实现普通文本 Tokenizer 对齐

**文件：** `healthdesk_agent/rag/embedding_alignment.py`

**依赖：** T4、T6

**步骤：**
1. 实现 `TokenizerAlignedChunker.align_document()` 的候选计数循环。
2. 按段落、句子、标点片段顺序拆分超限普通文本。
3. 对仍超限内容使用真实 Token 计数二分最长可容纳前缀，并优先回退到邻近语义边界。
4. 保证每轮消费非空内容并保留页码、章节、语言、类型和 split path。
5. 对每个结果重新计算完整 passage Token，任何超限或空片段立即失败。

**验证：** 运行长中文、长英文、混合文本、无标点长串和极长标题测试，期望所有结果 `<=512`、正文无丢失、顺序和 ID 输入稳定且循环有界。

## T8：实现表格、事实卡与视觉描述对齐

**文件：** `healthdesk_agent/rag/embedding_alignment.py`、`healthdesk_agent/rag/models.py`

**依赖：** T7

**步骤：**
1. 实现表题/表头识别和连续行组拆分，每组重复必要表题与表头。
2. 处理单个超长表格行或单元格，保留行标识并禁止丢弃内容。
3. 实现 `align_reviewed_fact()`，让事实卡与普通 child 共用 passage 预算。
4. 定义 `AssetEmbeddingSegment`，按资产标识、图注、描述、OCR 和相邻文本的稳定顺序分段。
5. 生成稳定 segment ID，并保证每个视觉文本段 `<=512`。

**验证：** 运行长表格、超长单元格、长事实卡和 4000 字视觉相邻文本测试，期望表头/资产标识保留、内容可重组、段 ID 稳定且截断数为 0。

## T9：实现构建性能与 Token 指标采集

**文件：** `healthdesk_agent/rag/telemetry.py`、`pyproject.toml`、`uv.lock`

**依赖：** T2

**步骤：**
1. 定义 `BuildEmbeddingMetrics` 和确定性分位数计算。
2. 实现单调计时和 `psutil` 进程 RSS 周期采样器。
3. 确保采样线程在正常、异常和中断路径停止并保留峰值。
4. 将 `psutil` 作为直接依赖写入项目并同步锁文件。

**验证：** 运行 telemetry 单元测试，期望已知 Token 数列的 min/mean/P50/P95/P99/max 正确，临时分配内存后峰值不低于基线，测试结束无残留采样线程。

## T10：升级 SQLite schema 与 Writer

**文件：** `healthdesk_agent/rag/store.py`、`healthdesk_agent/rag/models.py`

**依赖：** T4、T8

**步骤：**
1. 将文本 `embeddings` 增加真实 `token_count`，schema 版本提升到 3.3。
2. 新增 `asset_embedding_segments` 表、唯一约束和查询索引。
3. 实现文本批次和资产段批次写入，验证记录、向量和 Token 数一一对应。
4. 保留 `asset_embeddings` 图像向量通道及旧 schema 只读能力。
5. 实现候选库数量、维度、有限值、Token 上限和 `PRAGMA integrity_check` 校验。

**验证：** 运行 Store 测试，期望合法候选通过；数量不匹配、错误维度、非有限向量、Token 超限和重复资产段均事务失败，数据库 integrity check 为 `ok`。

## T11：接入 Builder 模型预检

**文件：** `healthdesk_agent/rag/builder.py`

**依赖：** T3、T5、T9

**步骤：**
1. 在候选数据库创建前检查模型缓存状态和可用磁盘空间。
2. 缓存缺失时按 `max(5 GiB, 2×声明体积)` 检查空间，并支持显式 `local_files_only`。
3. 加载 `FastEmbedder(RAG_E5_PROFILE)` 并完成能力探测，记录加载耗时和峰值 RSS。
4. 模型缺失、下载失败、Tokenizer 错误和 ONNX 错误转换为可操作且脱敏的构建错误。
5. FTS-only 路径完全跳过预检和模型加载。

**验证：** 使用替身文件系统和模型工厂测试缓存命中、空间不足、本地模型缺失、加载错误及 FTS-only，期望失败发生在 `.building` 文件创建前。

## T12：接入文档、事实卡和资产 Token 对齐

**文件：** `healthdesk_agent/rag/builder.py`

**依赖：** T6、T7、T8、T11

**步骤：**
1. 对每个来源执行 `structure_document -> align_document -> finalize_document_chunks`。
2. 将审校事实卡改为 `align_reviewed_fact()`，支持一条事实形成多个 child。
3. 为全部视觉资产生成零个或多个 `AssetEmbeddingSegment`。
4. 汇总原始/final child、超限、再切分、失败来源和真实 Token 分布。
5. FTS-only 继续使用兼容包装，不伪造 E5 Token 指标或指纹。

**验证：** 使用多来源替身语料构建内存结果，期望所有 Dense child/事实卡/资产段长度合规，parent 覆盖全部最终 child，parent 本身没有待编码输入。

## T13：接入批量向量、元数据与构建报告

**文件：** `healthdesk_agent/rag/builder.py`、`healthdesk_agent/rag/store.py`

**依赖：** T9、T10、T12

**步骤：**
1. 为最终 child 和资产段创建 `PreparedEmbeddingInput`，默认 batch 8 编码。
2. 把通过校验的向量和 Token 数写入候选库。
3. 写入 Profile、实际能力、制品、Tokenizer、前缀、切块配置和完整指纹。
4. 生成包含 Token 分布、吞吐、耗时、RSS、向量体积和数据库体积的报告。
5. 报告只保存来源 ID 和错误类别，不保存正文、查询或向量。

**验证：** 运行替身 Dense 构建，期望向量数等于 child 数、资产段数可大于资产数、元数据完整、最终截断数为 0，报告脱敏扫描通过。

## T14：强化候选核验与原子激活

**文件：** `healthdesk_agent/rag/builder.py`、`healthdesk_agent/rag/store.py`

**依赖：** T10、T13

**步骤：**
1. Writer 关闭后重新只读打开 `.building` 并执行候选校验。
2. 只有校验成功才调用现有原子替换或 SQLite online backup。
3. 对模型异常、对齐失败、编码中断、候选损坏和激活失败生成失败报告。
4. 所有失败路径保留活动数据库原文件和可查询结果。
5. 清理策略只处理本次候选文件，不删除活动库、模型缓存或基线快照。

**验证：** 对五个失败阶段逐一故障注入，期望活动库 SHA-256 和 FTS 查询结果不变，失败报告包含阶段和原因且不含正文。

## T15：实现 Retriever 两阶段兼容状态

**文件：** `healthdesk_agent/rag/retriever.py`

**依赖：** T5、T10

**步骤：**
1. 初始化时读取元数据并执行不加载模型的 Profile 初检。
2. 在 `status()` 中输出 Dense 可用性、Profile、维度、指纹摘要和稳定降级原因。
3. 只有初检兼容且请求 Dense 时延迟创建单例 E5 Runtime。
4. 加载后执行 Tokenizer/制品完整指纹复检。
5. 旧 schema、旧 MiniLM、缺指纹和篡改元数据均安全禁用 Dense。

**验证：** 运行旧库和新库状态矩阵，期望旧 MiniLM 显示 `legacy_embedding_profile` 且模型加载次数为 0；新库首次 Dense 查询只加载一次。

## T16：实现查询限长、Dense 召回与诊断

**文件：** `healthdesk_agent/rag/retriever.py`、`healthdesk_agent/rag/models.py`

**依赖：** T4、T15

**步骤：**
1. 定义 `DenseCompatibility`、`RetrievalDiagnostics` 和 `RetrievalResult`。
2. 新增 `search_with_diagnostics()`，保留原 `search()` 兼容包装。
3. 查询先 `prepare_query()`；超限、模型不可用或指纹复检失败时仅跳过 Dense。
4. Dense 只扫描模型和 1024 维匹配的记录，继续使用精确 cosine。
5. 保持现有 FTS5、RRF 公式、规则重排、来源多样性、安全拒答和引用格式。

**验证：** 使用可观察替身运行正常、`use_dense=false`、513 Token 查询、模型异常和指纹异常场景，期望模式与限制代码准确，FTS 结果仍可用且 RRF 回归快照不变。

## T17：实现视觉文本段 Dense 聚合

**文件：** `healthdesk_agent/rag/retriever.py`

**依赖：** T10、T16

**步骤：**
1. 从 `asset_embedding_segments` 读取兼容 E5 文本向量。
2. 对全部候选段计算 cosine，并按 `asset_id` 取最高段分。
3. 维持资产级去重、过滤、引用和现有视觉融合行为。
4. 保留 `asset_embeddings` 的远程图像向量查询，不把旧描述向量冒充 E5。
5. 视觉查询超限时同样保留 asset FTS 并返回限制代码。

**验证：** 构造一资产三段和两资产混合库，期望命中最佳段的资产只返回一次；图像向量测试保持通过，旧描述向量不参与 E5 Dense。

## T18：扩展 Service、响应模型与 API 状态

**文件：** `healthdesk_agent/rag/models.py`、`healthdesk_agent/rag/service.py`、`healthdesk_agent/api.py`

**依赖：** T16、T17

**步骤：**
1. 为文本和视觉响应增加带默认值的 `limitations` 与 `embedding`。
2. Service 使用诊断入口并将稳定原因映射为简短可读说明。
3. `status()` 暴露 Dense 兼容状态但不触发模型加载。
4. 保持请求模型、HTTP 路径、Agent 工具参数和已有响应字段不变。
5. 确认 Pydantic `extra="forbid"` 响应可接受新增字段。

**验证：** 运行 API 测试，期望正常 Hybrid、FTS-only、旧库降级和长查询均返回 200；旧字段不变，新增诊断字段结构稳定。

## T19：接入 Agent Tool 与 Trace

**文件：** `healthdesk_agent/tools.py`、`healthdesk_agent/runtime.py`

**依赖：** T18

**步骤：**
1. 让两个知识检索工具原样传递 Service 诊断。
2. 从工具观察中提取 retrieval mode、dense used、限制代码、查询 Token 数和指纹摘要。
3. 将上述非敏感字段写入结构化 Agent Trace。
4. 保持证据预算、Reasoner、安全校验、无证据拒答和引用处理不变。
5. 确认 Trace 不保存用户问题原文、完整知识片段或向量。

**验证：** 运行 Agent 知识问答测试，期望 Hybrid 与 FTS 降级都能完成回答路径，Trace 可区分 Dense 状态且隐私扫描通过。

## T20：完成 Memory 模型隔离

**文件：** `healthdesk_agent/memory.py`

**依赖：** T2、T4

**步骤：**
1. 将 Memory 默认配置改为独立 MiniLM 常量，不读取 RAG Profile。
2. 保存记忆向量时继续记录 Memory 模型名和实际维度。
3. 召回时仅对模型名和 shape 与当前 Memory 查询向量一致的记录计算 cosine。
4. 不兼容记忆保留词法、时效、重要性和关系图评分，不删除或重建。
5. RAG 模型环境变量不得覆盖 Memory 模型；Memory 环境变量仍可独立配置。

**验证：** 构造 384 维兼容、1024 维不兼容和不同模型同维度记录，期望只有兼容记录参与余弦，其他记录可词法召回且数据库内容不变。

## T21：扩展评测与命令行入口

**文件：** `healthdesk_agent/rag/evaluation.py`、`scripts/build_knowledge_base.py`、`scripts/query_knowledge_base.py`、`scripts/evaluate_rag.py`、`pyproject.toml`

**依赖：** T13、T18

**步骤：**
1. 评测报告加入实际 Profile、维度、指纹、检索模式分布和 Dense 降级计数。
2. 记录查询 P50/P95/max、预热方式、样本数和超限查询数。
3. 让迁移评测显式读取 T1 的旧 Hybrid 报告，与 FTS-only、新 Hybrid 并列输出。
4. 建库 CLI 增加 `--local-files-only` 和报告目录参数；查询 CLI 展示诊断。
5. 注册真实模型测试 marker，默认测试不得触发模型下载。

**验证：** 使用替身报告运行三个脚本测试，期望模式标签不混淆、旧基线来自冻结文件、诊断字段完整，默认 pytest 收集不下载模型。

## T22：补充 Embedding Runtime 单元测试

**文件：** `healthdesk_agent/tests/test_rag_embedding_alignment.py`

**依赖：** T2-T5

**步骤：**
1. 建立可观察的假 Tokenizer、假 FastEmbed 模型和向量故障注入器。
2. 覆盖能力探测、前缀、特殊 Token 计数、512/513 边界和批量顺序。
3. 覆盖错误维度、数量不一致、NaN、Infinity、零范数和静默截断。
4. 覆盖指纹确定性和任一字段变化失配。
5. 断言异常与日志不包含完整测试正文。

**验证：** `python -m pytest healthdesk_agent/tests/test_rag_embedding_alignment.py -q` 全部通过，网络访问替身调用次数为 0。

## T23：补充 Tokenizer 对齐专项测试

**文件：** `healthdesk_agent/tests/test_rag_embedding_alignment.py`

**依赖：** T6-T8、T22

**步骤：**
1. 覆盖普通中英文段落、无标点长串和长标题预算。
2. 覆盖表格行组、重复表头和超长单元格。
3. 覆盖长审校事实卡与视觉描述/OCR/相邻文本分段。
4. 比较重复运行的 split path、ID、页码、顺序和 parent 关系。
5. 验证可重组正文无丢失，全部最终 passage `<=512`。

**验证：** 专项测试重复运行两次结果一致，最终截断计数为 0，故障样例返回来源 ID 与页码而非正文。

## T24：补充 Builder、Store 与原子失败测试

**文件：** `healthdesk_agent/tests/test_rag.py`

**依赖：** T10-T14

**步骤：**
1. 覆盖 schema 3.3、Token 数、资产段表、候选完整性和元数据。
2. 覆盖 Dense/FTS-only 构建路径及事实卡再切分。
3. 在预检、对齐、编码、写库和激活阶段注入失败。
4. 每次失败前后比较活动库 SHA-256 与固定 FTS 查询结果。
5. 扫描成功/失败报告，确认性能字段完整且无敏感正文或向量。

**验证：** `python -m pytest healthdesk_agent/tests/test_rag.py -q` 全部通过，五类失败均保持活动库不变。

## T25：补充 Retriever、Service 与视觉回归测试

**文件：** `healthdesk_agent/tests/test_rag.py`、`healthdesk_agent/tests/test_visual_rag.py`

**依赖：** T15-T18

**步骤：**
1. 覆盖旧 MiniLM、缺指纹、错误维度、新库兼容和模型加载一次性。
2. 覆盖长查询 FTS 降级、模式标签、限制代码和引用。
3. 覆盖 RRF 数值、规则重排、来源多样性、受众过滤和安全拒答回归。
4. 覆盖资产多段 max 聚合、资产去重及远程图像向量兼容。
5. 覆盖文本/视觉 API 的向后兼容响应。

**验证：** 两个测试文件全部通过；旧库测试不加载模型，FTS/RRF 快照与迁移前一致。

## T26：补充 Memory、Agent Trace 与评测测试

**文件：** `healthdesk_agent/tests/test_memory_and_loop.py`、`healthdesk_agent/tests/test_rag_evaluation.py`

**依赖：** T19-T21

**步骤：**
1. 覆盖 Memory 384/1024 维、模型名不一致和词法回退。
2. 覆盖 Agent Tool 在 Hybrid 与 FTS 降级时的结果与 Trace。
3. 覆盖 Trace 和报告隐私扫描。
4. 覆盖旧基线、FTS-only、新 Hybrid 三列指标及模式分布。
5. 覆盖阈值检查仍读取冻结 test split，不能用 dev split 通过。

**验证：** 两个测试文件全部通过；Memory 数据未重建，Trace 不含原问题，评测错误模式会被明确判失败。

## T27：运行默认回归与静态验证

**文件：** 全项目

**依赖：** T22-T26

**步骤：**
1. 对修改模块运行 Python 编译检查。
2. 运行全部默认 pytest，确认真实 E5 marker 默认跳过。
3. 检查测试期间没有网络请求或模型下载。
4. 检查 git diff，只保留本功能改动并尊重工作区已有修改。
5. 记录测试总数、通过数、跳过数和耗时。

**验证：** `python -m compileall healthdesk_agent scripts` 成功；`python -m pytest` 全部通过，除显式真实模型测试外无新增跳过或失败。

## T28：执行真实 E5 集成验收与完整重建

**文件：** `healthdesk_agent/tests/test_rag_embedding_integration.py`、真实模型缓存和活动知识库

**依赖：** T27

**步骤：**
1. 显式启用真实模型 marker，下载或加载固定 E5-large 制品。
2. 验证实际 Tokenizer 上限 512、输出 1024 维、两个前缀及有限 `float32` 向量。
3. 使用真实来源完整构建候选知识库，测量下载/加载、构建时间和峰值 RSS。
4. 校验候选库全部 child/资产段 Token、向量数量、维度、指纹和 integrity check。
5. 通过后用原子机制重建活动知识库；比较激活前后的预期模型与数据库哈希。

**验证：** 真实集成测试通过，活动库状态显示 E5-large/1024/512/完整指纹，最终截断数为 0，峰值 RSS 不超过 8 GiB；失败时旧活动库仍可查询。

## T29：执行迁移评测和性能验收

**文件：** `rag_evaluation/runs/e5-migration-*/`、构建报告

**依赖：** T28

**步骤：**
1. 在同一冻结 test split 上运行新 FTS-only 与新 Hybrid，预热方式和 K 与 T1 一致。
2. 将 T1 旧 Hybrid 基线、新 FTS-only 和新 Hybrid 合并成迁移报告。
3. 检查 Source HitRate/Recall/MRR、Chunk Recall/MRR 的批准阈值。
4. 检查固定查询集 Hybrid P95 不超过 2 秒，并列出模型冷启动时间。
5. 对失败样例做分类，不使用冻结 test split 调参；只允许修复实现缺陷后完整重跑。

**验证：** 新 Hybrid 达到 Spec AC13 指标，预热后 P95 `<=2s`、峰值 RSS `<=8 GiB`；报告包含样本数、数据库哈希、指纹、模式分布、性能代价和失败样例。

## T30：按 checklist 完成最终验收

**文件：** `docs/specs/rag-embedding-context-alignment/checklist.md`

**依赖：** T29、已批准的 checklist

**步骤：**
1. 逐项执行 checklist 的命令和可观察场景。
2. 为每项记录实际结果、命令摘要、报告路径或数据库状态证据。
3. 未通过项先修复并重跑相关任务及回归测试。
4. 确认没有未完成占位符、临时调试输出、敏感报告或模型文件进入版本控制。
5. 汇总通过数、未通过项、残余风险和真实模型性能数据。

**验证：** checklist 全部条目有实际证据；所有硬性验收标准通过后才能报告功能完成。

## 执行顺序

```text
T1
 ↓
T2 -> T3 -> T4 -> T5
 ↓          ↓
T6 -------> T7 -> T8
 ↓                 ↓
T9 -> T10 -> T11 -> T12 -> T13 -> T14
                         ↓
T15 -> T16 -> T17 -> T18 -> T19
  └──────────────────────────> T20
                         ↓
                        T21
                         ↓
T22 -> T23 -> T24 -> T25 -> T26
                         ↓
                        T27
                         ↓
                        T28
                         ↓
                        T29
                         ↓
                        T30
```

T9 可在 T3-T8 期间独立实现；T20 在 T2/T4 完成后可与 Retriever 工作并行，但必须在 T26 前完成。真实模型下载、活动库重建和迁移指标仅在默认回归全部通过后执行。

## 执行状态（2026-09-01）

T1-T30 已按批准顺序完成：先冻结 MiniLM/384 维基线，再实现 Profile、Tokenizer 对齐、schema 3.3、候选库校验、Retriever 降级、Agent Trace 和 Memory 隔离；默认回归通过后，执行真实 E5 测试、完整建库、冻结集评测、候选激活及线上复核。实测证据、通过阈值和残余验证项见 `checklist.md` 的“2026-09-01 执行结果”。
