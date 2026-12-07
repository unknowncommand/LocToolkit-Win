import io
import os
import re
import shutil
import sys
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from PIL import Image
from pypdf import PdfReader
from PyQt6.QtCore import Qt, QThread, pyqtSignal
from PyQt6.QtGui import QDragEnterEvent, QDropEvent, QFont
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QFileDialog,
    QFormLayout,
    QFrame,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QMessageBox,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QSpinBox,
    QStackedWidget,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

# Allow large master canvases (e.g., 10000x10000) without Pillow bomb errors
Image.MAX_IMAGE_PIXELS = None

IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".tif", ".tiff", ".webp", ".bmp", ".gif", ".psd"}
JPEG_EXTS = {".jpg", ".jpeg"}
PNG_EXTS = {".png"}
MB_BYTES = 1024 * 1024


# =============================================================================
# Shared UI Components
# =============================================================================


class DropArea(QFrame):
    """Drag-and-drop target accepting files and/or folders."""

    pathsDropped = pyqtSignal(list)

    def __init__(self, label_text: str, accept_files: bool = True, accept_dirs: bool = True):
        super().__init__()
        self.accept_files = accept_files
        self.accept_dirs = accept_dirs
        self.setAcceptDrops(True)
        self.setFrameShape(QFrame.Shape.StyledPanel)
        self.setObjectName("DropArea")
        self.setMinimumHeight(74)

        layout = QVBoxLayout(self)
        self.label = QLabel(label_text)
        self.label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.label.setWordWrap(True)
        layout.addWidget(self.label)

    def dragEnterEvent(self, event: QDragEnterEvent):
        if event.mimeData().hasUrls():
            event.acceptProposedAction()
            self.setProperty("dragActive", True)
            self.style().unpolish(self)
            self.style().polish(self)

    def dragLeaveEvent(self, event):
        self.setProperty("dragActive", False)
        self.style().unpolish(self)
        self.style().polish(self)

    def dropEvent(self, event: QDropEvent):
        self.setProperty("dragActive", False)
        self.style().unpolish(self)
        self.style().polish(self)

        paths: List[Path] = []
        for url in event.mimeData().urls():
            p = Path(url.toLocalFile())
            if not p.exists():
                continue
            if p.is_file() and self.accept_files:
                paths.append(p)
            elif p.is_dir() and self.accept_dirs:
                paths.append(p)

        if paths:
            self.pathsDropped.emit(paths)


def collect_files(
    paths: List[Path],
    recursive: bool = False,
    allowed_exts: Optional[set] = None,
    ignore_dirs: Optional[set] = None,
) -> List[Path]:
    """Expand a mix of file and directory paths into a deduplicated sorted file list."""
    ignore_dirs = ignore_dirs or set()
    found: List[Path] = []
    seen = set()

    def _add(fp: Path):
        if fp.name.startswith("."):
            return
        if allowed_exts is not None and fp.suffix.lower() not in allowed_exts:
            return
        resolved = fp.resolve()
        if resolved not in seen:
            seen.add(resolved)
            found.append(fp)

    for p in paths:
        if p.is_file():
            _add(p)
        elif p.is_dir():
            if recursive:
                for root, dirs, files in os.walk(p):
                    dirs[:] = [d for d in dirs if not d.startswith(".") and d not in ignore_dirs]
                    for fname in files:
                        _add(Path(root) / fname)
            else:
                for child in p.iterdir():
                    if child.is_file():
                        _add(child)

    found.sort(key=lambda x: str(x).lower())
    return found


def make_readonly_table(headers: List[str]) -> QTableWidget:
    table = QTableWidget(0, len(headers))
    table.setHorizontalHeaderLabels(headers)
    table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
    table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
    table.setAlternatingRowColors(True)
    table.verticalHeader().setVisible(False)
    header = table.horizontalHeader()
    for i in range(len(headers)):
        mode = QHeaderView.ResizeMode.Stretch if i in (0, len(headers) - 1) else QHeaderView.ResizeMode.ResizeToContents
        header.setSectionResizeMode(i, mode)
    return table


# =============================================================================
# Module 1: Filename Trimmer
# =============================================================================


