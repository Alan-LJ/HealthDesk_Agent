import json
import sqlite3
from pathlib import Path

import numpy as np
import pytest
from fastapi.testclient import TestClient

from healthdesk_agent.api import create_app
from healthdesk_agent.rag.chunking import chunk_document
from healthdesk_agent.rag.chart_calibration import DeterministicChartCalibrator
from healthdesk_agent.rag.models import (
    AssetRecord,
    ChartAxis,
    ChartSeries,
    ChartStructure,
    OcrTextBox,
    ParsedPage,
    SourceRecord,
    VisualAnalysisResponse,
)
from healthdesk_agent.rag.service import HealthKnowledgeService
from healthdesk_agent.rag.store import KnowledgeStoreWriter
from healthdesk_agent.rag.visual import OpenAICompatibleVisionReasoner, PRIVACY_NOTICE
from healthdesk_agent.rag.visual_evaluation import (
    evaluate_curve_calibration,
    evaluate_visual_retrieval,
    score_chart_contract,
    score_curve_calibration,
)
from healthdesk_agent.rag.visual_embeddings import OpenAICompatibleMultimodalEmbedder
from healthdesk_agent.repository import AgentRepository
from healthdesk_agent.runtime import HealthDeskRuntime
from healthdesk_agent.tools import HealthDeskTools


def _visual_database(tmp_path: Path) -> tuple[Path, str]:
    source_path = tmp_path / "source.md"
    source_path.write_text("test", encoding="utf-8")
    source = SourceRecord(
        source_id="visual-source",
        path=source_path,
        relative_path="source.md",
        sha256="visual-sha",
        title="办公活动与心率图表",
        authority="测试健康机构",
        domain="cardiovascular",
        language="zh-CN",
        evidence_tier=1,
    )
    page_text = (
        "# 活动与心率\n\n图 1 展示工作、休息和步行阶段的心率变化曲线，"
        "横轴为时间，纵轴单位为 BPM。"
    )
    parents, chunks = chunk_document(
        source,
        [
            ParsedPage(
                source_id=source.source_id,
                page_number=4,
                text=page_text,
                extraction_method="test",
                image_count=1,
            )
        ],
    )
    asset_id = "asset-heart-rate-chart"
    asset_path = tmp_path / "assets" / source.source_id / "page-0004-figure-page.jpg"
    asset_path.parent.mkdir(parents=True)
    asset_path.write_bytes(b"fake-jpeg-for-offline-test")
    asset = AssetRecord(
        asset_id=asset_id,
        source_id=source.source_id,
        page_number=4,
        kind="figure-page",
        relative_path=asset_path.as_posix(),
        caption="图 1 活动与心率变化曲线",
        adjacent_text=page_text,
    )
    db = tmp_path / "knowledge.db"
    writer = KnowledgeStoreWriter(db)
    writer.add_sources([source])
    writer.add_parents(parents)
    writer.add_chunks(chunks)
    writer.add_assets([asset])
    writer.set_metadata(
        dense_enabled=False,
        embedding_model="",
        visual_description_embedding_model="",
        asset_count=1,
    )
    writer.finalize_metadata()
    writer.close()
    return db, asset_id


def _tick_box(text: str, center_x: float, center_y: float) -> OcrTextBox:
    return OcrTextBox(
        text=text,
        confidence=0.99,
        x_min=center_x - 12,
        y_min=center_y - 8,
        x_max=center_x + 12,
        y_max=center_y + 8,
    )


