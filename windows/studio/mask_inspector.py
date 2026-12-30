"""The two native inspector modes edit one source-relative MosaicClip."""
from __future__ import annotations

from PySide6.QtCore import QTimer

from .document import clamp
from .overlay_controls import choose, position, remove, section, setup


def mask_controls(ui):
    item = ui.item
    soft = item["type"] == "blur"
    setup(ui, "柔化" if soft else "突出", 14)

    def effect(kind):
        if kind == item["type"]:
            return
        with ui.doc.edit("调整区域效果"):
            if item["type"] == "spotlight":
                item["dim"] = item.pop("opacity", .22)
            item.update(type=kind, mode="blur")
            if kind == "spotlight":
                item["opacity"] = item.get("dim", .22)
        QTimer.singleShot(0, ui, lambda: ui.refresh(True))

    section(ui, "区域效果", "regionBlur")
    choose(ui, {"blur": "柔化", "spotlight": "突出"}, item["type"], effect)
    if soft:
        ui.slider("强度", "radius", 0, 100, 22., "%", 2.5)
        ui.inputs["radius"].knee = 0
    else:
        ui.slider("暗度", "opacity", 0, 75, .22, "%", 100)

    def corner(radius):
        with ui.doc.edit("调整圆角", ("radius", item["id"])):
            item.update(roundness=radius, shape="rounded")

    ui.slider("圆角", "roundness", 0, 50, .08, "%", 100, fn=corner)

    section(ui, "过渡", "swap")
    current = item.get("transition_style", "smooth" if item.get("fade_in") or item.get("fade_out") else "none")

    def transition(style):
        if style == current:
            return
        with ui.doc.edit("调整过渡"):
            item["transition_style"] = style
            item.setdefault("fade_in", .3)
            item.setdefault("fade_out", .3)
        QTimer.singleShot(0, ui, lambda: ui.refresh(True))

    choose(ui, {"none": "无", "linear": "线性", "smooth": "平滑"}, current, transition)
    if current != "none":
        ui.slider("进入时长", "fade_in", 0, 2, .3, "s", 1, 2)
        ui.slider("退出时长", "fade_out", 0, 2, .3, "s", 1, 2)

    section(ui, "位置与尺寸", "move")
    sync = position(ui, mask=True)

    def resize(axis, center, value):
        # NormalizedOverlayRect stores the top-left, whereas the Windows
        # compositor stores the centre. Resizing keeps the near edge fixed.
        origin = item.get(center, .5) - item.get(axis, .30 if axis == "w" else .22) / 2
        with ui.doc.edit("调整效果区域", ("mask", item["id"], axis)):
            item[axis] = value
            item[center] = clamp(origin, 0., 1 - value) + value / 2
        sync()

    ui.slider("宽度", "w", 1, 100, .30, "%", 100, fn=lambda n: resize("w", "x", n))
    ui.slider("高度", "h", 1, 100, .22, "%", 100, fn=lambda n: resize("h", "y", n))
    remove(ui, "删除柔化" if soft else "删除突出")
