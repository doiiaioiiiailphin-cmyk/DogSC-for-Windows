"""SkyInk palette, typography, English strings and DogSC's line icons."""

from __future__ import annotations
import base64
import json
import math
import zlib
from pathlib import Path
import re
from functools import lru_cache

from ui_fonts import CJK_FAMILY, register_fonts, ui_families, ui_font
from ui_popups import configure_tooltips, menu_highlight

from PySide6.QtCore import Qt, QRectF, QSize
from PySide6.QtGui import (
    QColor,
    QPen,
    QPainter,
    QPainterPath,
    QImage,
    QTransform,
    QIcon,
    QPixmap,
    QFont,
    QFontDatabase,
)
from PySide6.QtWidgets import (
    QApplication,
    QWidget,
    QFrame,
    QHBoxLayout,
    QVBoxLayout,
    QPushButton,
    QToolButton,
    QLabel,
    QScrollArea,
    QSizePolicy,
    QMenu,
    QSlider,
)

ROOT = Path(__file__).resolve().parent
# These are the original v0.4.3 paths and author-coloured controls. Every
# sample's source, extraction method and SHA-256 chain live in the same bundle.
_BUNDLE = json.loads((ROOT / "glyphs.json").read_bytes())
if _BUNDLE.get("version") != 2:
    raise ValueError("Unsupported DogSC glyph resource")
_LIBRARY = json.loads((ROOT / "project_assets.json").read_bytes())
VECTORS = _BUNDLE["vectors"] | _LIBRARY["vectors"]
SYMBOLS = _BUNDLE["symbols"]
GLYPHS = {}
for _name, _record in VECTORS.items():
    if _record["family"] in ("AppLineIcon", "TimelineGlyph"):
        _layers = {v["role"]: v["commands"] for v in _record["layers"]}
        GLYPHS[_name] = [_layers.get(k, []) for k in ("face", "accent", "outline")]
SOLID = {k for k in GLYPHS if VECTORS[k]["layers"][-1]["operation"] == "fill"}
STYLE_PAIRS = dict(
    page=("F2F2F2", "0A0A0A"),
    sheet=("FCFCFC", "141414"),
    tools=("FFFFFF", "141414"),
    raised=("FFFFFF", "222222"),
    inset=("EBEBEB", "090909"),
    title=("181C24", "F4F6F9"),
    body=("3C424B", "CFD4DB"),
    secondary=("5B626D", "AAB2BD"),
    mark=("68717D", "939DAA"),
    action=("155FC5", "88C3FF"),
    inverse=("FFFFFF", "09182F"),
    signal=("B6352C", "FF9388"),
    focus=("0953AD", "86C4FF"),
    textField=("EEEEEF", "262629"),
    hover=("EAEAEC", "2D2D31"),
    divider=("DDDDDF", "313134"),
    fine=("E9E9EC", "262628"),
    accent=("EAF0FA", "1E3044"),
    selection=("E5ECF6", "20262C"),
    control=("F1F1F2", "1F1F1F"),
    # EditorToolbarPressButtonStyle overlays primaryText on cardFill.
    cardHover=("E3E3E5", "2E2E2E"),
    cardPressed=("D7D7D9", "393939"),
    track=("F7F7F8", "111113"),
    dim=("BDC0C5", "494C52"),
    down=("DADCE0", "35373B"),
)
ink = type("SkyInk", (), {})()
for key, pair in STYLE_PAIRS.items():
    setattr(ink, key, "#" + pair[0])
