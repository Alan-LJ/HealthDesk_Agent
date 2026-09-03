"""Language-aware, structure-preserving parent/child chunking."""

from __future__ import annotations

import hashlib
import math
import re
import unicodedata
from dataclasses import dataclass
from typing import Iterable

from .models import ChunkRecord, ParentRecord, ParsedPage, SourceRecord


HEADING_RE = re.compile(r"^(#{1,6})\s+(.+)$")
SENTENCE_RE = re.compile(r"(?<=[。！？!?；;])|(?<=[.!?])\s+(?=[A-Z0-9])|\n+")
LATIN_TOKEN_RE = re.compile(r"[A-Za-z][A-Za-z0-9_.%+/-]*|\d+(?:\.\d+)?(?:%|°C|bpm|ms|Hz)?", re.I)
CJK_RUN_RE = re.compile(r"[\u3400-\u9fff]+")
REGION_START_RE = re.compile(r"^\[\[RAG_(TABLE|FIGURE)_START\]\]$")
REGION_END_RE = re.compile(r"^\[\[RAG_(TABLE|FIGURE)_END\]\]$")


@dataclass(slots=True)
class _Unit:
    page: int | None
    heading_path: tuple[str, ...]
    kind: str
    text: str


@dataclass(frozen=True, slots=True)
class ChunkingConfig:
    target_estimated_tokens: int = 420
    max_estimated_tokens: int = 600
    overlap_estimated_tokens: int = 55
    parent_estimated_tokens: int = 1500
    tokenizer_split_version: str = "e5-token-aware-v1"


DEFAULT_CHUNKING_CONFIG = ChunkingConfig()


@dataclass(frozen=True, slots=True)
class ChunkDraft:
    source_id: str
    source_ordinal: int
    split_path: tuple[int, ...]
    page_start: int | None
    page_end: int | None
    heading_path: str
    content_type: str
    language: str
    text: str
    repeated_header: str = ""


@dataclass(slots=True)
class ChunkAlignmentResult:
    drafts: list[ChunkDraft]
    original_count: int
    over_limit_count: int
    resplit_count: int
    token_counts: list[int]


def estimate_tokens(text: str) -> int:
    cjk = sum(1 for char in text if "\u3400" <= char <= "\u9fff")
    other = sum(1 for char in text if not char.isspace()) - cjk
    return max(1, cjk + math.ceil(max(0, other) / 4))


def lexicalize(text: str) -> str:
    value = unicodedata.normalize("NFKC", text).lower()
    tokens = LATIN_TOKEN_RE.findall(value)
    for run in CJK_RUN_RE.findall(value):
        tokens.extend(run[index : index + 2] for index in range(max(0, len(run) - 1)))
        if len(run) == 1:
            tokens.append(run)
        tokens.extend(run[index : index + 3] for index in range(max(0, len(run) - 2)))
    return " ".join(tokens[:20000])


def _split_table(lines: list[str], max_tokens: int) -> list[str]:
    if estimate_tokens("\n".join(lines)) <= max_tokens or len(lines) <= 4:
        return ["\n".join(lines)]
    header = lines[:2]
    rows = lines[2:]
    groups: list[str] = []
    current = list(header)
    for row in rows:
        if len(current) > 2 and estimate_tokens("\n".join([*current, row])) > max_tokens:
            groups.append("\n".join(current))
            current = [*header, row]
        else:
            current.append(row)
    if len(current) > 2:
        groups.append("\n".join(current))
    return groups


