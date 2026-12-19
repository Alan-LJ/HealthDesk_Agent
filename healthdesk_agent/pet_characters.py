"""Built-in desktop appearances. Only trusted IDs, never paths, are stored."""

from __future__ import annotations

from dataclasses import dataclass


Region = tuple[int, int, int, int]
SHEET = "companions.png"


@dataclass(frozen=True, slots=True)
class PetCharacter:
    name: str
    role: str
    style: str
    artwork: str = ""
    region: Region | None = None
    height: int = 208
    # Optional local pack layout (filename, crop, height). Never bundled.
    local_portrait: tuple[str, Region | None, int] | None = None


# Keep IDs stable for existing profiles. Display names come from this edition.
DEFAULT_CHARACTER_ID = "xiaojia"
CHARACTERS = {
    DEFAULT_CHARACTER_ID: PetCharacter(
        "小加", "女友陪伴", "温柔、亲近、略带俏皮，回复简短自然，不说教。",
    ),
    "nuanshu": PetCharacter(
        "暖芽", "花房小管家", "像细心的小管家，亲切体贴，轻声提醒日常小事，简短自然。",
        SHEET, (101, 3, 342, 509), 196,
        ("lineup.png", (28, 188, 366, 584), 168),
    ),
    "jingchun": PetCharacter(
        "青砚", "书店店长", "像温和的书店店长，从容、有分寸，用简洁的白话解释缘由，不训诫。",
        SHEET, (600, 0, 307, 512), 205,
        ("qi-academy.png", (158, 0, 708, 1536), 205),
    ),
    "nailoong": PetCharacter(
        "柚柚", "水豚搭子", "憨萌、轻松，偶尔幽默，提醒简短，遇到严肃问题清楚直接。",
        SHEET, (1080, 34, 364, 476), 175,
        ("lineup.png", (830, 254, 386, 518), 184),
    ),
    "asong": PetCharacter(
        "阿松", "耳机同桌", "像一起学习工作的老同桌，平等、直爽、友好，简短鼓励。",
        SHEET, (122, 512, 300, 512), 193,
        ("lineup.png", (1220, 25, 365, 749), 193),
    ),
    "maituan": PetCharacter(
        "麦团", "窗台狸花", "像安静陪伴的家猫，语气松弛，少用感叹号，简短清楚。",
        SHEET, (589, 540, 360, 477), 167,
        ("lineup.png", (1601, 448, 397, 324), 142),
    ),
    "pikachu": PetCharacter(
        "星羽", "抱星猫头鹰", "像充满活力的老朋友，简明、乐观、适度鼓励，用自然的中文回答。",
        SHEET, (1065, 565, 392, 450), 167,
        ("pikachu-reference.png", None, 184),
    ),
}


def normalize_character_id(value: object) -> str:
    return value if isinstance(value, str) and value in CHARACTERS else DEFAULT_CHARACTER_ID
