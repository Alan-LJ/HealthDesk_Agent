# HealthDesk RAG Embedding 上下文对齐 Plan

## 架构概览

本次改造保留现有“本地文档解析 -> 父子切块 -> SQLite FTS5 与向量持久化 -> NumPy 精确余弦检索 -> RRF 与规则重排”的主链路，在结构切块和向量生成之间新增一层 **Embedding 能力与输入对齐层**。该层以 FastEmbed 实际加载的模型和 Tokenizer 为事实来源，统一完成 E5 前缀构造、无截断 Token 计数、超限再切分、运行能力校验和向量输出校验。

### 1. Embedding Profile 与运行时

新增独立的 RAG Embedding Profile，声明 `intfloat/multilingual-e5-large`、预期 1024 维、预期上限 512 Token、`query: ` / `passage: ` 前缀、池化和余弦归一化策略。运行时加载 FastEmbed 后读取实际输出维度、实际 Tokenizer 截断上限和模型制品信息，并与声明逐项核对；不一致时在候选数据库创建前失败。

FastEmbed 0.8.0 的 `query_embed()` 与 `passage_embed()` 都直接委托给通用 `embed()`，不会自动添加 E5 前缀。因此前缀由 HealthDesk 显式添加。Token 计数使用从实际运行 Tokenizer 克隆出的“禁用截断计数器”，计算前缀、标题、章节、正文和特殊 Token 的完整长度；FastEmbed 自身的截断 Tokenizer 只用于推理，并通过前后计数一致性验证没有发生截断。

### 2. 结构切块、Tokenizer 对齐与父子重建

文档先按现有页码、标题、段落、句子、表格和图像区域形成结构化 `ChunkDraft`，约 420/600 的项目估算 Token 只负责初步组织语义单元。随后输入对齐层按最终 `passage: 标题 + 章节 + 正文` 计算真实 Token：合规草稿直接进入最终化；超限普通文本按段落和句子递归拆分，表格按行组拆分并重复表题与表头，无法安全拆分的输入返回带来源和页码的构建错误。

所有拆分完成后再统一生成稳定 child ID、顺序和 parent 关系。约 1500 项目估算 Token 的 parent 由最终 child 重建并完整保存，只作为后续上下文容器，不进入 Embedding。审校事实卡走同一输入对齐流程，避免绕过长度校验。

### 3. 视觉资产文本分段

视觉资产的标题、图注、OCR、视觉描述和必要相邻文本先形成带资产标识的文档语义输入。超长内容使用同一 Tokenizer 对齐器拆成一个或多个 `AssetEmbeddingSegment`，每段独立生成 1024 维文本向量并保存资产 ID、段序和 Token 数。检索时对同一资产的多个文本段取最高余弦相似度后再参加视觉资产排序，因此不会为了维持“一资产一向量”而静默截断相邻文本。现有远程图像向量通道保持不变。

### 4. 预检、候选构建与原子激活

构建器在解析语料和创建 `.building` 数据库前执行模型预检，包括模型是否可获得、缓存或下载所需空间、Tokenizer 可读性、ONNX 可加载性、实际维度和上限探测。通过后依次执行解析、结构切块、真实 Token 对齐、向量批处理和 SQLite 写入。

向量写入前统一检查输入数量、无截断 Token 长度、向量数量、1024 维、`float32` 和有限值。任一错误只删除或保留未激活候选库供诊断，不覆盖当前数据库；全部校验和元数据提交成功后继续使用现有原子替换或 SQLite 在线备份机制激活。

### 5. SQLite 兼容性与 Dense 降级

SQLite 继续保存 FTS5 索引、父子切块和向量 BLOB，NumPy 继续执行小型语料的精确余弦计算，不新增专用向量数据库。构建元数据新增 RAG Profile、模型制品、Tokenizer、维度、输入上限、前缀、切块配置和兼容性指纹；视觉文本分段使用独立表保存多段向量。

运行时先比较数据库指纹与当前 RAG Profile。旧 MiniLM 数据库、指纹缺失、维度错误或配置不一致时，Dense 通道标记为不可用，但 FTS5、BM25、RRF 前的词法召回、规则重排和引用输出继续工作。过长用户查询同样只降级本次 Dense，并在服务结果和 Agent Trace 中记录结构化原因，不把词法回退误报为 Hybrid。

### 6. 构建报告与迁移评测

构建期间使用进程级内存采样和单调时钟记录模型加载、批量编码、总构建耗时、吞吐、峰值常驻内存、数据库体积和向量原始体积；Token 对齐器汇总原始/final child 数、超限与再切分数、失败来源、零截断计数和 Token 分位数。报告只记录标识、计数、页码和错误类别，不记录完整敏感正文、用户原问题或向量值。

评测继续复用现有 Gold Set 与指标实现，固定测试集后分别运行 FTS-only、旧 Hybrid 基线和 E5 新 Hybrid。报告必须同时展示实际模型、维度、构建指纹、检索模式分布、P95 延迟和失败样例，并单独执行真实模型集成验收；普通测试通过可观察的替身运行时覆盖前缀、计数、拆分、降级和原子失败，不触发大模型下载。