def _page_units(pages: Iterable[ParsedPage], max_tokens: int) -> list[_Unit]:
    units: list[_Unit] = []
    headings: list[str] = []
    for page in pages:
        if page.table_count and page.extraction_method == "rapidocr" and page.text.strip():
            table_match = re.search(r"(?im)^表\s*\d+[^\n]*", page.text)
            if table_match:
                before = page.text[: table_match.start()].strip()
                if before:
                    units.append(_Unit(page.page_number, tuple(headings), "text", before))
                table_lines = page.text[table_match.start() :].strip().splitlines()
                units.extend(
                    _Unit(page.page_number, tuple(headings), "table", value)
                    for value in _split_table(table_lines, max_tokens)
                )
            else:
                units.append(_Unit(page.page_number, tuple(headings), "table", page.text.strip()))
            continue
        paragraph: list[str] = []
        table: list[str] = []
        region_kind = ""
        region_lines: list[str] = []

        def flush_paragraph() -> None:
            if paragraph:
                text = "\n".join(paragraph).strip()
                if text:
                    units.append(_Unit(page.page_number, tuple(headings), "text", text))
                paragraph.clear()

        def flush_table() -> None:
            if table:
                for value in _split_table(table, max_tokens):
                    units.append(_Unit(page.page_number, tuple(headings), "table", value))
                table.clear()

        def flush_region() -> None:
            nonlocal region_kind
            if not region_kind:
                return
            text = "\n".join(region_lines).strip()
            if text:
                region_title = text.splitlines()[0][:140]
                region_heading = tuple([*headings, region_title])
                if region_kind == "table":
                    units.extend(
                        _Unit(page.page_number, region_heading, "table", value)
                        for value in _split_table(text.splitlines(), max_tokens)
                    )
                else:
                    units.append(_Unit(page.page_number, region_heading, "figure", text))
            region_lines.clear()
            region_kind = ""

        for raw_line in page.text.splitlines():
            line = raw_line.strip()
            start_match = REGION_START_RE.match(line)
            end_match = REGION_END_RE.match(line)
            if start_match:
                flush_table()
                flush_paragraph()
                flush_region()
                region_kind = start_match.group(1).lower()
                continue
            if end_match and region_kind == end_match.group(1).lower():
                flush_region()
                continue
            if region_kind:
                if line:
                    region_lines.append(line)
                continue
            if not line:
                flush_table()
                flush_paragraph()
                continue
            match = HEADING_RE.match(line)
            if match and len(match.group(2)) <= 140:
                flush_table()
                flush_paragraph()
                level = len(match.group(1))
                headings[:] = headings[: level - 1]
                headings.append(match.group(2).strip())
                continue
            if line.startswith("|") and line.endswith("|"):
                flush_paragraph()
                table.append(line)
            else:
                flush_table()
                paragraph.append(line)
        flush_table()
        flush_paragraph()
        flush_region()
    return units


def _split_long(value: str, max_tokens: int) -> list[str]:
    if estimate_tokens(value) <= max_tokens:
        return [value]
    sentences = [part.strip() for part in SENTENCE_RE.split(value) if part.strip()]
    if len(sentences) <= 1:
        approx_chars = max(200, int(len(value) * max_tokens / estimate_tokens(value)))
        return [value[index : index + approx_chars] for index in range(0, len(value), approx_chars)]
    parts: list[str] = []
    current: list[str] = []
    for sentence in sentences:
        candidate = " ".join([*current, sentence])
        if current and estimate_tokens(candidate) > max_tokens:
            parts.append(" ".join(current))
            current = [sentence]
        else:
            current.append(sentence)
    if current:
        parts.append(" ".join(current))
    return parts


def _stable_id(*values: object) -> str:
    raw = "\x1f".join(str(value) for value in values).encode("utf-8")
    return hashlib.sha1(raw).hexdigest()[:24]


def structure_document(
    source: SourceRecord,
    pages: Iterable[ParsedPage],
    *,
    config: ChunkingConfig = DEFAULT_CHUNKING_CONFIG,
) -> list[ChunkDraft]:
    raw_units = _page_units(pages, config.max_estimated_tokens)
    units: list[_Unit] = []
    for unit in raw_units:
        if unit.kind in {"table", "figure"}:
            units.append(unit)
        else:
            units.extend(
                _Unit(unit.page, unit.heading_path, unit.kind, part)
                for part in _split_long(unit.text, config.max_estimated_tokens)
            )

    assembled: list[tuple[list[_Unit], str]] = []
    current: list[_Unit] = []
    for unit in units:
        same_heading = not current or current[-1].heading_path == unit.heading_path
        candidate = "\n\n".join(item.text for item in [*current, unit])
        atomic_region = unit.kind in {"table", "figure"}
        if current and (
            not same_heading
            or atomic_region
            or estimate_tokens(candidate) > config.target_estimated_tokens
        ):
            assembled.append(
                (
                    current,
                    current[0].kind
                    if current and all(item.kind == current[0].kind for item in current)
                    and current[0].kind in {"table", "figure"}
                    else "text",
                )
            )
            overlap: list[_Unit] = []
            if current[-1].kind not in {"table", "figure"} and same_heading and not atomic_region:
                tail = _split_long(
                    current[-1].text,
                    config.overlap_estimated_tokens,
                )[-1]
                if estimate_tokens(tail) <= config.overlap_estimated_tokens * 2:
                    overlap = [_Unit(current[-1].page, current[-1].heading_path, "text", tail)]
            current = overlap
        current.append(unit)
        if atomic_region:
            assembled.append((current, unit.kind))
            current = []
    if current:
        assembled.append((current, "text"))

    drafts: list[ChunkDraft] = []
    for ordinal, (group, kind) in enumerate(assembled):
        text = "\n\n".join(item.text for item in group).strip()
        navigation_only = bool(
            re.fullmatch(
                r"\[?(?:back|return)\s+to\s+(?:the\s+)?(?:main|top|home)[^\n]*",
                re.sub(r"[\]()]+", "", text).strip(),
                flags=re.I,
            )
        )
        if len(text) < 20 or navigation_only:
            continue
        pages_present = [item.page for item in group if item.page is not None]
        heading = " > ".join(group[-1].heading_path)
        lines = text.splitlines()
        repeated_header = "\n".join(lines[:2]) if kind == "table" and len(lines) >= 2 else ""
        drafts.append(
            ChunkDraft(
                source_id=source.source_id,
                source_ordinal=ordinal,
                split_path=(0,),
                page_start=min(pages_present) if pages_present else None,
                page_end=max(pages_present) if pages_present else None,
                heading_path=heading,
                content_type=kind,
                language=source.language,
                text=text,
                repeated_header=repeated_header,
            )
        )
    return drafts


