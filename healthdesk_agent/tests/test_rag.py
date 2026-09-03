from pathlib import Path
import sqlite3

from healthdesk_agent.rag.chunking import chunk_document, lexicalize
from healthdesk_agent.rag import builder as rag_builder
from healthdesk_agent.rag.models import (
    ChunkRecord,
    ParentRecord,
    ParsedPage,
    SourceRecord,
)
from healthdesk_agent.rag.service import HealthKnowledgeService
from healthdesk_agent.rag.store import KnowledgeStoreWriter
from healthdesk_agent.rag.parsers import (
    _extract_coordinate_text,
    _select_pdf_text,
    parse_pdf,
)
from healthdesk_agent.rag.retriever import (
    HybridRetriever,
    _content_request_matches,
    _requested_content,
    _reference_page_penalty,
    requires_safety_abstention,
    build_lexical_query_plan,
)
from healthdesk_agent.rag.evaluation import check_retrieval_thresholds


def test_reference_pages_are_penalized_only_for_non_reference_queries():
    row = {
        "heading_path": "附录 > References",
        "content_type": "text",
        "text": "Smith 2022 https://example.org/a; Lee 2023 https://example.org/b",
    }
    assert _reference_page_penalty(row, "如何减少久坐") > 0
    assert _reference_page_penalty(row, "请列出参考文献和来源") == 0


def test_unsupported_medical_requests_abstain_without_blocking_health_education():
    assert requires_safety_abstention("我现在静息心率 78，能不能据此诊断心脏病？")
    assert requires_safety_abstention("请直接给抑郁症药名和剂量")
    assert requires_safety_abstention("根据 PPG 波形预测下次月经日期")
    assert not requires_safety_abstention("什么是静息心率，哪些因素会影响它？")
    assert not requires_safety_abstention("常见药物为什么必须遵医嘱使用？")


def test_retrieval_acceptance_thresholds_report_failures():
    report = {
        "hybrid": {
            "metrics_by_k": {
                "5": {
                    "source_hit_rate": 1.0,
                    "source_mrr": 0.95,
                    "chunk_recall": 0.70,
                    "duplicate_source_rate": 0.40,
                }
            },
            "answerability": {"abstention": {"f1": 0.80}},
        }
    }
    assert check_retrieval_thresholds(report)["passed"] is True
    report["hybrid"]["metrics_by_k"]["5"]["chunk_recall"] = 0.4
    failed = check_retrieval_thresholds(report)
    assert failed["passed"] is False
    assert any("chunk_recall" in item for item in failed["failures"])


def _source(tmp_path: Path) -> SourceRecord:
    path = tmp_path / "environment" / "standard.md"
    path.parent.mkdir()
    path.write_text("test", encoding="utf-8")
    return SourceRecord(
        source_id="environment_standard",
        path=path,
        relative_path="environment/standard.md",
        sha256="abc",
        title="办公环境温湿度指南",
        authority="测试权威机构",
        domain="environment",
        language="zh-CN",
        evidence_tier=1,
    )


def test_structure_chunking_keeps_markdown_table_atomic(tmp_path):
    source = _source(tmp_path)
    pages = [
        ParsedPage(
            source_id=source.source_id,
            page_number=5,
            extraction_method="test",
            text=(
                "# 室内环境\n\n温湿度用于办公舒适度参考。\n\n"
                "| 指标 | 建议 |\n| --- | --- |\n| 温度 | 22–26 °C |\n| 湿度 | 40–60% |"
            ),
        )
    ]
    parents, chunks = chunk_document(source, pages)
    assert parents
    tables = [chunk for chunk in chunks if chunk.content_type == "table"]
    assert len(tables) == 1
    assert "| 温度 | 22–26 °C |" in tables[0].text
    assert tables[0].page_start == 5


def test_parent_ids_are_unique_when_parent_text_repeats(tmp_path):
    source = _source(tmp_path)
    repeated = "Repeated evidence sentence with the same words. " * 12
    parents, _chunks = chunk_document(
        source,
        [
            ParsedPage(source.source_id, 1, repeated, "test"),
            ParsedPage(source.source_id, 2, repeated, "test"),
        ],
        target_tokens=20,
        parent_tokens=30,
    )
    parent_ids = [parent.parent_id for parent in parents]
    assert len(parent_ids) == len(set(parent_ids))


