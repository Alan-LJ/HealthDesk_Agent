# HealthDesk 用户画像知识图谱 Plan

## 架构概览

采用“事件账本 + 画像版本 + 图谱投影 + 图谱增强召回”的本地架构。现有 `conversation_messages`、`memory_mentions`、`profile_items`、`memory_relations` 和删除墓碑继续承担事实来源、证据、版本和隐私控制；新增 `kg_*` 表只保存可重建的属性图投影、布局偏好和编辑审计。

```text
用户消息 / 图谱界面编辑
          │
          ▼
MemoryProfileService
提取、证据校验、规范化、冲突/删除、真实写入收据
          │
          ▼ 单事务事实层
memory_mentions + profile_items + memory_relations + profile_change_events
          │
          ▼ 幂等投影
ProfileGraphProjector
          │
          ├──> kg_nodes
          ├──> kg_edges
          ├──> kg_evidence
          └──> kg_projection_state
                    │
          ┌─────────┴──────────┐
          ▼                    ▼
ProfileGraphQueryService   ProfileGraphWindow
有限跳查询、路径评分       关系图、时间线、证据、编辑
          │
          ▼
Agent 图谱召回 ──必要时──> 通用 RAG
```

图谱投影不是事实源。删除 `kg_*` 投影后，通过当前有效画像、历史版本、关系和证据可以确定性重建。投影失败只降低图谱功能，不回滚已经成功写入的用户记忆。

## 图模型

### 节点类型

| 节点类型 | 来源 | 示例 |
|---|---|---|
| `user` | 用户边界 | `我` |
| `activity` | 偏好、习惯、关系目标 | 羽毛球、晨跑 |
| `food` | 偏好或厌恶 | 果冻 |
| `health_condition` | 健康约束 | 脂肪肝 |
| `injury_event` | 健康历史 | 右脚踝骨折 |
| `goal` | 目标计划 | 控制饮食、加强运动 |
| `device` | 设备画像 | Polar Verity Sense |
| `identity` | 身份称呼 | 名字、称呼、工作 |
| `topic` | 推测关注主题 | 甲醛 |
| `fact` | 无法归入上述类型的稳定事实 | 唱歌好听 |

来源消息不作为默认关系图节点。证据通过 `kg_evidence` 关联，只有在证据视图和时间线中展示。

### 关系类型

| 关系类型 | 起点 | 终点 | 说明 |
|---|---|---|---|
| `prefers` | user | activity/food/fact | 明确偏好 |
| `avoids` | user | activity/food/fact | 明确厌恶或避免 |
| `has_habit` | user | activity | 当前或持续习惯 |
| `has_condition` | user | health_condition | 用户明确健康状况 |
| `experienced` | user | injury_event | 用户受伤或健康经历 |
| `caused_by_activity` | injury_event | activity | 用户明确自述受伤原因 |
| `has_goal` | user | goal | 计划或需要 |
| `uses` | user | device | 使用设备 |
| `identified_as` | user | identity | 身份事实或称呼 |
| `interested_in` | user | topic | 低置信度推测关注 |
| `related_to` | 任意允许节点 | 任意允许节点 | 经校验的一般关系 |
| `supersedes` | 历史边 | 新边 | 由版本字段表达，不作为默认画布节点 |
| `contradicts` | 边 | 边 | 由冲突字段表达，详情和时间线可见 |

关系允许集合和类别映射集中在 `graph_rules.py`，初始本体版本为 `profile-kg-v1`。`caused_by_activity` 只接受同一证据内的明确因果表达或用户在界面中的明确确认。

## 核心数据结构

### GraphNode

```python
class GraphNode(StrictModel):
    node_id: str
    user_id: str
    node_type: GraphNodeType
    canonical_entity: str
    label: str
    properties: dict[str, JsonValue]
    sensitivity: MemorySensitivity
    status: ProfileStatus
    inference_level: ProfileInferenceLevel
    confidence: float
    first_seen_at: datetime
    last_seen_at: datetime
    updated_at: datetime
```

`node_id` 根据用户、节点类型和规范实体确定性生成。显示标签可随规范化规则更新，内部 ID 不暴露为可编辑字段。