ink.dark = False
ink.language = "zh"
ink.family = CJK_FAMILY
translations = {}
FALLBACK = {
    "显示或隐藏录制条": "Show or Hide Recording Bar",
    "关闭剪辑台": "Close Editor",
    "退出 DogSC": "Quit DogSC",
    "总音量": "Master Volume",
    "统一响度": "Match Loudness",
    "系统声音偏移": "System Audio Offset",
    "麦克风偏移": "Microphone Offset",
    "摄像头偏移": "Camera Offset",
    "光标偏移": "Cursor Offset",
    "剪辑台": "Editor",
    "配乐": "Music",
    "请原作者喝杯咖啡": "Buy the Original Author a Coffee",
    "喜欢 DogSC？请原作者喝杯咖啡": "Enjoy DogSC? Buy the original author a coffee",
    "在 GitHub 上查看 Windows 版": "View DogSC for Windows on GitHub",
    "素材": "Media",
    "标题": "Titles",
    "字幕": "Subtitles",
    "助手": "Assistant",
    "在播放头添加": "Add at playhead",
    "导入文件": "Import files",
    "添加素材": "Add media",
    "进入剪辑台": "Open editor",
    "打开最近项目": "Open recent",
    "视频和图片": "Video and images",
    "时间线": "Timeline",
    "添加片段": "Add clip",
    "导出偏好": "Export settings",
    "所有字幕的样式": "Style for all captions",
    "全部字幕的样式": "All subtitles",
    "画面": "Screen",
    "录制": "Record",
    "运镜": "Motion",
    "视频": "Video",
    "音频": "Audio",
    "素材库": "Library",
    "剪辑": "Edit",
    "打开工程": "Open project",
    "适应": "Fit",
    "分割": "Split",
    "分割片段": "Split clip",
    "原画": "Original",
    "流畅": "Smooth",
    "场景预设": "Scene presets",
    "音量": "Volume",
    "打开项目…": "Open project…",
    "更新下载或校验失败": "Update download or verification failed",
    "无法启动安装程序": "Couldn’t start the installer",
    "未命名": "Untitled",
    "保存项目": "Save project",
    "另存为…": "Save as…",
    "轨道": "Tracks",
    "画中画": "Overlay",
    "缩放": "Zoom",
    "删除": "Delete",
    "全览": "Overview",
    "跳到开头": "Go to start",
    "插入黑场": "Insert black",
    "开始导出": "Export",
    "取消": "Cancel",
    "保存": "Save",
    "打开": "Open",
    "关闭": "Close",
    "打开文件夹": "Show in Explorer",
    "仅粘贴": "Paste only",
    "仅播放选区": "Play selection only",
    "导出": "Export",
    "快捷键": "Shortcuts",
    "退出": "Quit",
    "检查器": "Inspector",
    "保存副本": "Save a copy",
    "插入定格": "Freeze frame",
    "定格": "Freeze",
    "撤销": "Undo",
    "重做": "Redo",
    "Windows 窗口": "Windows App",
    "Windows 浏览器": "Windows Browser",
    "选择窗口图标…": "Choose window icon…",
    "更换窗口图标…": "Change window icon…",
    "更换窗口图标": "Change window icon",
    "移除窗口图标": "Remove window icon",
    "在文件资源管理器中显示当前项目": "Show current project in File Explorer",
    "放弃修改": "Discard Changes",
    "恢复项目": "Recover Project",
    "上次编辑未正常结束，恢复暂存的修改？": "Restore changes from the interrupted editing session?",
    "保存对当前项目的修改？": "Save your changes to the current project?",
    "替换字幕": "Replace Captions",
    "替换现有字幕？可用撤销恢复。": "Replace existing captions? You can undo this change.",
    "替换": "Replace",
    "恢复": "Restore",
    "好": "OK",
    "无法读取窗口图标。": "Could not read the window icon.",
    "拖动片段重新排序，拖两端修剪。点时间尺定位播放头，按 {play} 播放或暂停。":
        "Drag clips to reorder or drag their edges to trim. Click the ruler to seek. Press {play} to play or pause.",
    "{split} 在播放头切开，{delete} 删除选中内容。{trim_left} 向前修剪，{trim_right} 向后修剪。按 {undo} 撤销。":
        "{split} splits at the playhead. {delete} deletes the selection. {trim_left} trims the start and {trim_right} trims the end. Press {undo} to undo.",
}