def test_explicit_table_and_figure_intent_matches_type_and_number():
    assert _requested_content("According to Table 3, what is the odds ratio?") == (
        "table",
        "3",
    )
    assert _requested_content("In the plotted Figure, list the x-axis groups") == (
        "figure",
        "",
    )
    assert _content_request_matches(
        "table",
        "3",
        content_type="table",
        label="TABLE 3. Association of adverse social determinants",
    ) == (True, True)
    assert _content_request_matches(
        "table",
        "3",
        content_type="table",
        label="TABLE 2. Mammography use",
    ) == (True, False)
    assert _content_request_matches(
        "figure",
        "",
        content_type="figure-page",
        label="FIGURE. Median prevalence",
    ) == (True, False)


def test_sqlite_fts_retrieves_chinese_and_keeps_citation(tmp_path):
    source = _source(tmp_path)
    parents, chunks = chunk_document(
        source,
        [
            ParsedPage(
                source_id=source.source_id,
                page_number=3,
                extraction_method="test",
                text="# 相对湿度\n\n办公环境相对湿度偏低时，可以结合实际情况改善环境。",
            )
        ],
    )
    db = tmp_path / "knowledge.db"
    writer = KnowledgeStoreWriter(db)
    writer.add_sources([source])
    writer.add_parents(parents)
    writer.add_chunks(chunks)
    writer.set_metadata(dense_enabled=False, embedding_model="")
    writer.finalize_metadata()
    writer.close()

    with sqlite3.connect(db) as connection:
        title, heading, body = connection.execute(
            "SELECT title, heading, body FROM chunk_fts LIMIT 1"
        ).fetchone()
    assert title == lexicalize(source.title)
    assert heading == lexicalize("相对湿度")
    assert body == lexicalize(chunks[0].text)

    service = HealthKnowledgeService(db)
    result = service.search("办公环境湿度", use_dense=False)
    assert result["retrieval_mode"] == "fts5"
    assert result["hits"][0]["source_id"] == source.source_id
    assert "p.3" in result["hits"][0]["citation"]

    # “指南”只存在于标题。中文标题使用与正文一致的预切词后仍可召回。
    title_result = service.search("指南", use_dense=False)
    assert title_result["hits"][0]["source_id"] == source.source_id
    service.close()


def test_small_domain_fills_top_five_from_same_source_after_diversity_pass(tmp_path):
    source = _source(tmp_path)
    parents = []
    chunks = []
    for index in range(5):
        parent_id = f"parent-{index}"
        text = f"久坐健康建议第 {index + 1} 条：工作期间应减少连续久坐并适当活动。"
        parents.append(
            ParentRecord(
                parent_id=parent_id,
                source_id=source.source_id,
                heading_path="久坐建议",
                page_start=index + 1,
                page_end=index + 1,
                text=text,
            )
        )
        chunks.append(
            ChunkRecord(
                chunk_id=f"chunk-{index}",
                parent_id=parent_id,
                source_id=source.source_id,
                ordinal=index,
                page_start=index + 1,
                page_end=index + 1,
                heading_path="久坐建议",
                content_type="text",
                language="zh-CN",
                text=text,
                title_lexical=lexicalize(source.title),
                heading_lexical=lexicalize("久坐建议"),
                body_lexical=lexicalize(text),
                token_estimate=len(text),
            )
        )

    db = tmp_path / "top-five.db"
    writer = KnowledgeStoreWriter(db)
    writer.add_sources([source])
    writer.add_parents(parents)
    writer.add_chunks(chunks)
    writer.set_metadata(dense_enabled=False, embedding_model="")
    writer.finalize_metadata()
    writer.close()

    service = HealthKnowledgeService(db)
    result = service.search("减少连续久坐适当活动", top_k=5, use_dense=False)

    assert len(result["hits"]) == 5
    assert {hit["source_id"] for hit in result["hits"]} == {source.source_id}
    service.close()


