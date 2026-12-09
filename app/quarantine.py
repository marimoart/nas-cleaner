"""Карантин: файлы не удаляются, а переносятся в отдельную папку на том же диске NAS.
Структура папок сохраняется, каждое действие пишется в журнал, всё можно вернуть."""
from __future__ import annotations

import os
import sqlite3
import time
from typing import Callable, Iterable

QUARANTINE_DIR_NAME = "_Карантин_NAS_Cleaner"

SCHEMA = """
CREATE TABLE IF NOT EXISTS batches (
    id INTEGER PRIMARY KEY, created REAL, title TEXT, qroot TEXT, files INTEGER, bytes INTEGER,
    restored REAL
);
CREATE TABLE IF NOT EXISTS moves (
    id INTEGER PRIMARY KEY, batch INTEGER, src TEXT, dst TEXT, size INTEGER, moved REAL,
    restored REAL, error TEXT
);
"""


def default_quarantine_root(archive_root: str) -> str:
    """Рядом с папкой архива (вне её, чтобы Jotta не перезаливала файлы), на том же диске."""
    parent = os.path.dirname(os.path.normpath(archive_root)) or archive_root
    return os.path.join(parent, QUARANTINE_DIR_NAME)


def ensure_schema(con: sqlite3.Connection) -> None:
    con.executescript(SCHEMA)


def move_to_quarantine(
    con: sqlite3.Connection,
    archive_root: str,
    qroot: str,
    paths: Iterable[tuple[str, int]],
    title: str,
    progress: Callable[[int, int], None] | None = None,
) -> tuple[int, int, list[tuple[str, str]]]:
    """Переносит файлы. Возвращает (перенесено, байт, ошибки)."""
    ensure_schema(con)
    archive_root = os.path.normpath(archive_root)
    items = list(dict.fromkeys(paths))
    stamp = time.strftime("%Y-%m-%d_%H-%M-%S")
    batch_dir = os.path.join(qroot, stamp)
    cur = con.execute("INSERT INTO batches(created, title, qroot, files, bytes) VALUES (?,?,?,0,0)",
                      (time.time(), title, batch_dir))
    batch_id = cur.lastrowid
    moved = moved_bytes = 0
    errors: list[tuple[str, str]] = []
    for i, (src, size) in enumerate(items):
        if progress and i % 20 == 0:
            progress(i, len(items))
        rel = os.path.relpath(src, archive_root)
        if rel.startswith(".."):
            rel = os.path.splitdrive(src)[1].lstrip("\\/")
        dst = os.path.join(batch_dir, rel)
        try:
            if not os.path.exists(src):
                raise FileNotFoundError("файла уже нет")
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            # os.rename внутри одного сетевого диска выполняется на самом NAS мгновенно.
            # Копирование между дисками намеренно не делаем: это часы трафика.
            os.rename(src, dst)
            con.execute("INSERT INTO moves(batch, src, dst, size, moved) VALUES (?,?,?,?,?)",
                        (batch_id, src, dst, size, time.time()))
            con.execute("DELETE FROM files WHERE path=?", (src,))
            moved += 1
            moved_bytes += size
        except OSError as e:
            errors.append((src, str(e)))
            con.execute("INSERT INTO moves(batch, src, dst, size, moved, error) VALUES (?,?,?,?,?,?)",
                        (batch_id, src, dst, size, time.time(), str(e)))
        if i % 200 == 0:
            con.commit()
    con.execute("UPDATE batches SET files=?, bytes=? WHERE id=?", (moved, moved_bytes, batch_id))
    con.commit()
    _write_log(batch_dir, con, batch_id)
    if progress:
        progress(len(items), len(items))
    return moved, moved_bytes, errors


def _write_log(batch_dir: str, con: sqlite3.Connection, batch_id: int) -> None:
    """Текстовый журнал внутри партии: можно вернуть файлы даже без программы."""
    try:
        os.makedirs(batch_dir, exist_ok=True)
        with open(os.path.join(batch_dir, "_журнал.tsv"), "w", encoding="utf-8") as f:
            f.write("откуда\tкуда\tразмер\tошибка\n")
            for src, dst, size, err in con.execute(
                    "SELECT src, dst, size, error FROM moves WHERE batch=?", (batch_id,)):
                f.write(f"{src}\t{dst}\t{size}\t{err or ''}\n")
    except OSError:
        pass


def list_batches(con: sqlite3.Connection) -> list[tuple]:
    ensure_schema(con)
    return con.execute(
        "SELECT id, created, title, qroot, files, bytes, restored FROM batches ORDER BY id DESC").fetchall()


def restore_batch(con: sqlite3.Connection, batch_id: int,
                  progress: Callable[[int, int], None] | None = None) -> tuple[int, list[tuple[str, str]]]:
    rows = con.execute(
        "SELECT id, src, dst FROM moves WHERE batch=? AND error IS NULL AND restored IS NULL AND dst!=''",
        (batch_id,)).fetchall()
    ok = 0
    errors: list[tuple[str, str]] = []
    for i, (mid, src, dst) in enumerate(rows):
        if progress and i % 20 == 0:
            progress(i, len(rows))
        try:
            if os.path.exists(src):
                raise FileExistsError("на старом месте уже есть файл с таким именем")
            os.makedirs(os.path.dirname(src), exist_ok=True)
            os.rename(dst, src)
            con.execute("UPDATE moves SET restored=? WHERE id=?", (time.time(), mid))
            ok += 1
        except OSError as e:
            errors.append((src, str(e)))
    con.execute("UPDATE batches SET restored=? WHERE id=?", (time.time(), batch_id))
    con.commit()
    if progress:
        progress(len(rows), len(rows))
    return ok, errors


def delete_files(
    con: sqlite3.Connection,
    paths: Iterable[tuple[str, int]],
    title: str,
    progress: Callable[[int, int], None] | None = None,
) -> tuple[int, int, list[tuple[str, str]]]:
    """Удаляет файлы сразу, без карантина. Всё записывается в журнал (вернуть нельзя)."""
    ensure_schema(con)
    items = list(dict.fromkeys(paths))
    cur = con.execute("INSERT INTO batches(created, title, qroot, files, bytes, restored) VALUES (?,?,?,0,0,NULL)",
                      (time.time(), "Удалено навсегда: " + title, ""))
    batch_id = cur.lastrowid
    done = done_bytes = 0
    errors: list[tuple[str, str]] = []
    for i, (src, size) in enumerate(items):
        if progress and i % 20 == 0:
            progress(i, len(items))
        try:
            os.remove(src)
            con.execute("INSERT INTO moves(batch, src, dst, size, moved) VALUES (?,?,?,?,?)",
                        (batch_id, src, "", size, time.time()))
            con.execute("DELETE FROM files WHERE path=?", (src,))
            done += 1
            done_bytes += size
        except OSError as e:
            errors.append((src, str(e)))
        if i % 200 == 0:
            con.commit()
    con.execute("UPDATE batches SET files=?, bytes=? WHERE id=?", (done, done_bytes, batch_id))
    con.commit()
    if progress:
        progress(len(items), len(items))
    return done, done_bytes, errors