def configure(resources, language="zh", theme="system"):
    from ui_shortcuts import catalog_text
    app = QApplication.instance()
    if not translations:
        file = Path(resources) / "en.lproj" / "Localizable.strings"
        if file.exists():
            for a, b in re.findall(
                r'^("(?:\\.|[^"\\])*")\s*=\s*("(?:\\.|[^"\\])*");', file.read_text("utf8"), re.M
            ):
                try:
                    translations[catalog_text(json.loads(a))] = catalog_text(json.loads(b))
                except ValueError:
                    pass
        for key,value in FALLBACK.items():
            translations.setdefault(key,value)
    ink.dark = theme == "dark" or theme == "system" and app.styleHints().colorScheme() == Qt.ColorScheme.Dark
    ink.language = language
    register_fonts(resources)
    ink.families = ui_families()
    configure_tooltips(ink.dark,ink.language)
    ink.family = next(
        (
            f
            for f in ink.families
            if f in QFontDatabase.families()
        ),
        "Sans Serif",
    )
    from .measurements import data
    palette=data()["colors"]["dark" if ink.dark else "light"]
    for key, pair in STYLE_PAIRS.items():
        sample=palette.get(key)
        if sample and sample[3]==1:
            value=QColor.fromRgbF(*sample).name().upper()
        else:
            value="#" + pair[int(ink.dark)]
        setattr(ink, key, value)
    icon.cache_clear()


def tr(value):
    if not value or ink.language != "en":
        return value
    if value in translations:
        return translations[value]
    if "  " in value:
        start, _, end = value.partition("  ")
        return translations.get(start, start) + "  " + end
    return value


def font(size=12, bold=False, mono=False):
    f = ui_font(digits=mono)
    f.setPixelSize(size)
    f.setWeight(QFont.Weight.DemiBold if bold else QFont.Weight.Normal)
    return f


def search_field_style(size=13, *, raised=False):
    # AppKit's placeholder uses tertiary ink on dark surfaces and a
    # translucent neutral over the local fill in light mode.
    tone=ink.mark if ink.dark else "#bfbfbf" if raised else "#b4b4b4"
    return ("QLineEdit,QLineEdit:focus{background:transparent;border:0;padding:0;min-height:0;"
            f"font-size:{size}px;color:{ink.title};placeholder-text-color:{tone};}}")


