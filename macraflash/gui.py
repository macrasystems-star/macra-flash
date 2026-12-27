"""The window. It never touches a drive itself: it starts helper.py as administrator and shows what it reports."""
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import time

from PySide6.QtCore import QProcess, QRectF, QSettings, QSize, Qt, QThread, QTimer, Signal
from PySide6.QtGui import QColor, QFont, QFontDatabase, QIcon, QPainter, QPixmap
from PySide6.QtWidgets import (QApplication, QCheckBox, QComboBox, QFileDialog, QFrame, QGridLayout, QHBoxLayout,
                               QLabel, QLineEdit, QMainWindow, QMessageBox, QProgressBar, QPushButton, QScrollArea,
                               QSizePolicy, QStackedWidget, QVBoxLayout, QWidget)

from macraflash import __version__, drives, engine, images
from macraflash.drives import human

HERE = os.path.dirname(os.path.realpath(__file__))
ASSETS = os.path.join(os.path.dirname(HERE), "assets")
HELPER = os.path.join(HERE, "helper.py")

DARK = dict(bg="#07111a", panel="#0c1a26", base="#050c13", fg="#dcebf3", muted="#86a0b0", border="#1b3a4c",
            button="#0f2230", hover="#143243", accent="#22d3ee", accent_fg="#03131a", accent_hover="#67e3f5",
            track="#12293a", ok="#34d399", warn="#fbbf24", bad="#fb7185")
LIGHT = dict(bg="#eef3f7", panel="#ffffff", base="#ffffff", fg="#10222e", muted="#536875", border="#c3d1da",
             button="#f5f8fa", hover="#dff1f7", accent="#0e7490", accent_fg="#ffffff", accent_hover="#155e75",
             track="#d9e4ea", ok="#15803d", warn="#a15c00", bad="#be123c")
QSS = """
QWidget {{ color: {fg}; font-family: 'Noto Sans', 'Ubuntu', 'Segoe UI', sans-serif; font-size: 13px; }}
QMainWindow, QDialog, QMessageBox, #root {{ background: {bg}; }}
QScrollArea {{ background: {bg}; border: none; }}
#card {{ background: {panel}; border: 1px solid {border}; border-radius: 4px; }}
#card[drop="true"] {{ border-color: {accent}; background: {hover}; }}
#brand {{ font-size: 17px; font-weight: 600; }}
#title {{ font-size: 15px; font-weight: 600; }}
#step {{ background: {track}; color: {accent}; border-radius: 13px; font-weight: 600; }}
#muted {{ color: {muted}; }}
#big {{ font-size: 18px; font-weight: 600; }}
#warn {{ color: {warn}; }}  #bad {{ color: {bad}; }}  #ok {{ color: {ok}; }}
QLineEdit, QComboBox {{ background: {base}; border: 1px solid {border}; border-radius: 3px; padding: 8px 10px;
    selection-background-color: {accent}; selection-color: {accent_fg}; }}
QLineEdit:focus, QComboBox:focus {{ border-color: {accent}; }}
QComboBox {{ padding-right: 28px; }}
QComboBox::drop-down {{ border: none; width: 26px; }}
QComboBox::down-arrow {{ image: none; }}
QComboBox QAbstractItemView {{ background: {panel}; border: 1px solid {border};
    selection-background-color: {accent}; selection-color: {accent_fg}; }}
QPushButton {{ background: {button}; border: 1px solid {border}; border-radius: 3px; padding: 8px 14px; }}
QPushButton:hover {{ background: {hover}; border-color: {accent}; }}
QPushButton:focus {{ border-color: {accent}; }}
QPushButton:pressed {{ background: {track}; }}
QPushButton:disabled {{ color: {muted}; background: {bg}; border-color: {border}; }}
QPushButton#primary {{ background: {accent}; color: {accent_fg}; border-color: {accent}; font-weight: 600;
    font-size: 14px; padding: 10px 24px; }}
QPushButton#primary:hover {{ background: {accent_hover}; }}
QPushButton#primary:focus {{ border-color: {fg}; }}
QPushButton#primary:disabled {{ background: {track}; color: {muted}; border-color: {border}; }}
QPushButton#tab {{ background: transparent; border: none; border-bottom: 1px solid transparent; border-radius: 0;
    color: {muted}; padding: 8px 12px; }}
QPushButton#tab:hover, QPushButton#tab:focus {{ color: {fg}; }}
QPushButton#tab:checked {{ color: {accent}; border-bottom-color: {accent}; }}
QPushButton#link {{ background: transparent; border: none; color: {accent}; padding: 2px 0; text-align: left; }}
QPushButton#link:hover, QPushButton#link:focus {{ color: {accent_hover}; }}
QCheckBox {{ spacing: 8px; }}
QCheckBox::indicator {{ border: 1px solid {muted}; background: {base}; width: 14px; height: 14px; border-radius: 2px; }}
QCheckBox::indicator:checked {{ background: {accent}; border-color: {accent}; }}
QCheckBox:focus {{ color: {accent}; }}
QProgressBar {{ background: {track}; border: none; border-radius: 4px; height: 8px; }}
QProgressBar::chunk {{ background: {accent}; border-radius: 4px; }}
QScrollBar:vertical {{ background: {bg}; width: 10px; }}
QScrollBar::handle:vertical {{ background: {border}; border-radius: 4px; min-height: 30px; }}
QScrollBar::add-line, QScrollBar::sub-line, QScrollBar::add-page, QScrollBar::sub-page {{ background: none; height: 0; }}
QToolTip {{ background: {panel}; color: {fg}; border: 1px solid {border}; }}
"""
GLYPHS = dict(file="\uf15b", folder="\uf07c", usb="\uf8e9", refresh="\uf021", bolt="\uf0e7", check="\uf00c",
              ok="\uf058", bad="\uf057", warn="\uf071", eject="\uf052", stop="\uf04d", sun="\uf185", moon="\uf186",
              eraser="\uf12d", shield="\uf3ed", down="\uf078", back="\uf060", info="\uf05a")
