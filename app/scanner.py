"""Сканер архива: только чтение. Проходит по папкам и сохраняет список файлов
в локальную базу SQLite на ПК, чтобы повторные проверки были быстрыми."""
from __future__ import annotations

import os
import sqlite3
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Iterable

RAW_EXT = {
    ".cr2", ".cr3", ".crw", ".nef", ".nrw", ".arw", ".srf", ".sr2", ".raf", ".orf",
    ".rw2", ".pef", ".dng", ".iiq", ".3fr", ".fff", ".erf", ".mos", ".mrw", ".x3f",
    ".srw", ".rwl", ".kdc", ".dcr",
}
JPEG_EXT = {".jpg", ".jpeg", ".jpe"}
TIFF_EXT = {".tif", ".tiff"}
OTHER_IMAGE_EXT = {".psd", ".psb", ".png", ".heic", ".heif", ".avif", ".webp"}
SIDECAR_EXT = {".xmp", ".cos", ".cof", ".cot", ".comask", ".pp3", ".thm"}
VIDEO_EXT = {".mov", ".mp4", ".avi", ".mts", ".m2ts", ".mxf"}

# Служебные папки самой Synology: никогда не сканируем и не трогаем.
SKIP_DIRS = {"#recycle", "#snapshot", "@eaDir", "@tmp", "@sharebin", "_Карантин"}


def kind_of(ext: str) -> str:
    ext = ext.lower()
    if ext in RAW_EXT:
        return "raw"
    if ext in JPEG_EXT:
        return "jpeg"
    if ext in TIFF_EXT:
        return "tiff"
    if ext in OTHER_IMAGE_EXT:
        return "image"
    if ext in SIDECAR_EXT:
        return "sidecar"
    if ext in VIDEO_EXT:
        return "video"
    return "other"


SCHEMA = """
CREATE TABLE IF NOT EXISTS files (
    id      INTEGER PRIMARY KEY,
    root    TEXT NOT NULL,
    path    TEXT NOT NULL UNIQUE,
    folder  TEXT NOT NULL,
    stem    TEXT NOT NULL,
    ext     TEXT NOT NULL,
    kind    TEXT NOT NULL,
    size    INTEGER NOT NULL,
    mtime   REAL NOT NULL,
    seen    REAL NOT NULL,
    qhash   TEXT,       -- быстрый хеш (начало+конец файла)
    fhash   TEXT,       -- полный хеш, считается только для кандидатов в дубликаты
    rating  INTEGER,    -- звёзды из Capture One / Lightroom / XMP
    label   TEXT,       -- цветная метка
    sc_rating INTEGER,  -- для сайдкаров: прочитанная оценка (кэш)
    sc_label  TEXT,
    sc_parsed REAL      -- mtime сайдкара, при котором он был прочитан
);
CREATE INDEX IF NOT EXISTS ix_files_folder ON files(folder);
CREATE INDEX IF NOT EXISTS ix_files_size ON files(size);
CREATE INDEX IF NOT EXISTS ix_files_stem ON files(folder, stem);
CREATE TABLE IF NOT EXISTS dirs (
    path TEXT PRIMARY KEY, parent TEXT, bytes INTEGER, files INTEGER,
    raw INTEGER, jpeg INTEGER, tiff INTEGER, other INTEGER
);
CREATE INDEX IF NOT EXISTS ix_dirs_parent ON dirs(parent);
CREATE TABLE IF NOT EXISTS scans (
    id INTEGER PRIMARY KEY, root TEXT, started REAL, finished REAL, files INTEGER, bytes INTEGER
);
"""


def open_db(db_path: str | os.PathLike) -> sqlite3.Connection:
    Path(db_path).parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(str(db_path))
    con.execute("PRAGMA journal_mode=WAL")
    con.execute("PRAGMA synchronous=NORMAL")
    con.executescript(SCHEMA)
    cols = {r[1] for r in con.execute("PRAGMA table_info(files)")}
    for c, t in (("sc_rating", "INTEGER"), ("sc_label", "TEXT"), ("sc_parsed", "REAL")):
        if c not in cols:
            con.execute(f"ALTER TABLE files ADD COLUMN {c} {t}")
    return con


@dataclass
class Progress:
    files: int = 0
    bytes: int = 0
    current: str = ""
    errors: int = 0


def _walk(root: str, on_error: Callable[[str, OSError], None]) -> Iterable[os.DirEntry]:
    stack = [root]
    while stack:
        d = stack.pop()
        try:
            with os.scandir(d) as it:
                for e in it:
                    try:
                        if e.is_dir(follow_symlinks=False):
                            if e.name in SKIP_DIRS or e.name.startswith("."):
                                continue
                            stack.append(e.path)
                        elif e.is_file(follow_symlinks=False):
                            yield e
                    except OSError as err:
                        on_error(e.path, err)
        except OSError as err:
            on_error(d, err)