def _synthetic_calibration_database(
    tmp_path: Path,
) -> tuple[Path, str, DeterministicChartCalibrator]:
    import cv2

    db, asset_id = _visual_database(tmp_path)
    with sqlite3.connect(db) as connection:
        asset_path = Path(
            connection.execute(
                "SELECT relative_path FROM assets WHERE asset_id=?", (asset_id,)
            ).fetchone()[0]
        )
    image = np.full((480, 640, 3), 255, dtype=np.uint8)
    cv2.line(image, (100, 40), (100, 400), (0, 0, 0), 2)
    cv2.line(image, (100, 400), (580, 400), (0, 0, 0), 2)
    curve = []
    for pixel_x in range(100, 581):
        x_value = (pixel_x - 100) / 48.0
        y_value = 20.0 + 6.0 * x_value
        pixel_y = int(round(400 - 3.6 * y_value))
        curve.append((pixel_x, pixel_y))
    cv2.polylines(
        image,
        [np.asarray(curve, dtype=np.int32)],
        False,
        (0, 0, 255),
        3,
    )
    encoded, payload = cv2.imencode(".jpg", image, [cv2.IMWRITE_JPEG_QUALITY, 98])
    assert encoded
    asset_path.write_bytes(payload.tobytes())
    boxes = [
        _tick_box("0", 100, 420),
        _tick_box("5", 340, 420),
        _tick_box("10", 580, 420),
        _tick_box("0", 70, 400),
        _tick_box("50", 70, 220),
        _tick_box("100", 70, 40),
    ]
    calibrator = DeterministicChartCalibrator(ocr_reader=lambda _image: boxes)
    return db, asset_id, calibrator


class _FakeVision:
    available = True
    remote_processing_enabled = True

    def __init__(self) -> None:
        self.calls = []

    def status(self):
        return {
            "available": True,
            "remote_processing_enabled": True,
            "model": "fake-vlm",
            "privacy_notice": PRIVACY_NOTICE,
            "camera_frames_allowed": False,
        }

    def analyze(
        self,
        paths,
        *,
        asset_ids,
        citations,
        question,
        mode,
        allow_remote_processing,
    ):
        self.calls.append(
            {
                "paths": paths,
                "asset_ids": asset_ids,
                "question": question,
                "mode": mode,
                "allowed": allow_remote_processing,
            }
        )
        if not allow_remote_processing:
            return VisualAnalysisResponse(
                status="remote_disabled",
                mode=mode,
                asset_ids=asset_ids,
                citations=citations,
                limitations=["remote_visual_processing_not_authorized"],
                privacy_notice=PRIVACY_NOTICE,
            )
        return VisualAnalysisResponse(
            status="completed",
            mode=mode,
            model="fake-vlm",
            answer="图中步行阶段的心率曲线高于工作与休息阶段。",
            visual_description="一张分阶段展示心率变化的折线图。",
            ocr_text="时间 BPM 工作 休息 步行",
            chart_structure=ChartStructure(
                title="活动与心率",
                chart_type="line",
                x_axis=ChartAxis(label="时间", scale="time"),
                y_axes=[ChartAxis(label="心率", unit="BPM", scale="linear")],
                series=[
                    ChartSeries(
                        name="心率",
                        legend_label="心率",
                        trend="variable",
                        observations=["步行阶段较高"],
                    )
                ],
                legend_items=["心率"],
                overall_trends=["活动增强时曲线上升"],
            ),
            confidence=0.86,
            asset_ids=asset_ids,
            citations=citations,
            limitations=["precise_curve_values_require_coordinate_calibration"],
            privacy_notice=PRIVACY_NOTICE,
        )


def test_visual_asset_index_search_and_remote_disabled_fallback(tmp_path):
    db, asset_id = _visual_database(tmp_path)
    service = HealthKnowledgeService(db)

    result = service.search_visual(
        "心率活动变化曲线图表",
        use_dense=False,
        minimum_score=0.1,
    )
    fallback = service.describe_document_image(
        [asset_id],
        "这张图表示什么？",
        allow_remote_processing=False,
    )

    assert result["retrieval_mode"] == "visual_fts5"
    assert result["hits"][0]["asset_id"] == asset_id
    assert result["hits"][0]["page_number"] == 4
    assert result["hits"][0]["adjacent_chunk_ids"]
    assert "p.4" in result["hits"][0]["citation"]
    assert fallback["status"] == "remote_disabled"
    assert fallback["answer"] == "图 1 活动与心率变化曲线"
    assert fallback["limitations"] == ["remote_visual_processing_not_authorized"]
    service.close()


