"""Анализ индекса: что можно убрать. Ничего не удаляет и не перемещает."""
from __future__ import annotations

import hashlib
import os
import re
import sqlite3
import time
from dataclasses import dataclass, field
from typing import Callable

# ---------------------------------------------------------------- проекты

_DATE_NAME = re.compile(r"^(19[89]\d|20[0-4]\d)[-._ ]?(0[1-9]|1[0-2])")
_YEAR_NAME = re.compile(r"^(19[89]\d|20[0-4]\d)$")
_ANY_YEAR = re.compile(r"(?<!\d)(19[89]\d|20[0-4]\d)(?!\d)")
SERVICE_DIRS = {"captureone", "capture one", "output", "selects", "trash", "cache"}


def project_of(root: str, folder: str) -> str:
    """Проект = первая папка, имя которой начинается с даты (сессия «дата + проект»).
    Если такой нет (старые папки по годам), проект = папка верхнего уровня."""
    rel = os.path.relpath(folder, root)
    if rel == ".":
        return "(корень)"
    parts = re.split(r"[\\/]", rel)
    for i, part in enumerate(parts):
        if _DATE_NAME.match(part):
            return os.path.join(*parts[: i + 1])
    return parts[0]


def project_year(project: str, mtimes: list[float]) -> int:
    name = os.path.basename(project)
    m = _ANY_YEAR.search(name) or _ANY_YEAR.search(project)
    if m:
        return int(m.group(1))
    if mtimes:
        mtimes = sorted(mtimes)
        return time.localtime(mtimes[len(mtimes) // 2]).tm_year
    return time.localtime().tm_year


# ---------------------------------------------------------------- результаты

@dataclass
class Item:
    path: str
    size: int
    reason: str = ""
    checked: bool = True
    extra: list[str] = field(default_factory=list)   # сайдкары, которые уходят вместе с файлом


@dataclass
class Group:
    title: str
    items: list[Item]
    keep: str | None = None          # файл, который остаётся (для дубликатов)

    @property
    def size(self) -> int:
        return sum(i.size for i in self.items)


@dataclass
class ProjectInfo:
    name: str
    year: int
    raw_count: int = 0
    raw_bytes: int = 0
    rated: int = 0
    labeled: int = 0
    exported: int = 0
    with_jpeg: int = 0
    total_bytes: int = 0
    safe_raw: list[Item] = field(default_factory=list)   # без звёзд/меток/экспорта, и есть JPEG/TIFF
    unrated_raw: list[Item] = field(default_factory=list)  # без звёзд/меток/экспорта, JPEG не обязателен
    all_raw: list[Item] = field(default_factory=list)
    previews: list[str] = field(default_factory=list)    # JPEG/TIFF для узнавания проекта
    files: list[tuple] = field(default_factory=list)     # (path, size, kind, rating, label) снимков проекта
    extras: dict[str, list[str]] = field(default_factory=dict)  # RAW -> его сайдкары
    decision: str = "keep"                               # keep | safe | all

    @property
    def safe_bytes(self) -> int:
        return sum(i.size for i in self.safe_raw)

    @property
    def unrated_bytes(self) -> int:
        return sum(i.size for i in self.unrated_raw)

    def items_for(self, decision: str) -> list[Item]:
        return {"safe": self.safe_raw, "unrated": self.unrated_raw, "all": self.all_raw}.get(decision, [])


# ---------------------------------------------------------------- хеши

def _qhash(path: str, size: int) -> str | None:
    try:
        h = hashlib.blake2b(digest_size=16)
        h.update(size.to_bytes(8, "little"))
        with open(path, "rb") as f:
            h.update(f.read(65536))
            if size > 131072:
                f.seek(-65536, os.SEEK_END)
                h.update(f.read(65536))
        return h.hexdigest()
    except OSError:
        return None


def _fhash(path: str) -> str | None:
    try:
        h = hashlib.blake2b(digest_size=20)
        with open(path, "rb") as f:
            while chunk := f.read(4 * 1024 * 1024):
                h.update(chunk)
        return h.hexdigest()
    except OSError:
        return None


def _sidecars_index(con: sqlite3.Connection, root: str) -> dict[str, list[str]]:
    """Путь снимка (lower) -> его сайдкары (.xmp рядом, .cos в CaptureOne/Settings*)."""
    from metadata import image_for_cos
    idx: dict[str, list[str]] = {}
    for path, folder, stem, ext in con.execute(
        "SELECT path, folder, stem, ext FROM files WHERE root=? AND ext IN ('.xmp','.cos')", (root,)
    ):
        if ext == ".cos":
            img = image_for_cos(path)
            if img:
                idx.setdefault(img.lower(), []).append(path)
        else:
            # IMG_1.xmp относится ко всем IMG_1.* ; IMG_1.CR2.xmp — к IMG_1.CR2
            idx.setdefault(("xmpstem", folder.lower(), stem), []).append(path)  # type: ignore[arg-type]
    return idx


def _sidecars_for(idx: dict, path: str, folder: str, stem: str) -> list[str]:
    out = list(idx.get(path.lower(), []))
    out += idx.get(("xmpstem", folder.lower(), stem), [])
    name = os.path.basename(path).lower()
    out += idx.get(("xmpstem", folder.lower(), name), [])
    return out


# ---------------------------------------------------------------- анализатор

@dataclass
class Settings:
    old_years: int = 4
    require_jpeg_for_old_raw: bool = True
    min_dup_size: int = 256 * 1024


class Analyzer:
    def __init__(self, con: sqlite3.Connection, root: str, settings: Settings,
                 progress: Callable[[str, int, int], None] | None = None,
                 should_stop: Callable[[], bool] = lambda: False):
        self.con = con
        self.root = os.path.normpath(root)
        self.s = settings
        self.progress = progress or (lambda *a: None)
        self.stop = should_stop

    # ---- точные дубликаты
    def duplicates(self) -> list[Group]:
        con, root = self.con, self.root
        sizes = [r[0] for r in con.execute(
            """SELECT size FROM files WHERE root=? AND size>=? AND kind!='sidecar'
               GROUP BY size HAVING COUNT(*)>1""", (root, self.s.min_dup_size))]
        cand = []
        for sz in sizes:
            cand += con.execute(
                "SELECT id, path, size, qhash, fhash, mtime, rating, label FROM files WHERE root=? AND size=?",
                (root, sz)).fetchall()
        total = len(cand)
        # быстрый хеш
        by_q: dict[tuple[int, str], list] = {}
        for i, row in enumerate(cand):
            if self.stop():
                return []
            fid, path, size, qh, fh, *_ = row
            if qh is None:
                qh = _qhash(path, size)
                con.execute("UPDATE files SET qhash=? WHERE id=?", (qh, fid))
            if qh:
                by_q.setdefault((size, qh), []).append(row)
            if i % 100 == 0:
                self.progress("Проверяю дубликаты (быстро)", i, total)
                con.commit()
        con.commit()
        # полный хеш только у совпавших
        groups: list[Group] = []
        full_cand = [rows for rows in by_q.values() if len(rows) > 1]
        n = sum(len(r) for r in full_cand)
        done = 0
        for rows in full_cand:
            by_f: dict[str, list] = {}
            for row in rows:
                if self.stop():
                    return groups
                fid, path, size, qh, fh, *_ = row
                if fh is None:
                    fh = _fhash(path)
                    con.execute("UPDATE files SET fhash=? WHERE id=?", (fh, fid))
                if fh:
                    by_f.setdefault(fh, []).append(row)
                done += 1
                self.progress("Сверяю дубликаты по содержимому", done, n)
            con.commit()
            for same in by_f.values():
                if len(same) < 2:
                    continue
                keep = min(same, key=self._keeper_score)
                items = [Item(r[1], r[2], "копия: " + keep[1]) for r in same if r is not keep]
                groups.append(Group(os.path.basename(keep[1]), items, keep=keep[1]))
        groups.sort(key=lambda g: -g.size)
        return groups

    def _keeper_score(self, row) -> tuple:
        # Оставляем: с оценкой/меткой, в папке сессии с датой, самый старый, с коротким путём.
        _, path, _, _, _, mtime, rating, label = row
        valued = 0 if ((rating or 0) > 0 or label) else 1
        lowered = path.lower()
        copyish = 1 if re.search(r"copy|копия|backup|бэкап|\(\d\)|dupl", lowered) else 0
        in_session = 0 if _DATE_NAME.search(os.path.basename(os.path.dirname(path))) else 1
        return (valued, copyish, in_session, mtime, len(path))

    # ---- камерные JPEG рядом с RAW в свежих проектах
    def raw_jpeg_pairs(self) -> list[Group]:
        con, root = self.con, self.root
        cutoff = time.localtime().tm_year - self.s.old_years
        raws: dict[tuple[str, str], tuple] = {}
        for path, folder, stem, mtime in con.execute(
                "SELECT path, folder, stem, mtime FROM files WHERE root=? AND kind='raw'", (root,)):
            raws[(folder, stem)] = (path, mtime)
        by_project: dict[str, list[Item]] = {}
        for path, folder, stem, size, mtime, rating, label in con.execute(
                "SELECT path, folder, stem, size, mtime, rating, label FROM files WHERE root=? AND kind='jpeg'",
                (root,)):
            r = raws.get((folder, stem))
            if not r:
                continue
            # камерный JPEG записан камерой одновременно с RAW; экспорт — позже
            if abs(r[1] - mtime) > 120:
                continue
            proj = project_of(root, folder)
            if project_year(proj, [mtime]) <= cutoff:
                continue   # в старых проектах JPEG — это то, что остаётся вместо RAW
            if (rating or 0) > 0 or label:
                continue
            by_project.setdefault(proj, []).append(
                Item(path, size, "есть RAW: " + os.path.basename(r[0])))
        groups = [Group(p, items) for p, items in by_project.items()]
        groups.sort(key=lambda g: -g.size)
        return groups

    # ---- старые проекты
    def old_projects(self) -> list[ProjectInfo]:
        con, root = self.con, self.root
        cutoff = time.localtime().tm_year - self.s.old_years
        side = _sidecars_index(con, root)
        per: dict[str, list[tuple]] = {}
        for row in con.execute(
                "SELECT path, folder, stem, kind, size, mtime, rating, label FROM files WHERE root=?", (root,)):
            per.setdefault(project_of(root, row[1]), []).append(row)
        out: list[ProjectInfo] = []
        for name, rows in per.items():
            raw_rows = [r for r in rows if r[3] == "raw"]
            if not raw_rows:
                continue
            year = project_year(name, [r[5] for r in raw_rows])
            if year > cutoff:
                continue
            p = ProjectInfo(name, year)
            p.total_bytes = sum(r[4] for r in rows)
            # Индекс JPEG/TIFF: имена и их префиксы (IMG_1-Edit, IMG_1_v2 -> IMG_1)
            out_stems: set[str] = set()
            same_folder: set[tuple[str, str]] = set()
            for r in rows:
                if r[3] in ("raw", "jpeg", "tiff", "image", "video"):
                    p.files.append((r[0], r[4], r[3], r[6], r[7]))
                if r[3] in ("jpeg", "tiff", "image"):
                    s = r[2]
                    out_stems.add(s)
                    for m in re.finditer(r"[-_ .(]", s):
                        out_stems.add(s[: m.start()])
                    same_folder.add((r[1], s))
                    if len(p.previews) < 400:
                        p.previews.append(r[0])
            for path, folder, stem, kind, size, mtime, rating, label in raw_rows:
                p.raw_count += 1
                p.raw_bytes += size
                valued = False
                if (rating or 0) > 0:
                    p.rated += 1
                    valued = True
                if label:
                    p.labeled += 1
                    valued = True
                has_jpeg = (folder, stem) in same_folder
                exported = stem in out_stems
                if exported and not has_jpeg:
                    p.exported += 1
                    valued = True
                if has_jpeg:
                    p.with_jpeg += 1
                extra = _sidecars_for(side, path, folder, stem)
                if extra:
                    p.extras[path] = extra
                item = Item(path, size, "", True, extra)
                p.all_raw.append(item)
                if valued:
                    continue
                p.unrated_raw.append(Item(path, size, "без звёзд и меток", True, extra))
                if has_jpeg or exported:
                    p.safe_raw.append(Item(path, size, "без звёзд и меток, есть JPEG", True, extra))
            out.append(p)
        out.sort(key=lambda p: (p.year, p.name))
        return out

    # ---- мусор
    def junk(self) -> list[Group]:
        con, root = self.con, self.root
        cats: dict[str, list[Item]] = {
            "Кэш Capture One (превью, создаются заново)": [],
            "Превью Lightroom (.lrdata, создаются заново)": [],
            "Служебные файлы Windows и macOS": [],
            "Сайдкары без своего снимка": [],
        }
        images: set[tuple[str, str]] = set()
        image_paths: set[str] = set()
        for path, folder, stem in con.execute(
                "SELECT path, folder, stem FROM files WHERE root=? AND kind!='sidecar' AND kind!='other'", (root,)):
            images.add((folder.lower(), stem))
            image_paths.add(path.lower())
        from metadata import image_for_cos
        for path, folder, name_stem, ext, size in con.execute(
                "SELECT path, folder, stem, ext, size FROM files WHERE root=?", (root,)):
            low = path.lower().replace("\\", "/")
            base = os.path.basename(low)
            if re.search(r"/capture ?one/cache/", low):
                cats["Кэш Capture One (превью, создаются заново)"].append(Item(path, size))
            elif ".lrdata/" in low:
                cats["Превью Lightroom (.lrdata, создаются заново)"].append(Item(path, size))
            elif base in ("thumbs.db", ".ds_store", "ehthumbs.db") or base.startswith("._"):
                cats["Служебные файлы Windows и macOS"].append(Item(path, size))
            elif ext == ".xmp":
                stem_noext = os.path.splitext(name_stem)[0]
                if (folder.lower(), name_stem) not in images and (folder.lower(), stem_noext) not in images:
                    cats["Сайдкары без своего снимка"].append(Item(path, size, "снимка нет"))
            elif ext == ".cos":
                img = image_for_cos(path)
                if img and img.lower() not in image_paths:
                    cats["Сайдкары без своего снимка"].append(Item(path, size, "снимка нет"))
        groups = [Group(k, v) for k, v in cats.items() if v]
        return groups