### 7. RAG 与用户记忆隔离

原 `DEFAULT_EMBEDDING_MODEL` 将拆成 RAG 默认 Profile 与 Memory 默认模型两个独立配置入口。RAG 构建器和知识检索器只使用 E5 Profile；记忆管理器继续默认使用原 MiniLM 384 维配置，并按记忆记录中的模型和维度做兼容性判断。RAG 的模型升级不会隐式重建、删除或使用 1024 维向量查询既有用户记忆。

### 8. 主数据流

```text
知识文档
  -> 解析与结构单元提取
  -> 估算 Token 的初步 ChunkDraft
  -> E5 passage 格式化 + 真实 Token 校验
  -> 超限再切分
  -> 稳定 child ID + parent 重建
  -> 批量 1024 维向量校验
  -> SQLite 候选库（FTS5 + 向量 BLOB + 指纹）
  -> 原子激活

用户查询
  -> E5 query 格式化 + 真实 Token 校验
  -> FTS5/BM25 召回
  -> 兼容时执行 NumPy Dense 召回；不兼容或超限时显式降级
  -> RRF 融合 + 现有规则重排
  -> 带来源、页码、检索模式和限制信息的结果
```

## 核心数据结构与接口

以下签名用于固定模块边界；字段名以 Python 实现为准，报告和 SQLite 元数据使用对应的 JSON 表示。

### EmbeddingProfile

不可变的项目侧能力声明，不把手写值当作模型实际能力。

```python
@dataclass(frozen=True, slots=True)
class EmbeddingProfile:
    profile_id: str
    model_name: str
    expected_dimensions: int
    expected_max_tokens: int
    query_prefix: str
    passage_prefix: str
    pooling: str
    similarity: str
    backend: str = "fastembed"
```

生产 RAG Profile 固定为：

```python
RAG_E5_PROFILE = EmbeddingProfile(
    profile_id="rag-multilingual-e5-large-v1",
    model_name="intfloat/multilingual-e5-large",
    expected_dimensions=1024,
    expected_max_tokens=512,
    query_prefix="query: ",
    passage_prefix="passage: ",
    pooling="mean",
    similarity="cosine",
)
```

对话记忆保留独立的 `MEMORY_DEFAULT_EMBEDDING_MODEL` 和无 E5 前缀的 Memory 配置，不复用 `RAG_E5_PROFILE`。

### EmbeddingCapabilities

模型加载后从运行时取得的事实，用于与 Profile 核对并生成兼容性指纹。

```python
@dataclass(frozen=True, slots=True)
class EmbeddingCapabilities:
    model_name: str
    artifact_revision: str
    artifact_fingerprint: str
    dimensions: int
    tokenizer_name: str
    tokenizer_sha256: str
    tokenizer_max_tokens: int
    query_prefix: str
    passage_prefix: str
    pooling: str
    similarity: str
    fastembed_version: str
    onnxruntime_version: str
```

`artifact_revision` 优先记录 FastEmbed 缓存快照的修订标识；无法取得修订时记录模型目录中配置、Tokenizer 和 ONNX 文件清单的确定性制品指纹。`tokenizer_sha256` 来自实际 `tokenizer.json`，避免仅凭模型名称判断兼容。

### ChunkingConfig

集中保存会影响稳定 ID 和索引兼容性的切块参数。

```python
@dataclass(frozen=True, slots=True)
class ChunkingConfig:
    target_estimated_tokens: int = 420
    max_estimated_tokens: int = 600
    overlap_estimated_tokens: int = 55
    parent_estimated_tokens: int = 1500
    tokenizer_split_version: str = "e5-token-aware-v1"
```

前四项继续控制初步结构组织；`tokenizer_split_version` 标识真实 Token 再切分规则。完整配置进入构建指纹。

### PreparedEmbeddingInput

所有进入 ONNX 模型的文本都先形成该临时对象。`text` 已包含正确前缀和必要上下文，`token_count` 由禁用截断的实际 Tokenizer 计算。

```python
@dataclass(frozen=True, slots=True)
class PreparedEmbeddingInput:
    record_id: str
    input_kind: Literal["chunk", "reviewed_fact", "asset_segment", "query"]
    text: str
    token_count: int
    source_id: str = ""
    page_start: int | None = None
    page_end: int | None = None
```

该对象只在内存中存在；构建报告只汇总长度和标识，不持久化完整 `text`。

### ChunkDraft 与 ChunkAlignmentResult

`ChunkDraft` 是结构切块后的中间表示，尚未生成最终 child ID 和 parent ID，因此可安全再切分。

```python
@dataclass(frozen=True, slots=True)
class ChunkDraft:
    source_id: str
    source_ordinal: int
    split_path: tuple[int, ...]
    page_start: int | None
    page_end: int | None
    heading_path: str
    content_type: str
    language: str
    text: str
    repeated_header: str = ""

@dataclass(slots=True)
class ChunkAlignmentResult:
    drafts: list[ChunkDraft]
    original_count: int
    over_limit_count: int
    resplit_count: int
    token_counts: list[int]
```

