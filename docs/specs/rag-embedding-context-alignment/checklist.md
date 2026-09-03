# HealthDesk RAG Embedding 上下文对齐 Checklist

> 每项必须通过命令输出、测试结果、数据库状态或报告数据验证。替身模型测试、真实 E5 测试和 FTS5 降级测试分别记录，不互相替代。

## 2026-09-01 执行结果

本轮迁移的核心质量、性能、安全降级和兼容阈值已通过，E5 知识库已激活并由本地服务实际使用。AC1-AC14、AC16-AC18 已有自动测试或真实运行证据；AC15 的主要保护路径已验证，少见环境故障的扩展破坏演练列在本节末尾。下方逐项清单保留为可重复执行的测试目录；本节记录本次运行的集中证据。

- [x] **MiniLM 基线已冻结。** 快照为 `data/rag/baselines/healthdesk_knowledge_minilm_20260828.db`，SHA-256 为 `bc7f87cd510e85aeed2deca574b2e3e1eccdedcdabb1f5861dd737e2e371e5e2`；使用与候选库相同 Gold Set 重跑的报告位于 `rag_evaluation/runs/e5-migration-minilm-baseline-profile-labels/`。
- [x] **真实 E5 能力已验证。** `intfloat/multilingual-e5-large` 实际输出 1024 维，Tokenizer 上限 512；模型 revision 为 `66076b8dc6e367337e3e90e6fb309fb0f3addaf6`，Tokenizer SHA-256 为 `f59925fcb90c92b894cb93e51bb9b4a6105c5c249fe54ce1c704420ac39b81af`。
- [x] **完整知识库已重建并校验。** 13 个来源由 733 个结构 child 对齐为 1073 个最终 child，另有 205 个视觉文本段；全部向量为有限 1024 维 `float32`，最终截断数为 0，最大输入 512 Token，`PRAGMA integrity_check=ok`。
- [x] **资源边界已达标。** 模型加载 3.36 秒，Embedding 2551.21 秒，总构建 2569.39 秒，吞吐 0.501 输入/秒，峰值 RSS 2.47 GB，小于 8 GiB；构建报告位于 `data/rag/reports/e5-migration/build_report.json`。
- [x] **迁移指标已达标。** 新 Hybrid@5 的 Source HitRate/Recall/MRR 均为 1.0000，Chunk Recall 为 0.7333，Chunk MRR 为 0.7333，预热 P95 为 258.53 ms；迁移对比位于 `rag_evaluation/runs/e5-migration-final-candidate/migration_comparison.json`。
- [x] **兼容与降级已验证。** 旧 MiniLM/384 维库不会加载 E5；超长查询、Dense 推理异常和指纹不兼容均只降级当前请求到 FTS5，后续短查询恢复 Hybrid；引用、限制码和 Trace 诊断保持可用。
- [x] **Memory 已隔离。** RAG 使用 E5/1024 维，Memory 保持 MiniLM/384 维；模型或维度不兼容的历史向量不做余弦点积、不被隐式重写，仍可参与词法回退。
- [x] **端到端与回归已通过。** 中文问答、英文 BLE 问答、Agent `search_health_knowledge`、长查询降级和后续恢复均通过；默认测试结果为 `342 passed, 1 skipped`，显式真实模型测试另行通过；Python 编译和依赖锁检查通过。
- [x] **活动服务已复核。** `http://127.0.0.1:8000/api/v1/knowledge/status` 当前报告 schema 3.3、1073 个文本向量、205 个视觉文本段、E5/1024 维、构建指纹 `6324af7525cafce0bd99d77af45d44b72134a5621d05f3eae95291a6b722d87b`，`dense_available=true`。

### 结论边界与残余验证

- 当前冻结 test split 只有 6 条样本，足以作为迁移回归门槛，不足以宣称具有统计意义的 RAG 效果提升；正式对外效果结论仍需扩充到至少 40 条覆盖多领域、难负例、跨语言、表格数值和医疗越界的样本。
- 已自动验证模型/向量异常、指纹篡改、旧库兼容和活动库保护；下载中断、Tokenizer 文件损坏、ONNX Runtime 不兼容、写库损坏和激活失败五个阶段尚未逐个做独立进程级破坏演练。
- 默认测试仍有 1 条 Starlette/httpx 迁移弃用警告，不影响本次功能和接口行为，后续升级测试客户端时处理。

