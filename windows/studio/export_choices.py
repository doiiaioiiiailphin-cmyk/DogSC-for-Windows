"""Export drafts shared by the toolbar popover, delivery sheet and prewarmer."""
from __future__ import annotations

from collections import deque
from math import ceil

from PySide6.QtCore import QRectF, Qt, Signal
from PySide6.QtGui import QPainter
from PySide6.QtWidgets import QButtonGroup, QFrame, QPushButton, QSizePolicy
from ui_motion import Motion
from ui_segment import thumb,track

from engine.canvas_size import output_size
from .theme import ink, label, row, tr

CODECS = {"h264": "H.264", "hevc": "HEVC"}
RESOLUTIONS = {0: "原始", 1920: "1080p", 2560: "1440p", 3840: "4K"}
QUALITIES = {"low": "体积优先", "high": "高质量", "max": "极致"}
QUALITY_DETAIL = {"low": "文件更小，适合快速分享", "medium": "兼顾画质和文件大小",
                  "high": "兼顾画质和文件大小", "max": "保留更多细节，文件更大"}
DEFAULTS = dict(side=0, fps=60, codec="h264", quality="high")


def text(value, size=13, color=None, *, bold=False, medium=False):
    widget = label(value)
    weight = 600 if bold else 500 if medium else 400
    widget.setStyleSheet(f"font-size:{size}px;font-weight:{weight};color:{color or ink.title};")
    return widget


def choices(project, settings, *, new=False):
    from .dialogs import CODECS as all_codecs, RESOLUTION, RATES, QUALITY
    local = {} if new else project.get("export_settings") or {}
    result = {}
    for key, allowed in zip(DEFAULTS, (RESOLUTION, RATES, all_codecs, QUALITY)):
        default = DEFAULTS[key]
        value = local.get(key, settings.value("export/"+key, default, type=type(default)))
        result[key] = value if value in allowed else default
    # Keep a non-native codec in the source document until explicitly
    # applying an edit. EditorExportPreferences offers only native choices.
    if result["codec"] not in CODECS:
        result["codec"] = DEFAULTS["codec"]
    return result


def preference_description(project, settings):
    values=choices(project,settings)
    rate=values["fps"] or project.get("fps",DEFAULTS["fps"])
    return " · ".join((tr(RESOLUTIONS.get(values["side"],"720p")),
                       f"{rate:g} FPS",CODECS[values["codec"]],
                       tr(QUALITIES.get(values["quality"],"标准"))))


def options(project, values, region=None, audio=False):
    w, h = output_size(project, values["side"], values["codec"])
    start, end = region or (0., project["duration"])
    return dict(width=w, height=h, fps=values["fps"] or project["fps"],
                codec="aac" if audio else values["codec"], quality=values["quality"], start=start, end=end)


def commit(host, project, values, settings, *, remember=False):
    """Only explicit application writes a project edit. Preview changes stay local."""
    doc = getattr(host, "doc", None)
    current = getattr(doc, "data", {})
    same = current.get("id") == project.get("id")
    changed = values != choices(project, settings)
    if doc is not None and same and (changed or (remember and not current.get("export_settings"))):
        with doc.edit("导出偏好"):
            doc.data["export_settings"] = dict(values)
    if remember:
        for key, value in values.items():
            settings.setValue("export/"+key, value)
    if changed or remember:
        project["export_settings"] = dict(values)
        background = getattr(host, "background_export", None)
        if background:
            background.refresh()


class Segments(QFrame):
    """AppSegmentedChoice. The data API also supports existing editor calls."""
    currentIndexChanged = Signal(int)

    def __init__(self, name, values, value, *, compact=False):
        super().__init__()
        self.setAccessibleName(tr(name))
        self.setObjectName("exportSegments")
        self.setFixedHeight(30 if compact else 32)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setStyleSheet(f"""
            #exportSegments {{background:transparent;border:0}}
            #exportSegments QPushButton {{padding:0;border:none;background:transparent;color:{ink.secondary};
                              font-size:{12 if compact else 13}px;border-radius:7px;font-weight:500}}
            #exportSegments QPushButton:checked {{color:{ink.title};font-weight:600}}
            #exportSegments QPushButton:focus {{border:1px solid {ink.action}}}
        """)
        self.values = list(values)
        self.group = QButtonGroup(self)
        self.group.setExclusive(True)
        layout = row(self, margin=2, gap=0)
        for i, (key, title) in enumerate(values.items()):
            b = QPushButton(tr(title))
            b.setCheckable(True)
            b.setAutoDefault(False)
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            b.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Expanding)
            b.setAccessibleName(tr(title))
            self.group.addButton(b, i)
            layout.addWidget(b, 1)
            if key == value:
                b.setChecked(True)
        self.motion=Motion(self,"panel" if compact else "snappy",lambda _:self.update(),
                           start=max(0,self.group.checkedId()))
        self.group.idToggled.connect(self._select)

    def _select(self, index, checked):
        if checked:
            self.motion.play(index,start=None if self.isVisible() else index)
            self.currentIndexChanged.emit(index)

    def paintEvent(self, event):
        with QPainter(self) as p:
            track(p,self.rect(),ink.dark)
            if self.group.checkedId()<0:
                return
            at=min(len(self.values)-1.,max(0.,self.motion.current))
            left=int(at)
            right=min(left+1,len(self.values)-1)
            a,b=self.group.button(left).geometry(),self.group.button(right).geometry()
            x=a.x()+(b.x()-a.x())*(at-left)
            w=a.width()+(b.width()-a.width())*(at-left)
            thumb(p,QRectF(x,a.y(),w,a.height()),ink.dark)

    def findData(self, key):
        return self.values.index(key) if key in self.values else -1

    def currentData(self):
        return self.values[self.group.checkedId()]

    def setCurrentIndex(self, index):
        if 0 <= index < len(self.values):
            self.group.button(index).setChecked(True)