`source_ordinal + split_path + 规范化文本` 共同参与稳定 ID 计算。表格再切分时 `repeated_header` 保存表题和表头；普通文本为空。

### AssetEmbeddingSegment

视觉资产文本允许一对多分段，避免原表“一资产一描述向量”的主键迫使输入截断。

```python
@dataclass(frozen=True, slots=True)
class AssetEmbeddingSegment:
    segment_id: str
    asset_id: str
    ordinal: int
    source_id: str
    page_number: int | None
    text: str
    token_count: int
```

`segment_id` 由资产 ID、段序、Profile、规范化文本确定。检索输出仍然是 `VisualSearchHit`，不会把同一资产的多个段暴露为重复结果。

### EmbeddingBatchResult

```python
@dataclass(slots=True)
class EmbeddingBatchResult:
    vectors: list[np.ndarray]
    input_count: int
    token_counts: list[int]
    truncation_count: int
    elapsed_seconds: float
```

构造时强制验证向量数、维度、类型和有限值。`truncation_count` 通过“无截断完整计数”和“推理 Tokenizer 实际计数”逐条比较得到；非零即抛出构建错误。

### DenseCompatibility 与 RetrievalDiagnostics

```python
@dataclass(frozen=True, slots=True)
class DenseCompatibility:
    available: bool
    reason: str
    expected_fingerprint: str
    database_fingerprint: str

@dataclass(frozen=True, slots=True)
class RetrievalDiagnostics:
    retrieval_mode: str
    dense_requested: bool
    dense_used: bool
    dense_limitation: str = ""
    embedding_model: str = ""
    embedding_dimensions: int = 0
    build_fingerprint: str = ""
```

`reason` 和 `dense_limitation` 使用稳定代码，例如 `legacy_embedding_profile`、`fingerprint_mismatch`、`query_token_limit_exceeded`、`model_unavailable`。服务层可返回可读说明，Trace 只保存稳定代码和非敏感计数。

### BuildEmbeddingMetrics

```python
@dataclass(slots=True)
class BuildEmbeddingMetrics:
    original_chunk_count: int = 0
    final_chunk_count: int = 0
    over_limit_input_count: int = 0
    resplit_chunk_count: int = 0
    failed_source_ids: list[str] = field(default_factory=list)
    final_truncation_count: int = 0
    token_min: int = 0
    token_mean: float = 0.0
    token_p50: float = 0.0
    token_p95: float = 0.0
    token_p99: float = 0.0
    token_max: int = 0
    model_load_seconds: float = 0.0
    embedding_seconds: float = 0.0
    total_build_seconds: float = 0.0
    encoded_inputs_per_second: float = 0.0
    vector_bytes: int = 0
    database_bytes: int = 0
    peak_rss_bytes: int = 0
```

### FastEmbedder 接口

```python
class FastEmbedder:
    def __init__(
        self,
        profile: EmbeddingProfile,
        cache_dir: str | Path,
        *,
        threads: int | None = None,
        local_files_only: bool = False,
    ) -> None: ...

    @property
    def capabilities(self) -> EmbeddingCapabilities: ...

    def prepare_passage(
        self,
        *,
        record_id: str,
        title: str,
        heading: str,
        body: str,
        input_kind: Literal["chunk", "reviewed_fact", "asset_segment"],
        source_id: str = "",
        page_start: int | None = None,
        page_end: int | None = None,
    ) -> PreparedEmbeddingInput: ...

    def prepare_query(self, query: str) -> PreparedEmbeddingInput: ...

    def count_complete_tokens(self, formatted_text: str) -> int: ...

    def passage_token_count(
        self,
        *,
        title: str,
        heading: str,
        body: str,
    ) -> int: ...

    def query_token_count(self, query: str) -> int: ...

    def embed_prepared(
        self,
        inputs: Sequence[PreparedEmbeddingInput],
        *,
        batch_size: int = 8,
    ) -> EmbeddingBatchResult: ...

    def embed_query(self, prepared: PreparedEmbeddingInput) -> np.ndarray: ...
```

`prepare_*` 超过 512 Token 时抛出包含长度、上限、来源标识和页码的 `EmbeddingInputTooLong`，但不包含完整正文。`embed_prepared()` 只接受已经准备和验证的对象，避免调用方绕过前缀和计数。

### TokenizerAlignedChunker 接口

```python
class TokenizerAlignedChunker:
    def __init__(
        self,
        embedder: FastEmbedder,
        config: ChunkingConfig,
    ) -> None: ...

    def align_document(
        self,
        source: SourceRecord,
        drafts: Sequence[ChunkDraft],
    ) -> ChunkAlignmentResult: ...

    def align_reviewed_fact(
        self,
        source: SourceRecord,
        fact_id: str,
        heading: str,
        text: str,
        page: int | None,
    ) -> ChunkAlignmentResult: ...

    def segment_asset_text(
        self,
        source: SourceRecord,
        asset: AssetRecord,
    ) -> list[AssetEmbeddingSegment]: ...
```