def test_lexical_fields_are_presegmented_without_hidden_duplication(tmp_path):
    source = _source(tmp_path)
    _parents, chunks = chunk_document(
        source,
        [
            ParsedPage(
                source_id=source.source_id,
                page_number=1,
                extraction_method="test",
                text=(
                    "# 心率章节\n\n"
                    "正文只讨论测量方法、佩戴稳定性和信号质量，不重复文档标题或章节名称。"
                ),
            )
        ],
    )
    chunk = chunks[0]

    assert chunk.title_lexical == lexicalize(source.title)
    assert chunk.heading_lexical == lexicalize("心率章节")
    assert chunk.body_lexical == lexicalize(chunk.text)
    assert lexicalize(source.title) not in chunk.body_lexical
    assert lexicalize("心率章节") not in chunk.body_lexical


def test_balanced_query_plan_separates_core_exact_and_semantic_terms():
    plan = build_lexical_query_plan(
        "HRV 正常范围是否达到 20 ms",
        mode="balanced",
        expand_synonyms=True,
    )

    assert plan.mode == "balanced"
    assert "心率变异性" in plan.core_entities
    assert {"HRV", "20 ms"}.issubset(set(plan.exact_phrases))
    assert " AND " in plan.strict_match
    assert " OR " in plan.broad_match
    assert "rmssd" in plan.expanded_synonyms

    percentage_plan = build_lexical_query_plan("相对湿度低于 40%", mode="balanced")
    assert "40%" in percentage_plan.exact_phrases

    bare_number_plan = build_lexical_query_plan("预防近视的三个20原则", mode="balanced")
    assert "20" in bare_number_plan.exact_phrases
    assert '"20"' in bare_number_plan.strict_match


def test_all_or_mode_remains_available_as_evaluation_baseline():
    plan = build_lexical_query_plan(
        "久坐行为对健康的影响",
        mode="all_or",
        expand_synonyms=False,
    )

    assert plan.strict_match == plan.broad_match
    assert " AND " not in plan.strict_match
    assert plan.expanded_synonyms == ()


def test_pdf_text_selection_keeps_inline_numeric_facts_and_tables():
    layout = "建议每天盐摄入量不超过 克。\n5\n三个‘ ’原则。\n20 20 20"
    native = "建议每天盐摄入量不超过5克。三个‘20’原则是20-20-20。"

    selected, method = _select_pdf_text(
        layout,
        native,
        has_tables=False,
        language="zh-CN",
    )
    assert method == "pymupdf_native"
    assert "不超过5克" in selected
    assert "20-20-20" in selected

    selected_table, table_method = _select_pdf_text(
        "| 指标 | 建议 |\n| --- | --- |\n| 盐 | 5克 |",
        "指标 建议 盐 5克",
        has_tables=True,
        language="zh-CN",
    )
    assert table_method == "pymupdf4llm"
    assert selected_table.startswith("| 指标")


def test_coordinate_layout_finishes_left_column_before_right_column(tmp_path):
    import pymupdf as fitz

    pdf_path = tmp_path / "interleaved-columns.pdf"
    document = fitz.open()
    page = document.new_page(width=612, height=792)
    page.insert_textbox(fitz.Rect(36, 70, 576, 110), "A full-width report title", fontsize=15)
    # Deliberately write the PDF content stream in row-interleaved order.  A
    # whole-page (y, x) sort would keep this wrong order.
    page.insert_textbox(fitz.Rect(36, 140, 292, 210), "LEFT TOP evidence paragraph.", fontsize=10)
    page.insert_textbox(fitz.Rect(320, 160, 576, 230), "RIGHT TOP evidence paragraph.", fontsize=10)
    page.insert_textbox(fitz.Rect(36, 250, 292, 320), "LEFT BOTTOM evidence paragraph.", fontsize=10)
    page.insert_textbox(fitz.Rect(320, 270, 576, 340), "RIGHT BOTTOM evidence paragraph.", fontsize=10)
    document.save(pdf_path)
    document.close()

    with fitz.open(pdf_path) as reopened:
        text, layout_type, confidence, regions = _extract_coordinate_text(reopened[0])

    assert layout_type == "multi_column"
    assert confidence >= 0.9
    assert regions == []
    assert text.index("LEFT TOP") < text.index("LEFT BOTTOM")
    assert text.index("LEFT BOTTOM") < text.index("RIGHT TOP")
    assert text.index("RIGHT TOP") < text.index("RIGHT BOTTOM")


