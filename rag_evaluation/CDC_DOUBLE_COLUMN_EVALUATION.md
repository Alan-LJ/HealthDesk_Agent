# CDC 双栏医学 PDF RAG 切分与检索评测

## 1. 测试对象

- 文档：*Vital Signs: Mammography Use and Association with Social Determinants of Health and Health-Related Social Needs Among Women — United States, 2022*
- 来源：[CDC MMWR 官方文章页](https://www.cdc.gov/mmwr/volumes/73/wr/mm7315e1.htm)
- 本地测试件：`knowledge_base_sources/office_health/CDC_MMWR_Mammography_SDOH_2024.pdf`
- 页数：7 页
- 版式：双栏正文、跨栏标题、栏内表格、跨栏图、跨栏表格
- 文件 SHA-256：`58dd2f1514e6075367b460898724296c3456ef0a6359cb2166326e85c5713617`

## 2. 解析与切分方案

1. 用 PyMuPDF `get_text("dict", sort=False)` 读取 span、line、block 的文字、坐标、字体和粗体属性。
2. 去除页眉页脚候选，利用左右窄块和中缝宽度判断单栏或双栏。
3. 将跨越中缝的标题、Figure、Table 识别为 full-width anchor。
4. 每两个 full-width anchor 之间形成一个 band；band 内先输出左栏从上到下，再输出右栏从上到下。
5. 用 Table/Figure caption 与 PDF vector rules 联合检测无边框表格和统计图区域。
6. 把图表区域折叠为原子单元，使用内部标记传给 chunker；最终生成 `text`、`table`、`figure` 三类 chunk，标记不会进入索引正文。
7. 图表裁剪框扩展到所有已纳入 block 的实际下边界，防止固定 padding 截断多行标题或脚注。
8. 解析缓存和资产元数据分别写入 page JSONL 与 asset sidecar，缓存复用后仍保留 caption、bbox 和资产类型。

本测试件的解析结果为：7/7 页使用 `pymupdf_coordinate`，7/7 页判定为 `multi_column`，各页 reading-order confidence 均为 `0.97`；生成 22 个子切片，其中 3 个 table、1 个 figure，并生成 4 个可视资产。

## 3. Gold Set

- 文本 Gold：`rag_evaluation/gold/cdc_mmwr_double_column_pdf_v1.jsonl`
- 视觉 Gold：`rag_evaluation/gold/cdc_mmwr_double_column_visual_v1.json`
- 文本问题数：7
- 视觉问题数：4
- 覆盖：跨页正文、年龄分组数值、Table 1、Table 2、Figure、Figure 上下文、Table 3。

每条文本标注同时保存 source、page、chunk 和 reference answer。评测严格使用 chunk 级标签，不以“命中文档”代替“命中正确切片”。

## 4. 最终实测结果

### 文本检索

| 模式 | Chunk Recall@1 | Precision@1 | Chunk Recall@3 | Precision@3 | MRR@3 | nDCG@3 | P95 延迟（无预热） |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Lexical | 85.71% | 85.71% | 100% | 33.33% | 92.86% | 94.73% | 5.43 ms |
| Hybrid | 85.71% | 85.71% | 100% | 33.33% | 92.86% | 94.73% | 598.06 ms |

Precision@3 为 33.33% 的原因是当前每个问题只标注一个主要 Gold chunk，而系统固定返回 3 个候选；正确切片全部进入 Top-3。年龄分组患病率问题的正确正文位于第 2 名，其余 6 个问题的正确切片均位于第 1 名。

### 视觉资产检索

| 指标 | 结果 |
| --- | ---: |
| Recall@1 | 100% |
| Recall@3 | 100% |
| MRR | 100% |
| Remote images sent | 0 |
| P95 延迟（无预热） | 946.59 ms |

视觉评测使用本地 caption、相邻文本、FTS 和描述向量，不调用远程 VLM；首个查询包含本地向量模型冷启动，后续三个查询约为 7–9 ms。

## 5. 实际返回切片

完整 Top-3 切片（不是摘要）位于：

- `rag_evaluation/runs/cdc-mmwr-double-column-20260824-final/actual_retrieved_slices_hybrid.json`

最终指标位于：

- `rag_evaluation/runs/cdc-mmwr-double-column-20260824-final/retrieval_metrics.json`
- `rag_evaluation/runs/cdc-mmwr-double-column-20260824-final/retrieval_report.md`
- `rag_evaluation/runs/cdc-mmwr-double-column-20260824-final/visual_retrieval_metrics.json`

部分实际命中：

| Query | Rank | Chunk | 类型 | 页码 | 证据 |
| --- | ---: | --- | --- | --- | --- |
| final analytic sample | 1 | `65ec820be3b2ba306987504f` | text | 2–3 | 117,466；82.4% |
| Table 1 / Rhode Island | 1 | `8bd5dcf71bca9913015f6507` | table | 3 | Rhode Island；85.5% |
| Table 2 / uninsured | 1 | `3f35deecf7a11a33f92b1b45` | table | 4 | 32.7%；37.4% |
| Figure x-axis categories | 1 | `44954c1e5000feec2b06db5d` | figure | 5 | 0、1、2、3–11 |
| Table 3 / cost barrier | 1 | `16a2fcf0ba1f72f7fab142c7` | table | 6 | OR 1.96；2.11 |

## 6. 检索编排修复

- 显式 `Table/Figure + 编号` 被解析为结构化内容意图，对类型和编号一致的候选加权，对类型或编号冲突的候选降权。
- RRF/rerank score 不再截断到 1.0，避免多个候选被压成同分后按 ID 随机式排序。
- 精确数字、引号、阈值类查询保留前两个 lexical anchors，避免 dense 召回扩展把强 lexical runner-up 挤出 Top-3。
- 视觉检索先做跨来源多样性，再按总分回填，避免同一篇 PDF 的第 3、4 个图表被永久丢弃。

## 7. 边界

- 该 Gold Set 较小，只能证明当前测试件和回归集通过，不能代表所有医学双栏 PDF。
- 当前视觉检索没有使用 image embedding；有 caption/相邻文本的图表可检索，但无标题的纯图标、照片或复杂示意图仍需要 OCR、局部视觉描述或本地多模态向量补充。
- 超过两栏、栏中嵌套栏、旋转文字、跨页表格和扫描件仍应进入低置信度分支，使用 OCR/layout 模型或人工抽检，不能强行相信坐标启发式。
- 图中的精确数值优先使用正文或表格佐证；若只存在于曲线/散点图中，需要坐标校准或经过授权的视觉模型，不应由 LLM 目测猜数。