class FilenameTrimmerPage(QWidget):
    def __init__(self):
        super().__init__()
        self.source_paths: List[Path] = []
        self.pending_renames: List[Tuple[Path, Path]] = []

        layout = QVBoxLayout(self)
        title = QLabel("Filename Trimmer")
        title.setObjectName("PageTitle")
        layout.addWidget(title)

        self.drop_area = DropArea("Drop files or folders here (or use Browse below)")
        self.drop_area.pathsDropped.connect(self._set_sources)
        layout.addWidget(self.drop_area)

        btn_row = QHBoxLayout()
        btn_files = QPushButton("Add Files...")
        btn_files.clicked.connect(self._browse_files)
        btn_folder = QPushButton("Add Folder...")
        btn_folder.clicked.connect(self._browse_folder)
        btn_clear = QPushButton("Clear")
        btn_clear.clicked.connect(self._clear)
        self.chk_recursive = QCheckBox("Include subfolders")
        self.chk_recursive.toggled.connect(self._refresh_preview)
        btn_row.addWidget(btn_files)
        btn_row.addWidget(btn_folder)
        btn_row.addWidget(btn_clear)
        btn_row.addStretch()
        btn_row.addWidget(self.chk_recursive)
        layout.addLayout(btn_row)

        opts_box = QGroupBox("Trim & Replace Rules (Applied to Filename Stem)")
        form = QFormLayout(opts_box)

        trim_row = QHBoxLayout()
        self.spin_start = QSpinBox()
        self.spin_start.setRange(0, 200)
        self.spin_start.valueChanged.connect(self._refresh_preview)
        self.spin_end = QSpinBox()
        self.spin_end.setRange(0, 200)
        self.spin_end.valueChanged.connect(self._refresh_preview)
        trim_row.addWidget(QLabel("Trim from start:"))
        trim_row.addWidget(self.spin_start)
        trim_row.addSpacing(16)
        trim_row.addWidget(QLabel("Trim from end:"))
        trim_row.addWidget(self.spin_end)
        trim_row.addStretch()
        form.addRow("Character Count:", trim_row)

        replace_row = QHBoxLayout()
        self.edit_find = QLineEdit()
        self.edit_find.setPlaceholderText("Text or regex to remove/replace")
        self.edit_find.textChanged.connect(self._refresh_preview)
        self.edit_replace = QLineEdit()
        self.edit_replace.setPlaceholderText("Replacement (leave blank to delete)")
        self.edit_replace.textChanged.connect(self._refresh_preview)
        self.chk_regex = QCheckBox("Regex")
        self.chk_regex.toggled.connect(self._refresh_preview)
        replace_row.addWidget(self.edit_find, 2)
        replace_row.addWidget(QLabel("->"))
        replace_row.addWidget(self.edit_replace, 2)
        replace_row.addWidget(self.chk_regex)
        form.addRow("Find / Replace:", replace_row)

        self.chk_strip_edges = QCheckBox("Strip leading/trailing underscores, hyphens, and spaces after trimming")
        self.chk_strip_edges.toggled.connect(self._refresh_preview)
        form.addRow("", self.chk_strip_edges)

        layout.addWidget(opts_box)

        self.table = make_readonly_table(["Current Filename", "New Filename", "Status"])
        layout.addWidget(self.table, 1)

        footer = QHBoxLayout()
        self.lbl_status = QLabel("No files loaded.")
        self.btn_apply = QPushButton("Apply Renames")
        self.btn_apply.setObjectName("PrimaryButton")
        self.btn_apply.setEnabled(False)
        self.btn_apply.clicked.connect(self._apply_renames)
        footer.addWidget(self.lbl_status)
        footer.addStretch()
        footer.addWidget(self.btn_apply)
        layout.addLayout(footer)

    def _set_sources(self, paths: List[Path]):
        self.source_paths.extend(paths)
        self._refresh_preview()

    def _browse_files(self):
        files, _ = QFileDialog.getOpenFileNames(self, "Select Files")
        if files:
            self._set_sources([Path(f) for f in files])

    def _browse_folder(self):
        folder = QFileDialog.getExistingDirectory(self, "Select Folder")
        if folder:
            self._set_sources([Path(folder)])

    def _clear(self):
        self.source_paths.clear()
        self.pending_renames.clear()
        self.table.setRowCount(0)
        self.lbl_status.setText("Cleared.")
        self.btn_apply.setEnabled(False)

    def _transform_stem(self, stem: str) -> str:
        s = stem
        start_n = self.spin_start.value()
        end_n = self.spin_end.value()

        if start_n > 0:
            s = s[start_n:]
        if end_n > 0:
            s = s[:-end_n] if end_n < len(s) else ""

        find_text = self.edit_find.text()
        repl_text = self.edit_replace.text()
        if find_text:
            if self.chk_regex.isChecked():
                try:
                    s = re.sub(find_text, repl_text, s)
                except re.error:
                    pass
            else:
                s = s.replace(find_text, repl_text)

        if self.chk_strip_edges.isChecked():
            s = s.strip(" _-")

        return s

    def _refresh_preview(self):
        files = collect_files(self.source_paths, recursive=self.chk_recursive.isChecked())
        self.table.setRowCount(0)
        self.pending_renames.clear()

        if not files:
            self.lbl_status.setText("No files loaded.")
            self.btn_apply.setEnabled(False)
            return

        seen_targets = set()
        ready_count = 0

        for fp in files:
            new_stem = self._transform_stem(fp.stem)
            new_name = f"{new_stem}{fp.suffix}"
            target = fp.with_name(new_name)

            if not new_stem:
                status = "Error: Empty name"
            elif target == fp:
                status = "Unchanged"
            elif str(target).lower() in seen_targets or (target.exists() and target.resolve() != fp.resolve()):
                status = "Conflict: Target exists"
            else:
                status = "Ready"
                seen_targets.add(str(target).lower())
                self.pending_renames.append((fp, target))
                ready_count += 1

            row = self.table.rowCount()
            self.table.insertRow(row)
            self.table.setItem(row, 0, QTableWidgetItem(fp.name))
            self.table.setItem(row, 1, QTableWidgetItem(new_name))
            self.table.setItem(row, 2, QTableWidgetItem(status))

        self.lbl_status.setText(f"{len(files)} file(s) scanned — {ready_count} ready to rename.")
        self.btn_apply.setEnabled(ready_count > 0)

    def _apply_renames(self):
        if not self.pending_renames:
            return

        renamed = 0
        errors = []
        updated_sources = []

        for src, dst in self.pending_renames:
            try:
                src.rename(dst)
                renamed += 1
                updated_sources.append(dst)
            except OSError as exc:
                errors.append(f"{src.name}: {exc}")

        # Refresh file references if individual files were dropped
        self.source_paths = [p for p in self.source_paths if p.is_dir()] + updated_sources
        self._refresh_preview()

        if errors:
            QMessageBox.warning(
                self,
                "Rename Completed with Errors",
                f"Renamed {renamed} file(s).\n\nErrors:\n" + "\n".join(errors[:10]),
            )
        else:
            QMessageBox.information(self, "Done", f"Successfully renamed {renamed} file(s).")


# =============================================================================
# Module 2: ITT Subtitle Splitter
# =============================================================================


def _local_tag(tag: str) -> str:
    return tag.rsplit("}", 1)[-1] if "}" in tag else tag


def _get_attr(elem: ET.Element, suffix: str) -> Optional[str]:
    for k, v in elem.attrib.items():
        if _local_tag(k) == suffix:
            return v
    return None


def _parse_ttml_time(time_str: str, fps: float, tick_rate: float) -> float:
    """Convert a TTML/ITT timestamp string to seconds."""
    ts = time_str.strip()

    # Metric formats: 12.5s, 500ms, 10000t, 240f
    m_metric = re.match(r"^(\d+(?:\.\d+)?)(h|m|s|ms|f|t)$", ts)
    if m_metric:
        val = float(m_metric.group(1))
        unit = m_metric.group(2)
        if unit == "h":
            return val * 3600.0
        if unit == "m":
            return val * 60.0
        if unit == "s":
            return val
        if unit == "ms":
            return val / 1000.0
        if unit == "f":
            return val / fps
        if unit == "t":
            return val / tick_rate

    # Clock format with frames: HH:MM:SS:FF (or HH:MM:SS;FF)
    m_frames = re.match(r"^(\d+):(\d{2}):(\d{2})[:;](\d+)$", ts)
    if m_frames:
        h, m, s, f = map(int, m_frames.groups())
        return h * 3600.0 + m * 60.0 + s + (f / fps)

    # Clock format with fractional seconds: HH:MM:SS.mmm
    m_frac = re.match(r"^(\d+):(\d{2}):(\d{2})[.,](\d+)$", ts)
    if m_frac:
        h, m, s = int(m_frac.group(1)), int(m_frac.group(2)), int(m_frac.group(3))
        frac = float("0." + m_frac.group(4))
        return h * 3600.0 + m * 60.0 + s + frac

    # Plain HH:MM:SS
    m_plain = re.match(r"^(\d+):(\d{2}):(\d{2})$", ts)
    if m_plain:
        h, m, s = map(int, m_plain.groups())
        return h * 3600.0 + m * 60.0 + s

    return 0.0


