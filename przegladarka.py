# -*- coding: utf-8 -*-
"""Przeglądarka zdjęć – prosty program do przeglądania i wyszukiwania zdjęć
ułożonych w folderach: ROK\\RRRR-MM-DD Miejsce\\Urządzenie\\plik."""
import os, re, sys, json, hashlib, subprocess, datetime, threading
from pathlib import Path

from PIL import Image, ImageOps
from PySide6.QtCore import (Qt, QAbstractListModel, QModelIndex, QSize, QObject, Signal,
                            QRunnable, QThreadPool, QThread, QTimer, QRect)
from PySide6.QtGui import (QImage, QPixmap, QPainter, QColor, QFont, QIcon, QKeySequence,
                           QShortcut, QAction)
from PySide6.QtWidgets import (QApplication, QMainWindow, QWidget, QSplitter, QTreeWidget,
                               QTreeWidgetItem, QListView, QLineEdit, QVBoxLayout, QHBoxLayout,
                               QLabel, QComboBox, QCheckBox, QPushButton, QFileDialog, QDialog,
                               QTableWidget, QTableWidgetItem, QHeaderView, QMessageBox,
                               QInputDialog, QProgressBar, QMenu, QSlider, QStyle)

APP_NAME = "Przeglądarka zdjęć"
VERSION = "1.0"
CFG_DIR = Path(os.environ.get("APPDATA", str(Path.home()))) / "PrzegladarkaZdjec"
THUMB_DIR = Path(os.environ.get("LOCALAPPDATA", str(CFG_DIR))) / "PrzegladarkaZdjec" / "miniatury"
CFG_FILE = CFG_DIR / "ustawienia.json"
INDEX_FILE = CFG_DIR / "indeks.json"

IMG_EXT = {".jpg", ".jpeg", ".png", ".tif", ".tiff", ".bmp", ".gif", ".webp"}
RAW_EXT = {".raf", ".rw2", ".dng", ".cr2", ".cr3", ".nef", ".arw", ".orf"}
VID_EXT = {".mp4", ".mov", ".avi", ".mts", ".m4v", ".3gp", ".mkv"}
DEFAULT_DEVICES = {"CLT-L29": "P20 Pro", "X-S20": "Fuji X-S20", "DMC-TZ60": "TZ60",
                   "LG-H815": "LG G4", "DSC-H55": "Sony H55", "Pixel 8 Pro": "Pixel 8 Pro"}
EVENT_RE = re.compile(r"^(\d{4}-\d{2}-\d{2})\s*(.*)$")
THUMB = 240


# ---------------------------------------------------------------- ustawienia
def load_json(path, default):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default


def save_json(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=1)
    os.replace(tmp, path)


class Settings:
    def __init__(self):
        d = load_json(CFG_FILE, {})
        self.root = d.get("folder", "")
        self.devices = {**DEFAULT_DEVICES, **d.get("urzadzenia", {})}
        self.favorites = set(d.get("ulubione", []))
        self.show_raw = d.get("pokaz_raw", False)
        self.show_dups = d.get("pokaz_duplikaty", False)
        self.thumb = d.get("rozmiar_miniatur", 180)

    def save(self):
        save_json(CFG_FILE, {"folder": self.root, "urzadzenia": self.devices,
                             "ulubione": sorted(self.favorites), "pokaz_raw": self.show_raw,
                             "pokaz_duplikaty": self.show_dups, "rozmiar_miniatur": self.thumb})


# ---------------------------------------------------------------- dane o zdjęciu
class Photo:
    __slots__ = ("rel", "path", "name", "ext", "kind", "event", "event_dir", "event_date",
                 "place", "year", "folder_device", "model", "taken", "group", "has_raw", "hay")

    def device(self, devmap):
        if self.model:
            return devmap.get(self.model, self.model)
        return self.folder_device or "Nieznane"


def describe(root, rel):
    """Na podstawie ścieżki ustala rok, wydarzenie (dzień), miejsce i folder urządzenia."""
    p = Photo()
    p.rel = rel
    p.path = os.path.join(root, rel)
    parts = re.split(r"[\\/]", rel)
    p.name = parts[-1]
    p.ext = os.path.splitext(p.name)[1].lower()
    p.kind = "raw" if p.ext in RAW_EXT else "video" if p.ext in VID_EXT else "img"
    dirs = parts[:-1]
    p.group = "main"
    if dirs and dirs[0].startswith("_Duplikaty"):
        p.group = "dup"
    elif dirs and dirs[0].lower() == "albumy":
        p.group = "album"
    p.event = p.event_dir = p.event_date = None
    p.place = ""
    p.folder_device = None
    for i, d in enumerate(dirs):
        m = EVENT_RE.match(d)
        if m and p.group == "main":
            p.event, p.event_dir = d, os.sep.join(dirs[:i + 1])
            p.event_date, p.place = m.group(1), m.group(2).strip()
            rest = [x for x in dirs[i + 1:] if x.upper() != "RAW"]
            if rest:
                p.folder_device = rest[0]
            break
    if p.event is None:
        if p.group == "album":
            p.event = "Album: " + (dirs[1] if len(dirs) > 1 else "bez nazwy")
            p.event_dir = os.sep.join(dirs[:2])
        elif p.group == "dup":
            p.event = "Duplikaty"
            p.event_dir = dirs[0]
        else:
            p.event = dirs[-1] if dirs else "(główny folder)"
            p.event_dir = os.sep.join(dirs)
            p.place = p.event
    p.year = p.event_date[:4] if p.event_date else None
    if p.group == "main" and p.year is None and dirs and re.fullmatch(r"\d{4}", dirs[0]):
        p.year = dirs[0]
    p.model = None
    p.taken = None
    p.has_raw = False
    p.hay = ""
    return p