内部拆分顺序固定为：段落 -> 句子 -> 标点片段 -> Token 边界兜底。表格走独立的表题/表头/行组策略；任何兜底结果都必须通过完整 passage 再计数后才能返回。

### 指纹与兼容性接口

```python
def build_embedding_fingerprint(
    profile: EmbeddingProfile,
    capabilities: EmbeddingCapabilities,
    chunking: ChunkingConfig,
) -> str: ...

def check_dense_compatibility(
    metadata: Mapping[str, Any],
    expected_profile: EmbeddingProfile,
    expected_chunking: ChunkingConfig,
    runtime_capabilities: EmbeddingCapabilities | None = None,
) -> DenseCompatibility: ...
```

指纹使用字段排序后的规范 JSON 计算 SHA-256。兼容检查分两阶段：第一次不传 `runtime_capabilities`，只比较 Profile、模型、维度、上限、前缀和切块配置；通过后才延迟加载模型，再传入实际能力核对 Tokenizer 和完整制品指纹。因此旧库词法降级不会无意义地触发模型下载。

### 检索兼容接口

现有 `HybridRetriever.search()` 的 `(hits, mode)` 返回形式保留给已有内部调用方；新增带诊断入口供服务、Agent 和评测使用：

```python
@dataclass(slots=True)
class RetrievalResult:
    hits: list[SearchHit]
    diagnostics: RetrievalDiagnostics

class HybridRetriever:
    def search_with_diagnostics(...) -> RetrievalResult: ...
    def search(...) -> tuple[list[SearchHit], str]: ...
```

`HealthKnowledgeService.search()` 保留现有字段，并追加 `limitations: list[str]` 与 `embedding: dict[str, object]`。这是向后兼容的响应扩展；Agent 工具参数、引用格式和已有调用方式不变。

## 模块设计

### `rag/embeddings.py`

**职责：** 保存 RAG 与 Memory 的独立默认配置，封装 FastEmbed 模型加载、实际能力探测、E5 输入格式化、无截断 Token 计数、批量向量校验和兼容性指纹。

**对外接口：** `EmbeddingProfile`、`EmbeddingCapabilities`、`PreparedEmbeddingInput`、`EmbeddingBatchResult`、`FastEmbedder`、`build_embedding_fingerprint()`、`check_dense_compatibility()`。

**实现约束：**

- `RAG_E5_PROFILE` 固定使用 `intfloat/multilingual-e5-large`；`MEMORY_DEFAULT_EMBEDDING_MODEL` 保持 MiniLM。
- 从 FastEmbed 底层 `tokenizer` 克隆计数器并调用 `no_truncation()`；不得使用 FastEmbed 当前会受截断影响的总 Token 计数作为超限判定。
- 显式添加 E5 前缀后再计数和推理，不依赖 `query_embed()` / `passage_embed()` 添加前缀。
- 用一次短 passage 探针核对实际向量维度，并读取运行 Tokenizer 的截断上限；探针失败即能力校验失败。
- 模型对象由 `HybridRetriever` 或构建器单例持有，单次查询不得重复加载。

**依赖：** FastEmbed、Tokenizers、NumPy、ONNX Runtime 版本信息；不依赖 Builder、Store 或 Retriever。

### `rag/chunking.py`

**职责：** 保留语言感知、页码感知、标题感知的结构切块；把“结构草稿生成”和“最终 child/parent 生成”拆成两个阶段。

**对外接口：**

```python
def structure_document(
    source: SourceRecord,
    pages: Sequence[ParsedPage],
    config: ChunkingConfig,
) -> list[ChunkDraft]: ...

def finalize_document_chunks(
    source: SourceRecord,
    drafts: Sequence[ChunkDraft],
    config: ChunkingConfig,
) -> tuple[list[ParentRecord], list[ChunkRecord]]: ...
```

原 `chunk_document()` 保留为兼容包装：无 Tokenizer 对齐器时调用上述两步，供 FTS-only 构建和既有测试使用。最终 ordinal 在全部再切分结束后连续生成；稳定 ID 不使用运行时随机值或文件时间。

**依赖：** `rag.models`；不加载模型，不依赖 FastEmbed。

### `rag/embedding_alignment.py`（新增）

**职责：** 在结构草稿和模型输入之间执行真实 Token 对齐，处理普通文本、表格、审校事实卡和视觉资产文本。

**对外接口：** `TokenizerAlignedChunker` 及其 `align_document()`、`align_reviewed_fact()`、`segment_asset_text()`。

**拆分规则：**

