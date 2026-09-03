"""Normalize untrusted MCP results into bounded public evidence."""

from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from typing import Any, Iterable
from urllib.parse import urlsplit, urlunsplit

from .models import McpRawResult, McpToolBinding, NormalizedExternalResult


_URL_RE = re.compile(r"https?://[^\s)\]}>\"']+", re.IGNORECASE)
_NUMBER_RE = re.compile(r"[-+]?\d+(?:\.\d+)?")
_SEARCH_FIELD_RE = re.compile(
    r"^\s*(Title|URL|Description|Published date|Site name)\s*:\s*(.*)$",
    re.IGNORECASE,
)


def _as_plain(value: Any) -> Any:
    if hasattr(value, "model_dump"):
        return value.model_dump(mode="json")
    if isinstance(value, dict):
        return {str(key): _as_plain(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_as_plain(item) for item in value]
    return value


def _valid_http_url(value: Any) -> str | None:
    candidate = str(value or "").strip().rstrip(".,;，。；")
    try:
        parsed = urlsplit(candidate)
    except ValueError:
        return None
    if parsed.scheme.lower() not in {"http", "https"} or not parsed.hostname:
        return None
    return urlunsplit(
        (parsed.scheme.lower(), parsed.netloc.lower(), parsed.path, parsed.query, "")
    )


class _Budget:
    def __init__(self, remaining: int) -> None:
        self.remaining = max(0, int(remaining))
        self.truncated = False

    def take(self, value: str, maximum: int) -> str:
        limit = max(0, min(maximum, self.remaining))
        text = str(value)
        if len(text) > limit:
            text = text[:limit].rstrip()
            if limit >= 1:
                text = text[:-1].rstrip() + "…" if len(text) == limit else text
            self.truncated = True
        self.remaining = max(0, self.remaining - len(text))
        return text


class McpResultNormalizer:
    def __init__(self, max_chars: int = 12_000) -> None:
        self.max_chars = max(1_000, min(int(max_chars), 30_000))

    def normalize(
        self,
        raw: McpRawResult,
        binding: McpToolBinding,
        called_at: datetime | None = None,
    ) -> NormalizedExternalResult:
        retrieved_at = called_at or datetime.now(timezone.utc)
        payload, text_values, limitations = self._extract(raw)
        if raw.is_error:
            limitations.append("mcp_tool_returned_error")
        if binding.output_profile == "web_search_v1":
            data, sources, extra = self._normalize_search(
                payload, text_values, raw, retrieved_at
            )
            kind = "web_search"
        elif binding.output_profile == "weather_v1":
            data, sources, extra = self._normalize_weather(
                payload, text_values, raw, retrieved_at
            )
            kind = "weather"
        else:
            data, sources, extra = self._normalize_generic(payload, text_values, raw)
            kind = "generic"
        limitations.extend(extra)
        return NormalizedExternalResult(
            kind=kind,
            data=data,
            sources=list(dict.fromkeys(sources))[:20],
            retrieved_at=retrieved_at,
            limitations=list(dict.fromkeys(limitations))[:20],
        )

    def _extract(self, raw: McpRawResult) -> tuple[Any, list[str], list[str]]:
        payload = _as_plain(raw.structured_content)
        text_values: list[str] = []
        limitations: list[str] = []
        for item in raw.content[:200]:
            value = _as_plain(item)
            if not isinstance(value, dict):
                limitations.append("unsupported_mcp_content")
                continue
            kind = str(value.get("type") or "").lower()
            if kind == "text":
                text = str(value.get("text") or "").strip()
                if text:
                    text_values.append(text)
            elif kind in {"image", "audio", "resource", "resource_link", "blob"}:
                limitations.append(f"ignored_{kind}_content")
            else:
                limitations.append("ignored_unknown_content")
        if payload is None and text_values:
            for text in text_values:
                try:
                    payload = json.loads(text)
                    break
                except (json.JSONDecodeError, TypeError):
                    continue
        return payload, text_values, limitations

    @staticmethod
    def _walk_dicts(value: Any, *, depth: int = 0) -> Iterable[dict[str, Any]]:
        if depth > 7:
            return
        if isinstance(value, dict):
            yield value
            for item in value.values():
                yield from McpResultNormalizer._walk_dicts(item, depth=depth + 1)
        elif isinstance(value, list):
            for item in value[:200]:
                yield from McpResultNormalizer._walk_dicts(item, depth=depth + 1)

    def _normalize_search(
        self,
        payload: Any,
        texts: list[str],
        raw: McpRawResult,
        retrieved_at: datetime,
    ) -> tuple[dict[str, Any], list[str], list[str]]:
        budget = _Budget(self.max_chars)
        results: list[dict[str, Any]] = []
        sources: list[str] = []
        seen: set[str] = set()

        def add_result(item: dict[str, Any]) -> bool:
            profile = item.get("profile")
            profile_url = profile.get("url") if isinstance(profile, dict) else None
            url = _valid_http_url(item.get("url") or item.get("link") or profile_url)
            if not url or url in seen or len(results) >= 10 or budget.remaining <= 0:
                return False
            seen.add(url)
            title = str(item.get("title") or item.get("name") or urlsplit(url).netloc)
            snippet = str(
                item.get("description")
                or item.get("summary")
                or item.get("snippet")
                or item.get("text")
                or item.get("content")
                or ""
            )
            source_name = str(
                item.get("source")
                or item.get("site_name")
                or item.get("siteName")
                or urlsplit(url).netloc
            )
            published_at = (
                item.get("published_at")
                or item.get("publishedAt")
                or item.get("datePublished")
                or item.get("published_date")
                or item.get("age")
            )
            normalized = {
                "title": budget.take(title, 300),
                "snippet": budget.take(snippet, 1200),
                "url": url,
                "source": budget.take(source_name, 160),
            }
            if published_at is not None and published_at != "":
                normalized["published_at"] = budget.take(str(published_at), 160)
            results.append(normalized)
            sources.append(url)
            return True

        for item in self._walk_dicts(payload):
            add_result(item)
            if len(results) >= 10 or budget.remaining <= 0:
                break
        if len(results) < 10 and budget.remaining > 0:
            for text in texts:
                for item in self._parse_labeled_search_results(text):
                    add_result(item)
                    if len(results) >= 10 or budget.remaining <= 0:
                        break
                if len(results) >= 10 or budget.remaining <= 0:
                    break
        if not results:
            for text in texts:
                for candidate in _URL_RE.findall(text):
                    url = _valid_http_url(candidate)
                    if not url or url in seen:
                        continue
                    seen.add(url)
                    results.append(
                        {
                            "title": urlsplit(url).netloc,
                            "snippet": budget.take(text, 1200),
                            "url": url,
                            "source": urlsplit(url).netloc,
                        }
                    )
                    sources.append(url)
                    if len(results) >= 10:
                        break
                if len(results) >= 10:
                    break
        limitations = []
        if budget.truncated:
            limitations.append("external_result_truncated")
        if not results:
            limitations.append("search_results_without_valid_links")
        return (
            {
                "kind": "web_search",
                "results": results,
                "provider": raw.server_name,
                "retrieved_at": retrieved_at.isoformat(),
            },
            sources,
            limitations,
        )

    @staticmethod
    def _parse_labeled_search_results(text: str) -> list[dict[str, Any]]:
        field_names = {
            "title": "title",
            "url": "url",
            "description": "description",
            "published date": "published_at",
            "site name": "site_name",
        }
        records: list[dict[str, Any]] = []
        current: dict[str, Any] = {}
        active_field: str | None = None

        def finish() -> None:
            nonlocal current, active_field
            if current:
                records.append(current)
            current = {}
            active_field = None

        for line in str(text).splitlines()[:2000]:
            match = _SEARCH_FIELD_RE.match(line)
            if match:
                field = field_names[match.group(1).casefold()]
                if field == "title" and current:
                    finish()
                current[field] = match.group(2).strip()
                active_field = field
                continue
            stripped = line.strip()
            if not stripped:
                if current.get("url"):
                    finish()
                continue
            if active_field == "description":
                current["description"] = (
                    f"{current.get('description', '')}\n{stripped}"
                ).strip()
        finish()
        return records[:50]

    def _normalize_weather(
        self,
        payload: Any,
        texts: list[str],
        raw: McpRawResult,
        retrieved_at: datetime,
    ) -> tuple[dict[str, Any], list[str], list[str]]:
        budget = _Budget(self.max_chars)
        flat = self._flatten_weather(payload)
        combined_text = "\n".join(texts)
        location = self._first(flat, "location", "resolved_location", "city", "place")
        if not location:
            location = self._weather_text_value(combined_text, "Location", "地点")
        if not location:
            match = re.search(r"(?:Location|地点)\s*[:：]\s*([^\n]+)", combined_text, re.I)
            location = match.group(1).strip() if match else None
        temperature = self._first(flat, "temperature", "temperature_c", "temp", "current_temperature")
        humidity = self._first(flat, "humidity", "relative_humidity", "humidity_percent")
        wind = self._first(flat, "wind", "wind_speed", "windspeed")
        condition = self._first(flat, "condition", "weather", "summary", "short_forecast")
        temperature = temperature or self._weather_text_value(combined_text, "Temperature")
        humidity = humidity or self._weather_text_value(combined_text, "Humidity")
        wind = wind or self._weather_text_value(combined_text, "Wind")
        condition = condition or self._weather_text_value(
            combined_text, "Conditions", "Condition"
        )
        daily_range = self._weather_text_value(combined_text, "Today's Range")
        precipitation = self._weather_text_value(
            combined_text, "Precipitation Chance"
        )
        uv_index = self._weather_text_value(combined_text, "UV Index")
        sources: list[str] = []
        for value in self._all_strings(payload) + texts:
            for candidate in _URL_RE.findall(value):
                url = _valid_http_url(candidate)
                if url:
                    sources.append(url)
        if not sources:
            sources.append(f"mcp:{raw.server_name}/{raw.remote_tool_name}")
        summary_parts = []
        if condition:
            summary_parts.append(self._translate_weather_condition(str(condition)))
        if temperature:
            summary_parts.append(f"当前温度 {self._normalize_scalar(temperature)}")
        if daily_range:
            summary_parts.append(f"今日温度范围 {daily_range}")
        if humidity:
            summary_parts.append(f"湿度 {self._normalize_scalar(humidity)}")
        if wind:
            summary_parts.append(f"风况 {self._normalize_scalar(wind)}")
        if precipitation:
            summary_parts.append(f"降水概率 {precipitation}")
        if uv_index:
            summary_parts.append(f"紫外线指数 {uv_index}")
        summary = budget.take("；".join(summary_parts), 1200)
        if not summary:
            summary = budget.take(self._weather_text_digest(combined_text), 1200)
        forecast = (
            self._bounded(payload, budget, depth=0)
            if payload is not None
            else {"digest": budget.take(self._weather_text_digest(combined_text), 2400)}
        )
        data = {
            "kind": "weather",
            "data_scope": "outdoor_weather",
            "location": budget.take(str(location or ""), 240) or None,
            "summary": summary,
            "temperature": self._normalize_scalar(temperature),
            "humidity": self._normalize_scalar(humidity),
            "wind": self._normalize_scalar(wind),
            "precipitation_chance": self._normalize_scalar(precipitation),
            "uv_index": self._normalize_scalar(uv_index),
            "forecast": forecast,
            "provider": raw.server_name,
            "retrieved_at": retrieved_at.isoformat(),
        }
        limitations: list[str] = []
        for field in ("location", "temperature", "humidity", "wind"):
            if data[field] in {None, ""}:
                limitations.append(f"weather_{field}_missing")
        if budget.truncated:
            limitations.append("external_result_truncated")
        return data, list(dict.fromkeys(sources)), limitations

    @staticmethod
    def _weather_text_value(text: str, *labels: str) -> str | None:
        if not text or not labels:
            return None
        alternatives = "|".join(re.escape(label) for label in labels)
        match = re.search(
            rf"\*\*(?:{alternatives}):\*\*\s*([^\r\n]+)",
            text,
            flags=re.I,
        )
        return match.group(1).strip() if match else None

    @staticmethod
    def _weather_text_digest(text: str) -> str:
        labels = (
            "Time",
            "Conditions",
            "Temperature",
            "Today's Range",
            "Feels Like",
            "Humidity",
            "Wind",
            "Precipitation Chance",
            "UV Index",
            "Sunrise",
            "Sunset",
        )
        kept: list[str] = []
        for raw_line in str(text).splitlines()[:500]:
            line = raw_line.strip()
            if re.match(r"^##\s+", line) or any(
                line.lower().startswith(f"**{label.lower()}:") for label in labels
            ):
                kept.append(line)
        return "\n".join(kept)[:3000]

    @staticmethod
    def _translate_weather_condition(value: str) -> str:
        translations = {
            "clear sky": "晴",
            "mainly clear": "晴间多云",
            "partly cloudy": "多云",
            "overcast": "阴",
            "fog": "有雾",
            "drizzle": "毛毛雨",
            "rain": "有雨",
            "snow": "有雪",
            "thunderstorm": "雷暴",
        }
        normalized = value.strip().casefold()
        return translations.get(normalized, value.strip())

    def _normalize_generic(
        self,
        payload: Any,
        texts: list[str],
        raw: McpRawResult,
    ) -> tuple[dict[str, Any], list[str], list[str]]:
        budget = _Budget(self.max_chars)
        value = payload if payload is not None else {"text": "\n".join(texts)}
        bounded = self._bounded(value, budget, depth=0)
        sources: list[str] = []
        for text in self._all_strings(bounded):
            for candidate in _URL_RE.findall(text):
                url = _valid_http_url(candidate)
                if url:
                    sources.append(url)
        limitations = ["external_result_truncated"] if budget.truncated else []
        return {
            "kind": "generic",
            "result": bounded,
            "provider": raw.server_name,
        }, list(dict.fromkeys(sources)), limitations

    def _bounded(self, value: Any, budget: _Budget, *, depth: int) -> Any:
        if budget.remaining <= 0:
            budget.truncated = True
            return "[truncated]"
        if depth > 7:
            budget.truncated = True
            return "[depth_limited]"
        if isinstance(value, dict):
            output: dict[str, Any] = {}
            for key, item in list(value.items())[:80]:
                if budget.remaining <= 0:
                    break
                output[budget.take(str(key), 120)] = self._bounded(item, budget, depth=depth + 1)
            if len(value) > 80:
                budget.truncated = True
            return output
        if isinstance(value, list):
            if len(value) > 80:
                budget.truncated = True
            return [self._bounded(item, budget, depth=depth + 1) for item in value[:80]]
        if isinstance(value, str):
            return budget.take(value, 2000)
        if isinstance(value, (int, float, bool)) or value is None:
            return value
        return budget.take(str(value), 500)

    @staticmethod
    def _flatten_weather(value: Any, prefix: str = "", depth: int = 0) -> dict[str, Any]:
        if depth > 6:
            return {}
        output: dict[str, Any] = {}
        if isinstance(value, dict):
            for key, item in value.items():
                normalized = str(key).lower().replace("-", "_")
                output.setdefault(normalized, item)
                output.update(McpResultNormalizer._flatten_weather(item, normalized, depth + 1))
        elif isinstance(value, list):
            for item in value[:20]:
                output.update(McpResultNormalizer._flatten_weather(item, prefix, depth + 1))
        return output

    @staticmethod
    def _first(values: dict[str, Any], *keys: str) -> Any:
        for key in keys:
            value = values.get(key)
            if value is not None and value != "" and value != [] and value != {}:
                return value
        return None

    @staticmethod
    def _normalize_scalar(value: Any) -> Any:
        if isinstance(value, (int, float)):
            return value
        if isinstance(value, dict):
            amount = value.get("value") or value.get("amount")
            unit = value.get("unit") or value.get("units")
            if amount is not None:
                return {"value": amount, "unit": unit}
        if value is None:
            return None
        text = str(value).strip()
        return text[:240] if text else None

    @staticmethod
    def _all_strings(value: Any, depth: int = 0) -> list[str]:
        if depth > 7:
            return []
        if isinstance(value, str):
            return [value]
        if isinstance(value, dict):
            result: list[str] = []
            for item in list(value.values())[:100]:
                result.extend(McpResultNormalizer._all_strings(item, depth + 1))
            return result
        if isinstance(value, list):
            result = []
            for item in value[:100]:
                result.extend(McpResultNormalizer._all_strings(item, depth + 1))
            return result
        return []
