from __future__ import annotations

from datetime import datetime, timezone

from healthdesk_agent.mcp.models import McpRawResult, McpToolBinding
from healthdesk_agent.mcp.normalization import McpResultNormalizer


def _binding(capability: str, profile: str) -> McpToolBinding:
    return McpToolBinding(
        remote_name="remote",
        local_name="local_tool",
        capability=capability,
        output_profile=profile,
        reviewed_server_version="1.0.0",
    )


def test_search_normalization_keeps_bounded_http_sources():
    raw = McpRawResult(
        server_id="search",
        server_name="Search",
        remote_tool_name="search",
        structured_content={
            "results": [
                {"title": "One", "description": "A" * 2000, "url": "https://example.com/a"},
                {"title": "Duplicate", "description": "B", "url": "https://example.com/a"},
                {"title": "Unsafe", "description": "C", "url": "file:///tmp/a"},
            ]
        },
        content=[{"type": "image", "data": "base64"}],
    )

    result = McpResultNormalizer(2000).normalize(
        raw, _binding("web_search", "web_search_v1")
    )

    assert len(result.data["results"]) == 1
    assert result.sources == ["https://example.com/a"]
    assert len(result.data["results"][0]["snippet"]) <= 1200
    assert "ignored_image_content" in result.limitations


def test_bocha_labeled_text_is_normalized_with_source_and_published_date():
    raw = McpRawResult(
        server_id="bocha_search",
        server_name="Bocha Search",
        server_version="1.6.0",
        remote_tool_name="bocha_web_search",
        content=[
            {
                "type": "text",
                "text": (
                    "Title: 西安公开新闻\n"
                    "URL: https://news.example.cn/xian\n"
                    "Description: 第一条中文摘要。\n"
                    "Published date: 2026-09-02\n"
                    "Site name: 示例新闻\n\n"
                    "Title: 重复结果\n"
                    "URL: https://news.example.cn/xian\n"
                    "Description: 不应重复。\n"
                    "Published date: 2026-09-01\n"
                    "Site name: 重复站点\n\n"
                    "Title: 非网页协议\n"
                    "URL: file:///tmp/private\n"
                    "Description: 不应进入结果。\n"
                    "Published date: 2026-09-01\n"
                    "Site name: 本地文件"
                ),
            }
        ],
    )

    called_at = datetime(2026, 9, 2, 8, 30, tzinfo=timezone.utc)
    result = McpResultNormalizer().normalize(
        raw,
        _binding("web_search", "web_search_v1"),
        called_at=called_at,
    )

    assert result.data["provider"] == "Bocha Search"
    assert result.data["results"] == [
        {
            "title": "西安公开新闻",
            "snippet": "第一条中文摘要。",
            "url": "https://news.example.cn/xian",
            "source": "示例新闻",
            "published_at": "2026-09-02",
        }
    ]
    assert result.sources == ["https://news.example.cn/xian"]
    assert result.retrieved_at == called_at


def test_structured_search_aliases_take_priority_over_labeled_text():
    raw = McpRawResult(
        server_id="search",
        server_name="Search",
        remote_tool_name="search",
        structured_content={
            "results": [
                {
                    "title": "Structured",
                    "summary": "Structured summary",
                    "url": "https://example.com/structured",
                    "siteName": "Example Site",
                    "datePublished": "2026-09-02T08:00:00Z",
                }
            ]
        },
        content=[
            {
                "type": "text",
                "text": (
                    "Title: Text\n"
                    "URL: https://example.com/text\n"
                    "Description: Text summary\n"
                    "Site name: Text Site"
                ),
            }
        ],
    )

    result = McpResultNormalizer().normalize(
        raw,
        _binding("web_search", "web_search_v1"),
    )

    assert result.data["results"][0] == {
        "title": "Structured",
        "snippet": "Structured summary",
        "url": "https://example.com/structured",
        "source": "Example Site",
        "published_at": "2026-09-02T08:00:00Z",
    }
    assert result.data["results"][1]["title"] == "Text"