- 普通文本优先在段落边界拆分，再按句号、问号、分号等句子边界拆分。
- 仍超限时，用真实 Token 计数二分查找当前可容纳的最长文本前缀，并优先回退到邻近空白或标点；每次迭代必须消费非空文本，防止死循环。
- 表格识别表题、表头和数据行，按可容纳的最大连续行组拆分；每组重复表题和表头。单行仍超限时只拆分该行的长单元格，并保留行标识。
- 视觉资产按“资产标识/标题/图注 -> 视觉描述 -> OCR -> 相邻文本”的稳定顺序组成语义单元，在段间切分；每段都重复必要资产标识和标题。
- 每个结果再次调用 `passage_token_count()`，只有 `<= 512` 才能返回。无法形成非空合规片段时抛出 `EmbeddingAlignmentError`。

**依赖：** `rag.embeddings`、`rag.chunking`、`rag.models`；不写数据库。

### `rag/builder.py`

**职责：** 继续作为知识库构建总编排器，新增模型预检、Token 对齐、向量校验、性能测量、候选失败报告和原子激活门控。

**构建阶段：**

1. 发现来源并初始化不含原文的构建上下文。
2. Dense 开启时检查模型缓存/下载空间并加载 `FastEmbedder(RAG_E5_PROFILE)`，完成实际能力探测。
3. 解析或复用页面缓存，生成 `ChunkDraft`，执行 Tokenizer 对齐，再最终化 child 与 parent。
4. 审校事实卡通过同一对齐器加入；视觉资产生成一个或多个文本段。
5. 为最终 child 和资产段创建 `PreparedEmbeddingInput`，分批生成并校验向量。
6. 所有内存态校验通过后创建 `.building` 数据库，写入结构、FTS、向量、能力元数据和兼容性指纹。
7. 关闭并重新只读核验候选库的数量、维度、元数据和 SQLite 完整性。
8. 成功后原子激活；失败时当前活动库不变，并输出脱敏失败报告。

FTS-only 构建不加载 E5，也不写 RAG 指纹，明确保存 `dense_enabled=false`。任何 Dense 失败不会在同一次构建中悄悄转成“成功的 FTS-only 新库”。

**依赖：** Catalog、Parser、Chunking、Embedding Alignment、Embedding Runtime、Store、Telemetry。

### `rag/telemetry.py`（新增）

**职责：** 提供 Token 分位数、单调计时和进程 RSS 峰值采样，生成 `BuildEmbeddingMetrics`。

RSS 采样覆盖模型加载和批量编码，包含 ONNX Runtime 的原生内存；采样线程在成功、异常和中断路径都必须停止。模块只返回数字，不记录输入文本或向量。

**依赖：** 标准库与 `psutil`。`psutil` 作为直接运行依赖声明，避免依赖偶然的传递安装。

### `rag/store.py`

**职责：** 扩展 SQLite schema 和写入校验，保存与每个向量对应的真实 Token 数以及一资产多段的文本向量。

**Schema 调整：**

```sql
CREATE TABLE embeddings (
    chunk_id TEXT PRIMARY KEY REFERENCES chunks(chunk_id),
    model TEXT NOT NULL,
    dimensions INTEGER NOT NULL,
    token_count INTEGER NOT NULL,
    vector BLOB NOT NULL
);

CREATE TABLE asset_embedding_segments (
    segment_id TEXT PRIMARY KEY,
    asset_id TEXT NOT NULL REFERENCES assets(asset_id) ON DELETE CASCADE,
    ordinal INTEGER NOT NULL,
    model TEXT NOT NULL,
    dimensions INTEGER NOT NULL,
    token_count INTEGER NOT NULL,
    vector BLOB NOT NULL,
    UNIQUE(asset_id, ordinal, model)
);
```

原 `asset_embeddings` 保留给图像向量和旧库读取。新 E5 文本描述写入 `asset_embedding_segments`。Writer 在事务内验证记录与向量数量、维度、Token 上限和有限值；schema 版本提升，旧库只读兼容由 Retriever 处理。

**新增接口：** `add_embedding_batch()`、`add_asset_embedding_segments()`、`validate_candidate()`。

**依赖：** SQLite、NumPy、数据模型；不加载模型。

### `rag/retriever.py`

**职责：** 在现有 FTS5、NumPy Dense、RRF 和规则重排前增加两阶段兼容检查和查询输入校验，并返回结构化诊断。

初始化时只读取元数据，先判断旧模型、缺失指纹、声明维度和切块配置。只有初检兼容且调用方请求 Dense 时才延迟加载 E5；加载后核对 Tokenizer/制品完整指纹。`_dense()` 只读取模型、维度和指纹均匹配的向量。

用户查询先通过 `prepare_query()`；超限、模型不可用或运行时指纹不一致时，Dense 返回空召回与限制代码，词法召回继续。RRF 公式、召回深度、精确词保护、证据等级奖励、来源多样性和引用构造保持现状。

视觉文本 Dense 从 `asset_embedding_segments` 读取全部片段，计算每段余弦分数后按 `asset_id` 取最大值；远程图像向量仍从 `asset_embeddings` 读取。旧库若只有原描述向量且 Profile 不兼容，不参与 E5 Dense。

**依赖：** Embedding Runtime、Models、SQLite、NumPy；不依赖 Service 或 Agent。