def scan(
    con: sqlite3.Connection,
    root: str,
    progress: Callable[[Progress], None] | None = None,
    should_stop: Callable[[], bool] = lambda: False,
) -> Progress:
    """Сканирует root. Файлы, которых больше нет, удаляются из базы (не с диска!)."""
    root = os.path.normpath(root)
    started = time.time()
    p = Progress()
    errors: list[tuple[str, str]] = []

    def on_error(path: str, err: OSError) -> None:
        p.errors += 1
        errors.append((path, str(err)))

    known = {
        row[0]: (row[1], row[2])
        for row in con.execute("SELECT path, size, mtime FROM files WHERE root=?", (root,))
    }
    batch: list[tuple] = []
    touched: list[tuple] = []
    last_report = 0.0

    for e in _walk(root, on_error):
        if should_stop():
            break
        try:
            st = e.stat(follow_symlinks=False)
        except OSError as err:
            on_error(e.path, err)
            continue
        path = e.path
        p.files += 1
        p.bytes += st.st_size
        prev = known.get(path)
        if prev and prev[0] == st.st_size and abs(prev[1] - st.st_mtime) < 1:
            touched.append((started, path))
        else:
            folder, name = os.path.split(path)
            stem, ext = os.path.splitext(name)
            batch.append((root, path, folder, stem.lower(), ext.lower(), kind_of(ext),
                          st.st_size, st.st_mtime, started))
        if len(batch) >= 2000 or len(touched) >= 5000:
            _flush(con, batch, touched)
        now = time.monotonic()
        if progress and now - last_report > 0.2:
            p.current = os.path.dirname(path)
            progress(p)
            last_report = now

    _flush(con, batch, touched)
    if not should_stop():
        con.execute("DELETE FROM files WHERE root=? AND seen<?", (root, started))
    con.execute(
        "INSERT INTO scans(root, started, finished, files, bytes) VALUES (?,?,?,?,?)",
        (root, started, time.time(), p.files, p.bytes),
    )
    con.commit()
    if progress:
        progress(p)
    return p


def _flush(con: sqlite3.Connection, batch: list, touched: list) -> None:
    if batch:
        con.executemany(
            """INSERT INTO files(root, path, folder, stem, ext, kind, size, mtime, seen)
               VALUES (?,?,?,?,?,?,?,?,?)
               ON CONFLICT(path) DO UPDATE SET size=excluded.size, mtime=excluded.mtime,
                 seen=excluded.seen, qhash=NULL, fhash=NULL, sc_parsed=NULL""",
            batch,
        )
        batch.clear()
    if touched:
        con.executemany("UPDATE files SET seen=? WHERE path=?", touched)
        touched.clear()
    con.commit()


def build_dir_sizes(con: sqlite3.Connection, root: str) -> None:
    """Размеры всех папок (с вложенными) для карты места."""
    root = os.path.normpath(root)
    acc: dict[str, list[int]] = {}
    col = {"raw": 2, "jpeg": 3, "tiff": 4}
    for folder, kind, size in con.execute("SELECT folder, kind, size FROM files WHERE root=?", (root,)):
        c = col.get(kind, 5)
        d = folder
        while True:
            a = acc.get(d)
            if a is None:
                a = acc[d] = [0, 0, 0, 0, 0, 0]
            a[0] += size
            a[1] += 1
            a[c] += size
            if len(d) <= len(root):
                break
            nd = os.path.dirname(d)
            if nd == d:
                break
            d = nd
    con.execute("DELETE FROM dirs WHERE path=? OR path LIKE ?", (root, root.rstrip("\\/") + os.sep + "%"))
    con.executemany(
        "INSERT OR REPLACE INTO dirs(path, parent, bytes, files, raw, jpeg, tiff, other) VALUES (?,?,?,?,?,?,?,?)",
        [(d, os.path.dirname(d) if d != root else None, *v) for d, v in acc.items()],
    )
    con.commit()


def children_sizes(con: sqlite3.Connection, folder: str) -> list[tuple]:
    """(путь, байты, файлов, raw, jpeg, tiff, other) для подпапок + файлы прямо в папке."""
    folder = os.path.normpath(folder)
    rows = con.execute(
        "SELECT path, bytes, files, raw, jpeg, tiff, other FROM dirs WHERE parent=? ORDER BY bytes DESC",
        (folder,)).fetchall()
    own = con.execute(
        "SELECT COALESCE(SUM(size),0), COUNT(*) FROM files WHERE folder=?", (folder,)).fetchone()
    if own and own[0]:
        rows.append((folder + os.sep + "(файлы в этой папке)", own[0], own[1], 0, 0, 0, own[0]))
    return rows


def space_by(con: sqlite3.Connection, root: str, level: int = 1) -> list[tuple[str, str, int, int]]:
    """Для карты места: (папка на нужной глубине, тип, байты, файлов)."""
    out: dict[tuple[str, str], list[int]] = {}
    rlen = len(os.path.normpath(root)) + 1
    for folder, kind, size in con.execute(
        "SELECT folder, kind, size FROM files WHERE root=?", (os.path.normpath(root),)
    ):
        rel = folder[rlen:]
        parts = [x for x in rel.replace("\\", "/").split("/") if x]
        key = "/".join(parts[:level]) or "(корень)"
        acc = out.setdefault((key, kind), [0, 0])
        acc[0] += size
        acc[1] += 1
    return sorted(((k[0], k[1], v[0], v[1]) for k, v in out.items()), key=lambda r: -r[2])