def read_exif(path):
    model, taken = None, None
    try:
        with Image.open(path) as im:
            ex = im.getexif()
            model = (ex.get(0x0110) or "").strip("\x00 ").strip() or None
            sub = ex.get_ifd(0x8769)
            t = sub.get(0x9003) or ex.get(0x0132)
            if t and not str(t).startswith("0000"):
                taken = str(t).strip("\x00 ")[:19].replace(":", "-", 2)
    except Exception:
        pass
    return model, taken


# ---------------------------------------------------------------- skanowanie w tle
class Scanner(QThread):
    progress = Signal(int, int)
    done = Signal(list)

    def __init__(self, root):
        super().__init__()
        self.root = root

    def run(self):
        root = self.root
        cache = load_json(INDEX_FILE, {})
        cache = cache.get("pliki", {}) if cache.get("folder") == root else {}
        files = []
        for dp, dn, fn in os.walk(root):
            dn.sort()
            for f in fn:
                ext = os.path.splitext(f)[1].lower()
                if ext in IMG_EXT or ext in RAW_EXT or ext in VID_EXT:
                    files.append(os.path.relpath(os.path.join(dp, f), root))
        photos, newcache = [], {}
        total = len(files)
        for i, rel in enumerate(files):
            p = describe(root, rel)
            try:
                st = os.stat(p.path)
                sig = [st.st_size, int(st.st_mtime)]
            except OSError:
                continue
            c = cache.get(rel)
            if c and c[0] == sig:
                p.model, p.taken = c[1], c[2]
            else:
                if p.kind == "img":
                    p.model, p.taken = read_exif(p.path)
                if not p.taken:
                    p.taken = name_date(p.name) or datetime.datetime.fromtimestamp(
                        sig[1]).strftime("%Y-%m-%d %H:%M:%S")
            newcache[rel] = [sig, p.model, p.taken]
            photos.append(p)
            if i % 200 == 0:
                self.progress.emit(i, total)
        try:
            save_json(INDEX_FILE, {"folder": root, "pliki": newcache})
        except Exception:
            pass
        self.done.emit(photos)


def name_date(name):
    m = re.search(r"(20\d\d|19\d\d)(\d\d)(\d\d)[_ ]?(\d\d)(\d\d)(\d\d)", name)
    if m:
        y, mo, d, h, mi, s = m.groups()
        if 1 <= int(mo) <= 12 and 1 <= int(d) <= 31:
            return f"{y}-{mo}-{d} {h}:{mi}:{s}"
    return None


# ---------------------------------------------------------------- miniatury
def placeholder(text, size=THUMB, color="#3a3f47"):
    img = QImage(size, int(size * 0.75), QImage.Format_RGB32)
    img.fill(QColor(color))
    pt = QPainter(img)
    pt.setPen(QColor("#d8dde3"))
    f = QFont()
    f.setPointSize(16)
    f.setBold(True)
    pt.setFont(f)
    pt.drawText(img.rect(), Qt.AlignCenter, text)
    pt.end()
    return img


def thumb_file(path):
    try:
        st = os.stat(path)
        key = f"{path}|{st.st_size}|{int(st.st_mtime)}"
    except OSError:
        key = path
    return THUMB_DIR / (hashlib.md5(key.encode("utf-8")).hexdigest() + ".jpg")


def make_thumb(path):
    tf = thumb_file(path)
    if tf.exists():
        img = QImage(str(tf))
        if not img.isNull():
            return img
    with Image.open(path) as im:
        im.draft("RGB", (THUMB * 2, THUMB * 2))
        im = ImageOps.exif_transpose(im)
        im = im.convert("RGB")
        im.thumbnail((THUMB, THUMB))
        THUMB_DIR.mkdir(parents=True, exist_ok=True)
        im.save(tf, "JPEG", quality=82)
    return QImage(str(tf))


class ThumbSignals(QObject):
    ready = Signal(str, QImage)


class ThumbJob(QRunnable):
    def __init__(self, path, signals):
        super().__init__()
        self.path, self.signals = path, signals

    def run(self):
        try:
            img = make_thumb(self.path)
        except Exception:
            img = placeholder("?")
        self.signals.ready.emit(self.path, img)