### `rag/models.py`、`rag/service.py` 与 `api.py`

`rag/models.py` 增加资产段、Dense 兼容状态、检索诊断和响应扩展字段。`KnowledgeSearchResponse` 与 `VisualSearchResponse` 增加具有默认值的 `limitations` 和 `embedding`，保持已有请求模型与字段含义不变。

`HealthKnowledgeService` 调用 `search_with_diagnostics()`，把稳定限制代码映射为简短可读说明；`status()` 增加 Dense 是否可用、Profile、维度、指纹和降级原因。API 路由和参数不变，由 Pydantic 接受新增响应字段。

### `tools.py` 与 `runtime.py`

`search_health_knowledge` 和 `search_visual_knowledge` 的参数、工具名称和引用结果不变，原样传递新增 `limitations` 与 `embedding`。Agent 仍可使用 FTS 证据回答，但 Trace 根据返回诊断记录 `retrieval_mode`、`dense_used`、限制代码、查询 Token 数和构建指纹摘要；不记录查询原文或向量。

Reasoner 与安全校验不因 Dense 降级而跳过。若词法与 Dense 都无证据，继续执行现有“不凭空回答”路径。

### `memory.py`

**职责：** 完成配置隔离并增加向量兼容保护。Memory Manager 使用 `MEMORY_DEFAULT_EMBEDDING_MODEL`，不读取 RAG Profile。对长期记忆做余弦计算前同时检查保存的模型名称、维度和查询向量 shape；不兼容记录只使用现有词法相似度，不删除、不重算。

### `rag/evaluation.py` 与脚本入口

评测报告增加 Profile、实际维度、指纹、Dense 降级计数、查询 Token 超限计数和模型加载/查询延迟。`scripts/evaluate_rag.py` 继续生成 FTS-only 与 Hybrid 对比；迁移报告显式接收旧 Hybrid 基线 JSON，避免运行新代码时把旧库降级结果误当旧 Hybrid。

`scripts/build_knowledge_base.py` 增加本地制品限制和报告参数，但默认仍执行 E5 Dense 构建。`scripts/query_knowledge_base.py` 输出新增诊断字段，不改变现有查询参数。

## 模块交互

### Dense 建库

```text
build_knowledge_base
  -> Embedding preflight
  -> FastEmbedder.load + capabilities probe
  -> discover_sources / parse_source
  -> structure_document
  -> TokenizerAlignedChunker.align_document
  -> finalize_document_chunks
  -> align_reviewed_fact / segment_asset_text
  -> FastEmbedder.prepare_passage
  -> FastEmbedder.embed_prepared
  -> KnowledgeStoreWriter 写入候选库
  -> validate_candidate + PRAGMA integrity_check
  -> _activate_database
  -> build_report.json
```

能力探测、切块、向量验证、候选库校验四道门均通过后才允许激活。模型加载或下载失败发生在候选库创建前；后续失败也只影响 `.building` 文件。

### 正常混合查询

```text
API / CLI / Agent Tool
  -> HealthKnowledgeService.search
  -> HybridRetriever.search_with_diagnostics
  -> FTS5/BM25 recall
  -> metadata compatibility precheck
  -> lazy FastEmbedder load + runtime fingerprint check
  -> prepare_query("query: ...")
  -> NumPy exact cosine recall
  -> existing RRF + rule rerank
  -> hits + RetrievalDiagnostics
  -> response / Agent observation / evaluation report
```

### 旧库或查询超限降级

```text
FTS5/BM25 recall
  -> 兼容初检失败：不加载模型
     或 query Token > 512：不执行 Dense
  -> 仅对词法结果执行现有规则重排
  -> retrieval_mode="fts5"
  -> limitations=[稳定原因代码]
  -> status 与 Agent Trace 标记 dense_used=false
```

服务不会把降级结果标记为 `hybrid_rrf`，也不会因 Dense 不可用返回 500。

### 视觉资产查询

```text
search_visual
  -> asset_fts 词法召回
  -> E5 query vector
  -> asset_embedding_segments 全段余弦
  -> 同 asset_id 取 max score
  -> 可选远程图像向量通道
  -> 资产级融合、过滤和 VisualSearchHit
```

### 对话记忆召回

```text
MemoryManager.search_memories
  -> Memory MiniLM query vector
  -> 逐条检查 memory model + dimensions
  -> 兼容记录做余弦；不兼容记录保留词法分数
  -> 既有时效性、重要性和实体关系综合排序
```

该链路不导入 `RAG_E5_PROFILE`，也不读取 RAG 数据库指纹。

### 依赖方向

```text
models / profiles
      ↓
embeddings    chunking
      ↘       ↙
 embedding_alignment      telemetry
             ↓             ↓
          builder -> store

embeddings + models + SQLite
             ↓
          retriever
             ↓
           service
             ↓
      API / tools / runtime / evaluation
```

底层模块不反向导入 Builder、Service 或 Agent，避免模型加载、数据库写入和在线检索之间形成循环依赖。

## 文件组织