def _seconds_to_srt(seconds: float) -> str:
    ms_total = max(0, int(round(seconds * 1000.0)))
    ms = ms_total % 1000
    s_total = ms_total // 1000
    s = s_total % 60
    m_total = s_total // 60
    m = m_total % 60
    h = m_total // 60
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def split_itt_file(itt_path: Path, keep_italic_tags: bool = False) -> Tuple[int, int, List[Path]]:
    """
    Parse an .itt (TTML) file and write:
      - '<stem> (italics).srt'
      - '<stem> (non-italics).srt'
    Returns (italic_cue_count, non_italic_cue_count, written_paths).
    """
    tree = ET.parse(itt_path)
    root = tree.getroot()

    # Read frame rate metadata from <tt> root
    fps_raw = _get_attr(root, "frameRate")
    fps = float(fps_raw) if fps_raw else 24.0
    mult_raw = _get_attr(root, "frameRateMultiplier")
    if mult_raw:
        parts = mult_raw.strip().split()
        if len(parts) == 2 and float(parts[1]) != 0:
            fps = fps * (float(parts[0]) / float(parts[1]))

    tick_raw = _get_attr(root, "tickRate")
    tick_rate = float(tick_raw) if tick_raw else 10_000_000.0

    # Collect named italic styles declared in <head><styling>
    italic_style_ids = set()
    for elem in root.iter():
        if _local_tag(elem.tag) == "style":
            style_id = _get_attr(elem, "id")
            font_style = _get_attr(elem, "fontStyle")
            if style_id and font_style and font_style.lower() == "italic":
                italic_style_ids.add(style_id)

    def _is_elem_italic(elem: ET.Element, inherited: bool) -> bool:
        font_style = _get_attr(elem, "fontStyle")
        if font_style:
            if font_style.lower() == "italic":
                return True
            if font_style.lower() == "normal":
                return False
        style_ref = _get_attr(elem, "style")
        if style_ref:
            for sid in style_ref.split():
                if sid in italic_style_ids:
                    return True
        return inherited

    def _extract_segments(elem: ET.Element, inherited_italic: bool) -> List[Tuple[str, bool]]:
        cur_italic = _is_elem_italic(elem, inherited_italic)
        segments: List[Tuple[str, bool]] = []

        if elem.text:
            segments.append((elem.text, cur_italic))

        for child in elem:
            ctag = _local_tag(child.tag)
            if ctag == "br":
                segments.append(("\n", cur_italic))
            else:
                segments.extend(_extract_segments(child, cur_italic))
            if child.tail:
                segments.append((child.tail, cur_italic))

        return segments

    def _clean_lines(parts: List[str]) -> str:
        joined = "".join(parts)
        lines = [line.strip() for line in joined.splitlines()]
        lines = [line for line in lines if line]
        return "\n".join(lines)

    italic_cues: List[Tuple[str, str, str]] = []
    regular_cues: List[Tuple[str, str, str]] = []

    for elem in root.iter():
        if _local_tag(elem.tag) != "p":
            continue
        begin_attr = _get_attr(elem, "begin")
        end_attr = _get_attr(elem, "end")
        if not begin_attr or not end_attr:
            continue

        start_srt = _seconds_to_srt(_parse_ttml_time(begin_attr, fps, tick_rate))
        end_srt = _seconds_to_srt(_parse_ttml_time(end_attr, fps, tick_rate))

        segments = _extract_segments(elem, inherited_italic=False)
        it_parts: List[str] = []
        reg_parts: List[str] = []

        for text, is_it in segments:
            if text == "\n":
                it_parts.append("\n")
                reg_parts.append("\n")
            elif is_it:
                it_parts.append(text)
            else:
                reg_parts.append(text)

        it_text = _clean_lines(it_parts)
        reg_text = _clean_lines(reg_parts)

        if it_text:
            if keep_italic_tags:
                it_text = f"<i>{it_text}</i>"
            italic_cues.append((start_srt, end_srt, it_text))
        if reg_text:
            regular_cues.append((start_srt, end_srt, reg_text))

    written: List[Path] = []

    def _write_srt(out_path: Path, cues: List[Tuple[str, str, str]]):
        blocks = []
        for idx, (s, e, txt) in enumerate(cues, start=1):
            blocks.append(f"{idx}\n{s} --> {e}\n{txt}\n")
        out_path.write_text("\n".join(blocks), encoding="utf-8")
        written.append(out_path)

    if italic_cues:
        _write_srt(itt_path.with_name(f"{itt_path.stem} (italics).srt"), italic_cues)
    if regular_cues:
        _write_srt(itt_path.with_name(f"{itt_path.stem} (non-italics).srt"), regular_cues)

    return len(italic_cues), len(regular_cues), written


