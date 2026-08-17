# HealthDesk Agent RAG 候选扩充语料

本目录用于暂存、审查和清洗拟扩充到 HealthDesk Agent RAG 数据库的原始文档。它与已经用于构建 RAG 的 `knowledge_base_sources/` 完全隔离，当前构建脚本不会扫描本目录，也不会自动修改 `data/rag/`。

## 目录结构

```text
knowledge_expansion_candidates/
├─ office_health_management/
│  ├─ pdf/                 # 工位人体工学、久坐、办公环境与职业健康
│  └─ html/
├─ emotional_support/
│  ├─ pdf/                 # 同理沟通、压力自助、心理支持边界与升级就医提示
│  └─ html/
├─ medical_health_qa/
│  ├─ pdf/                 # 健康素养、可靠信息判断、清晰健康表达
│  └─ html/
├─ workplace_psychological_support/
│  ├─ pdf/                 # 工作场所心理社会风险、员工福祉与职业倦怠
│  └─ html/
├─ manifest.json           # 来源、版本、哈希、用途与入库状态
└─ metadata/
   ├─ VALIDATION.md        # 文件与内容完整性检查结果
   └─ MANUAL_DOWNLOADS.md  # 自动下载失败、需浏览器手动保存的官方资料
```

## 当前状态

- 已下载并校验：18 份（12 份 PDF、6 份 HTML）。
- 等待手动下载：3 份，详见 `metadata/MANUAL_DOWNLOADS.md`。
- 当前全部文件均为 `candidate_not_indexed`，尚未进入生产知识库。
- PDF 已检查文件签名、页数、文本可提取性，并渲染首页做视觉核验。
- HTML 已检查页面结构、标题与正文规模；保存的是官方网页原始快照，不是二次摘要。

## 建议入库流程

1. 按 `manifest.json` 审查授权、适用人群、版本和医疗边界。
2. 对 HTML 去导航、页脚、脚本和重复模板；保留标题层级、正文、表格与来源元数据。
3. 对 PDF 按标题和章节切分；图解型 PDF 需结合页面图像或人工摘要，不能只依赖抽取文本。
4. 给每个切块继承 `category`、`authority`、`language`、`publication_date`、`source_url`、`scope_boundary`。
5. 先构建候选索引并跑检索评测，通过后再合并到生产 RAG。

## 使用边界

这些材料适合支撑办公健康教育、提醒话术、情绪支持和健康信息问答，不应用于疾病诊断、紧急情况处置或替代专业医疗服务。心理急救资料面向严重危机事件，入库时必须打上场景限制标签，禁止将其日常化为普通“情绪陪伴”建议。