class PhotoModel(QAbstractListModel):
    def __init__(self, win):
        super().__init__()
        self.win = win
        self.items = []
        self.cache = {}
        self.order = []
        self.pending = set()
        self.pool = QThreadPool()
        self.pool.setMaxThreadCount(max(2, min(6, os.cpu_count() or 2)))
        self.sig = ThumbSignals()
        self.sig.ready.connect(self.on_ready)
        self.ph_img = QIcon(QPixmap.fromImage(placeholder("…")))
        self.ph_vid = QIcon(QPixmap.fromImage(placeholder("▶ FILM", color="#1f4e79")))
        self.ph_raw = QIcon(QPixmap.fromImage(placeholder("RAW", color="#5b3a29")))
        self.row_of = {}

    def set_items(self, items):
        self.beginResetModel()
        self.items = items
        self.row_of = {p.path: i for i, p in enumerate(items)}
        self.pool.clear()
        self.pending.clear()
        self.endResetModel()

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.items)

    def data(self, idx, role):
        if not idx.isValid():
            return None
        p = self.items[idx.row()]
        if role == Qt.DisplayRole:
            star = "★ " if p.rel in self.win.st.favorites else ""
            t = p.taken[11:16] if p.taken and len(p.taken) >= 16 else ""
            return f"{star}{t}  {p.name}" if t else f"{star}{p.name}"
        if role == Qt.DecorationRole:
            if p.kind == "video":
                return self.ph_vid
            if p.kind == "raw":
                return self.ph_raw
            pm = self.cache.get(p.path)
            if pm is not None:
                return pm
            if p.path not in self.pending:
                self.pending.add(p.path)
                self.pool.start(ThumbJob(p.path, self.sig))
            return self.ph_img
        if role == Qt.ToolTipRole:
            return tooltip(p, self.win.st.devices)
        return None

    def on_ready(self, path, img):
        self.pending.discard(path)
        self.cache[path] = QIcon(QPixmap.fromImage(img))
        self.order.append(path)
        if len(self.order) > 3000:
            old = self.order.pop(0)
            self.cache.pop(old, None)
        r = self.row_of.get(path)
        if r is not None:
            ix = self.index(r)
            self.dataChanged.emit(ix, ix, [Qt.DecorationRole])


def tooltip(p, devmap):
    lines = [p.name, f"Data: {p.taken or '—'}", f"Miejsce: {p.place or '—'}",
             f"Urządzenie: {p.device(devmap)}"]
    if p.has_raw:
        lines.append("Jest też plik RAW")
    return "\n".join(lines)


