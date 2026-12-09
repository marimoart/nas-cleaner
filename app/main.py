"""NAS Cleaner — окно программы."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
import traceback

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from PySide6.QtCore import QObject, QRectF, QRunnable, QSize, Qt, QThread, QThreadPool, QTimer, Signal
from PySide6.QtGui import QAction, QColor, QFont, QIcon, QPainter, QPen, QPixmap
from PySide6.QtWidgets import (
    QAbstractItemView, QApplication, QCheckBox, QComboBox, QFileDialog, QFrame, QGridLayout,
    QHBoxLayout, QHeaderView, QLabel, QLineEdit, QListWidget, QListWidgetItem, QMainWindow,
    QMessageBox, QProgressBar, QPushButton, QSizePolicy, QSpinBox, QSplitter, QStackedWidget,
    QTableWidget, QTableWidgetItem, QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget,
)

import analyzer
import metadata
import quarantine
import scanner
import updater
from preview import load_image
from version import UPDATE_REPO, VERSION

APP_NAME = "NAS Cleaner"
DATA_DIR = os.path.join(os.environ.get("LOCALAPPDATA") or os.path.expanduser("~/.local/share"), APP_NAME)
SETTINGS_FILE = os.path.join(DATA_DIR, "settings.json")
DB_FILE = os.path.join(DATA_DIR, "index.db")

TYPE_COLORS = {
    "raw": "#e8875b", "jpeg": "#4fa3e0", "tiff": "#9b7be0", "other": "#7f8a99",
}


def human(n: float) -> str:
    for unit in ("Б", "КБ", "МБ", "ГБ", "ТБ"):
        if abs(n) < 1024 or unit == "ТБ":
            return f"{n:.0f} {unit}" if unit in ("Б", "КБ") else f"{n:.1f} {unit}"
        n /= 1024
    return str(n)


def open_in_explorer(path: str) -> None:
    if sys.platform == "win32":
        if os.path.isfile(path):
            subprocess.Popen(["explorer", "/select,", os.path.normpath(path)])
        else:
            os.startfile(path if os.path.isdir(path) else os.path.dirname(path))  # type: ignore[attr-defined]
    else:
        subprocess.Popen(["xdg-open", path if os.path.isdir(path) else os.path.dirname(path)])


# ======================================================================== настройки

class Config:
    def __init__(self):
        self.archive_root = ""
        self.qroot = ""
        self.old_years = 4
        self.delete_now = False
        self.check_updates = True
        self.load()

    def load(self):
        try:
            with open(SETTINGS_FILE, encoding="utf-8") as f:
                self.__dict__.update(json.load(f))
        except (OSError, ValueError):
            pass

    def save(self):
        os.makedirs(DATA_DIR, exist_ok=True)
        with open(SETTINGS_FILE, "w", encoding="utf-8") as f:
            json.dump(self.__dict__, f, ensure_ascii=False, indent=2)

    @property
    def quarantine_root(self) -> str:
        return self.qroot or (quarantine.default_quarantine_root(self.archive_root) if self.archive_root else "")


# ======================================================================== фоновые задачи

class Worker(QThread):
    progress = Signal(str, int, int)
    partial = Signal(object)
    done = Signal(object)
    failed = Signal(str)

    def __init__(self, fn, *args):
        super().__init__()
        self.fn, self.args = fn, args
        self._stop = False

    def stop(self):
        self._stop = True

    def should_stop(self) -> bool:
        return self._stop

    def run(self):
        try:
            self.done.emit(self.fn(self, *self.args))
        except Exception:
            self.failed.emit(traceback.format_exc())


class ThumbSignals(QObject):
    ready = Signal(str, object, int)


class ThumbTask(QRunnable):
    def __init__(self, path: str, size: int, token: int, signals: ThumbSignals):
        super().__init__()
        self.path, self.size, self.token, self.signals = path, size, token, signals

    def run(self):
        img = load_image(self.path, QSize(self.size, self.size))
        self.signals.ready.emit(self.path, img, self.token)


# ======================================================================== карта места

class Treemap(QWidget):
    """Квадратная «карта места»: площадь прямоугольника = размер папки."""
    folderClicked = Signal(str)
    folderMenu = Signal(str, object)

    def __init__(self):
        super().__init__()
        self.rows: list[tuple] = []
        self.rects: list[tuple[QRectF, tuple]] = []
        self.hover = None
        self.setMouseTracking(True)
        self.setMinimumHeight(320)

    def set_rows(self, rows: list[tuple]):
        self.rows = [r for r in rows if r[1] > 0][:60]
        self.rects = []
        self.update()

    @staticmethod
    def _squarify(values, x, y, w, h):
        out = []
        vals = list(values)
        total = sum(v for v, _ in vals)
        if total <= 0:
            return out
        scale = w * h / total
        items = [(v * scale, k) for v, k in vals]

        def worst(row, side):
            s = sum(a for a, _ in row)
            mx = max(a for a, _ in row)
            mn = min(a for a, _ in row)
            return max(side * side * mx / (s * s), (s * s) / (side * side * mn))

        while items:
            side = min(w, h)
            row = [items.pop(0)]
            while items and worst(row + [items[0]], side) <= worst(row, side):
                row.append(items.pop(0))
            s = sum(a for a, _ in row)
            if w >= h:
                cw = s / h if h else 0
                cy = y
                for a, k in row:
                    ch = a / cw if cw else 0
                    out.append((QRectF(x, cy, cw, ch), k))
                    cy += ch
                x += cw
                w -= cw
            else:
                rh = s / w if w else 0
                cx = x
                for a, k in row:
                    cw2 = a / rh if rh else 0
                    out.append((QRectF(cx, y, cw2, rh), k))
                    cx += cw2
                y += rh
                h -= rh
        return out

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.fillRect(self.rect(), QColor("#1b1f27"))
        if not self.rows:
            p.setPen(QColor("#8892a0"))
            p.drawText(self.rect(), Qt.AlignCenter, "Карта появится после сканирования")
            return
        self.rects = self._squarify([(r[1], r) for r in self.rows], 0, 0, self.width(), self.height())
        f = QFont(self.font())
        for rect, r in self.rects:
            path, total, files, raw, jpeg, tiff, other = r
            dom = max((("raw", raw), ("jpeg", jpeg), ("tiff", tiff), ("other", other)), key=lambda t: t[1])[0]
            c = QColor(TYPE_COLORS[dom])
            if self.hover is r:
                c = c.lighter(125)
            inner = rect.adjusted(1.5, 1.5, -1.5, -1.5)
            p.setPen(Qt.NoPen)
            p.setBrush(c.darker(160))
            p.drawRoundedRect(inner, 6, 6)
            # полоска состава по типам внизу
            bar = QRectF(inner.left() + 6, inner.bottom() - 10, inner.width() - 12, 4)
            if bar.width() > 20 and inner.height() > 40:
                xx = bar.left()
                for k, v in (("raw", raw), ("jpeg", jpeg), ("tiff", tiff), ("other", other)):
                    ww = bar.width() * v / total if total else 0
                    p.setBrush(QColor(TYPE_COLORS[k]))
                    p.drawRect(QRectF(xx, bar.top(), ww, bar.height()))
                    xx += ww
            if inner.width() > 70 and inner.height() > 38:
                p.setPen(QColor("#ffffff"))
                f.setBold(True)
                f.setPointSizeF(9.5)
                p.setFont(f)
                name = os.path.basename(path)
                p.drawText(inner.adjusted(8, 6, -8, -6), Qt.AlignLeft | Qt.AlignTop,
                           p.fontMetrics().elidedText(name, Qt.ElideRight, int(inner.width() - 16)))
                f.setBold(False)
                p.setFont(f)
                p.setPen(QColor("#d5dbe3"))
                p.drawText(inner.adjusted(8, 24, -8, -6), Qt.AlignLeft | Qt.AlignTop, human(total))

    def _at(self, pos):
        for rect, r in self.rects:
            if rect.contains(pos):
                return r
        return None

    def mouseMoveEvent(self, e):
        r = self._at(e.position())
        if r is not self.hover:
            self.hover = r
            if r:
                path, total, files, raw, jpeg, tiff, other = r
                self.setToolTip(f"<b>{os.path.basename(path)}</b><br>{human(total)}, файлов: {files:,}"
                                f"<br>RAW {human(raw)} · JPEG {human(jpeg)} · TIFF {human(tiff)}"
                                f" · другое {human(other)}".replace(",", " "))
            self.update()

    def mouseDoubleClickEvent(self, e):
        r = self._at(e.position())
        if r and not r[0].endswith("(файлы в этой папке)"):
            self.folderClicked.emit(r[0])

    def contextMenuEvent(self, e):
        r = self._at(e.pos())
        if r and not r[0].endswith("(файлы в этой папке)"):
            self.folderMenu.emit(r[0], e.globalPos())


# ======================================================================== общие виджеты

def card(title: str, value: str = "—", accent: str = "#4fa3e0") -> tuple[QFrame, QLabel]:
    fr = QFrame()
    fr.setObjectName("card")
    lay = QVBoxLayout(fr)
    lay.setContentsMargins(16, 12, 16, 12)
    t = QLabel(title)
    t.setObjectName("cardTitle")
    v = QLabel(value)
    v.setObjectName("cardValue")
    v.setStyleSheet(f"color:{accent}")
    lay.addWidget(t)
    lay.addWidget(v)
    return fr, v


class PreviewPane(QWidget):
    def __init__(self):
        super().__init__()
        lay = QVBoxLayout(self)
        lay.setContentsMargins(8, 0, 0, 0)
        self.img = QLabel("Выберите файл,\nчтобы увидеть превью")
        self.img.setAlignment(Qt.AlignCenter)
        self.img.setMinimumSize(320, 260)
        self.img.setObjectName("preview")
        self.info = QLabel("")
        self.info.setWordWrap(True)
        self.info.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.btn = QPushButton("Показать в папке")
        self.btn.setEnabled(False)
        self.btn.clicked.connect(lambda: self.path and open_in_explorer(self.path))
        self.btn_open = QPushButton("Открыть файл")
        self.btn_open.setEnabled(False)
        self.btn_open.clicked.connect(self._open)
        lay.addWidget(self.img, 1)
        lay.addWidget(self.info)
        row = QHBoxLayout()
        row.addWidget(self.btn)
        row.addWidget(self.btn_open)
        lay.addLayout(row)
        self.path = None
        self.token = 0
        self.signals = ThumbSignals()
        self.signals.ready.connect(self._ready)

    def _open(self):
        if self.path and sys.platform == "win32":
            os.startfile(self.path)  # type: ignore[attr-defined]

    def show_file(self, path: str | None, info: str = ""):
        self.path = path
        self.token += 1
        self.btn.setEnabled(bool(path))
        self.btn_open.setEnabled(bool(path))
        self.info.setText(info)
        if not path:
            self.img.setPixmap(QPixmap())
            self.img.setText("Выберите файл,\nчтобы увидеть превью")
            return
        self.img.setText("Загружаю превью…")
        self.img.setPixmap(QPixmap())
        QThreadPool.globalInstance().start(ThumbTask(path, 900, self.token, self.signals))

    def _ready(self, path, img, token):
        if token != self.token:
            return
        if img.isNull():
            self.img.setText("Превью недоступно")
            return
        pm = QPixmap.fromImage(img).scaled(self.img.size(), Qt.KeepAspectRatio, Qt.SmoothTransformation)
        self.img.setPixmap(pm)


# ======================================================================== страница-список кандидатов

class CandidatePage(QWidget):
    """Группы файлов с галочками. Дочерние строки создаются при раскрытии группы."""
    moveRequested = Signal(list, str)

    def __init__(self, title: str, hint: str, action_title: str):
        super().__init__()
        self.action_title = action_title
        self.groups: list[analyzer.Group] = []
        self.unchecked: set[str] = set()
        self.group_off: set[int] = set()
        self._updating = False

        lay = QVBoxLayout(self)
        lay.setContentsMargins(24, 20, 24, 20)
        h = QLabel(title)
        h.setObjectName("h1")
        lay.addWidget(h)
        hl = QLabel(hint)
        hl.setObjectName("hint")
        hl.setWordWrap(True)
        lay.addWidget(hl)

        split = QSplitter()
        self.tree = QTreeWidget()
        self.tree.setHeaderLabels(["Файл", "Размер", "Пояснение"])
        self.tree.setUniformRowHeights(True)
        self.tree.setAlternatingRowColors(True)
        self.tree.header().setSectionResizeMode(0, QHeaderView.Stretch)
        self.tree.header().setSectionResizeMode(1, QHeaderView.ResizeToContents)
        self.tree.header().setSectionResizeMode(2, QHeaderView.Interactive)
        self.tree.setColumnWidth(2, 260)
        self.tree.itemExpanded.connect(self._expand)
        self.tree.itemChanged.connect(self._changed)
        self.tree.currentItemChanged.connect(self._current)
        split.addWidget(self.tree)
        self.preview = PreviewPane()
        split.addWidget(self.preview)
        split.setSizes([800, 380])
        lay.addWidget(split, 1)

        bar = QHBoxLayout()
        self.total = QLabel("")
        self.total.setObjectName("total")
        b_all = QPushButton("Отметить всё")
        b_all.clicked.connect(lambda: self._set_all(True))
        b_none = QPushButton("Снять всё")
        b_none.clicked.connect(lambda: self._set_all(False))
        self.go = QPushButton("Перенести отмеченное в карантин")
        self.go.setObjectName("primary")
        self.go.clicked.connect(self._go)
        bar.addWidget(self.total, 1)
        bar.addWidget(b_all)
        bar.addWidget(b_none)
        bar.addWidget(self.go)
        lay.addLayout(bar)

    def set_groups(self, groups: list[analyzer.Group]):
        self.groups = groups
        self.unchecked.clear()
        self.group_off.clear()
        self._updating = True
        self.tree.clear()
        for gi, g in enumerate(groups):
            it = QTreeWidgetItem([f"{g.title}   ({len(g.items)} шт.)", human(g.size),
                                  ("остаётся: " + g.keep) if g.keep else ""])
            it.setData(0, Qt.UserRole, ("g", gi))
            it.setFlags(it.flags() | Qt.ItemIsUserCheckable | Qt.ItemIsAutoTristate)
            it.setCheckState(0, Qt.Checked)
            it.setChildIndicatorPolicy(QTreeWidgetItem.ShowIndicator)
            f = it.font(0)
            f.setBold(True)
            it.setFont(0, f)
            self.tree.addTopLevelItem(it)
        self._updating = False
        self._recount()

    def _expand(self, it: QTreeWidgetItem):
        kind, gi = it.data(0, Qt.UserRole)
        if kind != "g" or it.childCount():
            return
        self._updating = True
        g = self.groups[gi]
        for ii, item in enumerate(g.items[:5000]):
            c = QTreeWidgetItem([item.path, human(item.size), item.reason])
            c.setData(0, Qt.UserRole, ("f", (gi, ii)))
            c.setFlags(c.flags() | Qt.ItemIsUserCheckable)
            on = gi not in self.group_off and item.path not in self.unchecked
            c.setCheckState(0, Qt.Checked if on else Qt.Unchecked)
            it.addChild(c)
        if len(g.items) > 5000:
            more = QTreeWidgetItem([f"… и ещё {len(g.items) - 5000} файлов (управляются галочкой группы)"])
            more.setData(0, Qt.UserRole, ("m", gi))
            it.addChild(more)
        self._updating = False

    def _changed(self, it: QTreeWidgetItem, col: int):
        if self._updating or col != 0:
            return
        kind, ref = it.data(0, Qt.UserRole)
        self._updating = True
        if kind == "g":
            gi = ref
            st = it.checkState(0)
            if st != Qt.PartiallyChecked:
                for item in self.groups[gi].items:
                    self.unchecked.discard(item.path)
                if st == Qt.Unchecked:
                    self.group_off.add(gi)
                else:
                    self.group_off.discard(gi)
        elif kind == "f":
            gi, ii = ref
            path = self.groups[gi].items[ii].path
            if it.checkState(0) == Qt.Checked:
                self.unchecked.discard(path)
                self.group_off.discard(gi)
            else:
                self.unchecked.add(path)
        self._updating = False
        self._recount()

    def _set_all(self, on: bool):
        self._updating = True
        self.unchecked.clear()
        self.group_off = set() if on else set(range(len(self.groups)))
        for i in range(self.tree.topLevelItemCount()):
            top = self.tree.topLevelItem(i)
            for j in range(top.childCount()):
                c = top.child(j)
                if c.flags() & Qt.ItemIsUserCheckable:
                    c.setCheckState(0, Qt.Checked if on else Qt.Unchecked)
            top.setCheckState(0, Qt.Checked if on else Qt.Unchecked)
        self._updating = False
        self._recount()

    def selected(self) -> list[tuple[str, int]]:
        out = []
        for gi, g in enumerate(self.groups):
            if gi in self.group_off:
                continue
            for item in g.items:
                if item.path not in self.unchecked:
                    out.append((item.path, item.size))
                    out += [(p, 0) for p in item.extra]
        return out

    def _recount(self):
        sel = self.selected()
        total = sum(s for _, s in sel)
        all_size = sum(g.size for g in self.groups)
        self.total.setText(f"Отмечено: {len(sel):,} файлов, {human(total)} из {human(all_size)}".replace(",", " "))
        self.go.setEnabled(bool(sel))

    def _current(self, it, _prev):
        if not it:
            return
        kind, ref = it.data(0, Qt.UserRole)
        if kind == "f":
            gi, ii = ref
            item = self.groups[gi].items[ii]
            self.preview.show_file(item.path, f"{item.path}\n{human(item.size)}  {item.reason}")
        elif kind == "g" and self.groups[ref].keep:
            self.preview.show_file(self.groups[ref].keep, "Этот файл остаётся:\n" + self.groups[ref].keep)

    def _go(self):
        self.moveRequested.emit(self.selected(), self.action_title)


# ======================================================================== старые проекты

DECISIONS = [
    ("keep", "Оставить всё"),
    ("safe", "Убрать RAW без оценок, где есть JPEG"),
    ("unrated", "Убрать все RAW без оценок"),
    ("all", "Убрать все RAW"),
]
DECISION_KEYS = [k for k, _ in DECISIONS]

COLS = [
    ("Проект", "Папка проекта"),
    ("Год", "Год съёмки по названию папки или по датам файлов"),
    ("RAW", "Сколько RAW-файлов в проекте"),
    ("Размер RAW", "Сколько места занимают RAW"),
    ("★", "RAW с рейтингом звёздами: не удаляются, кроме варианта «Убрать все RAW»"),
    ("Метки", "RAW с цветной меткой: не удаляются, кроме варианта «Убрать все RAW»"),
    ("Экспорт", "RAW, для которых найден экспорт (JPEG/TIFF с похожим именем): не удаляются, кроме «Убрать все RAW»"),
    ("Без оценок", "RAW без звёзд, меток и экспорта. Столько освободит вариант «Убрать все RAW без оценок»"),
    ("…и есть JPEG", "Из них те, у которых рядом есть JPEG или TIFF того же кадра. "
                     "Столько освободит вариант «Убрать RAW без оценок, где есть JPEG»"),
    ("Решение", "Что сделать с RAW этого проекта"),
]
C_NAME, C_YEAR, C_RAW, C_RAWB, C_STAR, C_LAB, C_EXP, C_UNR, C_SAFE, C_DEC = range(10)


class SortItem(QTableWidgetItem):
    """Ячейка, которая сортируется по числу, а показывает текст."""

    def __init__(self, text: str, key):
        super().__init__(text)
        self.setData(Qt.UserRole + 1, key)

    def __lt__(self, other):
        a, b = self.data(Qt.UserRole + 1), other.data(Qt.UserRole + 1)
        try:
            return a < b
        except TypeError:
            return str(a) < str(b)


class ProjectsPage(QWidget):
    moveRequested = Signal(list, str)

    def __init__(self):
        super().__init__()
        self.projects: list[analyzer.ProjectInfo] = []
        lay = QVBoxLayout(self)
        lay.setContentsMargins(24, 20, 24, 20)
        h = QLabel("Старые проекты")
        h.setObjectName("h1")
        lay.addWidget(h)
        self.hint = QLabel("")
        self.hint.setObjectName("hint")
        self.hint.setWordWrap(True)
        lay.addWidget(self.hint)

        tools = QHBoxLayout()
        self.search = QLineEdit()
        self.search.setPlaceholderText("Поиск по названию проекта…")
        self.search.setClearButtonEnabled(True)
        self.search.textChanged.connect(self._filter)
        tools.addWidget(self.search, 1)
        tools.addWidget(QLabel("Для выделенных проектов:"))
        self.bulk = QComboBox()
        for key, label in DECISIONS:
            self.bulk.addItem(label, key)
        self.bulk.setCurrentIndex(2)
        tools.addWidget(self.bulk)
        apply_btn = QPushButton("Применить")
        apply_btn.clicked.connect(self._apply_bulk)
        tools.addWidget(apply_btn)
        lay.addLayout(tools)

        split = QSplitter(Qt.Vertical)
        self.table = QTableWidget(0, len(COLS))
        self.table.setHorizontalHeaderLabels([c for c, _ in COLS])
        for i, (_, tip) in enumerate(COLS):
            self.table.horizontalHeaderItem(i).setToolTip(tip)
        self.table.verticalHeader().setVisible(False)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.setAlternatingRowColors(True)
        hh = self.table.horizontalHeader()
        hh.setSectionResizeMode(C_NAME, QHeaderView.Stretch)
        for c in range(1, len(COLS) - 1):
            hh.setSectionResizeMode(c, QHeaderView.ResizeToContents)
        hh.setSectionResizeMode(C_DEC, QHeaderView.Fixed)
        self.table.setColumnWidth(C_DEC, 250)
        hh.setMinimumSectionSize(40)
        hh.setSortIndicatorShown(True)
        hh.setSectionsClickable(True)
        self.table.currentCellChanged.connect(lambda r, *_: self._select(r))
        split.addWidget(self.table)

        bottom = QWidget()
        bl = QVBoxLayout(bottom)
        bl.setContentsMargins(0, 8, 0, 0)
        top_row = QHBoxLayout()
        self.proj_title = QLabel("Выберите проект, чтобы посмотреть кадры")
        self.proj_title.setObjectName("h2")
        self.open_btn = QPushButton("Открыть папку проекта")
        self.open_btn.setEnabled(False)
        self.open_btn.clicked.connect(self._open_folder)
        top_row.addWidget(self.proj_title, 1)
        top_row.addWidget(self.open_btn)
        bl.addLayout(top_row)
        frow = QHBoxLayout()
        self.f_kind = QComboBox()
        for key, label in (("all", "Все файлы"), ("raw", "Только RAW"), ("unrated", "RAW без оценок"),
                           ("out", "JPEG, TIFF, PSD")):
            self.f_kind.addItem(label, key)
        self.f_kind.currentIndexChanged.connect(lambda _: self._fill_files())
        self.f_sort = QComboBox()
        self.f_sort.addItem("По имени", "name")
        self.f_sort.addItem("Сначала большие", "size")
        self.f_sort.currentIndexChanged.connect(lambda _: self._fill_files())
        b_chk = QPushButton("Отметить показанные")
        b_chk.clicked.connect(lambda: self._check_visible(True))
        b_unchk = QPushButton("Снять отметки")
        b_unchk.clicked.connect(lambda: self._check_visible(False))
        self.f_info = QLabel("")
        self.f_info.setObjectName("total")
        self.f_go = QPushButton("Убрать отмеченные файлы")
        self.f_go.setObjectName("primary")
        self.f_go.setEnabled(False)
        self.f_go.clicked.connect(self._go_files)
        frow.addWidget(QLabel("Показать:"))
        frow.addWidget(self.f_kind)
        frow.addWidget(self.f_sort)
        frow.addWidget(b_chk)
        frow.addWidget(b_unchk)
        frow.addWidget(self.f_info, 1)
        frow.addWidget(self.f_go)
        bl.addLayout(frow)
        self.grid = QListWidget()
        self.grid.setViewMode(QListWidget.IconMode)
        self.grid.setIconSize(QSize(180, 120))
        self.grid.setResizeMode(QListWidget.Adjust)
        self.grid.setMovement(QListWidget.Static)
        self.grid.setSpacing(6)
        self.grid.setUniformItemSizes(True)
        self.grid.setWordWrap(True)
        self.grid.itemDoubleClicked.connect(
            lambda it: sys.platform == "win32" and os.startfile(it.data(Qt.UserRole)))  # type: ignore
        self.grid.itemChanged.connect(self._file_checked)
        self.grid.verticalScrollBar().valueChanged.connect(lambda _: self._lazy_timer.start(120))
        bl.addWidget(self.grid, 1)
        split.addWidget(bottom)
        split.setSizes([400, 360])
        self.checked_files: dict[str, int] = {}
        self.loaded: set[str] = set()
        self._filling = False
        self._lazy_timer = QTimer(self)
        self._lazy_timer.setSingleShot(True)
        self._lazy_timer.timeout.connect(self._load_visible)
        lay.addWidget(split, 1)

        bar = QHBoxLayout()
        self.total = QLabel("")
        self.total.setObjectName("total")
        self.go = QPushButton("Перенести выбранные RAW в карантин")
        self.go.setObjectName("primary")
        self.go.clicked.connect(self._go)
        bar.addWidget(self.total, 1)
        bar.addWidget(self.go)
        lay.addLayout(bar)

        self.token = 0
        self.signals = ThumbSignals()
        self.signals.ready.connect(self._thumb)
        self.pool = QThreadPool()
        self.pool.setMaxThreadCount(4)
        self.current: analyzer.ProjectInfo | None = None
        self.root = ""
        self._placeholder = self._make_placeholder()

    @staticmethod
    def _make_placeholder() -> QIcon:
        pm = QPixmap(180, 140)
        pm.fill(QColor("#1f2530"))
        p = QPainter(pm)
        p.setPen(QColor("#6b7480"))
        p.drawText(pm.rect(), Qt.AlignCenter, "загрузка…")
        p.end()
        return QIcon(pm)

    # ---- данные
    def set_projects(self, projects: list[analyzer.ProjectInfo], root: str, years: int):
        # сохраняем уже принятые решения при повторном анализе
        old = {p.name: p.decision for p in self.projects}
        for p in projects:
            p.decision = old.get(p.name, p.decision)
        self.root = root
        self.projects = projects
        self.hint.setText(
            f"Проекты старше {years} лет. Программа ничего не решает за вас: выберите действие в колонке «Решение» "
            "или выделите несколько проектов (Ctrl/Shift + щелчок) и примените действие сразу ко всем. "
            "Щелчок по заголовку колонки сортирует таблицу, например по размеру RAW. "
            "Кадры со звёздами, цветной меткой или экспортом остаются при всех вариантах, кроме «Убрать все RAW». "
            "Сайдкары (.xmp, .cos) уходят вместе со своим RAW.")
        hh = self.table.horizontalHeader()
        sort_col, sort_order = hh.sortIndicatorSection(), hh.sortIndicatorOrder()
        self.table.setSortingEnabled(False)
        self.table.clearContents()
        self.table.setRowCount(len(projects))
        for r, p in enumerate(projects):
            cells = [
                SortItem(p.name, p.name.lower()),
                SortItem(str(p.year), p.year),
                SortItem(f"{p.raw_count:,}".replace(",", " "), p.raw_count),
                SortItem(human(p.raw_bytes), p.raw_bytes),
                SortItem(str(p.rated), p.rated),
                SortItem(str(p.labeled), p.labeled),
                SortItem(str(p.exported), p.exported),
                SortItem(human(p.unrated_bytes), p.unrated_bytes),
                SortItem(human(p.safe_bytes), p.safe_bytes),
                SortItem("", DECISION_KEYS.index(p.decision)),
            ]
            cells[0].setData(Qt.UserRole, r)          # номер проекта в self.projects
            for c, it in enumerate(cells):
                if c:
                    it.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
                self.table.setItem(r, c, it)
            combo = QComboBox()
            for key, label in DECISIONS:
                combo.addItem(label, key)
            combo.setCurrentIndex(DECISION_KEYS.index(p.decision))
            combo.currentIndexChanged.connect(lambda _i, p=p, combo=combo: self._decide(p, combo))
            self.table.setCellWidget(r, C_DEC, combo)
        self.table.setSortingEnabled(True)
        if sort_col >= 0 and self.table.property("sorted"):
            self.table.sortItems(sort_col, sort_order)
        else:
            self.table.sortItems(C_RAWB, Qt.DescendingOrder)   # по умолчанию самые объёмные сверху
        self.table.setProperty("sorted", True)
        self._filter(self.search.text())
        self._recount()

    def project_at(self, row: int) -> analyzer.ProjectInfo | None:
        it = self.table.item(row, C_NAME)
        if it is None:
            return None
        idx = it.data(Qt.UserRole)
        return self.projects[idx] if idx is not None and 0 <= idx < len(self.projects) else None

    def _row_of(self, p: analyzer.ProjectInfo) -> int:
        idx = self.projects.index(p)
        for r in range(self.table.rowCount()):
            it = self.table.item(r, C_NAME)
            if it and it.data(Qt.UserRole) == idx:
                return r
        return -1

    def _decide(self, p, combo):
        p.decision = combo.currentData()
        r = self._row_of(p)
        if r >= 0:
            self.table.item(r, C_DEC).setData(Qt.UserRole + 1, DECISION_KEYS.index(p.decision))
        self._recount()

    def _apply_bulk(self):
        rows = sorted({i.row() for i in self.table.selectionModel().selectedRows()})
        if not rows:
            QMessageBox.information(self, APP_NAME, "Сначала выделите проекты в таблице (Ctrl или Shift + щелчок).")
            return
        key = self.bulk.currentData()
        for r in rows:
            combo = self.table.cellWidget(r, C_DEC)
            if combo:
                combo.setCurrentIndex(DECISION_KEYS.index(key))   # вызовет _decide

    def _filter(self, text: str):
        t = text.strip().lower()
        for r in range(self.table.rowCount()):
            it = self.table.item(r, C_NAME)
            self.table.setRowHidden(r, bool(t) and (it is None or t not in it.text().lower()))

    def show_project(self, folder: str) -> bool:
        """Выделяет проект, к которому относится папка (вызывается с карты места)."""
        folder = os.path.normpath(folder)
        best, best_len = -1, -1
        for r in range(self.table.rowCount()):
            p = self.project_at(r)
            if not p:
                continue
            path = os.path.normpath(os.path.join(self.root, p.name))
            if (folder == path or folder.startswith(path + os.sep) or path.startswith(folder + os.sep)) \
                    and len(path) > best_len:
                best, best_len = r, len(path)
        if best < 0:
            return False
        self.search.clear()
        self.table.selectRow(best)
        self.table.scrollToItem(self.table.item(best, C_NAME), QAbstractItemView.PositionAtCenter)
        return True

    def selected(self) -> list[tuple[str, int]]:
        out = []
        for p in self.projects:
            for it in p.items_for(p.decision):
                out.append((it.path, it.size))
                out += [(x, 0) for x in it.extra]
        return out

    def _recount(self):
        sel = self.selected()
        n = sum(1 for p in self.projects if p.decision != "keep")
        self.total.setText(
            f"Решений: {n} из {len(self.projects)} проектов · выбрано к переносу {human(sum(s for _, s in sel))}"
            f" · без оценок всего {human(sum(p.unrated_bytes for p in self.projects))}")
        self.go.setEnabled(bool(sel))

    # ---- файлы проекта
    def _select(self, row: int):
        p = self.project_at(row)
        if not p or p is self.current:
            return
        self.current = p
        self.open_btn.setEnabled(True)
        self.proj_title.setText(
            f"{p.name}  ·  {p.year}  ·  RAW: {p.raw_count} ({human(p.raw_bytes)}), JPEG/TIFF рядом: {p.with_jpeg}")
        self._fill_files()

    def _fill_files(self):
        p = self.current
        self.grid.clear()
        self.token += 1
        self.pool.clear()
        self.loaded.clear()
        if not p:
            return
        kind = self.f_kind.currentData()
        files = p.files
        if kind == "raw":
            files = [f for f in files if f[2] == "raw"]
        elif kind == "unrated":
            unr = {i.path for i in p.unrated_raw}
            files = [f for f in files if f[0] in unr]
        elif kind == "out":
            files = [f for f in files if f[2] in ("jpeg", "tiff", "image")]
        if self.f_sort.currentData() == "size":
            files = sorted(files, key=lambda f: -f[1])
        else:
            files = sorted(files, key=lambda f: os.path.basename(f[0]).lower())
        self._filling = True
        for path, size, k, rating, label in files[:3000]:
            marks = ""
            if (rating or 0) > 0:
                marks += "  " + "★" * min(rating, 5)
            if label:
                marks += "  ●"
            it = QListWidgetItem(self._placeholder, f"{os.path.basename(path)}\n{human(size)}{marks}")
            it.setData(Qt.UserRole, path)
            it.setData(Qt.UserRole + 1, size)
            it.setToolTip(f"{path}\n{human(size)}")
            it.setSizeHint(QSize(196, 178))
            it.setFlags(it.flags() | Qt.ItemIsUserCheckable)
            it.setCheckState(Qt.Checked if path in self.checked_files else Qt.Unchecked)
            self.grid.addItem(it)
        self._filling = False
        if len(files) > 3000:
            self.f_info.setText(f"Показаны первые 3000 из {len(files)}")
        self._update_files_info()
        self._lazy_timer.start(50)

    def _load_visible(self):
        vp = self.grid.viewport().rect()
        n = 0
        for i in range(self.grid.count()):
            it = self.grid.item(i)
            path = it.data(Qt.UserRole)
            if path in self.loaded:
                continue
            if self.grid.visualItemRect(it).intersects(vp.adjusted(0, -200, 0, 600)):
                self.loaded.add(path)
                self.pool.start(ThumbTask(path, 200, self.token, self.signals))
                n += 1

    def resizeEvent(self, e):
        super().resizeEvent(e)
        if hasattr(self, "_lazy_timer"):
            self._lazy_timer.start(150)

    def _thumb(self, path, img, token):
        if token != self.token:
            return
        if img.isNull():
            pm = QPixmap(180, 120)
            pm.fill(QColor("#1f2530"))
            pt = QPainter(pm)
            pt.setPen(QColor("#6b7480"))
            pt.drawText(pm.rect(), Qt.AlignCenter, os.path.splitext(path)[1].upper().lstrip(".") or "файл")
            pt.end()
        else:
            pm = QPixmap.fromImage(img)
        for i in range(self.grid.count()):
            it = self.grid.item(i)
            if it.data(Qt.UserRole) == path:
                it.setIcon(QIcon(pm))
                break

    def _file_checked(self, it: QListWidgetItem):
        if self._filling:
            return
        path = it.data(Qt.UserRole)
        if it.checkState() == Qt.Checked:
            self.checked_files[path] = it.data(Qt.UserRole + 1) or 0
        else:
            self.checked_files.pop(path, None)
        self._update_files_info()

    def _check_visible(self, on: bool):
        self._filling = True
        for i in range(self.grid.count()):
            it = self.grid.item(i)
            it.setCheckState(Qt.Checked if on else Qt.Unchecked)
            path = it.data(Qt.UserRole)
            if on:
                self.checked_files[path] = it.data(Qt.UserRole + 1) or 0
            else:
                self.checked_files.pop(path, None)
        self._filling = False
        self._update_files_info()

    def _update_files_info(self):
        n = len(self.checked_files)
        self.f_info.setText(f"Отмечено файлов: {n}, {human(sum(self.checked_files.values()))}" if n else "")
        self.f_go.setEnabled(bool(n))

    def _go_files(self):
        out = []
        extras = {}
        for p in self.projects:
            extras.update(p.extras)
        for path, size in self.checked_files.items():
            out.append((path, size))
            out += [(x, 0) for x in extras.get(path, [])]
        self.moveRequested.emit(out, "Отдельные файлы")

    def clear_checked(self):
        self.checked_files.clear()
        self._update_files_info()

    def _open_folder(self):
        if self.current:
            open_in_explorer(os.path.join(self.root, self.current.name))

    def _go(self):
        self.moveRequested.emit(self.selected(), "Старые RAW: " + ", ".join(
            p.name for p in self.projects if p.decision != "keep")[:200])


# ======================================================================== главное окно

class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.cfg = Config()
        self.con = scanner.open_db(DB_FILE)
        quarantine.ensure_schema(self.con)
        self.worker: Worker | None = None
        self.analysis_running = False
        self.map_path = ""

        self.setWindowTitle(f"{APP_NAME} {VERSION}")
        self.resize(1360, 860)
        central = QWidget()
        self.setCentralWidget(central)
        outer = QHBoxLayout(central)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        side = QFrame()
        side.setObjectName("side")
        side.setFixedWidth(230)
        sl = QVBoxLayout(side)
        sl.setContentsMargins(12, 18, 12, 12)
        logo = QLabel(f"<b>NAS</b> Cleaner")
        logo.setObjectName("logo")
        sl.addWidget(logo)
        self.nav = QListWidget()
        self.nav.setObjectName("nav")
        for name in ["Обзор", "Дубликаты", "JPEG рядом с RAW", "Старые проекты", "Мусор", "Карантин", "Настройки"]:
            self.nav.addItem(QListWidgetItem(name))
        sl.addWidget(self.nav, 1)
        ver = QLabel(f"Версия {VERSION}")
        ver.setObjectName("hint")
        sl.addWidget(ver)
        outer.addWidget(side)

        self.stack = QStackedWidget()
        outer.addWidget(self.stack, 1)
        self.nav.currentRowChanged.connect(self.stack.setCurrentIndex)

        self._build_overview()
        self.dups = CandidatePage(
            "Точные дубликаты",
            "Файлы с одинаковым содержимым (проверено побайтно по хешу), лежащие в разных местах. "
            "В каждой группе один файл остаётся: с рейтингом, в папке сессии или самый старый. "
            "Его путь виден справа от группы.", "Дубликаты")
        self.pairs = CandidatePage(
            "Камерные JPEG рядом с RAW",
            "В свежих проектах камера сохраняла JPEG вместе с RAW. RAW остаётся, лишний JPEG можно убрать. "
            "Экспортированные JPEG (созданные позже) и кадры со звёздами или метками сюда не попадают. "
            "В старых проектах JPEG не трогаем: он остаётся вместо RAW.", "JPEG рядом с RAW")
        self.projects = ProjectsPage()
        self.junk = CandidatePage(
            "Мусор",
            "Кэши и превью Capture One и Lightroom (программы создадут их заново), служебные файлы "
            "Windows и macOS, сайдкары без своего снимка. Каталоги Lightroom и настройки сессий не трогаются.",
            "Мусор")
        for page in (self.dups, self.pairs, self.projects, self.junk):
            page.moveRequested.connect(self.move_files)
            self.stack.addWidget(page)
        self._build_quarantine()
        self._build_settings()
        self._update_action_labels()
        self.nav.setCurrentRow(0)

        if self.cfg.archive_root:
            QTimer.singleShot(200, self.refresh_map)
            if self.con.execute("SELECT 1 FROM files LIMIT 1").fetchone():
                QTimer.singleShot(400, lambda: self.run_pipeline(scan=False))
        if self.cfg.check_updates and UPDATE_REPO:
            QTimer.singleShot(3000, lambda: self.check_updates(silent=True))

    # ---------------------------------------------------------------- обзор
    def _build_overview(self):
        page = QWidget()
        lay = QVBoxLayout(page)
        lay.setContentsMargins(24, 20, 24, 20)
        lay.setSpacing(12)
        h = QLabel("Обзор архива")
        h.setObjectName("h1")
        lay.addWidget(h)

        row = QHBoxLayout()
        self.root_edit = QLineEdit(self.cfg.archive_root)
        self.root_edit.setPlaceholderText(r"Папка архива, например Z:\Photo")
        pick = QPushButton("Выбрать…")
        pick.clicked.connect(self._pick_root)
        self.scan_btn = QPushButton("Сканировать")
        self.scan_btn.setObjectName("primary")
        self.scan_btn.clicked.connect(lambda: self.run_pipeline(scan=True))
        self.stop_btn = QPushButton("Остановить")
        self.stop_btn.setEnabled(False)
        self.stop_btn.clicked.connect(self._stop)
        row.addWidget(self.root_edit, 1)
        row.addWidget(pick)
        row.addWidget(self.scan_btn)
        row.addWidget(self.stop_btn)
        lay.addLayout(row)

        self.status = QLabel("Сканирование только читает файлы, на NAS ничего не меняется.")
        self.status.setObjectName("hint")
        self.bar = QProgressBar()
        self.bar.setTextVisible(False)
        self.bar.setFixedHeight(6)
        lay.addWidget(self.status)
        lay.addWidget(self.bar)

        grid = QGridLayout()
        grid.setSpacing(12)
        self.c_total = card("Всего в архиве", accent="#e6e9ee")
        self.c_raw = card("RAW", accent=TYPE_COLORS["raw"])
        self.c_jpeg = card("JPEG", accent=TYPE_COLORS["jpeg"])
        self.c_tiff = card("TIFF", accent=TYPE_COLORS["tiff"])
        self.c_dups = card("Дубликаты", accent="#5fd08f")
        self.c_pairs = card("JPEG рядом с RAW", accent="#5fd08f")
        self.c_old = card("Старые RAW без оценок", accent="#5fd08f")
        self.c_junk = card("Мусор", accent="#5fd08f")
        for i, (fr, _) in enumerate([self.c_total, self.c_raw, self.c_jpeg, self.c_tiff]):
            grid.addWidget(fr, 0, i)
        for i, (fr, _) in enumerate([self.c_dups, self.c_pairs, self.c_old, self.c_junk]):
            grid.addWidget(fr, 1, i)
            fr.setCursor(Qt.PointingHandCursor)
            fr.mousePressEvent = lambda _e, n=i + 1: self.nav.setCurrentRow(n)
        lay.addLayout(grid)

        mrow = QHBoxLayout()
        self.map_title = QLabel("Карта места")
        self.map_title.setObjectName("h2")
        self.up_btn = QPushButton("↑ Наверх")
        self.up_btn.clicked.connect(self._map_up)
        legend = QLabel("  ".join(
            f"<span style='color:{c}'>■</span> {n}" for n, c in
            (("RAW", TYPE_COLORS["raw"]), ("JPEG", TYPE_COLORS["jpeg"]), ("TIFF", TYPE_COLORS["tiff"]),
             ("другое", TYPE_COLORS["other"]))))
        legend.setObjectName("hint")
        mrow.addWidget(self.map_title, 1)
        mrow.addWidget(legend)
        mrow.addWidget(self.up_btn)
        lay.addLayout(mrow)
        self.treemap = Treemap()
        self.treemap.folderClicked.connect(self._map_into)
        self.treemap.folderMenu.connect(self._map_menu)
        lay.addWidget(self.treemap, 1)
        tip = QLabel("Двойной щелчок открывает папку внутри карты. Правый щелчок: найти проект в «Старых проектах» "
                     "или открыть папку в Проводнике.")
        tip.setObjectName("hint")
        lay.addWidget(tip)
        self.stack.addWidget(page)

    def _pick_root(self):
        d = QFileDialog.getExistingDirectory(self, "Папка архива", self.root_edit.text() or "Z:\\")
        if d:
            self.root_edit.setText(os.path.normpath(d))

    def _map_menu(self, path, pos):
        from PySide6.QtWidgets import QMenu
        m = QMenu(self)
        a_in = m.addAction("Открыть внутри карты")
        a_proj = m.addAction("Показать в «Старых проектах»")
        a_exp = m.addAction("Открыть в Проводнике")
        act = m.exec(pos)
        if act is a_in:
            self._map_into(path)
        elif act is a_exp:
            open_in_explorer(path)
        elif act is a_proj:
            if self.projects.show_project(path):
                self.nav.setCurrentRow(3)
            elif not self.projects.projects:
                QMessageBox.information(
                    self, APP_NAME, "Список старых проектов ещё не готов: анализ идёт. "
                    "Подождите, пока в карточках появятся цифры, и попробуйте снова.")
            else:
                QMessageBox.information(
                    self, APP_NAME, "Эта папка не входит в старые проекты: она моложе "
                    f"{self.cfg.old_years} лет или в ней нет RAW. Срок можно изменить в настройках.")

    def _map_into(self, path):
        self.map_path = path
        self.refresh_map()

    def _map_up(self):
        root = os.path.normpath(self.cfg.archive_root)
        if self.map_path and os.path.normpath(self.map_path) != root:
            self.map_path = os.path.dirname(self.map_path)
            self.refresh_map()

    def refresh_map(self):
        root = os.path.normpath(self.cfg.archive_root) if self.cfg.archive_root else ""
        if not root:
            return
        if not self.map_path or not os.path.normpath(self.map_path).startswith(root):
            self.map_path = root
        rows = scanner.children_sizes(self.con, self.map_path)
        self.treemap.set_rows(rows)
        rel = os.path.relpath(self.map_path, root)
        self.map_title.setText("Карта места" + ("" if rel == "." else "  ›  " + rel.replace(os.sep, "  ›  ")))
        self.up_btn.setEnabled(rel != ".")
        tot = self.con.execute("SELECT bytes, files, raw, jpeg, tiff FROM dirs WHERE path=?", (root,)).fetchone()
        if tot:
            self.c_total[1].setText(f"{human(tot[0])}")
            self.c_raw[1].setText(human(tot[2]))
            self.c_jpeg[1].setText(human(tot[3]))
            self.c_tiff[1].setText(human(tot[4]))

    # ---------------------------------------------------------------- конвейер
    def run_pipeline(self, scan: bool):
        root = os.path.normpath(self.root_edit.text().strip()) if self.root_edit.text().strip() else ""
        if not root or not os.path.isdir(root):
            QMessageBox.warning(self, APP_NAME, "Папка архива не найдена. Проверьте путь и что диск NAS подключён.")
            return
        if root != self.cfg.archive_root:
            self.cfg.archive_root = root
            self.cfg.save()
            self.map_path = ""
        settings = analyzer.Settings(old_years=self.cfg.old_years)

        def job(w: Worker, root: str, settings, do_scan: bool):
            con = scanner.open_db(DB_FILE)
            res = {}
            if do_scan:
                t0 = time.time()

                def sp(p):
                    rate = p.files / max(time.time() - t0, 1)
                    w.progress.emit(f"Сканирую: {p.files:,} файлов, {human(p.bytes)} · {rate:.0f} файлов/с · "
                                    f"{p.current}".replace(",", " "), 0, 0)
                scanner.scan(con, root, sp, w.should_stop)
                if w.should_stop():
                    return None
                w.progress.emit("Считаю размеры папок…", 0, 0)
                scanner.build_dir_sizes(con, root)
                w.progress.emit("Читаю звёзды и метки из сайдкаров…", 0, 0)
                metadata.read_ratings(con, root, lambda i, n: w.progress.emit(
                    f"Читаю звёзды и метки: {i:,} из {n:,}".replace(",", " "), i, n), w.should_stop)
            an = analyzer.Analyzer(con, root, settings, lambda t, i, n: w.progress.emit(
                f"{t}: {i:,} из {n:,}".replace(",", " "), i, n), w.should_stop)
            w.progress.emit("Ищу мусор…", 0, 0)
            res["junk"] = an.junk()
            w.progress.emit("Ищу JPEG рядом с RAW…", 0, 0)
            res["pairs"] = an.raw_jpeg_pairs()
            w.progress.emit("Разбираю старые проекты…", 0, 0)
            res["projects"] = an.old_projects()
            w.partial.emit(dict(res))          # показываем результаты, не дожидаясь долгой проверки дубликатов
            res["dups"] = an.duplicates()
            con.close()
            return res

        self.analysis_running = True
        w = Worker(job, root, settings, scan)
        w.partial.connect(self._pipeline_partial)
        self._start(w, self._pipeline_done)

    def _start(self, w: Worker, on_done):
        if self.worker and self.worker.isRunning():
            QMessageBox.information(self, APP_NAME, "Подождите, пока закончится текущая операция.")
            return
        self.worker = w
        w.progress.connect(self._progress)
        w.done.connect(on_done)
        w.failed.connect(self._failed)
        w.finished.connect(self._finished)
        self.scan_btn.setEnabled(False)
        self.stop_btn.setEnabled(True)
        self.bar.setRange(0, 0)
        w.start()

    def _progress(self, text, i, n):
        self.status.setText(text)
        if n:
            self.bar.setRange(0, n)
            self.bar.setValue(i)
        else:
            self.bar.setRange(0, 0)

    def _finished(self):
        self.scan_btn.setEnabled(True)
        self.stop_btn.setEnabled(False)
        self.bar.setRange(0, 1)
        self.bar.setValue(1)

    def _failed(self, tb):
        self.status.setText("Ошибка, подробности в окне.")
        QMessageBox.critical(self, APP_NAME, "Что-то пошло не так:\n\n" + tb[-2000:])

    def _stop(self):
        if self.worker:
            self.worker.stop()
            self.status.setText("Останавливаю…")

    def _pipeline_partial(self, res):
        self.pairs.set_groups(res["pairs"])
        self.junk.set_groups(res["junk"])
        self.projects.set_projects(res["projects"], self.cfg.archive_root, self.cfg.old_years)
        self.c_pairs[1].setText(human(sum(g.size for g in res["pairs"])))
        self.c_old[1].setText(human(sum(p.unrated_bytes for p in res["projects"])))
        self.c_junk[1].setText(human(sum(g.size for g in res["junk"])))
        self.c_dups[1].setText("ищу…")

    def _pipeline_done(self, res):
        self.analysis_running = False
        if not res:
            self.status.setText("Остановлено. Уже прочитанное сохранено, следующее сканирование продолжит быстрее.")
            self.refresh_map()
            return
        self.dups.set_groups(res["dups"])
        self.c_dups[1].setText(human(sum(g.size for g in res["dups"])))
        self.status.setText("Готово. Откройте разделы слева, чтобы посмотреть и выбрать, что убрать.")
        self.refresh_map()

    # ---------------------------------------------------------------- карантин
    def move_files(self, items: list, title: str):
        items = list(dict.fromkeys((p, s) for p, s in items))
        if not items:
            return
        total = sum(s for _, s in items)
        root = self.cfg.archive_root
        n = f"{len(items):,}".replace(",", " ")
        if self.cfg.delete_now:
            box = QMessageBox(self)
            box.setIcon(QMessageBox.Warning)
            box.setWindowTitle(APP_NAME)
            box.setText(f"Удалить навсегда {n} файлов ({human(total)})?")
            box.setInformativeText("Карантин выключен в настройках: файлы будут стёрты с NAS сразу, "
                                   "вернуть их из программы будет нельзя.")
            yes = box.addButton("Удалить навсегда", QMessageBox.DestructiveRole)
            box.addButton("Отмена", QMessageBox.RejectRole)
            box.exec()
            if box.clickedButton() is not yes:
                return

            def job(w: Worker):
                con = scanner.open_db(DB_FILE)
                r = quarantine.delete_files(con, items, title, lambda i, n: w.progress.emit(
                    f"Удаляю: {i:,} из {n:,}".replace(",", " "), i, n))
                scanner.build_dir_sizes(con, root)
                con.close()
                return r + (True,)
        else:
            qroot = self.cfg.quarantine_root
            ans = QMessageBox.question(
                self, APP_NAME,
                f"Перенести {n} файлов ({human(total)}) в карантин?\n\n{qroot}\n\n"
                "Файлы не удаляются. Их можно вернуть на место в разделе «Карантин».")
            if ans != QMessageBox.Yes:
                return

            def job(w: Worker):
                con = scanner.open_db(DB_FILE)
                r = quarantine.move_to_quarantine(con, root, qroot, items, title, lambda i, n: w.progress.emit(
                    f"Переношу в карантин: {i:,} из {n:,}".replace(",", " "), i, n))
                scanner.build_dir_sizes(con, root)
                con.close()
                return r + (False,)

        self._start(Worker(job), self._moved)

    def _update_action_labels(self):
        verb = "Удалить" if self.cfg.delete_now else "Перенести"
        tail = "навсегда" if self.cfg.delete_now else "в карантин"
        for page in (self.dups, self.pairs, self.junk):
            page.go.setText(f"{verb} отмеченное {tail}")
        self.projects.go.setText(f"{verb} выбранные RAW {tail}")
        self.projects.f_go.setText(("Удалить" if self.cfg.delete_now else "Убрать") + " отмеченные файлы")

    def _moved(self, res):
        moved, size, errors, deleted = res
        self.projects.clear_checked()
        msg = (f"{'Удалено' if deleted else 'Перенесено в карантин'} {moved:,} файлов, "
               f"{human(size)}.").replace(",", " ")
        if errors:
            msg += f"\n\nНе удалось перенести {len(errors)}:\n" + "\n".join(f"{p}: {e}" for p, e in errors[:10])
        QMessageBox.information(self, APP_NAME, msg)
        self.refresh_batches()
        self.run_pipeline(scan=False)

    def _build_quarantine(self):
        page = QWidget()
        lay = QVBoxLayout(page)
        lay.setContentsMargins(24, 20, 24, 20)
        h = QLabel("Карантин")
        h.setObjectName("h1")
        lay.addWidget(h)
        self.q_hint = QLabel("")
        self.q_hint.setObjectName("hint")
        self.q_hint.setWordWrap(True)
        lay.addWidget(self.q_hint)
        self.q_table = QTableWidget(0, 5)
        self.q_table.setHorizontalHeaderLabels(["Когда", "Что", "Файлов", "Размер", "Статус"])
        self.q_table.verticalHeader().setVisible(False)
        self.q_table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.q_table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.q_table.horizontalHeader().setSectionResizeMode(1, QHeaderView.Stretch)
        lay.addWidget(self.q_table, 1)
        row = QHBoxLayout()
        b_open = QPushButton("Открыть папку карантина")
        b_open.clicked.connect(self._open_q)
        b_restore = QPushButton("Вернуть выбранную партию на место")
        b_restore.setObjectName("primary")
        b_restore.clicked.connect(self._restore)
        row.addStretch(1)
        row.addWidget(b_open)
        row.addWidget(b_restore)
        lay.addLayout(row)
        self.stack.addWidget(page)
        self.refresh_batches()

    def refresh_batches(self):
        self.q_hint.setText(
            f"Папка карантина: {self.cfg.quarantine_root or '(появится после выбора архива)'}\n"
            "Каждый перенос — отдельная партия с журналом (_журнал.tsv). Когда убедитесь, что всё в порядке, "
            "удалите папку партии в Проводнике: тогда место освободится окончательно.")
        rows = quarantine.list_batches(self.con)
        self.q_table.setRowCount(len(rows))
        self._batches = rows
        for r, (bid, created, title, qroot, files, size, restored) in enumerate(rows):
            vals = [time.strftime("%d.%m.%Y %H:%M", time.localtime(created)), title, str(files), human(size),
                    "удалено навсегда" if not qroot else "возвращено" if restored else "в карантине"]
            for c, v in enumerate(vals):
                self.q_table.setItem(r, c, QTableWidgetItem(v))

    def _open_q(self):
        q = self.cfg.quarantine_root
        if q and os.path.isdir(q):
            open_in_explorer(q)
        else:
            QMessageBox.information(self, APP_NAME, "Карантин пока пуст.")

    def _restore(self):
        r = self.q_table.currentRow()
        if r < 0:
            return
        bid = self._batches[r][0]
        if QMessageBox.question(self, APP_NAME, "Вернуть все файлы этой партии на прежние места?") != QMessageBox.Yes:
            return

        def job(w: Worker):
            con = scanner.open_db(DB_FILE)
            res = quarantine.restore_batch(con, bid, lambda i, n: w.progress.emit(
                f"Возвращаю: {i} из {n}", i, n))
            con.close()
            return res

        def done(res):
            ok, errors = res
            msg = f"Возвращено файлов: {ok}."
            if errors:
                msg += f"\nНе удалось: {len(errors)}\n" + "\n".join(f"{p}: {e}" for p, e in errors[:10])
            QMessageBox.information(self, APP_NAME, msg + "\n\nЗапустите сканирование, чтобы обновить списки.")
            self.refresh_batches()

        self._start(Worker(job), done)

    # ---------------------------------------------------------------- настройки
    def _build_settings(self):
        page = QWidget()
        lay = QVBoxLayout(page)
        lay.setContentsMargins(24, 20, 24, 20)
        lay.setSpacing(14)
        h = QLabel("Настройки")
        h.setObjectName("h1")
        lay.addWidget(h)

        r1 = QHBoxLayout()
        r1.addWidget(QLabel("Старые проекты — старше, лет:"))
        self.s_years = QSpinBox()
        self.s_years.setRange(1, 30)
        self.s_years.setValue(self.cfg.old_years)
        r1.addWidget(self.s_years)
        r1.addStretch(1)
        lay.addLayout(r1)

        r2 = QHBoxLayout()
        r2.addWidget(QLabel("Папка карантина:"))
        self.s_q = QLineEdit(self.cfg.qroot)
        self.s_q.setPlaceholderText("по умолчанию рядом с архивом: " + quarantine.QUARANTINE_DIR_NAME)
        r2.addWidget(self.s_q, 1)
        lay.addLayout(r2)
        qh = QLabel("Карантин должен быть на том же диске NAS, что и архив: тогда перенос мгновенный. "
                    "Не кладите его внутрь папки архива, иначе Jotta будет заново загружать файлы.")
        qh.setObjectName("hint")
        qh.setWordWrap(True)
        lay.addWidget(qh)

        self.s_del = QCheckBox("Удалять сразу, без карантина")
        self.s_del.setChecked(self.cfg.delete_now)
        lay.addWidget(self.s_del)
        dh = QLabel("Файлы будут стираться с NAS сразу, вернуть их кнопкой будет нельзя. "
                    "Если на Synology для общей папки включена корзина (#recycle), удалённое попадёт туда. "
                    "Перед каждым удалением программа всё равно спросит подтверждение.")
        dh.setObjectName("hint")
        dh.setWordWrap(True)
        lay.addWidget(dh)

        self.s_upd = QCheckBox("Проверять обновления при запуске")
        self.s_upd.setChecked(self.cfg.check_updates)
        lay.addWidget(self.s_upd)
        r3 = QHBoxLayout()
        save = QPushButton("Сохранить")
        save.setObjectName("primary")
        save.clicked.connect(self._save_settings)
        upd = QPushButton("Проверить обновления сейчас")
        upd.clicked.connect(lambda: self.check_updates(silent=False))
        r3.addWidget(save)
        r3.addWidget(upd)
        r3.addStretch(1)
        lay.addLayout(r3)
        lay.addStretch(1)
        about = QLabel(f"{APP_NAME} {VERSION}. Индекс архива хранится на этом компьютере: {DATA_DIR}")
        about.setObjectName("hint")
        about.setWordWrap(True)
        lay.addWidget(about)
        self.stack.addWidget(page)

    def _save_settings(self):
        changed = self.s_years.value() != self.cfg.old_years
        self.cfg.old_years = self.s_years.value()
        self.cfg.delete_now = self.s_del.isChecked()
        self._update_action_labels()
        self.cfg.qroot = self.s_q.text().strip()
        self.cfg.check_updates = self.s_upd.isChecked()
        self.cfg.save()
        self.refresh_batches()
        if changed and self.cfg.archive_root:
            self.run_pipeline(scan=False)
        QMessageBox.information(self, APP_NAME, "Сохранено.")

    def check_updates(self, silent: bool):
        if not UPDATE_REPO:
            if not silent:
                QMessageBox.information(self, APP_NAME, "Проверка обновлений в этой сборке не настроена.")
            return

        def job(w):
            return updater.check()

        def done(info):
            if not info:
                if not silent:
                    QMessageBox.information(self, APP_NAME, f"У вас последняя версия ({VERSION}).")
                return
            if QMessageBox.question(
                    self, APP_NAME, f"Доступна версия {info['version']} (у вас {VERSION}).\n\n"
                                    f"{info['notes'][:800]}\n\nОбновить сейчас?") == QMessageBox.Yes:
                def dl(w):
                    updater.download_and_run(info["url"], lambda d, t: w.progress.emit(
                        f"Скачиваю обновление: {human(d)} из {human(t)}", d, t))
                    return True
                w2 = Worker(dl)
                w2.done.connect(lambda _: QApplication.quit())
                self._start(w2, lambda _: None)

        w = Worker(job)
        if silent:
            w.failed.disconnect() if False else None
            w.done.connect(done)
            w.start()
            self._upd_worker = w
        else:
            self._start(w, done)


STYLE = """
* { font-family: 'Segoe UI', 'Inter', sans-serif; font-size: 10pt; color: #e6e9ee; }
QMainWindow, QWidget { background: #14171d; }
QLabel { background: transparent; }
#side { background: #0f1216; border-right: 1px solid #232832; }
#logo { font-size: 17pt; padding: 4px 8px 18px 8px; color: #ffffff; }
#nav { background: transparent; border: none; outline: none; }
#nav::item { padding: 10px 12px; border-radius: 8px; margin: 2px 0; color: #b8c0cc; }
#nav::item:selected { background: #233044; color: #ffffff; }
#nav::item:hover:!selected { background: #1a2029; }
#h1 { font-size: 18pt; font-weight: 600; color: #ffffff; }
#h2 { font-size: 12pt; font-weight: 600; }
#hint { color: #8892a0; }
#total { color: #cfd6df; font-weight: 600; }
#card { background: #1b1f27; border: 1px solid #262c37; border-radius: 12px; }
#cardTitle { color: #8892a0; background: transparent; }
#cardValue { font-size: 18pt; font-weight: 600; background: transparent; }
#preview { background: #0f1216; border-radius: 10px; color: #6b7480; }
QPushButton { background: #222833; border: 1px solid #2e3542; border-radius: 8px; padding: 8px 14px; }
QPushButton:hover { background: #2a3140; }
QPushButton:disabled { color: #5c6470; }
QPushButton#primary { background: #2f7de1; border: none; color: white; font-weight: 600; }
QPushButton#primary:hover { background: #3b8af0; }
QPushButton#primary:disabled { background: #2a3a52; color: #8b98aa; }
QLineEdit, QSpinBox, QComboBox { background: #1b1f27; border: 1px solid #2e3542; border-radius: 8px; padding: 6px 8px; }
QTreeWidget, QTableWidget, QListWidget { background: #171b22; alternate-background-color: #1a1f27;
    border: 1px solid #262c37; border-radius: 10px; gridline-color: #262c37; }
QHeaderView::section { background: #1b1f27; border: none; border-bottom: 1px solid #262c37; padding: 6px; color: #9aa4b2; }
QTreeWidget::item:selected, QTableWidget::item:selected, QListWidget::item:selected { background: #233044; }
QListWidget::indicator, QTreeWidget::indicator { width: 16px; height: 16px; border: 1px solid #5c6678;
    border-radius: 4px; background: #11151b; }
QListWidget::indicator:checked, QTreeWidget::indicator:checked { background: #2f7de1; border-color: #2f7de1;
    image: none; }
QTreeWidget::indicator:indeterminate { background: #2a4a75; border-color: #2f7de1; }
QProgressBar { background: #1b1f27; border: none; border-radius: 3px; }
QProgressBar::chunk { background: #2f7de1; border-radius: 3px; }
QSplitter::handle { background: transparent; }
QToolTip { background: #232a35; border: 1px solid #36404f; padding: 6px; }
QScrollBar:vertical { background: transparent; width: 10px; }
QScrollBar::handle:vertical { background: #2e3542; border-radius: 5px; min-height: 30px; }
QScrollBar::add-line, QScrollBar::sub-line { height: 0; }
"""


def main():
    if sys.platform == "win32":
        try:
            import ctypes
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("NASCleaner.App")
        except Exception:
            pass
    app = QApplication(sys.argv)
    app.setApplicationName(APP_NAME)
    icon_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "icon.ico")
    if os.path.exists(icon_path):
        app.setWindowIcon(QIcon(icon_path))
    app.setStyleSheet(STYLE)
    w = MainWindow()
    w.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