def make_choices(project, values, baseline, *, compact=False):
    # Existing projects may have a legacy 720p, 24/25/50/90/120 fps or medium
    # preset. A draft can preserve these without listing them in new projects.
    side = dict(RESOLUTIONS)
    quality = dict(QUALITIES)
    rates = [30, 60]
    source = project["fps"]
    saved = values["fps"] or source
    for v in (values, baseline):
        if v["side"] == 1280:
            side = {0: "原始", 1280: "720p", **dict(list(RESOLUTIONS.items())[1:])}
        if v["quality"] == "medium":
            quality = {"low": QUALITIES["low"], "medium": "标准", **dict(list(QUALITIES.items())[1:])}
        rate = v["fps"] or source
        if rate not in rates:
            rates.append(rate)
    suffix = " fps" if compact else ""
    rate_names = {int(rate): f"{rate:g}{suffix}" for rate in rates}
    rate_names = {0 if key == int(source) and not values["fps"] else key: title
                  for key, title in rate_names.items()}
    initial_rate = int(saved) if values["fps"] else 0
    return {
        "side": Segments("分辨率", side, values["side"], compact=compact),
        "fps": Segments("帧率", rate_names, initial_rate, compact=compact or len(rates)>2),
        "codec": Segments("编码", CODECS, values["codec"], compact=compact),
        "quality": Segments("画质", quality, values["quality"], compact=compact or ink.language == "en"),
    }


def selected(boxes):
    return {key: widget.currentData() for key, widget in boxes.items()}


def format_size(size):
    for unit, divisor in (("GB", 1_000_000_000), ("MB", 1_000_000), ("KB", 1_000)):
        if size >= divisor:
            value = size / divisor
            return f"{value:.1f} {unit}" if value < 10 else f"{value:.0f} {unit}"
    return f"{int(size)} B"


def clock(seconds):
    tenths = max(1, int(seconds * 10 + .5)) if 0 < seconds < 60 else max(0, int(seconds) * 10)
    seconds, decimal = divmod(tenths, 10)
    minutes, seconds = divmod(seconds, 60)
    hours, minutes = divmod(minutes, 60)
    value = f"{hours}:{minutes:02}:{seconds:02}" if hours else f"{minutes}:{seconds:02}"
    return value + (f".{decimal}" if decimal else "")


def spoken_duration(seconds):
    value = max(0, int(seconds + .5))
    if value >= 3600:
        return tr("%d 小时 %d 分") % (value // 3600, value // 60 % 60)
    if value >= 60:
        return tr("%d 分 %d 秒") % (value // 60, value % 60)
    return tr("%d 秒") % value


class TimeEstimator:
    """Hide the estimate while throughput varies across transitions or seeks."""
    def __init__(self):
        self.samples = deque()
        self.progress = 0.
        self.last = 0.

    def sample(self, elapsed, value):
        if value > self.progress + .000001:
            self.progress, self.last = value, elapsed
        self.samples.append((elapsed, value))
        while self.samples[0][0] < elapsed-24:
            self.samples.popleft()
        begin, start = self.samples[0]
        if elapsed-self.last >= 5 or not .03 <= value < 1. or elapsed-begin < 10:
            return None
        mid, middle = next(s for s in self.samples if s[0] >= (begin+elapsed)/2)
        early = (middle-start)/max(mid-begin, .001)
        recent = (value-middle)/max(elapsed-mid, .001)
        if early <= 0 or not .65 <= recent/early <= 1.55:
            return None
        return 5*ceil((1.-value)*(elapsed-begin)/(value-start)/5)

