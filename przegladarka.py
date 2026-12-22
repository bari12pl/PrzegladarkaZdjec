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
                            QRunnable, QThreadPool, QThread, QTimer, QPoint, QEvent)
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
VERSION = "4.15"
CFG_DIR = Path(os.environ.get("APPDATA", str(Path.home()))) / "PrzegladarkaZdjec"
THUMB_DIR = Path(os.environ.get("LOCALAPPDATA", str(CFG_DIR))) / "PrzegladarkaZdjec" / "miniatury"
CFG_FILE = CFG_DIR / "ustawienia.json"
INDEX_FILE = CFG_DIR / "indeks.json"
DATA_FILE = CFG_DIR / "dane.json"          # oceny, ulubione, edycje, miejsca – osobno od ustawień
BACKUP_DIR = CFG_DIR / "kopie"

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
        dd = load_json(DATA_FILE, None)
        if dd is None:  # przejście ze starszej wersji: dane były w ustawieniach
            dd = {"oceny": d.get("oceny", {}), "edycje": d.get("edycje", {}),
                  "ulubione": sorted(self.favorites), "kosz": d.get("kosz", {})}
        self.ratings = dd.get("oceny", {})
        self.edits = dd.get("edycje", {})
        self.favorites = set(dd.get("ulubione", sorted(self.favorites)))
        self.trash = dd.get("kosz", {})
        self.places = dd.get("miejsca", {})      # miejsca dopisane do dni bez folderu
        self.fp = dd.get("odciski", {})          # ścieżka -> [nazwa, rozmiar, data] – odnajdywanie przeniesionych
        self.window = d.get("okno", {})
        self._data_dump = None
        self.styles = d.get("style", {})
        self.light = d.get("jasny_wyglad", False)
        self.auto_update = d.get("sprawdzaj_aktualizacje", True)
        self.last_update_check = d.get("ostatnie_sprawdzenie", "")
        old_pos = [(1, 1), (0, 1), (0.5, 1), (1, 0)][min(d.get("znak_wodny_miejsce", 0), 3)]
        self.wm = {"on": d.get("znak_wodny", False), "text": d.get("znak_wodny_tekst", ""), "logo": "",
                   "font": 0, "color": "#ffffff", "opacity": 80, "size": [3, 4, 6][min(d.get("znak_wodny_wielkosc", 1), 2)],
                   "x": old_pos[0], "y": old_pos[1], **d.get("znak_wodny_ust", {})}

    def save(self):
        self.save_data()
        save_json(CFG_FILE, {"foldery": self.roots, "urzadzenia": self.devices,
                             "pokaz_wszystkie_raw": self.show_all_raw,
                             "pokaz_duplikaty": self.show_dups, "ukryj_powtorzenia": self.hide_repeats,
                             "rozmiar_miniatur": self.thumb, "pokaz_slajdow_sek": self.slide_sec,
                             "eksport_folder": self.export_dir, "eksport_profil": self.export_profile,
                             "profile_wlasne": self.custom_profiles,
                             "profile_zmiany": self.profile_overrides, "panel_informacji": self.show_info,
                             "style": self.styles, "okno": self.window,
                             "jasny_wyglad": self.light, "sprawdzaj_aktualizacje": self.auto_update,
                             "ostatnie_sprawdzenie": self.last_update_check,
                             "znak_wodny_ust": self.wm})

    def save_data(self):
        """Dane zapisywane tylko gdy się zmieniły; raz dziennie kopia zapasowa (14 ostatnich)."""
        data = {"oceny": self.ratings, "edycje": self.edits, "ulubione": sorted(self.favorites),
                "kosz": self.trash, "miejsca": self.places, "odciski": self.fp}
        dump = json.dumps(data, ensure_ascii=False, sort_keys=True)
        if dump == self._data_dump:
            return
        try:
            if DATA_FILE.exists():
                BACKUP_DIR.mkdir(parents=True, exist_ok=True)
                today = BACKUP_DIR / f"dane_{datetime.date.today().isoformat()}.json"
                if not today.exists():
                    shutil.copy2(DATA_FILE, today)
                    for old in sorted(BACKUP_DIR.glob("dane_*.json"))[:-14]:
                        old.unlink()
        except Exception:
            pass
        DATA_FILE.parent.mkdir(parents=True, exist_ok=True)
        tmp = DATA_FILE.with_suffix(".tmp")
        with open(tmp, "w", encoding="utf-8") as f:
            f.write(dump)
        os.replace(tmp, DATA_FILE)
        self._data_dump = dump

    def remember(self, p):
        """Odcisk pliku, żeby odnaleźć go po przeniesieniu w Eksploratorze."""
        self.fp[p.path] = [p.name.lower(), p.size, (p.taken or "")[:19]]


# ---------------------------------------------------------------- dane o zdjęciu
class Photo:
    __slots__ = ("path", "root", "name", "ext", "kind", "event", "event_dir", "event_date", "real_event",
                 "place", "year", "folder_device", "model", "taken", "group", "has_raw", "paired",
                 "hay", "size", "repeat", "folder", "film")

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
        if d == "_Do usunięcia":
            p.group = "trash"
            p.event, p.event_dir = "🗑 Do usunięcia", os.path.join(root, *dirs[:i + 1])
            break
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
    p.film = None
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


def video_date(path):
    """Data nagrania z metadanych MP4/MOV (atom mvhd, czas UTC -> czas lokalny)."""
    import struct
    try:
        size_all = os.path.getsize(path)
        with open(path, "rb") as f:
            def boxes(start, end):
                pos = start
                while pos + 8 <= end:
                    f.seek(pos)
                    hdr = f.read(8)
                    if len(hdr) < 8:
                        return
                    size, typ = struct.unpack(">I4s", hdr)
                    hl = 8
                    if size == 1:
                        size = struct.unpack(">Q", f.read(8))[0]
                        hl = 16
                    elif size == 0:
                        size = end - pos
                    if size < hl:
                        return
                    yield typ, pos, size, hl
                    pos += size
            for typ, pos, size, hl in boxes(0, size_all):
                if typ == b"moov":
                    for t2, p2, s2, h2 in boxes(pos + hl, pos + size):
                        if t2 == b"mvhd":
                            f.seek(p2 + h2)
                            ver = f.read(1)[0]
                            f.read(3)
                            ct = struct.unpack(">Q" if ver == 1 else ">I", f.read(8 if ver == 1 else 4))[0]
                            if ct < 3000000000:  # przed ~1999 – brak sensownej daty
                                return None
                            dt = datetime.datetime(1904, 1, 1, tzinfo=datetime.timezone.utc) + \
                                datetime.timedelta(seconds=ct)
                            loc = dt.astimezone()
                            if loc.year > datetime.date.today().year + 1:
                                return None
                            return loc.strftime("%Y-%m-%d %H:%M:%S")
    except Exception:
        return None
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


def film_from_pil(im):
    """Nazwa symulacji filmu Fuji z MakerNote (albo None)."""
    try:
        ex = im.getexif()
        if "fuji" not in str(ex.get(0x010F) or "").lower():
            return None
        m = fuji_makernote(ex.get_ifd(0x8769).get(0x927C))
        sat = m.get(0x1003)
        if isinstance(sat, int) and sat in FUJI_MONO:
            return FUJI_MONO[sat]
        if 0x1401 in m:
            return FUJI_FILM.get(m[0x1401])
    except Exception:
        return None
    return None


def read_meta(p):
    model = taken = film = None
    try:
        if p.kind == "img":
            with Image.open(p.path) as im:
                model, taken = exif_from_pil(im)
                film = film_from_pil(im)
        elif p.kind == "raw":
            b = raw_thumb_bytes(p.path)
            if b:
                try:
                    with Image.open(io.BytesIO(b)) as im:
                        model, taken = exif_from_pil(im)
                        film = film_from_pil(im)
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
    return model, taken, film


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
            fujiish = bool(c and c[1] and ("X-" in str(c[1]) or "FINEPIX" in str(c[1]).upper()
                                            or str(c[1]).startswith("GFX")))
            if c and c[0] == sig and (len(c) >= 4 or not fujiish) and not (p.kind == "video" and len(c) < 5):
                p.model, p.taken = c[1], c[2]
                p.film = c[3] if len(c) >= 4 else None
            else:
                if p.kind in ("img", "raw"):
                    p.model, p.taken, p.film = read_meta(p)
                if not p.taken:
                    p.taken = name_date(p.name) or (video_date(path) if p.kind == "video" else None) or \
                        datetime.datetime.fromtimestamp(sig[1]).strftime("%Y-%m-%d %H:%M:%S")
            newcache[path] = [sig, p.model, p.taken, p.film, 2]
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


def thumb_file(path, eh=""):
    try:
        st = os.stat(path)
        key = f"{path}|{st.st_size}|{int(st.st_mtime)}|{eh}"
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


def make_thumb(p, params=None):
    eh = edit_hash(params) if params else ""
    tf = thumb_file(p.path, eh)
    img = QImage(str(tf)) if tf.exists() else QImage()
    if img.isNull():
        im = edited_image(p, params, THUMB * 2) if eh else open_any(p.path, p.kind, THUMB * 2)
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
    def __init__(self, p, signals, params=None):
        super().__init__()
        self.p, self.signals, self.params = p, signals, params

    def run(self):
        try:
            img = make_thumb(self.p, self.params)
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
            star = "♥ " if p.path in self.win.st.favorites else ""
            r = stars_text(self.win.st.ratings.get(p.path, 0))
            ed = "✎ " if p.path in self.win.st.edits else ""
            t = p.taken[11:16] if p.taken and len(p.taken) >= 16 else ""
            return f"{r}{star}{ed}{t}  {p.name}" if t else f"{r}{star}{ed}{p.name}"
        if role == Qt.DecorationRole:
            ic = self.cache.get(p.path)
            if ic is not None:
                return ic
            if p.path not in self.pending:
                self.pending.add(p.path)
                self.pool.start(ThumbJob(p, self.sig, self.win.st.edits.get(p.path)))
            return self.ph
        if role == Qt.ToolTipRole:
            return tooltip(p, self.win.st.devices)
        return None

    def on_ready(self, path, img):
        self.pending.discard(path)
        # każda miniatura na tym samym tle 4:3, żeby podpisy były zawsze w tym samym miejscu
        canvas = QPixmap(THUMB, int(THUMB * 0.75))
        canvas.fill(Qt.transparent)
        src = QPixmap.fromImage(img).scaled(canvas.size(), Qt.KeepAspectRatio, Qt.SmoothTransformation)
        pt = QPainter(canvas)
        pt.drawPixmap((canvas.width() - src.width()) // 2, (canvas.height() - src.height()) // 2, src)
        pt.end()
        self.cache[path] = QIcon(canvas)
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
    loaded = Signal(object, QImage, str, object)
    fullres = Signal(object, QImage)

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
        self.b_fav = QPushButton("♡ Ulubione")
        self.b_show = QPushButton("Pokaz slajdów")
        self.b_show.setCheckable(True)
        self.b_zoom = QPushButton("Powiększ 100%")
        self.b_zoom.setCheckable(True)
        self.b_raw = QPushButton("Pokaż RAW")
        self.b_info = QPushButton("ℹ")
        self.b_info.setCheckable(True)
        self.b_info.setToolTip("Informacje o zdjęciu (klawisz I)")
        self.b_edit = QPushButton("✎ Edytuj")
        self.b_exp = QPushButton("⇪ Eksport / kadr")
        b_dir = QPushButton("Folder")
        b_open = QPushButton("Otwórz w programie")
        b_close = QPushButton("✕")
        for b in (self.b_prev, self.b_next, self.b_fav, self.b_show, self.b_zoom, self.b_raw):
            bar.addWidget(b)
        bar.addStretch(1)
        for b in (self.b_info, self.b_edit, self.b_exp, b_dir, b_open, b_close):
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
        self.side = QWidget()
        sl_ = QVBoxLayout(self.side)
        sl_.setContentsMargins(0, 0, 0, 0)
        sl_.setSpacing(0)
        self.vhist = Histogram(110)
        self.vhist.setMaximumWidth(380)
        self.ipanel = InfoPanel()
        sl_.addWidget(self.vhist)
        sl_.addWidget(self.ipanel, 1)
        self.side.setMaximumWidth(380)
        mid.addWidget(self.side)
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
        self.b_zoom.toggled.connect(self.zoom_changed)
        self.pre, self.pre_order, self.loading = {}, [], set()
        self.full_key, self.full_pm = None, None
        self.b_raw.clicked.connect(self.show_raw_pair)
        self.area.clicked.connect(lambda: self.b_zoom.toggle())
        self.b_exp.clicked.connect(lambda: self.win.export([self.cur()]))
        self.b_edit.clicked.connect(self.edit)
        self.b_info.setChecked(self.win.st.show_info)
        self.side.setVisible(self.win.st.show_info)
        self.b_info.toggled.connect(self.toggle_info)
        b_dir.clicked.connect(lambda: show_in_folder(self.cur().path))
        b_open.clicked.connect(lambda: open_file(self.cur().path))
        b_close.clicked.connect(self.close)
        self.slide = QTimer(self)
        self.slide.timeout.connect(self.slide_next)
        self.full = None
        self.loaded.connect(self.on_loaded)
        self.fullres.connect(self.on_fullres)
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
        elif k == Qt.Key_E and self.cur().kind != "video":
            self.edit()
        elif Qt.Key_0 <= k <= Qt.Key_5:
            self.win.set_rating([self.cur()], k - Qt.Key_0)
            self.update_info()
        elif k == Qt.Key_X:
            self.win.set_rating([self.cur()], -1)
            self.update_info()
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

    def edit(self):
        if self.cur().kind == "video":
            return
        ed = [q for q in self.items if q.kind != "video"]
        i = ed.index(self.cur()) if self.cur() in ed else 0
        dlg = EditorDialog(self.win, ed, i)
        dlg.exec()
        if dlg.photos:
            cur = dlg.cur()
            if cur in self.items:
                self.row = self.items.index(cur)
        self.load()

    def toggle_info(self, on):
        self.win.st.show_info = on
        self.win.st.save()
        self.side.setVisible(on)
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
        self.b_fav.setText("♥ Ulubione" if fav else "♡ Ulubione")
        self.b_raw.setVisible(p.kind == "img" and p.has_raw)
        self.b_exp.setVisible(p.kind != "video")
        self.b_edit.setVisible(p.kind != "video")
        r = self.win.st.ratings.get(p.path, 0)
        if r:
            self.info.setText(("✖ odrzucone   •   " if r == -1 else "★" * r + "   •   ") + self.info.text())
        if self.side.isVisible():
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
            self.vhist.set_image(None)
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
        key = self.key_of(p)
        if key in self.pre:  # wczytane wcześniej w tle – od razu
            self.show_loaded(key)
            return
        cached = self.win.model.cache.get(p.path)
        self.full = cached.pixmap(THUMB, THUMB) if cached else None
        self.fit()
        self.start_job(p)

    def key_of(self, p):
        return (p.path, edit_hash(self.win.st.edits.get(p.path)))

    def view_side(self):
        scr = self.screen().size() if self.screen() else QSize(1920, 1080)
        return max(scr.width(), scr.height())

    def start_job(self, p):
        key = self.key_of(p)
        if key in self.loading:
            return
        self.loading.add(key)
        params = self.win.st.edits.get(p.path)
        side = self.view_side()

        def work():
            try:
                im = edited_image(p, params, side) if params else open_any(p.path, p.kind, side)
                q = pil_to_qimage(im)
                small = im.copy()
                small.thumbnail((500, 500))
                arr = pil_to_float(small)
            except Exception:
                q = placeholder("Nie można otworzyć", 600)
                arr = None
            det = photo_details(p)
            self.loaded.emit(key, q, det, arr)
        threading.Thread(target=work, daemon=True).start()

    def prefetch(self):
        """W tle wczytuje następne i poprzednie zdjęcie – przewijanie bez czekania."""
        for r in (self.row + 1, self.row + 2, self.row - 1):
            if 0 <= r < len(self.items) and self.items[r].kind in ("img", "raw"):
                p = self.items[r]
                if self.key_of(p) not in self.pre:
                    self.start_job(p)

    def show_loaded(self, key):
        q, det, arr = self.pre[key]
        self.full = QPixmap.fromImage(q)
        self.info2.setText(det)
        self.vhist.set_image(arr)
        self.fit()
        if self.b_zoom.isChecked():
            self.load_fullres()
        QTimer.singleShot(50, self.prefetch)

    def zoom_changed(self, on):
        if on and self.cur().kind in ("img", "raw"):
            self.load_fullres()
        self.fit()

    def load_fullres(self):
        """Prawdziwe 100%: pełna rozdzielczość zdjęcia (RAW wywoływany w całości)."""
        p = self.cur()
        key = self.key_of(p)
        if self.full_key == key and self.full_pm is not None:
            self.full = self.full_pm
            self.fit()
            return
        self.info2.setText("Wczytuję pełną rozdzielczość…")
        params = self.win.st.edits.get(p.path)

        def work():
            try:
                if params:
                    a = raw_base(p.path, half=False, params=params) if (p.kind == "raw" and rawpy is not None) \
                        else pil_to_float(open_full(p))
                    im = float_to_pil(apply_edits(a, params))
                else:
                    im = open_full(p)
                q = pil_to_qimage(im)
            except Exception:
                return
            self.fullres.emit(key, q)
        threading.Thread(target=work, daemon=True).start()

    def on_fullres(self, key, img):
        if key != self.key_of(self.cur()):
            return
        self.full_key, self.full_pm = key, QPixmap.fromImage(img)
        if self.b_zoom.isChecked():
            self.full = self.full_pm
            self.fit()
        self.info2.setText(f"{img.width()} × {img.height()} px  •  " + photo_details(self.cur()))

    def _video_end(self, status):
        if status == QMediaPlayer.EndOfMedia and self.cur().kind == "video":
            if self.b_show.isChecked():
                self.slide_next()
                self.slide.start(int(self.win.st.slide_sec * 1000))

    def on_loaded(self, key, img, det, arr=None):
        self.loading.discard(key)
        self.pre[key] = (img, det, arr)
        self.pre_order.append(key)
        while len(self.pre_order) > 7:  # pamiętamy kilka ostatnich
            old = self.pre_order.pop(0)
            if old != self.key_of(self.cur()):
                self.pre.pop(old, None)
        if self.cur().kind in ("img", "raw") and key == self.key_of(self.cur()):
            self.show_loaded(key)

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
            fuji_extra = fuji_rows(ex) if "fuji" in make.lower() else []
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
        if ex is not None and fuji_extra:
            rows.append(("", ""))
            rows.append(("<b>Ustawienia Fuji</b>", ""))
            rows.extend(fuji_extra)
            rows.append(("", ""))
    if p.place:
        rows.append(("Miejsce", p.place))
    rows.append(("Wielkość pliku", human_size(size)))
    rows.append(("Folder", os.path.dirname(p.path)))
    return rows


def details_html(rows):
    out = ["<table cellspacing='0' cellpadding='3'>"]
    for k, v in rows:
        if k.startswith("<b>"):
            out.append(f"<tr><td colspan='2' style='color:#e6e9ed;padding-top:4px'>{k}</td></tr>")
            continue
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
    {"name": "Do dalszej obróbki (TIFF 16 bit)", "key": "obrobka", "w": 0, "h": 0, "mode": "full", "fmt": "tif",
     "bits": 16, "space": "prophoto", "q": 95,
     "desc": "Pełna rozdzielczość, TIFF 16 bit w ProPhoto RGB – najwięcej odcieni i kolorów do obróbki w innym "
             "programie (Photoshop, Lightroom, Affinity). Nie do internetu."},
    {"name": "Do druku – profesjonalnie", "key": "druk_pro", "w": 0, "h": 0, "mode": "full", "fmt": "tif",
     "bits": 16, "space": "adobe", "q": 95, "dpi": 300,
     "desc": "Pełna rozdzielczość, TIFF 16 bit, Adobe RGB, 300 dpi – dla drukarni i dobrych drukarek. "
             "Zwykły fotolab (np. w markecie) zwykle chce JPG w sRGB – wtedy użyj profilu „Wydruk”."},
    {"name": "Archiwum HDR (TIFF 32 bit)", "key": "archiwum_32", "w": 0, "h": 0, "mode": "full", "fmt": "tif",
     "bits": 32, "space": "prophoto", "q": 95,
     "desc": "TIFF 32 bit (liczby zmiennoprzecinkowe, światło liniowe), jak w Photoshopie – do HDR, panoram i "
             "składania zdjęć. Bardzo duże pliki."},
    {"name": "Zmniejszenie", "key": "zmniejszone", "w": 3000, "h": 3000, "mode": "fit", "q": 90,
     "desc": "Zmniejsza zdjęcia do podanego dłuższego boku, bez przycinania."},
]
RATIOS = [("Wg rozmiaru", "size"), ("Dowolne", "free"), ("Jak oryginał", "orig"), ("1:1", "1:1"), ("3:2", "3:2"),
          ("4:3", "4:3"), ("16:9", "16:9"), ("4:5", "4:5"), ("5:4", "5:4"), ("9:16", "9:16"), ("2:1", "2:1")]
FORMATS = [("JPG", "jpg"), ("PNG (bez strat)", "png"), ("WEBP", "webp"), ("TIFF (bez strat)", "tif")]
EDIT_KEYS = ("w", "h", "mode", "ratio", "fmt", "q", "sharpen", "bits", "space")


def open_full(p):
    """Pełna rozdzielczość do eksportu (RAW wywoływany w całości), kolory w sRGB."""
    if p.kind == "raw":
        if rawpy is None:
            raise IOError("brak obsługi RAW")
        return float_to_pil(raw_base(p.path, half=False))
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
        self.wm = None          # ustawienia znaku wodnego do podglądu (albo None)
        self._wm_rect = None
        self._wm_drag = None
        self._logo = (None, None)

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
            self.draw_wm(pt, (ix, iy, iw, ih))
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
        self.draw_wm(pt, (x, y, w, h))

    def target(self):
        if not self.img_rect():
            return None
        return self.box() if self.active else self.img_rect()

    def draw_wm(self, pt, rect):
        self._wm_rect = None
        wm = self.wm
        if not wm or not wm.get("on"):
            return
        text = (wm.get("text") or "").strip()
        rx, ry, rw, rh = rect
        fs = max(6, wm["size"] / 100.0 * min(rw, rh))
        name, _f, bold = WM_FONTS[wm.get("font", 0) % len(WM_FONTS)]
        f = QFont(name.split(" – ")[0])
        f.setPixelSize(max(4, int(fs)))
        f.setBold(bold)
        pt.setFont(f)
        fm = pt.fontMetrics()
        tw, th = (fm.horizontalAdvance(text), fm.height()) if text else (0, 0)
        logo = None
        if wm.get("logo") and os.path.exists(wm["logo"]):
            if self._logo[0] != wm["logo"]:
                self._logo = (wm["logo"], QPixmap(wm["logo"]))
            logo = self._logo[1]
        lw = lh = 0
        if logo is not None and not logo.isNull():
            lh = fs * (1.5 if text else 2.6)
            lw = logo.width() * lh / logo.height()
        if not text and not lw:
            return
        x, y, bw, bh, gap = wm_layout(rw, rh, wm, (tw, th), (lw, lh))
        x, y = rx + x, ry + y
        pt.save()
        pt.setOpacity(wm.get("opacity", 80) / 100.0)
        if lw:
            pt.drawPixmap(int(x), int(y + (bh - lh) / 2), int(lw), int(lh), logo)
        if text:
            col = QColor(wm.get("color", "#ffffff"))
            light = col.lightness() > 128
            sh = max(1, fs / 18)
            ty = y + (bh - th) / 2 + fm.ascent()
            pt.setPen(QColor(0, 0, 0, 110) if light else QColor(255, 255, 255, 110))
            pt.drawText(int(x + lw + gap + sh), int(ty + sh), text)
            pt.setPen(col)
            pt.drawText(int(x + lw + gap), int(ty), text)
        pt.restore()
        self._wm_rect = (x, y, bw, bh)
        if self.underMouse():
            pen = pt.pen()
            pen.setColor(QColor(255, 213, 74, 160))
            pen.setStyle(Qt.DotLine)
            pt.setPen(pen)
            pt.setBrush(Qt.NoBrush)
            pt.drawRect(int(x) - 3, int(y) - 3, int(bw) + 6, int(bh) + 6)

    def on_wm(self, pos):
        r = self._wm_rect
        return bool(r and r[0] - 4 <= pos.x() <= r[0] + r[2] + 4 and r[1] - 4 <= pos.y() <= r[1] + r[3] + 4)

    real_size = None

    def corner_at(self, pos):
        if not self.active or not self.pm:
            return None
        x, y, w, h = self.box()
        for i, (cx_, cy_) in enumerate(((x, y), (x + w, y), (x, y + h), (x + w, y + h))):
            if abs(pos.x() - cx_) < 12 and abs(pos.y() - cy_) < 12:
                return i
        return None

    wm_moved = Signal()

    def mousePressEvent(self, e):
        if self.on_wm(e.position()):  # przesuwanie znaku wodnego
            self._wm_drag = e.position()
            return
        if not self.active:
            return
        self._corner = self.corner_at(e.position())
        self._drag = e.position()

    def mouseMoveEvent(self, e):
        pos = e.position()
        if self._wm_drag is not None:
            t = self.target()
            if t:
                self.wm["x"] = min(max((pos.x() - t[0]) / t[2], 0), 1)
                self.wm["y"] = min(max((pos.y() - t[1]) / t[3], 0), 1)
                self.update()
            return
        if self._drag is None:
            if self.on_wm(pos):
                self.setCursor(Qt.SizeAllCursor)
                return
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
        if self._wm_drag is not None:
            self._wm_drag = None
            self.wm_moved.emit()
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


