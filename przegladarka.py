# -*- coding: utf-8 -*-
"""Przeglądarka zdjęć – przeglądanie i wyszukiwanie zdjęć, RAW-ów i filmów z wielu folderów."""
import os, re, io, sys, json, shutil, hashlib, subprocess, datetime, threading
from pathlib import Path

from PIL import Image, ImageOps
try:
    import pillow_heif
    pillow_heif.register_heif_opener()
except Exception:
    pass
try:
    import rawpy
except Exception:
    rawpy = None
try:
    import cv2
except Exception:
    cv2 = None
try:
    import exifread
except Exception:
    exifread = None

from PySide6.QtCore import (Qt, QAbstractListModel, QModelIndex, QSize, QObject, Signal, QUrl,
                            QRunnable, QThreadPool, QThread, QTimer, QPoint)
from PySide6.QtGui import (QImage, QPixmap, QPainter, QColor, QFont, QIcon, QKeySequence,
                           QShortcut, QAction, QPolygon)
from PySide6.QtWidgets import (QApplication, QMainWindow, QWidget, QSplitter, QTreeWidget,
                               QTreeWidgetItem, QListView, QLineEdit, QVBoxLayout, QHBoxLayout,
                               QLabel, QComboBox, QCheckBox, QPushButton, QFileDialog, QDialog,
                               QTableWidget, QTableWidgetItem, QHeaderView, QMessageBox,
                               QInputDialog, QProgressBar, QMenu, QSlider, QListWidget,
                               QStackedWidget, QScrollArea, QProgressDialog)
try:
    from PySide6.QtMultimedia import QMediaPlayer, QAudioOutput
    from PySide6.QtMultimediaWidgets import QVideoWidget
    HAVE_MM = True
except Exception:
    HAVE_MM = False

APP_NAME = "Przeglądarka zdjęć"
VERSION = "3.0"
CFG_DIR = Path(os.environ.get("APPDATA", str(Path.home()))) / "PrzegladarkaZdjec"
THUMB_DIR = Path(os.environ.get("LOCALAPPDATA", str(CFG_DIR))) / "PrzegladarkaZdjec" / "miniatury"
CFG_FILE = CFG_DIR / "ustawienia.json"
INDEX_FILE = CFG_DIR / "indeks.json"

IMG_EXT = {".jpg", ".jpeg", ".png", ".tif", ".tiff", ".bmp", ".gif", ".webp", ".heic", ".heif"}
RAW_EXT = {".raf", ".rw2", ".dng", ".cr2", ".cr3", ".nef", ".nrw", ".arw", ".srf", ".sr2",
           ".orf", ".pef", ".srw", ".x3f", ".3fr", ".iiq", ".rwl", ".erf", ".kdc", ".mrw"}
VID_EXT = {".mp4", ".mov", ".avi", ".mts", ".m2ts", ".m4v", ".3gp", ".mkv", ".wmv", ".mpg", ".mpeg"}
DEFAULT_DEVICES = {"CLT-L29": "P20 Pro", "X-S20": "Fuji X-S20", "DMC-TZ60": "TZ60",
                   "LG-H815": "LG G4", "DSC-H55": "Sony H55", "Pixel 8 Pro": "Pixel 8 Pro"}
GENERIC_DIRS = {"dcim", "camera", "aparat", "telefon", "raw", "raf", "film", "filmy", "zdjęcia",
                "zdjecia", "nieposortowane", "nowy folder", "pictures", "obrazy", "screenshots",
                "100_fuji", "101_pana", "102_pana", "103_pana", "101msdcf", "100andro", "100media"}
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
        self.roots = d.get("foldery") or ([d["folder"]] if d.get("folder") else [])
        self.devices = {**DEFAULT_DEVICES, **d.get("urzadzenia", {})}
        fav = d.get("ulubione", [])
        if d.get("folder") and not d.get("foldery"):  # przejście z wersji 1
            fav = [f if os.path.isabs(f) else os.path.join(d["folder"], f) for f in fav]
        self.favorites = set(fav)
        self.show_all_raw = d.get("pokaz_wszystkie_raw", False)
        self.show_dups = d.get("pokaz_duplikaty", False)
        self.hide_repeats = d.get("ukryj_powtorzenia", True)
        self.thumb = d.get("rozmiar_miniatur", 180)
        self.slide_sec = d.get("pokaz_slajdow_sek", 4)
        self.export_dir = d.get("eksport_folder", "")
        self.export_profile = d.get("eksport_profil", "")
        self.custom_profiles = d.get("profile_wlasne", [])
        self.profile_overrides = d.get("profile_zmiany", {})
        self.show_info = d.get("panel_informacji", False)

    def save(self):
        save_json(CFG_FILE, {"foldery": self.roots, "urzadzenia": self.devices,
                             "ulubione": sorted(self.favorites),
                             "pokaz_wszystkie_raw": self.show_all_raw,
                             "pokaz_duplikaty": self.show_dups, "ukryj_powtorzenia": self.hide_repeats,
                             "rozmiar_miniatur": self.thumb, "pokaz_slajdow_sek": self.slide_sec,
                             "eksport_folder": self.export_dir, "eksport_profil": self.export_profile,
                             "profile_wlasne": self.custom_profiles,
                             "profile_zmiany": self.profile_overrides, "panel_informacji": self.show_info})


# ---------------------------------------------------------------- dane o zdjęciu
class Photo:
    __slots__ = ("path", "root", "name", "ext", "kind", "event", "event_dir", "event_date", "real_event",
                 "place", "year", "folder_device", "model", "taken", "group", "has_raw", "paired",
                 "hay", "size", "repeat", "folder")

    @property
    def rel(self):  # klucz ulubionych = pełna ścieżka
        return self.path

    def device(self, devmap):
        if self.model:
            return devmap.get(self.model, self.model)
        return self.folder_device or "Nieznane"


def describe(root, path):
    p = Photo()
    p.root, p.path = root, path
    rel = os.path.relpath(path, root)
    parts = re.split(r"[\\/]", rel)
    p.name = parts[-1]
    p.ext = os.path.splitext(p.name)[1].lower()
    p.kind = "raw" if p.ext in RAW_EXT else "video" if p.ext in VID_EXT else "img"
    dirs = parts[:-1]
    nd = [d for d in dirs if d.upper() not in ("RAW", "RAF")]
    p.folder = nd[-1] if nd else os.path.basename(root.rstrip("\\/")) or root
    p.group = "main"
    p.event = p.event_dir = p.event_date = None
    p.real_event = False
    p.place = ""
    p.folder_device = None
    for i, d in enumerate(dirs):
        if d.startswith("_Duplikaty"):
            p.group = "dup"
            p.event, p.event_dir = "Duplikaty", os.path.join(root, *dirs[:i + 1])
            break
        if d.lower() == "albumy":
            p.group = "album"
            name = dirs[i + 1] if len(dirs) > i + 1 else "bez nazwy"
            p.event, p.event_dir = "Album: " + name, os.path.join(root, *dirs[:i + 2])
            break
        m = EVENT_RE.match(d)
        if m:
            p.event, p.event_dir = d, os.path.join(root, *dirs[:i + 1])
            p.event_date, p.place = m.group(1), m.group(2).strip()
            p.real_event = True
            rest = [x for x in dirs[i + 1:] if x.upper() != "RAW"]
            if rest:
                p.folder_device = rest[0]
            break
    if p.event is None:  # folder nieposortowany: miejsce z nazwy folderu (jeśli nie jest techniczna)
        for d in reversed(dirs):
            nm = re.sub(r"[ _]*\d{1,2}\.\d{1,2}\.\d{4}$", "", d.replace("\u200e", "")).strip()
            if nm and nm.lower() not in GENERIC_DIRS and not re.fullmatch(r"\d{3}[_A-Z]+|\d{4}", nm):
                p.place = nm
                break
    p.year = p.event_date[:4] if p.event_date else None
    p.model = p.taken = None
    p.has_raw = p.paired = p.repeat = False
    p.hay = ""
    p.size = 0
    return p


def name_date(name):
    m = re.search(r"(20\d\d|19\d\d)(\d\d)(\d\d)[_ ]?(\d\d)(\d\d)(\d\d)", name)
    if m:
        y, mo, d, h, mi, s = m.groups()
        if 1 <= int(mo) <= 12 and 1 <= int(d) <= 31:
            return f"{y}-{mo}-{d} {h}:{mi}:{s}"
    return None


def exif_from_pil(im):
    model = taken = None
    ex = im.getexif()
    model = (ex.get(0x0110) or "").strip("\x00 ").strip() or None
    sub = ex.get_ifd(0x8769)
    t = sub.get(0x9003) or ex.get(0x0132)
    if t and not str(t).startswith("0000"):
        taken = str(t).strip("\x00 ")[:19].replace(":", "-", 2)
    return model, taken


def raw_thumb_bytes(path):
    """Wbudowany podgląd JPEG z pliku RAW (szybko) albo None."""
    if rawpy is None:
        return None
    try:
        with rawpy.imread(path) as r:
            th = r.extract_thumb()
            if th.format == rawpy.ThumbFormat.JPEG:
                return th.data
            if th.format == rawpy.ThumbFormat.BITMAP:
                buf = io.BytesIO()
                Image.fromarray(th.data).save(buf, "JPEG", quality=90)
                return buf.getvalue()
    except Exception:
        return None
    return None


def read_meta(p):
    model = taken = None
    try:
        if p.kind == "img":
            with Image.open(p.path) as im:
                model, taken = exif_from_pil(im)
        elif p.kind == "raw":
            b = raw_thumb_bytes(p.path)
            if b:
                try:
                    with Image.open(io.BytesIO(b)) as im:
                        model, taken = exif_from_pil(im)
                except Exception:
                    pass
            if (not model or not taken) and exifread is not None:
                with open(p.path, "rb") as f:
                    tags = exifread.process_file(f, details=False, stop_tag="DateTimeOriginal")
                model = model or (str(tags.get("Image Model", "")).strip() or None)
                t = tags.get("EXIF DateTimeOriginal") or tags.get("Image DateTime")
                if t and not taken and not str(t).startswith("0000"):
                    taken = str(t)[:19].replace(":", "-", 2)
    except Exception:
        pass
    return model, taken


# ---------------------------------------------------------------- skanowanie w tle
class Scanner(QThread):
    progress = Signal(int, int)
    done = Signal(list)

    def __init__(self, roots):
        super().__init__()
        self.roots = list(roots)

    def run(self):
        cache = load_json(INDEX_FILE, {}).get("pliki", {})
        files = []
        for root in self.roots:
            if not os.path.isdir(root):
                continue
            for dp, dn, fn in os.walk(root):
                dn[:] = sorted(d for d in dn if not d.startswith("$") and d.lower() != "system volume information")
                for f in fn:
                    ext = os.path.splitext(f)[1].lower()
                    if ext in IMG_EXT or ext in RAW_EXT or ext in VID_EXT:
                        files.append((root, os.path.join(dp, f)))
        photos, newcache = [], {}
        total = len(files)
        for i, (root, path) in enumerate(files):
            p = describe(root, path)
            try:
                st = os.stat(path)
                sig = [st.st_size, int(st.st_mtime)]
            except OSError:
                continue
            p.size = sig[0]
            c = cache.get(path)
            if c and c[0] == sig:
                p.model, p.taken = c[1], c[2]
            else:
                if p.kind in ("img", "raw"):
                    p.model, p.taken = read_meta(p)
                if not p.taken:
                    p.taken = name_date(p.name) or datetime.datetime.fromtimestamp(
                        sig[1]).strftime("%Y-%m-%d %H:%M:%S")
            newcache[path] = [sig, p.model, p.taken]
            photos.append(p)
            if i % 200 == 0:
                self.progress.emit(i, total)
        try:
            save_json(INDEX_FILE, {"pliki": newcache})
        except Exception:
            pass
        self.done.emit(photos)


# ---------------------------------------------------------------- obrazy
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


def pil_to_qimage(im):
    im = im.convert("RGB")
    data = im.tobytes("raw", "RGB")
    return QImage(data, im.width, im.height, im.width * 3, QImage.Format_RGB888).copy()