def style_sheet():
    c = ink
    families='", "'.join(getattr(c,"families",[c.family]))
    return f"""
    QWidget {{color:{c.title};selection-background-color:{c.action};selection-color:{c.inverse};
        font-family:"{families}";font-size:12px;outline:none;}}
    QDialog,QMainWindow,QMessageBox,QWidget#sheet {{background:{c.sheet};}}
    QWidget#page {{background:{c.page};}}
    QWidget#tools {{background:{c.tools};}}
    QWidget#group {{background:{c.inset};border-radius:8px;}}
    QWidget#card {{background:{c.raised};border:1px solid {c.divider};border-radius:10px;}}
    QFrame#hair {{background:{c.divider};border:0;}}
    QLabel {{background:transparent;border:none;}}
    QLabel[role="title"] {{font-weight:600;font-size:15px;}}
    QLabel[role="small"] {{font-size:11px;color:{c.secondary};}}
    QLabel[role="section"] {{font-size:13px;font-weight:600;}}
    QLabel[role="muted"] {{color:{c.secondary};}}
    QLabel[role="hint"] {{font-size:11px;color:{c.mark};}}
    QLabel[role="error"] {{color:{c.signal};}}
    QToolButton, QPushButton {{border:0;background:transparent;border-radius:6px;
        padding:3px;color:{c.body}; text-align:center;}}
    QPushButton {{padding:5px 8px;}}
    QToolButton:hover,QPushButton:hover {{background:{c.hover};}}
    QToolButton:pressed,QPushButton:pressed {{background:{c.down};}}
    QToolButton:checked,QPushButton:checked {{background:{c.accent};color:{c.action};}}
    QPushButton#primary,QToolButton#primary {{background:{c.action};color:{c.inverse};font-weight:600;border-radius:9px;padding:5px 10px;}}
    QPushButton#primary:hover,QToolButton#primary:hover {{background:{c.focus};}}
    QPushButton#secondary,QToolButton#secondary {{background:{c.textField};border-radius:7px;font-weight:500;}}
    QPushButton#secondary:hover,QToolButton#secondary:hover {{background:{c.down};}}
    QPushButton#danger {{color:{c.signal};}}
    QPushButton#segment,QToolButton#segment {{padding:1px 4px;background:transparent;font-size:11px;}}
    QPushButton#segment:checked,QToolButton#segment:checked {{background:{c.raised};color:{c.title};}}
    QPushButton#segment:hover:!checked,QToolButton#segment:hover:!checked {{background:{c.hover};}}
    QToolButton:disabled,QPushButton:disabled {{color:{c.dim};}}
    QToolButton::menu-indicator,QPushButton::menu-indicator {{image:none;width:0;}}
    QLineEdit,QTextEdit,QPlainTextEdit,QDoubleSpinBox,QSpinBox,QComboBox {{
        border:1px solid transparent;border-radius:7px;background:{c.textField};
        padding:3px 6px;color:{c.title};min-height:19px;}}
    QLineEdit,QTextEdit,QPlainTextEdit,QDoubleSpinBox,QSpinBox {{
        selection-background-color:{"#3F638B" if c.dark else "#B3D7FF"};
        selection-color:{"#FFFFFF" if c.dark else "#000000"};}}
    QLineEdit:focus,QTextEdit:focus,QPlainTextEdit:focus,QDoubleSpinBox:focus,QSpinBox:focus,QComboBox:focus {{
        background:{c.raised};border:1px solid {c.action};}}
    QComboBox::drop-down {{width:18px;border:0;}}
    QMenu,QComboBox QAbstractItemView {{border:1px solid {c.divider};background:{c.raised};
        color:{c.title};border-radius:8px;padding:4px;}}
    QMenu::item {{padding:5px 25px 5px 11px;border-radius:5px;}}
    QMenu::item:selected {{background:{menu_highlight(c.dark)};color:white;}}
    QMenu::item:disabled {{color:{c.dim};}}
    QMenu::separator {{height:1px;background:{c.divider};margin:4px;}}
    QSplitter::handle {{background:{c.divider};}}
    QSplitter::handle:hover {{background:{c.action};}}
    QScrollArea,QAbstractScrollArea {{border:0;background:transparent;}}
    QScrollBar:vertical {{width:8px;background:transparent;margin:0;}}
    QScrollBar:horizontal {{height:8px;background:transparent;margin:0;}}
    QScrollBar::handle {{background:{c.dim};border-radius:3px;min-width:25px;min-height:25px;}}
    QScrollBar::handle:hover {{background:{c.mark};}}
    QScrollBar::add-line,QScrollBar::sub-line {{background:none;height:0;width:0;}}
    QScrollBar::add-page,QScrollBar::sub-page {{background:transparent;}}
    QSlider::groove:horizontal {{height:3px;background:{c.divider};border-radius:1px;}}
    QSlider::sub-page:horizontal {{background:{c.action};border-radius:1px;}}
    QSlider::handle:horizontal {{background:{c.raised};border:1px solid {c.divider};width:12px;margin:-5.5px 0;border-radius:7px;}}
    QSlider::handle:horizontal:hover {{border:1px solid {c.action};}}
    QListWidget {{background:transparent;border:0;}}
    QListWidget::item {{padding:5px 4px;border-radius:6px;}}
    QListWidget::item:selected {{background:{c.accent};color:{c.action};}}
    QListWidget::item:hover:!selected {{background:{c.hover};}}
    QTabWidget::pane {{border:1px solid {c.divider};border-radius:7px;}}
    QTabBar::tab {{padding:7px 12px;border-radius:7px;color:{c.body};}}
    QTabBar::tab:selected {{background:{c.accent};color:{c.action};}}
    QProgressBar {{border:none;height:6px;background:{c.inset};border-radius:3px;}}
    QProgressBar::chunk {{background:{c.action};border-radius:3px;}}
    QCheckBox {{spacing:6px;}}
    """