def finalize_document_chunks(
    source: SourceRecord,
    drafts: Iterable[ChunkDraft],
    *,
    config: ChunkingConfig = DEFAULT_CHUNKING_CONFIG,
) -> tuple[list[ParentRecord], list[ChunkRecord]]:
    chunks: list[ChunkRecord] = []
    for ordinal, draft in enumerate(drafts):
        if draft.split_path == (0,):
            chunk_id = _stable_id(
                source.source_id,
                draft.source_ordinal,
                draft.heading_path,
                draft.text,
            )
        else:
            chunk_id = _stable_id(
                source.source_id,
                draft.source_ordinal,
                ".".join(str(value) for value in draft.split_path),
                draft.heading_path,
                draft.text,
            )
        chunks.append(
            ChunkRecord(
                chunk_id=chunk_id,
                parent_id="",
                source_id=source.source_id,
                ordinal=ordinal,
                page_start=draft.page_start,
                page_end=draft.page_end,
                heading_path=draft.heading_path,
                content_type=draft.content_type,
                language=draft.language,
                text=draft.text,
                title_lexical=lexicalize(source.title),
                heading_lexical=lexicalize(draft.heading_path),
                body_lexical=lexicalize(draft.text),
                token_estimate=estimate_tokens(draft.text),
            )
        )

    parents: list[ParentRecord] = []
    parent_group: list[ChunkRecord] = []

    def flush_parent() -> None:
        if not parent_group:
            return
        text = "\n\n".join(item.text for item in parent_group)
        heading = parent_group[-1].heading_path
        parent_id = _stable_id(
            source.source_id,
            "parent",
            parent_group[0].ordinal,
            parent_group[-1].ordinal,
            heading,
            text,
        )
        page_values = [
            page
            for item in parent_group
            for page in (item.page_start, item.page_end)
            if page is not None
        ]
        parents.append(
            ParentRecord(
                parent_id=parent_id,
                source_id=source.source_id,
                heading_path=heading,
                page_start=min(page_values) if page_values else None,
                page_end=max(page_values) if page_values else None,
                text=text,
            )
        )
        for item in parent_group:
            item.parent_id = parent_id
        parent_group.clear()

    for chunk in chunks:
        candidate = "\n\n".join(item.text for item in [*parent_group, chunk])
        if parent_group and (
            parent_group[-1].heading_path != chunk.heading_path
            or estimate_tokens(candidate) > config.parent_estimated_tokens
        ):
            flush_parent()
        parent_group.append(chunk)
    flush_parent()
    return parents, chunks


def chunk_document(
    source: SourceRecord,
    pages: list[ParsedPage],
    *,
    target_tokens: int = 420,
    max_tokens: int = 600,
    overlap_tokens: int = 55,
    parent_tokens: int = 1500,
) -> tuple[list[ParentRecord], list[ChunkRecord]]:
    """Compatibility wrapper for lexical-only and existing callers."""

    config = ChunkingConfig(
        target_estimated_tokens=target_tokens,
        max_estimated_tokens=max_tokens,
        overlap_estimated_tokens=overlap_tokens,
        parent_estimated_tokens=parent_tokens,
    )
    drafts = structure_document(source, pages, config=config)
    return finalize_document_chunks(source, drafts, config=config)