def test_visual_analysis_is_cached_and_becomes_searchable(tmp_path):
    db, asset_id = _visual_database(tmp_path)
    vision = _FakeVision()
    service = HealthKnowledgeService(db, vision=vision)

    analysis = service.answer_chart_question(
        [asset_id],
        "图例和趋势是什么？",
        allow_remote_processing=True,
    )
    result = service.search_visual(
        "步行阶段心率较高",
        use_dense=False,
        minimum_score=0.1,
    )

    assert analysis["status"] == "completed"
    assert analysis["chart_structure"]["y_axes"][0]["unit"] == "BPM"
    assert vision.calls[0]["allowed"] is True
    assert result["hits"][0]["processing_status"] == "completed"
    assert result["hits"][0]["analysis_model"] == "fake-vlm"
    assert "步行阶段较高" in json.dumps(
        result["hits"][0]["chart_structure"], ensure_ascii=False
    )
    service.close()


def test_visual_service_rejects_asset_paths_outside_knowledge_store(tmp_path):
    db, asset_id = _visual_database(tmp_path)
    outside = tmp_path / "outside.jpg"
    outside.write_bytes(b"not-allowed")

    # Simulate a compromised asset row; the service must not read arbitrary paths.
    with sqlite3.connect(db) as connection:
        connection.execute(
            "UPDATE assets SET relative_path=? WHERE asset_id=?",
            (outside.as_posix(), asset_id),
        )
        connection.commit()
    service = HealthKnowledgeService(db, vision=_FakeVision())

    result = service.describe_document_image(
        [asset_id], "描述图片", allow_remote_processing=True
    )

    assert result["status"] == "asset_unavailable"
    assert result["limitations"] == [
        f"asset_path_outside_knowledge_store:{asset_id}"
    ]
    service.close()


def test_visual_service_rejects_camera_frame_asset_kind(tmp_path):
    db, asset_id = _visual_database(tmp_path)
    with sqlite3.connect(db) as connection:
        connection.execute(
            "UPDATE assets SET kind='camera_frame' WHERE asset_id=?",
            (asset_id,),
        )
        connection.commit()
    vision = _FakeVision()
    service = HealthKnowledgeService(db, vision=vision)

    result = service.describe_document_image(
        [asset_id], "描述图片", allow_remote_processing=True
    )

    assert result["status"] == "asset_unavailable"
    assert result["limitations"] == [
        f"unsupported_document_asset_kind:{asset_id}"
    ]
    assert vision.calls == []
    service.close()


def test_deterministic_chart_calibration_extracts_quality_gated_target(tmp_path):
    db, asset_id, calibrator = _synthetic_calibration_database(tmp_path)
    with sqlite3.connect(db) as connection:
        image_path = Path(
            connection.execute(
                "SELECT relative_path FROM assets WHERE asset_id=?", (asset_id,)
            ).fetchone()[0]
        )

    result = calibrator.calibrate(
        image_path,
        asset_id=asset_id,
        target_x_values=[5.0],
    )
    score = score_curve_calibration(
        result.model_dump(mode="json"),
        [{"x": 5.0, "y": 50.0}],
        y_absolute_tolerance=1.0,
    )

    assert result.status == "completed"
    assert result.numeric_values_available is True
    assert len(result.x_ticks) == 3
    assert len(result.y_ticks) == 3
    assert result.x_transform is not None and result.x_transform.r_squared > 0.99
    assert result.y_transform is not None and result.y_transform.r_squared > 0.99
    assert result.series[0].target_points[0].y == pytest.approx(50.0, abs=1.0)
    assert score["within_tolerance_rate"] == 1.0


def test_chart_calibration_blocks_numeric_output_when_ticks_are_incomplete(tmp_path):
    db, asset_id, _calibrator = _synthetic_calibration_database(tmp_path)
    with sqlite3.connect(db) as connection:
        image_path = Path(
            connection.execute(
                "SELECT relative_path FROM assets WHERE asset_id=?", (asset_id,)
            ).fetchone()[0]
        )
    incomplete = DeterministicChartCalibrator(
        ocr_reader=lambda _image: [
            _tick_box("0", 100, 420),
            _tick_box("10", 580, 420),
            _tick_box("0", 70, 400),
        ]
    )

    result = incomplete.calibrate(image_path, asset_id=asset_id)

    assert result.status == "unavailable"
    assert result.numeric_values_available is False
    assert result.series == []
    assert "y_axis_requires_three_reliable_numeric_ticks" in result.limitations


