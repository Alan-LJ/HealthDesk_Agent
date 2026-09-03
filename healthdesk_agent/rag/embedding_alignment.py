"""Tokenizer-aware alignment between structural chunks and model inputs."""

from __future__ import annotations

import hashlib
import re
import unicodedata
from dataclasses import replace
from typing import Callable, Iterable, Sequence

from .chunking import (
    ChunkAlignmentResult,
    ChunkDraft,
    ChunkingConfig,
    DEFAULT_CHUNKING_CONFIG,
)
from .embeddings import FastEmbedder
from .models import AssetEmbeddingSegment, AssetRecord, SourceRecord


PARAGRAPH_SPLIT_RE = re.compile(r"\n\s*\n+")
SENTENCE_SPLIT_RE = re.compile(r"(?<=[。！？!?；;])|(?<=[.!?])\s+(?=[A-Z0-9])|\n+")
BOUNDARY_RE = re.compile(r"[\s。！？!?；;，,、：:]", re.UNICODE)


class EmbeddingAlignmentError(RuntimeError):
    def __init__(
        self,
        *,
        stage: str,
        record_id: str,
        source_id: str,
        page_start: int | None,
        page_end: int | None,
        token_count: int,
        max_tokens: int,
    ) -> None:
        super().__init__(
            f"embedding_alignment_failed stage={stage} record={record_id} "
            f"source={source_id} pages={page_start}-{page_end} "
            f"tokens={token_count} limit={max_tokens}"
        )


def _normalized(value: str) -> str:
    return unicodedata.normalize("NFKC", value).strip()


def _stable_id(*values: object) -> str:
    raw = "\x1f".join(str(value) for value in values).encode("utf-8")
    return hashlib.sha1(raw).hexdigest()[:24]


def asset_embedding_heading(asset: AssetRecord) -> str:
    page = f"p.{asset.page_number}" if asset.page_number is not None else "全文"
    return f"{asset.kind} {page}"