### GraphEdge

```python
class GraphEdge(StrictModel):
    edge_id: str
    user_id: str
    source_node_id: str
    target_node_id: str
    relation_type: GraphRelationType
    source_profile_item_id: str | None
    source_relation_id: str | None
    properties: dict[str, JsonValue]
    status: ProfileStatus
    inference_level: ProfileInferenceLevel
    confidence: float
    first_seen_at: datetime
    last_seen_at: datetime
    updated_at: datetime
    superseded_by_edge_id: str | None
```

画像事实映射为从用户节点指向实体节点的边；事实间关系映射为实体之间的边。画像更正创建新边并让旧边进入 `superseded`，弱冲突保留为 `contested`。

### GraphEvidence

```python
class GraphEvidence(StrictModel):
    evidence_id: str
    user_id: str
    subject_kind: Literal["node", "edge"]
    subject_id: str
    mention_id: str | None
    source_kind: Literal["conversation", "user_edit", "backfill"]
    source_thread_id: str | None
    source_message_id: str | None
    evidence_text: str
    extractor: str
    ruleset_version: str
    confidence: float
    observed_at: datetime
```

对话证据保留真实消息 ID；界面更正使用独立编辑事件 ID，不伪造会话消息。彻底删除时移除证据原文。

### GraphSnapshot / GraphPath

```python
class GraphSnapshot(StrictModel):
    user_id: str
    projection_version: str
    nodes: list[GraphNode]
    edges: list[GraphEdge]
    truncated: bool

class GraphPath(StrictModel):
    node_ids: list[str]
    edge_ids: list[str]
    score: float
    evidence_ids: list[str]

class ProfileGraphQueryResult(StrictModel):
    seeds: list[str]
    snapshot: GraphSnapshot
    paths: list[GraphPath]
    summary: str
```

### ProfileGraphEditRequest / Receipt

```python
class ProfileGraphEditRequest(StrictModel):
    user_id: str
    target_kind: Literal["node", "edge"]
    target_id: str
    action: Literal["confirm", "correct", "invalidate", "delete"]
    value: JsonValue | None
    relation_type: GraphRelationType | None
    target_node_id: str | None
    reason: str | None

class ProfileGraphEditReceipt(StrictModel):
    status: Literal["stored", "skipped", "failed"]
    action: str
    old_subject_id: str | None
    new_subject_id: str | None
    affected_node_ids: list[str]
    affected_edge_ids: list[str]
    message: str
```

界面提交的是用户意图，不直接提交任意 SQL 字段。服务根据目标类型生成受约束的画像更正或删除操作。

## 持久化设计

### kg_nodes

字段包括 `node_id`、`user_id`、`node_type`、`canonical_entity`、`label`、`properties_json`、`sensitivity`、`status`、`inference_level`、`confidence` 和时间字段。

约束：

- 主键为 `node_id`。
- 当前节点按 `user_id + node_type + canonical_entity` 唯一。
- 按用户、状态、类型和最近更新时间建立索引。

### kg_edges

字段包括 `edge_id`、用户、起止节点、关系类型、来源画像/关系 ID、属性、状态、推断等级、置信度、时间和替代边 ID。

约束：

- 起点和终点引用 `kg_nodes`。
- 当前边按用户、来源、目标、关系类型和来源事实版本幂等唯一。
- 按用户和起点、用户和终点、用户和关系类型建立索引。
- 任意查询必须同时约束 `user_id`，防止仅凭节点 ID 跨用户访问。

### kg_evidence

将图谱节点或边关联到 `memory_mentions`、会话消息、历史回填候选或界面编辑事件。证据 ID 由用户、主体、来源和原文摘要确定性生成。

### profile_change_events

保存界面编辑和明确对话澄清产生的用户操作：目标、动作、变更前后有界 JSON、来源类型、来源消息、创建时间和执行状态。它是用户编辑的审计来源，不直接替代 `memory_mentions`。

### kg_projection_state

每个用户保存投影版本、来源规则版本、最后重建时间、节点/边/证据数量和一致性摘要。重建完成后原子替换状态；失败保留上一版可用投影。