def open_any(path, kind, max_side):
    """Otwiera zdjęcie/RAW jako obraz PIL (zmniejszony do max_side)."""
    if kind == "raw":
        b = raw_thumb_bytes(path)
        if b:
            im = Image.open(io.BytesIO(b))
            if max(im.size) >= min(max_side, 1200):
                im.draft("RGB", (max_side, max_side))
                im = ImageOps.exif_transpose(im)
                im.thumbnail((max_side, max_side))
                return im
        if rawpy is None:
            raise IOError("brak obsługi RAW")
        with rawpy.imread(path) as r:
            rgb = r.postprocess(half_size=True, use_camera_wb=True, no_auto_bright=False, output_bps=8)
        im = Image.fromarray(rgb)
        im.thumbnail((max_side, max_side))
        return im
    if kind == "video":
        if cv2 is None:
            raise IOError("brak obsługi filmów")
        cap = cv2.VideoCapture(path)
        ok, fr = cap.read()
        for _ in range(12):  # pomiń ewentualne czarne pierwsze klatki
            if ok and fr is not None and fr.mean() > 18:
                break
            ok2, fr2 = cap.read()
            if not ok2:
                break
            ok, fr = ok2, fr2
        cap.release()
        if not ok or fr is None:
            raise IOError("nie można odczytać filmu")
        im = Image.fromarray(cv2.cvtColor(fr, cv2.COLOR_BGR2RGB))
        im.thumbnail((max_side, max_side))
        return im
    im = Image.open(path)
    im.draft("RGB", (max_side, max_side))
    im = ImageOps.exif_transpose(im)
    im.thumbnail((max_side, max_side))
    return im


def thumb_file(path):
    try:
        st = os.stat(path)
        key = f"{path}|{st.st_size}|{int(st.st_mtime)}"
    except OSError:
        key = path
    return THUMB_DIR / (hashlib.md5(key.encode("utf-8")).hexdigest() + ".jpg")