class TokenizerAlignedChunker:
    def __init__(
        self,
        embedder: FastEmbedder,
        config: ChunkingConfig = DEFAULT_CHUNKING_CONFIG,
    ) -> None:
        self.embedder = embedder
        self.config = config

    def _count(self, source: SourceRecord, draft: ChunkDraft, text: str) -> int:
        return self.embedder.passage_token_count(
            title=source.title,
            heading=draft.heading_path,
            body=text,
        )

    def _fits(self, source: SourceRecord, draft: ChunkDraft, text: str) -> bool:
        return self._count(source, draft, text) <= self.embedder.max_tokens

    @staticmethod
    def _semantic_units(text: str) -> list[str]:
        paragraphs = [part.strip() for part in PARAGRAPH_SPLIT_RE.split(text) if part.strip()]
        if len(paragraphs) > 1:
            return paragraphs
        sentences = [part.strip() for part in SENTENCE_SPLIT_RE.split(text) if part.strip()]
        return sentences if len(sentences) > 1 else [text.strip()]

    def _longest_prefix(
        self,
        text: str,
        *,
        compose: Callable[[str], str],
        fits: Callable[[str], bool],
        error: Callable[[int], EmbeddingAlignmentError],
    ) -> tuple[str, str]:
        low, high, best = 1, len(text), 0
        while low <= high:
            middle = (low + high) // 2
            if fits(compose(text[:middle].rstrip())):
                best = middle
                low = middle + 1
            else:
                high = middle - 1
        if best <= 0:
            raise error(0)

        candidate = text[:best]
        floor = max(1, int(best * 0.6))
        boundaries = [match.end() for match in BOUNDARY_RE.finditer(candidate)]
        useful = [position for position in boundaries if position >= floor]
        cut = useful[-1] if useful else best
        left = text[:cut].strip()
        right = text[cut:].strip()
        if not left or (right and not fits(compose(left))):
            left = text[:best].strip()
            right = text[best:].strip()
        if not left:
            raise error(0)
        return left, right

    def _split_text(
        self,
        source: SourceRecord,
        draft: ChunkDraft,
        text: str,
        *,
        repeated_prefix: str = "",
    ) -> list[str]:
        def compose(value: str) -> str:
            return "\n".join(item for item in (repeated_prefix, value) if item).strip()

        if self._fits(source, draft, compose(text)):
            return [compose(text)]

        units = self._semantic_units(text)
        if len(units) > 1:
            groups: list[str] = []
            current: list[str] = []
            for unit in units:
                candidate = "\n\n".join([*current, unit])
                if current and not self._fits(source, draft, compose(candidate)):
                    groups.extend(
                        self._split_text(
                            source,
                            draft,
                            "\n\n".join(current),
                            repeated_prefix=repeated_prefix,
                        )
                    )
                    current = [unit]
                else:
                    current.append(unit)
            if current:
                groups.extend(
                    self._split_text(
                        source,
                        draft,
                        "\n\n".join(current),
                        repeated_prefix=repeated_prefix,
                    )
                )
            return groups

        remaining = text.strip()
        parts: list[str] = []
        while remaining:
            before = len(remaining)

            def alignment_error(token_count: int) -> EmbeddingAlignmentError:
                return EmbeddingAlignmentError(
                    stage="longest_prefix",
                    record_id=f"{draft.source_ordinal}",
                    source_id=source.source_id,
                    page_start=draft.page_start,
                    page_end=draft.page_end,
                    token_count=token_count,
                    max_tokens=self.embedder.max_tokens,
                )

            left, remaining = self._longest_prefix(
                remaining,
                compose=compose,
                fits=lambda value: self._fits(source, draft, value),
                error=alignment_error,
            )
            part = compose(left)
            if not self._fits(source, draft, part):
                raise alignment_error(self._count(source, draft, part))
            parts.append(part)
            if remaining and len(remaining) >= before:
                raise alignment_error(self._count(source, draft, compose(remaining)))
        return parts

    def _split_table(
        self,
        source: SourceRecord,
        draft: ChunkDraft,
    ) -> list[str]:
        if self._fits(source, draft, draft.text):
            return [draft.text]
        lines = [line.rstrip() for line in draft.text.splitlines() if line.strip()]
        if not lines:
            return []
        header_lines = lines[:2] if len(lines) >= 2 else lines[:1]
        header = "\n".join(header_lines)
        rows = lines[len(header_lines) :]
        if not rows:
            raise EmbeddingAlignmentError(
                stage="table_header",
                record_id=f"{draft.source_ordinal}",
                source_id=source.source_id,
                page_start=draft.page_start,
                page_end=draft.page_end,
                token_count=self._count(source, draft, header),
                max_tokens=self.embedder.max_tokens,
            )

        groups: list[str] = []
        current: list[str] = []
        for row in rows:
            candidate = "\n".join([header, *current, row])
            if current and not self._fits(source, draft, candidate):
                groups.append("\n".join([header, *current]))
                current = []
            single = "\n".join([header, row])
            if not self._fits(source, draft, single):
                groups.extend(
                    self._split_text(
                        source,
                        draft,
                        row,
                        repeated_prefix=header,
                    )
                )
            else:
                current.append(row)
        if current:
            groups.append("\n".join([header, *current]))
        return groups

    def align_document(
        self,
        source: SourceRecord,
        drafts: Sequence[ChunkDraft],
    ) -> ChunkAlignmentResult:
        aligned: list[ChunkDraft] = []
        over_limit = 0
        token_counts: list[int] = []
        for draft in drafts:
            count = self._count(source, draft, draft.text)
            if count <= self.embedder.max_tokens:
                aligned.append(draft)
                token_counts.append(count)
                continue
            over_limit += 1
            parts = (
                self._split_table(source, draft)
                if draft.content_type == "table"
                else self._split_text(source, draft, draft.text)
            )
            for index, part in enumerate(parts, start=1):
                part_count = self._count(source, draft, part)
                if part_count > self.embedder.max_tokens:
                    raise EmbeddingAlignmentError(
                        stage="post_split_validation",
                        record_id=f"{draft.source_ordinal}.{index}",
                        source_id=source.source_id,
                        page_start=draft.page_start,
                        page_end=draft.page_end,
                        token_count=part_count,
                        max_tokens=self.embedder.max_tokens,
                    )
                aligned.append(
                    replace(
                        draft,
                        split_path=(*draft.split_path, index),
                        text=part,
                    )
                )
                token_counts.append(part_count)
        return ChunkAlignmentResult(
            drafts=aligned,
            original_count=len(drafts),
            over_limit_count=over_limit,
            resplit_count=max(0, len(aligned) - len(drafts)),
            token_counts=token_counts,
        )

    def align_reviewed_fact(
        self,
        source: SourceRecord,
        fact_id: str,
        heading: str,
        text: str,
        page: int | None,
    ) -> ChunkAlignmentResult:
        ordinal = 1_000_000 + int(hashlib.sha1(fact_id.encode()).hexdigest()[:7], 16)
        draft = ChunkDraft(
            source_id=source.source_id,
            source_ordinal=ordinal,
            split_path=(0,),
            page_start=page,
            page_end=page,
            heading_path=heading,
            content_type="reviewed_fact",
            language=source.language,
            text=text.strip(),
        )
        return self.align_document(source, [draft])

    @staticmethod
    def _asset_units(asset: AssetRecord) -> list[str]:
        values = [
            f"asset_id: {asset.asset_id}\nkind: {asset.kind}",
            f"caption: {asset.caption}" if asset.caption else "",
            f"visual_description: {asset.visual_description}"
            if asset.visual_description
            else "",
            f"ocr_text: {asset.ocr_text}" if asset.ocr_text else "",
            f"adjacent_text: {asset.adjacent_text}" if asset.adjacent_text else "",
        ]
        return [value for value in values if value]

    def segment_asset_text(
        self,
        source: SourceRecord,
        asset: AssetRecord,
    ) -> list[AssetEmbeddingSegment]:
        heading = asset_embedding_heading(asset)
        identity = self._asset_units(asset)[0]
        payload_units = self._asset_units(asset)[1:]
        draft = ChunkDraft(
            source_id=source.source_id,
            source_ordinal=0,
            split_path=(0,),
            page_start=asset.page_number,
            page_end=asset.page_number,
            heading_path=heading,
            content_type="asset_segment",
            language=source.language,
            text="",
            repeated_header=identity,
        )
        parts: list[str] = []
        current: list[str] = []
        for unit in payload_units or [""]:
            candidate = "\n\n".join([identity, *current, unit]).strip()
            if current and not self._fits(source, draft, candidate):
                parts.extend(
                    self._split_text(
                        source,
                        draft,
                        "\n\n".join(current),
                        repeated_prefix=identity,
                    )
                )
                current = [unit] if unit else []
            else:
                current.append(unit)
        if current:
            parts.extend(
                self._split_text(
                    source,
                    draft,
                    "\n\n".join(current),
                    repeated_prefix=identity,
                )
            )
        if not parts:
            parts = [identity]

        segments: list[AssetEmbeddingSegment] = []
        for ordinal, text in enumerate(parts):
            token_count = self.embedder.passage_token_count(
                title=source.title,
                heading=heading,
                body=text,
            )
            if token_count > self.embedder.max_tokens:
                raise EmbeddingAlignmentError(
                    stage="asset_post_split_validation",
                    record_id=asset.asset_id,
                    source_id=source.source_id,
                    page_start=asset.page_number,
                    page_end=asset.page_number,
                    token_count=token_count,
                    max_tokens=self.embedder.max_tokens,
                )
            segment_id = _stable_id(
                asset.asset_id,
                ordinal,
                self.embedder.profile.profile_id,
                _normalized(text),
            )
            segments.append(
                AssetEmbeddingSegment(
                    segment_id=segment_id,
                    asset_id=asset.asset_id,
                    ordinal=ordinal,
                    source_id=source.source_id,
                    page_number=asset.page_number,
                    text=text,
                    token_count=token_count,
                )
            )
        return segments


def reconstruct_payload(parts: Iterable[str], repeated_prefix: str = "") -> str:
    """Test helper that removes structural headers before normalized comparison."""

    values = []
    for part in parts:
        value = part
        if repeated_prefix and value.startswith(repeated_prefix):
            value = value[len(repeated_prefix) :]
        values.append(value.strip())
    return _normalized("\n\n".join(values))
