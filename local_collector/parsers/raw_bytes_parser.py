"""Lossless fallback representation for unknown binary payloads."""

from __future__ import annotations


class RawBytesParser:
    name = "raw_bytes"

    def parse(self, payload: bytes) -> dict:
        return {
            "hex": payload.hex(),
            "text": payload.decode("utf-8", errors="replace"),
            "length": len(payload),
        }