def load_font(size):
    from PIL import ImageFont
    windir = os.environ.get("WINDIR", r"C:\Windows")
    for name in ("segoeuisb.ttf", "segoeui.ttf", "arial.ttf", "DejaVuSans.ttf"):
        for cand in (name, os.path.join(windir, "Fonts", name)):
            try:
                return ImageFont.truetype(cand, size)
            except Exception:
                pass
    try:
        return ImageFont.load_default(size=size)
    except Exception:
        return ImageFont.load_default()


WM_FONTS = [("Segoe UI", "segoeui.ttf", False), ("Segoe UI – pogrubiona", "segoeuib.ttf", True),
            ("Arial", "arial.ttf", False), ("Arial – pogrubiona", "arialbd.ttf", True),
            ("Calibri", "calibri.ttf", False), ("Georgia", "georgia.ttf", False),
            ("Times New Roman", "times.ttf", False), ("Verdana", "verdana.ttf", False),
            ("Impact", "impact.ttf", False), ("Consolas", "consola.ttf", False)]
WM_PRESETS = [("prawy dół", 1, 1), ("lewy dół", 0, 1), ("środek dół", 0.5, 1), ("prawy góra", 1, 0),
              ("lewy góra", 0, 0), ("środek", 0.5, 0.5)]


def wm_font(idx, size):
    from PIL import ImageFont
    windir = os.environ.get("WINDIR", r"C:\Windows")
    name = WM_FONTS[idx % len(WM_FONTS)][1]
    for cand in (os.path.join(windir, "Fonts", name), name, "DejaVuSans.ttf"):
        try:
            return ImageFont.truetype(cand, size)
        except Exception:
            pass
    return load_font(size)


def wm_layout(W, H, wm, text_wh, logo_wh):
    """Wspólne obliczenie położenia (dla podglądu i dla pliku). Zwraca x, y lewego górnego rogu."""
    fs = max(8, wm["size"] / 100.0 * min(W, H))
    gap = fs * 0.4 if (text_wh[0] and logo_wh[0]) else 0
    bw = logo_wh[0] + gap + text_wh[0]
    bh = max(logo_wh[1], text_wh[1])
    m = fs * 0.7
    x = wm["x"] * W - bw / 2
    y = wm["y"] * H - bh / 2
    x = min(max(x, m), max(m, W - bw - m))
    y = min(max(y, m), max(m, H - bh - m))
    return x, y, bw, bh, gap