STAGES = dict(prepare="Preparing the USB", format="Formatting the USB", write="Writing to the USB",
              finish="Finishing, keep the USB plugged in", verify="Checking the USB against the image",
              verify_windows="Checking the Windows files", test_write="Checking the USB: writing a test pattern",
              test_read="Checking the USB: reading it back")
FORMAT_CHOICES = (
    ("exfat", "exFAT: Windows, Mac and Linux, any file size"),
    ("fat32", "FAT32: TVs, car radios, cameras and older devices, files up to 4 GB"),
    ("ntfs", "NTFS: mainly for Windows, any file size"),
    ("fat", "FAT (FAT16): very old devices, USBs of 4 GB or less"),
    ("ext4", "ext4: Linux"),
    ("ext3", "ext3: Linux, older systems"),
    ("ext2", "ext2: Linux, no journal, fewer writes"),
)
FORMAT_TOOLS = dict(exfat=("mkfs.exfat", "exfatprogs"), fat32=("mkfs.fat", "dosfstools"), fat=("mkfs.fat", "dosfstools"),
                    ntfs=("mkfs.ntfs", "ntfs-3g"), ext4=("mkfs.ext4", "e2fsprogs"), ext3=("mkfs.ext3", "e2fsprogs"),
                    ext2=("mkfs.ext2", "e2fsprogs"))
FORMAT_NOTES = dict(
    fat32="Everything on the USB will be erased. Files bigger than 4 GB will not fit.",
    fat="Everything on the USB will be erased. Files bigger than 2 GB will not fit.",
    ntfs="Everything on the USB will be erased. Macs can read NTFS but not write to it.",
    ext4="Everything on the USB will be erased. Windows and Macs cannot open ext4.",
    ext3="Everything on the USB will be erased. Windows and Macs cannot open ext3.",
    ext2="Everything on the USB will be erased. Windows and Macs cannot open ext2.",
)
theme = dict(DARK)


def glyph_font(px):
    f = QFont(glyph_font.family)
    f.setPixelSize(px)
    f.setWeight(QFont.Black)
    f.setStyleStrategy(QFont.NoFontMerging)
    return f


glyph_font.family = ""


def icon(name, color=None, px=15):
    pix = QPixmap(QSize(px + 5, px + 5) * 2)
    pix.setDevicePixelRatio(2)
    pix.fill(Qt.transparent)
    p = QPainter(pix)
    p.setFont(glyph_font(px))
    p.setPen(QColor(theme[color or "fg"]))
    p.drawText(QRectF(0, 0, px + 5, px + 5), Qt.AlignCenter, GLYPHS[name])
    p.end()
    return QIcon(pix)


class Icon(QLabel):
    def __init__(self, name, color="accent", px=18):
        super().__init__()
        self.px = px
        self.set(name, color)

    def set(self, name, color):
        self.name, self.color = name, color
        self.refresh()

    def refresh(self):
        self.setPixmap(icon(self.name, self.color, self.px).pixmap(QSize(self.px + 5, self.px + 5)))


class Button(QPushButton):
    def __init__(self, text, glyph, slot, name="", color="fg"):
        super().__init__(text)
        self.glyph, self.color = glyph, "accent_fg" if name == "primary" else color
        self.setObjectName(name)
        self.setCursor(Qt.PointingHandCursor)
        self.clicked.connect(lambda: slot())
        self.refresh()

    def refresh(self):
        self.setIcon(icon(self.glyph, self.color if self.isEnabled() else "muted"))

    def changeEvent(self, event):
        super().changeEvent(event)
        if event.type() == event.Type.EnabledChange:
            self.refresh()