def draw_badges(img, video=False, raw=False):
    pt = QPainter(img)
    pt.setRenderHint(QPainter.Antialiasing)
    if video:
        w, h = img.width(), img.height()
        pt.setBrush(QColor(0, 0, 0, 140))
        pt.setPen(Qt.NoPen)
        pt.drawEllipse(QPoint(w // 2, h // 2), 26, 26)
        pt.setBrush(QColor("#ffffff"))
        pt.drawPolygon(QPolygon([QPoint(w // 2 - 9, h // 2 - 14), QPoint(w // 2 - 9, h // 2 + 14),
                                 QPoint(w // 2 + 15, h // 2)]))
    if raw:
        f = QFont()
        f.setPointSize(9)
        f.setBold(True)
        pt.setFont(f)
        pt.setPen(Qt.NoPen)
        pt.setBrush(QColor(180, 90, 30, 220))
        pt.drawRoundedRect(6, 6, 40, 18, 4, 4)
        pt.setPen(QColor("#ffffff"))
        pt.drawText(6, 6, 40, 18, Qt.AlignCenter, "RAW")
    pt.end()
    return img


def make_thumb(p):
    tf = thumb_file(p.path)
    img = QImage(str(tf)) if tf.exists() else QImage()
    if img.isNull():
        im = open_any(p.path, p.kind, THUMB * 2)
        im = im.convert("RGB")
        im.thumbnail((THUMB, THUMB))
        THUMB_DIR.mkdir(parents=True, exist_ok=True)
        im.save(tf, "JPEG", quality=82)
        img = QImage(str(tf))
    img = img.convertToFormat(QImage.Format_RGB32)
    return draw_badges(img, video=p.kind == "video", raw=(p.kind == "raw" or p.has_raw))


class ThumbSignals(QObject):
    ready = Signal(str, QImage)


class ThumbJob(QRunnable):
    def __init__(self, p, signals):
        super().__init__()
        self.p, self.signals = p, signals

    def run(self):
        try:
            img = make_thumb(self.p)
        except Exception:
            img = placeholder("▶ FILM" if self.p.kind == "video" else "RAW" if self.p.kind == "raw" else "?",
                              color="#1f4e79" if self.p.kind == "video" else "#3a3f47")
        self.signals.ready.emit(self.p.path, img)


class PhotoModel(QAbstractListModel):
    def __init__(self, win):
        super().__init__()
        self.win = win
        self.items, self.order, self.row_of = [], [], {}
        self.cache = {}
        self.pending = set()
        self.pool = QThreadPool()
        self.pool.setMaxThreadCount(max(2, min(6, os.cpu_count() or 2)))
        self.sig = ThumbSignals()
        self.sig.ready.connect(self.on_ready)
        self.ph = QIcon(QPixmap.fromImage(placeholder("…")))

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
            star = "★ " if p.path in self.win.st.favorites else ""
            t = p.taken[11:16] if p.taken and len(p.taken) >= 16 else ""
            return f"{star}{t}  {p.name}" if t else f"{star}{p.name}"
        if role == Qt.DecorationRole:
            ic = self.cache.get(p.path)
            if ic is not None:
                return ic
            if p.path not in self.pending:
                self.pending.add(p.path)
                self.pool.start(ThumbJob(p, self.sig))
            return self.ph
        if role == Qt.ToolTipRole:
            return tooltip(p, self.win.st.devices)
        return None

    def on_ready(self, path, img):
        self.pending.discard(path)
        self.cache[path] = QIcon(QPixmap.fromImage(img))
        self.order.append(path)
        if len(self.order) > 3000:
            self.cache.pop(self.order.pop(0), None)
        r = self.row_of.get(path)
        if r is not None:
            ix = self.index(r)
            self.dataChanged.emit(ix, ix, [Qt.DecorationRole])


def tooltip(p, devmap):
    lines = [p.name, f"Data: {p.taken or '—'}", f"Miejsce: {p.place or '—'}",
             f"Urządzenie: {p.device(devmap)}", f"Folder: {os.path.dirname(p.path)}"]
    if p.has_raw:
        lines.append("Jest też plik RAW")
    return "\n".join(lines)


def photo_details(p):
    """Parametry zdjęcia: przysłona, czas, ISO, ogniskowa, obiektyw."""
    try:
        if p.kind == "raw":
            b = raw_thumb_bytes(p.path)
            if not b:
                return ""
            im = Image.open(io.BytesIO(b))
        elif p.kind == "img":
            im = Image.open(p.path)
        else:
            return ""
        with im:
            ex = im.getexif()
            sub = ex.get_ifd(0x8769)
        out = []
        f = sub.get(0x829D)
        if f:
            out.append(f"f/{float(f):.1f}".replace(".0", ""))
        t = sub.get(0x829A)
        if t:
            t = float(t)
            out.append(f"1/{round(1 / t)} s" if 0 < t < 1 else f"{t:g} s")
        iso = sub.get(0x8827)
        if iso:
            out.append(f"ISO {iso if not isinstance(iso, tuple) else iso[0]}")
        fl = sub.get(0x920A)
        if fl:
            out.append(f"{float(fl):.0f} mm")
        lens = sub.get(0xA434)
        if lens:
            out.append(str(lens).strip("\x00 "))
        return "   ".join(out)
    except Exception:
        return ""


# ---------------------------------------------------------------- podgląd pełnoekranowy
class PanArea(QScrollArea):
    clicked = Signal()

    def __init__(self):
        super().__init__()
        self._drag = None
        self._moved = False

    def mousePressEvent(self, e):
        self._drag = e.position().toPoint()
        self._moved = False

    def mouseMoveEvent(self, e):
        if self._drag is not None:
            d = e.position().toPoint() - self._drag
            if abs(d.x()) + abs(d.y()) > 3:
                self._moved = True
            self.horizontalScrollBar().setValue(self.horizontalScrollBar().value() - d.x())
            self.verticalScrollBar().setValue(self.verticalScrollBar().value() - d.y())
            self._drag = e.position().toPoint()

    def mouseReleaseEvent(self, e):
        if not self._moved:
            self.clicked.emit()
        self._drag = None


class Viewer(QDialog):
    loaded = Signal(str, QImage, str)

    def __init__(self, win, items, row):
        super().__init__(win)
        self.win, self.items, self.row = win, items, row
        self.setWindowTitle(APP_NAME)
        self.setStyleSheet("QDialog{background:#111;} QLabel{color:#eee;} QScrollArea{background:#111;border:0;}"
                           "QPushButton{background:#2b2f36;color:#eee;border:0;padding:8px 14px;"
                           "border-radius:6px;font-size:14px;} QPushButton:hover{background:#3d434c;}"
                           "QPushButton:checked{background:#3b6ea5;}")
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        bar = QHBoxLayout()
        bar.setContentsMargins(10, 8, 10, 4)
        self.b_prev = QPushButton("◀")
        self.b_next = QPushButton("▶")
        self.b_fav = QPushButton("☆ Ulubione")
        self.b_show = QPushButton("Pokaz slajdów")
        self.b_show.setCheckable(True)
        self.b_zoom = QPushButton("Powiększ 100%")
        self.b_zoom.setCheckable(True)
        self.b_raw = QPushButton("Pokaż RAW")
        self.b_info = QPushButton("ℹ")
        self.b_info.setCheckable(True)
        self.b_info.setToolTip("Informacje o zdjęciu (klawisz I)")
        self.b_exp = QPushButton("⇪ Eksport / kadr")
        b_dir = QPushButton("Folder")
        b_open = QPushButton("Otwórz w programie")
        b_close = QPushButton("✕")
        for b in (self.b_prev, self.b_next, self.b_fav, self.b_show, self.b_zoom, self.b_raw):
            bar.addWidget(b)
        bar.addStretch(1)
        for b in (self.b_info, self.b_exp, b_dir, b_open, b_close):
            bar.addWidget(b)
        lay.addLayout(bar)

        self.stack = QStackedWidget()
        self.area = PanArea()
        self.area.setAlignment(Qt.AlignCenter)
        self.area.setWidgetResizable(False)
        self.pic = QLabel(alignment=Qt.AlignCenter)
        self.pic.setStyleSheet("background:#111;")
        self.area.setWidget(self.pic)
        self.area.setHorizontalScrollBarPolicy(Qt.ScrollBarAsNeeded)
        self.stack.addWidget(self.area)
        self.player = None
        if HAVE_MM:
            vbox = QWidget()
            vl = QVBoxLayout(vbox)
            vl.setContentsMargins(0, 0, 0, 0)
            self.video = QVideoWidget()
            vl.addWidget(self.video, 1)
            ctl = QHBoxLayout()
            ctl.setContentsMargins(10, 4, 10, 4)
            self.b_play = QPushButton("❚❚")
            self.pos = QSlider(Qt.Horizontal)
            self.tlabel = QLabel("0:00")
            ctl.addWidget(self.b_play)
            ctl.addWidget(self.pos, 1)
            ctl.addWidget(self.tlabel)
            vl.addLayout(ctl)
            self.stack.addWidget(vbox)
            self.player = QMediaPlayer(self)
            self.audio = QAudioOutput(self)
            self.player.setAudioOutput(self.audio)
            self.player.setVideoOutput(self.video)
            self.b_play.clicked.connect(self.play_pause)
            self.player.durationChanged.connect(lambda d: self.pos.setRange(0, d))
            self.player.positionChanged.connect(self.on_pos)
            self.pos.sliderMoved.connect(lambda v: self.player.setPosition(v))
            self.player.playbackStateChanged.connect(
                lambda s: self.b_play.setText("❚❚" if s == QMediaPlayer.PlayingState else "▶"))
            self.player.mediaStatusChanged.connect(self._video_end)
        mid = QHBoxLayout()
        mid.setContentsMargins(0, 0, 0, 0)
        mid.addWidget(self.stack, 1)
        self.ipanel = InfoPanel()
        mid.addWidget(self.ipanel)
        lay.addLayout(mid, 1)
        self.info = QLabel(alignment=Qt.AlignCenter)
        self.info.setStyleSheet("font-size:15px;padding:6px;")
        self.info2 = QLabel(alignment=Qt.AlignCenter)
        self.info2.setStyleSheet("font-size:13px;color:#9aa4ae;padding-bottom:8px;")
        lay.addWidget(self.info)
        lay.addWidget(self.info2)

        self.b_prev.clicked.connect(lambda: self.go(-1))
        self.b_next.clicked.connect(lambda: self.go(1))
        self.b_fav.clicked.connect(self.toggle_fav)
        self.b_show.toggled.connect(self.toggle_show)
        self.b_zoom.toggled.connect(lambda _: self.fit())
        self.b_raw.clicked.connect(self.show_raw_pair)
        self.area.clicked.connect(lambda: self.b_zoom.toggle())
        self.b_exp.clicked.connect(lambda: self.win.export([self.cur()]))
        self.b_info.setChecked(self.win.st.show_info)
        self.ipanel.setVisible(self.win.st.show_info)
        self.b_info.toggled.connect(self.toggle_info)
        b_dir.clicked.connect(lambda: show_in_folder(self.cur().path))
        b_open.clicked.connect(lambda: open_file(self.cur().path))
        b_close.clicked.connect(self.close)
        self.slide = QTimer(self)
        self.slide.timeout.connect(self.slide_next)
        self.full = None
        self.loaded.connect(self.on_loaded)
        self.showFullScreen()
        self.load()

    def cur(self):
        return self.items[self.row]

    def keyPressEvent(self, e):
        k = e.key()
        is_vid = self.cur().kind == "video" and self.player is not None
        if k == Qt.Key_Space and is_vid:
            self.play_pause()
        elif k in (Qt.Key_Right, Qt.Key_Space, Qt.Key_PageDown):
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
        elif k == Qt.Key_S:
            self.b_show.toggle()
        elif k == Qt.Key_I:
            self.b_info.toggle()
        elif k in (Qt.Key_Z, Qt.Key_Plus, Qt.Key_Equal):
            self.b_zoom.toggle()
        elif k == Qt.Key_Escape:
            if self.b_show.isChecked():
                self.b_show.setChecked(False)
            else:
                self.close()
        else:
            super().keyPressEvent(e)

    def wheelEvent(self, e):
        if self.b_zoom.isChecked():
            return super().wheelEvent(e)
        self.go(-1 if e.angleDelta().y() > 0 else 1)

    def go(self, d):
        n = self.row + d
        if 0 <= n < len(self.items):
            self.row = n
            self.load()

    def slide_next(self):
        if self.row < len(self.items) - 1:
            self.go(1)
        else:
            self.b_show.setChecked(False)

    def toggle_show(self, on):
        if on:
            self.slide.start(int(self.win.st.slide_sec * 1000))
        else:
            self.slide.stop()

    def toggle_fav(self):
        self.win.toggle_fav([self.cur()])
        self.update_info()

    def toggle_info(self, on):
        self.win.st.show_info = on
        self.win.st.save()
        self.ipanel.setVisible(on)
        if on:
            self.ipanel.show_photo(self.cur())
        QTimer.singleShot(0, self.fit)

    def show_raw_pair(self):
        p = self.cur()
        stem = os.path.splitext(p.name)[0].lower()
        for q in self.win.photos:
            if q.kind == "raw" and q.event_dir == p.event_dir and os.path.splitext(q.name)[0].lower() == stem:
                self.items = self.items[:self.row + 1] + [q] + self.items[self.row + 1:]
                self.go(1)
                return

    def play_pause(self):
        if self.player is None:
            return
        if self.player.playbackState() == QMediaPlayer.PlayingState:
            self.player.pause()
        else:
            self.player.play()

    def on_pos(self, v):
        if not self.pos.isSliderDown():
            self.pos.setValue(v)
        s = v // 1000
        self.tlabel.setText(f"{s // 60}:{s % 60:02d}")

    def update_info(self):
        p = self.cur()
        fav = p.path in self.win.st.favorites
        self.b_fav.setText("★ Ulubione" if fav else "☆ Ulubione")
        self.b_raw.setVisible(p.kind == "img" and p.has_raw)
        self.b_exp.setVisible(p.kind != "video")
        if self.ipanel.isVisible():
            self.ipanel.show_photo(p)
        dev = p.device(self.win.st.devices)
        raw = "   •   jest też RAW" if p.has_raw else ""
        self.info.setText(f"{self.row + 1} / {len(self.items)}   •   {p.taken or ''}   •   "
                          f"{p.place or p.folder}   •   {dev}   •   {p.name}{raw}")

    def load(self):
        p = self.cur()
        self.update_info()
        self.info2.setText("")
        self.b_prev.setEnabled(self.row > 0)
        self.b_next.setEnabled(self.row < len(self.items) - 1)
        if self.player is not None:
            self.player.stop()
        if p.kind == "video":
            if self.player is not None:
                self.stack.setCurrentIndex(1)
                self.player.setSource(QUrl.fromLocalFile(p.path))
                self.player.play()
                if self.b_show.isChecked():
                    self.slide.stop()
                return
            self.stack.setCurrentIndex(0)
            self.full = None
            self.pic.setPixmap(QPixmap())
            self.pic.setText("▶  Film – kliknij „Otwórz w programie”")
            self.pic.adjustSize()
            return
        self.stack.setCurrentIndex(0)
        self.pic.setText("")
        cached = self.win.model.cache.get(p.path)
        self.full = cached.pixmap(THUMB, THUMB) if cached else None
        self.fit()
        want = p.path
        scr = self.screen().size() if self.screen() else QSize(1920, 1080)
        side = max(scr.width(), scr.height()) * 2

        def work():
            try:
                q = pil_to_qimage(open_any(want, p.kind, side))
            except Exception:
                q = placeholder("Nie można otworzyć", 600)
            det = photo_details(p)
            self.loaded.emit(want, q, det)
        threading.Thread(target=work, daemon=True).start()

    def _video_end(self, status):
        if status == QMediaPlayer.EndOfMedia and self.cur().kind == "video":
            if self.b_show.isChecked():
                self.slide_next()
                self.slide.start(int(self.win.st.slide_sec * 1000))

    def on_loaded(self, path, img, det):
        if path == self.cur().path:
            self.full = QPixmap.fromImage(img)
            self.info2.setText(det)
            self.fit()

    def fit(self):
        if not self.full:
            return
        if self.b_zoom.isChecked():
            pm = self.full
        else:
            vs = self.area.viewport().size()
            pm = self.full.scaled(vs, Qt.KeepAspectRatio, Qt.SmoothTransformation)
        self.pic.setPixmap(pm)
        self.pic.resize(pm.size())
        if self.b_zoom.isChecked():
            self.area.horizontalScrollBar().setValue(
                (pm.width() - self.area.viewport().width()) // 2)
            self.area.verticalScrollBar().setValue(
                (pm.height() - self.area.viewport().height()) // 2)

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self.fit()

    def closeEvent(self, e):
        self.slide.stop()
        if self.player is not None:
            self.player.stop()
        super().closeEvent(e)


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
        QMessageBox.warning(None, APP_NAME, f"Nie udało się otworzyć:\n{e}")


# ---------------------------------------------------------------- informacje o pliku
def human_size(n):
    for u in ("B", "KB", "MB", "GB"):
        if n < 1024 or u == "GB":
            return f"{n:.0f} {u}" if u in ("B", "KB") else f"{n:.1f} {u}"
        n /= 1024


EXPO_PROG = {0: "—", 1: "Ręczny", 2: "Program (P)", 3: "Priorytet przysłony (A)", 4: "Priorytet migawki (S)",
             5: "Kreatywny", 6: "Sport", 7: "Portret", 8: "Krajobraz"}
METER = {1: "Uśredniony", 2: "Centralnie ważony", 3: "Punktowy", 4: "Wielopunktowy", 5: "Matrycowy", 6: "Częściowy"}


def full_details(p):
    """Lista (etykieta, wartość) – wszystko, co da się odczytać o zdjęciu lub filmie."""
    rows = [("Plik", p.name), ("Data", p.taken or "—")]
    try:
        size = os.path.getsize(p.path)
    except OSError:
        size = 0
    if p.kind == "video":
        rows.append(("Rodzaj", "Film"))
        if cv2 is not None:
            try:
                cap = cv2.VideoCapture(p.path)
                w, h = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH)), int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
                fps = cap.get(cv2.CAP_PROP_FPS) or 0
                n = cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0
                cc = int(cap.get(cv2.CAP_PROP_FOURCC))
                cap.release()
                codec = "".join(chr((cc >> 8 * i) & 0xFF) for i in range(4)).strip("\x00 ")
                if w and h:
                    q = "6K" if max(w, h) >= 6000 else "4K" if max(w, h) >= 3800 else "Full HD" if max(w, h) >= 1900 else "HD" if max(w, h) >= 1270 else ""
                    rows.append(("Rozdzielczość", f"{w} × {h}" + (f"  ({q})" if q else "")))
                if fps:
                    rows.append(("Klatki/s", f"{fps:.2f}".rstrip("0").rstrip(".")))
                    if n:
                        d = int(n / fps)
                        rows.append(("Długość", f"{d // 60}:{d % 60:02d}"))
                if codec:
                    rows.append(("Kodek", codec.upper()))
            except Exception:
                pass
    else:
        rows.append(("Rodzaj", "RAW (" + p.ext[1:].upper() + ")" if p.kind == "raw" else p.ext[1:].upper()))
        ex = sub = None
        dims = None
        try:
            if p.kind == "raw":
                if rawpy is not None:
                    with rawpy.imread(p.path) as r:
                        dims = (r.sizes.width, r.sizes.height)
                b = raw_thumb_bytes(p.path)
                im = Image.open(io.BytesIO(b)) if b else None
            else:
                im = Image.open(p.path)
            if im is not None:
                with im:
                    if dims is None:
                        dims = im.size
                        o = im.getexif().get(0x0112)
                        if o in (5, 6, 7, 8):
                            dims = (dims[1], dims[0])
                    ex = im.getexif()
                    sub = ex.get_ifd(0x8769)
        except Exception:
            pass
        if dims:
            rows.append(("Rozmiar", f"{dims[0]} × {dims[1]}  ({dims[0] * dims[1] / 1e6:.1f} Mpx)"))
        if ex is not None:
            make = str(ex.get(0x010F) or "").strip("\x00 ")
            model = str(ex.get(0x0110) or "").strip("\x00 ")
            if model:
                rows.append(("Aparat", model if make.split(" ")[0].lower() in model.lower() else f"{make} {model}".strip()))
            lens = str(sub.get(0xA434) or "").strip("\x00 ")
            if lens:
                rows.append(("Obiektyw", lens))
            f = sub.get(0x829D)
            if f:
                rows.append(("Przysłona", f"f/{float(f):.1f}".replace(".0", "")))
            t = sub.get(0x829A)
            if t:
                t = float(t)
                rows.append(("Czas naświetlania", f"1/{round(1 / t)} s" if 0 < t < 1 else f"{t:g} s"))
            iso = sub.get(0x8827)
            if iso:
                rows.append(("ISO", str(iso[0] if isinstance(iso, tuple) else iso)))
            fl = sub.get(0x920A)
            if fl:
                f35 = sub.get(0xA405)
                rows.append(("Ogniskowa", f"{float(fl):.0f} mm" + (f"  (odpow. {f35} mm)" if f35 else "")))
            eb = sub.get(0x9204)
            if eb is not None:
                try:
                    v = float(eb)
                    rows.append(("Korekta ekspozycji", f"{v:+.1f} EV".replace("+0.0", "0")))
                except Exception:
                    pass
            pr = sub.get(0x8822)
            if pr in EXPO_PROG and pr:
                rows.append(("Tryb", EXPO_PROG[pr]))
            me = sub.get(0x9207)
            if me in METER:
                rows.append(("Pomiar światła", METER[me]))
            fl_ = sub.get(0x9209)
            if fl_ is not None:
                rows.append(("Lampa błyskowa", "tak" if int(fl_) & 1 else "nie"))
            wb = sub.get(0xA403)
            if wb is not None:
                rows.append(("Balans bieli", "ręczny" if wb == 1 else "automatyczny"))
            gps = ex.get_ifd(0x8825)
            if gps and gps.get(2) and gps.get(4):
                try:
                    lat = sum(float(x) / 60 ** i for i, x in enumerate(gps[2])) * (-1 if gps.get(1) == "S" else 1)
                    lon = sum(float(x) / 60 ** i for i, x in enumerate(gps[4])) * (-1 if gps.get(3) == "W" else 1)
                    rows.append(("GPS", f"{lat:.5f}, {lon:.5f}"))
                except Exception:
                    pass
    if p.place:
        rows.append(("Miejsce", p.place))
    rows.append(("Wielkość pliku", human_size(size)))
    rows.append(("Folder", os.path.dirname(p.path)))
    return rows


def details_html(rows):
    out = ["<table cellspacing='0' cellpadding='3'>"]
    for k, v in rows:
        v = str(v).replace("&", "&amp;").replace("<", "&lt;")
        out.append(f"<tr><td style='color:#8a95a1;padding-right:10px;white-space:nowrap'>{k}</td>"
                   f"<td style='color:#e6e9ed'>{v}</td></tr>")
    out.append("</table>")
    return "".join(out)


class InfoPanel(QLabel):
    done = Signal(str, str)

    def __init__(self):
        super().__init__()
        self.setTextFormat(Qt.RichText)
        self.setWordWrap(True)
        self.setAlignment(Qt.AlignTop | Qt.AlignLeft)
        self.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.setStyleSheet("QLabel{background:#22262c;color:#e6e9ed;padding:10px;font-size:12px;}")
        self.setMinimumWidth(270)
        self.setMaximumWidth(380)
        self.current = None
        self.done.connect(self._show)

    def show_photo(self, p):
        self.current = p.path if p else None
        if not p:
            self.setText("<span style='color:#8a95a1'>Zaznacz zdjęcie lub film.</span>")
            return
        self.setText("<span style='color:#8a95a1'>…</span>")

        def work(pp=p):
            try:
                html = details_html(full_details(pp))
            except Exception as e:
                html = f"Błąd: {e}"
            self.done.emit(pp.path, html)
        threading.Thread(target=work, daemon=True).start()

    def _show(self, path, html):
        if path == self.current:
            self.setText("<b style='font-size:14px'>Informacje</b><br><br>" + html)


# ---------------------------------------------------------------- eksport
# mode: "crop" = kadr do proporcji, "fit" = zmniejsz bez przycinania (dłuższy bok), "full" = bez zmiany rozmiaru
# w, h = 0 przy "crop" = rozdzielczość kadru bez zmniejszania
# ratio: "size" (wg w×h) / "free" / "orig" / "1:1", "3:2" ...
# fmt: jpg / png / webp / tif   sharpen: 0 brak, 1 lekkie, 2 mocniejsze
PROFILES = [
    {"name": "Facebook – post", "key": "fb_post", "w": 2048, "h": 2048, "mode": "fit", "q": 92, "sharpen": 1,
     "desc": "Zdjęcie do posta lub albumu. Dłuższy bok 2048 px (największy, jaki Facebook pokazuje bez "
             "dodatkowego zmniejszania), bez przycinania."},
    {"name": "Facebook – zdjęcie w tle", "key": "fb_tlo", "w": 1702, "h": 630, "mode": "crop", "q": 92,
     "sharpen": 1, "guide": "fbcover",
     "desc": "Zdjęcie w tle profilu. Proporcje 851 × 315 w podwójnej rozdzielczości dla ostrości. "
             "Żółta przerywana ramka = co widać na telefonie (boki są tam obcinane)."},
    {"name": "Facebook – zdjęcie profilowe", "key": "fb_profilowe", "w": 720, "h": 720, "mode": "crop", "q": 92,
     "sharpen": 1, "guide": "circle", "desc": "Kwadrat 720 × 720. Facebook pokazuje go w kółku – ważne rzeczy trzymaj w środku."},
    {"name": "Facebook – wydarzenie", "key": "fb_wydarzenie", "w": 1920, "h": 1005, "mode": "crop", "q": 92,
     "sharpen": 1, "desc": "Zdjęcie w tle wydarzenia, 1920 × 1005."},
    {"name": "Facebook – grupa (zdjęcie w tle)", "key": "fb_grupa", "w": 1640, "h": 856, "mode": "crop", "q": 92,
     "sharpen": 1, "desc": "Zdjęcie w tle grupy, 1640 × 856."},
    {"name": "Facebook – relacja (story)", "key": "fb_relacja", "w": 1080, "h": 1920, "mode": "crop", "q": 90,
     "sharpen": 1, "guide": "story", "desc": "Pion 9:16, 1080 × 1920. Pas u góry i u dołu mogą zasłaniać przyciski."},
    {"name": "Instagram – kwadrat", "key": "ig_kwadrat", "w": 1080, "h": 1080, "mode": "crop", "q": 90, "sharpen": 1,
     "desc": "1080 × 1080 (1:1)."},
    {"name": "Instagram – pion 4:5", "key": "ig_4x5", "w": 1080, "h": 1350, "mode": "crop", "q": 90, "sharpen": 1,
     "desc": "1080 × 1350 – najczęściej używany format posta."},
    {"name": "WhatsApp / Messenger / e-mail", "key": "do_wyslania", "w": 1600, "h": 1600, "mode": "fit", "q": 82,
     "desc": "Mały plik do wysłania: dłuższy bok 1600 px, bez przycinania."},
    {"name": "Wydruk 10 × 15 cm", "key": "druk_10x15", "w": 1800, "h": 1200, "mode": "crop", "q": 95, "rot": True,
     "dpi": 300, "desc": "1800 × 1200 przy 300 dpi. Pion/poziom dobierany do zdjęcia."},
    {"name": "Wydruk 13 × 18 cm", "key": "druk_13x18", "w": 2126, "h": 1535, "mode": "crop", "q": 95, "rot": True,
     "dpi": 300, "desc": "2126 × 1535 przy 300 dpi."},
    {"name": "Tapeta na pulpit", "key": "tapeta", "w": 1920, "h": 1080, "mode": "crop", "q": 92,
     "desc": "Tło pulpitu. Zmień rozmiar na 2560 × 1440 albo 3840 × 2160, jeśli masz większy monitor."},
    {"name": "Własne kadrowanie", "key": "kadr", "w": 0, "h": 0, "mode": "crop", "ratio": "free", "q": 95, "rot": True,
     "desc": "Dowolny kadr w pełnej rozdzielczości. Wybierz proporcje albo „Dowolne” i ciągnij za rogi ramki."},
    {"name": "Konwersja formatu", "key": "konwersja", "w": 0, "h": 0, "mode": "full", "q": 95,
     "desc": "Zmiana formatu bez zmiany rozmiaru, np. RAW → JPG, JPG → PNG, HEIC → JPG. Wybierz format niżej."},
    {"name": "Zmniejszenie", "key": "zmniejszone", "w": 3000, "h": 3000, "mode": "fit", "q": 90,
     "desc": "Zmniejsza zdjęcia do podanego dłuższego boku, bez przycinania."},
]
RATIOS = [("Wg rozmiaru", "size"), ("Dowolne", "free"), ("Jak oryginał", "orig"), ("1:1", "1:1"), ("3:2", "3:2"),
          ("4:3", "4:3"), ("16:9", "16:9"), ("4:5", "4:5"), ("5:4", "5:4"), ("9:16", "9:16"), ("2:1", "2:1")]
FORMATS = [("JPG", "jpg"), ("PNG (bez strat)", "png"), ("WEBP", "webp"), ("TIFF (bez strat)", "tif")]
EDIT_KEYS = ("w", "h", "mode", "ratio", "fmt", "q", "sharpen")


def open_full(p):
    """Pełna rozdzielczość do eksportu (RAW wywoływany w całości), kolory w sRGB."""
    if p.kind == "raw":
        if rawpy is None:
            raise IOError("brak obsługi RAW")
        with rawpy.imread(p.path) as r:
            rgb = r.postprocess(use_camera_wb=True, output_bps=8)
        return Image.fromarray(rgb)
    im = Image.open(p.path)
    icc = im.info.get("icc_profile")
    im = ImageOps.exif_transpose(im)
    has_alpha = im.mode in ("RGBA", "LA") or (im.mode == "P" and "transparency" in im.info)
    im = im.convert("RGBA" if has_alpha else "RGB")
    if icc and not has_alpha:
        try:
            from PIL import ImageCms
            src = ImageCms.ImageCmsProfile(io.BytesIO(icc))
            dst = ImageCms.createProfile("sRGB")
            im = ImageCms.profileToProfile(im, src, dst, outputMode="RGB")
        except Exception:
            pass
    return im


def crop_box(W, H, aspect, c):
    """c = [cx, cy, skala, obrót, skala_wys] -> kadr (x, y, w, h). aspect None = kadr dowolny."""
    cx, cy, s = c[0], c[1], c[2]
    if aspect is None:
        w, h = W * s, H * (c[4] if len(c) > 4 else s)
    else:
        if W / H > aspect:
            h, w = H, H * aspect
        else:
            w, h = W, W / aspect
        w, h = w * s, h * s
    x = min(max(cx * W - w / 2, 0), W - w)
    y = min(max(cy * H - h / 2, 0), H - h)
    return x, y, w, h


class CropView(QWidget):
    changed = Signal()

    def __init__(self):
        super().__init__()
        self.setMinimumSize(560, 360)
        self.setMouseTracking(True)
        self.pm = None
        self.active = False
        self.aspect = None
        self.c = [0.5, 0.5, 1.0, False, 1.0]
        self.guide = None
        self._drag = None
        self._corner = None

    def set_image(self, pm):
        self.pm = pm
        self.update()

    def img_rect(self):
        if not self.pm:
            return None
        s = min(self.width() / self.pm.width(), self.height() / self.pm.height())
        w, h = self.pm.width() * s, self.pm.height() * s
        return (self.width() - w) / 2, (self.height() - h) / 2, w, h

    def box(self):
        r = self.img_rect()
        x, y, w, h = crop_box(r[2], r[3], self.aspect, self.c)
        return r[0] + x, r[1] + y, w, h

    def paintEvent(self, e):
        pt = QPainter(self)
        pt.fillRect(self.rect(), QColor("#1b1e23"))
        r = self.img_rect()
        if not r:
            pt.setPen(QColor("#aaa"))
            pt.drawText(self.rect(), Qt.AlignCenter, "Wczytywanie…")
            return
        ix, iy, iw, ih = r
        pt.setRenderHint(QPainter.SmoothPixmapTransform)
        pt.drawPixmap(int(ix), int(iy), int(iw), int(ih), self.pm)
        if not self.active:
            return
        x, y, w, h = self.box()
        shade = QColor(0, 0, 0, 150)
        pt.fillRect(int(ix), int(iy), int(iw), int(y - iy), shade)
        pt.fillRect(int(ix), int(y + h), int(iw), int(iy + ih - y - h) + 1, shade)
        pt.fillRect(int(ix), int(y), int(x - ix), int(h), shade)
        pt.fillRect(int(x + w), int(y), int(ix + iw - x - w) + 1, int(h), shade)
        pen = pt.pen()
        pen.setColor(QColor("#ffffff"))
        pen.setWidth(2)
        pt.setPen(pen)
        pt.setBrush(Qt.NoBrush)
        pt.drawRect(int(x), int(y), int(w), int(h))
        pt.setBrush(QColor("#ffffff"))
        for cx_, cy_ in ((x, y), (x + w, y), (x, y + h), (x + w, y + h)):  # uchwyty w rogach
            pt.drawRect(int(cx_) - 5, int(cy_) - 5, 10, 10)
        pt.setBrush(Qt.NoBrush)
        pen.setWidth(1)
        pen.setColor(QColor(255, 255, 255, 90))
        pt.setPen(pen)
        for k in (1, 2):
            pt.drawLine(int(x + w * k / 3), int(y), int(x + w * k / 3), int(y + h))
            pt.drawLine(int(x), int(y + h * k / 3), int(x + w), int(y + h * k / 3))
        pen.setColor(QColor("#ffd54a"))
        pen.setWidth(2)
        pen.setStyle(Qt.DashLine)
        pt.setPen(pen)
        if self.guide == "fbcover":
            mw = h * 16 / 9
            pt.drawRect(int(x + (w - mw) / 2), int(y), int(mw), int(h))
            pt.drawText(int(x + (w - mw) / 2) + 6, int(y) + 16, "widok na telefonie")
        elif self.guide == "circle":
            pt.drawEllipse(int(x), int(y), int(w), int(h))
        elif self.guide == "story":
            m = h * 0.14
            pt.drawLine(int(x), int(y + m), int(x + w), int(y + m))
            pt.drawLine(int(x), int(y + h - m), int(x + w), int(y + h - m))
        # wymiary kadru w pikselach oryginału
        if self.pm and self.real_size:
            k = self.real_size[0] / iw
            pt.setPen(QColor("#ffffff"))
            pt.drawText(int(x) + 6, int(y + h) - 8, f"{round(w * k)} × {round(h * k)} px")

    real_size = None

    def corner_at(self, pos):
        if not self.active or not self.pm:
            return None
        x, y, w, h = self.box()
        for i, (cx_, cy_) in enumerate(((x, y), (x + w, y), (x, y + h), (x + w, y + h))):
            if abs(pos.x() - cx_) < 12 and abs(pos.y() - cy_) < 12:
                return i
        return None

    def mousePressEvent(self, e):
        if not self.active:
            return
        self._corner = self.corner_at(e.position())
        self._drag = e.position()

    def mouseMoveEvent(self, e):
        pos = e.position()
        if self._drag is None:
            c = self.corner_at(pos)
            self.setCursor(Qt.SizeFDiagCursor if c in (0, 3) else Qt.SizeBDiagCursor if c in (1, 2)
                           else Qt.OpenHandCursor if self.active else Qt.ArrowCursor)
            return
        r = self.img_rect()
        ix, iy, iw, ih = r
        if self._corner is None:  # przesuwanie
            d = pos - self._drag
            self._drag = pos
            self.c[0] = min(max(self.c[0] + d.x() / iw, 0), 1)
            self.c[1] = min(max(self.c[1] + d.y() / ih, 0), 1)
        else:  # zmiana wielkości – przeciwległy róg stoi w miejscu
            x, y, w, h = self.box()
            ax = x + w if self._corner in (0, 2) else x
            ay = y + h if self._corner in (0, 1) else y
            px = min(max(pos.x(), ix), ix + iw)
            py = min(max(pos.y(), iy), iy + ih)
            nw, nh = max(abs(px - ax), 20), max(abs(py - ay), 20)
            if self.aspect is None:
                self.c[2] = min(nw / iw, 1.0)
                if len(self.c) < 5:
                    self.c.append(1.0)
                self.c[4] = min(nh / ih, 1.0)
                w2, h2 = nw, nh
            else:
                mw, mh = (ih * self.aspect, ih) if iw / ih > self.aspect else (iw, iw / self.aspect)
                s = max(nw / mw, nh / mh)
                self.c[2] = min(max(s, 0.08), 1.0)
                w2, h2 = mw * self.c[2], mh * self.c[2]
            sx = -1 if self._corner in (0, 2) else 1
            sy = -1 if self._corner in (0, 1) else 1
            self.c[0] = (ax + sx * w2 / 2 - ix) / iw
            self.c[1] = (ay + sy * h2 / 2 - iy) / ih
        self.clamp()
        self.update()
        self.changed.emit()

    def mouseReleaseEvent(self, e):
        self._drag = None
        self._corner = None

    def wheelEvent(self, e):
        if not self.active:
            return
        f = 0.95 if e.angleDelta().y() > 0 else 1.05
        self.c[2] = min(max(self.c[2] * f, 0.08), 1.0)
        if self.aspect is None and len(self.c) > 4:
            self.c[4] = min(max(self.c[4] * f, 0.05), 1.0)
        self.clamp()
        self.update()
        self.changed.emit()

    def clamp(self):
        r = self.img_rect()
        if not r or not self.active:
            return
        x, y, w, h = crop_box(r[2], r[3], self.aspect, self.c)
        self.c[0] = (x + w / 2) / r[2]
        self.c[1] = (y + h / 2) / r[3]


class ProfileDialog(QDialog):
    def __init__(self, parent):
        super().__init__(parent)
        self.setWindowTitle("Nowy profil eksportu")
        lay = QVBoxLayout(self)
        lay.addWidget(QLabel("Podaj nazwę. Rozmiar, format i jakość ustawisz potem w oknie eksportu."))
        self.name = QLineEdit()
        self.name.setPlaceholderText("np. Allegro, Fotoksiążka, Kalendarz, OLX")
        lay.addWidget(self.name)
        bl = QHBoxLayout()
        bl.addStretch(1)
        ok = QPushButton("Utwórz")
        cancel = QPushButton("Anuluj")
        bl.addWidget(ok)
        bl.addWidget(cancel)
        lay.addLayout(bl)
        ok.clicked.connect(self.check)
        cancel.clicked.connect(self.reject)

    def check(self):
        if not self.name.text().strip():
            return
        self.result_profile = {"name": self.name.text().strip(), "w": 1920, "h": 1080, "mode": "crop",
                               "q": 90, "fmt": "jpg", "sharpen": 0, "rot": True, "custom": True,
                               "desc": "Twój profil – ustaw rozmiar, format i jakość poniżej."}
        self.accept()


def ratio_value(r, prof, W, H):
    """Proporcje kadru (szer/wys) albo None = dowolne."""
    if r == "free":
        return None
    if r == "orig":
        return W / H
    if r == "size" or not r:
        return prof["w"] / prof["h"] if prof.get("w") and prof.get("h") else W / H
    a, b = r.split(":")
    return int(a) / int(b)


class ExportDialog(QDialog):
    loaded = Signal(int, QImage)

    def __init__(self, win, photos):
        super().__init__(win)
        self.win = win
        self.photos = [p for p in photos if p.kind in ("img", "raw")]
        self.skipped = len(photos) - len(self.photos)
        self.setWindowTitle("Eksport i kadrowanie")
        self.resize(1180, 780)
        self.idx = 0
        self.crops = {}  # (indeks, profil) -> [cx, cy, skala, obrót, skala_wys]
        self.previews = {}
        self.real_sizes = {}
        self._loading_ui = False
        lay = QHBoxLayout(self)
        left = QVBoxLayout()
        left.addWidget(QLabel("<b>Do czego?</b>"))
        self.plist = QListWidget()
        self.plist.setMinimumWidth(310)
        self.plist.setStyleSheet("QListWidget{font-size:13px;} QListWidget::item{padding:4px;}")
        self.plist.setContextMenuPolicy(Qt.CustomContextMenu)
        self.plist.customContextMenuRequested.connect(self.profile_menu)
        left.addWidget(self.plist, 1)
        b_add = QPushButton("+ Nowy własny profil…")
        b_add.clicked.connect(self.add_profile)
        left.addWidget(b_add)
        lay.addLayout(left)

        right = QVBoxLayout()
        self.desc = QLabel()
        self.desc.setWordWrap(True)
        self.desc.setStyleSheet("font-size:13px;padding:4px;")
        right.addWidget(self.desc)
        self.view = CropView()
        right.addWidget(self.view, 1)
        nav = QHBoxLayout()
        self.b_prev = QPushButton("◀")
        self.b_next = QPushButton("▶")
        self.counter = QLabel()
        self.hint = QLabel("Przeciągnij kadr, ciągnij za rogi, kółko myszy = wielkość.")
        self.hint.setStyleSheet("color:#777;")
        self.b_rot = QPushButton("⟳ Pion / poziom")
        self.b_reset = QPushButton("Cały kadr")
        self.b_all = QPushButton("Ten kadr dla wszystkich")
        nav.addWidget(self.b_prev)
        nav.addWidget(self.counter)
        nav.addWidget(self.b_next)
        nav.addSpacing(10)
        nav.addWidget(self.hint, 1)
        for b in (self.b_rot, self.b_reset, self.b_all):
            nav.addWidget(b)
        right.addLayout(nav)

        # --- ustawienia profilu
        box = QWidget()
        box.setStyleSheet("QWidget#ust{background:#f1f3f5;border-radius:6px;}")
        box.setObjectName("ust")
        g = QVBoxLayout(box)
        g.setContentsMargins(10, 6, 10, 6)
        r1 = QHBoxLayout()
        self.mode = QComboBox()
        self.mode.addItems(["Kadruj (przytnij do proporcji)", "Zmniejsz bez przycinania", "Bez zmiany rozmiaru"])
        self.ratio = QComboBox()
        self.ratio.addItems([n for n, _ in RATIOS])
        self.wbox = QLineEdit()
        self.hbox = QLineEdit()
        for b in (self.wbox, self.hbox):
            b.setFixedWidth(64)
        self.size_lab = QLabel("Rozmiar:")
        self.x_lab = QLabel("×")
        self.px_lab = QLabel("px")
        r1.addWidget(QLabel("Sposób:"))
        r1.addWidget(self.mode)
        self.ratio_lab = QLabel("  Proporcje:")
        r1.addWidget(self.ratio_lab)
        r1.addWidget(self.ratio)
        r1.addWidget(QLabel("  "))
        r1.addWidget(self.size_lab)
        r1.addWidget(self.wbox)
        r1.addWidget(self.x_lab)
        r1.addWidget(self.hbox)
        r1.addWidget(self.px_lab)
        r1.addStretch(1)
        g.addLayout(r1)
        r2 = QHBoxLayout()
        self.fmt = QComboBox()
        self.fmt.addItems([n for n, _ in FORMATS])
        self.q = QSlider(Qt.Horizontal)
        self.q.setRange(60, 100)
        self.q.setFixedWidth(150)
        self.q_lab = QLabel()
        self.sharp = QComboBox()
        self.sharp.addItems(["brak", "lekkie", "mocniejsze"])
        self.b_def = QPushButton("Przywróć domyślne")
        r2.addWidget(QLabel("Format:"))
        r2.addWidget(self.fmt)
        self.qt_lab = QLabel("  Jakość:")
        r2.addWidget(self.qt_lab)
        r2.addWidget(self.q)
        r2.addWidget(self.q_lab)
        r2.addWidget(QLabel("  Wyostrzanie:"))
        r2.addWidget(self.sharp)
        r2.addStretch(1)
        r2.addWidget(self.b_def)
        g.addLayout(r2)
        self.note = QLabel()
        self.note.setStyleSheet("color:#666;font-size:11px;")
        g.addWidget(self.note)
        right.addWidget(box)

        opts = QHBoxLayout()
        self.strip = QCheckBox("Usuń dane z aparatu (data, model, GPS) – zalecane przy publikowaniu")
        self.strip.setChecked(True)
        opts.addWidget(self.strip)
        opts.addStretch(1)
        right.addLayout(opts)
        dest = QHBoxLayout()
        dest.addWidget(QLabel("Zapisz do:"))
        self.dest = QLineEdit(win.st.export_dir or str(Path.home() / "Pictures" / "Eksport"))
        b_dest = QPushButton("Zmień…")
        b_dest.clicked.connect(self.choose_dest)
        dest.addWidget(self.dest, 1)
        dest.addWidget(b_dest)
        right.addLayout(dest)
        dest.addWidget(QLabel(" (w podfolderze z nazwą profilu)"))
        bl = QHBoxLayout()
        bl.addStretch(1)
        self.b_go = QPushButton()
        self.b_go.setStyleSheet("font-weight:bold;padding:8px 18px;")
        cancel = QPushButton("Zamknij")
        bl.addWidget(self.b_go)
        bl.addWidget(cancel)
        right.addLayout(bl)
        lay.addLayout(right, 1)

        self.fill_profiles()
        self.plist.currentRowChanged.connect(self.on_profile)
        self.b_prev.clicked.connect(lambda: self.go(-1))
        self.b_next.clicked.connect(lambda: self.go(1))
        self.b_rot.clicked.connect(self.rotate)
        self.b_reset.clicked.connect(self.reset)
        self.b_all.clicked.connect(self.same_for_all)
        self.b_def.clicked.connect(self.defaults)
        self.b_go.clicked.connect(self.run)
        cancel.clicked.connect(self.close)
        self.loaded.connect(self.on_loaded)
        for wdg in (self.mode, self.ratio, self.fmt, self.sharp):
            wdg.currentIndexChanged.connect(self.ui_changed)
        self.q.valueChanged.connect(self.ui_changed)
        self.wbox.editingFinished.connect(self.ui_changed)
        self.hbox.editingFinished.connect(self.ui_changed)
        self.b_go.setText(f"Eksportuj ({len(self.photos)})")
        names = [p["name"] for p in self.profiles]
        last = win.st.export_profile
        self.plist.setCurrentRow(names.index(last) if last in names else 0)
        self.show_photo()

    # ----- profile
    def fill_profiles(self):
        ov = self.win.st.profile_overrides
        self.profiles = [{**p, "fmt": p.get("fmt", "jpg"), "sharpen": p.get("sharpen", 0),
                          "ratio": p.get("ratio", "size"), **ov.get(p["name"], {})} for p in PROFILES]
        self.profiles += self.win.st.custom_profiles
        row = self.plist.currentRow()
        self.plist.blockSignals(True)
        self.plist.clear()
        for p in self.profiles:
            mark = " ✎" if p["name"] in ov or p.get("custom") else ""
            self.plist.addItem(p["name"] + mark)
        self.plist.blockSignals(False)
        if row >= 0:
            self.plist.setCurrentRow(min(row, len(self.profiles) - 1))

    def prof(self):
        return self.profiles[max(self.plist.currentRow(), 0)]

    def key(self):
        return (self.idx, self.prof()["name"])

    def on_profile(self, _):
        p = self.prof()
        self._loading_ui = True
        self.desc.setText(f"<b>{p['name']}</b><br>{p.get('desc', '')}")
        self.mode.setCurrentIndex({"crop": 0, "fit": 1, "full": 2}[p["mode"]])
        self.ratio.setCurrentIndex([v for _, v in RATIOS].index(p.get("ratio", "size")))
        self.wbox.setText(str(p.get("w") or ""))
        self.hbox.setText(str(p.get("h") or ""))
        self.fmt.setCurrentIndex([v for _, v in FORMATS].index(p.get("fmt", "jpg")))
        self.q.setValue(int(p.get("q", 90)))
        self.sharp.setCurrentIndex(int(p.get("sharpen", 0)))
        self._loading_ui = False
        self.update_ui()
        self.apply_crop()

    def update_ui(self):
        p = self.prof()
        crop = p["mode"] == "crop"
        fit = p["mode"] == "fit"
        for w in (self.ratio, self.ratio_lab, self.b_reset, self.b_all, self.hint):
            w.setVisible(crop)
        self.b_rot.setVisible(crop and p.get("ratio", "size") not in ("free",))
        for w in (self.size_lab, self.wbox, self.px_lab):
            w.setVisible(p["mode"] != "full")
        for w in (self.x_lab, self.hbox):
            w.setVisible(crop)
        self.size_lab.setText("Dłuższy bok:" if fit else "Rozmiar:")
        lossy = p.get("fmt", "jpg") in ("jpg", "webp")
        for w in (self.q, self.q_lab, self.qt_lab):
            w.setVisible(lossy)
        self.q_lab.setText(str(self.q.value()))
        bits = []
        if crop and not (p.get("w") and p.get("h")):
            bits.append("Rozmiar pusty = pełna rozdzielczość kadru.")
        if crop and p.get("ratio", "size") != "size" and p.get("w") and p.get("h"):
            bits.append("Proporcje inne niż rozmiar: zdjęcie zmieści się w podanym rozmiarze.")
        if lossy:
            bits.append("Jakość 90–92 to najlepszy kompromis dla Facebooka (i tak kompresuje pliki).")
        if p.get("fmt") == "png":
            bits.append("PNG: duże pliki, ale bez strat – dobre dla grafik z tekstem.")
        self.note.setText("  ".join(bits))
        self.b_def.setVisible(p["name"] in self.win.st.profile_overrides and not p.get("custom"))

    def ui_changed(self, *_):
        if self._loading_ui:
            return
        p = self.prof()
        try:
            w = int(self.wbox.text() or 0)
            h = int(self.hbox.text() or 0)
        except ValueError:
            w, h = p.get("w", 0), p.get("h", 0)
        new = {"mode": ["crop", "fit", "full"][self.mode.currentIndex()],
               "ratio": RATIOS[self.ratio.currentIndex()][1], "w": max(0, min(w, 20000)),
               "h": max(0, min(h, 20000)), "fmt": FORMATS[self.fmt.currentIndex()][1],
               "q": self.q.value(), "sharpen": self.sharp.currentIndex()}
        if new["mode"] == "fit" and not new["w"]:
            new["w"] = 2048
        if p.get("custom"):
            p.update(new)
        else:
            base = next(x for x in PROFILES if x["name"] == p["name"])
            base_full = {"fmt": "jpg", "sharpen": 0, "ratio": "size", **base}
            diff = {k: v for k, v in new.items() if base_full.get(k) != v}
            if diff:
                self.win.st.profile_overrides[p["name"]] = diff
            else:
                self.win.st.profile_overrides.pop(p["name"], None)
            p.update(new)
        self.win.st.save()
        self.plist.item(self.plist.currentRow()).setText(
            p["name"] + (" ✎" if p["name"] in self.win.st.profile_overrides or p.get("custom") else ""))
        for k in [k for k in self.crops if k[1] == p["name"]]:
            self.crops.pop(k)  # proporcje mogły się zmienić
        self.update_ui()
        self.apply_crop()

    def defaults(self):
        self.win.st.profile_overrides.pop(self.prof()["name"], None)
        self.win.st.save()
        self.fill_profiles()
        self.on_profile(0)

    # ----- kadr
    def cur_aspect(self, c):
        p = self.prof()
        pm = self.previews.get(self.idx)
        W, H = (pm.width(), pm.height()) if pm else (3, 2)
        a = ratio_value(p.get("ratio", "size"), p, W, H)
        if a is None:
            return None
        return 1 / a if c[3] else a

    def auto_rot(self):
        p = self.prof()
        pm = self.previews.get(self.idx)
        if not (p.get("rot") and pm is not None):
            return False
        a = ratio_value(p.get("ratio", "size"), p, pm.width(), pm.height())
        if a is None or abs(a - 1) < 0.01:
            return False
        return (pm.height() > pm.width()) != (a < 1)

    def apply_crop(self):
        p = self.prof()
        self.view.active = p["mode"] == "crop"
        c = self.crops.get(self.key())
        if c is None:
            c = [0.5, 0.5, 1.0, self.auto_rot(), 1.0]
            if self.view.active:
                self.crops[self.key()] = c
        self.view.c = c
        self.view.aspect = self.cur_aspect(c) if self.view.active else None
        self.view.guide = p.get("guide") if self.view.active else None
        ph = self.photos[self.idx] if self.photos else None
        self.view.real_size = self.real_sizes.get(self.idx) if ph else None
        if self.view.active:
            self.view.clamp()
        self.view.update()

    real_sizes = {}

    def rotate(self):
        c = self.crops.get(self.key())
        if c is not None:
            c[3] = not c[3]
            c[2] = 1.0
            self.apply_crop()

    def reset(self):
        c = self.crops.get(self.key())
        if c is not None:
            c[0] = c[1] = 0.5
            c[2] = 1.0
            if len(c) > 4:
                c[4] = 1.0
            self.apply_crop()

    def same_for_all(self):
        c = self.crops.get(self.key())
        if c is None:
            return
        for i in range(len(self.photos)):
            self.crops[(i, self.prof()["name"])] = list(c)
        self.win.statusBar().showMessage("Ten sam kadr ustawiony dla wszystkich zaznaczonych zdjęć.", 5000)

    def go(self, d):
        n = self.idx + d
        if 0 <= n < len(self.photos):
            self.idx = n
            self.show_photo()

    def show_photo(self):
        n = len(self.photos)
        self.counter.setText(f"{self.idx + 1} / {n}" if n else "0")
        self.b_prev.setEnabled(self.idx > 0)
        self.b_next.setEnabled(self.idx < n - 1)
        if not n:
            self.view.set_image(None)
            return
        pm = self.previews.get(self.idx)
        self.view.set_image(pm)
        self.apply_crop()
        if pm is None:
            i, p = self.idx, self.photos[self.idx]

            def work():
                try:
                    im = open_any(p.path, p.kind, 1400)
                    q = pil_to_qimage(im)
                except Exception:
                    q = placeholder("Nie można otworzyć", 600)
                self.loaded.emit(i, q)
            threading.Thread(target=work, daemon=True).start()

    def on_loaded(self, i, img):
        self.previews[i] = QPixmap.fromImage(img)
        p = self.photos[i]
        try:
            if p.kind == "raw" and rawpy is not None:
                with rawpy.imread(p.path) as r:
                    rs = (r.sizes.width, r.sizes.height)
                if (rs[0] > rs[1]) != (img.width() > img.height()):
                    rs = (rs[1], rs[0])
                self.real_sizes[i] = rs
            else:
                with Image.open(p.path) as im:
                    rs = im.size
                    if im.getexif().get(0x0112) in (5, 6, 7, 8):
                        rs = (rs[1], rs[0])
                self.real_sizes[i] = rs
        except Exception:
            pass
        if i == self.idx:
            for k in [k for k in self.crops if k[0] == i]:
                self.crops.pop(k)  # pion/poziom dobierany po wczytaniu
            self.show_photo()

    def choose_dest(self):
        d = QFileDialog.getExistingDirectory(self, "Gdzie zapisać?", self.dest.text())
        if d:
            self.dest.setText(os.path.normpath(d))

    def add_profile(self):
        dlg = ProfileDialog(self)
        if dlg.exec():
            self.win.st.custom_profiles.append(dlg.result_profile)
            self.win.st.save()
            self.fill_profiles()
            self.plist.setCurrentRow(len(self.profiles) - 1)

    def profile_menu(self, pos):
        r = self.plist.indexAt(pos).row()
        if r < 0:
            return
        m = QMenu(self)
        if r >= len(PROFILES):
            m.addAction("Usuń ten profil", lambda: self.del_profile(r))
        elif self.profiles[r]["name"] in self.win.st.profile_overrides:
            m.addAction("Przywróć ustawienia domyślne", lambda: (self.plist.setCurrentRow(r), self.defaults()))
        else:
            return
        m.exec(self.plist.viewport().mapToGlobal(pos))

    def del_profile(self, r):
        del self.win.st.custom_profiles[r - len(PROFILES)]
        self.win.st.save()
        self.fill_profiles()
        self.plist.setCurrentRow(0)

    # ----- zapis
    def run(self):
        if not self.photos:
            return
        prof = self.prof()
        folder = re.sub(r"\s+", " ", re.sub(r'[\\/*?"<>|]', ",", prof["name"]).replace(":", "x")
                        .replace("–", "-")).replace(" ,", ",").strip()
        dest = Path(self.dest.text().strip() or (Path.home() / "Pictures" / "Eksport")) / folder
        try:
            dest.mkdir(parents=True, exist_ok=True)
        except Exception as e:
            QMessageBox.warning(self, APP_NAME, f"Nie można utworzyć folderu:\n{e}")
            return
        self.win.st.export_dir = self.dest.text().strip()
        self.win.st.export_profile = prof["name"]
        self.win.st.save()
        dlg = QProgressDialog("Eksport…", "Przerwij", 0, len(self.photos), self)
        dlg.setWindowModality(Qt.WindowModal)
        dlg.setMinimumDuration(0)
        done, errors, total = 0, [], 0
        for i, p in enumerate(self.photos):
            if dlg.wasCanceled():
                break
            dlg.setLabelText(f"{p.name}  ({i + 1} z {len(self.photos)})")
            QApplication.processEvents()
            try:
                total += self.export_one(i, p, prof, dest)
                done += 1
            except Exception as e:
                errors.append(f"{p.name}: {e}")
            dlg.setValue(i + 1)
        dlg.close()
        msg = f"Zapisano {done} plików ({human_size(total)}) w folderze:\n{dest}"
        if self.skipped:
            msg += f"\n\nPominięto filmy: {self.skipped}"
        if errors:
            msg += "\n\nBłędy:\n" + "\n".join(errors[:8])
        box = QMessageBox(self)
        box.setWindowTitle(APP_NAME)
        box.setText(msg)
        b_open = box.addButton("Otwórz folder", QMessageBox.ActionRole)
        box.addButton("OK", QMessageBox.AcceptRole)
        box.exec()
        if box.clickedButton() == b_open:
            open_file(str(dest))

    def export_one(self, i, p, prof, dest):
        im = open_full(p)
        W, H = im.size
        pv = self.previews.get(i)
        if p.kind == "raw" and pv is not None:  # podgląd RAW mógł mieć inne proporcje niż pełny obraz
            pa = pv.width() / pv.height()
            if abs(W / H - pa) > 0.02:
                x, y, w, h = crop_box(W, H, pa, [0.5, 0.5, 1.0])
                im = im.crop((round(x), round(y), round(x + w), round(y + h)))
                W, H = im.size
        mode = prof["mode"]
        if mode == "crop":
            c = self.crops.get((i, prof["name"]))
            if c is None:
                a0 = ratio_value(prof.get("ratio", "size"), prof, W, H)
                rot = bool(prof.get("rot") and a0 and abs(a0 - 1) > 0.01 and (H > W) != (a0 < 1))
                c = [0.5, 0.5, 1.0, rot, 1.0]
            a = ratio_value(prof.get("ratio", "size"), prof, W, H)
            if a is not None and c[3]:
                a = 1 / a
            x, y, w, h = crop_box(W, H, a, c)
            im = im.crop((round(x), round(y), round(x + w), round(y + h)))
            tw, th = prof.get("w") or 0, prof.get("h") or 0
            if tw and th:
                if c[3]:
                    tw, th = th, tw
                if prof.get("ratio", "size") == "size":
                    im = im.resize((tw, th), Image.LANCZOS)
                else:
                    im.thumbnail((max(tw, th), max(tw, th)) if prof.get("ratio") == "free" else (tw, th), Image.LANCZOS)
        elif mode == "fit":
            side = prof.get("w") or 2048
            im.thumbnail((side, side), Image.LANCZOS)
        sh = int(prof.get("sharpen", 0))
        if sh and mode != "full":
            from PIL import ImageFilter
            im = im.filter(ImageFilter.UnsharpMask(radius=0.8 if sh == 1 else 1.2,
                                                   percent=60 if sh == 1 else 110, threshold=2))
        fmt = prof.get("fmt", "jpg")
        ext = {"jpg": ".jpg", "png": ".png", "webp": ".webp", "tif": ".tif"}[fmt]
        name = os.path.splitext(p.name)[0]
        suffix = prof.get("key") or re.sub(r"[^A-Za-z0-9]+", "_", prof["name"].lower().translate(
            str.maketrans("ąćęłńóśźż", "acelnoszz"))).strip("_")[:30]
        out = dest / f"{name}_{suffix}{ext}"
        n = 2
        while out.exists():
            out = dest / f"{name}_{suffix}_{n}{ext}"
            n += 1
        kw = {}
        if prof.get("dpi"):
            kw["dpi"] = (prof["dpi"], prof["dpi"])
        if not self.strip.isChecked() and p.kind == "img" and fmt in ("jpg", "webp", "png", "tif"):
            try:
                with Image.open(p.path) as src:
                    ex = src.getexif()
                    ex[0x0112] = 1
                    kw["exif"] = ex.tobytes()
            except Exception:
                pass
        q = int(prof.get("q", 90))
        if fmt == "jpg":
            im = im.convert("RGB")
            im.save(out, "JPEG", quality=q, optimize=True, progressive=True, subsampling=0 if q >= 90 else 2, **kw)
        elif fmt == "webp":
            im.save(out, "WEBP", quality=q, method=6, **kw)
        elif fmt == "png":
            im.save(out, "PNG", optimize=True, **kw)
        else:
            im.save(out, "TIFF", compression="tiff_lzw", **kw)
        return out.stat().st_size


# ---------------------------------------------------------------- okna pomocnicze
class FoldersDialog(QDialog):
    def __init__(self, win):
        super().__init__(win)
        self.setWindowTitle("Foldery ze zdjęciami")
        self.resize(620, 380)
        lay = QVBoxLayout(self)
        lay.addWidget(QLabel("Program czyta zdjęcia ze wszystkich folderów z tej listy (razem z podfolderami).\n"
                             "Może to być folder na dysku, dysk zewnętrzny, pendrive albo folder z telefonu.\n"
                             "Jeśli to samo zdjęcie jest w dwóch miejscach, pokazane zostanie raz\n"
                             "(z folderu wyżej na liście)."))
        self.lst = QListWidget()
        self.lst.addItems(win.st.roots)
        lay.addWidget(self.lst, 1)
        bl = QHBoxLayout()
        add = QPushButton("+ Dodaj folder…")
        rem = QPushButton("Usuń z listy")
        up = QPushButton("▲ Wyżej")
        bl.addWidget(add)
        bl.addWidget(rem)
        bl.addWidget(up)
        bl.addStretch(1)
        ok = QPushButton("Zapisz")
        cancel = QPushButton("Anuluj")
        bl.addWidget(ok)
        bl.addWidget(cancel)
        lay.addLayout(bl)
        add.clicked.connect(self.add)
        rem.clicked.connect(lambda: self.lst.takeItem(self.lst.currentRow()))
        up.clicked.connect(self.up)
        ok.clicked.connect(self.accept)
        cancel.clicked.connect(self.reject)

    def add(self):
        d = QFileDialog.getExistingDirectory(self, "Wskaż folder ze zdjęciami", str(Path.home()))
        if d:
            d = os.path.normpath(d)
            if d not in self.folders():
                self.lst.addItem(d)

    def up(self):
        r = self.lst.currentRow()
        if r > 0:
            it = self.lst.takeItem(r)
            self.lst.insertItem(r - 1, it)
            self.lst.setCurrentRow(r - 1)

    def folders(self):
        return [self.lst.item(i).text() for i in range(self.lst.count())]


class DevicesDialog(QDialog):
    def __init__(self, win, counts):
        super().__init__(win)
        self.setWindowTitle("Urządzenia")
        self.resize(560, 420)
        lay = QVBoxLayout(self)
        lay.addWidget(QLabel("Program sam rozpoznaje aparat lub telefon po modelu zapisanym w zdjęciu.\n"
                             "Nowe urządzenie pojawi się tu samo – wpisz tylko, jak ma się nazywać."))
        self.t = QTableWidget(0, 3)
        self.t.setHorizontalHeaderLabels(["Model zapisany w zdjęciu", "Nazwa w programie", "Plików"])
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
            out[m] = (self.t.item(r, 1).text() or m).strip() or m
        return out


# ---------------------------------------------------------------- okno główne
ROLE_KEY = Qt.UserRole + 1


class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.st = Settings()
        self.photos, self.vis = [], []
        self.scanner = None
        self.setWindowTitle(APP_NAME)
        self.resize(1400, 860)
        self.build_ui()
        QTimer.singleShot(50, self.start)

    def build_ui(self):
        top = QWidget()
        tl = QHBoxLayout(top)
        tl.setContentsMargins(8, 8, 8, 4)
        self.search = QLineEdit()
        self.search.setPlaceholderText("Szukaj: miejsce, rok, data (np. 2019-05), urządzenie, nazwa pliku, folder…")
        self.search.setClearButtonEnabled(True)
        self.search.setMinimumHeight(34)
        self.search.setStyleSheet("font-size:15px;padding:2px 8px;")
        tl.addWidget(self.search, 3)
        tl.addWidget(QLabel("Pokaż:"))
        self.kind = QComboBox()
        self.kind.addItems(["Wszystko", "Tylko zdjęcia", "Tylko filmy", "Tylko RAW"])
        tl.addWidget(self.kind)
        tl.addWidget(QLabel("Urządzenie:"))
        self.dev = QComboBox()
        self.dev.setMinimumWidth(150)
        tl.addWidget(self.dev)
        self.fav_only = QCheckBox("★ Tylko ulubione")
        tl.addWidget(self.fav_only)
        b_fold = QPushButton("📁 Foldery…")
        b_fold.clicked.connect(self.edit_folders)
        tl.addWidget(b_fold)
        self.more = QPushButton("Więcej ▾")
        menu = QMenu(self)
        self.a_rep = QAction("Ukryj powtórzenia (to samo zdjęcie w kilku folderach)", self,
                             checkable=True, checked=self.st.hide_repeats)
        self.a_raw = QAction("Pokaż też RAW-y, które mają parę JPG", self, checkable=True,
                             checked=self.st.show_all_raw)
        self.a_dup = QAction("Pokaż foldery _Duplikaty", self, checkable=True, checked=self.st.show_dups)
        for a in (self.a_rep, self.a_raw, self.a_dup):
            menu.addAction(a)
        menu.addSeparator()
        menu.addAction("Urządzenia – nazwy…", self.edit_devices)
        menu.addAction("Czas pokazu slajdów…", self.edit_slide)
        menu.addAction("Odśwież (F5)", self.start)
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
        self.grid.setWordWrap(False)
        self.grid.setTextElideMode(Qt.ElideMiddle)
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
        self.b_info = QPushButton("ℹ Informacje")
        self.b_info.setCheckable(True)
        self.b_info.setChecked(self.st.show_info)
        head.addWidget(self.b_info)
        b_exp = QPushButton("⇪ Eksport / kadrowanie")
        b_exp.clicked.connect(self.export_selected)
        head.addWidget(b_exp)
        b_slide = QPushButton("▶ Pokaz slajdów")
        b_slide.clicked.connect(lambda: self.open_viewer(max(self.grid.currentIndex().row(), 0), slideshow=True))
        head.addWidget(b_slide)
        head.addWidget(QLabel("  Miniatury:"))
        self.size_sl = QSlider(Qt.Horizontal)
        self.size_sl.setRange(110, 260)
        self.size_sl.setValue(self.st.thumb)
        self.size_sl.setFixedWidth(130)
        self.size_sl.valueChanged.connect(self.apply_thumb_size)
        head.addWidget(self.size_sl)
        rl.addLayout(head)
        rl.addWidget(self.grid, 1)

        self.info_panel = InfoPanel()
        self.info_panel.setVisible(self.st.show_info)
        split = QSplitter()
        split.addWidget(self.tree)
        split.addWidget(right)
        split.addWidget(self.info_panel)
        split.setStretchFactor(1, 1)
        split.setSizes([300, 1000, 300])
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
        self.kind.currentIndexChanged.connect(self.refresh)
        self.fav_only.toggled.connect(self.refresh)
        for a in (self.a_rep, self.a_raw, self.a_dup):
            a.toggled.connect(self.opt_changed)
        self.tree.currentItemChanged.connect(lambda *_: self.fill_grid())
        self.grid.selectionModel().currentChanged.connect(self.update_info_panel)
        self.b_info.toggled.connect(self.toggle_info)
        QShortcut(QKeySequence("Ctrl+F"), self, activated=self.search.setFocus)
        QShortcut(QKeySequence("F5"), self, activated=self.start)

    def toggle_info(self, on):
        self.st.show_info = on
        self.st.save()
        self.info_panel.setVisible(on)
        self.update_info_panel()

    def update_info_panel(self, *_):
        if not self.info_panel.isVisible():
            return
        r = self.grid.currentIndex().row()
        self.info_panel.show_photo(self.model.items[r] if 0 <= r < len(self.model.items) else None)

    def apply_thumb_size(self, v):
        self.st.thumb = v
        self.grid.setIconSize(QSize(v, int(v * 0.75)))
        self.grid.setGridSize(QSize(v + 16, int(v * 0.75) + 40))

    # ---------- wczytywanie
    def start(self):
        if self.scanner is not None and self.scanner.isRunning():
            return
        if not [r for r in self.st.roots if os.path.isdir(r)]:
            guess = r"F:\Zdjęcia\Posortowane"
            if os.path.isdir(guess) and guess not in self.st.roots:
                self.st.roots.insert(0, guess)
                self.st.save()
            elif not self.edit_folders(first=True):
                self.statusBar().showMessage("Kliknij „📁 Foldery…” i dodaj folder ze zdjęciami.")
                return
        missing = [r for r in self.st.roots if not os.path.isdir(r)]
        self.statusBar().showMessage("Wczytuję zdjęcia… (pierwszy raz może to potrwać kilka minut)")
        if missing:
            self.statusBar().showMessage("Niedostępne (pominięte): " + ", ".join(missing))
        self.prog.setValue(0)
        self.prog.show()
        self.scanner = Scanner(self.st.roots)
        self.scanner.progress.connect(lambda i, n: (self.prog.setMaximum(max(n, 1)), self.prog.setValue(i)))
        self.scanner.done.connect(self.loaded)
        self.scanner.start()

    def edit_folders(self, first=False):
        dlg = FoldersDialog(self)
        if first:
            dlg.add()
        if dlg.exec():
            self.st.roots = dlg.folders()
            self.st.save()
            if not first:
                self.start()
            return bool(self.st.roots)
        return False

    def loaded(self, photos):
        self.prog.hide()
        stems = {}
        for p in photos:
            stems.setdefault((os.path.dirname(p.path) if p.kind != "raw" else os.path.dirname(
                os.path.dirname(p.path)) if os.path.basename(os.path.dirname(p.path)).upper() in ("RAW", "RAF")
                else os.path.dirname(p.path), os.path.splitext(p.name)[0].lower()), []).append(p)
        # para JPG+RAW: RAW w tym samym folderze lub w podfolderze RAW/RAF
        for key, group in stems.items():
            imgs = [p for p in group if p.kind == "img"]
            raws = [p for p in group if p.kind == "raw"]
            if imgs and raws:
                for p in imgs:
                    p.has_raw = True
                for r in raws:
                    r.paired = True
                    if not r.model:
                        r.model = imgs[0].model
        for p in photos:  # nieposortowane: rok i dzień z daty wykonania
            if not p.real_event and p.group == "main":
                day = (p.taken or "")[:10]
                p.year = day[:4] or "Bez daty"
                p.event_date = day or None
                p.event_dir = "@" + day
                p.event = day
        order = {r: i for i, r in enumerate(self.st.roots)}
        photos.sort(key=lambda p: (order.get(p.root, 99), p.path))
        seen = set()
        for p in photos:  # powtórzenia w różnych folderach
            k = (p.name.lower(), p.size)
            p.repeat = k in seen
            seen.add(k)
        photos.sort(key=lambda p: (p.taken or "9999", p.name))
        self.photos = photos
        self.rebuild_hay()
        self.fill_devices()
        self.refresh()
        n_rep = sum(1 for p in photos if p.repeat)
        self.statusBar().showMessage(f"Wczytano {len(photos)} plików z {len(self.st.roots)} folder(ów)"
                                     + (f", powtórzeń ukrytych: {n_rep}" if n_rep and self.st.hide_repeats else ""),
                                     10000)

    def rebuild_hay(self):
        dm = self.st.devices
        for p in self.photos:
            p.hay = " ".join([p.event or "", p.place or "", p.device(dm), p.name, p.folder or "",
                              (p.taken or "")[:10], p.year or "", p.model or ""]).lower()

    def fill_devices(self):
        cur = self.dev.currentText()
        self.dev.blockSignals(True)
        self.dev.clear()
        self.dev.addItem("Wszystkie")
        self.dev.addItems(sorted({p.device(self.st.devices) for p in self.photos}))
        self.dev.setCurrentIndex(max(self.dev.findText(cur), 0))
        self.dev.blockSignals(False)

    def opt_changed(self):
        self.st.hide_repeats = self.a_rep.isChecked()
        self.st.show_all_raw = self.a_raw.isChecked()
        self.st.show_dups = self.a_dup.isChecked()
        self.st.save()
        self.refresh()

    # ---------- filtrowanie
    def visible(self):
        words = self.search.text().lower().split()
        dev = self.dev.currentText()
        dm = self.st.devices
        fav = self.fav_only.isChecked()
        kind = self.kind.currentIndex()
        out = []
        for p in self.photos:
            if p.repeat and self.st.hide_repeats:
                continue
            if p.group == "dup" and not self.st.show_dups:
                continue
            if kind == 1 and p.kind != "img":
                continue
            if kind == 2 and p.kind != "video":
                continue
            if kind == 3 and p.kind != "raw":
                continue
            if kind != 3 and p.kind == "raw" and p.paired and not self.st.show_all_raw:
                continue
            if dev and dev != "Wszystkie" and p.device(dm) != dev:
                continue
            if fav and p.path not in self.st.favorites:
                continue
            if words and not all(w in p.hay for w in words):
                continue
            out.append(p)
        return out

    def refresh(self):
        it = self.tree.currentItem()
        keep = it.data(0, ROLE_KEY) if it is not None else None
        self.vis = self.visible()
        self.tree.blockSignals(True)
        self.tree.clear()
        root_all = QTreeWidgetItem([f"Wszystkie  ({len(self.vis)})"])
        root_all.setData(0, ROLE_KEY, ("all", None))
        self.tree.addTopLevelItem(root_all)
        nf = sum(1 for p in self.vis if p.path in self.st.favorites)
        favit = QTreeWidgetItem([f"★ Ulubione  ({nf})"])
        favit.setData(0, ROLE_KEY, ("fav", None))
        self.tree.addTopLevelItem(favit)
        years, other = {}, {}
        for p in self.vis:
            if p.group == "main" and p.year:
                years.setdefault(p.year, {}).setdefault(p.event_dir, []).append(p)
            else:
                other.setdefault(p.event_dir, []).append(p)
        sel = favit if keep == ("fav", None) else None
        expand = bool(self.search.text().strip())
        bold = QFont()
        bold.setBold(True)
        for y in sorted(years, reverse=True):
            evs = years[y]
            yi = QTreeWidgetItem([f"{y}  ({sum(len(v) for v in evs.values())})"])
            yi.setData(0, ROLE_KEY, ("year", y))
            yi.setFont(0, bold)
            self.tree.addTopLevelItem(yi)
            for ed in sorted(evs, key=lambda e: (evs[e][0].event_date or "", e)):
                ps = evs[ed]
                p0 = ps[0]
                place = p0.place if p0.real_event else ", ".join(
                    sorted({q.place for q in ps if q.place})[:2])
                label = (p0.event_date[5:] if p0.event_date else p0.event) + (f"  {place}" if place else "")
                ei = QTreeWidgetItem([f"{label}  ({len(ps)})"])
                ei.setData(0, ROLE_KEY, ("event", ed))
                ei.setToolTip(0, ed if not ed.startswith("@") else "Zdjęcia z różnych folderów z tego dnia")
                if place:
                    ei.setFont(0, bold)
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
        self.tree.blockSignals(False)
        self.tree.setCurrentItem(sel or root_all)
        self.fill_grid()

    def fill_grid(self):
        it = self.tree.currentItem()
        kind, val = it.data(0, ROLE_KEY) if it else ("all", None)
        if kind == "all":
            items, title = self.vis, "Wszystkie"
        elif kind == "fav":
            items, title = [p for p in self.vis if p.path in self.st.favorites], "★ Ulubione"
        elif kind == "year":
            items, title = [p for p in self.vis if p.group == "main" and p.year == val], f"Rok {val}"
        else:
            items = [p for p in self.vis if p.event_dir == val]
            title = items[0].event if items else val
            if items and items[0].real_event:
                title = os.path.basename(val)
        if self.search.text().strip():
            title += f"   –   wyniki dla: „{self.search.text().strip()}”"
        self.title.setText(f"{title}   ({len(items)})")
        self.model.set_items(items)
        self.grid.scrollToTop()
        self.update_info_panel()

    # ---------- działania
    def open_viewer(self, row, slideshow=False):
        if 0 <= row < len(self.model.items):
            v = Viewer(self, list(self.model.items), row)
            if slideshow:
                v.b_show.setChecked(True)
            v.exec()
            r = min(v.row, len(self.model.items) - 1)
            self.grid.setCurrentIndex(self.model.index(r))
            self.grid.scrollTo(self.model.index(r))
            self.model.layoutChanged.emit()

    def toggle_fav(self, photos):
        add = any(p.path not in self.st.favorites for p in photos)
        for p in photos:
            (self.st.favorites.add if add else self.st.favorites.discard)(p.path)
        self.st.save()
        self.model.layoutChanged.emit()
        it = self.tree.topLevelItem(1)
        if it:
            it.setText(0, f"★ Ulubione  ({sum(1 for p in self.vis if p.path in self.st.favorites)})")

    def grid_menu(self, pos):
        rows = sorted({i.row() for i in self.grid.selectedIndexes()})
        if not rows:
            return
        ps = [self.model.items[r] for r in rows]
        m = QMenu(self)
        m.addAction("Otwórz podgląd", lambda: self.open_viewer(rows[0]))
        fav = all(p.path in self.st.favorites for p in ps)
        m.addAction("Usuń z ulubionych" if fav else "★ Dodaj do ulubionych", lambda: self.toggle_fav(ps))
        m.addAction(f"⇪ Eksportuj ({len(ps)}) – Facebook, Instagram, wydruk…", lambda: self.export(ps))
        m.addAction(f"Kopiuj zaznaczone ({len(ps)}) do folderu…", lambda: self.copy_to(ps))
        m.addAction("Pokaż w folderze", lambda: show_in_folder(ps[0].path))
        m.addAction("Otwórz w innym programie", lambda: open_file(ps[0].path))
        m.exec(self.grid.viewport().mapToGlobal(pos))

    def export(self, ps):
        ps = [p for p in ps if p.kind in ("img", "raw")] or ps
        if not any(p.kind in ("img", "raw") for p in ps):
            QMessageBox.information(self, APP_NAME, "Eksport działa dla zdjęć i plików RAW (nie dla filmów).")
            return
        ExportDialog(self, ps).exec()

    def export_selected(self):
        rows = sorted({i.row() for i in self.grid.selectedIndexes()})
        if not rows:
            QMessageBox.information(self, APP_NAME, "Najpierw zaznacz zdjęcia (Ctrl+klik – kilka, Ctrl+A – wszystkie).")
            return
        self.export([self.model.items[r] for r in rows])

    def copy_to(self, ps):
        d = QFileDialog.getExistingDirectory(self, "Dokąd skopiować zaznaczone zdjęcia?", str(Path.home()))
        if not d:
            return
        dlg = QProgressDialog("Kopiowanie…", "Przerwij", 0, len(ps), self)
        dlg.setWindowModality(Qt.WindowModal)
        done = 0
        for i, p in enumerate(ps):
            if dlg.wasCanceled():
                break
            dst = os.path.join(d, p.name)
            b, e = os.path.splitext(p.name)
            n = 2
            while os.path.exists(dst):
                dst = os.path.join(d, f"{b}_{n}{e}")
                n += 1
            try:
                shutil.copy2(p.path, dst)
                done += 1
            except Exception:
                pass
            dlg.setValue(i + 1)
            QApplication.processEvents()
        dlg.close()
        self.statusBar().showMessage(f"Skopiowano {done} plików do: {d}", 8000)

    def tree_menu(self, pos):
        it = self.tree.itemAt(pos)
        if not it:
            return
        kind, val = it.data(0, ROLE_KEY)
        if kind != "event":
            return
        ps = [p for p in self.photos if p.event_dir == val]
        if not ps:
            return
        m = QMenu(self)
        if ps[0].real_event:
            m.addAction("Dopisz / zmień miejsce…", lambda: self.rename_event(val, ps[0]))
            m.addAction("Pokaż w folderze", lambda: open_file(val))
        else:
            m.addAction("Pokaż folder pierwszego zdjęcia", lambda: show_in_folder(ps[0].path))
        m.exec(self.tree.viewport().mapToGlobal(pos))

    def rename_event(self, event_dir, p0):
        place, ok = QInputDialog.getText(self, "Miejsce",
                                         f"Gdzie zrobiono zdjęcia z dnia {p0.event_date}?\n"
                                         "(nazwa folderu zmieni się na dysku)", text=p0.place)
        if not ok:
            return
        place = re.sub(r'[\\/:*?"<>|]', "", place).strip()
        new_dir = os.path.join(os.path.dirname(event_dir), f"{p0.event_date} {place}".strip())
        if new_dir == event_dir:
            return
        if os.path.exists(new_dir):
            QMessageBox.warning(self, APP_NAME, f"Folder „{os.path.basename(new_dir)}” już istnieje.")
            return
        try:
            os.rename(event_dir, new_dir)
        except Exception as e:
            QMessageBox.warning(self, APP_NAME, f"Nie udało się zmienić nazwy:\n{e}\n\n"
                                                "Zamknij programy, które mają otwarte zdjęcia z tego dnia.")
            return
        pre_old, pre_new = event_dir + os.sep, new_dir + os.sep
        self.st.favorites = {pre_new + f[len(pre_old):] if f.startswith(pre_old) else f
                             for f in self.st.favorites}
        for p in self.photos:
            if p.event_dir == event_dir:
                q = describe(p.root, pre_new + p.path[len(pre_old):])
                p.path, p.event, p.event_dir, p.place = q.path, q.event, q.event_dir, q.place
        self.st.save()
        self.rebuild_hay()
        self.refresh()
        self.start()

    def edit_devices(self):
        counts = {}
        for p in self.photos:
            if p.model:
                counts[p.model] = counts.get(p.model, 0) + 1
        dlg = DevicesDialog(self, counts)
        if dlg.exec():
            self.st.devices.update(dlg.result_map())
            self.st.save()
            self.rebuild_hay()
            self.fill_devices()
            self.refresh()

    def edit_slide(self):
        v, ok = QInputDialog.getInt(self, "Pokaz slajdów", "Ile sekund ma być widoczne każde zdjęcie?",
                                    self.st.slide_sec, 1, 60)
        if ok:
            self.st.slide_sec = v
            self.st.save()

    def help(self):
        QMessageBox.information(self, "Pomoc", (
            "• „📁 Foldery…” – dodajesz miejsca, z których program czyta zdjęcia (dyski, pendrive, telefon).\n"
            "• Pole na górze: wpisz miejsce (Śnieżka), rok (2019), miesiąc (2019-05), urządzenie (pixel),\n"
            "  nazwę folderu albo pliku. Można łączyć słowa: „2024 fuji”.\n"
            "• Po lewej: lata i dni. Dni z nazwą miejsca są pogrubione.\n"
            "• Prawy klik na dniu → „Dopisz miejsce” (dla folderów posortowanych zmienia nazwę na dysku).\n"
            "• Dwuklik na zdjęciu → pełny ekran:\n"
            "   ← →  poprzednie / następne,  klik lub Z – powiększenie 100% (przeciągaj myszą),\n"
            "   S – pokaz slajdów,  F – ulubione,  Spacja – start/pauza filmu,  Esc – wyjście.\n"
            "• „⇪ Eksport / kadrowanie” – gotowe profile: Facebook (post, zdjęcie w tle, profilowe, wydarzenie,\n"
            "  grupa, relacja), Instagram, WhatsApp, wydruk, tapeta, własne kadrowanie, konwersja formatu.\n"
            "  W każdym profilu zmienisz rozmiar, format, jakość i wyostrzanie. Możesz dodać własne profile.\n"
            "• „ℹ Informacje” (w podglądzie klawisz I) – aparat, obiektyw, ISO, przysłona, czas, film: długość itd.\n"
            "• Prawy klik na zaznaczonych zdjęciach → „Kopiuj do folderu”.\n"
            "• RAW-y z parą JPG są schowane za JPG (oznaczone „RAW”) – w podglądzie przycisk „Pokaż RAW”.\n"
            "• Po dodaniu nowych zdjęć naciśnij F5.\n\n"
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
