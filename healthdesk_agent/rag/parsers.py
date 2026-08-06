"""Structure-preserving parsers for PDF, HTML, Markdown and plain text."""

from __future__ import annotations

import hashlib
import re
import statistics
import unicodedata
from collections import Counter
from pathlib import Path
from typing import Any, Callable

from bs4 import BeautifulSoup

from .models import AssetRecord, ParsedPage, SourceRecord


CONTROL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
SPACE_RE = re.compile(r"[ \t\u00a0]+")
BLANK_RE = re.compile(r"\n{3,}")


def normalize_text(value: str) -> str:
    value = unicodedata.normalize("NFKC", value or "")
    value = CONTROL_RE.sub("", value)
    value = value.replace("\r\n", "\n").replace("\r", "\n")
    value = re.sub(r"(?<=[A-Za-z])-\n(?=[a-z])", "", value)
    lines = [SPACE_RE.sub(" ", line).strip() for line in value.splitlines()]
    value = "\n".join(lines)
    value = BLANK_RE.sub("\n\n", value)
    return value.strip()


def _looks_garbled(text: str, language: str) -> bool:
    compact = "".join(char for char in text if not char.isspace())
    if not compact:
        return True
    suspicious = sum(
        1
        for char in compact
        if char == "\ufffd" or unicodedata.category(char) in {"Co", "Cs"}
    )
    if suspicious / len(compact) > 0.01:
        return True
    if language.lower().startswith("zh") and len(compact) > 80:
        cjk = sum(1 for char in compact if "\u4e00" <= char <= "\u9fff")
        letters = sum(1 for char in compact if unicodedata.category(char).startswith("L"))
        return letters > 30 and cjk / max(1, letters) < 0.18
    return False


def _remove_repeated_headers(pages: list[ParsedPage]) -> list[ParsedPage]:
    if len(pages) < 4:
        return pages
    candidates: Counter[str] = Counter()
    per_page: list[list[str]] = []
    for page in pages:
        lines = [line.strip() for line in page.text.splitlines() if line.strip()]
        per_page.append(lines)
        edge = lines[:2] + lines[-2:]
        candidates.update(set(line for line in edge if 2 <= len(line) <= 100))
    threshold = max(3, int(len(pages) * 0.35))
    repeated = {line for line, count in candidates.items() if count >= threshold}
    for page, lines in zip(pages, per_page, strict=True):
        page.text = normalize_text("\n".join(line for line in lines if line not in repeated))
    return pages


class _RapidOcr:
    def __init__(self) -> None:
        self._engine: Any | None = None

    def _load(self) -> Any:
        if self._engine is None:
            from rapidocr_onnxruntime import RapidOCR

            self._engine = RapidOCR()
        return self._engine

    def read_page(self, page: Any, dpi: int = 150) -> tuple[str, float | None]:
        import numpy as np

        pix = page.get_pixmap(dpi=dpi, alpha=False)
        array = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width, pix.n)
        result, _elapsed = self._load()(array)
        if not result:
            return "", None
        items: list[tuple[float, float, float, str]] = []
        scores: list[float] = []
        heights: list[float] = []
        for box, text, score in result:
            xs = [float(point[0]) for point in box]
            ys = [float(point[1]) for point in box]
            height = max(ys) - min(ys)
            heights.append(height)
            items.append((sum(ys) / len(ys), min(xs), height, str(text).strip()))
            scores.append(float(score))
        row_tolerance = max(6.0, statistics.median(heights) * 0.55) if heights else 8.0
        rows: list[list[tuple[float, str]]] = []
        row_y: list[float] = []
        for y, x, _height, text in sorted(items, key=lambda item: (item[0], item[1])):
            if not text:
                continue
            if not row_y or abs(y - row_y[-1]) > row_tolerance:
                rows.append([(x, text)])
                row_y.append(y)
            else:
                rows[-1].append((x, text))
                row_y[-1] = (row_y[-1] + y) / 2
        lines = []
        for row in rows:
            ordered = [text for _x, text in sorted(row)]
            lines.append(" | ".join(ordered) if len(ordered) > 1 else ordered[0])
        return normalize_text("\n".join(lines)), sum(scores) / len(scores) if scores else None