### kg_layout_preferences

保存用户手动调整的节点坐标和固定状态。布局偏好独立于事实投影，重建后同一确定性节点 ID 可恢复位置；删除节点时同步清理。

## 投影规则

### 画像到图谱

`ProfileGraphProjector` 接收受影响的用户和规范键：

1. 确保用户中心节点存在。
2. 将画像类别映射为节点类型和用户关系类型。
3. 根据规范实体确定性 upsert 目标节点。
4. 使用画像版本 ID 生成对应边，复制状态、置信度、时间和敏感等级。
5. 将画像提及映射为节点和边证据。
6. 将 `memory_relations` 映射为实体间关系边。
7. 对已替代、冲突和删除状态同步更新图谱，不静默覆盖。
8. 更新投影状态和一致性摘要。

在线写入只重投影受影响规范键及其一跳关系。完整重建按用户分页读取画像和证据，在临时投影中构建后再替换，避免展示半成品。

### 历史候选预览

回填候选可转换为 `candidate` 状态的临时图谱快照，使用虚线或待确认标记显示。点击确认时调用现有回填提交服务；只有提交成功的候选进入正式 `kg_*` 投影。取消预览不影响正式节点和边。

## 查询设计

### ProfileGraphQueryService

```python
class ProfileGraphQueryService:
    def snapshot(
        self,
        user_id: str,
        *,
        include_inactive: bool = False,
        node_types: set[str] | None = None,
        limit: int = 500,
    ) -> GraphSnapshot: ...

    def neighborhood(
        self,
        user_id: str,
        seed_node_ids: list[str],
        *,
        depth: int = 2,
        limit: int = 100,
    ) -> ProfileGraphQueryResult: ...

    def search(
        self,
        user_id: str,
        query: str,
        *,
        depth: int = 2,
        limit: int = 30,
    ) -> ProfileGraphQueryResult: ...

    def timeline(
        self,
        user_id: str,
        *,
        subject_id: str | None = None,
        limit: int = 200,
    ) -> list[GraphTimelineEvent]: ...
```

种子节点通过规范实体、别名和标签匹配获得。SQLite 递归 CTE 在同一用户边界内执行有向双向遍历，`depth` 限制为 1 至 3，结果限制为 1 至 200。路径评分综合：

- 查询种子相关度 `0.35`
- 边置信度 `0.25`
- 明确/推测等级 `0.15`
- 当前状态 `0.15`
- 时间新近度 `0.10`

`deleted` 不参与查询；`superseded` 仅在历史查询中出现；`contested` 可召回但必须带冲突提示；敏感健康节点只有在问题相关或用户查看完整画像时进入结果。

### NetworkX 的边界

NetworkX 作为本地分析和布局依赖，不作为持久化数据库：

- 从受限 SQLite 快照构建内存有向多重图。
- 为可视化计算稳定的弹簧布局。
- 支持开发期连通性、路径和图谱一致性测试。
- 不负责事务、用户隔离、删除、版本或事实写入。

默认查询仍由 SQLite 完成，避免每次 Agent 调用加载完整图谱。

## 编辑设计

### ProfileGraphEditService

```python
class ProfileGraphEditService:
    def apply(
        self,
        request: ProfileGraphEditRequest,
    ) -> ProfileGraphEditReceipt: ...
```

流程：

1. 在用户边界内加载目标节点或关系及其来源画像。
2. 校验动作、可编辑字段、敏感类型和目标本体。
3. 保存 `profile_change_events` 预留记录。
4. `confirm` 将推测项升级为用户确认版本。
5. `correct` 通过 `MemoryProfileService` 创建更正信号和新画像版本。
6. `invalidate` 创建失效版本，不物理删除审计历史。
7. `delete` 调用现有删除与墓碑路径，清除事实原文、图谱和布局。
8. 事实事务成功后执行增量投影，并返回实际 ID 和变更摘要。
9. 任一步失败时返回失败收据，不在 UI 或对话中声称成功。

对话澄清复用同一服务。明确语句先定位规范实体；命中多个当前节点时返回 `needs_clarification`，Agent 列出简短候选，不猜测目标。