## 迁移基线

- [ ] 当前 MiniLM 活动知识库已在实现前记录 SHA-256、模型、384 维、schema、向量数和构建时间。（验证：检查 `e5-migration-minilm-baseline` 报告及基线快照元数据）
- [ ] 冻结 test split 的旧 FTS-only 与旧 Hybrid 已使用同一数据库和 Gold Set 运行。（验证：报告中的数据库 SHA-256、Gold Set SHA-256、split 和 K 完全一致）
- [ ] 旧 Hybrid 确实使用 Dense，而不是 FTS 降级。（验证：旧报告的检索模式分布包含 `hybrid_rrf`，知识库状态显示 MiniLM/384 维且向量数大于 0）
- [ ] 冻结基线过程未修改活动知识库。（验证：运行前后 SHA-256 一致，固定 FTS 查询返回相同 chunk ID）

## 模型能力与输入契约

- [ ] **AC1** 真实 `intfloat/multilingual-e5-large` 报告实际维度 1024、Tokenizer 推理上限 512。（验证：显式真实模型测试输出 `dimensions=1024`、`tokenizer_max_tokens=512`）
- [ ] **AC1** 手写 Profile 与实际维度或上限不一致时在批量编码和候选库创建前失败。（验证：能力不一致故障注入测试通过，`.building` 文件不存在）
- [ ] **AC1** 能力信息包含模型、快照 revision 或制品 SHA-256、Tokenizer SHA-256、FastEmbed 和 ONNX Runtime 版本。（验证：检查活动库 `build_metadata` 和构建报告）
- [ ] **AC2** 中文、英文、中英混合和特殊符号输入均由实际 Tokenizer 计数。（验证：替身与真实 Tokenizer 边界测试通过，报告不使用估算 Token 作为最终长度）
- [ ] **AC2** Token 计数包含 E5 前缀、标题、章节、正文和特殊 Token。（验证：逐项增加字段时计数可观察上升，完整输入计数与无截断 Tokenizer 编码长度一致）
- [ ] **AC2** 全部成功构建的文本和视觉描述输入不超过 512 Token，最终截断数为 0。（验证：候选库 `max(token_count)<=512`，构建报告 `final_truncation_count=0`）
- [ ] FastEmbed 运行 Tokenizer 的截断配置不会掩盖完整长度。（验证：一个超过 512 Token 的输入在完整计数中保持超限，而推理 Tokenizer 计数会被识别为发生截断）

## Tokenizer 感知切块

- [ ] **AC3** 超过 512 Token 的普通文本按段落或句子形成多个合规 child。（验证：长文本专项测试中 child 数增加且每个完整 passage `<=512`）
- [ ] **AC3** 无标点长文本也能有界拆分，不死循环、不产生空 child。（验证：超长连续文本测试在超时限制内结束，所有片段非空）
- [ ] **AC3** 相同语料、模型和配置重复构建得到相同 child ID、顺序、页码、章节与 parent ID。（验证：运行两次构建并逐字段比较）
- [ ] **AC3** 再切分后正文可按顺序重组且没有内容丢失。（验证：去除结构性重复头部后与原草稿规范化正文一致）
- [ ] **AC4** 超长表格按连续行组拆分，每组保留表题、表头、来源和页码。（验证：长表格测试逐组检查表头与行覆盖集合）
- [ ] **AC4** 单个超长表格行或单元格不会被静默裁掉。（验证：超长单元格测试可重组原值，所有子表合规）
- [ ] **AC4** 超长视觉资产文本形成多个稳定段，并在每段保留资产 ID、标题或图注和页码。（验证：4000 字视觉相邻文本测试和数据库段记录）
- [ ] **AC4** 审校事实卡经过同一 passage 预算，不存在绕过校验的事实向量。（验证：超长事实卡测试产生多个 child，向量 Token 均合规）
- [ ] **AC5** 约 1500 估算 Token parent 完整保存并关联全部最终 child。（验证：父子外键和文本覆盖检查通过）
- [ ] **AC5** Embedding 表中没有以完整 parent 作为输入的向量。（验证：向量主键集合等于可索引 child 集合，且与 parent ID 集合无交集）

## 前缀与向量校验

