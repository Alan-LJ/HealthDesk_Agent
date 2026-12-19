"""Draw approved static artwork on the desktop pet's 192 × 208 Tk canvas."""

import os
from pathlib import Path

import numpy as np
from PySide6.QtCore import QBuffer, QIODevice, Qt
from PySide6.QtGui import QImage, QPainter

from .pet_characters import PetCharacter


PORTRAIT_DIR = Path(__file__).parent / "assets" / "characters"


def _load_portrait(character: PetCharacter) -> tuple[QImage, int]:
    """Only read optional images from a directory explicitly set by the user."""
    directory = os.environ.get("HDA_PET_ART_DIR")
    if directory and Path(directory).is_absolute() and character.local_portrait:
        filename, region, height = character.local_portrait
        local = QImage(str(Path(directory) / filename))
        if not local.isNull():
            if not region:
                return local, height
            x, y, width, rows = region
            if x + width <= local.width() and y + rows <= local.height():
                return local.copy(*region), height

    source = QImage(str(PORTRAIT_DIR / character.artwork))
    if source.isNull():
        raise ValueError(f"无法读取{character.name}的形象资源：{character.artwork}")
    if character.region:
        source = source.copy(*character.region)
    return source, character.height


def render_portrait(character: PetCharacter) -> QImage:
    """Render a single still in memory without writing a copy to the project."""
    source, height = _load_portrait(character)
    smooth = Qt.TransformationMode.SmoothTransformation
    if not source.hasAlphaChannel():
        # Compute the silhouette above display resolution so that thin outlines
        # survive the final downsampling and the pale floor shadow stays out.
        source = source.scaledToHeight(2 * height, smooth)
        # The concept sheets have a slightly off-white paper background. Key
        # only light pixels connected to the border, keeping eyes and robes.
        key = source.convertToFormat(QImage.Format.Format_Grayscale8)
        values = np.frombuffer(key.bits(), np.uint8)
        values[:] = np.where(values >= 182, 255, 0)
        mask = key.createHeuristicMask().convertToFormat(QImage.Format.Format_Grayscale8)
        if mask.pixelColor(0, 0).value():
            mask.invertPixels()
        source.setAlphaChannel(mask)

    image = source.scaledToHeight(height, smooth)
    canvas = QImage(192, 208, QImage.Format.Format_ARGB32_Premultiplied)
    canvas.fill(Qt.GlobalColor.transparent)
    painter = QPainter(canvas)
    painter.drawImage((192 - image.width()) // 2, 208 - image.height(), image)
    painter.end()
    return canvas


def portrait_png(character: PetCharacter) -> bytes:
    buffer = QBuffer()
    buffer.open(QIODevice.OpenModeFlag.WriteOnly)
    if not render_portrait(character).save(buffer, "PNG"):
        raise ValueError(f"无法显示{character.name}的形象。")
    return bytes(buffer.data())