def _caption_from_text(text: str) -> str:
    patterns = (
        r"(?im)^(表\s*\d+[^\n]{0,100})$",
        r"(?im)^(图\s*\d+[^\n]{0,100})$",
        r"(?im)^((?:Table|Figure)\s+\d+[^\n]{0,100})$",
    )
    for pattern in patterns:
        match = re.search(pattern, text)
        if match:
            return normalize_text(match.group(1))
    return ""


def _asset_id(source_id: str, page_number: int, kind: str, suffix: str = "") -> str:
    raw = f"{source_id}:{page_number}:{kind}:{suffix}".encode("utf-8")
    return hashlib.sha1(raw).hexdigest()[:20]


def _save_page_asset(
    page: Any,
    source: SourceRecord,
    page_number: int,
    asset_root: Path,
    kind: str,
    caption: str,
    clip: Any | None = None,
    suffix: str = "",
) -> AssetRecord:
    folder = asset_root / source.source_id
    folder.mkdir(parents=True, exist_ok=True)
    name = f"page-{page_number:04d}-{kind}{('-' + suffix) if suffix else ''}.jpg"
    target = folder / name
    pix = page.get_pixmap(dpi=150, alpha=False, clip=clip)
    pix.pil_save(target, format="JPEG", quality=78)
    asset_id = _asset_id(source.source_id, page_number, kind, suffix)
    bbox = "" if clip is None else f"[{clip.x0:.2f},{clip.y0:.2f},{clip.x1:.2f},{clip.y1:.2f}]"
    return AssetRecord(
        asset_id=asset_id,
        source_id=source.source_id,
        page_number=page_number,
        kind=kind,
        relative_path=target.as_posix(),
        caption=caption,
        bbox_json=bbox,
    )


def parse_pdf(
    source: SourceRecord,
    asset_root: Path,
    *,
    enable_ocr: bool = True,
    progress: Callable[[str], None] | None = None,
) -> tuple[list[ParsedPage], list[AssetRecord]]:
    import pymupdf as fitz
    import pymupdf4llm

    progress = progress or (lambda _message: None)
    doc = fitz.open(source.path)
    try:
        extracted = pymupdf4llm.to_markdown(
            doc,
            page_chunks=True,
            write_images=False,
            show_progress=False,
            table_strategy="lines_strict",
        )
    except Exception as exc:  # pragma: no cover - defensive fallback for unusual PDFs
        progress(f"  layout extraction fallback: {exc}")
        extracted = [
            {
                "text": page.get_text("text"),
                "tables": [],
                "images": [],
                "graphics": [],
                "metadata": {"page": index + 1},
            }
            for index, page in enumerate(doc)
        ]

    ocr = _RapidOcr()
    pages: list[ParsedPage] = []
    assets: list[AssetRecord] = []
    for index, page in enumerate(doc):
        chunk = extracted[index] if index < len(extracted) else {}
        page_number = index + 1
        text = normalize_text(str(chunk.get("text") or page.get_text("text")))
        table_meta = list(chunk.get("tables") or [])
        image_meta = list(chunk.get("images") or [])
        graphics_meta = list(chunk.get("graphics") or [])
        use_ocr = enable_ocr and (source.force_ocr or _looks_garbled(text, source.language))
        method = "pymupdf4llm"
        confidence = None
        warnings: list[str] = []
        if use_ocr:
            ocr_text, confidence = ocr.read_page(page)
            if ocr_text:
                text = ocr_text
                method = "rapidocr"
                warnings.append("font_mapping_or_text_quality_triggered_ocr")
            else:
                warnings.append("ocr_returned_no_text")

        caption = _caption_from_text(text)
        for table_index, table in enumerate(table_meta, start=1):
            bbox = table.get("bbox") if isinstance(table, dict) else None
            if bbox:
                rect = fitz.Rect(bbox)
                assets.append(
                    _save_page_asset(
                        page,
                        source,
                        page_number,
                        asset_root,
                        "table",
                        caption,
                        clip=rect,
                        suffix=str(table_index),
                    )
                )
        informative_figure = (
            page_number > 2
            and len(text) > 100
            and (len(image_meta) > 0 or len(graphics_meta) >= 10)
            and len(text) < 2800
            and not table_meta
        )
        if informative_figure and sum(1 for item in assets if item.source_id == source.source_id) < 40:
            assets.append(
                _save_page_asset(
                    page,
                    source,
                    page_number,
                    asset_root,
                    "figure-page",
                    caption,
                )
            )
        pages.append(
            ParsedPage(
                source_id=source.source_id,
                page_number=page_number,
                text=text,
                extraction_method=method,
                ocr_confidence=confidence,
                table_count=len(table_meta),
                image_count=len(image_meta),
                graphics_count=len(graphics_meta),
                warnings=warnings,
            )
        )
        if page_number % 10 == 0 or page_number == len(doc):
            progress(f"  parsed {page_number}/{len(doc)} pages")
    doc.close()
    return _remove_repeated_headers(pages), assets