## Agent 与 RAG 集成

### 图谱查询工具

新增只读工具 `query_profile_graph`，参数为查询文本、可选种子、深度和数量上限。工具只返回受限节点、边、路径和证据摘要，不返回完整图谱或无关敏感画像。

### 路由规则

| 问题类型 | 图谱 | 传感器 | 通用 RAG |
|---|---:|---:|---:|
| 个人偏好、经历、关系、原因 | 是 | 否 | 通常否 |
| 当前心率、环境、坐姿 | 否 | 是 | 否 |
| 普通健康知识 | 否 | 否 | 是 |
| 个性化健康建议 | 是 | 按需 | 是 |
| 图谱查看、证据、更正、删除 | 是 | 否 | 否 |

`recall_memory` 节点并行获得传统记忆结果和图谱相关路径，再由上下文预算去重。图谱事实标记为 `personal_profile`，RAG 证据标记为 `knowledge_source`。最终回答不得把 RAG 内容写成用户事实，也不得把用户画像说成医学依据。

## API 设计

增加以下本地接口：

- `GET /api/v1/profile-graph`：读取当前图谱快照，支持状态、类型和数量过滤。
- `GET /api/v1/profile-graph/search`：按文本查询有限跳路径。
- `GET /api/v1/profile-graph/timeline`：读取用户或单个主体的版本时间线。
- `GET /api/v1/profile-graph/nodes/{node_id}/evidence`：查看节点证据。
- `GET /api/v1/profile-graph/edges/{edge_id}/evidence`：查看关系证据。
- `POST /api/v1/profile-graph/edits`：执行确认、更正、失效或删除并返回写入收据。
- `POST /api/v1/profile-graph/rebuild`：按用户重建投影，返回前后计数和一致性结果。
- `PUT /api/v1/profile-graph/layout`：保存有限数量的节点坐标和固定状态。

所有接口要求 `user_id`，路径 ID 也必须二次校验所属用户。快照默认最多 500 个节点和 1000 条边；搜索默认深度 2、最多 30 个节点；重建和编辑使用 `asyncio.to_thread` 避免阻塞事件循环。

## 桌宠可视化设计

### 入口和窗口

在现有“健康快照 / 传感器 / 坐姿”导航中增加“画像”。点击后打开单例 `ProfileGraphWindow`，默认尺寸 `960 x 680`，最小尺寸 `760 x 520`。重复点击聚焦现有窗口，不创建多个编辑会话。

### 窗口布局

```text
┌ 搜索 ─ 类型筛选 ─ 当前项开关 ─ 适应窗口/重置布局/刷新 ┐
├ 关系图 | 时间线 | 证据                                    ┤
│                                                          │
│  QGraphicsView 图谱画布                │ 详情/编辑侧栏    │
│  用户中心、节点、关系标签              │ 字段、证据、操作 │
│                                                          │
└ 状态：节点数、关系数、投影版本、候选数量                 ┘
```

使用 PySide6 `QGraphicsScene/QGraphicsView` 绘制，NetworkX 只计算初始布局。节点固定尺寸并按类型使用形状、图标、描边和颜色组合，不能只靠颜色区分。关系文字沿边显示；明确关系使用实线，推测使用虚线，冲突使用双描边或警示图标，已替代内容默认隐藏。

### 交互

- 单击节点或边：选中并在右侧显示详情和证据摘要。
- 双击节点：聚焦一跳邻域。
- 拖动节点：更新画布并延迟保存布局。
- 滚轮和工具栏：缩放、适应窗口、重置布局。
- 搜索：定位并高亮匹配节点及相关路径。
- 类型筛选和当前项开关：控制显示，不修改事实。
- 编辑：使用类型化表单；内部 ID、来源消息和审计时间只读。
- 删除：显示影响范围和明确确认；成功后刷新图谱。
- Agent 路径：聊天回答带图谱路径 ID 时，窗口高亮实际使用节点和边。

UI 网络请求继续使用桌宠现有本地 Agent API 客户端。请求期间显示稳定加载状态，禁用重复提交；错误时保留当前画布并显示简短可恢复提示。