```text
healthdesk_agent/
├── rag/
│   ├── embeddings.py
│   │   └── Profile、FastEmbed 运行时、真实 Token 计数、向量校验、指纹
│   ├── chunking.py
│   │   └── ChunkDraft、结构切块、最终 child/parent 生成
│   ├── embedding_alignment.py              # 新增
│   │   └── 文本/表格/事实卡/视觉描述的 Tokenizer 感知再切分
│   ├── telemetry.py                        # 新增
│   │   └── Token 分位数、计时、吞吐与进程峰值内存
│   ├── models.py
│   │   └── 资产段、Dense 兼容状态、检索诊断及响应字段
│   ├── builder.py
│   │   └── 预检、对齐、批量编码、候选核验、报告和原子激活
│   ├── store.py
│   │   └── schema 3.3、Token 数及资产多段向量持久化
│   ├── retriever.py
│   │   └── 两阶段兼容检查、查询限长、资产段聚合和显式降级
│   ├── service.py
│   │   └── 状态与检索诊断的服务响应
│   └── evaluation.py
│       └── 模型/指纹/降级/性能维度的评测报告
├── memory.py
│   └── Memory 默认模型隔离及模型/维度保护
├── tools.py
│   └── 原样传递知识检索诊断
├── runtime.py
│   └── 将非敏感 Dense 诊断持久化到 Agent Trace
└── tests/
    ├── test_rag_embedding_alignment.py     # 新增：替身 Tokenizer/模型专项测试
    ├── test_rag_embedding_integration.py   # 新增：显式真实 E5 集成测试
    ├── test_rag.py                         # 修改：构建、旧库降级、原子失败
    ├── test_visual_rag.py                  # 修改：资产多段向量和资产级聚合
    ├── test_rag_evaluation.py              # 修改：评测诊断和指标报告
    └── test_memory_and_loop.py              # 修改：RAG/Memory 隔离和 Trace

scripts/
├── build_knowledge_base.py                 # 修改：离线制品与报告选项
├── query_knowledge_base.py                 # 修改：显示限制和指纹摘要
└── evaluate_rag.py                         # 修改：旧基线/新 Hybrid 对比输入

docs/specs/rag-embedding-context-alignment/
├── spec.md
├── plan.md
├── task.md                                 # 下一阶段生成
└── checklist.md                            # 后续生成

pyproject.toml                              # 增加 psutil 直接依赖、测试 marker
uv.lock                                     # 依赖锁定同步
```

真实模型、知识库和报告仍写入现有 `data/rag/` 运行目录，不提交模型文件、数据库、向量或包含本机绝对路径的实测报告。

## 技术决策

| 决策点 | 选择 | 理由 |
|---|---|---|
| RAG 文本模型 | FastEmbed 原生 `intfloat/multilingual-e5-large` | 满足已批准的 A 方案；支持中英文、1024 维和 512 Token，本地 ONNX CPU 可直接接入现有运行方式。 |
| E5 前缀 | HealthDesk 显式添加 `query: ` / `passage: ` | FastEmbed 0.8.0 两个便捷方法不自动添加前缀；显式格式化可测试、可审计，并保证所有入口一致。 |
| Token 计数 | 克隆实际 Tokenizer 并禁用截断 | FastEmbed 的运行 Tokenizer 已启用截断，直接计数可能掩盖超限；克隆后完整编码能在推理前发现问题。 |
| 上限定义 | 前缀、标题、章节、正文和特殊 Token 合计不超过 512 | 与模型真实输入一致，消除“正文合规但拼接后超限”的漏洞。 |
| 切块流程 | 结构草稿 -> Tokenizer 对齐 -> 最终 ID/parent | 在不破坏页码、标题和表格结构的前提下允许确定性再切分，且最终标识反映真实索引单元。 |
| Token 再切分重叠 | 不额外新增重叠，保留现有约 55 估算 Token 的结构重叠 | 避免二次重叠扩大索引和制造重复证据；表格表头和视觉资产标识按结构要求重复。 |
| parent 处理 | 约 1500 估算 Token 完整持久化，不生成向量 | parent 是回答上下文容器，不受 E5 上限约束；本次不引入 parent/sibling 扩展。 |
| 视觉文本 | 一资产多段向量，检索时按资产取最高段分 | 覆盖完整 OCR、描述和必要相邻文本，不静默截断，也不向调用方返回重复资产。 |
| 向量存储 | SQLite `float32` BLOB + NumPy 精确余弦 | 当前语料规模下保持部署简单和结果可复现；由 P95 实测决定未来是否需要向量索引。 |
| 向量归一化 | 存储原始 `float32`，检索时按向量范数计算 cosine | 与现有实现一致，不依赖模型是否预归一化；NaN、Infinity 和零范数在写入/查询时校验。 |
| Dense 兼容性 | 规范 JSON SHA-256 指纹 + 两阶段校验 | 先用元数据识别旧库，避免下载模型；真正使用 Dense 前再核对实际 Tokenizer 和模型制品。 |
| 制品身份 | 优先缓存快照 revision；无 revision 时流式 SHA-256 模型制品 | 同时兼顾构建速度和可复现性，不能仅以可变模型名称表示实际制品。 |
| 模型下载预检 | 缓存缺失时要求至少 `max(5 GiB, 2 × 声明模型体积)` 可用空间 | 给模型下载、临时文件和快照链接留出保守空间，在写候选数据库前给出明确错误。 |
| Dense 构建批量 | 默认 8，可配置且报告实际值 | E5-large 比 MiniLM 显著更大，先控制 CPU 峰值内存；若实测超过 8 GiB 继续下调，不能省略样本规避。 |
| 查询模型生命周期 | Retriever 内延迟加载并复用单例 | 旧库/FTS-only 不加载 2.24 GB 模型，正常查询也不重复支付模型加载成本。 |
| 旧库处理 | 不原地迁移或补写向量，完整重建；重建前 FTS5 降级 | 384/1024 维和前缀策略不兼容，原地混合风险高；现有词法索引可维持服务可用。 |
| schema 演进 | 新构建使用 schema 3.3，Retriever 对旧 schema 做只读能力探测 | 新增 Token 审计和资产段表，同时不要求启动时修改用户已有数据库。 |
| 原子激活 | 沿用 `os.replace`，Windows 占用时使用 SQLite online backup | 已在项目中验证，失败不会破坏活动库；新增候选完整性门控即可。 |
| 峰值内存测量 | `psutil.Process().memory_info().rss` 周期采样 | 能覆盖 Python、NumPy 与 ONNX 原生分配；`tracemalloc` 不能完整测量 ONNX 内存。 |
| 测试分层 | 默认替身单元/集成测试 + 环境变量启用真实 E5 测试 | 普通 CI 不下载 2.24 GB 模型；真实模型验收仍是发布迁移的硬条件。 |
| API 兼容 | 请求和已有响应字段不变，追加有默认值的诊断字段 | Agent Tool 参数和前端调用不需要迁移，同时能显式说明 Dense 降级。 |
| Memory 隔离 | 保持 MiniLM 默认，并在余弦前校验模型名和 shape | 防止 RAG 默认模型改名后把 1024 维查询与 384 维记忆相乘，也不隐式重建用户数据。 |

