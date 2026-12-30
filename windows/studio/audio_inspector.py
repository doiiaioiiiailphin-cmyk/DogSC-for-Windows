"""EditorAudioClipInspector for an individual timeline sound."""
from __future__ import annotations

from pathlib import Path
from PySide6.QtCore import QSize, QTimer, Qt
from PySide6.QtWidgets import QSizePolicy

from .measured_text import LineLabel
from .media_catalog import display_name
from .overlay_controls import section, setup
from .theme import ink, tr

KINDS = {"music": "音乐", "voiceover": "旁白", "effect": "音效"}


class SourceName(LineLabel):
    def __init__(self, name):
        super().__init__("", 11, color=ink.mark)
        self.source_name = name
        self.setAccessibleName(name)
        self.setFixedHeight(14)
        self.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Fixed)
        font = self.font()
        font.setPixelSize(11)
        self.setFont(font)
        self.setText(name)
        self.full = super().sizeHint()

    def minimumSizeHint(self):
        return QSize(0, 14)

    def sizeHint(self):
        return self.full if hasattr(self, "full") else super().sizeHint()

    def resizeEvent(self, event):
        text = self.source_name
        if self.width() < self.full.width():
            text = self.fontMetrics().elidedText(text, Qt.TextElideMode.ElideMiddle, self.width())
        self.setText(text)
        super().resizeEvent(event)


def defaults(kind, seconds):
    if kind == "voiceover":
        return .9, .015, .04
    if kind == "effect":
        return .9, 0., 0.
    return .4, min(.8, seconds / 4), min(1.5, seconds / 3)


def clip_controls(ui):
    item = ui.item
    kind = item.get("audio_kind") or item.get("kind", "music")
    volume, fade_in, fade_out = defaults(kind, item["duration"])
    setup(ui, "音乐与音效", spacing=16)
    path = item.get("path") or ""
    ui.form.addWidget(SourceName(display_name(ui.doc.data, path) or item.get("name") or Path(path).name))

    def update_kind(target):
        if target == kind or ui.item is not item:
            return
        if not ui.doc.locked(item) and not ui.doc.locked(item | {"audio_kind": target}):
            with ui.doc.edit("更改音频类型"):
                item["audio_kind"] = target
                if "kind" in item:
                    item["kind"] = target
                if target == "voiceover":
                    item["duck"] = False
        QTimer.singleShot(0, ui, lambda: ui.refresh(True))

    section(ui, "类型", "list")
    ui.inputs["audio_kind"] = ui._segments(KINDS, kind, update_kind)
    section(ui, "音量", "speaker")
    ui.slider("音量", "volume", 0, 100, volume, "%", 100)
    ui.check("静音", "muted")
    if kind != "voiceover":
        ui.check("有人说话时自动压低", "duck")
        ui.inputs["duck"].setToolTip(tr("根据字幕和未静音的旁白片段压低音量"))
    section(ui, "进入与退出", "swap")
    ui.slider("淡入", "fade_in", 0, 5, fade_in, " s", 1, 3)
    ui.slider("淡出", "fade_out", 0, 5, fade_out, " s", 1, 3)
    ui.remove_button("删除音频")