## 模块设计

### graph_rules.py

**职责：** 图谱本体、类别到节点/关系映射、可编辑字段、视觉元数据、查询权重和版本。

**依赖：** 无业务仓储依赖，允许被投影、查询、API 和 UI 共享。

### profile_graph.py

**职责：** 图谱投影、重建、查询、路径评分、编辑编排和 NetworkX 快照转换。

**主要类型：** `ProfileGraphProjector`、`ProfileGraphQueryService`、`ProfileGraphEditService`。

**依赖：** `AgentRepository`、`MemoryProfileService`、`graph_rules.py`。

### repository.py

**职责：** 新表初始化、节点/边/证据幂等写入、有限跳递归查询、编辑事件、布局和投影状态事务。

仓储层不做自然语言判断，不调用模型，不决定本体类型。

### memory_profile.py

**职责变化：** 在线事实、更正、删除成功后通知图谱投影；扩展用户编辑来源和关系版本；对话澄清仍执行原文证据和敏感事实校验。

### memory.py / runtime.py / tools.py

**职责变化：** 将图谱路径合并到个人上下文召回；注册受限图谱查询工具；根据任务类型决定图谱、传感器和 RAG 的组合，不无条件加载完整图谱。

### api.py

**职责变化：** 提供图谱读取、证据、编辑、布局和重建接口，执行用户隔离、参数上限和线程卸载。

### profile_graph_ui.py / desktop_pet.py

**职责：** 原生图谱窗口、布局、选择、筛选、时间线、证据和编辑表单；桌宠只负责入口、窗口生命周期和聊天路径高亮事件。

## 文件组织

```text
healthdesk_agent/
├── graph_rules.py                     # 新建：本体、映射、视觉与查询规则
├── profile_graph.py                   # 新建：投影、查询、编辑服务
├── profile_graph_ui.py                # 新建：PySide6 图谱窗口
├── schemas.py                         # 修改：图谱、路径、编辑、时间线模型
├── repository.py                      # 修改：kg_* 表和事务查询
├── memory_profile.py                  # 修改：更正来源和投影通知
├── memory.py                          # 修改：图谱增强召回
├── tools.py                           # 修改：query_profile_graph 工具
├── runtime.py                         # 修改：图谱/RAG/传感器路由和路径 Trace
├── api.py                             # 修改：图谱 API
├── desktop_pet.py                     # 修改：画像入口和窗口联动
└── tests/
    ├── test_profile_graph.py           # 新建：投影、查询、编辑、重建
    ├── test_profile_graph_ui.py        # 新建：窗口与交互
    ├── test_memory_profile.py          # 修改：对话澄清和关系版本
    ├── test_runtime.py                 # 修改：图谱召回与组合路由
    └── test_events_api.py              # 修改：API、隔离和限制

docs/specs/user-profile-knowledge-graph/
├── spec.md
├── plan.md
├── task.md
└── checklist.md

pyproject.toml                          # 修改：NetworkX 本地分析/布局依赖
```

## 迁移与兼容

- 新表全部使用可重复执行的创建语句，不修改现有消息和传感器表。
- 对已有 `memory_relations` 的关系类型保持兼容，通过投影映射为新图谱类型。
- 旧 `memory_items` 继续用于兼容检索；图谱不可用时 `search_memories` 行为不变。
- 首次启动只创建空投影，不自动提交历史回填候选。
- 用户主动打开画像或调用重建时，从已提交画像构建正式图；未提交历史候选可作为独立预览层显示。
- 所有新响应字段通过新端点或可选字段提供，不破坏旧桌宠和 API 客户端。

## 性能与可靠性