def _html_table(table: Any) -> str:
    rows: list[list[str]] = []
    for tr in table.find_all("tr"):
        cells = [normalize_text(cell.get_text(" ", strip=True)) for cell in tr.find_all(["th", "td"])]
        if cells:
            rows.append(cells)
    if not rows:
        return ""
    width = max(len(row) for row in rows)
    rows = [row + [""] * (width - len(row)) for row in rows]
    header = rows[0]
    lines = ["| " + " | ".join(header) + " |", "| " + " | ".join(["---"] * width) + " |"]
    lines.extend("| " + " | ".join(row) + " |" for row in rows[1:])
    return "\n".join(lines)


def parse_html(source: SourceRecord) -> tuple[list[ParsedPage], list[AssetRecord]]:
    raw = source.path.read_text(encoding="utf-8", errors="replace")
    soup = BeautifulSoup(raw, "lxml")
    for tag in soup(["script", "style", "noscript", "svg", "nav", "footer", "form", "aside"]):
        tag.decompose()
    root = soup.find("main") or soup.find("article") or soup.find(attrs={"role": "main"}) or soup.body or soup
    noisy = re.compile(r"cookie|breadcrumb|social|share|newsletter|advert|menu|navigation", re.I)
    for tag in list(root.find_all(class_=noisy)):
        tag.decompose()
    blocks: list[str] = []
    for element in root.find_all(["h1", "h2", "h3", "h4", "h5", "h6", "p", "li", "table"]):
        if element.find_parent("table") and element.name != "table":
            continue
        if element.name == "table":
            text = _html_table(element)
        else:
            text = normalize_text(element.get_text(" ", strip=True))
            if element.name.startswith("h") and text:
                text = f"{'#' * int(element.name[1])} {text}"
            elif element.name == "li" and text:
                text = f"- {text}"
        if text and (not blocks or blocks[-1] != text):
            blocks.append(text)
    text = normalize_text("\n\n".join(blocks))
    return [ParsedPage(source.source_id, None, text, "beautifulsoup")], []


def parse_text(source: SourceRecord) -> tuple[list[ParsedPage], list[AssetRecord]]:
    text = normalize_text(source.path.read_text(encoding="utf-8", errors="replace"))
    method = "markdown" if source.path.suffix.lower() == ".md" else "plain_text"
    return [ParsedPage(source.source_id, None, text, method)], []


def parse_source(
    source: SourceRecord,
    asset_root: Path,
    *,
    enable_ocr: bool = True,
    progress: Callable[[str], None] | None = None,
) -> tuple[list[ParsedPage], list[AssetRecord]]:
    suffix = source.path.suffix.lower()
    if suffix == ".pdf":
        return parse_pdf(source, asset_root, enable_ocr=enable_ocr, progress=progress)
    if suffix in {".html", ".htm"}:
        return parse_html(source)
    return parse_text(source)