def test_chart_calibration_rejects_non_linear_tick_mapping(tmp_path):
    db, asset_id, _calibrator = _synthetic_calibration_database(tmp_path)
    with sqlite3.connect(db) as connection:
        image_path = Path(
            connection.execute(
                "SELECT relative_path FROM assets WHERE asset_id=?", (asset_id,)
            ).fetchone()[0]
        )
    logarithmic_ticks = DeterministicChartCalibrator(
        ocr_reader=lambda _image: [
            _tick_box("0", 100, 420),
            _tick_box("5", 340, 420),
            _tick_box("10", 580, 420),
            _tick_box("1", 70, 400),
            _tick_box("10", 70, 220),
            _tick_box("100", 70, 40),
        ]
    )

    result = logarithmic_ticks.calibrate(image_path, asset_id=asset_id)

    assert result.status == "limited"
    assert result.numeric_values_available is False
    assert result.series == []
    assert "y_axis_fit_quality_insufficient" in result.limitations


def test_chart_calibration_service_caches_completed_result(tmp_path):
    db, asset_id, calibrator = _synthetic_calibration_database(tmp_path)
    service = HealthKnowledgeService(db, chart_calibrator=calibrator)

    first = service.calibrate_chart_coordinates(asset_id, target_x_values=[5.0])
    second = service.calibrate_chart_coordinates(asset_id, target_x_values=[5.0])

    assert first["status"] == "completed"
    assert first["cache_hit"] is False
    assert second["status"] == "completed"
    assert second["cache_hit"] is True
    assert second["series"][0]["target_points"][0]["y"] == pytest.approx(50.0, abs=1.0)
    evaluation = evaluate_curve_calibration(
        service,
        [
            {
                "case_id": "synthetic-linear",
                "asset_id": asset_id,
                "expected_points": [{"x": 5.0, "y": 50.0}],
            }
        ],
        y_absolute_tolerance=1.0,
    )
    assert evaluation["completed_rate"] == 1.0
    assert evaluation["within_tolerance_rate"] == 1.0
    assert evaluation["remote_images_sent"] == 0
    service.close()


def test_openai_compatible_visual_payload_and_structured_chart(monkeypatch, tmp_path):
    monkeypatch.setenv("HDA_VLM_BASE_URL", "https://vlm.example/v1")
    monkeypatch.setenv("HDA_VLM_API_KEY", "test-key")
    monkeypatch.setenv("HDA_VLM_MODEL", "qwen3-vl-2b")
    monkeypatch.setenv("HDA_VISUAL_REMOTE_ENABLED", "1")
    monkeypatch.setenv("HDA_VLM_INPUT_USD_PER_1M", "1")
    monkeypatch.setenv("HDA_VLM_OUTPUT_USD_PER_1M", "2")
    image = tmp_path / "chart.jpg"
    image.write_bytes(b"fake-image")
    captured = {}

    class _Response:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def read(self):
            content = {
                "answer": "总体上升。",
                "visual_description": "折线图。",
                "ocr_text": "时间 心率",
                "chart_structure": {
                    "title": "心率趋势",
                    "chart_type": "line",
                    "x_axis": {"label": "时间", "scale": "time"},
                    "y_axes": [
                        {"label": "心率", "unit": "BPM", "scale": "linear"}
                    ],
                    "series": [],
                    "legend_items": [],
                    "overall_trends": ["上升"],
                },
                "confidence": 0.8,
                "limitations": [],
            }
            return json.dumps(
                {
                    "choices": [{"message": {"content": json.dumps(content)}}],
                    "usage": {
                        "prompt_tokens": 100,
                        "completion_tokens": 50,
                        "total_tokens": 150,
                    },
                }
            ).encode()

    def fake_urlopen(request, timeout):
        captured["body"] = json.loads(request.data.decode("utf-8"))
        captured["timeout"] = timeout
        return _Response()

    monkeypatch.setattr("urllib.request.urlopen", fake_urlopen)
    reasoner = OpenAICompatibleVisionReasoner()

    result = reasoner.analyze(
        [image],
        asset_ids=["asset-1"],
        citations=["source p.1"],
        question="趋势是什么？",
        mode="chart",
        allow_remote_processing=True,
    )

    user_parts = captured["body"]["messages"][1]["content"]
    assert result.status == "completed"
    assert result.chart_structure.y_axes[0].unit == "BPM"
    assert result.usage["total_tokens"] == 150
    assert result.estimated_cost_usd == 0.0002
    assert "precise_curve_values_require_coordinate_calibration" in result.limitations
    assert user_parts[1]["image_url"]["url"].startswith("data:image/jpeg;base64,")


