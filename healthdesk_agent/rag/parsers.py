"""Structure-preserving parsers for PDF, HTML, Markdown and plain text."""

from __future__ import annotations

import hashlib
import re
import statistics
import unicodedata
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

from bs4 import BeautifulSoup

from .models import AssetRecord, ParsedPage, SourceRecord


CONTROL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
SPACE_RE = re.compile(r"[ \t\u00a0]+")
BLANK_RE = re.compile(r"\n{3,}")
PARSER_CACHE_VERSION = "pdf-coordinate-reading-order-v3"
REGION_START = "[[RAG_{kind}_START]]"
REGION_END = "[[RAG_{kind}_END]]"
CAPTION_KIND_RE = re.compile(
    r"^(?:(TABLE)\s*\d+|(FIGURE)(?:\s*\d+)?|(表)\s*\d+|(图)\s*\d+)[.\s:]",
    re.I,
)


@dataclass(slots=True)
class _LayoutBlock:
    x0: float
    y0: float
    x1: float
    y1: float
    text: str
    max_font_size: float = 0.0
    bold: bool = False
    kind: str = "text"

    @property
    def width(self) -> float:
        return max(0.0, self.x1 - self.x0)

    @property
    def center_x(self) -> float:
        return (self.x0 + self.x1) / 2

    @property
    def center_y(self) -> float:
        return (self.y0 + self.y1) / 2


@dataclass(slots=True)
class _LayoutRegion:
    kind: str
    bbox: tuple[float, float, float, float]
    caption: str


def normalize_text(value: str) -> str:
    value = unicodedata.normalize("NFKC", value or "")
    value = CONTROL_RE.sub("", value)
    value = value.replace("\r\n", "\n").replace("\r", "\n")
    value = re.sub(r"(?<=[A-Za-z])-\n(?=[a-z])", "", value)
    lines = [SPACE_RE.sub(" ", line).strip() for line in value.splitlines()]
    value = "\n".join(lines)
    value = BLANK_RE.sub("\n\n", value)
    return value.strip()


def _pdf_layout_blocks(page: Any) -> tuple[list[_LayoutBlock], float]:
    """Return positioned text blocks and the page's median body font size."""

    raw = page.get_text("dict", sort=False)
    blocks: list[_LayoutBlock] = []
    font_sizes: list[float] = []
    page_height = float(page.rect.height)
    for raw_block in raw.get("blocks", []):
        if int(raw_block.get("type", 0)) != 0:
            continue
        lines: list[str] = []
        block_sizes: list[float] = []
        is_bold = False
        for line in raw_block.get("lines", []):
            spans = list(line.get("spans", []))
            line_text = "".join(str(span.get("text") or "") for span in spans)
            if line_text.strip():
                lines.append(line_text)
            for span in spans:
                size = float(span.get("size") or 0.0)
                if size > 0:
                    block_sizes.append(size)
                    font_sizes.append(size)
                font = str(span.get("font") or "").lower()
                is_bold = is_bold or "bold" in font or bool(int(span.get("flags") or 0) & 16)
        text = normalize_text("\n".join(lines))
        bbox = raw_block.get("bbox") or ()
        if not text or len(bbox) != 4:
            continue
        x0, y0, x1, y1 = (float(value) for value in bbox)
        # Repeated headers and page furniture are not body evidence.  The
        # document-level header remover remains as a second line of defence.
        if y1 < page_height * 0.065 or y0 > page_height * 0.925:
            continue
        blocks.append(
            _LayoutBlock(
                x0=x0,
                y0=y0,
                x1=x1,
                y1=y1,
                text=text,
                max_font_size=max(block_sizes, default=0.0),
                bold=is_bold,
            )
        )
    return blocks, statistics.median(font_sizes) if font_sizes else 10.0


def _caption_kind(text: str) -> str:
    match = CAPTION_KIND_RE.match(normalize_text(text))
    if not match:
        return ""
    return "table" if match.group(1) or match.group(3) else "figure"