class ITTSplitterPage(QWidget):
    def __init__(self):
        super().__init__()
        self.itt_files: List[Path] = []

        layout = QVBoxLayout(self)
        title = QLabel("ITT Subtitle Splitter")
        title.setObjectName("PageTitle")
        layout.addWidget(title)

        self.drop_area = DropArea("Drop .itt files or a folder containing .itt files")
        self.drop_area.pathsDropped.connect(self._add_paths)
        layout.addWidget(self.drop_area)

        btn_row = QHBoxLayout()
        btn_files = QPushButton("Add .itt Files...")
        btn_files.clicked.connect(self._browse_files)
        btn_folder = QPushButton("Add Folder...")
        btn_folder.clicked.connect(self._browse_folder)
        btn_clear = QPushButton("Clear")
        btn_clear.clicked.connect(self._clear)
        self.chk_recursive = QCheckBox("Include subfolders")
        self.chk_keep_tags = QCheckBox("Wrap italic cues in <i>...</i> tags")
        btn_row.addWidget(btn_files)
        btn_row.addWidget(btn_folder)
        btn_row.addWidget(btn_clear)
        btn_row.addStretch()
        btn_row.addWidget(self.chk_keep_tags)
        btn_row.addWidget(self.chk_recursive)
        layout.addLayout(btn_row)

        self.table = make_readonly_table(["ITT File", "Italic Cues", "Non-Italic Cues", "Result"])
        layout.addWidget(self.table, 1)

        footer = QHBoxLayout()
        self.lbl_status = QLabel("Drop .itt files to split into (italics).srt and (non-italics).srt.")
        self.btn_split = QPushButton("Split ITT Files")
        self.btn_split.setObjectName("PrimaryButton")
        self.btn_split.setEnabled(False)
        self.btn_split.clicked.connect(self._run_split)
        footer.addWidget(self.lbl_status)
        footer.addStretch()
        footer.addWidget(self.btn_split)
        layout.addLayout(footer)

    def _add_paths(self, paths: List[Path]):
        files = collect_files(paths, recursive=self.chk_recursive.isChecked(), allowed_exts={".itt"})
        existing = {p.resolve() for p in self.itt_files}
        for fp in files:
            if fp.resolve() not in existing:
                self.itt_files.append(fp)
                existing.add(fp.resolve())
                row = self.table.rowCount()
                self.table.insertRow(row)
                self.table.setItem(row, 0, QTableWidgetItem(str(fp.name)))
                self.table.setItem(row, 1, QTableWidgetItem("-"))
                self.table.setItem(row, 2, QTableWidgetItem("-"))
                self.table.setItem(row, 3, QTableWidgetItem("Pending"))

        self.lbl_status.setText(f"{len(self.itt_files)} .itt file(s) queued.")
        self.btn_split.setEnabled(len(self.itt_files) > 0)

    def _browse_files(self):
        files, _ = QFileDialog.getOpenFileNames(self, "Select ITT Files", "", "ITT Subtitles (*.itt)")
        if files:
            self._add_paths([Path(f) for f in files])

    def _browse_folder(self):
        folder = QFileDialog.getExistingDirectory(self, "Select Folder")
        if folder:
            self._add_paths([Path(folder)])

    def _clear(self):
        self.itt_files.clear()
        self.table.setRowCount(0)
        self.lbl_status.setText("Cleared.")
        self.btn_split.setEnabled(False)

    def _run_split(self):
        ok_count = 0
        keep_tags = self.chk_keep_tags.isChecked()
        for row, fp in enumerate(self.itt_files):
            try:
                it_n, reg_n, written = split_itt_file(fp, keep_italic_tags=keep_tags)
                self.table.setItem(row, 1, QTableWidgetItem(str(it_n)))
                self.table.setItem(row, 2, QTableWidgetItem(str(reg_n)))
                self.table.setItem(row, 3, QTableWidgetItem(f"Wrote {len(written)} SRT file(s)"))
                ok_count += 1
            except Exception as exc:
                self.table.setItem(row, 3, QTableWidgetItem(f"Error: {exc}"))

        self.lbl_status.setText(f"Finished splitting {ok_count}/{len(self.itt_files)} .itt file(s).")


# =============================================================================
# Module 3: Resolution Renamer
# =============================================================================


def get_media_dimensions(file_path: Path, pdf_dpi: int = 72) -> Optional[Tuple[int, int]]:
    """Return (width, height) in pixels for images or PDFs."""
    ext = file_path.suffix.lower()
    try:
        if ext == ".pdf":
            reader = PdfReader(str(file_path))
            if not reader.pages:
                return None
            page = reader.pages[0]
            w_pt = float(page.mediabox.width)
            h_pt = float(page.mediabox.height)
            rot = int(page.get("/Rotate", 0) or 0) % 360
            if rot in (90, 270):
                w_pt, h_pt = h_pt, w_pt
            scale = pdf_dpi / 72.0
            return int(round(w_pt * scale)), int(round(h_pt * scale))

        if ext in IMAGE_EXTS:
            with Image.open(file_path) as img:
                w, h = img.size
                exif = img.getexif()
                orientation = exif.get(274, 1) if exif else 1
                if orientation in (5, 6, 7, 8):
                    w, h = h, w
                return w, h
    except Exception:
        return None
    return None


