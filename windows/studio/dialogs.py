"""Export and project settings, action progress, shortcuts and copy attributes."""

from __future__ import annotations
from pathlib import Path
import re

from PySide6.QtCore import QStandardPaths, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QDialog,
    QFormLayout,
    QTabWidget,
    QCheckBox,
    QLineEdit,
    QSpinBox,
    QComboBox,
    QProgressBar,
    QFileDialog,
    QMessageBox,
)

from .theme import tr, col, row, line, panel, button, label, tool, style_sheet, scroll
from .keymap import ACTIONS, EXTRA, hotkeys
from .document import timecode, track
from .storage import dimensions
from .jobs import Job
from .preferences import Preferences as Preferences
from .shortcut_sheet import Keys as Keys
from .recording_sheet import RecordingImport as RecordingImport
from .attribute_sheet import AttributeDialog as AttributeDialog

CODECS = {"av1": "AV1 · MP4", "h264": "H.264 · MP4", "hevc": "HEVC · MP4", "aac": "音频 · M4A"}
QUALITY = {"low": "较小文件", "medium": "标准", "high": "高画质", "max": "最高画质"}
RESOLUTION = {0: "原始素材", 1280: "720p", 1920: "1080p", 2560: "1440p", 3840: "4K"}
RATES = {
    0: "跟随素材",
    24: "24 fps",
    25: "25 fps",
    30: "30 fps",
    50: "50 fps",
    60: "60 fps",
    90: "90 fps",
    120: "120 fps",
}


def flag(settings, key, default=False):
    return settings.value(key, default, type=bool)


def choose(values, selected):
    from ui_popups import prepare_combo
    w = prepare_combo(QComboBox())
    for k, v in values.items():
        w.addItem(tr(v), k)
    w.setCurrentIndex(max(0, w.findData(selected)))
    w.setMinimumWidth(110)
    return w


def safe_name(s):
    return re.sub(r'[\x00-\x1f<>:"/\\|?*]', "_", s).strip(" .")[:100] or "DogSC"


def opener(path):
    return QDesktopServices.openUrl(QUrl.fromLocalFile(str(path)))


def alerts(parent, title, detail):
    QMessageBox.warning(parent, tr(title), str(detail))


def labeled_form(parent):
    layout = QFormLayout(parent)
    layout.setContentsMargins(12, 12, 12, 12)
    layout.setHorizontalSpacing(16)
    layout.setVerticalSpacing(11)
    layout.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
    return layout


def actions(dialog, layout, accept_text="确定"):
    r = row(gap=7)
    r.addStretch()
    r.addWidget(button("取消", dialog.reject, role="secondary"))
    okay = button(accept_text, dialog.accept, role="primary")
    okay.setDefault(True)
    r.addWidget(okay)
    layout.addLayout(r)


class Base(QDialog):
    def __init__(self, parent, title, width):
        super().__init__(parent)
        self.setWindowTitle(tr(title))
        self.setStyleSheet(style_sheet())
        self.setMinimumWidth(width)
        self.body = col(self, 16, 12)


class Progress(Base):
    def __init__(self, parent, title, fn, *, cancel=True):
        super().__init__(parent, title, 360)
        self.result_value = None
        self.exc = None
        self.body.addWidget(label(title, "title"))
        self.bar = QProgressBar()
        self.bar.setTextVisible(False)
        self.bar.setRange(0, 0)
        self.body.addWidget(self.bar)
        self.detail = label("", "small")
        self.body.addWidget(self.detail)
        self.stop = button("取消", self.reject, role="secondary")
        self.stop.setVisible(cancel)
        self.body.addWidget(self.stop)
        self.can_cancel = cancel
        self.task = Job(fn, self._complete, self._error, self._progress)

    def _progress(self, v):
        self.bar.setRange(0, 1000)
        self.bar.setValue(round(v * 1000))
        self.detail.setText(f"{v:.1%}")

    def _complete(self, value):
        self.task = None
        self.result_value = value
        self.accept()

    def _error(self, exc):
        self.exc = exc
        self.task = None
        super().reject()

    def reject(self):
        if self.task:
            if self.can_cancel:
                self.task.cancel()
                self.stop.setEnabled(False)
                self.stop.setText(tr("正在取消…"))
            return
        super().reject()

    @classmethod
    def run(cls, parent, title, fn):
        dialog = cls(parent, title, fn)
        if dialog.exec():
            return dialog.result_value
        if (
            dialog.exc
            and not isinstance(dialog.exc, InterruptedError)
            and type(dialog.exc).__name__ != "ExportCancelled"
        ):
            raise dialog.exc
        return None


from .export_ui import ExportDialog as ExportDialog