def _detect_layout_regions(page: Any, blocks: list[_LayoutBlock]) -> list[_LayoutRegion]:
    """Detect caption-led table/figure regions, including borderless tables.

    Scientific PDFs often encode tables as positioned text rather than PDF table
    objects.  Captions plus nearby vector rules are more stable signals than a
    table detector alone and also distinguish charts from tables.
    """

    width = float(page.rect.width)
    height = float(page.rect.height)
    midpoint = width / 2
    content_left = width * 0.045
    content_right = width * 0.955
    drawings = list(page.get_drawings())
    regions: list[_LayoutRegion] = []
    for block in blocks:
        kind = _caption_kind(block.text)
        if not kind:
            continue
        full_width = block.width >= width * 0.58 or (
            block.x0 < midpoint - width * 0.16 and block.x1 > midpoint + width * 0.16
        )
        if full_width:
            x0, x1 = content_left, content_right
        elif block.center_x < midpoint:
            x0, x1 = content_left, midpoint - width * 0.012
        else:
            x0, x1 = midpoint + width * 0.012, content_right
        region_width = x1 - x0
        vector_bottom = block.y1
        for drawing in drawings:
            rect = drawing.get("rect")
            if rect is None:
                continue
            dx0, dy0, dx1, dy1 = (float(value) for value in rect)
            overlap = max(0.0, min(x1, dx1) - max(x0, dx0))
            if overlap < min(max(8.0, (dx1 - dx0) * 0.4), region_width * 0.08):
                continue
            if dy0 < block.y0 - 3 or dy0 > height * 0.91:
                continue
            if kind == "table" and drawing.get("fill") is not None:
                continue
            if kind == "table" and (dy1 - dy0) > 3.0:
                continue
            if kind == "table" and (dx1 - dx0) < region_width * 0.20:
                continue
            if kind == "figure" and (dx1 - dx0) < region_width * 0.025:
                continue
            vector_bottom = max(vector_bottom, dy1)
        padding = 58.0 if kind == "figure" else 52.0
        y1 = min(height * 0.92, max(block.y1 + 30.0, vector_bottom + padding))
        regions.append(
            _LayoutRegion(
                kind=kind,
                bbox=(x0, max(height * 0.06, block.y0 - 3.0), x1, y1),
                caption=" ".join(normalize_text(block.text).splitlines())[:500],
            )
        )
    return regions


def _block_in_region(block: _LayoutBlock, region: _LayoutRegion) -> bool:
    x0, y0, x1, y1 = region.bbox
    return x0 <= block.center_x <= x1 and y0 <= block.center_y <= y1


def _format_layout_block(block: _LayoutBlock, body_font_size: float) -> str:
    if block.kind in {"table", "figure"}:
        label = block.kind.upper()
        return f"{REGION_START.format(kind=label)}\n{block.text}\n{REGION_END.format(kind=label)}"
    lines = block.text.splitlines()
    if not lines:
        return ""
    if block.bold and block.max_font_size >= body_font_size * 1.05 and len(lines[0]) <= 160:
        level = (
            "#"
            if block.max_font_size >= max(14.0, body_font_size * 1.35)
            else "##"
        )
        if level == "#" and len(lines) <= 3:
            lines = [" ".join(lines)]
        lines[0] = f"{level} {lines[0]}"
    return "\n".join(lines)