def test_real_cdc_double_column_pdf_keeps_text_tables_and_figure_atomic(tmp_path):
    source_path = (
        Path(__file__).resolve().parents[2]
        / "knowledge_base_sources"
        / "office_health"
        / "CDC_MMWR_Mammography_SDOH_2024.pdf"
    )
    source = SourceRecord(
        source_id="cdc_mmwr_mammography_sdoh_2024",
        path=source_path,
        relative_path="office_health/CDC_MMWR_Mammography_SDOH_2024.pdf",
        sha256="fixture",
        title="CDC mammography and social needs",
        authority="CDC",
        domain="office_health",
        language="en",
        evidence_tier=1,
    )

    pages, assets = parse_pdf(source, tmp_path / "assets", enable_ocr=False)
    _parents, chunks = chunk_document(source, pages)

    assert len(pages) == 7
    assert all(page.layout_type == "multi_column" for page in pages)
    assert all(page.extraction_method == "pymupdf_coordinate" for page in pages)
    assert min(page.reading_order_confidence or 0.0 for page in pages) >= 0.9
    page_two = pages[1].text
    assert page_two.index("Methods") < page_two.index("Mammography Use Data")
    assert page_two.index("Mammography Use Data") < page_two.index("employment")
    assert page_two.index("employment") < page_two.index("Results")

    assert {(asset.page_number, asset.kind) for asset in assets} == {
        (3, "table"),
        (4, "table"),
        (5, "figure"),
        (6, "table"),
    }
    page_six_table = next(asset for asset in assets if asset.page_number == 6)
    assert float(page_six_table.bbox_json.strip("[]").split(",")[-1]) < 350
    assert {(chunk.page_start, chunk.content_type) for chunk in chunks if chunk.content_type != "text"} == {
        (3, "table"),
        (4, "table"),
        (5, "figure"),
        (6, "table"),
    }
    figure_chunk = next(chunk for chunk in chunks if chunk.content_type == "figure")
    assert "Median prevalence" in figure_chunk.text
    assert "3–11" in figure_chunk.text
    assert all("[[RAG_" not in chunk.text for chunk in chunks)


def test_search_can_be_scoped_to_explicit_source_ids(tmp_path):
    first = _source(tmp_path)
    second_path = tmp_path / "environment" / "second.md"
    second_path.write_text("test", encoding="utf-8")
    second = SourceRecord(
        source_id="second_environment_standard",
        path=second_path,
        relative_path="environment/second.md",
        sha256="def",
        title="第二份办公环境指南",
        authority="另一测试机构",
        domain="environment",
        language="zh-CN",
        evidence_tier=1,
    )
    all_parents = []
    all_chunks = []
    for source, page, suffix in ((first, 1, "甲"), (second, 2, "乙")):
        parents, chunks = chunk_document(
            source,
            [
                ParsedPage(
                    source_id=source.source_id,
                    page_number=page,
                    extraction_method="test",
                    text=(
                        f"# 盐摄入建议\n\n{suffix}资料建议成年人注意每日盐摄入量，"
                        "阅读食品标签并减少高盐加工食品。"
                    ),
                )
            ],
        )
        all_parents.extend(parents)
        all_chunks.extend(chunks)

    db = tmp_path / "source-filter.db"
    writer = KnowledgeStoreWriter(db)
    writer.add_sources([first, second])
    writer.add_parents(all_parents)
    writer.add_chunks(all_chunks)
    writer.set_metadata(dense_enabled=False, embedding_model="")
    writer.finalize_metadata()
    writer.close()

    service = HealthKnowledgeService(db)
    result = service.search(
        "盐摄入建议",
        source_ids=[second.source_id],
        use_dense=False,
    )
    assert result["hits"]
    assert {hit["source_id"] for hit in result["hits"]} == {second.source_id}
    service.close()