def symbol_kind(name):
    return name if name in VECTORS else SYMBOLS.get(name, name)


_CAP = (Qt.PenCapStyle.FlatCap, Qt.PenCapStyle.RoundCap, Qt.PenCapStyle.SquareCap)
_JOIN = (Qt.PenJoinStyle.MiterJoin, Qt.PenJoinStyle.RoundJoin, Qt.PenJoinStyle.BevelJoin)


@lru_cache(maxsize=1200)
def native_paths(name):
    """Original CGPath control points in layer order, in the view's local grid."""
    result = []
    for layer in VECTORS[name]["layers"]:
        path = QPainterPath()
        path.setFillRule(Qt.FillRule.WindingFill)
        for command in layer["commands"]:
            verb, *v = command
            if verb == "M":
                path.moveTo(*v)
            elif verb == "L":
                path.lineTo(*v)
            elif verb == "Q":
                path.quadTo(*v)
            elif verb == "C":
                path.cubicTo(*v)
            elif verb == "Z":
                path.closeSubpath()
            else:
                raise ValueError(f"Unknown CGPath verb {verb}")
        matrix = QTransform(*layer["transform"])
        if not matrix.isIdentity():
            path = matrix.map(path)
        result.append(path)
    return tuple(result)


@lru_cache(maxsize=384)
def paths(name):
    # Existing callers expect the soft fill, solid fill and outline in this order.
    name = symbol_kind(name)
    by_role = {layer["role"]: path for layer, path in zip(VECTORS[name]["layers"], native_paths(name))}
    return tuple(by_role.get(role, QPainterPath()) for role in ("face", "accent", "outline"))


def _pen_width(name, family, width, size, scale):
    # AppLineIcon.swift:35–47, TimelineGlyph.swift:474, RecorderGlyph.swift:100.
    # The recorded width is at the native grid. Restore only the size-dependent
    # stroke bounds when an exact-size ImageRenderer sample is unavailable.
    if family == "AppLineIcon":
        if name in ("moon", "sun", "arrowUpRight"):
            return width
        if name in ("settings", "sliders"):
            return max(1.25 / scale, width)
        if name in ("projects", "record"):
            return max(min(1.18, size * .119) / scale, width)
        return width if size >= 28 else min(max(width, 1.25 / scale), 1.6 / scale)
    if family == "TimelineGlyph":
        return max(1.1 / scale, width)
    if family == "RecorderGlyph":
        return max(1.25 / scale, width)
    if family in ("WindowMark", "EditorShelfSymbol"):
        return width / scale
    return width