- [ ] **AC6** 所有 child、事实卡和视觉文本段使用 `passage: `，所有 Dense 查询使用 `query: `。（验证：可观察替身分别捕获建库、Service、CLI、Agent Tool 和评测入口输入）
- [ ] **AC6** FastEmbed 的 `query_embed()` / `passage_embed()` 未被误认为会自动补前缀。（验证：项目格式化层捕获的最终文本仅出现一次正确前缀）
- [ ] **AC7** 向量数量与输入数量不一致时构建失败。（验证：少一个和多一个向量故障注入均不激活候选库）
- [ ] **AC7** 任一文本或资产向量不是 1024 维时构建失败。（验证：错误维度故障注入测试）
- [ ] **AC7** 任一向量包含 NaN 或 Infinity 时构建失败。（验证：两个非有限值故障注入测试）
- [ ] **AC7** 发现静默截断时构建失败。（验证：让推理 Tokenizer 上限低于声明上限，期望 `truncation_detected`）
- [ ] **AC7** 上述失败前后活动知识库 SHA-256 和固定查询结果不变。（验证：原子失败集成测试）

## SQLite 与兼容性

- [ ] 新建知识库使用 schema 3.3，`embeddings` 保存 Token 数，`asset_embedding_segments` 支持一资产多段。（验证：查询 `sqlite_master`、`PRAGMA table_info` 和唯一约束）
- [ ] SQLite 候选库通过 `PRAGMA integrity_check`、向量数量、维度、Token 上限和有限值复核。（验证：候选核验结果为 `ok`）
- [ ] **AC8** 旧 384 维 MiniLM 库被识别为 `legacy_embedding_profile`，状态明确显示 Dense 不可用。（验证：使用 T1 基线库启动 Service 并读取状态）
- [ ] **AC8** 旧库降级时不加载或下载 E5，FTS5 仍返回来源、页码和引用。（验证：模型工厂调用次数为 0，固定查询模式为 `fts5`）
- [ ] **AC8** 旧库降级结果不标记为 `hybrid_rrf` 或新 E5 Dense。（验证：Service、CLI、Agent Tool 和评测模式字段一致）
- [ ] **AC9** 新库元数据包含模型/制品、1024 维、Tokenizer/512、前缀、池化、相似度、切块配置和完整指纹。（验证：查询 `build_metadata` 并与报告交叉核对）
- [ ] **AC9** 只有元数据初检和运行时完整指纹均通过才加载向量。（验证：篡改 Tokenizer SHA 或制品指纹后 Dense 禁用，FTS 保持可用）
- [ ] **AC10** 构建报告包含原始/final child、超限、再切分、失败来源、零截断及 min/mean/P50/P95/P99/max。（验证：报告 schema 测试和真实报告字段检查）
- [ ] **AC10** 构建报告包含模型加载/Embedding/总耗时、吞吐、向量体积、数据库体积和峰值 RSS。（验证：真实构建报告数字均非负且单位明确）
- [ ] 一资产多个文本段在 SQLite 中有稳定 `segment_id` 和连续 ordinal。（验证：同一语料重复构建比较资产段记录）
- [ ] 远程图像向量仍保存在原 `asset_embeddings` 通道，未与 E5 文本段混写。（验证：视觉 schema 和现有图像向量测试）

## 检索、API 与 Agent 集成

- [ ] 正常兼容库第一次 Dense 查询只加载一次 E5，后续查询复用实例。（验证：模型工厂计数和预热/后续延迟）
- [ ] 超过 512 Token 的用户查询不静默截断，Dense 仅对本次请求降级。（验证：Service 返回 `query_token_limit_exceeded`，随后短查询仍可使用 Hybrid）
- [ ] 长查询降级时 FTS5、规则重排和引用仍工作。（验证：返回 `retrieval_mode=fts5`、命中和 citation）
- [ ] Dense 扫描只使用模型和 1024 维匹配的记录。（验证：混入错误模型/维度记录后不会参与排名或触发 shape 错误）
- [ ] 视觉文本检索对同一资产多个段取最高相似度且只返回一个资产结果。（验证：一资产三段测试）
- [ ] 原有远程图像向量文本查图通道继续通过。（验证：现有 `test_remote_multimodal_image_embedding_supports_text_to_image_search`）
- [ ] **AC6/AC9** API、CLI、Agent Tool 和评测入口报告同一 Profile、指纹和检索模式。（验证：同一短查询跨四入口比较诊断）
- [ ] 文本与视觉 HTTP 请求模型、路径和已有响应字段保持兼容。（验证：原 API 测试及旧响应字段断言通过）
- [ ] 新增响应包含 `limitations` 和 `embedding`，没有 Dense 降级时字段仍有稳定默认值。（验证：Pydantic 响应验证和 JSON 快照）
- [ ] Agent 在 Dense 降级时仍可基于词法证据完成安全回答，或在无证据时明确不回答。（验证：Agent 知识问答端到端测试）
- [ ] Agent Trace 记录模式、Dense 是否使用、限制代码、查询 Token 数和指纹摘要。（验证：读取持久化 Trace 事件）
- [ ] Reasoner、安全校验、引用和证据预算没有因新增诊断被绕过。（验证：现有知识问答与安全拒答回归测试）