class ResolutionRenamerPage(QWidget):
    DIM_REGEX = re.compile(r"(?<!\d)(\d{2,5})x(\d{2,5})(?!\d)", re.IGNORECASE)

    def __init__(self):
        super().__init__()
        self.source_paths: List[Path] = []
        self.pending_renames: List[Tuple[Path, Path]] = []

        layout = QVBoxLayout(self)
        title = QLabel("Resolution Renamer")
        title.setObjectName("PageTitle")
        layout.addWidget(title)

        self.drop_area = DropArea("Drop images (JPG, PNG, TIF, WEBP, PSD) or PDFs / folders here")
        self.drop_area.pathsDropped.connect(self._set_sources)
        layout.addWidget(self.drop_area)

        btn_row = QHBoxLayout()
        btn_files = QPushButton("Add Files...")
        btn_files.clicked.connect(self._browse_files)
        btn_folder = QPushButton("Add Folder...")
        btn_folder.clicked.connect(self._browse_folder)
        btn_clear = QPushButton("Clear")
        btn_clear.clicked.connect(self._clear)
        self.chk_recursive = QCheckBox("Include subfolders")
        self.chk_recursive.toggled.connect(self._refresh_preview)
        btn_row.addWidget(btn_files)
        btn_row.addWidget(btn_folder)
        btn_row.addWidget(btn_clear)
        btn_row.addStretch()
        btn_row.addWidget(self.chk_recursive)
        layout.addLayout(btn_row)

        opts_box = QGroupBox("Naming Options")
        opts_layout = QHBoxLayout(opts_box)
        self.combo_mode = QComboBox()
        self.combo_mode.addItems([
            "Replace existing WxH token (or append _WxH)",
            "Always append _WxH to end of stem",
            "Prepend WxH_ to start of filename",
        ])
        self.combo_mode.currentIndexChanged.connect(self._refresh_preview)

        self.spin_pdf_dpi = QSpinBox()
        self.spin_pdf_dpi.setRange(72, 600)
        self.spin_pdf_dpi.setValue(72)
        self.spin_pdf_dpi.setSuffix(" DPI")
        self.spin_pdf_dpi.valueChanged.connect(self._refresh_preview)

        opts_layout.addWidget(QLabel("Format:"))
        opts_layout.addWidget(self.combo_mode, 1)
        opts_layout.addSpacing(12)
        opts_layout.addWidget(QLabel("PDF Scale:"))
        opts_layout.addWidget(self.spin_pdf_dpi)
        layout.addWidget(opts_box)

        self.table = make_readonly_table(["Current Filename", "Dimensions", "New Filename", "Status"])
        layout.addWidget(self.table, 1)

        footer = QHBoxLayout()
        self.lbl_status = QLabel("No images or PDFs loaded.")
        self.btn_apply = QPushButton("Rename with Dimensions")
        self.btn_apply.setObjectName("PrimaryButton")
        self.btn_apply.setEnabled(False)
        self.btn_apply.clicked.connect(self._apply_renames)
        footer.addWidget(self.lbl_status)
        footer.addStretch()
        footer.addWidget(self.btn_apply)
        layout.addLayout(footer)

    def _set_sources(self, paths: List[Path]):
        self.source_paths.extend(paths)
        self._refresh_preview()

    def _browse_files(self):
        files, _ = QFileDialog.getOpenFileNames(
            self, "Select Images or PDFs", "", "Images & PDFs (*.jpg *.jpeg *.png *.tif *.tiff *.webp *.bmp *.psd *.pdf)"
        )
        if files:
            self._set_sources([Path(f) for f in files])

    def _browse_folder(self):
        folder = QFileDialog.getExistingDirectory(self, "Select Folder")
        if folder:
            self._set_sources([Path(folder)])

    def _clear(self):
        self.source_paths.clear()
        self.pending_renames.clear()
        self.table.setRowCount(0)
        self.lbl_status.setText("Cleared.")
        self.btn_apply.setEnabled(False)

    def _build_new_name(self, fp: Path, w: int, h: int) -> str:
        dim_str = f"{w}x{h}"
        mode = self.combo_mode.currentIndex()
        stem = fp.stem

        if mode == 0:
            if self.DIM_REGEX.search(stem):
                new_stem = self.DIM_REGEX.sub(dim_str, stem, count=1)
            else:
                new_stem = f"{stem}_{dim_str}"
        elif mode == 1:
            new_stem = f"{stem}_{dim_str}"
        else:
            new_stem = f"{dim_str}_{stem}"

        return f"{new_stem}{fp.suffix}"

    def _refresh_preview(self):
        allowed = IMAGE_EXTS | {".pdf"}
        files = collect_files(self.source_paths, recursive=self.chk_recursive.isChecked(), allowed_exts=allowed)
        self.table.setRowCount(0)
        self.pending_renames.clear()

        if not files:
            self.lbl_status.setText("No supported images or PDFs found.")
            self.btn_apply.setEnabled(False)
            return

        dpi = self.spin_pdf_dpi.value()
        seen_targets = set()
        ready = 0

        for fp in files:
            dims = get_media_dimensions(fp, pdf_dpi=dpi)
            row = self.table.rowCount()
            self.table.insertRow(row)
            self.table.setItem(row, 0, QTableWidgetItem(fp.name))

            if not dims:
                self.table.setItem(row, 1, QTableWidgetItem("Unreadable"))
                self.table.setItem(row, 2, QTableWidgetItem("-"))
                self.table.setItem(row, 3, QTableWidgetItem("Skipped"))
                continue

            w, h = dims
            new_name = self._build_new_name(fp, w, h)
            target = fp.with_name(new_name)

            if target == fp:
                status = "Unchanged"
            elif str(target).lower() in seen_targets or (target.exists() and target.resolve() != fp.resolve()):
                status = "Conflict: Target exists"
            else:
                status = "Ready"
                seen_targets.add(str(target).lower())
                self.pending_renames.append((fp, target))
                ready += 1

            self.table.setItem(row, 1, QTableWidgetItem(f"{w}x{h}"))
            self.table.setItem(row, 2, QTableWidgetItem(new_name))
            self.table.setItem(row, 3, QTableWidgetItem(status))

        self.lbl_status.setText(f"{len(files)} file(s) scanned — {ready} ready to rename.")
        self.btn_apply.setEnabled(ready > 0)

    def _apply_renames(self):
        renamed = 0
        errors = []
        updated = []
        for src, dst in self.pending_renames:
            try:
                src.rename(dst)
                renamed += 1
                updated.append(dst)
            except OSError as exc:
                errors.append(f"{src.name}: {exc}")

        self.source_paths = [p for p in self.source_paths if p.is_dir()] + updated
        self._refresh_preview()

        if errors:
            QMessageBox.warning(self, "Completed with Errors", f"Renamed {renamed} file(s).\n\n" + "\n".join(errors[:10]))
        else:
            QMessageBox.information(self, "Done", f"Successfully renamed {renamed} file(s).")


# =============================================================================
# Module 4: Multi-Folder Language Duplicator
# =============================================================================