class ComboBox(QComboBox):
    """A styled combo box loses its arrow, so draw it."""

    def paintEvent(self, event):
        super().paintEvent(event)
        p = QPainter(self)
        p.setFont(glyph_font(10))
        p.setPen(QColor(theme["muted"]))
        p.drawText(QRectF(self.width() - 26, 0, 20, self.height()), Qt.AlignCenter, GLYPHS["down"])
        p.end()


class CheckBox(QCheckBox):
    def paintEvent(self, event):
        super().paintEvent(event)
        if self.isChecked():
            p = QPainter(self)
            p.setFont(glyph_font(9))
            p.setPen(QColor(theme["accent_fg"]))
            p.drawText(QRectF(0, 0, 16, self.height()), Qt.AlignCenter, GLYPHS["check"])
            p.end()


def label(text="", name="", wrap=True):
    w = QLabel(text)
    w.setObjectName(name)
    w.setWordWrap(wrap)
    w.setTextFormat(Qt.PlainText)
    return w


def row(*widgets, stretch=None):
    box = QHBoxLayout()
    box.setSpacing(10)
    for w in widgets:
        if w is None:
            box.addStretch(1)
        elif isinstance(w, QWidget):
            box.addWidget(w, 1 if w is stretch else 0)
        else:
            box.addLayout(w)
    return box


class Card(QFrame):
    def __init__(self, title, step=None):
        super().__init__(objectName="card")
        self.box = QVBoxLayout(self)
        self.box.setContentsMargins(18, 16, 18, 16)
        self.box.setSpacing(10)
        head = []
        if step:
            number = label(str(step), "step", False)
            number.setFixedSize(26, 26)
            number.setAlignment(Qt.AlignCenter)
            head.append(number)
        self.box.addLayout(row(*head, label(title, "title", False), None))

    def add(self, *items):
        for i in items:
            self.box.addWidget(i) if isinstance(i, QWidget) else self.box.addLayout(i)


class Work(QThread):
    """Runs one function off the window's thread. The function gets this object, to see stop and report progress."""
    result = Signal(object, object)
    percent = Signal(int)

    def __init__(self, fn, done):
        super().__init__()
        self.fn, self.stop = fn, False
        self.result.connect(done)

    def run(self):
        try:
            out, error = self.fn(self), None
        except Exception as e:
            out, error = None, e
        if not self.stop:
            self.result.emit(out, error)