def _extract_coordinate_text(
    page: Any,
) -> tuple[str, str, float, list[_LayoutRegion]]:
    """Build reading order by segmenting columns before sorting by coordinates."""

    blocks, body_font_size = _pdf_layout_blocks(page)
    if not blocks:
        return "", "unknown", 0.0, []
    regions = _detect_layout_regions(page, blocks)
    consumed: set[int] = set()
    nodes: list[_LayoutBlock] = []
    for region in regions:
        selected = [
            (index, block)
            for index, block in enumerate(blocks)
            if index not in consumed and _block_in_region(block, region)
        ]
        if not selected:
            continue
        region.bbox = (
            region.bbox[0],
            region.bbox[1],
            region.bbox[2],
            min(
                float(page.rect.height) * 0.92,
                max(region.bbox[3], max(block.y1 for _index, block in selected) + 3.0),
            ),
        )
        consumed.update(index for index, _block in selected)
        ordered_region = sorted((block for _index, block in selected), key=lambda item: (item.y0, item.x0))
        text = normalize_text("\n".join(block.text for block in ordered_region))
        nodes.append(_LayoutBlock(*region.bbox, text=text, kind=region.kind))
    nodes.extend(block for index, block in enumerate(blocks) if index not in consumed)

    width = float(page.rect.width)
    midpoint = width / 2
    narrow = [block for block in nodes if block.width < width * 0.62]
    left = [block for block in narrow if block.x1 <= midpoint + width * 0.02]
    right = [block for block in narrow if block.x0 >= midpoint - width * 0.02]
    multi_column = len(left) >= 2 and len(right) >= 2
    gutter = min((block.x0 for block in right), default=midpoint) - max(
        (block.x1 for block in left), default=midpoint
    )

    if not multi_column:
        ordered = sorted(nodes, key=lambda item: (item.y0, item.x0))
        confidence = 0.93
        layout_type = "single_column"
    else:
        anchors = sorted(
            [
                block
                for block in nodes
                if block.width >= width * 0.62
                or (block.x0 < midpoint - width * 0.16 and block.x1 > midpoint + width * 0.16)
            ],
            key=lambda item: (item.center_y, item.x0),
        )
        anchor_ids = {id(block) for block in anchors}
        ordinary = [block for block in nodes if id(block) not in anchor_ids]
        ordered = []
        cursor = float("-inf")

        def append_band(band: list[_LayoutBlock]) -> None:
            band_left = sorted(
                [block for block in band if block.center_x < midpoint],
                key=lambda item: (item.y0, item.x0),
            )
            band_right = sorted(
                [block for block in band if block.center_x >= midpoint],
                key=lambda item: (item.y0, item.x0),
            )
            ordered.extend(band_left)
            ordered.extend(band_right)

        for anchor in anchors:
            append_band(
                [block for block in ordinary if cursor <= block.center_y < anchor.center_y]
            )
            ordered.append(anchor)
            cursor = anchor.center_y
        append_band([block for block in ordinary if block.center_y >= cursor])
        confidence = 0.97 if gutter >= width * 0.015 else 0.84
        layout_type = "multi_column"

    text = normalize_text(
        "\n\n".join(
            value
            for value in (_format_layout_block(block, body_font_size) for block in ordered)
            if value
        )
    )
    return text, layout_type, confidence, regions


def _select_pdf_text(
    layout_text: str,
    native_text: str,
    *,
    has_tables: bool,
    language: str,
    coordinate_text: str = "",
    layout_type: str = "single_column",
    reading_order_confidence: float = 0.0,
) -> tuple[str, str]:
    """Select a searchable PDF text stream without breaking numeric facts.

    ``pymupdf4llm`` is retained for detected table pages because its Markdown
    structure is useful to the table chunker.  For ordinary text pages, the
    PDF content stream usually preserves inline values and units more faithfully
    than layout reordering (for example ``25～30 克`` or the ``20-20-20`` rule).
    """

    layout = normalize_text(layout_text)
    native = normalize_text(native_text)
    coordinate = normalize_text(coordinate_text)
    if (
        layout_type == "multi_column"
        and coordinate
        and reading_order_confidence >= 0.8
        and not _looks_garbled(coordinate, language)
    ):
        return coordinate, "pymupdf_coordinate"
    if has_tables or not native:
        return layout, "pymupdf4llm"
    if _looks_garbled(native, language):
        return layout, "pymupdf4llm"
    if not layout or _looks_garbled(layout, language):
        return native, "pymupdf_native"
    # Reject a suspiciously incomplete native stream, but otherwise prefer its
    # content order for paragraph text.  The original PDF remains the audit source.
    if len(native) < max(20, int(len(layout) * 0.55)):
        return layout, "pymupdf4llm"
    return native, "pymupdf_native"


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
        r"(?im)^(表\s*\d+[^\n]{0,300})$",
        r"(?im)^(图\s*\d+[^\n]{0,300})$",
        r"(?im)^((?:Table\s+\d+|Figure(?:\s+\d+)?\.?)[^\n]{0,300})$",
    )
    for pattern in patterns:
        match = re.search(pattern, text)
        if match:
            return normalize_text(match.group(1))
    return ""


def _asset_id(source_id: str, page_number: int, kind: str, suffix: str = "") -> str:
    raw = f"{source_id}:{page_number}:{kind}:{suffix}".encode("utf-8")
    return hashlib.sha1(raw).hexdigest()[:20]


def _bbox_overlap_ratio(
    first: tuple[float, float, float, float],
    second: tuple[float, float, float, float],
) -> float:
    x0 = max(first[0], second[0])
    y0 = max(first[1], second[1])
    x1 = min(first[2], second[2])
    y1 = min(first[3], second[3])
    overlap = max(0.0, x1 - x0) * max(0.0, y1 - y0)
    first_area = max(1.0, (first[2] - first[0]) * (first[3] - first[1]))
    return overlap / first_area