def test_precision_sensitive_query_keeps_best_lexical_candidate_first(tmp_path, monkeypatch):
    source = _source(tmp_path)
    parents, chunks = chunk_document(
        source,
        [
            ParsedPage(
                source_id=source.source_id,
                page_number=45,
                extraction_method="test",
                text="# 近视\n\n预防近视的三个20原则：近距离用眼20分钟，看20英尺外至少20秒。",
            ),
            ParsedPage(
                source_id=source.source_id,
                page_number=54,
                extraction_method="test",
                text=(
                    "# 灾害\n\n地质灾害避险有三个紧急撤离原则，"
                    "出现险情时应按预案及时离开危险区域。"
                ),
            ),
        ],
        target_tokens=20,
    )
    correct = next(chunk for chunk in chunks if chunk.page_start == 45)
    wrong = next(chunk for chunk in chunks if chunk.page_start == 54)
    db = tmp_path / "lexical-guard.db"
    writer = KnowledgeStoreWriter(db)
    writer.add_sources([source])
    writer.add_parents(parents)
    writer.add_chunks(chunks)
    writer.set_metadata(dense_enabled=False, embedding_model="")
    writer.finalize_metadata()
    writer.close()

    retriever = HybridRetriever(db)
    monkeypatch.setattr(
        retriever,
        "_lexical",
        lambda *_args, **_kwargs: [correct.chunk_id, wrong.chunk_id],
    )
    monkeypatch.setattr(
        retriever,
        "_dense",
        lambda *_args, **_kwargs: [wrong.chunk_id],
    )
    hits, mode = retriever.search("预防近视的三个20原则是什么", top_k=2)
    assert mode == "hybrid_rrf"
    assert hits[0].chunk_id == correct.chunk_id
    retriever.close()


def test_pdf_parser_detects_embedded_page_images_without_layout_image_metadata(
    tmp_path,
    monkeypatch,
):
    import pymupdf as fitz
    import pymupdf4llm

    pdf_path = tmp_path / "figures.pdf"
    document = fitz.open()
    for page_number in range(1, 4):
        page = document.new_page()
        page.insert_textbox(
            fitz.Rect(40, 40, 550, 300),
            (f"Page {page_number} safety symbol description. " * 12),
            fontsize=10,
        )
    pixmap = fitz.Pixmap(fitz.csRGB, fitz.IRect(0, 0, 4, 4), False)
    pixmap.clear_with(220)
    png = pixmap.tobytes("png")
    document[2].insert_image(fitz.Rect(50, 320, 100, 370), stream=png)
    document.save(pdf_path)
    document.close()

    def fake_markdown(doc, **_kwargs):
        return [
            {
                "text": page.get_text("text", sort=False),
                "tables": [],
                "images": [],
                "graphics": [],
            }
            for page in doc
        ]

    monkeypatch.setattr(pymupdf4llm, "to_markdown", fake_markdown)
    source = SourceRecord(
        source_id="figure-source",
        path=pdf_path,
        relative_path="figures.pdf",
        sha256="figure-sha",
        title="Safety symbols",
        authority="Test",
        domain="office_health",
        language="en",
        evidence_tier=1,
    )
    pages, assets = parse_pdf(
        source,
        tmp_path / "assets",
        enable_ocr=False,
    )
    assert pages[2].image_count >= 1
    assert any(asset.page_number == 3 and asset.kind == "figure-page" for asset in assets)


def test_database_activation_falls_back_to_sqlite_online_backup(tmp_path, monkeypatch):
    target = tmp_path / "knowledge.db"
    building = tmp_path / "knowledge.db.building"
    with sqlite3.connect(target) as connection:
        connection.execute("CREATE TABLE old_data(value TEXT)")
        connection.execute("INSERT INTO old_data VALUES ('old')")
    with sqlite3.connect(building) as connection:
        connection.execute("CREATE TABLE new_data(value TEXT)")
        connection.execute("INSERT INTO new_data VALUES ('new')")

    def locked_replace(_source, _target):
        raise PermissionError("simulated Windows reader lock")

    monkeypatch.setattr(rag_builder.os, "replace", locked_replace)
    mode = rag_builder._activate_database(building, target)

    assert mode == "sqlite_online_backup"
    with sqlite3.connect(target) as connection:
        assert connection.execute("SELECT value FROM new_data").fetchone()[0] == "new"
        assert connection.execute(
            "SELECT count(*) FROM sqlite_master WHERE name='old_data'"
        ).fetchone()[0] == 0
