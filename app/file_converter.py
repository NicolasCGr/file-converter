#!/usr/bin/env python3
"""
File Converter - a local, private file converter with a drag-and-drop window.

Run directly with:  python3 file_converter.py  [files...]
(install.sh wraps this in "File Converter.app" so it opens like any Mac app.)
"""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import converter_core as core  # noqa: E402


def _mac_set_app_name() -> None:
    """Make the menu bar say 'File Converter' instead of 'Python'."""
    if sys.platform != "darwin":
        return
    try:
        from Foundation import NSBundle
        bundle = NSBundle.mainBundle()
        info = bundle.localizedInfoDictionary() or bundle.infoDictionary()
        if info is not None:
            info["CFBundleName"] = core.APP_NAME
    except Exception:
        pass


_mac_set_app_name()

from PySide6.QtCore import QEvent, QFileInfo, QSettings, QSize, Qt, QThread, QUrl, Signal  # noqa: E402
from PySide6.QtGui import (QAction, QColor, QDesktopServices, QFont, QIcon, QKeySequence,  # noqa: E402
                           QPainter, QPalette)
from PySide6.QtWidgets import (QAbstractItemView, QApplication, QButtonGroup, QCheckBox,  # noqa: E402
                               QComboBox, QDialog, QDialogButtonBox, QFileDialog,
                               QFileIconProvider, QFormLayout, QHBoxLayout, QHeaderView, QLabel,
                               QMainWindow, QMenu, QMessageBox, QProgressBar, QPushButton,
                               QRadioButton, QSizePolicy, QSlider, QTextBrowser, QTreeWidget,
                               QTreeWidgetItem, QVBoxLayout, QWidget)

IS_MAC = sys.platform == "darwin"
FINDER = "Finder" if IS_MAC else "folder"
PATH_ROLE = Qt.UserRole
OUTPUTS_ROLE = Qt.UserRole + 1
COL_NAME, COL_TYPE, COL_SIZE, COL_STATUS = range(4)


def human_size(n: int) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024
    return f"{n:.1f} GB"


def reveal_in_finder(path: Path) -> None:
    if IS_MAC:
        subprocess.run(["open", "-R", str(path)])
    else:
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(path.parent)))


def open_file(path: Path) -> None:
    if IS_MAC:
        subprocess.run(["open", str(path)])
    else:
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(path)))


def compatible(path: Path, target: str) -> bool:
    return target in core.targets_for(path) or core.norm_ext(path.suffix) == target


# --------------------------------------------------------------------------
# Background worker
# --------------------------------------------------------------------------
class Worker(QThread):
    event = Signal(str, int, object)
    batch_finished = Signal(object, object)

    def __init__(self, files, target, opts, out_dir):
        super().__init__()
        self.files, self.target, self.opts, self.out_dir = files, target, opts, out_dir
        self.cancel_token = core.CancelToken()

    def run(self):
        results, combined = [], None
        try:
            results, combined = core.run_batch(
                self.files, self.target, self.opts, self.out_dir, self.cancel_token,
                on_event=lambda kind, i, payload: self.event.emit(kind, i, payload))
        except Exception as e:  # never let the thread die silently
            self.event.emit("fatal", -1, str(e))
        self.batch_finished.emit(results, combined)