def vector_glyph(p, name, rect, color=None):
    """Paint only the original vector data. Kept separate for the raster comparison."""
    name = symbol_kind(name)
    record = VECTORS[name]
    width, height = record["width"], record["height"]
    family = record["family"]
    scale = min(rect.width() / width, rect.height() / height)
    if scale <= 0:
        return
    tint = QColor(color or ink.body)
    p.save()
    try:
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.translate(rect.center().x() - scale * width / 2, rect.center().y() - scale * height / 2)
        p.scale(scale, scale)
        alpha = p.opacity()
        for layer, path in zip(record["layers"], native_paths(name)):
            if path.isEmpty():
                continue
            p.setOpacity(alpha * layer["opacity"])
            if layer["operation"] == "fill":
                p.fillPath(path, tint)
                continue
            if family == "EditorShelfSymbol":
                # EditorLibraryRail.swift:59–62. The original path samples are
                # independent of the stroke, whose two endpoints live in the bundle.
                label, phase = name.rsplit(".", 1)
                start = VECTORS[label + ".0"]["layers"][0]["stroke"]
                end = VECTORS[label + ".100"]["layers"][0]["stroke"]
                style = start
                pen_width = start["width"] + (end["width"] - start["width"]) * int(phase) / 100
            elif layer["operation"] == "stroke":
                style = layer["stroke"]
                pen_width = style["width"]
            else:
                raise ValueError(f"{name} requires the original colour artwork")
            pen_width = _pen_width(name, family, pen_width, scale * width, scale)
            pen = QPen(tint, pen_width, Qt.PenStyle.SolidLine, _CAP[style["cap"]], _JOIN[style["join"]])
            pen.setMiterLimit(style["miterLimit"])
            if style["dash"]:
                pen.setDashPattern([v / pen_width for v in style["dash"]])
                pen.setDashOffset(style["dashPhase"] / pen_width)
            p.strokePath(path, pen)
    finally:
        p.restore()


def _pixel_factor(p):
    t = p.deviceTransform()
    return math.hypot(t.m11(), t.m12())


@lru_cache(maxsize=1024)
def _native_template(key, rgba):
    side, factor = (int(k) for k in key.rsplit("/", 2)[1:])
    width = side * factor
    height = width * (2 if key.startswith("recorder.arrows") else 1)
    alpha = zlib.decompress(base64.b64decode(_BUNDLE["alpha"][key]))
    if len(alpha) != width * height:
        raise ValueError(f"Invalid native template {key}")
    mask = QImage(alpha, width, height, width, QImage.Format.Format_Alpha8)
    result = QImage(width, height, QImage.Format.Format_ARGB32_Premultiplied)
    result.fill(QColor.fromRgba(rgba))
    result.setAlphaChannel(mask)
    return result


@lru_cache(maxsize=100)
def original_image(name, size, scale):
    """Unmodified, transparent PNG rendered by the original SwiftUI view."""
    key = f"{name}/{size}/{scale}"
    image = QImage.fromData(base64.b64decode(_BUNDLE["png"][key]))
    if image.isNull():
        raise ValueError(f"Invalid native artwork {name}")
    return image


def color_artwork(p, name, rect, original_size):
    factor = 1 if _pixel_factor(p) * rect.width() <= original_size + 1e-6 else 2
    image = original_image(name, original_size, factor)
    p.save()
    try:
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
        p.drawImage(rect, image)
    finally:
        p.restore()


def provider_logo(painter, provider, rect, dark=None):
    """Draw the complete, unmodified AgentProviderLogo at its native 28 pt."""
    if provider not in ("codex", "claude", "gemini"):
        raise ValueError(provider)
    scheme = "dark" if (ink.dark if dark is None else dark) else "light"
    color_artwork(painter, f"provider.{provider}.{scheme}", QRectF(rect), 28)


def glyph(p, name, rect, color=None):
    name = symbol_kind(name)
    record = VECTORS[name]
    aspect = record["height"] / record["width"]
    side = min(rect.width(), rect.height() / aspect)
    if side <= 0:
        return
    tint = QColor(color or ink.body)
    dpr = _pixel_factor(p)
    factor = round(dpr)
    key = f"{name}/{round(side)}/{factor}"
    if (abs(dpr - factor) <= 1e-6 and abs(side - round(side)) <= 1e-6 and
            tint.alpha() == 255 and key in _BUNDLE["alpha"]):
        center = rect.center()
        target = QRectF(center.x() - side / 2, center.y() - side * aspect / 2, side, side * aspect)
        p.drawImage(target, _native_template(key, tint.rgba()))
        return
    vector_glyph(p, name, rect, tint)