def test_remote_multimodal_image_embedding_supports_text_to_image_search(
    monkeypatch, tmp_path
):
    db, asset_id = _visual_database(tmp_path)
    monkeypatch.setenv("HDA_VISUAL_EMBEDDING_BASE_URL", "https://embed.example/v1")
    monkeypatch.setenv("HDA_VISUAL_EMBEDDING_API_KEY", "embed-key")
    monkeypatch.setenv("HDA_VISUAL_EMBEDDING_MODEL", "clip-test")
    monkeypatch.setenv("HDA_VISUAL_EMBEDDING_REMOTE_ENABLED", "1")
    vector = np.asarray([1.0, 0.0], dtype=np.float32)
    with sqlite3.connect(db) as connection:
        connection.execute(
            """INSERT INTO asset_embeddings(
                   asset_id, embedding_type, model, dimensions, vector
               ) VALUES (?, 'image', 'clip-test', ?, ?)""",
            (asset_id, int(vector.size), vector.tobytes()),
        )
        connection.execute(
            "INSERT OR REPLACE INTO build_metadata(key, value) VALUES (?, ?)",
            ("visual_embedding_model", json.dumps("clip-test")),
        )
        connection.execute(
            "INSERT OR REPLACE INTO build_metadata(key, value) VALUES (?, ?)",
            ("visual_image_vector_count", json.dumps(1)),
        )
        connection.commit()
    captured = {}

    class _Response:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def read(self):
            return json.dumps(
                {"data": [{"embedding": [1.0, 0.0]}]}
            ).encode()

    def fake_urlopen(request, timeout):
        captured["body"] = json.loads(request.data.decode("utf-8"))
        return _Response()

    monkeypatch.setattr("urllib.request.urlopen", fake_urlopen)
    embedder = OpenAICompatibleMultimodalEmbedder()
    assert embedder.available is True
    service = HealthKnowledgeService(db)

    result = service.search_visual(
        "unmatched-visual-concept",
        use_dense=True,
        minimum_score=0.1,
    )

    assert result["retrieval_mode"] == "visual_dense"
    assert result["hits"][0]["asset_id"] == asset_id
    assert captured["body"]["input"][0]["type"] == "text"
    service.close()


def test_visual_agent_uses_search_then_bounded_chart_analysis(
    tmp_path, monkeypatch
):
    monkeypatch.setenv("HDA_MEMORY_DENSE", "0")
    monkeypatch.setenv("HDA_VISUAL_REMOTE_ENABLED", "1")
    db, _asset_id = _visual_database(tmp_path)
    vision = _FakeVision()
    knowledge = HealthKnowledgeService(db, vision=vision)
    repository = AgentRepository(tmp_path / "agent.db")
    tools = HealthDeskTools(repository, knowledge)
    runtime = HealthDeskRuntime(repository, tools)

    result = runtime.run(
        "这张心率变化图表的图例和趋势是什么？",
        thread_id="visual-thread",
    )

    assert "visual_qa" in result.intent.intents
    assert result.context.tool_rounds == 2
    assert "search_visual_knowledge" in result.output.tools_used
    assert "answer_chart_question" in result.output.tools_used
    assert result.output.task_type == "visual_qa"
    assert "步行阶段" in result.output.summary
    assert result.evidence.status == "limited"
    assert "precise_curve_values_require_coordinate_calibration" in result.evidence.limitations
    visual_trace = next(
        item
        for item in result.trace
        if item.get("tool") == "answer_chart_question"
    )
    assert visual_trace["remote_processing_authorized"] is True
    assert visual_trace["visual_processing_status"] == "completed"
    assert visual_trace["visual_model"] == "fake-vlm"

    runtime.close()
    knowledge.close()
    repository.close()