# --------------------------------------------------------------------------
# Drop-zone file list
# --------------------------------------------------------------------------
class FileList(QTreeWidget):
    files_dropped = Signal(list)
    delete_pressed = Signal()

    def __init__(self, icon: QIcon):
        super().__init__()
        self.setObjectName("fileList")
        self._icon = icon
        self.setColumnCount(4)
        self.setHeaderLabels(["File", "Type", "Size", "Status"])
        self.setRootIsDecorated(False)
        self.setUniformRowHeights(True)
        self.setAlternatingRowColors(True)
        self.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.setAcceptDrops(True)
        self.viewport().setAcceptDrops(True)
        self.setDropIndicatorShown(False)
        self.setIconSize(QSize(18, 18))
        h = self.header()
        h.setStretchLastSection(False)
        h.setSectionResizeMode(COL_NAME, QHeaderView.Stretch)
        h.setSectionResizeMode(COL_TYPE, QHeaderView.ResizeToContents)
        h.setSectionResizeMode(COL_SIZE, QHeaderView.ResizeToContents)
        h.setSectionResizeMode(COL_STATUS, QHeaderView.Interactive)
        h.resizeSection(COL_STATUS, 210)
        self.setHeaderHidden(True)
        self.setMinimumHeight(190)

    # drag & drop -----------------------------------------------------------
    def _set_drag(self, on: bool):
        self.setProperty("dragActive", on)
        self.style().unpolish(self)
        self.style().polish(self)
        self.viewport().update()

    def dragEnterEvent(self, e):
        if e.mimeData().hasUrls():
            e.acceptProposedAction()
            self._set_drag(True)
        else:
            e.ignore()

    def dragMoveEvent(self, e):
        if e.mimeData().hasUrls():
            e.acceptProposedAction()
        else:
            e.ignore()

    def dragLeaveEvent(self, e):
        self._set_drag(False)

    def dropEvent(self, e):
        paths = [u.toLocalFile() for u in e.mimeData().urls() if u.isLocalFile()]
        self._set_drag(False)
        if paths:
            e.acceptProposedAction()
            self.files_dropped.emit(paths)

    def keyPressEvent(self, e):
        if e.key() in (Qt.Key_Delete, Qt.Key_Backspace):
            self.delete_pressed.emit()
        else:
            super().keyPressEvent(e)

    # empty-state hint ------------------------------------------------------
    def paintEvent(self, e):
        super().paintEvent(e)
        if self.topLevelItemCount():
            return
        p = QPainter(self.viewport())
        p.setRenderHint(QPainter.Antialiasing)
        r = self.viewport().rect()
        pal = self.palette()
        size = 64
        top = r.center().y() - 62
        p.setOpacity(0.9)
        p.drawPixmap(r.center().x() - size // 2, top, self._icon.pixmap(size, size))
        p.setOpacity(1.0)
        f = QFont(self.font())
        f.setPointSizeF(f.pointSizeF() + 5)
        f.setBold(True)
        p.setFont(f)
        p.setPen(pal.color(QPalette.Text))
        p.drawText(r.adjusted(0, top + size + 10 - r.top(), 0, 0), Qt.AlignHCenter | Qt.AlignTop,
                   "Drop files or folders here")
        f2 = QFont(self.font())
        p.setFont(f2)
        p.setPen(pal.color(QPalette.PlaceholderText))
        p.drawText(r.adjusted(20, top + size + 40 - r.top(), -20, 0), Qt.AlignHCenter | Qt.AlignTop,
                   "or click “Add Files…” — photos (HEIC, JPG, PNG…), PDF, Word, Excel,\n"
                   "PowerPoint, Markdown, CSV, MP3, WAV, MP4, MOV and more")
        p.end()


# --------------------------------------------------------------------------
# Main window
# --------------------------------------------------------------------------
class MainWindow(QMainWindow):
    def __init__(self, icon: QIcon):
        super().__init__()
        self.icon = icon
        self.settings = QSettings("FileConverter", "FileConverter")
        self.worker: Worker | None = None
        self.last_outputs: list[Path] = []
        self.icon_provider = QFileIconProvider()
        self.setWindowTitle(core.APP_NAME)
        self.setWindowIcon(icon)
        self.resize(820, 640)
        self.setMinimumSize(660, 540)
        self._build_ui()
        self._build_menus()
        self._load_settings()
        self.refresh_targets()

    # ---------------------------------------------------------------- UI --
    def _build_ui(self):
        central = QWidget()
        self.setCentralWidget(central)
        v = QVBoxLayout(central)
        v.setContentsMargins(20, 16, 20, 10)
        v.setSpacing(10)

        title = QLabel(core.APP_NAME)
        tf = title.font()
        tf.setPointSizeF(tf.pointSizeF() + 9)
        tf.setBold(True)
        title.setFont(tf)
        subtitle = QLabel("Convert photos, documents, spreadsheets, audio and video — privately, "
                          "right on your computer.")
        subtitle.setWordWrap(True)
        subtitle.setForegroundRole(QPalette.PlaceholderText)
        head = QVBoxLayout()
        head.setSpacing(2)
        head.addWidget(title)
        head.addWidget(subtitle)
        v.addLayout(head)

        self.list = FileList(self.icon)
        self.list.files_dropped.connect(self.add_paths)
        self.list.delete_pressed.connect(self.remove_selected)
        self.list.itemDoubleClicked.connect(self._on_double_click)
        self.list.setContextMenuPolicy(Qt.CustomContextMenu)
        self.list.customContextMenuRequested.connect(self._context_menu)
        self.list.itemSelectionChanged.connect(self._update_buttons)
        v.addWidget(self.list, 1)

        row = QHBoxLayout()
        self.add_btn = QPushButton("Add Files…")
        self.add_btn.clicked.connect(self.choose_files)
        self.add_dir_btn = QPushButton("Add Folder…")
        self.add_dir_btn.clicked.connect(self.choose_folder)
        self.remove_btn = QPushButton("Remove")
        self.remove_btn.clicked.connect(self.remove_selected)
        self.clear_btn = QPushButton("Clear All")
        self.clear_btn.clicked.connect(self.clear_all)
        self.count_label = QLabel("")
        self.count_label.setForegroundRole(QPalette.PlaceholderText)
        for w in (self.add_btn, self.add_dir_btn, self.remove_btn, self.clear_btn):
            row.addWidget(w)
        row.addStretch(1)
        row.addWidget(self.count_label)
        v.addLayout(row)

        # --- settings form ---
        self.form = QFormLayout()
        self.form.setLabelAlignment(Qt.AlignRight | Qt.AlignVCenter)
        self.form.setFieldGrowthPolicy(QFormLayout.AllNonFixedFieldsGrow)
        self.form.setHorizontalSpacing(12)
        self.form.setVerticalSpacing(8)

        self.target_combo = QComboBox()
        self.target_combo.setMinimumWidth(320)
        self.target_combo.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.target_combo.currentIndexChanged.connect(self.update_options)
        self.form.addRow("Convert to:", self.target_combo)

        qrow = QHBoxLayout()
        self.quality_slider = QSlider(Qt.Horizontal)
        self.quality_slider.setRange(10, 100)
        self.quality_slider.setValue(90)
        self.quality_slider.setMaximumWidth(260)
        self.quality_value = QLabel("90")
        self.quality_value.setMinimumWidth(110)
        self.quality_slider.valueChanged.connect(self._quality_changed)
        qrow.addWidget(self.quality_slider)
        qrow.addWidget(self.quality_value)
        qrow.addStretch(1)
        self.quality_row = QWidget()
        self.quality_row.setLayout(qrow)
        qrow.setContentsMargins(0, 0, 0, 0)
        self.form.addRow("Quality:", self.quality_row)

        self.page_combo = QComboBox()
        self.page_combo.addItem("US Letter (8.5 × 11 in)", "letter")
        self.page_combo.addItem("A4 (210 × 297 mm)", "a4")
        self.page_combo.addItem("Same size as the image (no margins)", "fit")
        self.form.addRow("PDF page size:", self.page_combo)

        self.dpi_combo = QComboBox()
        self.dpi_combo.addItem("72 DPI — small files, screen only", 72)
        self.dpi_combo.addItem("150 DPI — good for most uses", 150)
        self.dpi_combo.addItem("300 DPI — print quality, large files", 300)
        self.dpi_combo.setCurrentIndex(1)
        self.form.addRow("Page resolution:", self.dpi_combo)

        self.combine_check = QCheckBox("Combine everything into a single PDF (in list order)")
        self.form.addRow("", self.combine_check)

        orow = QHBoxLayout()
        orow.setContentsMargins(0, 0, 0, 0)
        self.same_radio = QRadioButton("Same folder as each original")
        self.custom_radio = QRadioButton("Folder:")
        self.out_group = QButtonGroup(self)
        self.out_group.addButton(self.same_radio)
        self.out_group.addButton(self.custom_radio)
        self.same_radio.setChecked(True)
        self.custom_dir_label = QLabel("")
        self.custom_dir_label.setForegroundRole(QPalette.PlaceholderText)
        self.custom_dir_label.setMinimumWidth(80)
        self.custom_dir_label.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.choose_dir_btn = QPushButton("Choose…")
        self.choose_dir_btn.clicked.connect(self.choose_output_dir)
        self.custom_radio.toggled.connect(self._update_buttons)
        orow.addWidget(self.same_radio)
        orow.addSpacing(10)
        orow.addWidget(self.custom_radio)
        orow.addWidget(self.custom_dir_label, 1)
        orow.addWidget(self.choose_dir_btn)
        out_w = QWidget()
        out_w.setLayout(orow)
        self.form.addRow("Save to:", out_w)
        v.addLayout(self.form)

        self.note_label = QLabel("")
        self.note_label.setWordWrap(True)
        self.note_label.setTextFormat(Qt.RichText)
        self.note_label.setVisible(False)
        v.addWidget(self.note_label)

        # --- bottom bar ---
        bottom = QHBoxLayout()
        left = QVBoxLayout()
        left.setSpacing(3)
        self.progress = QProgressBar()
        self.progress.setTextVisible(False)
        self.progress.setMaximumHeight(8)
        self.progress.setVisible(False)
        self.status_label = QLabel("")
        self.status_label.setWordWrap(True)
        left.addWidget(self.progress)
        left.addWidget(self.status_label)
        bottom.addLayout(left, 1)
        self.reveal_btn = QPushButton(f"Show in {FINDER}")
        self.reveal_btn.clicked.connect(self.reveal_outputs)
        self.reveal_btn.setVisible(False)
        self.cancel_btn = QPushButton("Cancel")
        self.cancel_btn.clicked.connect(self.cancel)
        self.cancel_btn.setVisible(False)
        self.convert_btn = QPushButton("Convert")
        self.convert_btn.setDefault(True)
        self.convert_btn.setAutoDefault(True)
        self.convert_btn.setMinimumWidth(130)
        self.convert_btn.clicked.connect(self.start)
        bottom.addWidget(self.reveal_btn)
        bottom.addWidget(self.cancel_btn)
        bottom.addWidget(self.convert_btn)
        v.addLayout(bottom)

        # --- status bar: which helper programs are installed ---
        tools = core.tool_status()
        ff = tools["ffmpeg (audio & video)"]
        lo = tools["LibreOffice (Office files)"]
        self.tools_label = QLabel(f"Audio/video (ffmpeg): {'✓' if ff else '✗ not installed'}    "
                                  f"Office files (LibreOffice): {'✓' if lo else '✗ not installed'}")
        self.tools_label.setForegroundRole(QPalette.PlaceholderText)
        self.statusBar().addPermanentWidget(self.tools_label)
        self.statusBar().setSizeGripEnabled(False)

        self.setStyleSheet("""
            QTreeWidget#fileList { border: 2px dashed palette(mid); border-radius: 10px; padding: 4px; }
            QTreeWidget#fileList[dragActive="true"] { border: 2px solid palette(highlight); }
        """)

    def _build_menus(self):
        mb = self.menuBar()
        fm = mb.addMenu("&File")
        a = QAction("Add Files…", self, shortcut=QKeySequence.Open, triggered=self.choose_files)
        fm.addAction(a)
        fm.addAction(QAction("Add Folder…", self, shortcut="Ctrl+Shift+O", triggered=self.choose_folder))
        fm.addSeparator()
        fm.addAction(QAction("Clear List", self, shortcut="Ctrl+Backspace", triggered=self.clear_all))
        cm = mb.addMenu("&Convert")
        cm.addAction(QAction("Convert", self, shortcut="Ctrl+Return", triggered=self.start))
        cm.addAction(QAction("Cancel", self, shortcut="Ctrl+.", triggered=self.cancel))
        hm = mb.addMenu("&Help")
        hm.addAction(QAction("Supported Formats", self, triggered=self.show_formats))
        hm.addAction(QAction("Installed Helper Programs", self, triggered=self.show_tools))
        about = QAction(f"About {core.APP_NAME}", self, triggered=self.show_about)
        about.setMenuRole(QAction.AboutRole)
        hm.addAction(about)

    # ---------------------------------------------------------- settings --
    def _load_settings(self):
        s = self.settings
        self.quality_slider.setValue(int(s.value("quality", 90)))
        self._quality_changed(self.quality_slider.value())
        i = self.page_combo.findData(s.value("page_size", "letter"))
        self.page_combo.setCurrentIndex(max(0, i))
        i = self.dpi_combo.findData(int(s.value("dpi", 150)))
        self.dpi_combo.setCurrentIndex(max(0, i))
        d = s.value("out_dir", "")
        self.custom_dir = d if d and os.path.isdir(d) else ""
        self.custom_dir_label.setText(self._short(self.custom_dir) or "(none chosen)")
        self.custom_dir_label.setToolTip(self.custom_dir)
        if s.value("out_mode", "same") == "custom" and self.custom_dir:
            self.custom_radio.setChecked(True)
        self._update_buttons()

    def _save_settings(self):
        s = self.settings
        s.setValue("quality", self.quality_slider.value())
        s.setValue("page_size", self.page_combo.currentData())
        s.setValue("dpi", self.dpi_combo.currentData())
        s.setValue("out_mode", "custom" if self.custom_radio.isChecked() else "same")
        s.setValue("out_dir", self.custom_dir)
        if self.target_combo.currentData():
            s.setValue("last_target", self.target_combo.currentData())

    @staticmethod
    def _short(path: str) -> str:
        home = str(Path.home())
        return ("~" + path[len(home):]) if path.startswith(home) else path

    def _quality_changed(self, v: int):
        hint = "smallest file" if v < 50 else "smaller file" if v < 75 else "high" if v < 95 else "maximum"
        self.quality_value.setText(f"{v}  ({hint})")

    # ------------------------------------------------------------- files --
    def paths(self) -> list[Path]:
        return [Path(self.list.topLevelItem(i).data(COL_NAME, PATH_ROLE))
                for i in range(self.list.topLevelItemCount())]

    def add_paths(self, raw_paths):
        existing = {str(p) for p in self.paths()}
        added, unsupported = 0, set()
        files: list[Path] = []
        for rp in raw_paths:
            p = Path(rp)
            if p.is_dir():
                for root, dirs, names in os.walk(p):
                    dirs[:] = sorted(d for d in dirs if not d.startswith("."))
                    files.extend(Path(root) / n for n in sorted(names) if not n.startswith("."))
                    if len(files) > 5000:
                        break
            elif p.is_file():
                files.append(p)
        for f in files:
            if core.kind_of(f) is None:
                unsupported.add(f.suffix.lower() or f.name)
                continue
            key = str(f.resolve())
            if key in existing:
                continue
            existing.add(key)
            item = QTreeWidgetItem()
            item.setText(COL_NAME, f.name)
            item.setToolTip(COL_NAME, str(f))
            item.setIcon(COL_NAME, self.icon_provider.icon(QFileInfo(str(f))))
            item.setData(COL_NAME, PATH_ROLE, key)
            item.setText(COL_TYPE, core.norm_ext(f.suffix).upper())
            try:
                item.setText(COL_SIZE, human_size(f.stat().st_size))
            except OSError:
                pass
            item.setTextAlignment(COL_SIZE, Qt.AlignRight | Qt.AlignVCenter)
            self.list.addTopLevelItem(item)
            added += 1
        msg = []
        if added:
            msg.append(f"Added {added} file{'s' * (added != 1)}.")
        if unsupported:
            msg.append(f"Skipped unsupported type{'s' * (len(unsupported) != 1)}: "
                       f"{', '.join(sorted(unsupported)[:6])}")
        if msg:
            self.set_status(" ".join(msg), warn=bool(unsupported) and not added)
        self.refresh_targets()

    def choose_files(self):
        start = self.settings.value("last_open_dir", str(Path.home()))
        files, _ = QFileDialog.getOpenFileNames(self, "Add Files", start)
        if files:
            self.settings.setValue("last_open_dir", str(Path(files[0]).parent))
            self.add_paths(files)

    def choose_folder(self):
        start = self.settings.value("last_open_dir", str(Path.home()))
        d = QFileDialog.getExistingDirectory(self, "Add All Files in a Folder", start)
        if d:
            self.add_paths([d])

    def remove_selected(self):
        if self.worker:
            return
        for item in self.list.selectedItems():
            self.list.takeTopLevelItem(self.list.indexOfTopLevelItem(item))
        self.refresh_targets()

    def clear_all(self):
        if self.worker:
            return
        self.list.clear()
        self.last_outputs = []
        self.reveal_btn.setVisible(False)
        self.set_status("")
        self.refresh_targets()

    def choose_output_dir(self):
        d = QFileDialog.getExistingDirectory(self, "Save Converted Files To",
                                             self.custom_dir or str(Path.home()))
        if d:
            self.custom_dir = d
            self.custom_dir_label.setText(self._short(d))
            self.custom_dir_label.setToolTip(d)
            self.custom_radio.setChecked(True)
            self._save_settings()

    # ----------------------------------------------------------- targets --
    def refresh_targets(self):
        paths = self.paths()
        n = len(paths)
        self.list.setHeaderHidden(n == 0)
        self.count_label.setText(f"{n} file{'s' * (n != 1)}" if n else "")
        prev = self.target_combo.currentData() or self.settings.value("last_target", "")
        counts: dict[str, int] = {}
        for p in paths:
            for t in set(core.targets_for(p)) | {core.norm_ext(p.suffix)}:
                if compatible(p, t):
                    counts[t] = counts.get(t, 0) + 1
        # only offer formats at least one file can actually be converted to
        real = {t for p in paths for t in core.targets_for(p)}
        order = sorted((t for t in counts if t in real), key=lambda t: (
            counts[t] < n, core.TARGET_ORDER.index(t) if t in core.TARGET_ORDER else 99))
        self.target_combo.blockSignals(True)
        self.target_combo.clear()
        for t in order:
            label = f"{t.upper()}  —  {core.describe(t)}"
            if counts[t] < n:
                label += f"     ({counts[t]} of {n} files)"
            self.target_combo.addItem(label, t)
        if not order:
            self.target_combo.addItem("Add files to see the formats you can convert to", None)
        i = self.target_combo.findData(prev) if prev else -1
        self.target_combo.setCurrentIndex(max(0, i))
        self.target_combo.blockSignals(False)
        self.target_combo.setEnabled(bool(order))
        self.update_options()

    def update_options(self):
        target = self.target_combo.currentData()
        paths = self.paths()
        kinds = {core.kind_of(p) for p in paths if target and compatible(p, target)}
        is_pdf = target == "pdf"
        page_kinds = {"pdf", "word", "slides"}
        img_target = target in core.IMAGE_TARGETS and not is_pdf
        self.form.setRowVisible(self.quality_row, bool(
            target in core.LOSSY_IMAGE_TARGETS and kinds - {"audio", "video"} or
            (is_pdf and "image" in kinds)))
        self.form.setRowVisible(self.page_combo, is_pdf and "image" in kinds)
        self.form.setRowVisible(self.dpi_combo, bool(img_target and kinds & page_kinds))
        self.form.setRowVisible(self.combine_check, is_pdf and len(paths) > 1)

        notes = []
        if target:
            needed: dict[str, int] = {}
            for p in paths:
                if compatible(p, target) and core.norm_ext(p.suffix) != target:
                    tool = core.requirement(p, target)
                    if tool:
                        needed[tool] = needed.get(tool, 0) + 1
            for tool, c in needed.items():
                hint = "brew install ffmpeg" if tool == "ffmpeg" else "brew install --cask libreoffice"
                notes.append(f"⚠️ {c} file{'s' * (c != 1)} need{'s' * (c == 1)} <b>{tool}</b>, which "
                             f"isn't installed. In Terminal run: <code>{hint}</code>")
            if is_pdf and "word" in kinds and not core.find_soffice() and "LibreOffice" not in needed:
                notes.append("Tip: installing LibreOffice gives the most faithful Word → PDF layout "
                             "(<code>brew install --cask libreoffice</code>).")
            skip = sum(1 for p in paths if not compatible(p, target))
            if skip:
                notes.append(f"{skip} file{'s' * (skip != 1)} can't become {target.upper()} and "
                             f"will be skipped.")
        self.note_label.setText("<br>".join(notes))
        self.note_label.setVisible(bool(notes))
        self._update_buttons()

    def _update_buttons(self):
        busy = self.worker is not None
        has = self.list.topLevelItemCount() > 0
        self.convert_btn.setEnabled(has and not busy and self.target_combo.currentData() is not None)
        self.remove_btn.setEnabled(bool(self.list.selectedItems()) and not busy)
        self.clear_btn.setEnabled(has and not busy)
        for w in (self.add_btn, self.add_dir_btn, self.target_combo, self.quality_slider,
                  self.page_combo, self.dpi_combo, self.combine_check, self.same_radio,
                  self.custom_radio, self.choose_dir_btn):
            w.setEnabled(not busy)
        self.target_combo.setEnabled(not busy and self.target_combo.currentData() is not None)

    # --------------------------------------------------------- converting --
    def set_status(self, text: str, warn: bool = False, ok: bool = False):
        color = "#c0392b" if warn else ("#1e8e3e" if ok else "")
        self.status_label.setStyleSheet(f"color: {color};" if color else "")
        self.status_label.setText(text)

    def _set_item_status(self, i: int, text: str, color: str | None = None, tip: str = ""):
        item = self.list.topLevelItem(i)
        if not item:
            return
        item.setText(COL_STATUS, text)
        item.setToolTip(COL_STATUS, tip or text)
        if color:
            item.setForeground(COL_STATUS, QColor(color))
        else:
            item.setData(COL_STATUS, Qt.ForegroundRole, None)

    def start(self):
        if self.worker or not self.convert_btn.isEnabled():
            return
        target = self.target_combo.currentData()
        files = self.paths()
        if not files or not target:
            return
        out_dir = None
        if self.custom_radio.isChecked():
            if not self.custom_dir or not os.path.isdir(self.custom_dir):
                self.choose_output_dir()
                if not self.custom_dir:
                    return
            out_dir = Path(self.custom_dir)
        opts = core.Options(quality=self.quality_slider.value(),
                            page_size=self.page_combo.currentData(),
                            dpi=int(self.dpi_combo.currentData()),
                            combine_pdf=self.combine_check.isChecked() and self.combine_check.isVisible())
        self._save_settings()
        for i in range(len(files)):
            self._set_item_status(i, "Waiting…")
            self.list.topLevelItem(i).setData(COL_NAME, OUTPUTS_ROLE, None)
        self.n_files = len(files)
        self.n_finished = 0
        self.n_ok = 0
        self.n_err = 0
        self.last_outputs = []
        self.progress.setRange(0, self.n_files * 100)
        self.progress.setValue(0)
        self.progress.setVisible(True)
        self.reveal_btn.setVisible(False)
        self.cancel_btn.setVisible(True)
        self.set_status(f"Converting to {target.upper()}…")
        self.worker = Worker(files, target, opts, out_dir)
        self.worker.event.connect(self._on_event)
        self.worker.batch_finished.connect(self._on_finished)
        self._update_buttons()
        self.worker.start()

    def cancel(self):
        if self.worker:
            self.worker.cancel_token.cancel()
            self.set_status("Cancelling…")

    def _on_event(self, kind: str, i: int, payload):
        if kind == "start":
            self._set_item_status(i, "Converting…")
            self.list.scrollToItem(self.list.topLevelItem(i))
        elif kind == "progress":
            self._set_item_status(i, f"Converting… {payload}%")
            self.progress.setValue(self.n_finished * 100 + int(payload))
        elif kind == "done":
            outs = [Path(p) for p in payload]
            self.n_ok += 1
            tip = "\n".join(str(p) for p in outs) or "Added to the combined PDF"
            label = "✓ Done" if len(outs) <= 1 else f"✓ Done ({len(outs)} files)"
            self._set_item_status(i, label, "#1e8e3e", tip)
            self.list.topLevelItem(i).setData(COL_NAME, OUTPUTS_ROLE, [str(p) for p in outs])
            self.last_outputs.extend(outs)
            self._advance()
        elif kind == "error":
            self.n_err += 1
            short = payload if len(payload) < 60 else payload[:57] + "…"
            self._set_item_status(i, f"✗ {short}", "#c0392b", payload)
            self._advance()
        elif kind == "skip":
            msg = payload
            if self.worker and core.norm_ext(self.paths()[i].suffix) == self.worker.target:
                msg = f"Already {self.worker.target.upper()}"
            self._set_item_status(i, f"Skipped — {msg}", "#888888", payload)
            self._advance()
        elif kind == "combined":
            self.last_outputs = [Path(payload)]
            for r in range(self.list.topLevelItemCount()):
                item = self.list.topLevelItem(r)
                if item.text(COL_STATUS).startswith("✓"):
                    item.setData(COL_NAME, OUTPUTS_ROLE, [str(payload)])
                    item.setToolTip(COL_STATUS, f"Added to {payload}")
        elif kind == "fatal":
            self.set_status(f"Something went wrong: {payload}", warn=True)

    def _advance(self):
        self.n_finished += 1
        self.progress.setValue(self.n_finished * 100)

    def _on_finished(self, results, combined):
        cancelled = self.worker.cancel_token.cancelled if self.worker else False
        self.worker = None
        self.cancel_btn.setVisible(False)
        self.progress.setVisible(False)
        for i in range(self.list.topLevelItemCount()):
            if self.list.topLevelItem(i).text(COL_STATUS) in ("Waiting…",) or \
                    self.list.topLevelItem(i).text(COL_STATUS).startswith("Converting"):
                self._set_item_status(i, "Cancelled" if cancelled else "", "#888888")
        if combined:
            msg = f"Combined {self.n_ok} file{'s' * (self.n_ok != 1)} into “{Path(combined).name}”."
        else:
            msg = f"Converted {self.n_ok} of {self.n_files} file{'s' * (self.n_files != 1)}."
        if cancelled:
            msg = "Cancelled. " + msg
        if self.n_err:
            msg += f"  {self.n_err} failed — hover over the red status to see why."
        self.set_status(msg, warn=bool(self.n_err) or cancelled, ok=not self.n_err and not cancelled)
        self.reveal_btn.setVisible(bool(self.last_outputs))
        self._update_buttons()
        if self.last_outputs:
            QApplication.alert(self)

    def reveal_outputs(self):
        existing = [p for p in self.last_outputs if p.exists()]
        if existing:
            reveal_in_finder(existing[0])

    # ----------------------------------------------------------- context --
    def _outputs_of(self, item) -> list[Path]:
        return [Path(p) for p in (item.data(COL_NAME, OUTPUTS_ROLE) or []) if Path(p).exists()]

    def _on_double_click(self, item, col):
        outs = self._outputs_of(item)
        if len(outs) == 1:
            open_file(outs[0])
        elif outs:
            reveal_in_finder(outs[0])
        else:
            open_file(Path(item.data(COL_NAME, PATH_ROLE)))

    def _context_menu(self, pos):
        item = self.list.itemAt(pos)
        if not item:
            return
        outs = self._outputs_of(item)
        src = Path(item.data(COL_NAME, PATH_ROLE))
        m = QMenu(self)
        if outs:
            m.addAction("Open Converted File", lambda: open_file(outs[0]) if len(outs) == 1
                        else reveal_in_finder(outs[0]))
            m.addAction(f"Show Converted File in {FINDER}", lambda: reveal_in_finder(outs[0]))
            m.addSeparator()
        m.addAction("Open Original", lambda: open_file(src))
        m.addAction(f"Show Original in {FINDER}", lambda: reveal_in_finder(src))
        if not self.worker:
            m.addSeparator()
            m.addAction("Remove from List", self.remove_selected)
        m.exec(self.list.viewport().mapToGlobal(pos))

    # -------------------------------------------------------------- help --
    def show_formats(self):
        rows = "".join(f"<tr><td><b>{c}</b></td><td>{i}</td><td>{o}</td></tr>"
                       for c, i, o in core.supported_summary())
        html = ("<h3>Supported formats</h3><table cellpadding='5' border='0'>"
                "<tr><th align='left'>Category</th><th align='left'>Open</th>"
                f"<th align='left'>Convert to</th></tr>{rows}</table>"
                "<p>Presentations, .pages/.numbers/.key and .xls/.ods files need LibreOffice. "
                "Audio and video need ffmpeg.</p>")
        dlg = QDialog(self)
        dlg.setWindowTitle("Supported Formats")
        dlg.resize(760, 520)
        lay = QVBoxLayout(dlg)
        tb = QTextBrowser()
        tb.setHtml(html)
        lay.addWidget(tb)
        bb = QDialogButtonBox(QDialogButtonBox.Close)
        bb.rejected.connect(dlg.reject)
        lay.addWidget(bb)
        dlg.exec()

    def show_tools(self):
        lines = []
        for name, path in core.tool_status().items():
            lines.append(f"{'✅' if path else '❌'}  <b>{name}</b>: {path or 'not found'}")
        lines.append("<br>Install missing helpers in Terminal:<br><code>brew install ffmpeg</code>"
                     "<br><code>brew install --cask libreoffice</code><br>then reopen File Converter.")
        QMessageBox.information(self, "Installed Helper Programs", "<br>".join(lines))

    def show_about(self):
        QMessageBox.about(self, f"About {core.APP_NAME}",
                          f"<h3>{core.APP_NAME} {core.VERSION}</h3>"
                          "<p>A private file converter that runs entirely on your computer. "
                          "Nothing is uploaded anywhere.</p>"
                          "<p>Built with Python, Qt, Pillow, PyMuPDF, ffmpeg and LibreOffice.</p>")

    def closeEvent(self, e):
        if self.worker:
            if QMessageBox.question(self, "Quit?", "A conversion is still running. Stop it and quit?") \
                    != QMessageBox.Yes:
                e.ignore()
                return
            self.worker.cancel_token.cancel()
            self.worker.wait(5000)
        self._save_settings()
        e.accept()


class App(QApplication):
    """Handles files dropped on the Dock icon / opened with the app in Finder."""

    def __init__(self, argv):
        super().__init__(argv)
        self.window: MainWindow | None = None
        self.pending: list[str] = []

    def event(self, e):
        if e.type() == QEvent.FileOpen:
            path = e.file()
            if self.window:
                self.window.add_paths([path])
            else:
                self.pending.append(path)
            return True
        return super().event(e)


def main():
    app = App(sys.argv)
    app.setApplicationName(core.APP_NAME)
    app.setApplicationDisplayName(core.APP_NAME)
    app.setOrganizationName("FileConverter")
    icon_path = HERE / "icon.png"
    icon = QIcon(str(icon_path)) if icon_path.exists() else QIcon()
    app.setWindowIcon(icon)
    win = MainWindow(icon)
    app.window = win
    args = [a for a in sys.argv[1:] if not a.startswith("-psn")]
    win.show()
    if app.pending or args:
        win.add_paths(app.pending + args)
    if IS_MAC:
        try:
            from AppKit import NSApplication
            NSApplication.sharedApplication().activateIgnoringOtherApps_(True)
        except Exception:
            pass
    win.raise_()
    win.activateWindow()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