## Memory 隔离

- [ ] **AC11** RAG 默认模型为 E5-large，Memory 默认模型仍为 MiniLM，两个环境变量互不覆盖。（验证：配置隔离测试）
- [ ] **AC11** 384 维兼容记忆继续参与余弦召回。（验证：已知向量排序测试）
- [ ] **AC11** 1024 维或不同模型记忆不与 384 维查询做点积，且仍可走词法回退。（验证：混合维度/模型测试无异常并返回预期词法结果）
- [ ] **AC11** 迁移没有删除、重写或隐式重建已有记忆向量。（验证：迁移前后记忆记录数、模型、维度和 BLOB 哈希一致）

## 失败处理、离线与隐私

- [ ] **AC15** 模型未下载且启用本地模式时返回可操作错误，不创建候选库。（验证：空缓存 `--local-files-only` 测试）
- [ ] **AC15** 磁盘不足在模型下载和候选库创建前失败。（验证：磁盘空间替身测试）
- [ ] **AC15** 下载中断、Tokenizer 不可读和 ONNX Runtime 不兼容均保留活动库。（验证：三个故障注入场景）
- [ ] **AC15** 普通单元测试不发起网络请求、不下载真实模型。（验证：网络禁用运行默认 pytest，模型缓存目录修改时间不变）
- [ ] **AC16** 相同语料、制品与配置重复构建得到相同 child ID、资产段 ID、维度和指纹。（验证：两次构建元数据/ID 集合比较）
- [ ] **AC16** 模型、Tokenizer、前缀、维度或切块配置任一变化都会产生不同指纹并阻止旧向量复用。（验证：参数化兼容测试）
- [ ] **AC18** 成功/失败报告和 Trace 不包含完整健康文档、用户问题原文、密钥或向量值。（验证：使用哨兵敏感字符串和向量字节扫描全部产物）
- [ ] 错误信息包含阶段、来源 ID、页码、Token 数和上限，足以定位问题但不泄露正文。（验证：对齐失败错误快照）

## 回归与质量

- [ ] **AC17** FTS5/BM25 字段、权重、查询模式和中文二/三元词片保持现有行为。（验证：现有词法索引和 query plan 测试）
- [ ] **AC17** RRF 保持关键词 `1/(60+rank)`、Dense `1.15/(60+rank)`。（验证：固定排名输入的精确数值断言）
- [ ] **AC17** 规则重排、精确数字/表格保护、来源多样性、受众过滤和引用格式回归通过。（验证：`test_rag.py` 相关测试）
- [ ] **AC17** 健康安全拒答和非诊断性声明保持现有行为。（验证：安全请求与健康教育请求测试）
- [ ] **AC18** 新增 Embedding/对齐专项测试全部通过。（验证：`.\.venv\Scripts\python.exe -m pytest healthdesk_agent/tests/test_rag_embedding_alignment.py -q`）
- [ ] **AC18** RAG、视觉、Memory 和评测相关测试全部通过。（验证：运行四个目标测试文件并记录结果）
- [ ] **AC18** 全项目默认测试全部通过，真实模型测试仅因未显式启用而跳过。（验证：`.\.venv\Scripts\python.exe -m pytest`）
- [ ] Python 编译检查无错误。（验证：`.\.venv\Scripts\python.exe -m compileall healthdesk_agent scripts`）
- [ ] 没有未完成的 TBD/TODO、临时调试输出或本功能产生的模型/数据库/敏感报告进入版本控制。（验证：文本扫描、`git diff --check` 和 `git status --short`）