def test_bocha_labeled_results_keep_at_most_ten_unique_links():
    text = "\n\n".join(
        (
            f"Title: 结果 {index}\n"
            f"URL: https://example.com/result-{index}\n"
            f"Description: 摘要 {index}\n"
            f"Published date: 2026-09-02\n"
            f"Site name: 示例站点"
        )
        for index in range(50)
    )
    raw = McpRawResult(
        server_id="bocha_search",
        server_name="Bocha Search",
        remote_tool_name="bocha_web_search",
        content=[{"type": "text", "text": text}],
    )

    result = McpResultNormalizer().normalize(
        raw,
        _binding("web_search", "web_search_v1"),
    )

    assert len(result.data["results"]) == 10
    assert len(result.sources) == 10


def test_unlabeled_search_text_uses_url_fallback():
    raw = McpRawResult(
        server_id="search",
        server_name="Search",
        remote_tool_name="search",
        content=[
            {
                "type": "text",
                "text": "公开资料位于 https://example.com/public ，可供查阅。",
            }
        ],
    )

    result = McpResultNormalizer().normalize(
        raw,
        _binding("web_search", "web_search_v1"),
    )

    assert result.sources == ["https://example.com/public"]
    assert result.data["results"][0]["title"] == "example.com"


def test_weather_normalization_marks_outdoor_scope_and_missing_fields():
    raw = McpRawResult(
        server_id="weather",
        server_name="Weather",
        remote_tool_name="get_weather_summary",
        structured_content={
            "location": "西安市",
            "condition": "晴",
            "temperature_c": 27,
            "source_url": "https://open-meteo.com/",
        },
    )

    result = McpResultNormalizer().normalize(raw, _binding("weather", "weather_v1"))

    assert result.data["data_scope"] == "outdoor_weather"
    assert result.data["location"] == "西安市"
    assert result.data["temperature"] == 27
    assert "weather_humidity_missing" in result.limitations
    assert result.sources == ["https://open-meteo.com/"]


def test_weather_markdown_is_reduced_to_structured_concise_evidence():
    raw_text = """# Weather Summary
**Location:** Xi'an, Shaanxi, China
**Time:** 2026-09-03 12:15
**Conditions:** Clear sky
**Temperature:** 29°C
**Today's Range:** High 31°C / Low 21°C
**Humidity:** 32%
**Wind:** 10 km/h, gusting to 32 km/h
## 9月3日
**Precipitation Chance:** 0%
**UV Index:** 7.4
---
Weather alerts are not yet available for China.
"""
    raw = McpRawResult(
        server_id="weather",
        server_name="weather-mcp",
        remote_tool_name="get_weather_summary",
        content=[{"type": "text", "text": raw_text}],
    )

    result = McpResultNormalizer().normalize(
        raw, _binding("weather", "weather_v1")
    )

    assert result.data["location"] == "Xi'an, Shaanxi, China"
    assert result.data["temperature"] == "29°C"
    assert result.data["humidity"] == "32%"
    assert result.data["precipitation_chance"] == "0%"
    assert result.data["uv_index"] == "7.4"
    assert result.data["summary"].startswith("晴；当前温度 29°C")
    assert "# Weather Summary" not in result.data["summary"]
    assert len(result.data["summary"]) < 300


def test_generic_normalization_limits_depth_and_binary_content():
    nested = {"value": "x" * 10_000}
    for _ in range(10):
        nested = {"nested": nested}
    raw = McpRawResult(
        server_id="generic",
        server_name="Generic",
        remote_tool_name="read",
        structured_content=nested,
        content=[{"type": "audio", "data": "secret"}, {"type": "unknown", "value": 1}],
    )

    result = McpResultNormalizer(1000).normalize(
        raw, _binding("generic_read_only", "generic_json_v1")
    )

    assert "ignored_audio_content" in result.limitations
    assert "ignored_unknown_content" in result.limitations
    assert "external_result_truncated" in result.limitations
    assert "secret" not in result.model_dump_json()