@lru_cache(maxsize=768)
def icon(name, size=16, color="", *, menu_item=False):
    result = QIcon()
    for mode, tone in (
        (QIcon.Mode.Normal, color or ink.body),
        (QIcon.Mode.Disabled, ink.dim),
        (QIcon.Mode.Active, color or ink.title),
        (QIcon.Mode.Selected, ink.title if name in ("timeline.pointer","timeline.cut","timeline.hand","timeline.picture","timeline.wave") else ink.action),
    ):
        if menu_item and mode in (QIcon.Mode.Active, QIcon.Mode.Selected):
            tone = "#ffffff"
        for factor in (1, 2):
            side = round(size * factor)
            pm = QPixmap(side, side)
            pm.setDevicePixelRatio(factor)
            pm.fill(Qt.GlobalColor.transparent)
            with QPainter(pm) as painter:
                glyph(painter, name, QRectF(0, 0, size, size), tone)
            result.addPixmap(pm, mode, QIcon.State.Off)
            if mode == QIcon.Mode.Selected:
                result.addPixmap(pm, QIcon.Mode.Normal, QIcon.State.On)
    return result


def panel(name="sheet"):
    w = QWidget()
    w.setObjectName(name)
    w.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
    return w


def box(parent=None, vertical=False, margin=0, gap=0):
    layout = (QVBoxLayout if vertical else QHBoxLayout)(parent)
    layout.setContentsMargins(*((margin,) * 4 if isinstance(margin, int) else margin))
    layout.setSpacing(gap)
    return layout


def row(parent=None, margin=0, gap=0):
    return box(parent, False, margin, gap)


def col(parent=None, margin=0, gap=0):
    return box(parent, True, margin, gap)


def label(text, role=None):
    w = QLabel(tr(text))
    w.setTextFormat(Qt.TextFormat.PlainText)
    if role:
        w.setProperty("role", role)
    w.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Preferred)
    return w


def line(vertical=False):
    w = QFrame()
    w.setObjectName("hair")
    if vertical:
        w.setFixedWidth(1)
    else:
        w.setFixedHeight(1)
    return w


def tool(name, tip, callback=None, size=28, glyph_size=16, color="", check=False):
    w = QToolButton()
    w.setIcon(icon(name, glyph_size, color))
    w.setIconSize(QSize(glyph_size, glyph_size))
    w.setProperty("glyph", name)
    w.setProperty("tint", color)
    w.setProperty("tip", tip)
    w.setFixedSize(size, size)
    w.setToolTip(tr(tip))
    w.setAccessibleName(tr(tip))
    w.setFocusPolicy(Qt.FocusPolicy.NoFocus)
    w.setCheckable(check)
    w.setCursor(Qt.CursorShape.PointingHandCursor)
    if callback:
        w.clicked.connect(lambda checked=False: callback())
    return w


def button(text, callback=None, name="", role="", size=14):
    w = QPushButton(tr(text))
    w.setAccessibleName(tr(text))
    w.setProperty("string", text)
    if role:
        w.setObjectName(role)
    if name:
        w.setProperty("glyph", name)
        w.setIcon(
            icon(name, size, ink.inverse if role == "primary" else ink.signal if role == "danger" else "")
        )
        w.setIconSize(QSize(size, size))
    w.setFocusPolicy(Qt.FocusPolicy.NoFocus)
    w.setCursor(Qt.CursorShape.PointingHandCursor)
    if callback:
        w.clicked.connect(lambda checked=False: callback())
    return w


def symbol(w, name, color=""):
    w.setProperty("glyph", name)
    w.setProperty("tint", color)
    w.setIcon(icon(name, w.iconSize().width(), color))


def scroll(content):
    view = QScrollArea()
    view.setWidgetResizable(True)
    view.setWidget(content)
    view.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
    view.setFrameShape(QFrame.Shape.NoFrame)
    return view