## Spec 覆盖

| Spec | 设计归属 | 主要验证入口 |
|---|---|---|
| F1 模型能力契约 | `EmbeddingProfile`、`EmbeddingCapabilities`、运行探针 | 能力声明不一致测试、真实模型集成测试 |
| F2 真实 Token 计算 | 无截断 Tokenizer 克隆、`PreparedEmbeddingInput` | 中文/英文/混合/特殊 Token 长度测试 |
| F3 child 再切分 | `embedding_alignment.py` 文本、表格、资产策略 | 长文本、长表格、长视觉描述确定性测试 |
| F4 父子追溯 | `ChunkDraft` 最终化与 parent 重建 | 重复构建 ID、页码、parent 关联测试 |
| F5 查询/文档编码分离 | `prepare_query()`、`prepare_passage()` | 可观察替身捕获前缀、长查询降级测试 |
| F6 零静默截断 | `EmbeddingBatchResult` 与候选库校验门 | 数量、维度、有限值、截断故障注入测试 |
| F7 兼容性与重建 | SHA-256 指纹、两阶段检查、FTS 降级 | 旧 MiniLM 库和篡改元数据测试 |
| F8 构建报告 | `telemetry.py`、`BuildEmbeddingMetrics` | 报告字段、分位数、脱敏与失败报告测试 |
| F9 检索/评测一致性 | Service/CLI/Tool/Evaluation 共用 Retriever | 多入口 Profile 与检索模式一致性测试 |
| F10 Memory 隔离 | 独立默认模型与 shape 检查 | 384/1024 不兼容记忆回退测试 |

## 设计自检

- **Spec 覆盖：** F1-F10 均有明确模块、接口和测试入口；AC1-AC18 可在后续 checklist 中映射为可执行检查。
- **接口完整性：** Profile 声明、实际能力、输入准备、切块对齐、向量批次、兼容状态、诊断和指标均有独立数据契约。
- **依赖清晰度：** Embeddings 和 Chunking 不依赖 Builder/Store/Retriever；在线服务不依赖 Builder；Memory 不依赖 RAG Profile。
- **兼容性：** 现有查询参数、Agent Tool 名称、引用格式、FTS5/BM25、RRF 与规则重排保持不变；新增响应字段带默认值。
- **失败安全：** 模型预检、输入对齐、向量校验和候选库完整性任一失败都不能激活新库；旧库仍可 FTS5 查询。
- **隐私：** 报告和 Trace 只保存标识、计数、页码、模型信息、指纹摘要和限制代码，不保存完整正文、用户问题或向量。
- **待实测而非待设计项：** E5-large 的真实下载体积、构建时间、峰值 RSS、查询 P95 和 Gold Set 指标必须在实现后按 checklist 测量；这些结果不以估算值替代。
