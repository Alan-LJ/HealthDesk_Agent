from pathlib import Path

from healthdesk_agent.rag.chunking import chunk_document, lexicalize
from healthdesk_agent.rag.models import (
    ChunkRecord,
    ParentRecord,
    ParsedPage,
    SourceRecord,
)
from healthdesk_agent.rag.service import HealthKnowledgeService
from healthdesk_agent.rag.store import KnowledgeStoreWriter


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
    writer.add_chunks(chunks, {source.source_id: source.title})
    writer.set_metadata(dense_enabled=False, embedding_model="")
    writer.finalize_metadata()
    writer.close()

    service = HealthKnowledgeService(db)
    result = service.search("办公环境湿度", use_dense=False)
    assert result["retrieval_mode"] == "fts5"
    assert result["hits"][0]["source_id"] == source.source_id
    assert "p.3" in result["hits"][0]["citation"]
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
                lexical_text=lexicalize(text),
                token_estimate=len(text),
            )
        )

    db = tmp_path / "top-five.db"
    writer = KnowledgeStoreWriter(db)
    writer.add_sources([source])
    writer.add_parents(parents)
    writer.add_chunks(chunks, {source.source_id: source.title})
    writer.set_metadata(dense_enabled=False, embedding_model="")
    writer.finalize_metadata()
    writer.close()

    service = HealthKnowledgeService(db)
    result = service.search("减少连续久坐适当活动", top_k=5, use_dense=False)

    assert len(result["hits"]) == 5
    assert {hit["source_id"] for hit in result["hits"]} == {source.source_id}
    service.close()