def clear(layout):
    while layout.count():
        item = layout.takeAt(0)
        if item.widget():
            item.widget().hide()
            item.widget().deleteLater()
        elif item.layout():
            clear(item.layout())


def context_menu_style(trailing=16, *, custom_arrow=False):
    # AppKit context menus use the same rows in the media bin and timeline.
    bg,fg,dim,line=(("#141416","#dbdbdc",ink.dim,ink.divider) if ink.dark else
                    ("#f2f2f3","#252525","#b3b3b4","#d9d9da"))
    arrow="QMenu::right-arrow{width:0;height:0;image:none;}" if custom_arrow else ""
    return (
        f"QMenu{{font-size:13px;font-weight:500;padding:5px 0;border:none;border-radius:14px;background:{bg};color:{fg}}}"
        f"QMenu::item{{height:24px;padding:0 {trailing}px 0 16px}}{arrow}"
        f"QMenu::item:selected{{background:{menu_highlight(ink.dark)};color:white;margin:0 5px;border-radius:7px;"
        f"padding:0 {max(0,trailing-5)}px 0 11px}}"
        f"QMenu::item:disabled{{color:{dim}}}"
        f"QMenu::separator{{height:1px;margin:5px 16px;background:{line}}}")


def menu(parent, items, point=None):
    from ui_popups import DismissOnTrigger
    m = QMenu(parent)
    m.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
    m.setStyleSheet(context_menu_style())
    _menu_items(m,items)
    if point is None:
        DismissOnTrigger(m,parent)
    m.popup(point or parent.mapToGlobal(parent.rect().bottomLeft()))
    return m


class MenuLiteral(str):
    """User content should neither be localized nor parsed as a Qt mnemonic."""


def _menu_items(m,items):
    from ui_popups import prepare_menu
    prepare_menu(m)
    for item in items:
        if item is None:
            m.addSeparator()
            continue
        text, callback, *extra = item
        caption=(text if isinstance(text,MenuLiteral) else tr(text)).replace("&","&&")
        if isinstance(callback,list):
            child=m.addMenu(caption)
            _menu_items(child,callback)
            continue
        a = m.addAction(caption)
        if extra and extra[0]:
            a.setIcon(icon(extra[0], 15, menu_item=True))
            if isinstance(text, MenuLiteral):
                m.setProperty("menuHasUserItems",True)
        if len(extra) > 1:
            a.setCheckable(True)
            a.setChecked(bool(extra[1]))
        a.setEnabled(bool(callback))
        if callback:
            a.triggered.connect(lambda checked=False, f=callback: f())


class SeekSlider(QSlider):
    def __init__(self, lo, hi, value, default=None):
        super().__init__(Qt.Orientation.Horizontal)
        self.setRange(lo, hi)
        self.setValue(value)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setMinimumHeight(19)
        self.default = default

    def mousePressEvent(self, ev):
        if ev.button() == Qt.MouseButton.LeftButton:
            self.setSliderDown(True)
            self.mouseMoveEvent(ev)
        else:
            super().mousePressEvent(ev)

    def mouseMoveEvent(self, ev):
        if self.isSliderDown():
            t = max(0, min(1, (ev.position().x() - 7) / max(1, self.width() - 14)))
            self.setValue(round(self.minimum() + t * (self.maximum() - self.minimum())))
        else:
            super().mouseMoveEvent(ev)

    def mouseReleaseEvent(self, ev):
        self.setSliderDown(False)
        super().mouseReleaseEvent(ev)

    def mouseDoubleClickEvent(self, ev):
        if self.default is not None:
            self.setValue(self.default)
        else:
            super().mouseDoubleClickEvent(ev)

    def wheelEvent(self, ev):
        if self.hasFocus():
            super().wheelEvent(ev)
        else:
            ev.ignore()