def add_watermark(im, wm):
    from PIL import ImageDraw, ImageColor
    alpha = im.mode in ("RGBA", "LA")
    base = im.convert("RGBA")
    W, H = base.size
    fs = max(8, int(wm["size"] / 100.0 * min(W, H)))
    op = wm.get("opacity", 80) / 100.0
    text = (wm.get("text") or "").strip()
    font = wm_font(wm.get("font", 0), fs)
    d0 = ImageDraw.Draw(base)
    if text:
        x0, y0, x1, y1 = d0.textbbox((0, 0), text, font=font)
        tw, th = x1 - x0, y1 - y0
    else:
        x0 = y0 = tw = th = 0
    logo = None
    if wm.get("logo") and os.path.exists(wm["logo"]):
        try:
            logo = Image.open(wm["logo"]).convert("RGBA")
            lh = int(fs * (1.5 if text else 2.6))
            logo = logo.resize((max(1, int(logo.width * lh / logo.height)), lh), Image.LANCZOS)
        except Exception:
            logo = None
    lw, lh = (logo.size if logo else (0, 0))
    if not text and not logo:
        return im
    x, y, bw, bh, gap = wm_layout(W, H, wm, (tw, th), (lw, lh))
    layer = Image.new("RGBA", base.size, (0, 0, 0, 0))
    if logo:
        la = logo.split()[3].point(lambda v: int(v * op))
        logo.putalpha(la)
        layer.alpha_composite(logo, (int(x), int(y + (bh - lh) / 2)))
    if text:
        d = ImageDraw.Draw(layer)
        r, g, b = ImageColor.getrgb(wm.get("color", "#ffffff"))
        tx, ty = x + lw + gap - x0, y + (bh - th) / 2 - y0
        sh = max(1, fs // 18)
        light = (r * 299 + g * 587 + b * 114) / 1000 > 128
        shadow = (0, 0, 0) if light else (255, 255, 255)
        d.text((tx + sh, ty + sh), text, font=font, fill=shadow + (int(110 * op),))
        d.text((tx, ty), text, font=font, fill=(r, g, b, int(255 * op)))
    out = Image.alpha_composite(base, layer)
    return out if alpha else out.convert("RGB")


# ---------------------------------------------------------------- profesjonalny zapis: bity i przestrzenie kolorów
SPACES = [("sRGB (internet, telefony)", "srgb"), ("Adobe RGB (druk)", "adobe"), ("ProPhoto RGB (archiwum, obróbka)", "prophoto")]
BITS = [("8 bit", 8), ("16 bit", 16), ("32 bit (float)", 32)]
_SPACE_DEF = {  # chromatyczności (x, y) R, G, B, biel; krzywa
    "srgb": ((0.64, 0.33), (0.30, 0.60), (0.15, 0.06), (0.3127, 0.3290), "srgb"),
    "adobe": ((0.64, 0.33), (0.21, 0.71), (0.15, 0.06), (0.3127, 0.3290), 563 / 256),
    "prophoto": ((0.7347, 0.2653), (0.1596, 0.8404), (0.0366, 0.0001), (0.3457, 0.3585), 1.8),
}
import numpy as np  # noqa: E402
_D50 = np.array([0.9642, 1.0, 0.8249])


def _xyz(xy):
    x, y = xy
    return np.array([x / y, 1.0, (1 - x - y) / y])


def _rgb2xyz(space):
    r, g, b, w, _ = _SPACE_DEF[space]
    P = np.stack([_xyz(r), _xyz(g), _xyz(b)], axis=1)
    S = np.linalg.solve(P, _xyz(w))
    return P * S


def _bradford(src_w, dst_w):
    B = np.array([[0.8951, 0.2664, -0.1614], [-0.7502, 1.7135, 0.0367], [0.0389, -0.0685, 1.0296]])
    s, d = B @ src_w, B @ dst_w
    return np.linalg.inv(B) @ np.diag(d / s) @ B


def _to_d50(space):
    w = _xyz(_SPACE_DEF[space][3])
    return _bradford(w, _D50) @ _rgb2xyz(space)


def srgb_to_linear(a):
    """Krzywa sRGB -> światło liniowe; działa też poza 0..1 (kolory spoza sRGB i światła ponad bielą)."""
    ax = np.abs(a)
    y = np.where(ax <= 0.04045, ax / 12.92, ((ax + 0.055) / 1.055) ** 2.4)
    return (np.sign(a) * y).astype(np.float32)


def linear_to_space(lin, space):
    """Liniowe sRGB -> kodowanie docelowej przestrzeni (zakres 0..1)."""
    if space != "srgb":
        M = np.linalg.inv(_to_d50(space)) @ _to_d50("srgb")
        lin = np.clip(np.einsum("ij,hwj->hwi", M.astype(np.float32), lin), 0, None)
    trc = _SPACE_DEF[space][4]
    if trc == "srgb":
        return np.where(lin <= 0.0031308, lin * 12.92, 1.055 * np.power(lin, 1 / 2.4) - 0.055).astype(np.float32)
    return np.power(lin, 1 / trc).astype(np.float32)


def convert_space(a, space, linear_out=False):
    """a: obraz zakodowany w sRGB (float). Zwraca obraz w wybranej przestrzeni (lub liniowy dla 32 bit)."""
    lin = srgb_to_linear(a)
    if linear_out:
        if space != "srgb":
            M = np.linalg.inv(_to_d50(space)) @ _to_d50("srgb")
            lin = np.einsum("ij,hwj->hwi", M.astype(np.float32), lin)
        return np.clip(lin, 0, None).astype(np.float32)
    if space == "srgb":
        return np.clip(a, 0, 1).astype(np.float32)
    return linear_to_space(lin, space)


_ICC_CACHE = {}


def icc_profile(space, linear=False):
    """Profil ICC (v2, macierz + krzywa) do wbudowania w plik."""
    key = (space, linear)
    if key in _ICC_CACHE:
        return _ICC_CACHE[key]
    if space == "srgb" and not linear:
        from PIL import ImageCms
        data = ImageCms.ImageCmsProfile(ImageCms.createProfile("sRGB")).tobytes()
        _ICC_CACHE[key] = data
        return data
    import struct
    names = {"srgb": "sRGB", "adobe": "Adobe RGB (1998) compatible", "prophoto": "ProPhoto RGB"}
    desc = names[space] + (" (linear)" if linear else "") + " - Przegladarka zdjec"

    def s15(v):
        return struct.pack(">i", int(round(v * 65536)))

    def xyz_tag(v):
        return b"XYZ " + b"\0" * 4 + b"".join(s15(c) for c in v)

    def desc_tag(t):
        tb = t.encode("ascii", "replace") + b"\0"
        return (b"desc" + b"\0" * 4 + struct.pack(">I", len(tb)) + tb + b"\0" * 4 + b"\0" * 4 + b"\0" * 2 + b"\0"
                + b"\0" * 67)

    def text_tag(t):
        return b"text" + b"\0" * 4 + t.encode("ascii", "replace") + b"\0"

    def curv(g):
        if g == "srgb":  # tablica krzywej sRGB
            xs = np.linspace(0, 1, 1024)
            ys = np.where(xs <= 0.04045, xs / 12.92, ((xs + 0.055) / 1.055) ** 2.4)
            return b"curv" + b"\0" * 4 + struct.pack(">I", 1024) + b"".join(
                struct.pack(">H", int(round(y * 65535))) for y in ys)
        return b"curv" + b"\0" * 4 + struct.pack(">I", 1) + struct.pack(">H", int(round(g * 256)))

    M = _to_d50(space)
    trc = 1.0 if linear else _SPACE_DEF[space][4]
    c = curv(trc)
    tags = [(b"desc", desc_tag(desc)), (b"cprt", text_tag("No copyright, use freely")),
            (b"wtpt", xyz_tag(_D50)), (b"rXYZ", xyz_tag(M[:, 0])), (b"gXYZ", xyz_tag(M[:, 1])),
            (b"bXYZ", xyz_tag(M[:, 2])), (b"rTRC", c), (b"gTRC", c), (b"bTRC", c)]
    off = 128 + 4 + 12 * len(tags)
    table, blob, seen = b"", b"", {}
    for sig, data in tags:
        if data in seen:  # wspólne krzywe
            o, l = seen[data]
        else:
            while (off + len(blob)) % 4:
                blob += b"\0"
            o, l = off + len(blob), len(data)
            seen[data] = (o, l)
            blob += data
        table += sig + struct.pack(">II", o, l)
    body = struct.pack(">I", len(tags)) + table + blob
    while len(body) % 4:
        body += b"\0"
    size = 128 + len(body)
    hdr = (struct.pack(">I", size) + b"none" + struct.pack(">I", 0x02100000) + b"mntrRGB XYZ "
           + struct.pack(">6H", 2026, 1, 1, 0, 0, 0) + b"acsp" + b"MSFT" + b"\0" * 4 + b"none" + b"none"
           + b"\0" * 8 + b"\0" * 4 + s15(0.9642) + s15(1.0) + s15(0.8249) + b"none" + b"\0" * 44)
    data = hdr + body
    _ICC_CACHE[key] = data
    return data


def quantize(a, bits, dither=True):
    """float 0..1 -> uint8/uint16 z ditheringiem (bez „schodków” na niebie)."""
    mx = 255 if bits == 8 else 65535
    x = np.clip(a, 0, 1) * mx
    if dither and bits == 8:
        h, w = x.shape[:2]
        rng = np.random.default_rng(12345)
        noise = (rng.random((h, w, 1), dtype=np.float32) - rng.random((h, w, 1), dtype=np.float32))
        x = x + noise
    return np.clip(x + 0.5, 0, mx).astype(np.uint8 if bits == 8 else np.uint16)


def _png_with_icc(png_bytes, icc):
    """Wstawia profil ICC (chunk iCCP) do PNG zapisanego przez OpenCV."""
    import zlib, struct
    data = b"ICC\0\0" + zlib.compress(icc)
    chunk = struct.pack(">I", len(data)) + b"iCCP" + data + struct.pack(">I", zlib.crc32(b"iCCP" + data) & 0xFFFFFFFF)
    i = png_bytes.index(b"IHDR") - 4
    ihdr_end = i + 4 + 4 + 13 + 4
    return png_bytes[:ihdr_end] + chunk + png_bytes[ihdr_end:]


def save_pro(out, a, alpha, fmt, bits, space, q=92, dpi=None, exif=None):
    """Zapis obrazu float (zakodowanego w sRGB) w wybranym formacie, głębi i przestrzeni kolorów."""
    if fmt in ("jpg", "webp"):
        bits = 8
    if fmt == "png" and bits == 32:
        bits = 16
    linear = bits == 32
    img = convert_space(a, space, linear_out=linear)
    icc = icc_profile(space, linear)
    kw = {"icc_profile": icc}
    if dpi:
        kw["dpi"] = (dpi, dpi)
    if exif:
        kw["exif"] = exif
    if bits == 8:
        u = quantize(img, 8)
        if alpha is not None and fmt in ("png", "webp", "tif"):
            u = np.dstack([u, quantize(alpha[..., None], 8, dither=False)])
        im = Image.fromarray(u)
        if fmt == "jpg":
            im.convert("RGB").save(out, "JPEG", quality=q, optimize=True, progressive=True,
                                   subsampling=0 if q >= 90 else 2, **kw)
        elif fmt == "webp":
            im.save(out, "WEBP", quality=q, method=6, **kw)
        elif fmt == "png":
            im.save(out, "PNG", compress_level=6, **kw)
        else:
            im.save(out, "TIFF", compression="tiff_adobe_deflate", **kw)
        return
    if fmt == "png":  # 16 bit
        u = quantize(img, 16)[..., ::-1]
        if alpha is not None:
            u = np.dstack([u, quantize(alpha[..., None], 16)])
        ok, buf = cv2.imencode(".png", u, [cv2.IMWRITE_PNG_COMPRESSION, 6])
        if not ok:
            raise IOError("Nie udało się zapisać PNG 16 bit")
        with open(out, "wb") as f:
            f.write(_png_with_icc(buf.tobytes(), icc))
        return
    import tifffile
    data = quantize(img, 16) if bits == 16 else img.astype(np.float32)
    if alpha is not None:
        data = np.dstack([data, quantize(alpha[..., None], 16) if bits == 16 else alpha[..., None].astype(np.float32)])
    extra = [(34675, 7, len(icc), icc, True)]
    res = {"resolution": (dpi, dpi), "resolutionunit": "INCH"} if dpi else {}
    tifffile.imwrite(out, data, photometric="rgb", compression="zlib", predictor=(bits == 16),
                     extrasamples=["unassalpha"] if alpha is not None else None,
                     extratags=extra, software="Przegladarka zdjec", **res)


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
        box.setStyleSheet("QWidget#ust{background:rgba(128,128,128,40);border-radius:6px;}")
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
        r3 = QHBoxLayout()
        self.bits_lab = QLabel("Głębia:")
        self.bits = QComboBox()
        self.bits.addItems([n for n, _ in BITS])
        self.bits.setToolTip("8 bit – zwykłe zdjęcia. 16 bit – do dalszej obróbki i druku (więcej odcieni, bez "
                             "„schodków”). 32 bit – HDR i panoramy (tylko TIFF).")
        self.space = QComboBox()
        self.space.addItems([n for n, _ in SPACES])
        self.space.setToolTip("sRGB – internet, telefony, większość drukarni. Adobe RGB – profesjonalny druk. "
                              "ProPhoto RGB – archiwum i obróbka (najszersza gama, używaj z 16 bit).")
        r3.addWidget(self.bits_lab)
        r3.addWidget(self.bits)
        r3.addWidget(QLabel("  Kolory:"))
        r3.addWidget(self.space)
        r3.addStretch(1)
        g.addLayout(r3)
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
        W = win.st.wm
        wbox = QWidget()
        wbox.setObjectName("wmb")
        wbox.setStyleSheet("QWidget#wmb{background:rgba(128,128,128,40);border-radius:6px;}")
        wl = QVBoxLayout(wbox)
        wl.setContentsMargins(10, 6, 10, 6)
        wmr = QHBoxLayout()
        self.wm = QCheckBox("Znak wodny:")
        self.wm.setChecked(bool(W.get("on")))
        self.wm_text = QLineEdit(W.get("text", ""))
        self.wm_text.setPlaceholderText("np. © Twoje imię 2026")
        self.b_logo = QPushButton("Logo…")
        self.b_logo.setToolTip("Plik PNG (najlepiej z przezroczystym tłem)")
        self.b_logo_x = QPushButton("✕")
        self.b_logo_x.setFixedWidth(28)
        self.b_logo_x.setToolTip("Usuń logo")
        wmr.addWidget(self.wm)
        wmr.addWidget(self.wm_text, 1)
        wmr.addWidget(self.b_logo)
        wmr.addWidget(self.b_logo_x)
        wl.addLayout(wmr)
        wmr2 = QHBoxLayout()
        self.wm_font = QComboBox()
        self.wm_font.addItems([f[0] for f in WM_FONTS])
        self.wm_font.setCurrentIndex(W.get("font", 0) % len(WM_FONTS))
        self.wm_color = QPushButton()
        self.wm_color.setFixedWidth(36)
        self.wm_color.setToolTip("Kolor napisu")
        self.wm_op = QSlider(Qt.Horizontal)
        self.wm_op.setRange(10, 100)
        self.wm_op.setValue(int(W.get("opacity", 80)))
        self.wm_op.setFixedWidth(90)
        self.wm_sz = QSlider(Qt.Horizontal)
        self.wm_sz.setRange(1, 15)
        self.wm_sz.setValue(int(W.get("size", 4)))
        self.wm_sz.setFixedWidth(90)
        self.wm_where = QComboBox()
        self.wm_where.addItems(["położenie…"] + [p[0] for p in WM_PRESETS])
        for lab, wdg in (("Czcionka:", self.wm_font), ("Kolor:", self.wm_color), ("Krycie:", self.wm_op),
                         ("Wielkość:", self.wm_sz), ("", self.wm_where)):
            if lab:
                wmr2.addWidget(QLabel(lab))
            wmr2.addWidget(wdg)
        wmr2.addStretch(1)
        wl.addLayout(wmr2)
        self.wm_hint = QLabel("Znak widać na podglądzie – możesz go przeciągnąć myszą w dowolne miejsce.")
        self.wm_hint.setStyleSheet("color:#8a95a1;font-size:11px;")
        wl.addWidget(self.wm_hint)
        right.addWidget(wbox)
        self.wm_widgets = (self.wm_text, self.b_logo, self.b_logo_x, self.wm_font, self.wm_color, self.wm_op,
                           self.wm_sz, self.wm_where, self.wm_hint)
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

        self.view.wm = win.st.wm
        self.view.wm_moved.connect(self.wm_save)
        self.wm.toggled.connect(self.wm_changed)
        self.wm_text.textChanged.connect(self.wm_changed)
        self.wm_font.currentIndexChanged.connect(self.wm_changed)
        self.wm_op.valueChanged.connect(self.wm_changed)
        self.wm_sz.valueChanged.connect(self.wm_changed)
        self.wm_where.activated.connect(self.wm_preset)
        self.wm_color.clicked.connect(self.wm_pick_color)
        self.b_logo.clicked.connect(self.wm_pick_logo)
        self.b_logo_x.clicked.connect(lambda: (self.win.st.wm.update(logo=""), self.wm_changed()))
        self.wm_changed()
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
        for wdg in (self.mode, self.ratio, self.fmt, self.sharp, self.bits, self.space):
            wdg.currentIndexChanged.connect(self.ui_changed)
        self.q.valueChanged.connect(self.ui_changed)
        self.size_timer = QTimer(self, singleShot=True, interval=250)  # ramka zmienia się w trakcie pisania
        self.size_timer.timeout.connect(self.ui_changed)
        self.wbox.textChanged.connect(lambda _: self.size_timer.start())
        self.hbox.textChanged.connect(lambda _: self.size_timer.start())
        self.b_go.setText(f"Eksportuj ({len(self.photos)})")
        names = [p["name"] for p in self.profiles]
        last = win.st.export_profile
        self.plist.setCurrentRow(names.index(last) if last in names else 0)
        self.show_photo()

    # ----- znak wodny
    def wm_changed(self, *_):
        W = self.win.st.wm
        W.update(on=self.wm.isChecked(), text=self.wm_text.text(), font=self.wm_font.currentIndex(),
                 opacity=self.wm_op.value(), size=self.wm_sz.value())
        for w in self.wm_widgets:
            w.setEnabled(W["on"])
        self.wm_color.setStyleSheet(f"background:{W.get('color', '#ffffff')};border:1px solid #888;border-radius:4px;")
        self.b_logo.setText("Logo ✓" if W.get("logo") else "Logo…")
        self.b_logo_x.setVisible(bool(W.get("logo")))
        self.view.update()

    def wm_save(self):
        self.win.st.save()

    def wm_preset(self, i):
        if i > 0:
            _n, x, y = WM_PRESETS[i - 1]
            self.win.st.wm.update(x=x, y=y)
            self.wm_where.setCurrentIndex(0)
            self.view.update()

    def wm_pick_color(self):
        from PySide6.QtWidgets import QColorDialog
        c = QColorDialog.getColor(QColor(self.win.st.wm.get("color", "#ffffff")), self, "Kolor znaku wodnego")
        if c.isValid():
            self.win.st.wm["color"] = c.name()
            self.wm_changed()

    def wm_pick_logo(self):
        f, _ = QFileDialog.getOpenFileName(self, "Wybierz logo", str(Path.home()), "Obrazy (*.png *.jpg *.jpeg *.webp)")
        if f:
            d = CFG_DIR / "logo"
            d.mkdir(parents=True, exist_ok=True)
            dst = d / os.path.basename(f)
            try:
                if os.path.normcase(str(dst)) != os.path.normcase(f):
                    shutil.copy2(f, dst)
                self.win.st.wm["logo"] = str(dst)
            except Exception as e:
                QMessageBox.warning(self, APP_NAME, f"Nie udało się wczytać logo:\n{e}")
            self.wm_changed()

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
        self.bits.setCurrentIndex([v for _, v in BITS].index(int(p.get("bits", 8))))
        self.space.setCurrentIndex([v for _, v in SPACES].index(p.get("space", "srgb")))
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
        for w in (self.bits, self.bits_lab):
            w.setVisible(not lossy)
        m = self.bits.model()
        m.item(2).setEnabled(p.get("fmt") == "tif")  # 32 bit tylko w TIFF
        self.q_lab.setText(str(self.q.value()))
        bits = []
        if crop and not (p.get("w") and p.get("h")):
            bits.append("Rozmiar pusty = pełna rozdzielczość kadru.")
        if crop and p.get("ratio", "size") != "size" and p.get("w") and p.get("h"):
            bits.append("Proporcje inne niż rozmiar: zdjęcie zmieści się w podanym rozmiarze.")
        fmt, nb, sp = p.get("fmt", "jpg"), int(p.get("bits", 8)), p.get("space", "srgb")
        key = p.get("key", "")
        if lossy:
            if key.startswith(("fb_", "ig_")):
                bits.append("Jakość 90–92 to najlepszy kompromis dla Facebooka i Instagrama (i tak kompresują pliki).")
            elif key == "do_wyslania":
                bits.append("Jakość 80–85: mały plik, nadal dobrze wygląda na telefonie.")
            else:
                bits.append("Jakość 90–95: bez widocznej straty. 100: największe pliki, praktycznie ta sama jakość.")
        if fmt == "png" and nb == 8:
            bits.append("PNG: duże pliki, ale bez strat – dobre dla grafik z tekstem.")
        if fmt in ("png", "tif") and nb >= 16:
            bits.append(f"{nb} bit: dużo więcej odcieni – do obróbki i druku. Duże pliki.")
        if nb == 32:
            bits.append("32 bit zapisuje światło liniowo – otwieraj w Photoshopie/Affinity/programach HDR.")
        if sp == "prophoto" and nb == 8:
            bits.append("⚠ ProPhoto w 8 bitach może dawać „schodki” – wybierz 16 bit.")
        if sp != "srgb" and (key.startswith(("fb_", "ig_")) or key in ("do_wyslania", "tapeta")):
            bits.append("⚠ Do internetu i na telefon używaj sRGB – inaczej kolory wyjdą wyblakłe.")
        self.note.setText("  ".join(bits))
        self.b_def.setVisible(p["name"] in self.win.st.profile_overrides and not p.get("custom"))

    def ui_changed(self, *_):
        if self._loading_ui:
            return
        p = self.prof()
        old_size = (p.get("w"), p.get("h"), p.get("ratio"), p.get("mode"))
        try:
            w = int(self.wbox.text() or 0)
            h = int(self.hbox.text() or 0)
        except ValueError:
            w, h = p.get("w", 0), p.get("h", 0)
        new = {"mode": ["crop", "fit", "full"][self.mode.currentIndex()],
               "ratio": RATIOS[self.ratio.currentIndex()][1], "w": max(0, min(w, 20000)),
               "h": max(0, min(h, 20000)), "fmt": FORMATS[self.fmt.currentIndex()][1],
               "q": self.q.value(), "sharpen": self.sharp.currentIndex(),
               "bits": BITS[self.bits.currentIndex()][1], "space": SPACES[self.space.currentIndex()][1]}
        if new["fmt"] in ("jpg", "webp"):
            new["bits"] = 8
        elif new["fmt"] == "png" and new["bits"] == 32:
            new["bits"] = 16
        if new["mode"] == "fit" and not new["w"]:
            new["w"] = 2048
        if p.get("custom"):
            p.update(new)
        else:
            base = next(x for x in PROFILES if x["name"] == p["name"])
            base_full = {"fmt": "jpg", "sharpen": 0, "ratio": "size", "bits": 8, "space": "srgb", **base}
            diff = {k: v for k, v in new.items() if base_full.get(k) != v}
            if diff:
                self.win.st.profile_overrides[p["name"]] = diff
            else:
                self.win.st.profile_overrides.pop(p["name"], None)
            p.update(new)
        self.win.st.save()
        self.plist.item(self.plist.currentRow()).setText(
            p["name"] + (" ✎" if p["name"] in self.win.st.profile_overrides or p.get("custom") else ""))
        if old_size != (p.get("w"), p.get("h"), p.get("ratio"), p.get("mode")):
            # kadr zostaje w tym samym miejscu, zmienia się tylko jego kształt (pion/poziom jak wpisano)
            for k in [k for k in self.crops if k[1] == p["name"]]:
                self.crops[k][3] = False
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
                    prm = self.win.st.edits.get(p.path)
                    im = edited_image(p, prm, 1400) if prm else open_any(p.path, p.kind, 1400)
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
        self.wm_changed()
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
        """Cały eksport w liczbach zmiennoprzecinkowych (float) – bez gubienia odcieni po drodze;
        na 8 bitów (z ditheringiem) zamieniane dopiero przy zapisie."""
        params = self.win.st.edits.get(p.path)
        alpha = None
        if p.kind == "raw" and rawpy is not None:
            a = raw_base(p.path, half=False, params=params)
        else:
            im0 = open_full(p)
            if im0.mode == "RGBA" and not params:
                alpha = np.asarray(im0.getchannel("A"), dtype=np.float32) / 255.0
            a = pil_to_float(im0)
            del im0
        if params:
            a = apply_edits(a, params, clip=False)
        H, W = a.shape[:2]

        def crop(x, y, w, h):
            nonlocal a, alpha, W, H
            x0, y0 = int(round(x)), int(round(y))
            x1, y1 = min(W, x0 + max(1, int(round(w)))), min(H, y0 + max(1, int(round(h))))
            a = a[y0:y1, x0:x1]
            if alpha is not None:
                alpha = alpha[y0:y1, x0:x1]
            H, W = a.shape[:2]

        def resize(tw, th):
            nonlocal a, alpha, W, H
            tw, th = max(1, int(tw)), max(1, int(th))
            if (tw, th) == (W, H):
                return
            # Lanczos z antyaliasingiem (jak w Photoshopie) – osobno każdy kanał w pełnej precyzji
            chans = [np.asarray(Image.fromarray(np.ascontiguousarray(a[..., c])).resize((tw, th), Image.LANCZOS))
                     for c in range(3)]
            a = np.dstack(chans).astype(np.float32)
            if alpha is not None:
                alpha = np.asarray(Image.fromarray(alpha).resize((tw, th), Image.LANCZOS), dtype=np.float32)
            H, W = a.shape[:2]

        def fit_into(mw, mh):  # jak PIL.thumbnail: tylko zmniejsza
            sc = min(mw / W, mh / H, 1.0)
            if sc < 1.0:
                resize(round(W * sc), round(H * sc))

        pv = self.previews.get(i)
        if p.kind == "raw" and pv is not None:  # podgląd RAW mógł mieć inne proporcje niż pełny obraz
            pa = pv.width() / pv.height()
            if abs(W / H - pa) > 0.02:
                crop(*crop_box(W, H, pa, [0.5, 0.5, 1.0]))
        mode = prof["mode"]
        if mode == "crop":
            c = self.crops.get((i, prof["name"]))
            if c is None:
                a0 = ratio_value(prof.get("ratio", "size"), prof, W, H)
                rot = bool(prof.get("rot") and a0 and abs(a0 - 1) > 0.01 and (H > W) != (a0 < 1))
                c = [0.5, 0.5, 1.0, rot, 1.0]
            ar = ratio_value(prof.get("ratio", "size"), prof, W, H)
            if ar is not None and c[3]:
                ar = 1 / ar
            crop(*crop_box(W, H, ar, c))
            tw, th = prof.get("w") or 0, prof.get("h") or 0
            if tw and th:
                if c[3]:
                    tw, th = th, tw
                if prof.get("ratio", "size") == "size":
                    resize(tw, th)
                elif prof.get("ratio") == "free":
                    fit_into(max(tw, th), max(tw, th))
                else:
                    fit_into(tw, th)
        elif mode == "fit":
            side = prof.get("w") or 2048
            fit_into(side, side)
        sh = int(prof.get("sharpen", 0))
        if sh and mode != "full":
            sigma, amount = (0.8, 0.6) if sh == 1 else (1.2, 1.1)
            blur = cv2.GaussianBlur(a, (0, 0), sigma) if cv2 is not None else a
            d = a - blur
            d[np.abs(d) < 2 / 255.0] = 0  # próg – bez wyostrzania szumu
            a = a + amount * d
        wm = self.win.st.wm
        if wm.get("on") and ((wm.get("text") or "").strip() or wm.get("logo")):
            layer = np.asarray(add_watermark(Image.new("RGBA", (W, H), (0, 0, 0, 0)), wm), dtype=np.float32) / 255.0
            al = layer[..., 3:4]
            a = a * (1 - al) + layer[..., :3] * al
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
        exif = None
        if not self.strip.isChecked() and p.kind == "img" and fmt in ("jpg", "webp", "png", "tif"):
            try:
                with Image.open(p.path) as src:
                    ex = src.getexif()
                    ex[0x0112] = 1
                    exif = ex.tobytes()
            except Exception:
                exif = None
        save_pro(out, a, alpha, fmt, int(prof.get("bits", 8)), prof.get("space", "srgb"),
                 q=int(prof.get("q", 90)), dpi=prof.get("dpi"), exif=exif)
        del a
        return out.stat().st_size


# ---------------------------------------------------------------- wersja i aktualizacje
GITHUB_REPO = "bari12pl/PrzegladarkaZdjec"


def app_version():
    """Wersja zapisana podczas budowania na GitHubie (np. 4.12), w trybie testowym '4.0'."""
    for base in (getattr(sys, "_MEIPASS", None), os.path.dirname(os.path.abspath(sys.argv[0])),
                 os.path.dirname(os.path.abspath(__file__))):
        if base:
            f = os.path.join(base, "wersja.txt")
            if os.path.exists(f):
                try:
                    return open(f, encoding="utf-8").read().strip() or VERSION
                except Exception:
                    pass
    return VERSION


def version_tuple(v):
    """'v4.9' -> (4, 9). Stare wydania miały znacznik z samym numerem budowy ('v8' = wersja 4.8)."""
    try:
        parts = tuple(int(x) for x in str(v).strip().lstrip("vV").split("."))
    except Exception:
        return ()
    return (4,) + parts if len(parts) == 1 else parts


def build_number(v):  # zgodność ze starszym kodem
    t = version_tuple(v)
    return t[-1] if t else 0


class UpdateChecker(QObject):
    found = Signal(dict)
    none = Signal(str)

    def check(self, manual=False):
        def work():
            import urllib.request
            try:
                req = urllib.request.Request(f"https://api.github.com/repos/{GITHUB_REPO}/releases/latest",
                                             headers={"User-Agent": "PrzegladarkaZdjec",
                                                      "Accept": "application/vnd.github+json"})
                with urllib.request.urlopen(req, timeout=10) as r:
                    data = json.loads(r.read().decode("utf-8"))
                remote = version_tuple(data.get("tag_name", ""))
                local = version_tuple(app_version())
                asset = next((a for a in data.get("assets", []) if a.get("name", "").endswith("Instalator.exe")), None)
                if asset and local and remote > local:
                    self.found.emit({"name": data.get("name", ""), "body": data.get("body", ""),
                                     "url": asset["browser_download_url"], "size": asset.get("size", 0)})
                elif manual:
                    self.none.emit("Masz najnowszą wersję." if local else
                                   "Ta kopia programu nie ma numeru wersji (uruchomiona bez instalatora).")
            except Exception as e:
                if manual:
                    msg = str(e)
                    if "404" in msg:
                        msg = ("Nie widać wydań na GitHubie. Repozytorium musi być publiczne "
                               "(Settings → Change visibility → Public).")
                    self.none.emit("Nie udało się sprawdzić aktualizacji:\n" + msg)
        threading.Thread(target=work, daemon=True).start()


def download_and_install(parent, info):
    import urllib.request, tempfile
    dest = os.path.join(tempfile.gettempdir(), "Przegladarka_Zdjec_Instalator.exe")
    dlg = QProgressDialog("Pobieranie nowej wersji…", "Anuluj", 0, 100, parent)
    dlg.setWindowModality(Qt.WindowModal)
    dlg.setMinimumDuration(0)
    try:
        req = urllib.request.Request(info["url"], headers={"User-Agent": "PrzegladarkaZdjec"})
        with urllib.request.urlopen(req, timeout=30) as r, open(dest, "wb") as f:
            total = int(r.headers.get("Content-Length") or info.get("size") or 0)
            got = 0
            while True:
                chunk = r.read(1 << 20)
                if not chunk:
                    break
                f.write(chunk)
                got += len(chunk)
                if total:
                    dlg.setValue(int(got * 100 / total))
                QApplication.processEvents()
                if dlg.wasCanceled():
                    return
    except Exception as e:
        dlg.close()
        QMessageBox.warning(parent, APP_NAME, f"Nie udało się pobrać aktualizacji:\n{e}")
        return
    dlg.close()
    try:
        subprocess.Popen([dest, "/SILENT", "/CLOSEAPPLICATIONS", "/NORESTART"], close_fds=True)
    except Exception as e:
        QMessageBox.warning(parent, APP_NAME, f"Nie udało się uruchomić instalatora:\n{e}")
        return
    QApplication.quit()


# ---------------------------------------------------------------- oceny (gwiazdki)
def stars_text(r):
    if r == -1:
        return "✖ "
    return ("★" * r + " ") if r else ""


# ---------------------------------------------------------------- ustawienia Fuji (MakerNote)
FUJI_FILM = {0x0: "Provia / Standard", 0x100: "Studio Portrait", 0x110: "Studio Portrait Enhanced Saturation",
             0x120: "Astia / Soft", 0x130: "Studio Portrait Increased Sharpness", 0x200: "Velvia / Vivid",
             0x300: "Studio Portrait Ex", 0x400: "Velvia", 0x500: "Pro Neg. Std", 0x501: "Pro Neg. Hi",
             0x600: "Classic Chrome", 0x700: "Eterna", 0x800: "Classic Negative", 0x900: "Eterna Bleach Bypass",
             0xA00: "Nostalgic Neg.", 0xB00: "Reala Ace"}
FUJI_MONO = {0x300: "Monochrome", 0x301: "Monochrome + filtr R", 0x302: "Monochrome + filtr Ye",
             0x303: "Monochrome + filtr G", 0x310: "Sepia", 0x500: "Acros", 0x501: "Acros + filtr R",
             0x502: "Acros + filtr Ye", 0x503: "Acros + filtr G"}


def fuji_makernote(mn):
    """Prosty odczyt MakerNote Fujifilm -> słownik tag: wartość."""
    import struct
    if not mn or not bytes(mn[:8]) == b"FUJIFILM":
        return {}
    mn = bytes(mn)
    off = struct.unpack("<I", mn[8:12])[0]
    n = struct.unpack("<H", mn[off:off + 2])[0]
    out = {}
    sizes = {1: 1, 2: 1, 3: 2, 4: 4, 5: 8, 7: 1, 8: 2, 9: 4, 10: 8}
    for i in range(n):
        e = off + 2 + i * 12
        if e + 12 > len(mn):
            break
        tag, typ, cnt = struct.unpack("<HHI", mn[e:e + 8])
        size = sizes.get(typ, 1) * cnt
        data = mn[e + 8:e + 12] if size <= 4 else mn[struct.unpack("<I", mn[e + 8:e + 12])[0]:][:size]
        try:
            if typ == 3:
                v = struct.unpack("<%dH" % cnt, data[:2 * cnt])
            elif typ == 8:
                v = struct.unpack("<%dh" % cnt, data[:2 * cnt])
            elif typ == 4:
                v = struct.unpack("<%dI" % cnt, data[:4 * cnt])
            elif typ == 9:
                v = struct.unpack("<%di" % cnt, data[:4 * cnt])
            elif typ in (5, 10):
                fmt = "<%dI" % (2 * cnt) if typ == 5 else "<%di" % (2 * cnt)
                a = struct.unpack(fmt, data[:8 * cnt])
                v = tuple(a[k] / a[k + 1] if a[k + 1] else 0 for k in range(0, len(a), 2))
            elif typ == 2:
                v = data.split(b"\x00")[0].decode("latin-1", "ignore").strip()
            else:
                v = tuple(data)
        except Exception:
            continue
        out[tag] = v[0] if isinstance(v, tuple) and len(v) == 1 else v
    return out


def tone_txt(v):
    # Fuji zapisuje ton jako -64…+64 (ujemne = twardszy); pokazujemy jak w menu aparatu (+4…-2)
    try:
        v = int(v)
    except Exception:
        return None
    x = -v / 16
    return f"{x:+g}".replace("+0", "0")


def fuji_rows(ex):
    try:
        mn = ex.get_ifd(0x8769).get(0x927C)
        m = fuji_makernote(mn)
    except Exception:
        return []
    if not m:
        return []
    rows = []
    sat = m.get(0x1003)
    film = None
    if isinstance(sat, int) and sat in FUJI_MONO:
        film = FUJI_MONO[sat]
    elif 0x1401 in m:
        film = FUJI_FILM.get(m[0x1401], f"kod {m[0x1401]:#x}")
    if film:
        rows.append(("Symulacja filmu", film))
    dr = m.get(0x1403)
    if dr:
        auto = " (auto)" if m.get(0x1402) == 0 else ""
        rows.append(("Zakres dynamiki", f"DR{dr}{auto}"))
    h, s = tone_txt(m.get(0x1041)), tone_txt(m.get(0x1040))
    if h is not None or s is not None:
        rows.append(("Światła / cienie", f"{h or 0} / {s or 0}"))
    gr, gs = m.get(0x1047), m.get(0x104C)
    if gr is not None:
        g = {0: "wył.", 32: "słabe", 64: "mocne"}.get(gr, str(gr))
        if gr and gs:
            g += ", " + {16: "małe", 32: "duże"}.get(gs, "")
        rows.append(("Ziarno", g))
    cc = m.get(0x1048)
    if cc is not None:
        rows.append(("Color Chrome", {0: "wył.", 32: "słaby", 64: "mocny"}.get(cc, str(cc))))
    ccb = m.get(0x104E)
    if ccb is not None:
        rows.append(("Color Chrome FX Blue", {0: "wył.", 32: "słaby", 64: "mocny"}.get(ccb, str(ccb))))
    wbft = m.get(0x100A)
    if isinstance(wbft, tuple) and len(wbft) >= 2 and any(wbft[:2]):
        rows.append(("Korekta balansu bieli", f"R {int(wbft[0]) // 20:+d}, B {int(wbft[1]) // 20:+d}"))
    lo, hi = m.get(0x1404), m.get(0x1405)
    if lo and hi:
        a1, a2 = m.get(0x1406), m.get(0x1407)
        zakres = f"{lo:g}" if lo == hi else f"{lo:g}–{hi:g}"
        ap = ""
        if a1:
            ap = f" f/{a1:g}" if (not a2 or a1 == a2) else f" f/{a1:g}–{a2:g}"
        rows.append(("Obiektyw (zakres)", f"{zakres} mm{ap}"))
    st = m.get(0x1050)
    if st is not None:
        rows.append(("Migawka", {0: "mechaniczna", 1: "elektroniczna", 2: "elektroniczna (przednia kurtyna)"}
                     .get(st, str(st))))
    return rows


# ---------------------------------------------------------------- edycja zdjęć (bez zmiany oryginału)
import numpy as np

EDIT_DEFAULTS = {"exposure": 0.0, "contrast": 0, "highlights": 0, "shadows": 0, "whites": 0, "blacks": 0,
                 "temp": 0, "tint": 0, "vibrance": 0, "saturation": 0, "clarity": 0, "dehaze": 0,
                 "sharpen": 0, "noise": 0, "vignette": 0, "straighten": 0.0, "rotate": 0, "flip": False,
                 "bw": False, "lut": "", "lut_strength": 100,
                 "grad_ev": 0.0, "grad_pos": 40, "grad_soft": 30, "grad_angle": 0, "grad_temp": 0, "grad_sat": 0,
                 "areas": [], "crop": None,
                 "curve_rgb": None, "curve_r": None, "curve_g": None, "curve_b": None,
                 "cg_sh_h": 0, "cg_sh_s": 0, "cg_mid_h": 0, "cg_mid_s": 0, "cg_hi_h": 0, "cg_hi_s": 0,
                 "cg_bal": 0, "raw_profile": "auto"}
HSL_COLORS = [("red", "Czerwony", 0, "#e5484d"), ("orange", "Pomarańczowy", 30, "#f08c2e"),
              ("yellow", "Żółty", 58, "#e9c62f"), ("green", "Zielony", 115, "#3fae5a"),
              ("aqua", "Turkusowy", 180, "#2fb5b5"), ("blue", "Niebieski", 222, "#3b78e7"),
              ("purple", "Fioletowy", 270, "#8e5ad8"), ("magenta", "Purpurowy", 315, "#d34fb0")]
for _c in HSL_COLORS:
    for _x in "hsl":
        EDIT_DEFAULTS[f"hsl_{_c[0]}_{_x}"] = 0
GEOM_KEYS = ("straighten", "rotate", "flip")

# (klucz, etykieta, min, max, skala)  skala: wartość suwaka / skala = wartość parametru
SLIDERS = [
    ("Światło", [("exposure", "Ekspozycja (EV)", -300, 300, 100), ("contrast", "Kontrast", -100, 100, 1),
                 ("highlights", "Światła", -100, 100, 1), ("shadows", "Cienie", -100, 100, 1),
                 ("whites", "Biele", -100, 100, 1), ("blacks", "Czernie", -100, 100, 1)]),
    ("Kolor", [("temp", "Temperatura", -100, 100, 1), ("tint", "Odcień", -100, 100, 1),
               ("vibrance", "Jaskrawość", -100, 100, 1), ("saturation", "Nasycenie", -100, 100, 1)]),
    ("Szczegóły", [("clarity", "Klarowność", -100, 100, 1), ("dehaze", "Usuwanie mgły", -100, 100, 1),
                   ("sharpen", "Wyostrzanie", 0, 100, 1), ("noise", "Redukcja szumu", 0, 100, 1)]),
    ("Geometria i efekty", [("straighten", "Prostowanie (°)", -150, 150, 10),
                            ("vignette", "Winieta", -100, 100, 1)]),
    ("Filtr połówkowy (np. niebo)", [("grad_ev", "Jasność (EV)", -300, 300, 100),
                                     ("grad_temp", "Temperatura", -100, 100, 1),
                                     ("grad_sat", "Nasycenie", -100, 100, 1),
                                     ("grad_pos", "Położenie (góra→dół)", 0, 100, 1),
                                     ("grad_soft", "Miękkość przejścia", 2, 100, 1),
                                     ("grad_angle", "Kąt (°)", -45, 45, 1)]),
]

BUILTIN_STYLES = {
    "Żywe kolory": {"vibrance": 35, "saturation": 8, "contrast": 12, "clarity": 10},
    "Góry – przejrzyste powietrze": {"dehaze": 30, "clarity": 20, "vibrance": 20, "highlights": -25, "shadows": 15},
    "Ciepły zachód słońca": {"temp": 25, "tint": 5, "vibrance": 20, "highlights": -20, "contrast": 10},
    "Chłodny, zimowy": {"temp": -20, "vibrance": 10, "whites": 10, "contrast": 8},
    "Matowy film": {"blacks": 30, "contrast": -15, "saturation": -15, "temp": 6, "highlights": -15},
    "Czarno-białe kontrastowe": {"bw": True, "contrast": 35, "clarity": 25, "blacks": -15, "whites": 10},
    "Czarno-białe miękkie": {"bw": True, "contrast": -10, "shadows": 20, "highlights": -20},
}


def is_edited(params):
    return bool(params) and any(params.get(k, v) != v for k, v in EDIT_DEFAULTS.items())


def edit_hash(params):
    if not is_edited(params):
        return ""
    return hashlib.md5(json.dumps(params, sort_keys=True).encode()).hexdigest()[:10]


def pil_to_float(im):
    im = im.convert("RGB")
    return np.asarray(im, dtype=np.float32) / 255.0


def float_to_pil(a):
    return Image.fromarray((np.clip(a, 0, 1) * 255 + 0.5).astype(np.uint8))


def _enc709(x):
    """Krzywa BT.709 (jak przy zwykłym wywołaniu RAW), rozszerzona poza 0..1 – nic nie jest obcinane."""
    ax = np.abs(x)
    y = np.where(ax < 0.018, 4.5 * ax, 1.099 * np.power(ax, 0.45) - 0.099)
    return (np.sign(x) * y).astype(np.float32)


# Krzywa „jak w aparacie” – dopasowana do JPG-ów z Fujifilma X-S20 (światło liniowe -> obraz)
CAM_CURVE = [[0, 0], [0.005, 0.035], [0.01, 0.065], [0.02, 0.135], [0.04, 0.265], [0.06, 0.36], [0.08, 0.45],
             [0.1, 0.505], [0.15, 0.62], [0.2, 0.71], [0.3, 0.82], [0.4, 0.89], [0.6, 0.96], [0.8, 0.99], [1.0, 1.0]]
# Łagodniejsze ramię krzywej – do odzyskiwania świateł (więcej miejsca na detale w niebie, także ponad bielą)
SOFT_SHOULDER = [[0, 0], [0.005, 0.035], [0.01, 0.065], [0.02, 0.135], [0.04, 0.265], [0.06, 0.36],
                 [0.08, 0.445], [0.1, 0.495], [0.15, 0.595], [0.2, 0.67], [0.3, 0.75], [0.4, 0.80], [0.6, 0.865],
                 [0.8, 0.905], [1.0, 0.93], [1.5, 0.965], [2.0, 0.985], [3.0, 1.0]]
RAW_PROFILES = [("Automatycznie (Fujifilm – jak w aparacie)", "auto"), ("Jak w aparacie", "camera"),
                ("Neutralny (surowy)", "neutral")]
_INV_CACHE = {}


def eval_curve(x, pts):
    """Krzywa przez punkty na dowolnym zakresie x (nie tylko 0..1), przedłużona liniowo na końcach."""
    xmax = float(pts[-1][0])
    return apply_curve(np.asarray(x, np.float32) / xmax, [[px / xmax, py] for px, py in pts])


def inv_curve(y, pts):
    """Odwrotność krzywej (obraz -> światło liniowe), także poza zakresem."""
    key = tuple(tuple(p) for p in pts)
    if key not in _INV_CACHE:
        xs = np.concatenate([np.linspace(-0.5, 0, 64, endpoint=False), np.geomspace(1e-5, 8, 4000)]).astype(np.float32)
        ys = eval_curve(xs, pts)
        ys = np.maximum.accumulate(ys + np.arange(len(ys), dtype=np.float32) * 1e-9)
        _INV_CACHE[key] = (xs, ys)
    xs, ys = _INV_CACHE[key]
    return np.interp(y, ys, xs).astype(np.float32)


def raw_profile_for(path, params=None):
    prof = (params or {}).get("raw_profile", "auto")
    if prof == "auto":
        return "camera" if path.lower().endswith(".raf") else "neutral"
    return prof


def _enc709(x):
    """Krzywa BT.709 (jak przy zwykłym wywołaniu RAW), rozszerzona poza 0..1 – nic nie jest obcinane."""
    ax = np.abs(x)
    y = np.where(ax < 0.018, 4.5 * ax, 1.099 * np.power(ax, 0.45) - 0.099)
    return (np.sign(x) * y).astype(np.float32)


def raw_base(path, half=True, params=None):
    """RAW w pełnej precyzji: liniowo, w szerokiej gamie (ProPhoto), bez obcinania świateł.
    Profil „Jak w aparacie”: jasność i kontrast jak w JPG z aparatu (stała krzywa, bez automatycznego
    rozjaśniania – noc zostaje nocą). Profil „Neutralny”: automatyczne rozjaśnienie (najwyżej 3 EV).
    Wynik: sRGB z rozszerzonym zakresem (wartości < 0 = kolory spoza sRGB, > 1 = światła)."""
    with rawpy.imread(path) as r:
        lin = r.postprocess(half_size=half, use_camera_wb=True, output_bps=16, gamma=(1, 1),
                            no_auto_bright=True, output_color=rawpy.ColorSpace.ProPhoto)
    lin = lin.astype(np.float32) * np.float32(1 / 65535.0)
    M = (np.linalg.inv(_to_d50("srgb")) @ _to_d50("prophoto")).astype(np.float32)
    lin = lin @ M.T
    if raw_profile_for(path, params) == "camera":
        return np.dstack([apply_curve(lin[..., c], CAM_CURVE) for c in range(3)]).astype(np.float32)
    smp = np.clip(lin[::4, ::4].reshape(-1, 3), 0, None)
    white = min(1.0, max(float(np.percentile(smp[:, c], 99.0)) for c in range(3)))  # jak w zwykłym wywołaniu
    lin *= np.float32(min(8.0, 1.0 / max(white, 1e-6)))  # najwyżej +3 EV – ciemne zdjęcia nocne zostają ciemne
    return _enc709(lin)


def float_thumb(a, side):
    """Zmniejszenie obrazu float bez obcinania świateł ponad bielą (do podglądu w edytorze)."""
    h, w = a.shape[:2]
    f = side / max(h, w)
    if f >= 1 or cv2 is None:
        return a
    return cv2.resize(a, (max(1, int(w * f)), max(1, int(h * f))), interpolation=cv2.INTER_AREA)


_LUT_CACHE = {}


def load_cube(path):
    if path in _LUT_CACHE:
        return _LUT_CACHE[path]
    size, data, dmin, dmax = 0, [], [0, 0, 0], [1, 1, 1]
    with open(path, encoding="utf-8", errors="ignore") as f:
        for line in f:
            t = line.strip()
            if not t or t.startswith("#"):
                continue
            u = t.upper()
            if u.startswith("LUT_3D_SIZE"):
                size = int(t.split()[1])
            elif u.startswith("DOMAIN_MIN"):
                dmin = [float(x) for x in t.split()[1:4]]
            elif u.startswith("DOMAIN_MAX"):
                dmax = [float(x) for x in t.split()[1:4]]
            elif u[0].isalpha():
                continue
            else:
                p = t.split()
                if len(p) >= 3:
                    data.append([float(p[0]), float(p[1]), float(p[2])])
    if not size or len(data) < size ** 3:
        raise ValueError("To nie jest plik LUT 3D (.cube)")
    lut = np.array(data[:size ** 3], dtype=np.float32).reshape(size, size, size, 3)  # [b][g][r]
    res = (lut, np.array(dmin, np.float32), np.array(dmax, np.float32))
    _LUT_CACHE[path] = res
    return res


def apply_lut(a, path, strength):
    lut, dmin, dmax = load_cube(path)
    n = lut.shape[0]
    x = np.clip((a - dmin) / (dmax - dmin), 0, 1) * (n - 1)
    i0 = np.floor(x).astype(np.int32)
    i1 = np.minimum(i0 + 1, n - 1)
    f = x - i0
    r0, g0, b0 = i0[..., 0], i0[..., 1], i0[..., 2]
    r1, g1, b1 = i1[..., 0], i1[..., 1], i1[..., 2]
    fr, fg, fb = f[..., 0:1], f[..., 1:2], f[..., 2:3]
    c000 = lut[b0, g0, r0]; c001 = lut[b0, g0, r1]; c010 = lut[b0, g1, r0]; c011 = lut[b0, g1, r1]
    c100 = lut[b1, g0, r0]; c101 = lut[b1, g0, r1]; c110 = lut[b1, g1, r0]; c111 = lut[b1, g1, r1]
    c00 = c000 * (1 - fr) + c001 * fr
    c01 = c010 * (1 - fr) + c011 * fr
    c10 = c100 * (1 - fr) + c101 * fr
    c11 = c110 * (1 - fr) + c111 * fr
    c0 = c00 * (1 - fg) + c01 * fg
    c1 = c10 * (1 - fg) + c11 * fg
    out = c0 * (1 - fb) + c1 * fb
    s = strength / 100.0
    return a * (1 - s) + out * s if s < 1 else out


def parse_xmp(path):
    """Preset Lightrooma / Camera Raw (.xmp) -> nasze ustawienia (podstawowe suwaki)."""
    txt = open(path, encoding="utf-8", errors="ignore").read()

    def get(name):
        m = re.search(r'crs:%s\s*=\s*"([^"]*)"' % name, txt) or \
            re.search(r"<crs:%s>([^<]*)</crs:%s>" % (name, name), txt)
        return m.group(1) if m else None

    def num(name):
        v = get(name)
        try:
            return float(v.replace("+", "")) if v is not None else None
        except ValueError:
            return None
    out = {}
    mp = [("Exposure2012", "exposure", 1), ("Contrast2012", "contrast", 1), ("Highlights2012", "highlights", 1),
          ("Shadows2012", "shadows", 1), ("Whites2012", "whites", 1), ("Blacks2012", "blacks", 1),
          ("Clarity2012", "clarity", 1), ("Dehaze", "dehaze", 1), ("Vibrance", "vibrance", 1),
          ("Saturation", "saturation", 1), ("IncrementalTemperature", "temp", 1), ("IncrementalTint", "tint", 1),
          ("PostCropVignetteAmount", "vignette", 1), ("Sharpness", "sharpen", 0.66),
          ("LuminanceSmoothing", "noise", 1)]
    for src, dst, k in mp:
        v = num(src)
        if v is not None:
            out[dst] = round(v, 2) if dst == "exposure" else int(round(v * k))
    if "temp" not in out:
        t = num("Temperature")
        if t:
            out["temp"] = int(max(-100, min(100, (t - 5500) / 40)))
        ti = num("Tint")
        if ti is not None and "tint" not in out:
            out["tint"] = int(max(-100, min(100, ti)))
    if (get("ConvertToGrayscale") or "").lower() == "true":
        out["bw"] = True
    # krzywe tonalne (punkty 0–255) i color grading / dzielone tonowanie
    for src, dst in (("ToneCurvePV2012", "curve_rgb"), ("ToneCurvePV2012Red", "curve_r"),
                     ("ToneCurvePV2012Green", "curve_g"), ("ToneCurvePV2012Blue", "curve_b")):
        m = re.search(r"<crs:%s>\s*<rdf:Seq>(.*?)</rdf:Seq>" % src, txt, re.S)
        if m:
            pts = []
            for li in re.findall(r"<rdf:li>([^<]*)</rdf:li>", m.group(1)):
                try:
                    x, y = (float(v) for v in li.split(","))
                    pts.append([round(x / 255, 4), round(y / 255, 4)])
                except ValueError:
                    pass
            if len(pts) >= 2 and not is_identity_curve(pts):
                out[dst] = pts
    for src, dst in (("SplitToningShadowHue", "cg_sh_h"), ("SplitToningShadowSaturation", "cg_sh_s"),
                     ("SplitToningHighlightHue", "cg_hi_h"), ("SplitToningHighlightSaturation", "cg_hi_s"),
                     ("ColorGradeMidtoneHue", "cg_mid_h"), ("ColorGradeMidtoneSat", "cg_mid_s"),
                     ("SplitToningBalance", "cg_bal")):
        v = num(src)
        if v:
            out[dst] = int(round(v))
    for k in list(out):
        if k == "exposure" or k.startswith("curve_") or k.endswith("_h") or k == "bw":
            continue
        lo = 0 if k in ("sharpen", "noise") or (k.startswith("cg_") and k.endswith("_s")) else -100
        out[k] = max(lo, min(100, out[k]))
    out["exposure"] = max(-3.0, min(3.0, out.get("exposure", 0.0)))
    if not out or all(v in (0, 0.0) for v in out.values()):
        raise ValueError("W tym pliku nie ma ustawień, które program potrafi przenieść.")
    return out


_CURVE_CACHE = {}


def curve_lut(points, n=1024):
    """Gładka krzywa przez punkty (monotoniczny spline, jak w Lightroomie) -> tablica n wartości dla 0..1."""
    key = (tuple(tuple(p) for p in points), n)
    if key in _CURVE_CACHE:
        return _CURVE_CACHE[key]
    pts = sorted((float(x), float(y)) for x, y in points)
    xs = np.array([p[0] for p in pts])
    ys = np.array([p[1] for p in pts])
    xs, idx = np.unique(xs, return_index=True)
    ys = ys[idx]
    t = np.linspace(0, 1, n)
    if len(xs) < 2:
        out = t.copy()
    else:
        h = np.diff(xs)
        d = np.diff(ys) / h
        m = np.zeros_like(xs)
        m[0], m[-1] = d[0], d[-1]
        for i in range(1, len(xs) - 1):
            if d[i - 1] * d[i] <= 0:
                m[i] = 0
            else:
                w1, w2 = 2 * h[i] + h[i - 1], h[i] + 2 * h[i - 1]
                m[i] = (w1 + w2) / (w1 / d[i - 1] + w2 / d[i])
        out = np.empty_like(t)
        lo, hi = t <= xs[0], t >= xs[-1]
        out[lo], out[hi] = ys[0], ys[-1]
        mid = ~(lo | hi)
        k = np.clip(np.searchsorted(xs, t[mid]) - 1, 0, len(xs) - 2)
        hk = h[k]
        s_ = (t[mid] - xs[k]) / hk
        h00, h10 = 2 * s_ ** 3 - 3 * s_ ** 2 + 1, s_ ** 3 - 2 * s_ ** 2 + s_
        h01, h11 = -2 * s_ ** 3 + 3 * s_ ** 2, s_ ** 3 - s_ ** 2
        out[mid] = h00 * ys[k] + h10 * hk * m[k] + h01 * ys[k + 1] + h11 * hk * m[k + 1]
    out = out.astype(np.float32)
    _CURVE_CACHE[key] = out
    return out


def apply_curve(x, points):
    """Krzywa na kanale; poza 0..1 przedłużona liniowo (światła powyżej bieli nie są obcinane)."""
    lut = curve_lut(points)
    n = len(lut)
    y = np.interp(x, np.linspace(0, 1, n, dtype=np.float32), lut).astype(np.float32)
    s0 = (lut[1] - lut[0]) * (n - 1)
    s1 = (lut[-1] - lut[-2]) * (n - 1)
    y = np.where(x < 0, lut[0] + s0 * x, y)
    return np.where(x > 1, lut[-1] + s1 * (x - 1), y).astype(np.float32)


def is_identity_curve(points):
    return not points or all(abs(float(x) - float(y)) < 1e-4 for x, y in points)


def hue_chroma(hdeg):
    """Kierunek koloru o danym odcieniu, bez zmiany jasności (do color gradingu)."""
    h = (hdeg % 360) / 60.0
    c = np.array([abs(h - 3) - 1, 2 - abs(h - 2), 2 - abs(h - 4)], np.float32)
    c = np.clip(c, 0, 1)
    c -= 0.2126 * c[0] + 0.7152 * c[1] + 0.0722 * c[2]
    return c / max(float(np.abs(c).max()), 1e-6)


def _smooth(e0, e1, x):
    t = np.clip((x - e0) / (e1 - e0), 0, 1)
    return t * t * (3 - 2 * t)


def apply_edits(a, p, full_res_side=None, clip=True):
    """a: obraz float32 RGB (H, W, 3), zwykle 0..1 – z RAW-ów także poza tym zakresem (pełna precyzja).
    clip=False: wynik bez obcinania do 0..1 (eksport 32 bit / szerokie przestrzenie kolorów)."""
    if not is_edited(p):
        return a
    P = {**EDIT_DEFAULTS, **p}
    # --- geometria
    rot = int(P["rotate"]) % 360
    if rot:
        a = np.rot90(a, k=-(rot // 90))
    if P["flip"]:
        a = a[:, ::-1]
    ang = float(P["straighten"])
    if abs(ang) > 0.01 and cv2 is not None:
        h, w = a.shape[:2]
        r = np.deg2rad(abs(ang))
        s = max((w * np.cos(r) + h * np.sin(r)) / w, (w * np.sin(r) + h * np.cos(r)) / h)
        M = cv2.getRotationMatrix2D((w / 2, h / 2), -ang, s)
        a = cv2.warpAffine(np.ascontiguousarray(a), M, (w, h), flags=cv2.INTER_LINEAR, borderMode=cv2.BORDER_REFLECT)
    a = np.ascontiguousarray(a, dtype=np.float32)
    h, w = a.shape[:2]
    side = max(h, w)
    k = side / float(full_res_side or side)  # przeliczenie promieni filtrów dla podglądu
    # --- balans bieli i ekspozycja (w przestrzeni liniowej)
    t, ti = P["temp"] / 100.0, P["tint"] / 100.0
    if t or ti or P["exposure"]:
        lin = a * np.abs(a)  # przybliżenie przestrzeni liniowej (szybkie), zachowuje kolory spoza sRGB
        if t or ti:
            lin *= np.array([1 + 0.30 * t, 1 - 0.25 * ti, 1 - 0.30 * t], np.float32)
        if P["exposure"]:
            lin *= np.float32(2.0 ** float(P["exposure"]))
        a = np.sign(lin) * np.sqrt(np.abs(lin))
        del lin
    # --- usuwanie mgły
    d = P["dehaze"] / 100.0
    if d and cv2 is not None:
        dark = cv2.GaussianBlur(a.min(axis=2), (0, 0), max(2, side / 40))
        if d > 0:
            a = (a - d * 0.6 * dark[..., None] * 0.6) / (1 - d * 0.6 * 0.6)
            g = a.mean(axis=2, keepdims=True)
            a = g + (a - g) * (1 + 0.25 * d)
        else:
            a = a + (-d) * 0.35 * (0.8 - a)
    # --- tony (na jasności, z zachowaniem kolorów)
    L = (0.2126 * a[..., 0] + 0.7152 * a[..., 1] + 0.0722 * a[..., 2])
    L0 = np.clip(L, 1e-4, None)
    L1 = L.copy()
    if P["shadows"]:
        L1 = L1 + P["shadows"] / 100.0 * 0.7 * (1 - _smooth(0.0, 0.55, L1)) * np.clip(L1, 0, 1) * (1 - np.clip(L1, 0, 1)) * 2
    if P["highlights"] > 0:
        L1 = L1 + P["highlights"] / 100.0 * 0.6 * _smooth(0.45, 1.0, L1) * np.clip(L1, 0, 1.2) * np.clip(1.25 - L1, 0, 1)
    elif P["highlights"] < 0:
        # odzyskiwanie świateł: jasne partie dostają łagodniejsze „ramię” krzywej – ciemnieją, a detal
        # (także to, co było ponad bielą) się rozciąga; cienie i półtony zostają bez zmian
        hl = -P["highlights"] / 100.0
        soft = eval_curve(inv_curve(L1, CAM_CURVE), SOFT_SHOULDER)
        L1 = L1 + hl * (soft - L1) * _smooth(0.3, 0.6, L1)
    if P["whites"] or P["blacks"]:
        b0 = -P["blacks"] / 100.0 * 0.08
        w0 = 1 - P["whites"] / 100.0 * 0.10
        L1 = (L1 - b0) / (w0 - b0)
    if P["contrast"]:
        c = P["contrast"] / 100.0
        x = np.clip(L1, 0, 1)
        L1 = L1 + c * (x * x * (3 - 2 * x) - x)
    if P["clarity"] and cv2 is not None:
        blur = cv2.GaussianBlur(L1, (0, 0), max(2, side / 70))
        mid = 4 * np.clip(L1, 0, 1) * (1 - np.clip(L1, 0, 1))
        L1 = L1 + P["clarity"] / 100.0 * 0.9 * (L1 - blur) * (0.4 + 0.6 * mid)
    if not np.shares_memory(L1, L) or True:
        gain = L1 / L0
        dark = L < 0.02
        a = np.where(dark[..., None], a + (L1 - L)[..., None], a * gain[..., None])
    # --- krzywa tonalna (ogólna, potem osobno R, G, B)
    if not is_identity_curve(P["curve_rgb"]):
        a = apply_curve(a, P["curve_rgb"])
    for ci, ck in enumerate(("curve_r", "curve_g", "curve_b")):
        if not is_identity_curve(P[ck]):
            a[..., ci] = apply_curve(a[..., ci], P[ck])
    # --- kolor
    g = (0.2126 * a[..., 0] + 0.7152 * a[..., 1] + 0.0722 * a[..., 2])[..., None]
    if P["bw"]:
        a = np.repeat(g, 3, axis=2)
    else:
        sat = 1 + P["saturation"] / 100.0
        vib = P["vibrance"] / 100.0
        if sat != 1 or vib:
            cur = np.clip(a.max(axis=2, keepdims=True) - a.min(axis=2, keepdims=True), 0, 1)
            a = g + (a - g) * (sat + vib * 0.9 * (1 - cur))
    # --- osobne kolory (HSL)
    if not P["bw"] and cv2 is not None and any(P.get(f"hsl_{c[0]}_{x}", 0) for c in HSL_COLORS for x in "hsl"):
        a_in = np.clip(a, 0, 1).astype(np.float32)
        hsv = cv2.cvtColor(a_in, cv2.COLOR_RGB2HSV)
        H, S, V = hsv[..., 0], hsv[..., 1], hsv[..., 2]
        sat_w = np.clip(S * 3, 0, 1)
        dh = np.zeros_like(H)
        ds = np.zeros_like(H)
        dv = np.zeros_like(H)
        for key, _n, center, _col in HSL_COLORS:
            h_, s_, l_ = (P.get(f"hsl_{key}_{x}", 0) for x in "hsl")
            if not (h_ or s_ or l_):
                continue
            dist = np.abs(((H - center + 180) % 360) - 180)
            wgt = np.clip(1 - dist / 42, 0, 1)
            wgt = wgt * wgt * (3 - 2 * wgt) * sat_w
            dh += wgt * (h_ / 100.0 * 30)
            ds += wgt * (s_ / 100.0)
            dv += wgt * (l_ / 100.0 * 0.5)
        hsv[..., 0] = (H + dh) % 360
        hsv[..., 1] = np.clip(S * (1 + ds), 0, 1)
        hsv[..., 2] = np.clip(V * (1 + dv), 0, 1.2)
        a = a + (cv2.cvtColor(hsv, cv2.COLOR_HSV2RGB) - a_in)
    # --- color grading (cienie / półtony / światła)
    if not P["bw"] and (P["cg_sh_s"] or P["cg_mid_s"] or P["cg_hi_s"]):
        Lg = np.clip(0.2126 * a[..., 0] + 0.7152 * a[..., 1] + 0.0722 * a[..., 2], 0, 1)
        center = np.float32(0.5 - 0.25 * P["cg_bal"] / 100.0)
        ws = 1 - _smooth(0.0, center, Lg)
        wh = _smooth(center, 1.0, Lg)
        wm = 1 - ws - wh
        off = np.zeros_like(a)
        for wgt, hk, sk in ((ws, "cg_sh_h", "cg_sh_s"), (wm, "cg_mid_h", "cg_mid_s"), (wh, "cg_hi_h", "cg_hi_s")):
            if P[sk]:
                off += wgt[..., None] * (P[sk] / 100.0 * 0.16) * hue_chroma(P[hk])
        a = a + off
    # --- filtr połówkowy
    if P["grad_ev"] or P["grad_temp"] or P["grad_sat"]:
        m = grad_mask(h, w, P)[..., None]
        if P["grad_ev"]:
            a = a * np.power(np.float32(2.0), m * (float(P["grad_ev"]) / 2))
        if P["grad_temp"]:
            t2 = P["grad_temp"] / 100.0 * 0.18
            a = a * (1 + m * np.array([t2, 0, -t2], np.float32))
        if P["grad_sat"]:
            g2 = (0.2126 * a[..., 0] + 0.7152 * a[..., 1] + 0.0722 * a[..., 2])[..., None]
            a = g2 + (a - g2) * (1 + m * P["grad_sat"] / 100.0)
    # --- styl LUT
    if P["lut"] and os.path.exists(P["lut"]):
        try:
            a_in = np.clip(a, 0, 1)
            a = a + (apply_lut(a_in, P["lut"], P["lut_strength"]) - a_in)
        except Exception:
            pass
    # --- szum i ostrość
    if P["noise"] and cv2 is not None:
        n = P["noise"] / 100.0
        a_in = np.clip(a, 0, 1).astype(np.float32)
        ycc = cv2.cvtColor(a_in, cv2.COLOR_RGB2YCrCb)
        sig = max(1.0, 3 * n * max(k, 0.3) * 4)
        ycc[..., 1] = cv2.GaussianBlur(ycc[..., 1], (0, 0), sig)
        ycc[..., 2] = cv2.GaussianBlur(ycc[..., 2], (0, 0), sig)
        ycc[..., 0] = cv2.bilateralFilter(ycc[..., 0], 0, 0.02 + 0.10 * n, max(1.0, 3 * n * max(k, 0.3) * 2))
        a = a + (cv2.cvtColor(ycc, cv2.COLOR_YCrCb2RGB) - a_in)
    if P["sharpen"] and cv2 is not None:
        sg = max(0.6, 1.0 * max(k, 0.5))
        bl = cv2.GaussianBlur(a, (0, 0), sg)
        a = a + (P["sharpen"] / 100.0) * 1.3 * (a - bl)
    # --- winieta
    if P["vignette"]:
        yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
        rr = np.sqrt(((xx - w / 2) / (w / 2)) ** 2 + ((yy - h / 2) / (h / 2)) ** 2) / 1.4142135
        a = a * (1 + P["vignette"] / 100.0 * 0.85 * _smooth(0.35, 1.0, rr))[..., None]
    a = np.clip(a, 0, 1) if clip else a.astype(np.float32)
    # --- zamazane obszary (twarze, tablice…)
    for ar in P.get("areas") or []:
        a = blur_area(a, ar)
    # --- kadr (na końcu, względem obrazu po obrocie)
    c = P.get("crop")
    if c:
        H, W = a.shape[:2]
        x0, y0 = int(round(max(0, c[0]) * W)), int(round(max(0, c[1]) * H))
        x1, y1 = int(round(min(1, c[0] + c[2]) * W)), int(round(min(1, c[1] + c[3]) * H))
        if x1 - x0 >= 8 and y1 - y0 >= 8:
            a = np.ascontiguousarray(a[y0:y1, x0:x1])
    return a


def grad_mask(h, w, P):
    """Maska filtra połówkowego: 1 u góry (np. niebo), 0 u dołu, z miękkim przejściem."""
    ang = np.deg2rad(float(P["grad_angle"]))
    yy = np.arange(h, dtype=np.float32)[:, None]
    xx = np.arange(w, dtype=np.float32)[None, :]
    d = (yy - P["grad_pos"] / 100.0 * h) * np.float32(np.cos(ang)) - (xx - w / 2) * np.float32(np.sin(ang))
    soft = max(1.0, P["grad_soft"] / 100.0 * h)
    return 1 - _smooth(-soft / 2, soft / 2, d)


def blur_area(a, ar):
    """ar = {x, y, w, h (0..1), shape 'e'/'r', mode 'blur'/'pix'}"""
    if cv2 is None:
        return a
    H, W = a.shape[:2]
    x0, y0 = int(max(0, ar["x"]) * W), int(max(0, ar["y"]) * H)
    x1, y1 = int(min(1, ar["x"] + ar["w"]) * W), int(min(1, ar["y"] + ar["h"]) * H)
    bw, bh = x1 - x0, y1 - y0
    if bw < 3 or bh < 3:
        return a
    reg = np.ascontiguousarray(a[y0:y1, x0:x1])
    if ar.get("mode") == "pix":
        n = max(4, int(min(bw, bh) / 9))
        small = cv2.resize(reg, (max(1, bw // n), max(1, bh // n)), interpolation=cv2.INTER_AREA)
        out = cv2.resize(small, (bw, bh), interpolation=cv2.INTER_NEAREST)
    else:
        out = cv2.GaussianBlur(reg, (0, 0), max(3.0, min(bw, bh) / 7))
        out = cv2.GaussianBlur(out, (0, 0), max(3.0, min(bw, bh) / 7))
    if ar.get("shape", "e") == "e":
        yy, xx = np.ogrid[0:bh, 0:bw]
        r = ((xx - bw / 2) / (bw / 2)) ** 2 + ((yy - bh / 2) / (bh / 2)) ** 2
        msk = np.clip((1.0 - r) / 0.15, 0, 1).astype(np.float32)[..., None]
        out = reg * (1 - msk) + out * msk
    a = a.copy() if not a.flags.writeable else a
    a[y0:y1, x0:x1] = out
    return a


def auto_params(a):
    """Proste „Auto”: jasność środka, czernie i biele z percentyli."""
    L = 0.2126 * a[..., 0] + 0.7152 * a[..., 1] + 0.0722 * a[..., 2]
    med = float(np.median(L))
    lo, hi = float(np.percentile(L, 0.5)), float(np.percentile(L, 99.5))
    ev = 0.0 if med <= 0 else float(np.clip(np.log2(0.42 / med) * 2.2 * 0.5, -2, 2))
    return {"exposure": round(ev, 2), "blacks": int(np.clip(-(lo - 0.015) / 0.0008, -60, 40)),
            "whites": int(np.clip((0.985 - hi) / 0.001 * 0.8, -40, 60)), "vibrance": 15,
            "highlights": -20 if hi > 0.97 else 0, "shadows": 15 if med < 0.3 else 0}


def edited_image(p_photo, params, max_side):
    """Obraz zdjęcia po edycji (do podglądu / miniatury)."""
    if p_photo.kind == "raw" and rawpy is not None and is_edited(params):
        a = raw_base(p_photo.path, half=True, params=params)
        full = max(a.shape[:2]) * 2
        a = float_thumb(a, max_side)
    else:
        im = open_any(p_photo.path, p_photo.kind, max_side)
        try:
            with Image.open(p_photo.path) as src:
                full = max(src.size)
        except Exception:
            full = max(im.size)
        a = pil_to_float(im)
    return float_to_pil(apply_edits(a, params, full))


# ---------------------------------------------------------------- wykres jasności (histogram)
class Histogram(QWidget):
    """Gładki histogram: 256 punktów, wygładzone krzywe RGB + jasność.
    W rogach (jak w Lightroomie) wskaźniki przepaleń: lewy – czysta czerń, prawy – prześwietlenia."""
    clip_clicked = Signal()

    def __init__(self, height=96, clip_marks=False):
        super().__init__()
        self.setFixedHeight(height)
        self.hist = None
        self.clip_marks = clip_marks
        self.clip_on = False
        self.lo = self.hi = 0.0
        if clip_marks:
            self.setCursor(Qt.PointingHandCursor)
            self.setToolTip("Trójkąty w rogach: lewy – za ciemne (czysta czerń), prawy – prześwietlone.\n"
                            "Świecą, gdy problem jest na zdjęciu. Kliknij, aby pokazać te miejsca (klawisz J).")

    def set_clip_view(self, on):
        self.clip_on = on
        self.update()

    def mousePressEvent(self, e):
        if self.clip_marks and e.button() == Qt.LeftButton:
            self.clip_clicked.emit()

    def set_image(self, a):
        if a is None:
            self.hist = None
            self.update()
            return
        step = max(1, int(np.sqrt(a.shape[0] * a.shape[1] / 250000)))
        raw = a[::step, ::step].reshape(-1, 3)
        self.hi = float(np.mean(raw.max(axis=1) >= 0.998))
        self.lo = float(np.mean(raw.max(axis=1) <= 0.002))
        s = np.clip(raw, 0, 1)
        lum = 0.2126 * s[:, 0] + 0.7152 * s[:, 1] + 0.0722 * s[:, 2]
        hs = []
        k = np.array([1, 4, 6, 4, 1], np.float32)
        k /= k.sum()
        for ch in (s[:, 0], s[:, 1], s[:, 2], lum):
            h = np.histogram(ch, bins=256, range=(0, 1))[0].astype(np.float32)
            h = np.convolve(np.convolve(h, k, mode="same"), k, mode="same")  # wygładzenie
            hs.append(h)
        m = max(float(np.percentile(np.concatenate(hs), 99.7)), 1.0)
        self.hist = [np.sqrt(np.clip(h / m, 0, 1)) for h in hs]
        self.update()

    def _path(self, h, w, H):
        from PySide6.QtGui import QPainterPath
        path = QPainterPath()
        path.moveTo(0, H)
        n = len(h)
        for i in range(n):
            path.lineTo(i * (w - 1) / (n - 1), H - 2 - h[i] * (H - 6))
        path.lineTo(w - 1, H)
        path.closeSubpath()
        return path

    def paintEvent(self, e):
        pt = QPainter(self)
        pt.setRenderHint(QPainter.Antialiasing)
        w, H = self.width(), self.height()
        pt.fillRect(self.rect(), QColor("#15181c"))
        pt.setPen(QColor(255, 255, 255, 22))
        for q in (0.25, 0.5, 0.75):
            pt.drawLine(int(w * q), 0, int(w * q), H)
        if not self.hist:
            return
        pt.setPen(Qt.NoPen)
        pt.setCompositionMode(QPainter.CompositionMode_Plus)  # nakładające się kanały dają szarość
        fills = [QColor(92, 22, 22), QColor(22, 88, 30), QColor(26, 40, 108)]
        for c in range(3):
            pt.setBrush(fills[c])
            pt.drawPath(self._path(self.hist[c], w, H))
        pt.setCompositionMode(QPainter.CompositionMode_SourceOver)
        lines = [QColor(255, 105, 105, 210), QColor(105, 225, 135, 210), QColor(120, 160, 255, 220)]
        pt.setBrush(Qt.NoBrush)
        for c in range(3):
            pen = pt.pen()
            pen.setColor(lines[c])
            pen.setWidthF(1.1)
            pt.setPen(pen)
            pt.drawPath(self._path(self.hist[c], w, H))
        if self.clip_marks:
            self._clip_mark(pt, 4, self.lo, QColor(90, 150, 255), left=True)
            self._clip_mark(pt, w - 4, self.hi, QColor(255, 80, 80), left=False)

    def _clip_mark(self, pt, x, frac, col, left):
        from PySide6.QtGui import QPolygonF
        from PySide6.QtCore import QPointF
        lit = frac > 0.0005  # ponad 0,05% zdjęcia
        d = 11
        poly = QPolygonF([QPointF(x, 3), QPointF(x + (d if left else -d), 3), QPointF(x, 3 + d)])
        pt.setPen(QColor(255, 255, 255, 230) if self.clip_on else QColor(255, 255, 255, 60))
        pt.setBrush(col if lit else QColor(70, 76, 84))
        pt.drawPolygon(poly)


class CurveWidget(QWidget):
    """Krzywa tonalna jak w Lightroomie: klik dodaje punkt, przeciąganie przesuwa,
    prawy przycisk / podwójny klik na punkcie usuwa go, podwójny klik w puste miejsce – prosta linia."""
    changed = Signal(str, object)
    COLORS = {"curve_rgb": "#e3e7eb", "curve_r": "#ff6b6b", "curve_g": "#5fd47a", "curve_b": "#6f9bff"}

    def __init__(self):
        super().__init__()
        self.setMinimumHeight(220)
        self.setMouseTracking(True)
        self.key = "curve_rgb"
        self.curves = {k: None for k in self.COLORS}
        self.drag = None
        self.hist = None

    def set_curves(self, params):
        for k in self.COLORS:
            v = params.get(k)
            self.curves[k] = [list(p) for p in v] if v else None
        self.update()

    def pts(self):
        return self.curves[self.key] or [[0.0, 0.0], [1.0, 1.0]]

    def _rect(self):
        m = 8
        side = min(self.width() - 2 * m, self.height() - 2 * m)
        return m + (self.width() - 2 * m - side) / 2, m, side

    def to_px(self, x, y):
        ox, oy, sd = self._rect()
        return ox + x * sd, oy + (1 - y) * sd

    def to_val(self, px, py):
        ox, oy, sd = self._rect()
        return min(1, max(0, (px - ox) / sd)), min(1, max(0, 1 - (py - oy) / sd))

    def hit(self, pos):
        for i, (x, y) in enumerate(self.pts()):
            px, py = self.to_px(x, y)
            if abs(px - pos.x()) < 9 and abs(py - pos.y()) < 9:
                return i
        return None

    def emit_curve(self):
        pts = sorted(self.pts())
        self.curves[self.key] = None if is_identity_curve(pts) else [[round(x, 4), round(y, 4)] for x, y in pts]
        self.changed.emit(self.key, self.curves[self.key])
        self.update()

    def mousePressEvent(self, e):
        i = self.hit(e.position())
        pts = [list(p) for p in self.pts()]
        if e.button() == Qt.RightButton:
            if i is not None and 0 < i < len(pts) - 1:
                del pts[i]
                self.curves[self.key] = pts
                self.emit_curve()
            return
        if i is None:
            x, y = self.to_val(e.position().x(), e.position().y())
            if any(abs(x - px) < 0.03 for px, _ in pts):
                return
            pts.append([x, float(np.interp(x, np.linspace(0, 1, 1024), curve_lut(pts)))])
            pts.sort()
            i = next(k for k, p in enumerate(pts) if p[0] == x)
        self.curves[self.key] = pts
        self.drag = i
        self.update()

    def mouseMoveEvent(self, e):
        if self.drag is None:
            self.setCursor(Qt.PointingHandCursor if self.hit(e.position()) is not None else Qt.CrossCursor)
            return
        pts = [list(p) for p in self.pts()]
        x, y = self.to_val(e.position().x(), e.position().y())
        i = self.drag
        lo = pts[i - 1][0] + 0.01 if i > 0 else 0.0
        hi = pts[i + 1][0] - 0.01 if i < len(pts) - 1 else 1.0
        pts[i] = [min(hi, max(lo, x)), y]
        self.curves[self.key] = pts
        self.emit_curve()

    def mouseReleaseEvent(self, e):
        self.drag = None

    def mouseDoubleClickEvent(self, e):
        i = self.hit(e.position())
        pts = [list(p) for p in self.pts()]
        if i is not None and 0 < i < len(pts) - 1:
            del pts[i]
            self.curves[self.key] = pts
        elif i is None:
            self.curves[self.key] = None
        self.drag = None
        self.emit_curve()

    def paintEvent(self, e):
        pt = QPainter(self)
        pt.setRenderHint(QPainter.Antialiasing)
        ox, oy, sd = self._rect()
        pt.fillRect(int(ox), int(oy), int(sd), int(sd), QColor("#15181c"))
        pt.setPen(QColor(255, 255, 255, 25))
        for q in (0.25, 0.5, 0.75):
            pt.drawLine(int(ox + q * sd), int(oy), int(ox + q * sd), int(oy + sd))
            pt.drawLine(int(ox), int(oy + q * sd), int(ox + sd), int(oy + q * sd))
        pt.setPen(QColor(255, 255, 255, 45))
        pt.drawLine(int(ox), int(oy + sd), int(ox + sd), int(oy))
        from PySide6.QtGui import QPainterPath, QPen
        for k, col in self.COLORS.items():  # inne kanały blado w tle
            if k == self.key or not self.curves[k]:
                continue
            self._draw(pt, self.curves[k], QColor(col), 70, 1.2)
        self._draw(pt, self.pts(), QColor(self.COLORS[self.key]), 255, 2.0)
        pt.setPen(QPen(QColor("#ffffff"), 1.5))
        for x, y in self.pts():
            px, py = self.to_px(x, y)
            pt.setBrush(QColor(self.COLORS[self.key]))
            pt.drawEllipse(int(px - 5), int(py - 5), 10, 10)

    def _draw(self, pt, pts, col, alpha, width):
        from PySide6.QtGui import QPainterPath, QPen
        lut = curve_lut(pts, 256)
        path = QPainterPath()
        for i, y in enumerate(lut):
            px, py = self.to_px(i / 255, min(1, max(0, float(y))))
            path.lineTo(px, py) if i else path.moveTo(px, py)
        col.setAlpha(alpha)
        pt.setPen(QPen(col, width))
        pt.setBrush(Qt.NoBrush)
        pt.drawPath(path)


class ColorWheel(QWidget):
    """Koło kolorów do color gradingu: kierunek = odcień, odległość od środka = siła.
    Podwójny klik – wyzerowanie."""
    changed = Signal(int, int)

    def __init__(self, title):
        super().__init__()
        self.title = title
        self.h, self.s = 0, 0
        self.setFixedSize(124, 142)
        self.setCursor(Qt.CrossCursor)
        self.setToolTip(f"{title}: przeciągnij od środka w stronę koloru. Podwójny klik – bez koloru.")
        self._img = None

    def set_value(self, h, s):
        self.h, self.s = int(h), int(s)
        self.update()

    def _geo(self):
        r = 54
        return 62, 62, r

    def _wheel(self):
        if self._img is None:
            cx, cy, r = self._geo()
            sz = 2 * r + 1
            yy, xx = np.mgrid[0:sz, 0:sz].astype(np.float32) - r
            rad = np.sqrt(xx ** 2 + yy ** 2) / r
            ang = (np.degrees(np.arctan2(-yy, xx)) + 360) % 360
            hsv = np.dstack([ang, np.clip(rad, 0, 1) * 0.85, np.full_like(ang, 0.78)]).astype(np.float32)
            rgb = cv2.cvtColor(hsv, cv2.COLOR_HSV2RGB) if cv2 is not None else np.dstack([hsv[..., 2]] * 3)
            alpha = np.clip((1.0 - rad) * r + 0.5, 0, 1)
            rgba = np.dstack([rgb, alpha])
            arr = (rgba * 255).astype(np.uint8)
            self._arr = np.ascontiguousarray(arr)
            self._img = QImage(self._arr.data, sz, sz, sz * 4, QImage.Format_RGBA8888)
        return self._img

    def _set_from(self, pos):
        cx, cy, r = self._geo()
        dx, dy = pos.x() - cx, cy - pos.y()
        d = min(1.0, (dx * dx + dy * dy) ** 0.5 / r)
        self.h = int(round((np.degrees(np.arctan2(dy, dx)) + 360) % 360))
        self.s = int(round(d * 100))
        self.changed.emit(self.h, self.s)
        self.update()

    def mousePressEvent(self, e):
        if e.button() == Qt.LeftButton:
            self._set_from(e.position())

    def mouseMoveEvent(self, e):
        if e.buttons() & Qt.LeftButton:
            self._set_from(e.position())

    def mouseDoubleClickEvent(self, e):
        self.h, self.s = 0, 0
        self.changed.emit(0, 0)
        self.update()

    def paintEvent(self, e):
        pt = QPainter(self)
        pt.setRenderHint(QPainter.Antialiasing)
        cx, cy, r = self._geo()
        pt.drawImage(cx - r, cy - r, self._wheel())
        pt.setPen(QColor(255, 255, 255, 60))
        pt.drawLine(cx - 4, cy, cx + 4, cy)
        pt.drawLine(cx, cy - 4, cx, cy + 4)
        ang = np.radians(self.h)
        px, py = cx + np.cos(ang) * r * self.s / 100, cy - np.sin(ang) * r * self.s / 100
        pt.setPen(QColor("#ffffff"))
        pt.setBrush(QColor(0, 0, 0, 90))
        pt.drawEllipse(int(px - 6), int(py - 6), 12, 12)
        pt.setPen(QColor("#cfd5dc"))
        txt = f"{self.title}" + (f"  {self.s}" if self.s else "")
        pt.drawText(0, 2 * r + 12, 124, 16, Qt.AlignCenter, txt)


class ResetSlider(QSlider):
    def __init__(self, *a):
        super().__init__(*a)
        self.default = 0

    def mouseDoubleClickEvent(self, e):
        self.setValue(self.default)


FACE_MODEL_URL = ("https://media.githubusercontent.com/media/opencv/opencv_zoo/main/models/"
                  "face_detection_yunet/face_detection_yunet_2023mar.onnx")
FACE_MODEL_SHA = "8f2383e4dd3cfbb4553ea8718107fc0423210dc964f9f4280604804ed2552fa4"


def ensure_face_model(parent):
    """Model do wykrywania twarzy (230 KB) – pobierany raz, przy pierwszym użyciu."""
    path = CFG_DIR / "modele" / "twarze_yunet.onnx"
    if path.exists():
        return str(path)
    import urllib.request
    try:
        QApplication.setOverrideCursor(Qt.WaitCursor)
        req = urllib.request.Request(FACE_MODEL_URL, headers={"User-Agent": "PrzegladarkaZdjec"})
        with urllib.request.urlopen(req, timeout=30) as r:
            data = r.read()
        if hashlib.sha256(data).hexdigest() != FACE_MODEL_SHA:
            raise IOError("pobrany plik jest uszkodzony")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        return str(path)
    except Exception as e:
        QMessageBox.warning(parent, APP_NAME, "Nie udało się pobrać modelu do wykrywania twarzy "
                                              f"(potrzebny internet przy pierwszym użyciu):\n{e}")
        return None
    finally:
        QApplication.restoreOverrideCursor()


def detect_faces(model, a):
    """a: obraz float RGB -> lista prostokątów (x, y, w, h) 0..1"""
    img = (np.clip(a, 0, 1) * 255).astype(np.uint8)[:, :, ::-1]
    h, w = img.shape[:2]
    f = min(1.0, 1400 / max(h, w))
    if f < 1:
        img = cv2.resize(img, (int(w * f), int(h * f)), interpolation=cv2.INTER_AREA)
    ih, iw = img.shape[:2]
    det = cv2.FaceDetectorYN.create(model, "", (iw, ih), 0.72, 0.3, 5000)
    det.setInputSize((iw, ih))
    res = det.detect(np.ascontiguousarray(img))[1]
    out = []
    if res is not None:
        for r in res:
            x, y, bw, bh = [float(v) for v in r[:4]]
            ex, ey = bw * 0.2, bh * 0.25
            out.append(((x - ex) / iw, (y - ey) / ih, (bw + 2 * ex) / iw, (bh + 2 * ey) / ih))
    return out


class PreviewLabel(QLabel):
    """Podgląd w edytorze: rysowanie obszarów do zamazania i linie filtra połówkowego."""

    def __init__(self, editor):
        super().__init__(alignment=Qt.AlignCenter)
        self.ed = editor
        self.draw_mode = False
        self.crop_mode = False
        self._start = None
        self._cur = None
        self._cdrag = None
        self._ccorner = None
        self.grad_until = 0
        self.setMouseTracking(True)

    # ----- kadrowanie
    def crop(self):
        return list(self.ed.params.get("crop") or [0.0, 0.0, 1.0, 1.0])

    def crop_px(self):
        r = self.img_rect()
        if not r:
            return None
        c = self.crop()
        return r[0] + c[0] * r[2], r[1] + c[1] * r[3], c[2] * r[2], c[3] * r[3]

    def ccorner_at(self, pos):
        b = self.crop_px()
        if not b:
            return None
        x, y, w, h = b
        for i, (cx, cy) in enumerate(((x, y), (x + w, y), (x, y + h), (x + w, y + h))):
            if abs(pos.x() - cx) < 12 and abs(pos.y() - cy) < 12:
                return i
        return None

    def set_crop(self, c):
        x, y, w, h = c
        w, h = min(max(w, 0.02), 1.0), min(max(h, 0.02), 1.0)
        x, y = min(max(x, 0.0), 1 - w), min(max(y, 0.0), 1 - h)
        full = w > 0.999 and h > 0.999
        self.ed.params["crop"] = None if full else [round(x, 5), round(y, 5), round(w, 5), round(h, 5)]
        self.ed.crop_moved()
        self.update()

    def norm_aspect(self):
        """Proporcje kadru w jednostkach 0..1 (szer./wys.) albo None = dowolne."""
        r = self.ed.crop_ratio()
        if not r:
            return None
        fw, fh = self.ed.full_dims()
        return r * fh / fw

    def img_rect(self):
        pm = self.pixmap()
        if pm is None or pm.isNull():
            return None
        pw, ph = pm.width(), pm.height()
        return (self.width() - pw) / 2, (self.height() - ph) / 2, pw, ph

    def to_norm(self, pos):
        r = self.img_rect()
        if not r:
            return None
        return (min(max((pos.x() - r[0]) / r[2], 0), 1), min(max((pos.y() - r[1]) / r[3], 0), 1))

    def area_at(self, n):
        for i, ar in enumerate(self.ed.params.get("areas", [])):
            if ar["x"] <= n[0] <= ar["x"] + ar["w"] and ar["y"] <= n[1] <= ar["y"] + ar["h"]:
                return i
        return None

    def mousePressEvent(self, e):
        if self.crop_mode:
            n = self.to_norm(e.position())
            if n is None:
                return
            self._ccorner = self.ccorner_at(e.position())
            c = self.crop()
            inside = c[0] <= n[0] <= c[0] + c[2] and c[1] <= n[1] <= c[1] + c[3]
            if self._ccorner is None and not inside:  # nowa ramka od tego punktu
                self._ccorner = 3
                self.set_crop([n[0], n[1], 0.02, 0.02])
            self._cdrag = n
            return
        if not self.draw_mode:
            return super().mousePressEvent(e)
        n = self.to_norm(e.position())
        if n is None:
            return
        i = self.area_at(n)
        if i is not None:  # klik w obszar = usuń
            areas = list(self.ed.params.get("areas", []))
            del areas[i]
            self.ed.change(areas=areas)
            return
        self._start = self._cur = n

    def mouseMoveEvent(self, e):
        if self.crop_mode:
            n = self.to_norm(e.position())
            if self._cdrag is None:
                cc = self.ccorner_at(e.position())
                self.setCursor(Qt.SizeFDiagCursor if cc in (0, 3) else Qt.SizeBDiagCursor if cc in (1, 2)
                               else Qt.OpenHandCursor)
                return
            if n is None:
                return
            x, y, w, h = self.crop()
            if self._ccorner is None:  # przesuwanie
                dx, dy = n[0] - self._cdrag[0], n[1] - self._cdrag[1]
                self._cdrag = n
                self.set_crop([x + dx, y + dy, w, h])
                return
            ax = x + w if self._ccorner in (0, 2) else x
            ay = y + h if self._ccorner in (0, 1) else y
            nw, nh = max(abs(n[0] - ax), 0.02), max(abs(n[1] - ay), 0.02)
            a = self.norm_aspect()
            if a:
                if nw / nh > a:
                    nw = nh * a
                else:
                    nh = nw / a
                if nw > 1:
                    nw, nh = 1.0, 1.0 / a
                if nh > 1:
                    nh, nw = 1.0, a
            nx = ax - nw if self._ccorner in (0, 2) else ax
            ny = ay - nh if self._ccorner in (0, 1) else ay
            self.set_crop([nx, ny, nw, nh])
            return
        if self.draw_mode:
            n = self.to_norm(e.position())
            self.setCursor(Qt.PointingHandCursor if (n and self.area_at(n) is not None and self._start is None)
                           else Qt.CrossCursor)
            if self._start is not None:
                self._cur = n
                self.update()
        else:
            self.setCursor(Qt.ArrowCursor)

    def mouseReleaseEvent(self, e):
        if self.crop_mode:
            self._cdrag = None
            self._ccorner = None
            self.ed.changed()
            return
        if self._start is not None and self._cur is not None:
            (x0, y0), (x1, y1) = self._start, self._cur
            if abs(x1 - x0) > 0.01 and abs(y1 - y0) > 0.01:
                areas = list(self.ed.params.get("areas", []))
                areas.append({"x": min(x0, x1), "y": min(y0, y1), "w": abs(x1 - x0), "h": abs(y1 - y0),
                              "shape": self.ed.area_shape(), "mode": self.ed.area_mode()})
                self.ed.change(areas=areas)
        self._start = self._cur = None
        self.update()

    def paintEvent(self, e):
        super().paintEvent(e)
        r = self.img_rect()
        if not r or self.ed.showing_before:
            return
        rx, ry, rw, rh = r
        pt = QPainter(self)
        pt.setRenderHint(QPainter.Antialiasing)
        pen = pt.pen()
        if self.crop_mode:
            x, y, w, h = self.crop_px()
            from PySide6.QtGui import QRegion
            outer = QRegion(round(rx), round(ry), round(rw), round(rh))
            inner = QRegion(round(x), round(y), round(w), round(h))
            pt.setClipRegion(outer.subtracted(inner))
            pt.fillRect(self.rect(), QColor(0, 0, 0, 150))  # przyciemnienie poza kadrem, bez szczelin
            pt.setClipping(False)
            pen.setColor(QColor("#ffffff"))
            pen.setWidth(2)
            pt.setPen(pen)
            pt.drawRect(int(x), int(y), int(w), int(h))
            pt.setBrush(QColor("#ffffff"))
            for cx, cy in ((x, y), (x + w, y), (x, y + h), (x + w, y + h)):
                pt.drawRect(int(cx) - 5, int(cy) - 5, 10, 10)
            pt.setBrush(Qt.NoBrush)
            pen.setWidth(1)
            pen.setColor(QColor(255, 255, 255, 90))
            pt.setPen(pen)
            for k in (1, 2):
                pt.drawLine(int(x + w * k / 3), int(y), int(x + w * k / 3), int(y + h))
                pt.drawLine(int(x), int(y + h * k / 3), int(x + w), int(y + h * k / 3))
            fw, fh = self.ed.full_dims()
            c = self.crop()
            pt.setPen(QColor("#ffffff"))
            pt.drawText(int(x) + 6, int(y + h) - 8, f"{round(c[2] * fw)} × {round(c[3] * fh)} px")
        if self.draw_mode:
            for ar in self.ed.params.get("areas", []):
                pen.setColor(QColor("#ffd54a"))
                pen.setWidth(2)
                pen.setStyle(Qt.DashLine)
                pt.setPen(pen)
                x, y, w, h = rx + ar["x"] * rw, ry + ar["y"] * rh, ar["w"] * rw, ar["h"] * rh
                if ar.get("shape") == "e":
                    pt.drawEllipse(int(x), int(y), int(w), int(h))
                else:
                    pt.drawRect(int(x), int(y), int(w), int(h))
            if self._start and self._cur:
                pen.setColor(QColor("#ffffff"))
                pen.setStyle(Qt.SolidLine)
                pt.setPen(pen)
                (x0, y0), (x1, y1) = self._start, self._cur
                x, y = rx + min(x0, x1) * rw, ry + min(y0, y1) * rh
                w, h = abs(x1 - x0) * rw, abs(y1 - y0) * rh
                if self.ed.area_shape() == "e":
                    pt.drawEllipse(int(x), int(y), int(w), int(h))
                else:
                    pt.drawRect(int(x), int(y), int(w), int(h))
        import time as _t
        if _t.time() < self.grad_until:
            P = {**EDIT_DEFAULTS, **self.ed.params}
            ang = np.deg2rad(float(P["grad_angle"]))
            tn, cs = float(np.tan(ang)), float(np.cos(ang))
            for off, style, col in ((0, Qt.SolidLine, "#ffffff"), (-1, Qt.DashLine, "#ffd54a"),
                                    (1, Qt.DashLine, "#ffd54a")):
                pen.setColor(QColor(col))
                pen.setWidth(2)
                pen.setStyle(style)
                pt.setPen(pen)
                dy = off * (P["grad_soft"] / 100.0 * rh) / 2 / cs
                y0 = ry + P["grad_pos"] / 100.0 * rh + (-rw / 2) * tn + dy
                y1 = ry + P["grad_pos"] / 100.0 * rh + (rw / 2) * tn + dy
                pt.drawLine(int(rx), int(y0), int(rx + rw), int(y1))
        pt.end()


CROP_RATIOS = [("Dowolne proporcje", None), ("Jak oryginał", "orig"), ("Wg wpisanych wymiarów", "px"),
               ("1:1 (kwadrat)", 1.0), ("3:2", 1.5), ("2:3", 2 / 3), ("4:3", 4 / 3), ("3:4", 0.75),
               ("16:9", 16 / 9), ("9:16", 9 / 16), ("4:5", 0.8), ("5:4", 1.25)]


# ---------------------------------------------------------------- okno edytora
class EditorDialog(QDialog):
    rendered = Signal(int, QImage, object)
    base_ready = Signal(int, object, int)

    def __init__(self, win, photos, idx=0):
        super().__init__(win)
        self.win = win
        self.photos = [p for p in photos if p.kind in ("img", "raw")]
        self.idx = min(idx, max(len(self.photos) - 1, 0))
        self.setWindowTitle("Edycja zdjęcia")
        self.resize(1400, 880)
        self.base = None
        self.full_side = None
        self.gen = 0
        self.params = {}
        self.undo, self.redo = [], []
        self.showing_before = False
        lay = QHBoxLayout(self)
        left = QVBoxLayout()
        top = QHBoxLayout()
        self.b_before = QPushButton("Przed / po (przytrzymaj)")
        self.b_undo = QPushButton("↶ Cofnij")
        self.b_redo = QPushButton("↷ Ponów")
        self.b_reset = QPushButton("Resetuj wszystko")
        self.b_auto = QPushButton("✨ Auto")
        self.c_clip = QCheckBox("Przepalenia (J)")  # sterowane z histogramu (trójkąty w rogach) i klawiszem J
        self.c_clip.hide()
        for b in (self.b_auto, self.b_undo, self.b_redo, self.b_reset):  # zmiany w zdjęciu
            top.addWidget(b)
        top.addStretch(1)
        self.status = QLabel()
        self.status.setStyleSheet("color:#8a95a1;")
        top.addWidget(self.status)
        top.addSpacing(12)
        top.addWidget(self.b_before)  # tylko oglądanie
        left.addLayout(top)
        self.view = PreviewLabel(self)
        self.view.setMinimumSize(600, 400)
        self.view.setStyleSheet("background:#121417;")
        left.addWidget(self.view, 1)
        nav = QHBoxLayout()
        self.b_prev = QPushButton("◀ Poprzednie")
        self.b_next = QPushButton("Następne ▶")
        self.name = QLabel()
        nav.addWidget(self.b_prev)
        nav.addWidget(self.name, 1, Qt.AlignCenter)
        nav.addWidget(self.b_next)
        left.addLayout(nav)
        lay.addLayout(left, 1)

        panel = QWidget()
        pl = QVBoxLayout(panel)
        pl.setContentsMargins(6, 0, 6, 0)
        self.histo = Histogram(clip_marks=True)
        self.histo.clip_clicked.connect(lambda: self.c_clip.toggle())
        pl.addWidget(self.histo)
        quick = QHBoxLayout()
        b_l = QPushButton("⟲ 90°")
        b_r = QPushButton("⟳ 90°")
        b_f = QPushButton("⇋ Odbij")
        self.c_bw = QCheckBox("Czarno-białe")
        for b in (b_l, b_r, b_f):
            quick.addWidget(b)
        quick.addWidget(self.c_bw)
        pl.addLayout(quick)
        # --- kadrowanie
        kr = QHBoxLayout()
        self.b_crop = QPushButton("✂ Kadruj")
        self.b_crop.setCheckable(True)
        self.crop_ratio_box = QComboBox()
        self.crop_ratio_box.addItems([n for n, _ in CROP_RATIOS])
        self.b_crop_rot = QPushButton("⟳")
        self.b_crop_rot.setToolTip("Zamień pion / poziom")
        self.b_crop_rot.setFixedWidth(30)
        self.b_crop_x = QPushButton("Usuń")
        self.b_crop_x.setToolTip("Usuń kadr (całe zdjęcie)")
        kr.addWidget(self.b_crop)
        kr.addWidget(self.crop_ratio_box, 1)
        kr.addWidget(self.b_crop_rot)
        kr.addWidget(self.b_crop_x)
        pl.addLayout(kr)
        kr2 = QHBoxLayout()
        self.crop_w = QLineEdit()
        self.crop_h = QLineEdit()
        for b in (self.crop_w, self.crop_h):
            b.setFixedWidth(70)
        kr2.addWidget(QLabel("Wymiary kadru:"))
        kr2.addWidget(self.crop_w)
        kr2.addWidget(QLabel("×"))
        kr2.addWidget(self.crop_h)
        kr2.addWidget(QLabel("px"))
        kr2.addStretch(1)
        pl.addLayout(kr2)
        rr = QHBoxLayout()
        self.raw_lab = QLabel("Profil RAW:")
        rr.addWidget(self.raw_lab)
        self.raw_box = QComboBox()
        self.raw_box.addItems([n for n, _ in RAW_PROFILES])
        self.raw_box.setToolTip("Jak w aparacie – jasność i kontrast jak w JPG z Fujifilma (noc zostaje nocą).\n"
                                "Neutralny – surowy obraz z automatycznym rozjaśnieniem, jak dawniej.\n"
                                "Automatycznie – „Jak w aparacie” dla Fujifilma, neutralny dla innych aparatów.")
        self.raw_box.activated.connect(self.raw_profile_changed)
        rr.addWidget(self.raw_box, 1)
        pl.addLayout(rr)
        st = QHBoxLayout()
        self.style_box = QComboBox()
        self.style_box.setMinimumWidth(170)
        st.addWidget(QLabel("Styl:"))
        st.addWidget(self.style_box, 1)
        pl.addLayout(st)
        st2 = QHBoxLayout()
        b_save_style = QPushButton("Zapisz jako styl…")
        b_import = QPushButton("Wczytaj LUT / Lightroom…")
        st2.addWidget(b_save_style)
        st2.addWidget(b_import)
        pl.addLayout(st2)
        self.lut_row = QHBoxLayout()
        self.lut_lab = QLabel()
        self.lut_lab.setStyleSheet("color:#8a95a1;")
        self.lut_str = ResetSlider(Qt.Horizontal)
        self.lut_str.setRange(0, 100)
        self.lut_str.default = 100
        self.lut_off = QPushButton("✕")
        self.lut_off.setFixedWidth(28)
        self.lut_row.addWidget(self.lut_lab)
        self.lut_row.addWidget(self.lut_str, 1)
        self.lut_row.addWidget(self.lut_off)
        pl.addLayout(self.lut_row)

        self.sliders = {}
        for group, items in SLIDERS:
            lab = QLabel(f"<b>{group}</b>")
            lab.setStyleSheet("padding-top:8px;")
            pl.addWidget(lab)
            for key, title, lo, hi, scale in items:
                row = QHBoxLayout()
                tl = QLabel(title)
                tl.setMinimumWidth(120)
                sl = ResetSlider(Qt.Horizontal)
                sl.setRange(lo, hi)
                sl.default = int(round(EDIT_DEFAULTS[key] * scale))
                val = QLabel("0")
                val.setFixedWidth(42)
                val.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
                row.addWidget(tl)
                row.addWidget(sl, 1)
                row.addWidget(val)
                pl.addLayout(row)
                self.sliders[key] = (sl, val, scale)
                sl.valueChanged.connect(lambda v, k=key: self.slider_changed(k, v))
        # --- krzywa tonalna
        lab = QLabel("<b>Krzywa tonalna</b>")
        lab.setStyleSheet("padding-top:8px;")
        pl.addWidget(lab)
        cr = QHBoxLayout()
        self.curve_btns = {}
        for k, title in (("curve_rgb", "Jasność"), ("curve_r", "R"), ("curve_g", "G"), ("curve_b", "B")):
            b = QPushButton(title)
            b.setCheckable(True)
            b.setStyleSheet(f"QPushButton:checked{{border:1px solid {CurveWidget.COLORS[k]};}}")
            b.clicked.connect(lambda _=False, k=k: self.pick_curve(k))
            cr.addWidget(b)
            self.curve_btns[k] = b
        self.b_curve_reset = QPushButton("Prosta")
        self.b_curve_reset.setToolTip("Wyzeruj tę krzywą")
        self.b_curve_reset.clicked.connect(self.reset_curve)
        cr.addStretch(1)
        cr.addWidget(self.b_curve_reset)
        pl.addLayout(cr)
        self.curve = CurveWidget()
        self.curve.changed.connect(self.curve_changed)
        pl.addWidget(self.curve)
        hint = QLabel("Klik – dodaj punkt, przeciągnij – zmień. Prawy klik na punkcie – usuń. "
                      "Typowe „S” = więcej kontrastu.")
        hint.setWordWrap(True)
        hint.setStyleSheet("color:#8a95a1;font-size:11px;")
        pl.addWidget(hint)
        # --- osobne kolory
        lab = QLabel("<b>Osobne kolory</b>")
        lab.setStyleSheet("padding-top:8px;")
        pl.addWidget(lab)
        crow = QHBoxLayout()
        self.hsl_btns = {}
        self.hsl_cur = "blue"
        for key, name, _c, col in HSL_COLORS:
            b = QPushButton()
            b.setCheckable(True)
            b.setFixedSize(30, 24)
            b.setToolTip(name)
            b.setStyleSheet(f"QPushButton{{background:{col};border:2px solid transparent;border-radius:5px;}}"
                            f"QPushButton:checked{{border:2px solid #ffffff;}}")
            b.clicked.connect(lambda _=False, k=key: self.pick_color(k))
            crow.addWidget(b)
            self.hsl_btns[key] = b
        pl.addLayout(crow)
        self.hsl_name = QLabel()
        self.hsl_name.setStyleSheet("color:#8a95a1;")
        pl.addWidget(self.hsl_name)
        self.hsl_sl = {}
        for x, title in (("h", "Odcień"), ("s", "Nasycenie"), ("l", "Jasność")):
            row = QHBoxLayout()
            tl = QLabel(title)
            tl.setMinimumWidth(120)
            sl = ResetSlider(Qt.Horizontal)
            sl.setRange(-100, 100)
            val = QLabel("0")
            val.setFixedWidth(42)
            val.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
            row.addWidget(tl)
            row.addWidget(sl, 1)
            row.addWidget(val)
            pl.addLayout(row)
            self.hsl_sl[x] = (sl, val)
            sl.valueChanged.connect(lambda v, x=x: self.hsl_changed(x, v))
        # --- color grading
        lab = QLabel("<b>Color grading (klimat zdjęcia)</b>")
        lab.setStyleSheet("padding-top:8px;")
        pl.addWidget(lab)
        wr = QHBoxLayout()
        self.wheels = {}
        for pre, title in (("sh", "Cienie"), ("mid", "Półtony"), ("hi", "Światła")):
            wh = ColorWheel(title)
            wh.changed.connect(lambda h, s_, pre=pre: self.wheel_changed(pre, h, s_))
            wr.addWidget(wh)
            self.wheels[pre] = wh
        pl.addLayout(wr)
        row = QHBoxLayout()
        tl = QLabel("Balans")
        tl.setMinimumWidth(120)
        tl.setToolTip("W prawo – zabarwienie świateł obejmuje więcej zdjęcia, w lewo – cieni.")
        self.cg_bal = ResetSlider(Qt.Horizontal)
        self.cg_bal.setRange(-100, 100)
        self.cg_bal_val = QLabel("0")
        self.cg_bal_val.setFixedWidth(42)
        self.cg_bal_val.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        self.cg_bal.valueChanged.connect(self.cg_bal_changed)
        row.addWidget(tl)
        row.addWidget(self.cg_bal, 1)
        row.addWidget(self.cg_bal_val)
        pl.addLayout(row)
        hint = QLabel("Np. ciepłe światła + chłodne cienie = „filmowy” wygląd. Podwójny klik na kole – bez koloru.")
        hint.setWordWrap(True)
        hint.setStyleSheet("color:#8a95a1;font-size:11px;")
        pl.addWidget(hint)
        # --- zamazywanie
        lab = QLabel("<b>Zamazywanie (twarze, tablice…)</b>")
        lab.setStyleSheet("padding-top:8px;")
        pl.addWidget(lab)
        zr = QHBoxLayout()
        self.b_draw = QPushButton("▢ Zaznacz obszar")
        self.b_draw.setCheckable(True)
        self.shape_box = QComboBox()
        self.shape_box.addItems(["Elipsa", "Prostokąt"])
        self.mode_box = QComboBox()
        self.mode_box.addItems(["Rozmycie", "Pikseloza"])
        zr.addWidget(self.b_draw)
        zr.addWidget(self.shape_box)
        zr.addWidget(self.mode_box)
        pl.addLayout(zr)
        zr2 = QHBoxLayout()
        self.b_faces = QPushButton("🙂 Znajdź twarze")
        self.b_clear_areas = QPushButton("Usuń zamazania")
        zr2.addWidget(self.b_faces)
        zr2.addWidget(self.b_clear_areas)
        pl.addLayout(zr2)
        self.areas_lab = QLabel()
        self.areas_lab.setWordWrap(True)
        self.areas_lab.setStyleSheet("color:#8a95a1;font-size:11px;")
        pl.addWidget(self.areas_lab)
        hint = QLabel("Dwuklik na suwaku = wartość domyślna. Oryginał zdjęcia nie jest zmieniany.")
        hint.setWordWrap(True)
        hint.setStyleSheet("color:#8a95a1;font-size:11px;padding-top:6px;")
        pl.addWidget(hint)
        cp = QHBoxLayout()
        b_copy = QPushButton("Kopiuj ustawienia")
        self.b_paste = QPushButton("Wklej")
        cp.addWidget(b_copy)
        cp.addWidget(self.b_paste)
        pl.addLayout(cp)
        self.b_all = QPushButton("Zastosuj do wszystkich otwartych")
        pl.addWidget(self.b_all)
        pl.addStretch(1)
        bl = QHBoxLayout()
        b_exp = QPushButton("⇪ Eksport…")
        b_done = QPushButton("Gotowe")
        b_done.setStyleSheet("font-weight:bold;padding:8px 18px;")
        bl.addWidget(b_exp)
        bl.addStretch(1)
        bl.addWidget(b_done)
        pl.addLayout(bl)
        scroll = QScrollArea()
        scroll.setWidget(panel)
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        scroll.setFixedWidth(440)
        lay.addWidget(scroll)

        self.timer = QTimer(self, singleShot=True, interval=0)
        self.timer.timeout.connect(lambda: self.render(fast=True))
        self.sharp_timer = QTimer(self, singleShot=True, interval=220)
        self.sharp_timer.timeout.connect(lambda: self.render(fast=False))
        self.busy = False
        self.pending = None
        self.small = None
        self.settle = QTimer(self, singleShot=True, interval=600)
        self.settle.timeout.connect(self.commit)
        self.rendered.connect(self.on_rendered)
        self.base_ready.connect(self.on_base)
        self.c_clip.toggled.connect(lambda on: (self.histo.set_clip_view(on), self.render(fast=False)))
        self.b_crop.toggled.connect(self.toggle_crop)
        self.crop_ratio_box.activated.connect(self.crop_ratio_changed)
        self.b_crop_rot.clicked.connect(self.crop_swap)
        self.b_crop_x.clicked.connect(lambda: self.change(crop=None))
        self.crop_timer = QTimer(self, singleShot=True, interval=250)
        self.crop_timer.timeout.connect(self.crop_typed)
        self.crop_w.textEdited.connect(lambda _: self.crop_timer.start())
        self.crop_h.textEdited.connect(lambda _: self.crop_timer.start())
        QShortcut(QKeySequence("C"), self, activated=self.b_crop.toggle)
        QShortcut(QKeySequence("J"), self, activated=self.c_clip.toggle)
        self.b_draw.toggled.connect(self.toggle_draw)
        self.b_faces.clicked.connect(self.find_faces)
        self.b_clear_areas.clicked.connect(lambda: self.change(areas=[]))
        self.last_a = None
        self.b_before.pressed.connect(lambda: self.set_before(True))
        self.b_before.released.connect(lambda: self.set_before(False))
        self.b_undo.clicked.connect(self.do_undo)
        self.b_redo.clicked.connect(self.do_redo)
        self.b_reset.clicked.connect(lambda: self.set_params({}))
        self.b_auto.clicked.connect(self.do_auto)
        b_l.clicked.connect(lambda: self.turn(-90))
        b_r.clicked.connect(lambda: self.turn(90))
        b_f.clicked.connect(self.mirror)
        self.c_bw.toggled.connect(lambda v: self.change(bw=v))
        self.style_box.activated.connect(self.apply_style)
        b_save_style.clicked.connect(self.save_style)
        b_import.clicked.connect(self.import_style)
        self.lut_str.valueChanged.connect(lambda v: self.change(lut_strength=v, quiet=True))
        self.lut_off.clicked.connect(lambda: self.change(lut="", lut_strength=100))
        b_copy.clicked.connect(self.copy_params)
        self.b_paste.clicked.connect(self.paste_params)
        self.b_all.clicked.connect(self.apply_all)
        self.b_prev.clicked.connect(lambda: self.go(-1))
        self.b_next.clicked.connect(lambda: self.go(1))
        b_exp.clicked.connect(self.export)
        b_done.clicked.connect(self.accept)
        QShortcut(QKeySequence("Ctrl+Z"), self, activated=self.do_undo)
        QShortcut(QKeySequence("Ctrl+Y"), self, activated=self.do_redo)
        QShortcut(QKeySequence("Ctrl+C"), self, activated=self.copy_params)
        QShortcut(QKeySequence("Ctrl+V"), self, activated=self.paste_params)
        self.fill_styles()
        self.load_photo()

    # ----- zdjęcie
    def cur(self):
        return self.photos[self.idx]

    def load_photo(self):
        if not self.photos:
            return
        p = self.cur()
        self.params = dict(self.win.st.edits.get(p.path, {}))
        self.undo, self.redo = [], []
        self.last_committed = dict(self.params)
        self.sync_ui()
        self.name.setText(f"{p.name}   ({self.idx + 1} / {len(self.photos)})")
        self.b_prev.setEnabled(self.idx > 0)
        self.b_next.setEnabled(self.idx < len(self.photos) - 1)
        self.b_all.setVisible(len(self.photos) > 1)
        self.raw_box.setVisible(p.kind == "raw")
        self.raw_lab.setVisible(p.kind == "raw")
        self.load_base()

    def load_base(self):
        p = self.cur()
        self.base = None
        self.view.setText("Wczytywanie…")
        self.status.setText("RAW – wywoływanie…" if p.kind == "raw" else "")
        idx = self.idx
        scr = self.screen().size() if self.screen() else QSize(1920, 1080)
        side = int(min(1300, max(scr.width(), scr.height()) * 0.7))
        params = dict(self.params)

        def work():
            try:
                if p.kind == "raw" and rawpy is not None:
                    a = raw_base(p.path, half=True, params=params)
                    full = max(a.shape[:2]) * 2
                    a = float_thumb(a, side)
                else:
                    im = open_any(p.path, p.kind, side)
                    with Image.open(p.path) as src:
                        full = max(src.size)
                    a = pil_to_float(im)
            except Exception:
                a, full = None, 0
            self.base_ready.emit(idx, a, full)
        threading.Thread(target=work, daemon=True).start()

    def on_base(self, idx, a, full):
        if idx != self.idx:
            return
        if a is None:
            self.view.setText("Nie można otworzyć zdjęcia")
            return
        self.base, self.full_side = a, full
        self.small = None
        self.status.setText("")
        self.render()

    def go(self, d):
        self.commit()
        n = self.idx + d
        if 0 <= n < len(self.photos):
            self.idx = n
            self.load_photo()

    # ----- parametry
    def sync_ui(self):
        P = {**EDIT_DEFAULTS, **self.params}
        for k, (sl, val, scale) in self.sliders.items():
            sl.blockSignals(True)
            sl.setValue(int(round(P[k] * scale)))
            sl.blockSignals(False)
            self.show_val(k)
        self.c_bw.blockSignals(True)
        self.c_bw.setChecked(bool(P["bw"]))
        self.c_bw.blockSignals(False)
        has_lut = bool(P["lut"])
        self.lut_lab.setText("LUT: " + os.path.splitext(os.path.basename(P["lut"]))[0][:22] if has_lut else "")
        for w in (self.lut_lab, self.lut_str, self.lut_off):
            w.setVisible(has_lut)
        self.lut_str.blockSignals(True)
        self.lut_str.setValue(int(P["lut_strength"]))
        self.lut_str.blockSignals(False)
        self.b_undo.setEnabled(bool(self.undo))
        self.b_redo.setEnabled(bool(self.redo))
        self.b_paste.setEnabled(bool(self.win.copied_edits))
        self.sync_hsl()
        self.raw_box.setCurrentIndex([v for _, v in RAW_PROFILES].index(P.get("raw_profile", "auto")))
        self.curve.set_curves(P)
        self.pick_curve(self.curve.key)
        self.mark_curves()
        for pre, wh in self.wheels.items():
            wh.set_value(P[f"cg_{pre}_h"], P[f"cg_{pre}_s"])
        self.cg_bal.blockSignals(True)
        self.cg_bal.setValue(int(P["cg_bal"]))
        self.cg_bal.blockSignals(False)
        self.cg_bal_val.setText(f"{int(P['cg_bal']):+d}" if P["cg_bal"] else "0")
        n = len(P.get("areas") or [])
        self.areas_lab.setText((f"Zamazanych obszarów: {n}. " if n else "") +
                               "Włącz „Zaznacz obszar” i przeciągnij myszą po zdjęciu. "
                               "Klik w zaznaczony obszar usuwa go.")
        self.b_clear_areas.setEnabled(bool(n))
        self.crop_moved()

    def show_val(self, k):
        sl, val, scale = self.sliders[k]
        v = sl.value() / scale
        val.setText(f"{v:+.2f}" if scale == 100 else f"{v:+.1f}" if scale == 10 else f"{int(v):+d}")
        if sl.value() == 0:
            val.setText("0")

    def slider_changed(self, k, v):
        if k.startswith("grad_"):
            import time as _t
            self.view.grad_until = _t.time() + 2.5
            QTimer.singleShot(2600, self.view.update)
        sl, val, scale = self.sliders[k]
        self.params[k] = v / scale if scale != 1 else int(v)
        self.show_val(k)
        self.changed()

    def turn(self, deg):
        """Obrót o 90° – zamazane obszary obracają się razem ze zdjęciem."""
        areas = []
        for a in self.params.get("areas", []):
            if deg > 0:
                areas.append({**a, "x": 1 - (a["y"] + a["h"]), "y": a["x"], "w": a["h"], "h": a["w"]})
            else:
                areas.append({**a, "x": a["y"], "y": 1 - (a["x"] + a["w"]), "w": a["h"], "h": a["w"]})
        step = -deg if self.params.get("flip") else deg  # przy odbiciu kierunek obrotu się odwraca
        c = self.params.get("crop")
        if c:
            x, y, w, h = c
            c = [1 - (y + h), x, h, w] if deg > 0 else [y, 1 - (x + w), h, w]
        self.change(rotate=(self.params.get("rotate", 0) + step) % 360, areas=areas, crop=c)

    def mirror(self):
        areas = [{**a, "x": 1 - (a["x"] + a["w"])} for a in self.params.get("areas", [])]
        c = self.params.get("crop")
        if c:
            c = [1 - (c[0] + c[2]), c[1], c[2], c[3]]
        self.change(flip=not self.params.get("flip", False), areas=areas, crop=c)

    def pick_color(self, key):
        self.hsl_cur = key
        self.sync_hsl()

    def sync_hsl(self):
        for k, b in self.hsl_btns.items():
            b.setChecked(k == self.hsl_cur)
            used = any(self.params.get(f"hsl_{k}_{x}", 0) for x in "hsl")
            b.setText("•" if used else "")
        name = next(n for k, n, _c, _col in HSL_COLORS if k == self.hsl_cur)
        self.hsl_name.setText(f"Zmieniasz: {name}")
        for x, (sl, val) in self.hsl_sl.items():
            v = int(self.params.get(f"hsl_{self.hsl_cur}_{x}", 0))
            sl.blockSignals(True)
            sl.setValue(v)
            sl.blockSignals(False)
            val.setText(f"{v:+d}" if v else "0")

    def raw_profile_changed(self, i):
        self.params["raw_profile"] = RAW_PROFILES[i][1]
        self.clean()
        self.commit()
        self.load_base()

    def pick_curve(self, k):
        self.curve.key = k
        for kk, b in self.curve_btns.items():
            b.setChecked(kk == k)
        self.curve.update()

    def curve_changed(self, k, pts):
        self.params[k] = pts
        self.mark_curves()
        self.changed()

    def reset_curve(self):
        self.curve.curves[self.curve.key] = None
        self.curve_changed(self.curve.key, None)
        self.curve.update()

    def mark_curves(self):
        names = {"curve_rgb": "Jasność", "curve_r": "R", "curve_g": "G", "curve_b": "B"}
        for k, b in self.curve_btns.items():
            b.setText(names[k] + (" •" if self.params.get(k) else ""))

    def wheel_changed(self, pre, h, s_):
        self.params[f"cg_{pre}_h"] = int(h)
        self.params[f"cg_{pre}_s"] = int(s_)
        self.changed()

    def cg_bal_changed(self, v):
        self.params["cg_bal"] = int(v)
        self.cg_bal_val.setText(f"{v:+d}" if v else "0")
        self.changed()

    def hsl_changed(self, x, v):
        self.params[f"hsl_{self.hsl_cur}_{x}"] = int(v)
        self.hsl_sl[x][1].setText(f"{v:+d}" if v else "0")
        self.hsl_btns[self.hsl_cur].setText("•" if any(
            self.params.get(f"hsl_{self.hsl_cur}_{y}", 0) for y in "hsl") else "")
        self.changed()

    def area_shape(self):
        return "e" if self.shape_box.currentIndex() == 0 else "r"

    def area_mode(self):
        return "blur" if self.mode_box.currentIndex() == 0 else "pix"

    # ----- kadrowanie
    def full_dims(self):
        """Wymiary zdjęcia w pełnej rozdzielczości po obrocie (do wyświetlania px)."""
        if self.base is None:
            return 3000, 2000
        h, w = self.base.shape[:2]
        if int(self.params.get("rotate", 0)) % 180:
            h, w = w, h
        k = (self.full_side or max(h, w)) / max(h, w)
        return w * k, h * k

    def crop_ratio(self):
        v = CROP_RATIOS[self.crop_ratio_box.currentIndex()][1]
        if v == "orig":
            fw, fh = self.full_dims()
            return fw / fh
        if v == "px":
            try:
                return int(self.crop_w.text()) / int(self.crop_h.text())
            except Exception:
                return None
        return v

    def toggle_crop(self, on):
        if on and self.b_draw.isChecked():
            self.b_draw.setChecked(False)
        self.view.crop_mode = on
        self.view.setCursor(Qt.OpenHandCursor if on else Qt.ArrowCursor)
        self.status.setText("Przeciągnij ramkę, ciągnij za rogi albo wpisz wymiary. Klawisz C – koniec."
                            if on else "")
        self.render(fast=False)

    def crop_moved(self):
        fw, fh = self.full_dims()
        c = self.params.get("crop") or [0, 0, 1, 1]
        for box, v in ((self.crop_w, c[2] * fw), (self.crop_h, c[3] * fh)):
            if not box.hasFocus():
                box.blockSignals(True)
                box.setText(str(round(v)))
                box.blockSignals(False)
        self.b_crop_x.setEnabled(bool(self.params.get("crop")))

    def crop_typed(self):
        """Wpisane wymiary w pikselach – ramka zmienia się od razu, środek zostaje na miejscu."""
        try:
            wpx, hpx = int(self.crop_w.text()), int(self.crop_h.text())
        except ValueError:
            return
        if wpx < 8 or hpx < 8:
            return
        fw, fh = self.full_dims()
        x, y, w, h = self.view.crop()
        cx, cy = x + w / 2, y + h / 2
        nw, nh = min(wpx / fw, 1.0), min(hpx / fh, 1.0)
        if not self.b_crop.isChecked():
            self.b_crop.setChecked(True)
        self.view.set_crop([cx - nw / 2, cy - nh / 2, nw, nh])
        self.changed()

    def crop_ratio_changed(self, _):
        a = self.view.norm_aspect()
        if a is None:
            return
        x, y, w, h = self.view.crop()
        cx, cy = x + w / 2, y + h / 2
        if w / h > a:
            w = h * a
        else:
            h = w / a
        if not self.b_crop.isChecked():
            self.b_crop.setChecked(True)
        self.view.set_crop([cx - w / 2, cy - h / 2, w, h])
        self.changed()

    def crop_swap(self):
        x, y, w, h = self.view.crop()
        fw, fh = self.full_dims()
        cx, cy = x + w / 2, y + h / 2
        nw, nh = h * fh / fw, w * fw / fh  # ta sama wielkość w pikselach, obrócona
        if nw > 1 or nh > 1:
            k = 1 / max(nw, nh)
            nw, nh = nw * k, nh * k
        i = self.crop_ratio_box.currentIndex()
        v = CROP_RATIOS[i][1]
        if isinstance(v, float) and v != 1.0:  # np. 3:2 -> 2:3
            for j, (_n, vv) in enumerate(CROP_RATIOS):
                if isinstance(vv, float) and abs(vv - 1 / v) < 0.01:
                    self.crop_ratio_box.setCurrentIndex(j)
        if not self.b_crop.isChecked():
            self.b_crop.setChecked(True)
        self.view.set_crop([cx - nw / 2, cy - nh / 2, nw, nh])
        self.changed()

    def toggle_draw(self, on):
        if on and self.b_crop.isChecked():
            self.b_crop.setChecked(False)
        self.view.draw_mode = on
        self.view.setCursor(Qt.CrossCursor if on else Qt.ArrowCursor)
        self.render(fast=False)

    def find_faces(self):
        if cv2 is None or not hasattr(cv2, "FaceDetectorYN"):
            QMessageBox.information(self, APP_NAME, "Wykrywanie twarzy nie jest dostępne w tej wersji.")
            return
        if self.base is None:
            return
        model = ensure_face_model(self)
        if not model:
            return
        try:
            QApplication.setOverrideCursor(Qt.WaitCursor)
            full_img = apply_edits(self.base, {**self.params, "crop": None, "areas": []}, self.full_side)
            faces = detect_faces(model, full_img)
        except Exception as e:
            faces = []
            QMessageBox.warning(self, APP_NAME, f"Błąd wykrywania twarzy:\n{e}")
        finally:
            QApplication.restoreOverrideCursor()
        areas = list(self.params.get("areas", []))
        added = 0
        for x, y, w, h in faces:
            cx, cy = x + w / 2, y + h / 2
            if any(a["x"] <= cx <= a["x"] + a["w"] and a["y"] <= cy <= a["y"] + a["h"] for a in areas):
                continue
            areas.append({"x": max(0.0, x), "y": max(0.0, y), "w": min(w, 1 - max(0.0, x)),
                          "h": min(h, 1 - max(0.0, y)), "shape": "e", "mode": self.area_mode()})
            added += 1
        if added:
            self.b_draw.setChecked(True)
            self.change(areas=areas)
        self.status.setText(f"Znalezione twarze: {added}. Kliknij w obszar, którego nie chcesz zamazywać."
                            if added else "Nie znaleziono (nowych) twarzy.")

    def change(self, quiet=False, **kw):
        self.params.update(kw)
        if not quiet:
            self.sync_ui()
        self.changed()

    def changed(self):
        self.clean()
        self.timer.start()
        self.sharp_timer.start()
        self.settle.start()

    def clean(self):
        self.params = {k: v for k, v in self.params.items() if k in EDIT_DEFAULTS and v != EDIT_DEFAULTS[k]}

    def set_params(self, params):
        self.params = dict(params)
        self.sync_ui()
        self.changed()

    def commit(self):
        self.settle.stop()
        if not self.photos:
            return
        self.clean()
        if self.params != self.last_committed:
            self.undo.append(self.last_committed)
            self.redo.clear()
            self.last_committed = dict(self.params)
            self.win.set_edits(self.cur(), self.params)
        self.b_undo.setEnabled(bool(self.undo))
        self.b_redo.setEnabled(bool(self.redo))

    def do_undo(self):
        self.commit()
        if self.undo:
            self.redo.append(dict(self.params))
            self.params = self.undo.pop()
            self.last_committed = dict(self.params)
            self.win.set_edits(self.cur(), self.params)
            self.sync_ui()
            self.render()

    def do_redo(self):
        if self.redo:
            self.undo.append(dict(self.params))
            self.params = self.redo.pop()
            self.last_committed = dict(self.params)
            self.win.set_edits(self.cur(), self.params)
            self.sync_ui()
            self.render()

    def do_auto(self):
        if self.base is None:
            return
        geo = {k: self.params[k] for k in GEOM_KEYS if k in self.params}
        self.set_params({**auto_params(self.base), **geo})

    # ----- style
    def fill_styles(self):
        self.style_box.clear()
        self.style_box.addItem("— wybierz styl —", None)
        for n in self.win.st.styles:
            self.style_box.addItem("★ " + n, ("user", n))
        for n in BUILTIN_STYLES:
            self.style_box.addItem(n, ("builtin", n))

    def apply_style(self, i):
        d = self.style_box.itemData(i)
        if not d:
            return
        src = self.win.st.styles if d[0] == "user" else BUILTIN_STYLES
        st = src.get(d[1], {})
        geo = {k: self.params[k] for k in GEOM_KEYS if k in self.params}
        self.set_params({**st, **geo})
        self.style_box.setCurrentIndex(0)

    def save_style(self):
        name, ok = QInputDialog.getText(self, "Zapisz styl", "Nazwa stylu (np. Góry – zachód):")
        if ok and name.strip():
            self.clean()
            self.win.st.styles[name.strip()] = {k: v for k, v in self.params.items() if k not in GEOM_KEYS}
            self.win.st.save()
            self.fill_styles()

    def import_style(self):
        f, _ = QFileDialog.getOpenFileName(self, "Wczytaj styl", str(Path.home()),
                                           "Style (*.cube *.xmp);;LUT (*.cube);;Lightroom (*.xmp)")
        if not f:
            return
        try:
            if f.lower().endswith(".cube"):
                d = CFG_DIR / "style"
                d.mkdir(parents=True, exist_ok=True)
                dst = d / os.path.basename(f)
                if os.path.normcase(str(dst)) != os.path.normcase(f):
                    shutil.copy2(f, dst)
                load_cube(str(dst))
                name = os.path.splitext(os.path.basename(f))[0]
                self.win.st.styles["LUT: " + name] = {"lut": str(dst), "lut_strength": 100}
                self.change(lut=str(dst), lut_strength=100)
            else:
                st = parse_xmp(f)
                name = os.path.splitext(os.path.basename(f))[0]
                self.win.st.styles["Lightroom: " + name] = st
                geo = {k: self.params[k] for k in GEOM_KEYS if k in self.params}
                self.set_params({**st, **geo})
            self.win.st.save()
            self.fill_styles()
            self.status.setText(f"Wczytano styl „{name}” – jest teraz na liście stylów.")
        except Exception as e:
            QMessageBox.warning(self, APP_NAME, f"Nie udało się wczytać stylu:\n{e}")

    # ----- kopiuj / wklej
    def copy_params(self):
        self.clean()
        self.win.copied_edits = {k: v for k, v in self.params.items() if k not in GEOM_KEYS}
        self.b_paste.setEnabled(True)
        self.status.setText("Skopiowano ustawienia (bez obrotu i prostowania).")

    def paste_params(self):
        if self.win.copied_edits:
            geo = {k: self.params[k] for k in GEOM_KEYS if k in self.params}
            self.set_params({**self.win.copied_edits, **geo})

    def apply_all(self):
        self.commit()
        st = {k: v for k, v in self.params.items() if k not in GEOM_KEYS}
        for p in self.photos:
            geo = {k: v for k, v in self.win.st.edits.get(p.path, {}).items() if k in GEOM_KEYS}
            self.win.set_edits(p, {**st, **geo})
        self.status.setText(f"Ustawienia zastosowane do {len(self.photos)} zdjęć.")

    # ----- podgląd
    def set_before(self, on):
        self.showing_before = on
        self.render(fast=False)

    def render(self, fast=False):
        """Podczas ruszania suwakiem – szybki, mniejszy podgląd; po chwili – pełna jakość.
        Naraz liczy się tylko jeden podgląd, zawsze z najnowszymi ustawieniami."""
        if self.base is None:
            return
        if self.busy:
            self.pending = fast if self.pending is None else (self.pending and fast)
            return
        self.busy = True
        self.gen += 1
        if self.small is None:
            h, w = self.base.shape[:2]
            f = 720 / max(h, w)
            self.small = cv2.resize(self.base, (int(w * f), int(h * f)), interpolation=cv2.INTER_AREA) \
                if (cv2 is not None and f < 1) else self.base
        g, params, full = self.gen, dict(self.params), self.full_side
        if self.view.crop_mode or self.view.draw_mode:  # pokazujemy całość, żeby widzieć ramkę / obszary
            params.pop("crop", None)
        base = self.small if fast else self.base
        before = self.showing_before
        clip = self.c_clip.isChecked()

        def work():
            try:
                a = base if before else apply_edits(base, params, full)
                shown = a
                if clip:
                    shown = a.copy()
                    shown[(a >= 0.995).any(axis=2)] = (1.0, 0.1, 0.1)
                    shown[(a <= 0.004).all(axis=2)] = (0.1, 0.45, 1.0)
                q = pil_to_qimage(float_to_pil(shown))
            except Exception as e:
                a, q = None, placeholder("Błąd: " + str(e)[:30], 600)
            self.rendered.emit(g, q, (a, fast))
        threading.Thread(target=work, daemon=True).start()

    def on_rendered(self, g, img, data):
        a, fast = data
        self.busy = False
        pm = QPixmap.fromImage(img)
        mode = Qt.FastTransformation if fast else Qt.SmoothTransformation
        self.view.setPixmap(pm.scaled(self.view.size(), Qt.KeepAspectRatio, mode))
        if not fast:
            self.histo.set_image(a)
            if not self.showing_before and a is not None:
                self.last_a = a
        if self.showing_before:
            self.status.setText("PRZED edycją")
        elif self.status.text() == "PRZED edycją":
            self.status.setText("")
        if self.pending is not None:
            f, self.pending = self.pending, None
            self.render(fast=f)

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self.timer.start()

    def export(self):
        self.commit()
        self.win.export([self.cur()])

    def done(self, r):
        self.commit()
        super().done(r)


# ---------------------------------------------------------------- wygląd
def dark_palette():
    from PySide6.QtGui import QPalette
    p = QPalette()
    base, alt, text = QColor("#1e2227"), QColor("#262b31"), QColor("#e3e7eb")
    p.setColor(QPalette.Window, QColor("#23272d"))
    p.setColor(QPalette.WindowText, text)
    p.setColor(QPalette.Base, base)
    p.setColor(QPalette.AlternateBase, alt)
    p.setColor(QPalette.ToolTipBase, QColor("#2f353c"))
    p.setColor(QPalette.ToolTipText, text)
    p.setColor(QPalette.Text, text)
    p.setColor(QPalette.Button, QColor("#2c3238"))
    p.setColor(QPalette.ButtonText, text)
    p.setColor(QPalette.BrightText, QColor("#ff6b6b"))
    p.setColor(QPalette.Highlight, QColor("#3b6ea5"))
    p.setColor(QPalette.HighlightedText, QColor("#ffffff"))
    p.setColor(QPalette.Link, QColor("#6fa8ff"))
    p.setColor(QPalette.PlaceholderText, QColor("#7d8791"))
    for role in (QPalette.WindowText, QPalette.Text, QPalette.ButtonText):
        p.setColor(QPalette.Disabled, role, QColor("#6b737b"))
    return p


# ---------------------------------------------------------------- porównanie zdjęć
class ComparePanel(QWidget):
    def __init__(self, dlg, i, p):
        super().__init__()
        self.dlg, self.i, self.p = dlg, i, p
        lay = QVBoxLayout(self)
        lay.setContentsMargins(3, 3, 3, 3)
        self.title = QLabel()
        self.title.setStyleSheet("font-size:13px;padding:3px;")
        lay.addWidget(self.title)
        self.area = PanArea()
        self.area.setAlignment(Qt.AlignCenter)
        self.pic = QLabel(alignment=Qt.AlignCenter)
        self.pic.setText("Wczytywanie…")
        self.area.setWidget(self.pic)
        lay.addWidget(self.area, 1)
        self.full = None
        self.area.clicked.connect(lambda: dlg.activate(self.i))
        self.update_title(False)

    def update_title(self, active):
        st = self.dlg.win.st
        r = st.ratings.get(self.p.path, 0)
        stars = "✖ odrzucone" if r == -1 else ("★" * r if r else "bez oceny")
        self.title.setText(f"<b>{self.i + 1}.</b> {self.p.name}  •  {stars}")
        self.setStyleSheet("ComparePanel{border:2px solid %s;border-radius:4px;}" %
                           ("#3b6ea5" if active else "transparent"))

    def fit(self, zoom):
        if not self.full:
            return
        pm = self.full if zoom else self.full.scaled(self.area.viewport().size(), Qt.KeepAspectRatio,
                                                     Qt.SmoothTransformation)
        self.pic.setPixmap(pm)
        self.pic.resize(pm.size())


class CompareDialog(QDialog):
    loaded = Signal(int, QImage)

    def __init__(self, win, photos):
        super().__init__(win)
        self.win = win
        self.setWindowTitle("Porównanie zdjęć")
        self.setStyleSheet("QDialog{background:#15181c;} QLabel{color:#e6e9ed;} QScrollArea{background:#15181c;border:0;}")
        from PySide6.QtWidgets import QGridLayout
        lay = QVBoxLayout(self)
        grid = QGridLayout()
        self.panels = []
        cols = 2
        for i, p in enumerate(photos):
            pn = ComparePanel(self, i, p)
            pn.setAttribute(Qt.WA_StyledBackground, True)
            grid.addWidget(pn, i // cols, i % cols)
            self.panels.append(pn)
        lay.addLayout(grid, 1)
        hint = QLabel("Kliknij zdjęcie, żeby je wybrać  •  1–5 gwiazdki, X odrzuć, 0 bez oceny  •  "
                      "Z – powiększenie 100% (wszystkie naraz, przesuwaj myszą)  •  E – edytuj  •  Esc – zamknij")
        hint.setStyleSheet("color:#8a95a1;padding:6px;")
        lay.addWidget(hint)
        self.active = 0
        self.zoom = False
        self._sync = False
        self.loaded.connect(self.on_loaded)
        for pn in self.panels:
            for bar in (pn.area.horizontalScrollBar(), pn.area.verticalScrollBar()):
                bar.valueChanged.connect(lambda v, pn=pn: self.sync_from(pn))
        self.activate(0)
        self.showMaximized()
        scr = self.screen().size() if self.screen() else QSize(1920, 1080)
        side = max(scr.width(), scr.height())
        for pn in self.panels:
            self.load(pn, side)

    def load(self, pn, side):
        p = pn.p
        params = self.win.st.edits.get(p.path)

        def work():
            try:
                im = edited_image(p, params, side) if params else open_any(p.path, p.kind, side)
                q = pil_to_qimage(im)
            except Exception:
                q = placeholder("Nie można otworzyć", 600)
            self.loaded.emit(pn.i, q)
        threading.Thread(target=work, daemon=True).start()

    def on_loaded(self, i, img):
        pn = self.panels[i]
        pn.full = QPixmap.fromImage(img)
        pn.pic.setText("")
        pn.fit(self.zoom)

    def activate(self, i):
        self.active = i
        for pn in self.panels:
            pn.update_title(pn.i == i)

    def sync_from(self, src):
        if self._sync or not self.zoom:
            return
        self._sync = True
        hs, vs = src.area.horizontalScrollBar(), src.area.verticalScrollBar()
        fx = hs.value() / hs.maximum() if hs.maximum() else 0
        fy = vs.value() / vs.maximum() if vs.maximum() else 0
        for pn in self.panels:
            if pn is not src:
                pn.area.horizontalScrollBar().setValue(int(fx * pn.area.horizontalScrollBar().maximum()))
                pn.area.verticalScrollBar().setValue(int(fy * pn.area.verticalScrollBar().maximum()))
        self._sync = False

    def keyPressEvent(self, e):
        k = e.key()
        pn = self.panels[self.active]
        if Qt.Key_0 <= k <= Qt.Key_5:
            self.win.set_rating([pn.p], k - Qt.Key_0)
            pn.update_title(True)
        elif k == Qt.Key_X:
            self.win.set_rating([pn.p], -1)
            pn.update_title(True)
        elif k in (Qt.Key_Z, Qt.Key_Plus, Qt.Key_Equal):
            self.zoom = not self.zoom
            for q in self.panels:
                q.fit(self.zoom)
            if self.zoom:
                for q in self.panels:
                    for bar in (q.area.horizontalScrollBar(), q.area.verticalScrollBar()):
                        bar.setValue(bar.maximum() // 2)
        elif k == Qt.Key_E:
            EditorDialog(self.win, [x.p for x in self.panels], self.active).exec()
            side = max(self.width(), self.height())
            for q in self.panels:
                self.load(q, side)
        elif k in (Qt.Key_Tab, Qt.Key_Right):
            self.activate((self.active + 1) % len(self.panels))
        elif k == Qt.Key_Left:
            self.activate((self.active - 1) % len(self.panels))
        elif k == Qt.Key_Escape:
            self.close()
        else:
            super().keyPressEvent(e)

    def resizeEvent(self, e):
        super().resizeEvent(e)
        for pn in self.panels:
            pn.fit(self.zoom)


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
        self.copied_edits = None
        self.updater = UpdateChecker()
        self.updater.found.connect(self.update_found)
        self.updater.none.connect(lambda m: QMessageBox.information(self, APP_NAME, m))
        self.setWindowTitle(f"{APP_NAME}  {app_version()}")
        self.resize(1400, 860)
        self.build_ui()
        self.restore_window()
        QTimer.singleShot(50, self.start)
        QTimer.singleShot(4000, self.auto_check_update)

    def auto_check_update(self):
        today = datetime.date.today().isoformat()
        if self.st.auto_update and self.st.last_update_check != today:
            self.st.last_update_check = today
            self.st.save()
            self.updater.check(manual=False)

    def update_found(self, info):
        body = (info.get("body") or "").strip()
        box = QMessageBox(self)
        box.setWindowTitle("Nowa wersja")
        box.setText(f"Dostępna jest nowa wersja programu:\n{info.get('name', '')}\n\n"
                    f"Masz wersję {app_version()}.")
        b_go = box.addButton("Aktualizuj teraz", QMessageBox.AcceptRole)
        box.addButton("Później", QMessageBox.RejectRole)
        box.exec()
        if box.clickedButton() == b_go:
            self.st.save()
            download_and_install(self, info)

    def set_rating(self, photos, r):
        for p in photos:
            self.st.remember(p)
            if r:
                self.st.ratings[p.path] = r
            else:
                self.st.ratings.pop(p.path, None)
        self.st.save()
        self.model.layoutChanged.emit()
        if self.rate.currentIndex():
            QTimer.singleShot(300, self.refresh)

    def set_edits(self, p, params):
        params = {k: v for k, v in (params or {}).items() if k in EDIT_DEFAULTS and v != EDIT_DEFAULTS[k]}
        self.st.remember(p)
        if is_edited(params):
            self.st.edits[p.path] = params
        else:
            self.st.edits.pop(p.path, None)
        self.st.save()
        self.model.cache.pop(p.path, None)
        r = self.model.row_of.get(p.path)
        if r is not None:
            ix = self.model.index(r)
            self.model.dataChanged.emit(ix, ix)

    def selected(self):
        rows = sorted({i.row() for i in self.grid.selectedIndexes()})
        return [self.model.items[r] for r in rows]

    def edit_photos(self, ps=None, start=None):
        ps = ps if ps is not None else self.selected()
        if len(ps) <= 1:  # jedno zdjęcie -> całe bieżące zdjęcia do przewijania
            cur = ps[0] if ps else (self.model.items[self.grid.currentIndex().row()]
                                    if self.grid.currentIndex().isValid() else None)
            ps = [p for p in self.model.items if p.kind != "video"]
            start = ps.index(cur) if cur in ps else 0
        ps = [p for p in ps if p.kind != "video"]
        if not ps:
            QMessageBox.information(self, APP_NAME, "Zaznacz zdjęcie do edycji (filmów nie edytujemy).")
            return
        EditorDialog(self, ps, start or 0).exec()
        self.model.layoutChanged.emit()

    def paste_edits(self, ps):
        if not self.copied_edits:
            return
        for p in ps:
            if p.kind == "video":
                continue
            geo = {k: v for k, v in self.st.edits.get(p.path, {}).items() if k in GEOM_KEYS}
            self.set_edits(p, {**self.copied_edits, **geo})

    def copy_edits(self, p):
        self.copied_edits = {k: v for k, v in self.st.edits.get(p.path, {}).items() if k not in GEOM_KEYS}
        self.statusBar().showMessage("Skopiowano ustawienia edycji – zaznacz inne zdjęcia i wybierz „Wklej”.", 6000)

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
        tl.addWidget(QLabel("Ocena:"))
        self.rate = QComboBox()
        self.rate.addItems(["Wszystkie", "★ i więcej", "★★ i więcej", "★★★ i więcej", "★★★★ i więcej",
                            "★★★★★", "Bez odrzuconych", "Tylko odrzucone", "Bez oceny"])
        tl.addWidget(self.rate)
        self.film_lab = QLabel("Film:")
        self.film = QComboBox()
        self.film.setToolTip("Symulacja filmu Fujifilm")
        tl.addWidget(self.film_lab)
        tl.addWidget(self.film)
        self.film_lab.hide()
        self.film.hide()
        self.fav_only = QCheckBox("♥ Tylko ulubione")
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
        menu.addAction("🗑 Przenieś odrzucone (✖) do folderu „_Do usunięcia”…", self.move_rejected)
        menu.addSeparator()
        menu.addAction("Urządzenia – nazwy…", self.edit_devices)
        menu.addAction("Czas pokazu slajdów…", self.edit_slide)
        menu.addAction("Odśwież (F5)", self.start)
        menu.addAction("Wyczyść pamięć miniatur", self.clear_thumbs)
        menu.addSeparator()
        menu.addAction("Sprawdź aktualizacje…", lambda: self.updater.check(manual=True))
        a_au = QAction("Sprawdzaj aktualizacje przy starcie", self, checkable=True, checked=self.st.auto_update)
        a_au.toggled.connect(lambda v: (setattr(self.st, "auto_update", v), self.st.save()))
        menu.addAction(a_au)
        a_light = QAction("Jasny wygląd (po ponownym uruchomieniu)", self, checkable=True, checked=self.st.light)
        a_light.toggled.connect(lambda v: (setattr(self.st, "light", v), self.st.save()))
        menu.addAction(a_light)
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
        # przeciągnij i upuść: foldery → dodaj do programu, zdjęcia/filmy → otwórz w podglądzie
        self.drop_hint = QLabel(self.grid.viewport())
        self.drop_hint.setAlignment(Qt.AlignCenter)
        self.drop_hint.setWordWrap(True)
        self.drop_hint.setAttribute(Qt.WA_TransparentForMouseEvents)
        self.drop_hint.hide()
        self.setAcceptDrops(True)
        for wdg in (self.grid, self.grid.viewport(), self.tree, self.tree.viewport()):
            wdg.setAcceptDrops(True)
            wdg.installEventFilter(self)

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
        b_edit = QPushButton("✎ Edycja")
        b_edit.clicked.connect(lambda: self.edit_photos())
        head.addWidget(b_edit)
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
        self.split = split
        split.addWidget(self.tree)
        split.addWidget(right)
        split.addWidget(self.info_panel)
        split.setStretchFactor(1, 1)
        split.setCollapsible(2, False)  # panel informacji nie może „zniknąć” przy szerokości 0
        sizes = list(self.st.window.get("panele") or [300, 1000, 300])
        if len(sizes) != 3:
            sizes = [300, 1000, 300]
        sizes[2] = max(sizes[2], 300)
        split.setSizes(sizes)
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
        self.film.currentIndexChanged.connect(self.refresh)
        self.kind.currentIndexChanged.connect(self.refresh)
        self.rate.currentIndexChanged.connect(self.refresh)
        keys = [(str(n), lambda n=n: self.set_rating(self.selected(), n)) for n in range(6)]
        keys += [("X", lambda: self.set_rating(self.selected(), -1)), ("E", lambda: self.edit_photos()),
                 ("C", lambda: self.compare(self.selected()))]
        for seq, fn in keys:  # tylko gdy aktywne są miniatury (nie w polu wyszukiwania)
            sc = QShortcut(QKeySequence(seq), self.grid, activated=fn)
            sc.setContext(Qt.WidgetShortcut)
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
        if on:
            sz = self.split.sizes()
            if sz[2] < 250:  # panel był zwinięty – daj mu normalną szerokość
                sz[1] = max(200, sz[1] - (300 - sz[2]))
                sz[2] = 300
                self.split.setSizes(sz)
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
                self.statusBar().showMessage("Kliknij „📁 Foldery…” albo przeciągnij do okna folder ze zdjęciami.")
                self.show_drop_hint(False)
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
                if self.st.places.get(p.event_dir):
                    p.place = self.st.places[p.event_dir]
        order = {r: i for i, r in enumerate(self.st.roots)}
        photos.sort(key=lambda p: (order.get(p.root, 99), p.path))
        seen = set()
        for p in photos:  # powtórzenia w różnych folderach
            k = (p.name.lower(), p.size)
            p.repeat = k in seen
            seen.add(k)
        photos.sort(key=lambda p: (p.taken or "9999", p.name))
        self.photos = photos
        relinked = self.relink(photos)
        self.rebuild_hay()
        self.fill_devices()
        self.refresh()
        n_rep = sum(1 for p in photos if p.repeat)
        self.statusBar().showMessage(f"Wczytano {len(photos)} plików z {len(self.st.roots)} folder(ów)"
                                     + (f", powtórzeń ukrytych: {n_rep}" if n_rep and self.st.hide_repeats else "")
                                     + (f", odnaleziono przeniesione: {relinked}" if relinked else ""), 10000)

    def relink(self, photos):
        """Oceny/ulubione/edycje plików przeniesionych lub przemianowanych w Eksploratorze
        przenosi na nowe miejsce (po nazwie, rozmiarze i dacie zdjęcia)."""
        st = self.st
        by_path = {p.path: p for p in photos}
        for p in photos:  # odciski dla danych zapisanych wcześniej
            if p.path not in st.fp and (p.path in st.ratings or p.path in st.edits or p.path in st.favorites):
                st.remember(p)
        keys = (set(st.ratings) | set(st.edits) | set(st.favorites)) - set(by_path)
        if not keys:
            return 0
        idx = {}
        for p in photos:
            idx.setdefault((p.name.lower(), p.size), []).append(p)
        used = set(st.ratings) | set(st.edits) | set(st.favorites)
        n = 0
        for k in keys:
            fp = st.fp.get(k)
            if not fp:
                continue
            cands = [c for c in idx.get((fp[0], fp[1]), []) if c.path not in used]
            if len(cands) > 1:
                cands = [c for c in cands if (c.taken or "")[:19] == fp[2]] or cands[:1]
            if len(cands) != 1:
                continue
            new = cands[0].path
            self.remap(k, new)
            st.fp[new] = st.fp.pop(k)
            used.add(new)
            n += 1
        if n:
            st.save()
        return n

    def rebuild_hay(self):
        dm = self.st.devices
        for p in self.photos:
            p.hay = " ".join([p.event or "", p.place or "", p.device(dm), p.name, p.folder or "",
                              (p.taken or "")[:10], p.year or "", p.model or "", p.film or ""]).lower()

    def fill_devices(self):
        cur = self.dev.currentText()
        self.dev.blockSignals(True)
        self.dev.clear()
        self.dev.addItem("Wszystkie")
        self.dev.addItems(sorted({p.device(self.st.devices) for p in self.photos}))
        self.dev.setCurrentIndex(max(self.dev.findText(cur), 0))
        self.dev.blockSignals(False)
        films = sorted({p.film for p in self.photos if p.film})
        cur = self.film.currentText()
        self.film.blockSignals(True)
        self.film.clear()
        self.film.addItem("Wszystkie")
        self.film.addItems(films)
        self.film.setCurrentIndex(max(self.film.findText(cur), 0))
        self.film.blockSignals(False)
        self.film.setVisible(bool(films))
        self.film_lab.setVisible(bool(films))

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
        rate = self.rate.currentIndex()
        film = self.film.currentText()
        ratings = self.st.ratings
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
            if rate:
                r = ratings.get(p.path, 0)
                if 1 <= rate <= 5 and r < rate:
                    continue
                if rate == 6 and r == -1 or rate == 7 and r != -1 or rate == 8 and r != 0:
                    continue
            if film != "Wszystkie" and film and p.film != film:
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
        root_all = QTreeWidgetItem([f"Wszystkie  ({sum(1 for p in self.vis if p.group != 'trash')})"])
        root_all.setData(0, ROLE_KEY, ("all", None))
        self.tree.addTopLevelItem(root_all)
        nf = sum(1 for p in self.vis if p.path in self.st.favorites)
        favit = QTreeWidgetItem([f"♥ Ulubione  ({nf})"])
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
                    ei.setForeground(0, QColor("#1a5fa8" if self.st.light else "#7fb2ff"))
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
            items, title = [p for p in self.vis if p.group != "trash"], "Wszystkie"
        elif kind == "fav":
            items, title = [p for p in self.vis if p.path in self.st.favorites], "♥ Ulubione"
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
        self.show_drop_hint(False)


    # ---------- przeciągnij i upuść
    DROP_HINT = ("📁  Przeciągnij tu folder ze zdjęciami albo kliknij „📁 Foldery…”.\n\n"
                 "Folder zostanie dodany do programu na stałe.\n"
                 "Pojedyncze zdjęcia, RAW-y i filmy otworzą się od razu w podglądzie.")

    def eventFilter(self, obj, ev):
        t = ev.type()
        if t in (QEvent.DragEnter, QEvent.DragMove) and ev.mimeData().hasUrls():
            ev.acceptProposedAction()
            if t == QEvent.DragEnter:
                self.show_drop_hint(True)
            return True
        if t == QEvent.DragLeave:
            self.show_drop_hint(False)
            return True
        if t == QEvent.Drop:
            self.dropEvent(ev)
            return True
        if t == QEvent.Resize and obj is self.grid.viewport():
            self.drop_hint.setGeometry(0, 0, obj.width(), obj.height())
        return super().eventFilter(obj, ev)

    def dragEnterEvent(self, e):
        if e.mimeData().hasUrls():
            e.acceptProposedAction()
            self.show_drop_hint(True)

    def dragMoveEvent(self, e):
        if e.mimeData().hasUrls():
            e.acceptProposedAction()

    def dragLeaveEvent(self, e):
        self.show_drop_hint(False)

    def dropEvent(self, e):
        self.show_drop_hint(False)
        paths = [u.toLocalFile() for u in e.mimeData().urls() if u.isLocalFile()]
        if paths:
            e.acceptProposedAction()
            QTimer.singleShot(0, lambda: self.handle_dropped(paths))

    def show_drop_hint(self, dragging=False):
        vp = self.grid.viewport()
        self.drop_hint.setGeometry(0, 0, vp.width(), vp.height())
        if dragging:
            self.drop_hint.setText("⤓  Upuść tutaj\n\nfolder → dodam go do programu\nzdjęcia / filmy → otworzę w podglądzie")
            self.drop_hint.setStyleSheet("color:#cfe9d4;font-size:16px;background:rgba(31,60,40,200);"
                                         "border:2px dashed #3fb950;border-radius:8px;")
            self.drop_hint.show()
        else:
            self.drop_hint.setText(self.DROP_HINT)
            self.drop_hint.setStyleSheet("color:#8a95a1;font-size:14px;background:transparent;border:0;")
            self.drop_hint.setVisible(self.model.rowCount() == 0)
        self.drop_hint.raise_()

    def handle_dropped(self, paths):
        media = IMG_EXT | RAW_EXT | VID_EXT
        dirs = [os.path.normpath(p) for p in paths if os.path.isdir(p)]
        files = [os.path.normpath(p) for p in paths
                 if os.path.isfile(p) and os.path.splitext(p)[1].lower() in media]
        skipped = len(paths) - len(dirs) - len(files)
        if dirs:
            self.add_dropped_folders(dirs)
        if files:
            self.open_files(files)
        if skipped and not dirs and not files:
            self.statusBar().showMessage("To nie są zdjęcia ani filmy – przeciągnij folder, zdjęcia, RAW-y lub filmy.",
                                         8000)

    def add_dropped_folders(self, dirs, ask=True):
        def inside(d, root):
            d, root = os.path.normcase(d), os.path.normcase(os.path.normpath(root))
            return d == root or d.startswith(root.rstrip("\\/") + os.sep)
        new = [d for d in dirs if not any(inside(d, r) for r in self.st.roots)]
        known = [d for d in dirs if d not in new]
        if known and not new:  # folder już jest w programie – pokaż go
            d = os.path.normcase(known[0])
            it = self.tree.topLevelItem(0)
            found = None
            stack = [self.tree.topLevelItem(i) for i in range(self.tree.topLevelItemCount())]
            while stack and not found:
                it = stack.pop()
                data = it.data(0, ROLE_KEY)
                if data and data[1] and isinstance(data[1], str) and os.path.normcase(data[1]) == d:
                    found = it
                stack += [it.child(i) for i in range(it.childCount())]
            if found:
                self.tree.setCurrentItem(found)
                self.tree.scrollToItem(found)
            else:
                self.search.setText(os.path.basename(known[0]))
            self.statusBar().showMessage(f"Folder „{os.path.basename(known[0])}” jest już w programie – pokazuję go.",
                                         8000)
            return
        names = "\n".join("• " + d for d in new)
        if ask and QMessageBox.question(self, APP_NAME, "Dodać do programu na stałe?\n\n" + names +
                                "\n\nZdjęcia nie zostaną skopiowane ani przeniesione – program będzie je "
                                "tylko pokazywał z tego miejsca. Folder możesz później usunąć w „📁 Foldery…”.") \
                != QMessageBox.Yes:
            return
        self.st.roots += new
        self.st.save()
        self.statusBar().showMessage("Dodano: " + ", ".join(os.path.basename(d) for d in new) + " – wczytuję…")
        self.start()

    def open_files(self, files):
        by_path = {os.path.normcase(p.path): p for p in self.photos}
        items = []
        for f in files:
            p = by_path.get(os.path.normcase(f))
            if p is None:
                p = describe(os.path.dirname(f), f)
            items.append(p)
        v = Viewer(self, items, 0)
        v.exec()
        self.model.layoutChanged.emit()
        outside = [f for f in files if os.path.normcase(f) not in by_path]
        if outside:
            dirs = sorted({os.path.dirname(f) for f in outside})
            if QMessageBox.question(self, APP_NAME, "Te zdjęcia nie są w folderach programu.\n\n"
                                    "Dodać ich folder do programu na stałe?\n\n" + "\n".join("• " + d for d in dirs) +
                                    "\n\nNic nie zostanie skopiowane ani przeniesione.") == QMessageBox.Yes:
                self.add_dropped_folders(dirs, ask=False)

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
            self.st.remember(p)
            (self.st.favorites.add if add else self.st.favorites.discard)(p.path)
        self.st.save()
        self.model.layoutChanged.emit()
        it = self.tree.topLevelItem(1)
        if it:
            it.setText(0, f"♥ Ulubione  ({sum(1 for p in self.vis if p.path in self.st.favorites)})")

    def grid_menu(self, pos):
        rows = sorted({i.row() for i in self.grid.selectedIndexes()})
        if not rows:
            return
        ps = [self.model.items[r] for r in rows]
        m = QMenu(self)
        m.addAction("Otwórz podgląd", lambda: self.open_viewer(rows[0]))
        pics = [p for p in ps if p.kind != "video"]
        if 2 <= len(pics) <= 4:
            m.addAction(f"⧉ Porównaj obok siebie ({len(pics)})", lambda: self.compare(pics))
        if any(p.group == "trash" for p in ps):
            m.addAction("↩ Przywróć na dawne miejsce", lambda: self.restore([p for p in ps if p.group == "trash"]))
        if any(p.kind != "video" for p in ps):
            m.addAction("✎ Edytuj" + (f" ({len(ps)})" if len(ps) > 1 else ""), lambda: self.edit_photos(ps))
            if len(ps) == 1 and ps[0].path in self.st.edits:
                m.addAction("Kopiuj ustawienia edycji", lambda: self.copy_edits(ps[0]))
            if self.copied_edits:
                m.addAction(f"Wklej ustawienia edycji ({len(ps)})", lambda: self.paste_edits(ps))
            if any(p.path in self.st.edits for p in ps):
                m.addAction("Cofnij edycję (przywróć oryginał)", lambda: [self.set_edits(p, {}) for p in ps])
        rm = m.addMenu("Ocena")
        for n, t in ((5, "★★★★★"), (4, "★★★★"), (3, "★★★"), (2, "★★"), (1, "★"), (0, "bez oceny"), (-1, "✖ odrzuć")):
            rm.addAction(t, lambda n=n: self.set_rating(ps, n))
        fav = all(p.path in self.st.favorites for p in ps)
        m.addAction("Usuń z ulubionych" if fav else "♥ Dodaj do ulubionych", lambda: self.toggle_fav(ps))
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

    def compare(self, ps):
        ps = [p for p in ps if p.kind != "video"]
        if not 2 <= len(ps) <= 4:
            QMessageBox.information(self, APP_NAME, "Zaznacz od 2 do 4 zdjęć (Ctrl+klik), a potem „Porównaj”.")
            return
        CompareDialog(self, ps).exec()
        self.model.layoutChanged.emit()

    def remap(self, old, new):
        for dct in (self.st.ratings, self.st.edits):
            if old in dct:
                dct[new] = dct.pop(old)
        if old in self.st.favorites:
            self.st.favorites.discard(old)
            self.st.favorites.add(new)

    def stem_key(self, p):
        d = os.path.dirname(p.path)
        if p.kind == "raw" and os.path.basename(d).upper() in ("RAW", "RAF"):
            d = os.path.dirname(d)
        return d, os.path.splitext(p.name)[0].lower()

    def move_rejected(self):
        rej = [p for p in self.photos if self.st.ratings.get(p.path) == -1 and p.group != "trash"]
        if not rej:
            QMessageBox.information(self, APP_NAME, "Nie ma odrzuconych zdjęć. Odrzucasz klawiszem X "
                                                    "(na miniaturach albo w podglądzie).")
            return
        keys = {self.stem_key(p) for p in rej if p.kind == "img"}
        pairs = [p for p in self.photos if p.kind == "raw" and p.group != "trash" and p not in rej
                 and self.stem_key(p) in keys]
        allp = rej + pairs
        size = sum(p.size or 0 for p in allp)
        msg = (f"Przenieść {len(rej)} odrzuconych plików" + (f" (oraz {len(pairs)} pasujących RAW)" if pairs else "")
               + f", razem {human_size(size)}, do folderu „_Do usunięcia”?\n\n"
               "Program niczego nie kasuje. Gdy będziesz pewien, usuniesz ten folder sam. "
               "Możesz też przywrócić zdjęcia (prawy klik → Przywróć).")
        if QMessageBox.question(self, APP_NAME, msg) != QMessageBox.Yes:
            return
        moved, errors = 0, []
        for p in allp:
            rel = os.path.relpath(p.path, p.root)
            dst = os.path.join(p.root, "_Do usunięcia", rel)
            b, e = os.path.splitext(dst)
            n = 2
            while os.path.exists(dst):
                dst = f"{b}_{n}{e}"
                n += 1
            try:
                os.makedirs(os.path.dirname(dst), exist_ok=True)
                shutil.move(p.path, dst)
                self.st.trash[dst] = p.path
                self.remap(p.path, dst)
                moved += 1
            except Exception as ex:
                errors.append(f"{p.name}: {ex}")
        self.st.save()
        QMessageBox.information(self, APP_NAME, f"Przeniesiono: {moved}." +
                                ("\n\nBłędy:\n" + "\n".join(errors[:8]) if errors else ""))
        self.start()

    def restore(self, ps):
        ok, errors = 0, []
        for p in ps:
            orig = self.st.trash.get(p.path)
            if not orig:
                parts = re.split(r"[\\/]", os.path.relpath(p.path, p.root))
                parts = [x for x in parts if x != "_Do usunięcia"]
                orig = os.path.join(p.root, *parts)
            if os.path.exists(orig):
                errors.append(f"{p.name}: w dawnym miejscu jest już plik o tej nazwie")
                continue
            try:
                os.makedirs(os.path.dirname(orig), exist_ok=True)
                shutil.move(p.path, orig)
                self.st.trash.pop(p.path, None)
                self.remap(p.path, orig)
                self.st.ratings.pop(orig, None)
                ok += 1
            except Exception as ex:
                errors.append(f"{p.name}: {ex}")
        self.st.save()
        if errors:
            QMessageBox.warning(self, APP_NAME, f"Przywrócono: {ok}.\n\n" + "\n".join(errors[:8]))
        self.start()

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
            if val.startswith("@"):
                m.addAction("Dopisz / zmień miejsce…", lambda: self.set_place(val, ps))
            m.addAction("Pokaż folder pierwszego zdjęcia", lambda: show_in_folder(ps[0].path))
        m.exec(self.tree.viewport().mapToGlobal(pos))

    def clear_thumbs(self):
        try:
            n = sum(f.stat().st_size for f in THUMB_DIR.glob("*.jpg"))
        except Exception:
            n = 0
        if QMessageBox.question(self, APP_NAME, f"Usunąć zapamiętane miniatury ({human_size(n)})?\n"
                                "To tylko pamięć podręczna programu – zdjęcia nie są ruszane. "
                                "Miniatury zrobią się od nowa przy przeglądaniu.") != QMessageBox.Yes:
            return
        shutil.rmtree(THUMB_DIR, ignore_errors=True)
        self.model.cache.clear()
        self.model.order.clear()
        self.model.layoutChanged.emit()

    def set_place(self, key, ps):
        cur = self.st.places.get(key, "")
        place, ok = QInputDialog.getText(self, "Miejsce", f"Gdzie zrobiono zdjęcia z dnia {key[1:]}?\n"
                                         "(zapisane w programie – pliki zostają na swoim miejscu)", text=cur)
        if not ok:
            return
        place = place.strip()
        if place:
            self.st.places[key] = place
        else:
            self.st.places.pop(key, None)
        for p in self.photos:
            if p.event_dir == key:
                p.place = place
        self.st.save()
        self.rebuild_hay()
        self.refresh()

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
        for dct in (self.st.ratings, self.st.edits):
            for k in [k for k in dct if k.startswith(pre_old)]:
                dct[pre_new + k[len(pre_old):]] = dct.pop(k)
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
            "• Oceny: klawisze 1–5 (gwiazdki), 0 (bez oceny), X (odrzuć) – na miniaturach i w podglądzie.\n"
            "  Filtr „Ocena” pokazuje np. tylko najlepsze albo tylko odrzucone.\n"
            "• „✎ Edycja” (klawisz E): suwaki, Auto, style, LUT i presety Lightrooma, przed/po, Ctrl+Z.\n"
            "  Oryginał nie jest zmieniany. Edycja jest używana w podglądzie i przy eksporcie.\n"
            "• Ulubione (♥): klawisz F w podglądzie.\n"
            "• Porównanie: zaznacz 2–4 zdjęcia i naciśnij C (albo prawy klik → Porównaj).\n"
            "• Odrzucone (X) przeniesiesz do folderu „_Do usunięcia” w menu Więcej ▾ – program niczego nie kasuje.\n"
            "• W edytorze: osobne kolory, filtr połówkowy, zamazywanie (też automatyczne twarze), J (albo klik w histogram) – przepalenia.\n"
            "• W edytorze ✂ Kadruj (klawisz C): ramka z uchwytami, proporcje albo dokładne wymiary w px.\n"
            "  Kadr jest zapamiętany i widoczny w podglądzie, na miniaturze i przy eksporcie.\n"
            "• „ℹ Informacje” (w podglądzie klawisz I) – aparat, obiektyw, ISO, przysłona, czas, film: długość itd.\n"
            "• Prawy klik na zaznaczonych zdjęciach → „Kopiuj do folderu”.\n"
            "• RAW-y z parą JPG są schowane za JPG (oznaczone „RAW”) – w podglądzie przycisk „Pokaż RAW”.\n"
            "• Po dodaniu nowych zdjęć naciśnij F5.\n\n"
            "Program niczego nie usuwa. Zmienia tylko nazwy folderów, gdy dopisujesz miejsce.\n"
            f"Wersja {VERSION}"))

    def closeEvent(self, e):
        try:
            self.st.window = {"geom": bytes(self.saveGeometry().toBase64()).decode("ascii"),
                              "panele": self.split.sizes()}
        except Exception:
            pass
        self.st.save()
        super().closeEvent(e)

    def restore_window(self):
        g = self.st.window.get("geom")
        if g:
            from PySide6.QtCore import QByteArray
            try:
                self.restoreGeometry(QByteArray.fromBase64(g.encode("ascii")))
            except Exception:
                pass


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
    # polskie napisy w standardowych okienkach Qt (Tak/Nie, Anuluj, okna wyboru plików…)
    try:
        from PySide6.QtCore import QTranslator, QLibraryInfo, QLocale
        for name in ("qtbase", "qt"):
            tr = QTranslator(app)
            if tr.load(QLocale(QLocale.Polish, QLocale.Poland), name, "_",
                       QLibraryInfo.path(QLibraryInfo.TranslationsPath)):
                app.installTranslator(tr)
                break
    except Exception:
        pass
    app.setApplicationName(APP_NAME)
    app.setStyle("Fusion")
    app.setWindowIcon(make_icon())
    if not Settings().light:
        app.setPalette(dark_palette())
    w = MainWindow()
    w.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
