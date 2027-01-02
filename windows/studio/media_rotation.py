"""Occurrence-local rotation controls from EditorMediaRotationControls."""
from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QIcon, QPixmap
from .theme import ink, label, row, tool, tr
from . import measurements
from .button_surfaces import install
from formats.rotation import apply, normalized, slider_scale


def controls(ui, item, *, video=False):
    if not item or item.get("html_path") or item.get("source_html"):
        return
    if not video and len(ui.doc.data["clips"]) != 1 and item["id"] not in ui.doc.selection:
        return

    def value():
        return normalized(item.get("media_rotation"))

    def change(degrees=None, turns=None):
        state = value()
        if degrees is not None:
            state["adjustment"] = degrees
            title = "调平"
        elif turns:
            state["quarterTurns"] += turns
            title = "向右旋转 90°" if turns > 0 else "向左旋转 90°"
        else:
            state = {}
            title = "重置素材旋转"
        data = ui.doc.data
        with ui.doc.edit(title, ("media_rotation", item["id"]) if degrees is not None else None):
            apply(item, state, data["width"] / data["height"])
        reset.setEnabled(any(value().values()))
        if degrees is None:
            QTimer.singleShot(0, ui, lambda: ui.refresh(True) if ui.item is item else None)

    line = row(gap=6)
    caption = label("旋转")
    caption.setStyleSheet(f"font-size:13px;color:{ink.secondary};")
    line.addWidget(caption)
    quarter = value()["quarterTurns"]
    if quarter:
        readout = label(f"{-90 if quarter==3 else quarter*90}°")
        readout.setStyleSheet(f"font-size:12px;font-weight:500;color:{ink.secondary};")
        line.addWidget(readout)
    line.addStretch()
    for direction, key, title in ((-1, "left", "向左旋转 90°"), (1, "right", "向右旋转 90°")):
        b = tool("rotate", title, lambda step=direction: change(turns=step), 28, 16)
        if direction < 0:
            pix = b.icon().pixmap(32,32).toImage().flipped(Qt.Orientation.Horizontal)
            b.setIcon(QIcon(QPixmap.fromImage(pix)))
        b.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        b.setText("90°")
        b.setFixedWidth(61)
        install(b,"quiet",radius=8)
        measurements.identify(b, "editor.mediaRotation."+key)
        ui.inputs["media_rotate_"+key] = b
        line.addWidget(b)
    reset = tool("undo", "重置素材旋转", lambda: change(), 28, 14)
    measurements.identify(reset, "editor.mediaRotation.reset")
    reset.setFixedWidth(34)
    install(reset,"quiet",radius=8)
    reset.setEnabled(any(value().values()))
    ui.inputs["media_rotate_reset"] = reset
    line.addWidget(reset)
    ui.form.addLayout(line)
    ui.slider("调平", "straighten", -45, 45, 0., suffix="°", decimals=1,
              value=value()["adjustment"], fn=lambda v: change(degrees=v))
    ui.inputs["straighten"].centered_scale = slider_scale()
    hint = tr("微调角度，自动放大画面以填满四角。")
    ui.inputs["straighten"].setToolTip(hint)
    slider_row = ui.form.itemAt(ui.form.count()-1).layout()
    slider_row.itemAt(slider_row.count()-1).widget().setToolTip(hint)