def test_visual_agent_routes_exact_values_to_local_calibration(tmp_path, monkeypatch):
    monkeypatch.setenv("HDA_MEMORY_DENSE", "0")
    db, _asset_id, calibrator = _synthetic_calibration_database(tmp_path)
    knowledge = HealthKnowledgeService(db, chart_calibrator=calibrator)
    repository = AgentRepository(tmp_path / "agent-exact.db")
    tools = HealthDeskTools(repository, knowledge)
    runtime = HealthDeskRuntime(repository, tools)

    result = runtime.run(
        "这张心率变化曲线在 x=5 处的具体数值是多少？",
        thread_id="visual-exact-thread",
    )

    assert result.intent.requires_chart_calibration is True
    assert result.context.tool_rounds == 2
    assert "calibrate_chart_coordinates" in result.output.tools_used
    assert "answer_chart_question" not in result.output.tools_used
    assert result.evidence.status == "sufficient"
    assert "x=5" in result.output.summary
    assert "y=49.9" in result.output.summary
    calibration_trace = next(
        item
        for item in result.trace
        if item.get("tool") == "calibrate_chart_coordinates"
    )
    assert calibration_trace["remote_processing_authorized"] is False
    assert calibration_trace["numeric_values_available"] is True

    runtime.close()
    knowledge.close()
    repository.close()


def test_visual_rag_http_endpoints_are_privacy_explicit(tmp_path, monkeypatch):
    db, asset_id = _visual_database(tmp_path)
    monkeypatch.setenv("HDA_RAG_DB", str(db))
    app = create_app(tmp_path / "agent.db")

    with TestClient(app) as client:
        search = client.post(
            "/api/v1/knowledge/visual/search",
            json={
                "query": "心率变化图表",
                "top_k": 3,
                "use_dense": False,
                "minimum_score": 0.1,
            },
        )
        describe = client.post(
            "/api/v1/knowledge/visual/describe",
            json={
                "asset_ids": [asset_id],
                "question": "这是什么图？",
                "allow_remote_processing": False,
            },
        )
        calibrate = client.post(
            "/api/v1/knowledge/visual/calibrate",
            json={"asset_id": asset_id, "target_x_values": [5.0]},
        )

        assert search.status_code == 200
        assert search.json()["hits"][0]["asset_id"] == asset_id
        assert "不会读取摄像头帧" in search.json()["privacy_notice"]
        assert describe.status_code == 200
        assert describe.json()["status"] == "remote_disabled"
        assert calibrate.status_code == 200
        assert calibrate.json()["status"] == "unavailable"
        assert calibrate.json()["numeric_values_available"] is False


def test_visual_retrieval_and_chart_contract_evaluation_stays_offline(tmp_path):
    db, asset_id = _visual_database(tmp_path)
    service = HealthKnowledgeService(db)

    retrieval = evaluate_visual_retrieval(
        service,
        [
            {
                "case_id": "heart-rate-chart",
                "query": "心率活动变化曲线",
                "relevant_asset_ids": [asset_id],
            }
        ],
        k_values=(1, 3),
        use_dense=False,
        minimum_score=0.1,
    )
    contract = score_chart_contract(
        {
            "chart_structure": {
                "title": "活动与心率",
                "chart_type": "line",
                "x_axis": {"unit": "min"},
                "y_axes": [{"unit": "BPM"}],
                "series": [{"name": "心率", "trend": "variable"}],
                "overall_trends": ["步行阶段上升"],
            }
        },
        {
            "title_contains": "心率",
            "chart_type": "line",
            "x_unit": "min",
            "y_units": ["BPM"],
            "series_names": ["心率"],
            "trend_terms": ["上升"],
        },
    )

    assert retrieval["recall_at_k"] == {"1": 1.0, "3": 1.0}
    assert retrieval["mrr"] == 1.0
    assert retrieval["remote_images_sent"] == 0
    assert contract["score"] == 1.0
    assert contract["exact_curve_values_scored"] is False
    service.close()