# ---------------------------------------------------------------- podgląd pełnoekranowy
class Viewer(QDialog):
    def __init__(self, win, items, row):
        super().__init__(win)
        self.win, self.items, self.row = win, items, row
        self.setWindowTitle(APP_NAME)
        self.setStyleSheet("QDialog{background:#111;} QLabel{color:#eee;} "
                           "QPushButton{background:#2b2f36;color:#eee;border:0;padding:8px 14px;"
                           "border-radius:6px;font-size:14px;} QPushButton:hover{background:#3d434c;}")
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        bar = QHBoxLayout()
        bar.setContentsMargins(10, 8, 10, 4)
        self.b_prev = QPushButton("◀")
        self.b_next = QPushButton("▶")
        self.b_fav = QPushButton("☆ Ulubione")
        b_dir = QPushButton("Folder")
        b_open = QPushButton("Otwórz w programie")
        b_close = QPushButton("✕")
        for b in (self.b_prev, self.b_next, self.b_fav):
            bar.addWidget(b)
        bar.addStretch(1)
        for b in (b_dir, b_open, b_close):
            bar.addWidget(b)
        lay.addLayout(bar)
        self.pic = QLabel(alignment=Qt.AlignCenter)
        self.pic.setMinimumSize(200, 200)
        lay.addWidget(self.pic, 1)
        self.info = QLabel(alignment=Qt.AlignCenter)
        self.info.setStyleSheet("font-size:15px;padding:8px;")
        lay.addWidget(self.info)
        self.b_prev.clicked.connect(lambda: self.go(-1))
        self.b_next.clicked.connect(lambda: self.go(1))
        self.b_fav.clicked.connect(self.toggle_fav)
        b_dir.clicked.connect(lambda: show_in_folder(self.cur().path))
        b_open.clicked.connect(lambda: open_file(self.cur().path))
        b_close.clicked.connect(self.close)
        self.full = None
        self.loaded.connect(self.on_loaded)
        self.showFullScreen()
        self.load()

    def cur(self):
        return self.items[self.row]

    def keyPressEvent(self, e):
        k = e.key()
        if k in (Qt.Key_Right, Qt.Key_Space, Qt.Key_PageDown):
            self.go(1)
        elif k in (Qt.Key_Left, Qt.Key_Backspace, Qt.Key_PageUp):
            self.go(-1)
        elif k == Qt.Key_Home:
            self.row = 0
            self.load()
        elif k == Qt.Key_End:
            self.row = len(self.items) - 1
            self.load()
        elif k in (Qt.Key_F, Qt.Key_U):
            self.toggle_fav()
        elif k == Qt.Key_Escape:
            self.close()
        else:
            super().keyPressEvent(e)

    def wheelEvent(self, e):
        self.go(-1 if e.angleDelta().y() > 0 else 1)

    def mouseDoubleClickEvent(self, e):
        self.close()

    def go(self, d):
        n = self.row + d
        if 0 <= n < len(self.items):
            self.row = n
            self.load()

    def toggle_fav(self):
        self.win.toggle_fav([self.cur()])
        self.update_info()

    def update_info(self):
        p = self.cur()
        fav = p.rel in self.win.st.favorites
        self.b_fav.setText("★ Ulubione" if fav else "☆ Ulubione")
        dev = p.device(self.win.st.devices)
        raw = "   •   jest też RAW" if p.has_raw else ""
        self.info.setText(f"{self.row + 1} / {len(self.items)}   •   {p.taken or ''}   •   "
                          f"{p.place or p.event}   •   {dev}   •   {p.name}{raw}")

    def load(self):
        p = self.cur()
        self.update_info()
        self.b_prev.setEnabled(self.row > 0)
        self.b_next.setEnabled(self.row < len(self.items) - 1)
        if p.kind != "img":
            self.full = None
            txt = "▶  Film – kliknij „Otwórz w programie”" if p.kind == "video" else \
                "Plik RAW – kliknij „Otwórz w programie”"
            self.pic.setPixmap(QPixmap())
            self.pic.setText(txt)
            self.pic.setStyleSheet("font-size:22px;color:#aaa;")
            return
        self.pic.setStyleSheet("")
        cached = self.win.model.cache.get(p.path)
        if cached:
            self.full = cached.pixmap(THUMB, THUMB)
            self.fit()
        want = p.path
        scr = self.screen().size() if self.screen() else QSize(1920, 1080)

        def work():
            try:
                with Image.open(want) as im:
                    im.draft("RGB", (scr.width(), scr.height()))
                    im = ImageOps.exif_transpose(im).convert("RGB")
                    im.thumbnail((scr.width() * 2, scr.height() * 2))
                    data = im.tobytes("raw", "RGB")
                    q = QImage(data, im.width, im.height, im.width * 3, QImage.Format_RGB888).copy()
            except Exception:
                q = placeholder("Nie można otworzyć", 600)
            self.loaded.emit(want, q)
        threading.Thread(target=work, daemon=True).start()

    loaded = Signal(str, QImage)

    def on_loaded(self, path, img):
        if path == self.cur().path:
            self.full = QPixmap.fromImage(img)
            self.fit()

    def fit(self):
        if self.full:
            self.pic.setPixmap(self.full.scaled(self.pic.size(), Qt.KeepAspectRatio,
                                                Qt.SmoothTransformation))

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self.fit()


def show_in_folder(path):
    if sys.platform.startswith("win"):
        subprocess.Popen(["explorer", "/select,", os.path.normpath(path)])
    else:
        open_file(os.path.dirname(path))


def open_file(path):
    try:
        if sys.platform.startswith("win"):
            os.startfile(path)  # type: ignore[attr-defined]
        else:
            subprocess.Popen(["xdg-open", path])
    except Exception as e:
        QMessageBox.warning(None, APP_NAME, f"Nie udało się otworzyć pliku:\n{e}")


# ---------------------------------------------------------------- okno urządzeń
class DevicesDialog(QDialog):
    def __init__(self, win, counts):
        super().__init__(win)
        self.setWindowTitle("Urządzenia")
        self.resize(560, 420)
        lay = QVBoxLayout(self)
        lay.addWidget(QLabel("Program sam rozpoznaje aparat lub telefon po modelu zapisanym w zdjęciu.\n"
                             "Nowe urządzenie pojawi się tu samo – wpisz tylko, jak ma się nazywać."))
        self.t = QTableWidget(0, 3)
        self.t.setHorizontalHeaderLabels(["Model zapisany w zdjęciu", "Nazwa w programie", "Zdjęć"])
        self.t.horizontalHeader().setSectionResizeMode(0, QHeaderView.Stretch)
        self.t.horizontalHeader().setSectionResizeMode(1, QHeaderView.Stretch)
        self.t.verticalHeader().setVisible(False)
        for model, n in sorted(counts.items(), key=lambda x: -x[1]):
            r = self.t.rowCount()
            self.t.insertRow(r)
            a = QTableWidgetItem(model)
            a.setFlags(Qt.ItemIsEnabled)
            self.t.setItem(r, 0, a)
            self.t.setItem(r, 1, QTableWidgetItem(win.st.devices.get(model, model)))
            c = QTableWidgetItem(str(n))
            c.setFlags(Qt.ItemIsEnabled)
            self.t.setItem(r, 2, c)
        lay.addWidget(self.t)
        bl = QHBoxLayout()
        bl.addStretch(1)
        ok = QPushButton("Zapisz")
        cancel = QPushButton("Anuluj")
        bl.addWidget(ok)
        bl.addWidget(cancel)
        lay.addLayout(bl)
        ok.clicked.connect(self.accept)
        cancel.clicked.connect(self.reject)

    def result_map(self):
        out = {}
        for r in range(self.t.rowCount()):
            m = self.t.item(r, 0).text()
            n = (self.t.item(r, 1).text() or m).strip()
            out[m] = n or m
        return out


