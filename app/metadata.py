"""Чтение звёзд и цветных меток из сайдкаров.

Источники:
- XMP-сайдкары (Lightroom, Capture One, Bridge): xmp:Rating, xmp:Label.
- Настройки сессий Capture One: <папка>/CaptureOne/Settings*/<имя файла>.cos
  (XML с ключами вида <E K="Basic_Rating" V="3"/>, <E K="ColorTag" V="2"/>).
"""
from __future__ import annotations

import os
import re
import sqlite3
from typing import Callable

_XMP_RATING = re.compile(rb'xmp:Rating\s*(?:=\s*["\']|>)\s*(-?\d+)')
_XMP_LABEL = re.compile(rb'xmp:Label\s*(?:=\s*["\']|>)\s*([^"\'<]+)')
_COS_RATING = re.compile(rb'K="(?:Basic_Rating|Rating)"\s+V="(-?\d+)"')
_COS_COLOR = re.compile(rb'K="(?:ColorTag|Basic_ColorTag|ColorLabel)"\s+V="(\d+)"')

C1_DIRS = {"captureone", "capture one"}


def _read_head(path: str, limit: int = 256 * 1024) -> bytes:
    try:
        with open(path, "rb") as f:
            return f.read(limit)
    except OSError:
        return b""


def parse_xmp(data: bytes) -> tuple[int | None, str | None]:
    rating = label = None
    m = _XMP_RATING.search(data)
    if m:
        rating = int(m.group(1))
    m = _XMP_LABEL.search(data)
    if m:
        label = m.group(1).decode("utf-8", "replace").strip() or None
    return rating, label


def parse_cos(data: bytes) -> tuple[int | None, str | None]:
    rating = label = None
    m = _COS_RATING.search(data)
    if m:
        rating = int(m.group(1))
    m = _COS_COLOR.search(data)
    if m and m.group(1) != b"0":
        label = "C1-" + m.group(1).decode()
    return rating, label


def image_for_cos(cos_path: str) -> str | None:
    """.../Session/CaptureOne/Settings153/IMG_1.CR2.cos -> .../Session/IMG_1.CR2"""
    settings_dir, name = os.path.split(cos_path)
    c1_dir = os.path.dirname(settings_dir)
    if os.path.basename(c1_dir).lower() not in C1_DIRS:
        return None
    if not os.path.basename(settings_dir).lower().startswith("settings"):
        return None
    if not name.lower().endswith(".cos"):
        return None
    return os.path.join(os.path.dirname(c1_dir), name[:-4])


def read_ratings(
    con: sqlite3.Connection,
    root: str,
    progress: Callable[[int, int], None] | None = None,
    should_stop: Callable[[], bool] = lambda: False,
) -> int:
    """Читает все сайдкары и записывает rating/label к соответствующим снимкам.
    Если источников несколько, берётся максимальная оценка. Возвращает число снимков с оценкой/меткой."""
    root = os.path.normpath(root)
    rows = con.execute(
        "SELECT path, folder, stem, ext, mtime, sc_parsed, sc_rating, sc_label FROM files "
        "WHERE root=? AND ext IN ('.xmp', '.cos')", (root,)
    ).fetchall()
    con.execute("UPDATE files SET rating=NULL, label=NULL WHERE root=?", (root,))

    # Индекс снимков по (папка, имя без расширения) и по полному пути.
    images_by_stem: dict[tuple[str, str], list[str]] = {}
    for path, folder, stem in con.execute(
        "SELECT path, folder, stem FROM files WHERE root=? AND kind IN ('raw','jpeg','tiff','image')", (root,)
    ):
        images_by_stem.setdefault((folder, stem), []).append(path)
    lower_paths = {p.lower(): p for lst in images_by_stem.values() for p in lst}

    best: dict[str, tuple[int | None, str | None]] = {}

    def merge(target: str, rating: int | None, label: str | None) -> None:
        r0, l0 = best.get(target, (None, None))
        if rating is not None and (r0 is None or rating > r0):
            r0 = rating
        if label and not l0:
            l0 = label
        best[target] = (r0, l0)

    total = len(rows)
    cache_updates: list[tuple] = []
    for i, (path, folder, stem, ext, mtime, parsed, c_rating, c_label) in enumerate(rows):
        if should_stop():
            break
        if progress and i % 200 == 0:
            progress(i, total)
        if parsed is not None and abs(parsed - mtime) < 1:
            rating, label = c_rating, c_label        # уже читали, файл не менялся
        else:
            data = _read_head(path)
            if not data:
                continue
            rating, label = parse_xmp(data) if ext == ".xmp" else parse_cos(data)
            cache_updates.append((rating, label, mtime, path))
            if len(cache_updates) >= 2000:
                con.executemany("UPDATE files SET sc_rating=?, sc_label=?, sc_parsed=? WHERE path=?",
                                cache_updates)
                con.commit()
                cache_updates.clear()
        if ext == ".xmp":
            if rating is None and label is None:
                continue
            # IMG_1.xmp (Lightroom) или IMG_1.CR2.xmp (Capture One / darktable)
            targets = images_by_stem.get((folder, stem), [])
            if not targets:
                full = lower_paths.get(os.path.join(folder, stem).lower())
                targets = [full] if full else []
            for t in targets:
                merge(t, rating, label)
        else:
            if rating is None and label is None:
                continue
            img = image_for_cos(path)
            if img:
                real = lower_paths.get(img.lower())
                if real:
                    merge(real, rating, label)

    con.executemany("UPDATE files SET sc_rating=?, sc_label=?, sc_parsed=? WHERE path=?", cache_updates)
    con.executemany(
        "UPDATE files SET rating=?, label=? WHERE path=?",
        [(r, l, p) for p, (r, l) in best.items()],
    )
    con.commit()
    if progress:
        progress(total, total)
    return sum(1 for r, l in best.values() if (r or 0) > 0 or l)