## 真实模型与指标

- [ ] **AC12** 显式真实模型测试已启用并通过，不是 skip 或替身结果。（验证：设置 `HDA_RUN_REAL_E5_TESTS=1` 运行 `test_rag_embedding_integration.py -m real_embedding`）
- [ ] **AC12** 真实构建产生的每个 RAG 文本向量都是有限的 1024 维 `float32`，数量等于可索引 child 数。（验证：候选数据库 SQL/NumPy 审计）
- [ ] **AC12** 真实构建后可执行中文、英文查询和 Agent `search_health_knowledge` 调用。（验证：三个端到端查询均返回带引用结果）
- [ ] **AC13** 新 Hybrid Source HitRate@5 和 Source Recall@5 均不低于 1.00。（验证：冻结 test split 迁移报告）
- [ ] **AC13** 新 Hybrid Source MRR@5 不低于 0.90。（验证：冻结 test split 迁移报告）
- [ ] **AC13** 新 Hybrid Chunk Recall@5 不低于 0.6833，Chunk MRR@5 不低于 0.6333。（验证：冻结 test split 迁移报告）
- [ ] **AC13** 迁移报告并列旧 Hybrid、FTS-only 与新 Hybrid，样本数和数据库/Gold Set 哈希明确。（验证：报告表头和元数据）
- [ ] **AC13** 冻结 test split 未用于反复调参。（验证：调参记录只引用 dev split；test 报告仅在候选固定后生成）
- [ ] **AC14** 当前真实知识库预热后的 Hybrid P95 不超过 2 秒。（验证：固定查询集报告包含样本数、预热方式和原始延迟）
- [ ] **AC14** 真实 E5 模型加载与批量建库峰值 RSS 不超过 8 GiB。（验证：进程级采样报告）
- [ ] **AC14** 模型下载体积、索引体积、构建时间、吞吐和冷启动时间均为实测值。（验证：真实构建报告，不接受模型说明估算）
- [ ] 完整重建通过后才原子激活 E5 活动库。（验证：活动库状态、SHA-256 和激活模式）
- [ ] 若真实模型、指标或性能任一硬标准失败，活动库保持旧版可用且功能状态报告为未完成。（验证：失败演练或实际失败记录）

## 端到端场景

- [ ] **场景 1：正常中文健康问答。** 用户询问“长期久坐对健康有什么影响” -> Agent 调用本地知识工具 -> E5 query 前缀 -> Hybrid/RRF -> 返回带页码来源的非诊断性回答。（验证：Agent 输出、工具观察和 Trace 三者一致）
- [ ] **场景 2：英文设备知识问答。** 用户询问 Polar/BLE 协议问题 -> developer audience 检索 -> 英文 E5 Dense 与 FTS 融合 -> 返回协议来源。（验证：命中设备协议来源并保留引用）
- [ ] **场景 3：超长查询降级。** 输入超过 512 模型 Token -> 不截断、不执行 Dense -> FTS5 继续返回结果或明确无证据 -> Trace 记录限制。（验证：本次模式为 FTS5，随后短查询恢复 Hybrid）
- [ ] **场景 4：旧库启动。** 使用冻结 MiniLM 库启动 Service -> 状态显示 Dense 不兼容 -> 不加载 E5 -> API 和 Agent 仍可使用 FTS5。（验证：无 500、无下载、引用可用）
- [ ] **场景 5：长表格证据。** 查询位于拆分后表格末尾的数值 -> Dense/FTS 能召回对应子表 -> 结果保留表题、表头、页码和来源。（验证：命中不是只编码表格前部的片段）
- [ ] **场景 6：视觉描述后段证据。** 查询只出现在视觉资产最后一个文本段 -> 资产段 Dense 命中 -> 同一资产只返回一次。（验证：dense rank 来自后段且资产去重）
- [ ] **场景 7：Memory 隔离。** 用户已有 384 维偏好记忆，同时 RAG 使用 1024 维 -> 健康问答调用 E5，个性化召回调用 MiniLM -> 两条链路均无 shape 错误或隐式重建。（验证：模型调用记录和记忆 BLOB 哈希）
- [ ] **场景 8：构建失败保护。** 在候选编码中注入 NaN -> 构建失败 -> 当前活动库 SHA-256 不变 -> 原知识查询仍可用。（验证：失败报告和前后查询）