# ---------------------------------------------------------------- okno główne
ROLE_KEY = Qt.UserRole + 1


class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.st = Settings()
        self.photos = []
        self.setWindowTitle(APP_NAME)
        self.resize(1400, 860)
        self.build_ui()
        QTimer.singleShot(50, self.start)

    # ---------- interfejs
    def build_ui(self):
        top = QWidget()
        tl = QHBoxLayout(top)
        tl.setContentsMargins(8, 8, 8, 4)
        self.search = QLineEdit()
        self.search.setPlaceholderText("Szukaj: miejsce, rok, data (np. 2019-05), urządzenie, nazwa pliku…")
        self.search.setClearButtonEnabled(True)
        self.search.setMinimumHeight(34)
        self.search.setStyleSheet("font-size:15px;padding:2px 8px;")
        tl.addWidget(self.search, 3)
        tl.addWidget(QLabel("Urządzenie:"))
        self.dev = QComboBox()
        self.dev.setMinimumWidth(150)
        tl.addWidget(self.dev)
        self.fav_only = QCheckBox("★ Tylko ulubione")
        tl.addWidget(self.fav_only)
        self.more = QPushButton("Więcej ▾")
        menu = QMenu(self)
        self.a_raw = QAction("Pokaż pliki RAW", self, checkable=True, checked=self.st.show_raw)
        self.a_dup = QAction("Pokaż folder _Duplikaty", self, checkable=True, checked=self.st.show_dups)
        menu.addAction(self.a_raw)
        menu.addAction(self.a_dup)
        menu.addSeparator()
        menu.addAction("Urządzenia – nazwy…", self.edit_devices)
        menu.addAction("Wybierz folder ze zdjęciami…", self.choose_root)
        menu.addAction("Odśwież (nowe zdjęcia)", self.start)
        menu.addSeparator()
        menu.addAction("Pomoc", self.help)
        self.more.setMenu(menu)
        tl.addWidget(self.more)

        self.tree = QTreeWidget()
        self.tree.setHeaderHidden(True)
        self.tree.setMinimumWidth(260)
        self.tree.setStyleSheet("QTreeWidget{font-size:13px;} QTreeWidget::item{padding:3px;}")
        self.tree.setContextMenuPolicy(Qt.CustomContextMenu)
        self.tree.customContextMenuRequested.connect(self.tree_menu)

        self.model = PhotoModel(self)
        self.grid = QListView()
        self.grid.setViewMode(QListView.IconMode)
        self.grid.setResizeMode(QListView.Adjust)
        self.grid.setMovement(QListView.Static)
        self.grid.setUniformItemSizes(True)
        self.grid.setLayoutMode(QListView.Batched)
        self.grid.setBatchSize(300)
        self.grid.setSpacing(6)
        self.grid.setWordWrap(True)
        self.grid.setSelectionMode(QListView.ExtendedSelection)
        self.grid.setModel(self.model)
        self.grid.setStyleSheet("QListView{background:#20242a;color:#cfd5dc;font-size:11px;}"
                                "QListView::item:selected{background:#3b6ea5;}")
        self.grid.doubleClicked.connect(lambda ix: self.open_viewer(ix.row()))
        self.grid.activated.connect(lambda ix: self.open_viewer(ix.row()))
        self.grid.setContextMenuPolicy(Qt.CustomContextMenu)
        self.grid.customContextMenuRequested.connect(self.grid_menu)
        self.apply_thumb_size(self.st.thumb)

        right = QWidget()
        rl = QVBoxLayout(right)
        rl.setContentsMargins(0, 0, 0, 0)
        head = QHBoxLayout()
        self.title = QLabel()
        self.title.setStyleSheet("font-size:17px;font-weight:bold;padding:4px 6px;")
        head.addWidget(self.title, 1)
        head.addWidget(QLabel("Miniatury:"))
        self.size_sl = QSlider(Qt.Horizontal)
        self.size_sl.setRange(110, 260)
        self.size_sl.setValue(self.st.thumb)
        self.size_sl.setFixedWidth(130)
        self.size_sl.valueChanged.connect(self.apply_thumb_size)
        head.addWidget(self.size_sl)
        rl.addLayout(head)
        rl.addWidget(self.grid, 1)

        split = QSplitter()
        split.addWidget(self.tree)
        split.addWidget(right)
        split.setStretchFactor(1, 1)
        split.setSizes([300, 1100])

        central = QWidget()
        cl = QVBoxLayout(central)
        cl.setContentsMargins(0, 0, 0, 0)
        cl.addWidget(top)
        cl.addWidget(split, 1)
        self.setCentralWidget(central)

        self.prog = QProgressBar()
        self.prog.setMaximumWidth(260)
        self.prog.hide()
        self.statusBar().addPermanentWidget(self.prog)

        self.timer = QTimer(singleShot=True, interval=250)
        self.timer.timeout.connect(self.refresh)
        self.search.textChanged.connect(lambda: self.timer.start())
        self.dev.currentIndexChanged.connect(self.refresh)
        self.fav_only.toggled.connect(self.refresh)
        self.a_raw.toggled.connect(self.opt_changed)
        self.a_dup.toggled.connect(self.opt_changed)
        self.tree.currentItemChanged.connect(lambda *_: self.fill_grid())
        QShortcut(QKeySequence("Ctrl+F"), self, activated=self.search.setFocus)
        QShortcut(QKeySequence("F5"), self, activated=self.start)

    def apply_thumb_size(self, v):
        self.st.thumb = v
        self.grid.setIconSize(QSize(v, int(v * 0.75)))
        self.grid.setGridSize(QSize(v + 16, int(v * 0.75) + 40))

    # ---------- wczytywanie
    def start(self):
        if not self.st.root or not os.path.isdir(self.st.root):
            guess = r"F:\Zdjęcia\Posortowane"
            if os.path.isdir(guess):
                self.st.root = guess
            else:
                if not self.choose_root(first=True):
                    return
        self.statusBar().showMessage("Wczytuję zdjęcia… (pierwszy raz może to potrwać 1–3 minuty)")
        self.prog.setValue(0)
        self.prog.show()
        self.scanner = Scanner(self.st.root)
        self.scanner.progress.connect(lambda i, n: (self.prog.setMaximum(max(n, 1)), self.prog.setValue(i)))
        self.scanner.done.connect(self.loaded)
        self.scanner.start()

    def choose_root(self, first=False):
        d = QFileDialog.getExistingDirectory(self, "Wskaż folder ze zdjęciami (np. Posortowane)",
                                             self.st.root or str(Path.home()))
        if d:
            self.st.root = os.path.normpath(d)
            self.st.save()
            if not first:
                self.start()
            return True
        return False

    def loaded(self, photos):
        self.prog.hide()
        # pary JPG + RAW
        raws = {}
        for p in photos:
            if p.kind == "raw":
                raws[(p.event_dir, os.path.splitext(p.name)[0].lower())] = p
        by_stem = {}
        for p in photos:
            if p.kind == "img":
                key = (p.event_dir, os.path.splitext(p.name)[0].lower())
                if key in raws:
                    p.has_raw = True
                by_stem[key] = p
        for p in photos:  # RAW/film bez modelu dziedziczy po JPG
            if not p.model:
                j = by_stem.get((p.event_dir, os.path.splitext(p.name)[0].lower()))
                if j is not None and j is not p:
                    p.model = j.model
        photos.sort(key=lambda p: (p.taken or "9999", p.name))
        self.photos = photos
        self.rebuild_hay()
        self.fill_devices()
        self.refresh()
        self.statusBar().showMessage(f"Wczytano {len(photos)} plików z: {self.st.root}", 8000)

    def rebuild_hay(self):
        dm = self.st.devices
        for p in self.photos:
            p.hay = " ".join([p.event or "", p.place or "", p.device(dm), p.name,
                              (p.taken or "")[:10], p.year or ""]).lower()

    def fill_devices(self):
        cur = self.dev.currentText()
        self.dev.blockSignals(True)
        self.dev.clear()
        self.dev.addItem("Wszystkie")
        names = sorted({p.device(self.st.devices) for p in self.photos})
        self.dev.addItems(names)
        i = self.dev.findText(cur)
        self.dev.setCurrentIndex(max(i, 0))
        self.dev.blockSignals(False)

    def opt_changed(self):
        self.st.show_raw = self.a_raw.isChecked()
        self.st.show_dups = self.a_dup.isChecked()
        self.st.save()
        self.refresh()

    # ---------- filtrowanie
    def visible(self):
        words = self.search.text().lower().split()
        dev = self.dev.currentText()
        dm = self.st.devices
        fav = self.fav_only.isChecked()
        out = []
        for p in self.photos:
            if p.kind == "raw" and not self.st.show_raw:
                continue
            if p.group == "dup" and not self.st.show_dups:
                continue
            if dev and dev != "Wszystkie" and p.device(dm) != dev:
                continue
            if fav and p.rel not in self.st.favorites:
                continue
            if words and not all(w in p.hay for w in words):
                continue
            out.append(p)
        return out

    def refresh(self):
        keep = None
        it = self.tree.currentItem()
        if it is not None:
            keep = it.data(0, ROLE_KEY)
        self.vis = self.visible()
        self.tree.blockSignals(True)
        self.tree.clear()
        n_all = len(self.vis)
        root_all = QTreeWidgetItem([f"Wszystkie zdjęcia  ({n_all})"])
        root_all.setData(0, ROLE_KEY, ("all", None))
        self.tree.addTopLevelItem(root_all)
        nf = sum(1 for p in self.vis if p.rel in self.st.favorites)
        favit = QTreeWidgetItem([f"★ Ulubione  ({nf})"])
        favit.setData(0, ROLE_KEY, ("fav", None))
        self.tree.addTopLevelItem(favit)
        years, events, other = {}, {}, {}
        for p in self.vis:
            if p.group == "main" and p.year:
                years.setdefault(p.year, {}).setdefault(p.event_dir, []).append(p)
            else:
                other.setdefault(p.event_dir, []).append(p)
        sel = None
        expand = bool(self.search.text().strip())
        for y in sorted(years, reverse=True):
            evs = years[y]
            yi = QTreeWidgetItem([f"{y}  ({sum(len(v) for v in evs.values())})"])
            yi.setData(0, ROLE_KEY, ("year", y))
            f = yi.font(0)
            f.setBold(True)
            yi.setFont(0, f)
            self.tree.addTopLevelItem(yi)
            for ed in sorted(evs):
                ps = evs[ed]
                p0 = ps[0]
                label = p0.event if p0.event else ed
                if p0.event_date:
                    label = p0.event_date[5:] + ("  " + p0.place if p0.place else "")
                ei = QTreeWidgetItem([f"{label}  ({len(ps)})"])
                ei.setData(0, ROLE_KEY, ("event", ed))
                ei.setToolTip(0, ed)
                if p0.place:
                    ff = ei.font(0)
                    ff.setBold(True)
                    ei.setFont(0, ff)
                    ei.setForeground(0, QColor("#1a5fa8"))
                yi.addChild(ei)
                if keep == ("event", ed):
                    sel = ei
            if expand:
                yi.setExpanded(True)
            if keep == ("year", y):
                sel = yi
        for ed in sorted(other):
            ps = other[ed]
            oi = QTreeWidgetItem([f"{ps[0].event}  ({len(ps)})"])
            oi.setData(0, ROLE_KEY, ("event", ed))
            self.tree.addTopLevelItem(oi)
            if keep == ("event", ed):
                sel = oi
        if keep == ("fav", None):
            sel = favit
        self.tree.blockSignals(False)
        self.tree.setCurrentItem(sel or root_all)
        self.fill_grid()

    def fill_grid(self):
        it = self.tree.currentItem()
        key = it.data(0, ROLE_KEY) if it else ("all", None)
        kind, val = key
        if kind == "all":
            items, title = self.vis, "Wszystkie zdjęcia"
        elif kind == "fav":
            items, title = [p for p in self.vis if p.rel in self.st.favorites], "★ Ulubione"
        elif kind == "year":
            items, title = [p for p in self.vis if p.group == "main" and p.year == val], f"Rok {val}"
        else:
            items = [p for p in self.vis if p.event_dir == val]
            p0 = items[0] if items else None
            title = (p0.event if p0 else val)
        if self.search.text().strip():
            title += f"   –   wyniki dla: „{self.search.text().strip()}”"
        self.title.setText(f"{title}   ({len(items)})")
        self.model.set_items(items)
        self.grid.scrollToTop()

    # ---------- działania
    def open_viewer(self, row):
        if 0 <= row < len(self.model.items):
            v = Viewer(self, self.model.items, row)
            v.exec()
            self.grid.setCurrentIndex(self.model.index(v.row))
            self.grid.scrollTo(self.model.index(v.row))
            self.model.layoutChanged.emit()

    def toggle_fav(self, photos):
        add = any(p.rel not in self.st.favorites for p in photos)
        for p in photos:
            if add:
                self.st.favorites.add(p.rel)
            else:
                self.st.favorites.discard(p.rel)
        self.st.save()
        self.model.layoutChanged.emit()
        it = self.tree.topLevelItem(1)
        if it:
            nf = sum(1 for p in self.vis if p.rel in self.st.favorites)
            it.setText(0, f"★ Ulubione  ({nf})")

    def grid_menu(self, pos):
        rows = sorted({i.row() for i in self.grid.selectedIndexes()})
        if not rows:
            return
        ps = [self.model.items[r] for r in rows]
        m = QMenu(self)
        m.addAction("Otwórz podgląd", lambda: self.open_viewer(rows[0]))
        fav = all(p.rel in self.st.favorites for p in ps)
        m.addAction("Usuń z ulubionych" if fav else "★ Dodaj do ulubionych", lambda: self.toggle_fav(ps))
        m.addAction("Pokaż w folderze", lambda: show_in_folder(ps[0].path))
        m.addAction("Otwórz w innym programie", lambda: open_file(ps[0].path))
        m.exec(self.grid.viewport().mapToGlobal(pos))

    def tree_menu(self, pos):
        it = self.tree.itemAt(pos)
        if not it:
            return
        kind, val = it.data(0, ROLE_KEY)
        if kind != "event":
            return
        ps = [p for p in self.photos if p.event_dir == val]
        if not ps or not ps[0].event_date:
            return
        m = QMenu(self)
        m.addAction("Dopisz / zmień miejsce…", lambda: self.rename_event(val, ps[0]))
        m.addAction("Pokaż w folderze", lambda: open_file(os.path.join(self.st.root, val)))
        m.exec(self.tree.viewport().mapToGlobal(pos))

    def rename_event(self, event_dir, p0):
        place, ok = QInputDialog.getText(self, "Miejsce",
                                         f"Gdzie zrobiono zdjęcia z dnia {p0.event_date}?\n"
                                         "(nazwa folderu zmieni się na dysku)", text=p0.place)
        if not ok:
            return
        place = re.sub(r'[\\/:*?"<>|]', "", place).strip()
        new_name = f"{p0.event_date} {place}".strip()
        parent = os.path.dirname(event_dir)
        new_dir = os.path.join(parent, new_name) if parent else new_name
        if new_dir == event_dir:
            return
        src, dst = os.path.join(self.st.root, event_dir), os.path.join(self.st.root, new_dir)
        if os.path.exists(dst):
            QMessageBox.warning(self, APP_NAME, f"Folder „{new_name}” już istnieje.")
            return
        try:
            os.rename(src, dst)
        except Exception as e:
            QMessageBox.warning(self, APP_NAME, f"Nie udało się zmienić nazwy:\n{e}\n\n"
                                                "Zamknij programy, które mają otwarte zdjęcia z tego dnia.")
            return
        pre_old, pre_new = event_dir + os.sep, new_dir + os.sep
        newfav = set()
        for r in self.st.favorites:
            newfav.add(pre_new + r[len(pre_old):] if r.startswith(pre_old) else r)
        self.st.favorites = newfav
        for p in self.photos:
            if p.event_dir == event_dir:
                rel = new_dir + p.rel[len(event_dir):]
                q = describe(self.st.root, rel)
                p.rel, p.path, p.event, p.event_dir, p.place = q.rel, q.path, q.event, q.event_dir, q.place
        self.st.save()
        self.rebuild_hay()
        self.refresh()
        self.start()  # odśwież indeks w tle

    def edit_devices(self):
        counts = {}
        for p in self.photos:
            key = p.model or (p.folder_device and f"(folder) {p.folder_device}")
            if key and not key.startswith("(folder)"):
                counts[key] = counts.get(key, 0) + 1
        dlg = DevicesDialog(self, counts)
        if dlg.exec():
            self.st.devices.update(dlg.result_map())
            self.st.save()
            self.rebuild_hay()
            self.fill_devices()
            self.refresh()

    def help(self):
        QMessageBox.information(self, "Pomoc", (
            "• Wpisz cokolwiek w pole na górze: miejsce (np. Śnieżka), rok (2019), miesiąc (2019-05),\n"
            "  urządzenie (P20) albo nazwę pliku. Można łączyć słowa: „2024 fuji”.\n"
            "• Po lewej wybierasz rok i dzień. Dni z nazwą miejsca są pogrubione.\n"
            "• Prawy klik na dniu → „Dopisz miejsce” zmienia nazwę folderu.\n"
            "• Dwuklik na zdjęciu → pełny ekran. Strzałki ← → przewijają, F = ulubione, Esc = wyjście.\n"
            "• „Więcej ▾” → Urządzenia: nadajesz nazwy nowym telefonom/aparatom.\n"
            "• Po dodaniu nowych zdjęć do folderu naciśnij F5.\n\n"
            "Program niczego nie usuwa. Zmienia tylko nazwy folderów, gdy dopisujesz miejsce.\n"
            f"Wersja {VERSION}"))

    def closeEvent(self, e):
        self.st.save()
        super().closeEvent(e)


def make_icon():
    pm = QPixmap(64, 64)
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing)
    p.setBrush(QColor("#2f5597"))
    p.setPen(Qt.NoPen)
    p.drawRoundedRect(4, 12, 56, 42, 8, 8)
    p.drawRect(20, 6, 22, 10)
    p.setBrush(QColor("#ffffff"))
    p.drawEllipse(18, 19, 28, 28)
    p.setBrush(QColor("#2f5597"))
    p.drawEllipse(25, 26, 14, 14)
    p.end()
    return QIcon(pm)


def main():
    app = QApplication(sys.argv)
    app.setApplicationName(APP_NAME)
    app.setStyle("Fusion")
    app.setWindowIcon(make_icon())
    w = MainWindow()
    w.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