class LanguageDuplicatorPage(QWidget):
    def __init__(self):
        super().__init__()
        self.source_paths: List[Path] = []
        self.pending_copies: List[Tuple[Path, Path]] = []

        layout = QVBoxLayout(self)
        title = QLabel("Multi-Folder Language Duplicator")
        title.setObjectName("PageTitle")
        layout.addWidget(title)

        self.drop_area = DropArea("Drop source files or multiple folders here — copies are created in place inside each file's folder")
        self.drop_area.pathsDropped.connect(self._set_sources)
        layout.addWidget(self.drop_area)

        btn_row = QHBoxLayout()
        btn_files = QPushButton("Add Files...")
        btn_files.clicked.connect(self._browse_files)
        btn_folder = QPushButton("Add Folder...")
        btn_folder.clicked.connect(self._browse_folder)
        btn_clear = QPushButton("Clear")
        btn_clear.clicked.connect(self._clear)
        self.chk_recursive = QCheckBox("Include subfolders")
        self.chk_recursive.setChecked(True)
        self.chk_recursive.toggled.connect(self._refresh_preview)
        btn_row.addWidget(btn_files)
        btn_row.addWidget(btn_folder)
        btn_row.addWidget(btn_clear)
        btn_row.addStretch()
        btn_row.addWidget(self.chk_recursive)
        layout.addLayout(btn_row)

        opts_box = QGroupBox("Locale Duplication Settings")
        form = QFormLayout(opts_box)

        self.edit_source_code = QLineEdit("en-US")
        self.edit_source_code.setPlaceholderText("e.g., en-US (replaced if found; otherwise locale is appended)")
        self.edit_source_code.textChanged.connect(self._refresh_preview)
        form.addRow("Source Locale Token:", self.edit_source_code)

        self.edit_targets = QPlainTextEdit()
        self.edit_targets.setMaximumHeight(78)
        self.edit_targets.setPlainText("es-ES, zh-Hant, nb-NO")
        self.edit_targets.setPlaceholderText("Enter target locale codes separated by commas, spaces, or newlines")
        self.edit_targets.textChanged.connect(self._refresh_preview)
        form.addRow("Target Locales:", self.edit_targets)

        self.chk_skip_existing = QCheckBox("Skip if destination file already exists (non-destructive)")
        self.chk_skip_existing.setChecked(True)
        self.chk_skip_existing.toggled.connect(self._refresh_preview)
        form.addRow("", self.chk_skip_existing)

        layout.addWidget(opts_box)

        self.table = make_readonly_table(["Source File", "Folder", "New Copy Filename", "Status"])
        layout.addWidget(self.table, 1)

        footer = QHBoxLayout()
        self.lbl_status = QLabel("No source files loaded.")
        self.btn_apply = QPushButton("Duplicate Files In Place")
        self.btn_apply.setObjectName("PrimaryButton")
        self.btn_apply.setEnabled(False)
        self.btn_apply.clicked.connect(self._apply_duplicates)
        footer.addWidget(self.lbl_status)
        footer.addStretch()
        footer.addWidget(self.btn_apply)
        layout.addLayout(footer)

    def _set_sources(self, paths: List[Path]):
        self.source_paths.extend(paths)
        self._refresh_preview()

    def _browse_files(self):
        files, _ = QFileDialog.getOpenFileNames(self, "Select Source Files")
        if files:
            self._set_sources([Path(f) for f in files])

    def _browse_folder(self):
        folder = QFileDialog.getExistingDirectory(self, "Select Root Folder")
        if folder:
            self._set_sources([Path(folder)])

    def _clear(self):
        self.source_paths.clear()
        self.pending_copies.clear()
        self.table.setRowCount(0)
        self.lbl_status.setText("Cleared.")
        self.btn_apply.setEnabled(False)

    def _parse_locales(self) -> List[str]:
        raw = self.edit_targets.toPlainText()
        tokens = [t.strip() for t in re.split(r"[,\s;]+", raw) if t.strip()]
        seen = set()
        result = []
        for t in tokens:
            if t not in seen:
                seen.add(t)
                result.append(t)
        return result

    def _refresh_preview(self):
        files = collect_files(self.source_paths, recursive=self.chk_recursive.isChecked())
        locales = self._parse_locales()
        src_token = self.edit_source_code.text().strip()
        skip_existing = self.chk_skip_existing.isChecked()

        self.table.setRowCount(0)
        self.pending_copies.clear()

        if not files or not locales:
            self.lbl_status.setText("Add source files/folders and at least one target locale.")
            self.btn_apply.setEnabled(False)
            return

        ready = 0
        for fp in files:
            for loc in locales:
                if src_token and src_token in fp.stem:
                    new_stem = fp.stem.replace(src_token, loc)
                else:
                    new_stem = f"{fp.stem}_{loc}"

                dst = fp.with_name(f"{new_stem}{fp.suffix}")

                if dst == fp:
                    status = "Same as source"
                elif dst.exists() and skip_existing:
                    status = "Exists (will skip)"
                else:
                    status = "Overwrite" if dst.exists() else "Ready"
                    self.pending_copies.append((fp, dst))
                    ready += 1

                row = self.table.rowCount()
                self.table.insertRow(row)
                self.table.setItem(row, 0, QTableWidgetItem(fp.name))
                self.table.setItem(row, 1, QTableWidgetItem(fp.parent.name))
                self.table.setItem(row, 2, QTableWidgetItem(dst.name))
                self.table.setItem(row, 3, QTableWidgetItem(status))

        self.lbl_status.setText(
            f"{len(files)} source file(s) x {len(locales)} locale(s) — {ready} copy operation(s) queued."
        )
        self.btn_apply.setEnabled(ready > 0)

    def _apply_duplicates(self):
        created = 0
        errors = []
        for src, dst in self.pending_copies:
            try:
                shutil.copy2(src, dst)
                created += 1
            except OSError as exc:
                errors.append(f"{dst.name}: {exc}")

        self._refresh_preview()
        if errors:
            QMessageBox.warning(self, "Completed with Errors", f"Created {created} file(s).\n\n" + "\n".join(errors[:10]))
        else:
            QMessageBox.information(self, "Done", f"Successfully created {created} localized copy/copies in place.")


# =============================================================================
# Module 5: File Size Scanner & Lossy JPEG Compressor
# =============================================================================


class SizeScanWorker(QThread):
    finishedScan = pyqtSignal(list, int)

    def __init__(self, root_dir: Path, jpg_limit_mb: float, png_limit_mb: float):
        super().__init__()
        self.root_dir = root_dir
        self.jpg_limit_bytes = int(jpg_limit_mb * MB_BYTES)
        self.png_limit_bytes = int(png_limit_mb * MB_BYTES)

    def run(self):
        files = collect_files(
            [self.root_dir],
            recursive=True,
            allowed_exts=JPEG_EXTS | PNG_EXTS,
            ignore_dirs={"_Compressed"},
        )
        flagged = []
        for fp in files:
            try:
                size_bytes = fp.stat().st_size
            except OSError:
                continue

            ext = fp.suffix.lower()
            is_jpg = ext in JPEG_EXTS
            limit = self.jpg_limit_bytes if is_jpg else self.png_limit_bytes

            if size_bytes > limit:
                dims = get_media_dimensions(fp)
                dim_label = f"{dims[0]}x{dims[1]}" if dims else "Unknown"
                flagged.append({
                    "path": fp,
                    "rel_folder": str(fp.parent.relative_to(self.root_dir)) if fp.parent != self.root_dir else ".",
                    "kind": "JPEG" if is_jpg else "PNG",
                    "dims": dim_label,
                    "size_bytes": size_bytes,
                })

        flagged.sort(key=lambda item: item["size_bytes"], reverse=True)
        self.finishedScan.emit(flagged, len(files))


def compress_jpeg_under_limit(src_path: Path, dst_path: Path, max_bytes: int) -> Tuple[bool, int, int]:
    """
    Re-encode a JPEG keeping its EXACT original pixel dimensions until file size
    is strictly below max_bytes. Uses binary search on quality (95 down to 20).
    Returns (success, final_size_bytes, chosen_quality).
    """
    target_bytes = int(max_bytes * 0.995)  # 0.5% safety margin under the hard cap

    with Image.open(src_path) as img:
        exif_bytes = img.info.get("exif")
        icc_profile = img.info.get("icc_profile")

        if img.mode not in ("RGB", "L", "CMYK"):
            img = img.convert("RGB")
        else:
            img.load()

        def _encode(quality: int, subsampling: int) -> bytes:
            buf = io.BytesIO()
            save_kwargs = {
                "format": "JPEG",
                "quality": quality,
                "optimize": True,
                "subsampling": subsampling,
            }
            if exif_bytes:
                save_kwargs["exif"] = exif_bytes
            if icc_profile:
                save_kwargs["icc_profile"] = icc_profile
            img.save(buf, **save_kwargs)
            return buf.getvalue()

        # First try 4:2:0 (subsampling=2, best compression/quality balance for high-res deliverables)
        low, high = 20, 95
        best_data: Optional[bytes] = None
        best_q = low

        while low <= high:
            mid = (low + high) // 2
            data = _encode(mid, subsampling=2)
            if len(data) <= target_bytes:
                best_data = data
                best_q = mid
                low = mid + 1
            else:
                high = mid - 1

        if best_data is None:
            # Even quality 20 exceeded limit — write quality 20 and report actual size
            best_data = _encode(20, subsampling=2)
            best_q = 20

        dst_path.parent.mkdir(parents=True, exist_ok=True)
        dst_path.write_bytes(best_data)
        return len(best_data) <= max_bytes, len(best_data), best_q