- Agent 搜索默认深度 2、最多 30 个节点和 60 条边，硬上限深度 3、节点 200、边 400。
- 可视化默认加载最多 500 个当前节点和 1000 条边，超过时要求搜索或筛选，不绘制完整大图。
- 合成一万节点、五万边条件下，受限两跳查询目标 `p95 <= 500 ms`；三跳硬上限目标 `<= 1500 ms`。
- 日常小图首次打开目标 `<= 2 s`，筛选和选择目标 `<= 100 ms`，编辑写入目标不超过现有记忆写入截止时间。
- SQLite 写入继续使用现有锁和事务；图谱查询只读，递归语句包含深度和数量终止条件。
- 投影重建使用用户级互斥和临时构建标记；中途失败不删除上一版有效图谱。
- NetworkX 只加载已受限快照，不在聊天主线程运行大型布局。

## 测试策略

### 单元测试

- 本体映射、稳定 ID、关系白名单和因果关系安全。
- 画像到节点/边/证据投影及幂等性。
- 更正、冲突、替代、删除墓碑和完整重建。
- SQLite 一至三跳查询、环路终止、用户隔离和路径评分。
- 界面编辑请求校验、失败收据和重复提交。

### 集成测试

- 对话事实写入后图谱增量更新。
- 对话澄清与界面编辑产生等价版本结果。
- 图谱查询、传统记忆和 RAG 在 Agent 中按规则组合。
- 图谱投影故障时聊天回退，恢复后可重建。
- API 证据、编辑、删除、布局和重建均按用户隔离。

### UI 测试

- 使用 Qt offscreen 创建窗口，验证导航、稳定尺寸、筛选、搜索、选中和编辑状态。
- 使用真实小图生成桌面截图并检查节点、边标签、工具栏和侧栏不重叠。
- 测试长中文标签、最小窗口、缩放、空图、加载、错误和候选预览状态。

### 端到端测试

1. 提交羽毛球偏好、脂肪肝和右脚踝骨折原因，打开画像看到对应路径和证据。
2. 在图谱中把晨跑频率更正为每周三次，刷新和重启后新版本保持，旧版本在时间线可查。
3. 在聊天中执行同样更正，图谱和写入收据一致。
4. 询问“我适合打羽毛球吗”，Agent 同时使用个人图谱路径和通用 RAG；当前心率问题仍只读传感器。
5. 彻底删除果冻偏好后，图谱、证据和传统记忆均不可召回，历史预览不自动恢复。

## 技术决策

| 决策点 | 选择 | 理由 |
|---|---|---|
| 事实源 | 现有 SQLite 事件账本与画像版本 | 已具备事务、审计、删除和用户隔离 |
| 图谱存储 | SQLite 属性图投影 | 单用户规模小、离线、无需额外服务、可递归查询 |
| 图分析与布局 | NetworkX，仅加载受限快照 | 成熟、适合小图布局和测试，不承担持久化 |
| 可视化 | PySide6 QGraphicsScene/QGraphicsView | 与桌宠技术栈一致，无浏览器运行时和前端构建链 |
| 图查询 | SQLite 递归 CTE + 深度/数量硬上限 | 日常图谱为浅层个人关系，不需要独立 Cypher 服务 |
| 图谱一致性 | 可重建投影 | 图谱损坏不影响事实源，可迁移和审计 |
| 编辑语义 | 版本化更正，彻底删除单独处理 | 同时满足可解释历史与用户隐私控制 |
| 模型权限 | 只生成候选，不写库 | 防止幻觉节点、错误因果和越权操作 |
| Neo4j | 第一阶段不采用 | 独立服务、JRE 和运维成本与当前规模不匹配 |
| Kùzu | 不采用 | 官方项目已归档，不作为新核心依赖 |
| GraphRAG | 图谱增强记忆，不替代现有 RAG | 区分个人事实与通用知识来源，降低错误写入风险 |

## Spec 覆盖

| Spec | 设计归属 |
|---|---|
| F1-F2 | 投影规则、历史候选预览、迁移与兼容 |
| F3-F4 | 图模型、`graph_rules.py`、GraphEvidence |
| F5-F7 | 桌宠可视化、ProfileGraphEditService、布局偏好 |
| F8-F9 | 对话澄清、编辑流程、版本和删除 |
| F10-F11 | ProfileGraphQueryService、Agent 与 RAG 集成 |
| F12 | 仓储用户约束、API 校验、隐私与测试 |

所有功能需求均有明确组件、数据合同和验证路径，没有未归属需求。
