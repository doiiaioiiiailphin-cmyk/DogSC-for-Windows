"""StickerClip inspector. Image cards and editable titles share the same track."""
from __future__ import annotations

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QSizePolicy

from engine.stickers import is_sticker
from .button_surfaces import install
from .overlay_controls import ColorInput, choose, durations, optional_row, position, remove, section, setup
from .overlays import ControlWell, prop
from .theme import ink, row, tool, tr
from .title_inspector import title_controls

ENTRANCE = {"none": "无", "fade": "淡入", "pop": "弹出", "slide": "滑入"}
DIRECTION = {"slideLeft": "从左", "slideUp": "从上", "slideRight": "从右", "slideDown": "从下"}
EXIT = {None: "同入场", "none": "无", "fade": "淡出", "pop": "收缩"}


def layer_controls(ui):
    ordered = [(item.get("layer", i), item) for i, item in enumerate(ui.doc.data["effects"])
               if is_sticker(item)]
    if len(ordered) < 2:
        return
    items = [item for _, item in sorted(ordered, key=lambda pair: (pair[0], pair[1]["id"].upper()))]
    n = items.index(ui.item)
    line = prop("层级")
    surface = ControlWell(9)
    surface.setFixedHeight(30)
    controls = row(surface, 2, 2)
    hint = tr("当前第 %lld 层，共 %lld 层（摄像头始终在贴图上方）")
    hint = hint.replace("%lld", str(n + 1), 1).replace("%lld", str(len(items)))
    surface.setToolTip(hint)

    def move(to):
        if ui.doc.locked(ui.item) or to == n:
            return
        with ui.doc.edit("调整贴图层级"):
            items.insert(to, items.pop(n))
            for rank, item in enumerate(items):
                item["layer"] = rank
        QTimer.singleShot(0, ui, lambda: ui.refresh(True))

    for name, symbol, dest in (
        ("置底", "square.3.layers.3d.bottom.filled", 0),
        ("下移", "square.2.layers.3d.bottom.filled", n - 1),
        ("上移", "square.2.layers.3d.top.filled", n + 1),
        ("置顶", "square.3.layers.3d.top.filled", len(items) - 1),
    ):
        control = tool(symbol, name, lambda to=dest: move(to), 26, 14, ink.secondary)
        control.setAccessibleName(tr(name + "贴图"))
        control.setAccessibleDescription(hint)
        control.setMinimumWidth(12)
        control.setMaximumWidth(200)
        control.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        control.setEnabled(0 <= dest < len(items) and dest != n)
        control.setStyleSheet("QToolButton{background:transparent;border:0;padding:0;}")
        controls.addWidget(install(control,"toolbarWide",radius=7), 1)
    line.addWidget(surface, 1)
    ui.form.addLayout(line)


def animation(ui):
    section(ui, "动画", "sparkle")
    item = ui.item
    entrance = item.get("animation", "pop")
    current = "slide" if entrance.startswith("slide") else entrance
    direction = entrance if entrance in DIRECTION else "slideRight" if "Right" in entrance else "slideLeft"

    def change(key, value):
        if item.get(key) == value:
            return
        with ui.doc.edit("调整贴图动画"):
            if value is None:
                item.pop(key, None)
            else:
                item[key] = value

    def enter(style):
        if style != current:
            change("animation", direction if style == "slide" else style)
            QTimer.singleShot(0, ui, lambda: ui.refresh(True))

    choose(ui, ENTRANCE, current, enter, title="入场", access="贴图入场方式")
    if current == "slide":
        choose(ui, DIRECTION, direction, lambda value: change("animation", value),
               title="方向", access="贴图滑入方向")
    # Explicit diagonal slides in older projects keep their saved movement
    # until the user picks another direction or resets the exit to automatic.
    leaving = item.get("exit_animation")
    choose(ui, EXIT, leaving if leaving in EXIT else None, lambda value: change("exit_animation", value),
           title="退场", access="贴图退场方式")
    ui.group_buttons[-1].buttons()[0].setToolTip(tr("按入场的反向动作退场"))
    durations(ui)


def appearance(ui, title):
    item = ui.item
    section(ui, "外观", "halfCircle")
    ui.slider("阴影", "shadow", 0, 100, .24, "%", 100)
    if not title or item.get("border", 0) > 0 or item.get("radius", 0) > 0:
        ui.slider("圆角", "radius", 0, 160, 18)

        def border(value):
            with ui.doc.edit("调整贴图", ("border", item["id"])):
                item["border"] = value
            show_color(value > 0)

        ui.slider("描边", "border", 0, 40, 0, fn=border)
        show_color = optional_row(ui, lambda: ColorInput(ui, "描边颜色", "border_color"),
                                  item.get("border", 0) > 0)
    ui.slider("透明度", "opacity", 0, 100, 1., "%", 100)
    # The native 100% field extends one point into its 18 pt gutter.
    # Maintain the same slider width as the other property rows.
    opacity_row = ui.form.itemAt(ui.form.count()-1).layout()
    readout = opacity_row.itemAt(3).widget()
    opacity_row.itemAt(2).spacerItem().changeSize(max(0, 52-readout.width()), 0)
    section(ui, "背景", "layers")
    if not item.get("hide_screen"):
        def blur(value):
            ui._write("backdrop_blur", value)
            show_camera(value > .01)

        ui.slider("虚化", "backdrop_blur", 0, 60, 20., fn=blur)
        ui.inputs["backdrop_blur"].knee = 7.5
        show_camera = optional_row(ui, lambda: ui.check("同时虚化摄像头", "blur_camera"),
                                   item.get("backdrop_blur", 20.) > .01)
    ui.check("隐藏录屏", "hide_screen", refresh=True).setToolTip(tr("贴图期间隐藏录屏画面"))
    ui.check("隐藏摄像头", "hide_camera").setToolTip(tr("贴图期间隐藏摄像头"))


def sticker_controls(ui):
    item = ui.item
    title = bool(item.get("face"))
    setup(ui, "标题" if title else "贴图")
    if not title and item.get("design"):
        from engine.ink import is_ink
        if is_ink(item):
            from .ink_inspector import controls
            return controls(ui)
    if title:
        title_controls(ui)
    appearance(ui, title)
    section(ui, "位置与尺寸", "move")
    position(ui)

    def width(value):
        with ui.doc.edit("调整贴图", ("sticker-size", item["id"])):
            item.update(w=value, preserve_aspect=True)

    ui.slider("大小", "w", 2, 150, .38, "%", 100, fn=width)
    ui.slider("旋转", "rotation", -180, 180, 0., "°")
    layer_controls(ui)
    animation(ui)
    remove(ui, "删除标题" if title else "删除贴图")