def sha256(path, work):
    digest, done, total = hashlib.sha256(), 0, os.path.getsize(path) or 1
    with open(path, "rb") as f:
        while not work.stop and (data := f.read(4 * 1024 ** 2)):
            digest.update(data)
            done += len(data)
            work.percent.emit(done * 100 // total)
    return digest.hexdigest()


def published_hash(path):
    """The SHA-256 from a checksum file saved next to the image, if there is one."""
    folder, name = os.path.split(path)
    for candidate in (name + ".sha256", name + ".sha256sum", os.path.splitext(name)[0] + ".sha256",
                      "SHA256SUMS", "sha256sum.txt", "SHA256SUMS.txt", "CHECKSUM"):
        try:
            with open(os.path.join(folder, candidate), errors="replace") as f:
                text = f.read(1_000_000)
        except OSError:
            continue
        lines = [line for line in text.splitlines() if re.search(r"\b[0-9a-fA-F]{64}\b", line)]
        exact = [line for line in lines if name in line]
        if not exact and len(lines) == 1 and candidate.startswith(os.path.splitext(name)[0]) \
                and not re.sub(r"\b[0-9a-fA-F]{64}\b", "", lines[0]).strip():
            exact = lines
        if exact:
            return re.search(r"\b[0-9a-fA-F]{64}\b", exact[0])[0].lower()
    return ""


class DrivePicker(QWidget):
    """The list of USB drives. Both pages have one and the window keeps them up to date."""
    changed = Signal()

    def __init__(self):
        super().__init__()
        self.found, self.shown = [], None
        self.combo = ComboBox()
        self.combo.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
        self.combo.setAccessibleName("USB drive")
        self.combo.currentIndexChanged.connect(lambda _: self.changed.emit())
        self.external = CheckBox("Show external hard drives")
        self.external.toggled.connect(lambda _: self.update_list(self.found))
        box = QVBoxLayout(self)
        box.setContentsMargins(0, 0, 0, 0)
        box.setSpacing(10)
        box.addWidget(self.combo)
        box.addWidget(self.external)

    def drive(self):
        return self.combo.currentData()

    def update_list(self, found):
        self.found = found
        visible = [d for d in found if d.removable or self.external.isChecked()]
        key = [(d.path, d.size, d.serial, d.title) for d in visible]
        if key == self.shown:
            for i, d in enumerate(visible):
                self.combo.setItemData(i, d)      # mounts may have changed
            return
        self.shown, before = key, self.drive()
        self.combo.blockSignals(True)
        self.combo.clear()
        for d in visible:
            self.combo.addItem(d.title, d)
        if not visible:
            self.combo.addItem("No USB found. Plug one in and it appears here.", None)
        elif len(visible) > 1:
            same = [i for i, d in enumerate(visible) if before and (d.path, d.size, d.serial) ==
                    (before.path, before.size, before.serial)]
            if not same:      # never guess between several drives
                self.combo.insertItem(0, "Choose a USB drive", None)
            self.combo.setCurrentIndex(same[0] if same else 0)
        self.combo.setEnabled(bool(visible))
        self.combo.blockSignals(False)
        self.changed.emit()


class Window(QMainWindow):
    def __init__(self):
        super().__init__()
        self.settings = QSettings("Macra Systems", "Macra Flash")
        self.info = self.proc = self.work = self.hash_work = self.drive = None
        self.threads = set()
        self.outcome, self.restoring, self.hash_state, self.checked = None, False, "", False
        self.setWindowTitle("Macra Flash")
        self.setWindowIcon(QIcon(os.path.join(ASSETS, "macra-flash.png")))
        self.setAcceptDrops(True)
        self.resize(820, 640)
        self.setMinimumSize(600, 420)

        self.tabs = [Button("Create bootable USB", "bolt", lambda: self.show_page(0), "tab", "muted"),
                     Button("Format USB", "eraser", lambda: self.show_page(1), "tab", "muted")]
        for t in self.tabs:
            t.setCheckable(True)
        self.theme_button = Button("", "sun", self.toggle_theme)
        self.theme_button.setToolTip("Light or dark")
        self.theme_button.setAccessibleName("Switch between light and dark")
        logo = QLabel()
        logo.setPixmap(QIcon(os.path.join(ASSETS, "macra-flash.png")).pixmap(28, 28))
        self.pages = QStackedWidget()
        for page in (self.create_page(), self.restore_page(), self.progress_page(), self.result_page()):
            scroll = QScrollArea(widgetResizable=True)
            scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
            page.setObjectName("root")
            scroll.setWidget(page)
            self.pages.addWidget(scroll)
        root = QWidget(objectName="root")
        box = QVBoxLayout(root)
        box.setContentsMargins(18, 12, 18, 12)
        box.setSpacing(12)
        box.addLayout(row(logo, label("Macra Flash", "brand", False), *self.tabs, None, self.theme_button))
        box.addWidget(self.pages, 1)
        box.addWidget(label(f"Version {__version__}. Macra Systems", "muted"))
        self.setCentralWidget(root)

        self.apply_theme(self.settings.value("theme", "dark"))
        self.show_page(0)
        self.scan_timer = QTimer(self, interval=2000)
        self.scan_timer.timeout.connect(self.scan)
        self.scan_timer.start()
        self.scan()

    # ----- pages ---------------------------------------------------------------------------------------
    def create_page(self):
        page = QWidget()
        box = QVBoxLayout(page)
        box.setContentsMargins(0, 0, 0, 0)
        box.setSpacing(12)

        self.image_card = Card("Choose the image", 1)
        self.image_name = label("Drop an ISO or disk image here, or browse for it.")
        self.image_info = label("ISO, IMG, and compressed XZ, GZ, BZ2, ZST or ZIP", "muted")
        self.image_warn = label("", "warn")
        self.browse = Button("Browse", "folder", self.pick_image)
        text = QVBoxLayout()
        text.addWidget(self.image_name)
        text.addWidget(self.image_info)
        line = row(text, self.browse)
        line.setStretch(0, 1)
        self.hash_link = Button("Check the download (SHA-256)", "shield", self.open_hash, "link", "accent")
        self.hash_row = QWidget()
        self.hash_edit = QLineEdit(placeholderText="Paste the SHA-256 from the download page", clearButtonEnabled=True)
        self.hash_edit.textChanged.connect(lambda _: self.hash_result.setText(""))
        self.hash_edit.returnPressed.connect(self.check_hash)
        self.hash_button = Button("Check", "check", self.check_hash)
        self.hash_result = label("", "muted")
        self.hash_result.setTextInteractionFlags(Qt.TextSelectableByMouse)
        inner = QVBoxLayout(self.hash_row)
        inner.setContentsMargins(0, 0, 0, 0)
        inner.addLayout(row(self.hash_edit, self.hash_button, stretch=self.hash_edit))
        inner.addWidget(self.hash_result)
        self.image_card.add(line, self.image_warn, self.hash_link, self.hash_row)
        for w in (self.image_warn, self.hash_link, self.hash_row):
            w.hide()

        usb_card = Card("Choose the USB", 2)
        self.picker = DrivePicker()
        self.picker.changed.connect(self.refresh_state)
        usb_card.add(self.picker)

        go = Card("Write it", 3)
        self.verify = CheckBox("Check the USB after writing (recommended)")
        self.verify.setChecked(True)
        self.hint = label("", "muted")
        self.start = Button("Start", "bolt", self.start_create, "primary")
        go.add(self.verify, row(self.hint, self.start, stretch=self.hint))
        box.addWidget(self.image_card)
        box.addWidget(usb_card)
        box.addWidget(go)
        box.addStretch(1)
        return page

    def restore_page(self):
        page = QWidget()
        box = QVBoxLayout(page)
        box.setContentsMargins(0, 0, 0, 0)
        card = Card("Format a USB")
        card.add(label("Erases the USB and formats it, so it can store files. "
                       "Also makes a bootable USB normal again.", "muted"))
        self.restore_picker = DrivePicker()
        self.restore_picker.changed.connect(self.refresh_state)
        self.fs = ComboBox()
        for value, text in FORMAT_CHOICES:
            self.fs.addItem(text, value)
        self.fs.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
        self.fs.setAccessibleName("Format")
        self.fs.currentIndexChanged.connect(self.format_changed)
        self.fs_name = QLineEdit("USB", maxLength=11)
        self.fs_name.setAccessibleName("Name")
        grid = QGridLayout()
        grid.setSpacing(10)
        grid.addWidget(label("Format", "muted", False), 0, 0)
        grid.addWidget(label("Name", "muted", False), 0, 1)
        grid.addWidget(self.fs, 1, 0)
        grid.addWidget(self.fs_name, 1, 1)
        grid.setColumnStretch(0, 3)
        grid.setColumnStretch(1, 1)
        self.check_usb = CheckBox("Check the whole USB for bad sectors and a fake size (slow)")
        self.check_usb.setToolTip("Writes to every part of the USB and reads it back before formatting.")
        self.restore_hint = label("", "muted")
        self.restore_start = Button("Erase and format", "eraser", self.start_restore, "primary")
        card.add(self.restore_picker, grid, self.check_usb,
                 row(self.restore_hint, self.restore_start, stretch=self.restore_hint))
        box.addWidget(card)
        box.addStretch(1)
        return page

    def format_changed(self):
        fs = self.fs.currentData()
        self.fs_name.setMaxLength(engine.FORMATS[fs][1])
        self.refresh_state()

    def progress_page(self):
        page = QWidget()
        box = QVBoxLayout(page)
        box.setContentsMargins(0, 0, 0, 0)
        card = Card("Working")
        self.stage = label("", "big")
        self.target = label("", "muted")
        self.bar = QProgressBar(textVisible=False)
        self.bar.setAccessibleName("Progress")
        self.percent, self.speed = label("", wrap=False), label("", "muted", False)
        self.cancel_button = Button("Cancel", "stop", self.cancel)
        card.add(self.stage, self.target, self.bar, row(self.percent, None, self.speed),
                 row(label("Do not unplug the USB.", "muted", False), None, self.cancel_button))
        box.addWidget(card)
        box.addStretch(1)
        return page

    def result_page(self):
        page = QWidget()
        box = QVBoxLayout(page)
        box.setContentsMargins(0, 0, 0, 0)
        card = Card("Result")
        self.result_icon, self.result_title = Icon("ok", "ok", 30), label("", "big")
        self.result_text = label("")
        self.eject = Button("Eject USB", "eject", self.eject_drive, "primary")
        self.again = Button("Back", "back", self.go_back)
        card.add(row(self.result_icon, self.result_title, stretch=self.result_title), self.result_text,
                 row(None, self.again, self.eject))
        box.addWidget(card)
        box.addStretch(1)
        return page

    def show_page(self, index):
        self.pages.setCurrentIndex(index)
        for i, t in enumerate(self.tabs):
            if index < 2:
                t.setChecked(i == index)
            t.setEnabled(index != 2)

    def toggle_theme(self):
        name = "light" if self.settings.value("theme", "dark") == "dark" else "dark"
        self.settings.setValue("theme", name)
        self.apply_theme(name)

    def apply_theme(self, name):
        theme.update(LIGHT if name == "light" else DARK)
        self.theme_button.glyph = "moon" if name == "light" else "sun"
        QApplication.instance().setStyleSheet(QSS.format(**theme))
        for w in self.findChildren(Button) + self.findChildren(Icon):
            w.refresh()

    # ----- image ---------------------------------------------------------------------------------------
    def background(self, fn, done):
        work = Work(fn, done)
        self.threads.add(work)
        work.finished.connect(lambda: self.threads.discard(work))
        work.start()
        return work

    def dropped(self, event):
        urls = event.mimeData().urls()
        return urls[0].toLocalFile() if urls and not self.proc and self.pages.currentIndex() != 2 else ""

    def set_drop(self, on):
        self.image_card.setProperty("drop", on)
        self.image_card.style().polish(self.image_card)

    def dragEnterEvent(self, event):
        if self.dropped(event):
            self.show_page(0)
            self.set_drop(True)
            event.acceptProposedAction()

    def dragLeaveEvent(self, event):
        self.set_drop(False)

    def dropEvent(self, event):
        self.set_drop(False)
        if path := self.dropped(event):
            self.load_image(path)

    def pick_image(self):
        folder = self.settings.value("folder", os.path.expanduser("~/Downloads"))
        path, _ = QFileDialog.getOpenFileName(self, "Choose an image", folder, images.FILTER)
        if path:
            self.load_image(path)

    def load_image(self, path):
        path = os.path.abspath(path)
        for w in (self.work, self.hash_work):
            if w:
                w.stop = True
        self.info, self.hash_work, self.hash_state = None, None, ""
        self.settings.setValue("folder", os.path.dirname(path))
        self.image_name.setText(os.path.basename(path))
        self.image_info.setText("Reading the image...")
        for w in (self.image_warn, self.hash_link, self.hash_row):
            w.hide()
        self.hash_edit.clear()
        self.hash_button.setEnabled(True)
        self.refresh_state()
        self.work = self.background(lambda _: images.inspect(path), self.image_loaded)

    def image_loaded(self, info, error):
        self.work = None
        if error:
            if isinstance(error, OSError):
                error = f"This file cannot be opened: {error.strerror}."
            elif not isinstance(error, images.ImageError):
                error = f"This file cannot be read: {error}"
            self.image_info.setText("Choose another file.")
            self.image_warn.setText(str(error))
            self.image_warn.show()
        else:
            self.info = info
            how = "files are copied to a formatted USB, starts on UEFI computers" if info.mode == "files" \
                else "copied exactly as it is"
            self.image_info.setText(f"{info.kind}, {human(info.size)}. {how[0].upper()}{how[1:]}.")
            self.image_warn.setText("\n".join(info.warnings))
            self.image_warn.setVisible(bool(info.warnings))
            self.hash_link.show()
            if found := published_hash(info.path):
                self.open_hash()
                self.hash_edit.setText(found)
                self.hash_result.setText("Checksum file found next to the image. Press Check to compare.")
        self.refresh_state()

    def open_hash(self):
        self.hash_link.hide()
        self.hash_row.show()
        self.hash_edit.setFocus()

    def set_hash_result(self, text, kind):
        self.hash_result.setObjectName(kind)
        self.hash_result.style().polish(self.hash_result)
        self.hash_result.setText(text)

    def check_hash(self):
        if not self.info or self.hash_work:
            return
        expected = "".join(self.hash_edit.text().split()).lower().removeprefix("sha256:")
        if expected and not re.fullmatch(r"[0-9a-f]{64}", expected):
            self.set_hash_result("A SHA-256 has exactly 64 characters, 0 to 9 and a to f.", "warn")
            return
        path = self.info.path
        self.hash_button.setEnabled(False)

        def done(digest, error):
            self.hash_work, self.hash_state = None, ""
            self.hash_button.setEnabled(True)
            if error:
                self.set_hash_result(f"The file could not be read: {error}", "bad")
            elif not expected:
                self.set_hash_result(f"SHA-256: {digest}", "muted")
            elif digest == expected:
                self.set_hash_result("It matches. The download is complete and unchanged.", "ok")
            else:
                self.hash_state = "bad"
                self.set_hash_result("It does not match. Download the image again before using it.", "bad")
            self.refresh_state()
        self.hash_work = self.background(lambda w: sha256(path, w), done)
        self.hash_work.percent.connect(lambda n: self.hash_work and self.set_hash_result(f"Checking: {n}%", "muted"))

    # ----- drives and the start button -----------------------------------------------------------------
    def scan(self):
        if self.proc or getattr(self, "scanning", False):
            return
        self.scanning = True

        def done(found, error):
            self.scanning = False
            for p in (self.picker, self.restore_picker):
                p.update_list(found or [])
        self.background(lambda _: drives.list_drives(), done)

    def refresh_state(self):
        drive, info, problem = self.picker.drive(), self.info, ""
        if not info:
            problem = "Choose an image first."
        elif not drive:
            problem = "Plug in or choose a USB drive."
        elif info.written > drive.size:
            problem = f"This USB is too small. The image needs {human(info.written)}."
        self.start.setEnabled(not problem)
        self.hint.setText(problem or "Everything on the USB will be erased.")
        drive, fs, problem = self.restore_picker.drive(), self.fs.currentData(), ""
        if not drive:
            problem = "Plug in or choose a USB drive."
        elif fs == "fat" and drive.size - 1024 ** 2 > engine.FORMATS["fat"][2]:
            problem = "FAT works only on USBs of 4 GB or less. Choose FAT32 or exFAT."
        self.restore_start.setEnabled(not problem)
        self.restore_hint.setText(problem or FORMAT_NOTES.get(fs, "Everything on the USB will be erased."))

    def confirm(self, drive, action, extra=""):
        box = QMessageBox(self)
        box.setWindowTitle("Macra Flash")
        box.setTextFormat(Qt.PlainText)
        box.setIconPixmap(icon("warn", "warn", 34).pixmap(39, 39))
        box.setText(f"Erase everything on this USB?\n\n{drive.title}")
        box.setInformativeText((extra + "\n\n" if extra else "") + "The files on it cannot be recovered.")
        yes = box.addButton(action, QMessageBox.DestructiveRole)
        no = box.addButton("Keep the files", QMessageBox.RejectRole)
        box.setDefaultButton(no)
        box.setEscapeButton(no)
        box.exec()
        return box.clickedButton() is yes

    def start_create(self):
        drive, info = self.picker.drive(), self.info
        if not drive or not info:
            return
        try:
            if drives.holds_file(drive, info.path):
                self.hint.setText("The image is stored on this USB. Copy it to the computer first.")
                return
        except OSError:
            self.hint.setText("The image file is gone. Choose it again.")
            return
        missing = [(p, pkg) for p, pkg in (("mkfs.fat", "dosfstools"), ("wimlib-imagex", "wimtools"))
                   if info.mode == "files" and not self.has_tool(p) and (info.windows or p == "mkfs.fat")]
        if missing:
            self.hint.setText(f"Install the package {missing[0][1]} first.")
            return
        notes = list(info.warnings)
        if self.hash_state == "bad":
            notes.insert(0, "The SHA-256 check of this image failed.")
        if not self.confirm(drive, "Erase and write", "\n".join(notes)):
            return
        self.checked = False
        args = [info.mode, "--image", info.path, "--label", info.label]
        self.run_helper(drive, args + ([] if self.verify.isChecked() else ["--no-verify"]), False)

    def start_restore(self):
        drive, fs = self.restore_picker.drive(), self.fs.currentData()
        if not drive:
            return
        tool, package = FORMAT_TOOLS[fs]
        if not self.has_tool(tool):
            QMessageBox.information(self, "Macra Flash", f"Install the package {package} first.")
            return
        check = self.checked = self.check_usb.isChecked()
        extra = "The check writes to the whole USB and reads it back. It can take an hour or more." if check else ""
        if self.confirm(drive, "Erase and format", extra):
            args = ["restore", "--filesystem", fs, "--label", self.fs_name.text()]
            self.run_helper(drive, args + (["--check"] if check else []), True)

    @staticmethod
    def has_tool(name):
        return shutil.which(name, path="/usr/sbin:/usr/bin:/sbin:/bin")

    # ----- the helper ----------------------------------------------------------------------------------
    def run_helper(self, drive, args, restoring):
        self.drive, self.restoring, self.outcome, self.cancelling = drive, restoring, None, False
        self.buffer = b""
        self.stage.setText("Waiting for your password")
        self.target.setText(drive.title)
        self.percent.setText("")
        self.speed.setText("")
        self.bar.setRange(0, 0)
        self.cancel_button.setEnabled(True)
        self.show_page(2)
        p = self.proc = QProcess(self)
        p.setProcessChannelMode(QProcess.SeparateChannels)
        p.readyReadStandardOutput.connect(self.read_helper)
        p.finished.connect(self.helper_finished)
        p.errorOccurred.connect(self.helper_failed)
        # "=" keeps a label or serial that starts with "-" from being read as an option
        pairs, i = [args[0]], 1
        while i < len(args):
            if args[i] in ("--no-verify", "--check"):
                pairs.append(args[i])
                i += 1
            else:
                pairs.append(f"{args[i]}={args[i + 1]}")
                i += 2
        p.start("pkexec", [HELPER, *pairs, f"--device={drive.path}", f"--size={drive.size}",
                           f"--serial={drive.serial}"])

    def read_helper(self):
        self.buffer += bytes(self.proc.readAllStandardOutput())
        *lines, self.buffer = self.buffer.split(b"\n")
        for line in lines:
            try:
                message = json.loads(line)
            except ValueError:
                continue
            kind = message.get("event")
            if kind == "stage":
                self.started = None
                if not self.cancelling:
                    self.stage.setText(STAGES.get(message["stage"], "Working"))
                self.bar.setRange(0, 0)
                self.percent.setText("")
                self.speed.setText("")
            elif kind == "progress":
                self.show_progress(message["done"], message["total"])
            elif kind in ("done", "cancelled", "error"):
                self.outcome = message

    def show_progress(self, done, total):
        now = time.monotonic()
        if self.started is None:
            self.started = (now, done)
        self.bar.setRange(0, 1000)
        self.bar.setValue(int(done * 1000 / max(total, 1)))
        self.percent.setText(f"{done * 100 // max(total, 1)}%, {human(done)} of {human(total)}")
        seconds, moved = now - self.started[0], done - self.started[1]
        if seconds > 3 and moved > 0:
            left = (total - done) * seconds / moved
            when = "less than a minute left" if left < 60 else f"about {round(left / 60)} min left"
            self.speed.setText(f"{human(moved / seconds)}/s, {when}")

    def cancel(self):
        if not self.proc:
            return
        self.cancelling = True
        self.cancel_button.setEnabled(False)
        self.stage.setText("Stopping safely")
        self.proc.write(b"cancel\n")
        self.proc.closeWriteChannel()

    def helper_failed(self, error):
        if error == QProcess.FailedToStart:
            self.outcome = dict(event="error", message="Administrator access is not available (pkexec is missing).")
            self.helper_finished(1)

    def helper_finished(self, code, *_):
        if not self.proc:
            return
        self.read_helper()
        stderr = bytes(self.proc.readAllStandardError()).decode(errors="replace").strip()
        self.proc.deleteLater()
        self.proc = None
        outcome = self.outcome
        if not outcome and code in (126, 127):
            if code == 126 or "dismissed" in stderr:      # the password window was closed: nothing happened
                self.show_page(1 if self.restoring else 0)
                return
            outcome = dict(event="error", message="Administrator access was refused. Nothing was changed.")
        outcome = outcome or dict(event="error", message=stderr.splitlines()[-1] if stderr else "The writer stopped.")
        kind, ok = outcome["event"], outcome["event"] == "done"
        self.result_icon.set(*{"done": ("ok", "ok"), "cancelled": ("info", "warn")}.get(kind, ("bad", "bad")))
        if ok and self.restoring:
            title, text = "The USB is ready to use", "It is empty and can store files again."
            if self.checked:
                text += " The check found no bad sectors, and the size is real."
        elif ok:
            title = "Your bootable USB is ready"
            text = "To use it, restart the computer with the USB plugged in and open the boot menu. " \
                   "The key is usually F12, F9, F10 or Esc. Then choose the USB."
            if self.info and self.info.windows:
                text += " Choose the entry marked UEFI."
        elif kind == "cancelled":
            title = "Cancelled"
            text = "The USB may be half written. Use Format USB to make it normal again."
        else:
            title, text = "It did not work", outcome["message"]
        self.result_title.setText(title)
        self.result_text.setText(text)
        self.eject.setVisible(ok)
        self.eject.setEnabled(True)
        self.show_page(3)
        QApplication.alert(self)
        self.scan()

    def go_back(self):
        self.show_page(1 if self.restoring else 0)

    def eject_drive(self):
        path = self.drive.path
        self.eject.setEnabled(False)

        def work(_):
            for d in drives.list_drives():
                if d.path == path:
                    for where in d.mounts:
                        dev = subprocess.run(["findmnt", "-no", "SOURCE", "--mountpoint", where],
                                             capture_output=True, text=True).stdout.strip()
                        subprocess.run(["udisksctl", "unmount", "-b", dev, "--no-user-interaction"], capture_output=True)
            return subprocess.run(["udisksctl", "power-off", "-b", path, "--no-user-interaction"],
                                  capture_output=True).returncode

        def done(code, error):
            if code or error:
                self.eject.setEnabled(True)
                self.result_text.setText("The USB could not be ejected because it is in use. "
                                         "Eject it from the file manager.")
            else:
                self.result_text.setText("You can unplug the USB now.")
        self.background(work, done)

    def closeEvent(self, event):
        if self.proc:
            box = QMessageBox(self)
            box.setWindowTitle("Macra Flash")
            box.setText("The USB is still being written. Stop and leave it unfinished?")
            stop = box.addButton("Stop writing", QMessageBox.DestructiveRole)
            stay = box.addButton("Keep writing", QMessageBox.RejectRole)
            box.setDefaultButton(stay)
            box.setEscapeButton(stay)
            box.exec()
            if box.clickedButton() is not stop and self.proc:
                event.ignore()
                return
            if self.proc:
                self.cancel()
                self.proc.waitForFinished(30000)
        self.scan_timer.stop()
        for w in list(self.threads):
            w.stop = True
            w.wait(20000)
        event.accept()


def main():
    app = QApplication(sys.argv)
    app.setApplicationName("Macra Flash")
    app.setDesktopFileName("macra-flash")
    app.setStyle("Fusion")
    fid = QFontDatabase.addApplicationFont(os.path.join(ASSETS, "fa-solid-900.ttf"))
    glyph_font.family = (QFontDatabase.applicationFontFamilies(fid) or [""])[0]
    window = Window()
    window.show()
    files = [a for a in sys.argv[1:] if not a.startswith("-")]
    if files:
        window.load_image(files[0])
    sys.exit(app.exec())