class CompressWorker(QThread):
    rowUpdated = pyqtSignal(int, str, str)
    progressUpdated = pyqtSignal(int, int)
    finishedCompress = pyqtSignal(int, int)

    def __init__(self, items: List[Tuple[int, Path]], max_bytes: int, use_subfolder: bool):
        super().__init__()
        self.items = items
        self.max_bytes = max_bytes
        self.use_subfolder = use_subfolder

    def run(self):
        ok_count = 0
        total = len(self.items)
        for idx, (row, src) in enumerate(self.items, start=1):
            dst = (src.parent / "_Compressed" / src.name) if self.use_subfolder else src
            try:
                ok, new_bytes, q = compress_jpeg_under_limit(src, dst, self.max_bytes)
                size_str = f"{new_bytes / MB_BYTES:.2f} MB"
                if ok:
                    ok_count += 1
                    msg = f"Compressed (Q{q}) -> {size_str}"
                else:
                    msg = f"Floor hit (Q{q}) -> {size_str}"
                self.rowUpdated.emit(row, size_str, msg)
            except Exception as exc:
                self.rowUpdated.emit(row, "-", f"Error: {exc}")
            self.progressUpdated.emit(idx, total)

        self.finishedCompress.emit(ok_count, total)


class FileSizeScannerPage(QWidget):
    def __init__(self):
        super().__init__()
        self.root_dir: Optional[Path] = None
        self.flagged_items: List[Dict] = []
        self.scan_worker: Optional[SizeScanWorker] = None
        self.compress_worker: Optional[CompressWorker] = None

        layout = QVBoxLayout(self)
        title = QLabel("File Size Scanner (JPEG & PNG)")
        title.setObjectName("PageTitle")
        layout.addWidget(title)

        self.drop_area = DropArea("Drop a root folder here to recursively scan all subfolders for oversized JPEGs and PNGs", accept_files=False, accept_dirs=True)
        self.drop_area.pathsDropped.connect(self._on_folder_dropped)
        layout.addWidget(self.drop_area)

        controls = QHBoxLayout()
        btn_browse = QPushButton("Select Folder...")
        btn_browse.clicked.connect(self._browse_folder)
        self.btn_rescan = QPushButton("Rescan")
        self.btn_rescan.setEnabled(False)
        self.btn_rescan.clicked.connect(self._start_scan)

        self.spin_jpg = QDoubleSpinBox()
        self.spin_jpg.setRange(0.1, 500.0)
        self.spin_jpg.setValue(10.0)
        self.spin_jpg.setSuffix(" MB")
        self.spin_jpg.setSingleStep(0.5)

        self.spin_png = QDoubleSpinBox()
        self.spin_png.setRange(0.1, 500.0)
        self.spin_png.setValue(1.0)
        self.spin_png.setSuffix(" MB")
        self.spin_png.setSingleStep(0.1)

        controls.addWidget(btn_browse)
        controls.addWidget(self.btn_rescan)
        controls.addStretch()
        controls.addWidget(QLabel("JPEG Limit:"))
        controls.addWidget(self.spin_jpg)
        controls.addSpacing(12)
        controls.addWidget(QLabel("PNG Limit:"))
        controls.addWidget(self.spin_png)
        layout.addLayout(controls)

        self.table = make_readonly_table(["Filename", "Subfolder", "Type", "Dimensions", "Size", "Status"])
        layout.addWidget(self.table, 1)

        self.progress = QProgressBar()
        self.progress.setVisible(False)
        layout.addWidget(self.progress)

        footer = QHBoxLayout()
        self.lbl_status = QLabel("Select or drop a folder to scan.")
        self.chk_subfolder = QCheckBox("Save compressed JPEGs to _Compressed subfolder (keep originals)")
        self.chk_subfolder.setChecked(True)
        self.btn_compress = QPushButton("Compress Flagged JPEGs Under Limit")
        self.btn_compress.setObjectName("PrimaryButton")
        self.btn_compress.setEnabled(False)
        self.btn_compress.clicked.connect(self._start_compress)

        footer.addWidget(self.lbl_status)
        footer.addStretch()
        footer.addWidget(self.chk_subfolder)
        footer.addWidget(self.btn_compress)
        layout.addLayout(footer)

    def _on_folder_dropped(self, paths: List[Path]):
        for p in paths:
            if p.is_dir():
                self.root_dir = p
                self._start_scan()
                break

    def _browse_folder(self):
        folder = QFileDialog.getExistingDirectory(self, "Select Root Folder to Scan")
        if folder:
            self.root_dir = Path(folder)
            self._start_scan()

    def _start_scan(self):
        if not self.root_dir or not self.root_dir.exists():
            return

        self.table.setRowCount(0)
        self.flagged_items.clear()
        self.btn_compress.setEnabled(False)
        self.btn_rescan.setEnabled(False)
        self.lbl_status.setText(f"Scanning {self.root_dir}...")

        self.scan_worker = SizeScanWorker(self.root_dir, self.spin_jpg.value(), self.spin_png.value())
        self.scan_worker.finishedScan.connect(self._on_scan_finished)
        self.scan_worker.start()

    def _on_scan_finished(self, flagged: List[Dict], total_scanned: int):
        self.flagged_items = flagged
        self.btn_rescan.setEnabled(True)

        jpg_flagged = 0
        png_flagged = 0

        for item in flagged:
            row = self.table.rowCount()
            self.table.insertRow(row)
            self.table.setItem(row, 0, QTableWidgetItem(item["path"].name))
            self.table.setItem(row, 1, QTableWidgetItem(item["rel_folder"]))
            self.table.setItem(row, 2, QTableWidgetItem(item["kind"]))
            self.table.setItem(row, 3, QTableWidgetItem(item["dims"]))
            self.table.setItem(row, 4, QTableWidgetItem(f"{item['size_bytes'] / MB_BYTES:.2f} MB"))
            self.table.setItem(row, 5, QTableWidgetItem("Over limit"))
            if item["kind"] == "JPEG":
                jpg_flagged += 1
            else:
                png_flagged += 1

        self.lbl_status.setText(
            f"Scanned {total_scanned} image(s) — Flagged: {jpg_flagged} JPEG(s), {png_flagged} PNG(s)."
        )
        self.btn_compress.setEnabled(jpg_flagged > 0)

    def _start_compress(self):
        jpg_jobs = [
            (row, item["path"])
            for row, item in enumerate(self.flagged_items)
            if item["kind"] == "JPEG"
        ]
        if not jpg_jobs:
            return

        if not self.chk_subfolder.isChecked():
            reply = QMessageBox.question(
                self,
                "Overwrite Original JPEGs?",
                f"This will overwrite {len(jpg_jobs)} JPEG file(s) in place while keeping original dimensions. Continue?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            )
            if reply != QMessageBox.StandardButton.Yes:
                return

        self.btn_compress.setEnabled(False)
        self.btn_rescan.setEnabled(False)
        self.progress.setVisible(True)
        self.progress.setRange(0, len(jpg_jobs))
        self.progress.setValue(0)

        max_bytes = int(self.spin_jpg.value() * MB_BYTES)
        self.compress_worker = CompressWorker(jpg_jobs, max_bytes, self.chk_subfolder.isChecked())
        self.compress_worker.rowUpdated.connect(self._on_row_compressed)
        self.compress_worker.progressUpdated.connect(lambda cur, tot: self.progress.setValue(cur))
        self.compress_worker.finishedCompress.connect(self._on_compress_finished)
        self.compress_worker.start()

    def _on_row_compressed(self, row: int, new_size: str, status: str):
        if new_size != "-":
            self.table.setItem(row, 4, QTableWidgetItem(new_size))
        self.table.setItem(row, 5, QTableWidgetItem(status))

    def _on_compress_finished(self, ok_count: int, total: int):
        self.progress.setVisible(False)
        self.btn_rescan.setEnabled(True)
        self.lbl_status.setText(f"Compressed {ok_count}/{total} flagged JPEG(s) under {self.spin_jpg.value():.1f} MB.")


# =============================================================================
# Main Window
# =============================================================================


APP_STYLESHEET = """
QMainWindow {
    background-color: #1e1f22;
    color: #e6e7ea;
}
QWidget {
    color: #e6e7ea;
    font-family: "Segoe UI", "San Francisco", sans-serif;
    font-size: 13px;
}
QListWidget#Sidebar {
    background-color: #17181b;
    border: none;
    border-right: 1px solid #2d2f36;
    padding: 10px 6px;
    outline: none;
}
QListWidget#Sidebar::item {
    padding: 10px 12px;
    margin: 2px 4px;
    border-radius: 6px;
}
QListWidget#Sidebar::item:selected {
    background-color: #2f6fed;
    color: #ffffff;
    font-weight: 600;
}
QListWidget#Sidebar::item:hover:!selected {
    background-color: #26282e;
}
QLabel#PageTitle {
    font-size: 20px;
    font-weight: 700;
    margin-bottom: 6px;
}
QFrame#DropArea {
    background-color: #24262b;
    border: 2px dashed #4a4e59;
    border-radius: 8px;
    padding: 12px;
}
QFrame#DropArea[dragActive="true"] {
    background-color: #22304d;
    border-color: #4c8dff;
}
QGroupBox {
    border: 1px solid #32353d;
    border-radius: 6px;
    margin-top: 10px;
    padding-top: 10px;
    font-weight: 600;
}
QGroupBox::title {
    subcontrol-origin: margin;
    left: 10px;
    padding: 0 4px;
}
QLineEdit, QPlainTextEdit, QSpinBox, QDoubleSpinBox, QComboBox {
    background-color: #27292f;
    border: 1px solid #3c4049;
    border-radius: 4px;
    padding: 5px 8px;
}
QTableWidget {
    background-color: #222429;
    alternate-background-color: #27292f;
    border: 1px solid #32353d;
    gridline-color: #32353d;
}
QHeaderView::section {
    background-color: #1b1d21;
    border: none;
    border-bottom: 1px solid #32353d;
    padding: 6px;
    font-weight: 600;
}
QPushButton {
    background-color: #2e3138;
    border: 1px solid #424651;
    border-radius: 5px;
    padding: 6px 14px;
}
QPushButton:hover {
    background-color: #383c45;
}
QPushButton:disabled {
    background-color: #24262b;
    color: #6d717d;
    border-color: #30333b;
}
QPushButton#PrimaryButton {
    background-color: #2f6fed;
    border-color: #2f6fed;
    color: #ffffff;
    font-weight: 600;
}
QPushButton#PrimaryButton:hover {
    background-color: #3c7bff;
}
QPushButton#PrimaryButton:disabled {
    background-color: #273759;
    border-color: #273759;
    color: #7c89a6;
}
"""


class LocToolkitWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("LocToolkit")
        self.resize(1060, 700)

        central = QWidget()
        self.setCentralWidget(central)
        root_layout = QHBoxLayout(central)
        root_layout.setContentsMargins(0, 0, 0, 0)
        root_layout.setSpacing(0)

        self.sidebar = QListWidget()
        self.sidebar.setObjectName("Sidebar")
        self.sidebar.setFixedWidth(230)

        self.stack = QStackedWidget()

        pages = [
            ("Filename Trimmer", FilenameTrimmerPage()),
            ("ITT Subtitle Splitter", ITTSplitterPage()),
            ("Resolution Renamer", ResolutionRenamerPage()),
            ("Language Duplicator", LanguageDuplicatorPage()),
            ("File Size Scanner", FileSizeScannerPage()),
        ]

        for label, widget in pages:
            self.sidebar.addItem(QListWidgetItem(label))
            container = QWidget()
            c_layout = QVBoxLayout(container)
            c_layout.setContentsMargins(18, 16, 18, 16)
            c_layout.addWidget(widget)
            self.stack.addWidget(container)

        self.sidebar.currentRowChanged.connect(self.stack.setCurrentIndex)
        self.sidebar.setCurrentRow(0)

        root_layout.addWidget(self.sidebar)
        root_layout.addWidget(self.stack, 1)


def main():
    app = QApplication(sys.argv)
    app.setStyle("Fusion")
    app.setStyleSheet(APP_STYLESHEET)
    font = QFont()
    font.setPointSize(10)
    app.setFont(font)

    win = LocToolkitWindow()
    win.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()