def _save_page_asset(
    page: Any,
    source: SourceRecord,
    page_number: int,
    asset_root: Path,
    kind: str,
    caption: str,
    adjacent_text: str,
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
        adjacent_text=adjacent_text[:4000],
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
        layout_text = str(chunk.get("text") or "")
        native_text = page.get_text("text", sort=False)
        table_meta = list(chunk.get("tables") or [])
        image_meta = list(chunk.get("images") or [])
        graphics_meta = list(chunk.get("graphics") or [])
        coordinate_text, layout_type, reading_order_confidence, layout_regions = (
            _extract_coordinate_text(page)
        )
        table_regions = [region for region in layout_regions if region.kind == "table"]
        figure_regions = [region for region in layout_regions if region.kind == "figure"]
        filtered_table_meta: list[Any] = []
        for table in table_meta:
            bbox = table.get("bbox") if isinstance(table, dict) else None
            if bbox and any(
                _bbox_overlap_ratio(tuple(float(value) for value in bbox), region.bbox) >= 0.5
                for region in figure_regions
            ):
                continue
            filtered_table_meta.append(table)
        detected_table_count = max(len(table_regions), len(filtered_table_meta))
        text, method = _select_pdf_text(
            layout_text,
            native_text,
            has_tables=bool(detected_table_count),
            language=source.language,
            coordinate_text=coordinate_text,
            layout_type=layout_type,
            reading_order_confidence=reading_order_confidence,
        )
        try:
            embedded_image_count = len(page.get_images(full=True))
        except Exception:  # pragma: no cover - defensive for unusual PDF backends
            embedded_image_count = 0
        image_count = max(len(image_meta), embedded_image_count)
        try:
            drawing_count = len(page.get_drawings())
        except Exception:  # pragma: no cover - defensive for unusual PDF backends
            drawing_count = 0
        graphics_count = max(len(graphics_meta), drawing_count)
        use_ocr = enable_ocr and (source.force_ocr or _looks_garbled(text, source.language))
        confidence = None
        warnings: list[str] = []
        if layout_type == "multi_column" and reading_order_confidence < 0.9:
            warnings.append("multi_column_reading_order_low_confidence")
        if use_ocr:
            ocr_text, confidence = ocr.read_page(page)
            if ocr_text:
                text = ocr_text
                method = "rapidocr"
                warnings.append("font_mapping_or_text_quality_triggered_ocr")
            else:
                warnings.append("ocr_returned_no_text")

        caption = _caption_from_text(text)
        saved_table_boxes: list[tuple[float, float, float, float]] = []
        for table_index, region in enumerate(table_regions, start=1):
            rect = fitz.Rect(region.bbox)
            saved_table_boxes.append(region.bbox)
            assets.append(
                _save_page_asset(
                    page,
                    source,
                    page_number,
                    asset_root,
                    "table",
                    region.caption,
                    text,
                    clip=rect,
                    suffix=str(table_index),
                )
            )
        for table_index, table in enumerate(filtered_table_meta, start=len(table_regions) + 1):
            bbox = table.get("bbox") if isinstance(table, dict) else None
            table_bbox = tuple(float(value) for value in bbox) if bbox else ()
            if bbox and not any(
                _bbox_overlap_ratio(table_bbox, saved) >= 0.75 for saved in saved_table_boxes
            ):
                rect = fitz.Rect(bbox)
                assets.append(
                    _save_page_asset(
                        page,
                        source,
                        page_number,
                        asset_root,
                        "table",
                        caption,
                        text,
                        clip=rect,
                        suffix=str(table_index),
                    )
                )
        for figure_index, region in enumerate(figure_regions, start=1):
            assets.append(
                _save_page_asset(
                    page,
                    source,
                    page_number,
                    asset_root,
                    "figure",
                    region.caption,
                    text,
                    clip=fitz.Rect(region.bbox),
                    suffix=str(figure_index),
                )
            )
        informative_figure = (
            page_number > 2
            and len(text) > 100
            and (image_count > 0 or graphics_count >= 10)
            and len(text) < 2800
            and not detected_table_count
            and not figure_regions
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
                    text,
                )
            )
        pages.append(
            ParsedPage(
                source_id=source.source_id,
                page_number=page_number,
                text=text,
                extraction_method=method,
                ocr_confidence=confidence,
                table_count=detected_table_count,
                image_count=image_count,
                graphics_count=graphics_count,
                layout_type=layout_type,
                reading_order_confidence=reading_order_confidence,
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
