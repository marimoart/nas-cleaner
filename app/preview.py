"""Превью для JPEG, TIFF и RAW (из встроенного в RAW JPEG)."""
from __future__ import annotations

import io
import os

from PySide6.QtCore import QBuffer, QByteArray, QSize, Qt
from PySide6.QtGui import QImage, QImageReader

from scanner import JPEG_EXT, RAW_EXT, TIFF_EXT


def _jpeg_end(data: bytes, start: int) -> int:
    """Разбирает JPEG с позиции start, возвращает позицию сразу после FFD9 или -1."""
    i = start + 2
    n = len(data)
    while i + 4 <= n:
        if data[i] != 0xFF:
            return -1
        m = data[i + 1]
        if m == 0xFF:
            i += 1
            continue
        if m == 0xD9:
            return i + 2
        if 0xD0 <= m <= 0xD7 or m == 0x01:
            i += 2
            continue
        seglen = int.from_bytes(data[i + 2:i + 4], "big")
        i += 2 + seglen
        if m == 0xDA:  # начало сжатых данных: идём до следующего настоящего маркера
            while True:
                j = data.find(b"\xff", i)
                if j < 0 or j + 1 >= n:
                    return -1
                nxt = data[j + 1]
                if nxt == 0x00 or 0xD0 <= nxt <= 0xD7:
                    i = j + 2
                    continue
                i = j
                break
    return -1


def _embedded_jpeg(path: str, max_read: int = 80 * 1024 * 1024) -> bytes | None:
    """Самый большой JPEG внутри RAW-файла (камеры встраивают полноразмерное превью)."""
    try:
        with open(path, "rb") as f:
            data = f.read(max_read)
    except OSError:
        return None
    best = b""
    pos = 0
    while True:
        start = data.find(b"\xff\xd8\xff", pos)
        if start < 0:
            break
        end = _jpeg_end(data, start)
        if end > start:
            if end - start > len(best):
                best = data[start:end]
            pos = end
        else:
            pos = start + 3
    return best if len(best) > 20000 else None


def _from_bytes(raw: bytes, size: QSize | None) -> QImage:
    ba = QByteArray(raw)
    buf = QBuffer(ba)
    buf.open(QBuffer.ReadOnly)
    r = QImageReader(buf)
    r.setAutoTransform(True)
    if size:
        s = r.size()
        if s.isValid():
            r.setScaledSize(s.scaled(size, Qt.KeepAspectRatio))
    return r.read()


def _pillow(path_or_bytes, size: QSize | None) -> QImage:
    try:
        from PIL import Image, ImageOps
    except ImportError:
        return QImage()
    try:
        src = io.BytesIO(path_or_bytes) if isinstance(path_or_bytes, bytes) else path_or_bytes
        with Image.open(src) as im:
            im = ImageOps.exif_transpose(im)
            if size:
                im.thumbnail((size.width(), size.height()))
            im = im.convert("RGB")
            data = im.tobytes("raw", "RGB")
            return QImage(data, im.width, im.height, im.width * 3, QImage.Format_RGB888).copy()
    except Exception:
        return QImage()


def load_image(path: str, size: QSize | None = None) -> QImage:
    ext = os.path.splitext(path)[1].lower()
    if ext in RAW_EXT:
        emb = _embedded_jpeg(path)
        if emb:
            img = _from_bytes(emb, size)
            if not img.isNull():
                return img
            return _pillow(emb, size)
        return QImage()
    r = QImageReader(path)
    r.setAutoTransform(True)
    if size:
        s = r.size()
        if s.isValid():
            r.setScaledSize(s.scaled(size, Qt.KeepAspectRatio))
    img = r.read()
    if img.isNull() and (ext in TIFF_EXT or ext in JPEG_EXT or ext in {".psd", ".png", ".heic"}):
        img = _pillow(path, size)
    return img
