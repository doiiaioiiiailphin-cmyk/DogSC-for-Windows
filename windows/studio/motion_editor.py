"""DogSC's editable HTML layers. All authored JavaScript stays in motion.worker."""

from __future__ import annotations

from collections import OrderedDict
from contextlib import closing
from copy import deepcopy
from dataclasses import replace
from math import ceil, floor, hypot, isfinite
from pathlib import Path
from tempfile import TemporaryDirectory
import re

from PySide6.QtCore import QEvent, QObject, QPointF, QRectF, QSignalBlocker, Qt, QTimer
from PySide6.QtGui import QColor, QFontMetrics, QPainter, QPen
from PySide6.QtWidgets import (
    QAbstractSpinBox,
    QFileDialog,
    QAbstractButton,
    QApplication,
    QSizePolicy,
    QWidget,
)

from engine.slots import slot_for
from formats.motion_images import EXTENSIONS, MAX_BYTES, normalize, uri
from motion import MotionDocument, inspect_motion, read_local, revise_motion
from motion.placement import Placement, frame_time, video_spec
from ui_motion import Motion, continuous
from .committing_text import CommittingTextField
from .canvas_quick import FloatBar, FloatButton, FloatTextButton, editing
from .dialogs import Progress, alerts
from .jobs import Job
from .measured_text import LineLabel, _run, draw_line
from .measurements import data as measurements
from .mixed_readout import MixedReadout, parse_number
from .theme import button, col, font, glyph, ink, label, row, tool, tr
from .overlays import prop
from .overlay_controls import position, ColorInput
from .inspector import ParameterSlider, ValueBox

K = Qt.Key
MOD = Qt.KeyboardModifier
LEFT = Qt.MouseButton.LeftButton
EV = QEvent.Type
ALIGN = Qt.AlignmentFlag
TINT = re.compile(r"^#(?:[a-f0-9]{3}|[a-f0-9]{6}|[a-f0-9]{8})$", re.I)
DEFAULTS = {
    "hidden": False,
    "scale": 1.0,
    "rotation": 0.0,
    "opacity": 1.0,
    "radius": 0.0,
    "strokeWidth": 0.0,
    "dx": 0.0,
    "dy": 0.0,
    "text": "",
}


def _updated(edits, changes):
    """Drop defaults from sparse overrides. Reset must restore the authored CSS."""
    result = deepcopy(edits)
    for key, patch in changes.items():
        current = result.get(key, {}).copy()
        for field, value in patch.items():
            if value is None or (field in DEFAULTS and value == DEFAULTS[field]):
                current.pop(field, None)
            else:
                current[field] = value
        if current:
            result[key] = current
        else:
            result.pop(key, None)
    return result


def _key(item, project, position):
    spec = video_spec(project, item)
    return (
        item["id"],
        item["html_path"],
        spec["width"],
        spec["height"],
        frame_time(project, item, position),
        item.get("path"),
    )


def _layer_name(element):
    name = str(element["name"])
    if element["kind"] == "background" or element.get("automaticName"):
        return tr(name)
    return name


def place_motion(doc, effect, when, *, main=False, span=None, source=None, layer=None):
    """Mirror EditorStore.addAnimation and insertHTMLMotionOnMainTrack."""
    from .document import new_clip, uid
    from .recordings import interval
    from .sticker_creation import layer_for

    fields = {k:v for k,v in effect.items() if k not in ("id","type","start","duration")}
    seconds = effect.get("html_duration") or effect.get("duration") or 3.
    a, b = interval(seconds,span)
    fields.update(source_duration=seconds, **{"in":a})
    if source and str(source) in doc.data.get("assets", ()):
        # Keep the original bin identity. A later revision owns its own HTML.
        fields["html_path"] = str(source)
    when = min(max(0.,when),max(0.,doc.duration-(0. if main else .05)))
    with doc.edit("添加动效"):
        if main:
            from .timeline_drop import insertion_time
            if "screen" in doc.data.get("locks",()):
                raise ValueError(tr("此轨道已锁定。"))
            for key in ("x","y","w","h","layer","opacity"):
                fields.pop(key,None)
            movie = fields.pop("path")
            clip = new_clip(movie,max(b-a,.1 if span else .2), **fields)
            clip["source_duration"] = max(seconds, a + clip["duration"])
            w,h = fields.get("html_size") or (doc.data["width"],doc.data["height"])
            clip.update(inserted_id=uid(),uses_frame_style=False,has_audio=False,
                        source_width=w,source_height=h,inserted_name=fields.get("html_name",""))
            clip["style"].update(padding=0., frame="none", shadow=0., border=0., radius=0.)
            doc.insert([clip],insertion_time(doc,when))
            placed = doc.selected()[0]
        else:
            duration = min(max(.05,b-a),doc.duration-when)
            fields["layer"] = layer_for(doc,when,duration) if layer is None else layer
            placed = doc.add_effect("motion",when,duration,**fields)
        html = fields.get("html_path")
        if html:
            from .asset_bin import add_asset
            add_asset(doc.data,html,"animation",fields.get("html_name"))
    return placed


class MotionEditor(QObject):
    """Coordinates selection, inspector and immutable movie/HTML revisions."""

    def __init__(self, editor):
        super().__init__(editor)
        self.editor, self.doc = editor, editor.doc
        self.canvas = editor.monitor.canvas
        self.inspector = editor.inspector
        self.inspector.motion_editor = self
        self.closed = self.busy = False
        self.request = self.job = None
        self.cache = OrderedDict()
        self.elements = []
        self.selected = set()
        self._header_revision = None
        self._header_layer = None
        self.selection_anchor = None
        self.hover = self.press = self.marquee = self.pending_click = None
        self.offset = QPointF()
        self.snap = (False, False)
        self.timer = QTimer(self, interval=65, singleShot=True)
        self.timer.timeout.connect(self._measure)
        self.preview_timer = QTimer(self, interval=75, singleShot=True)
        self.preview_timer.timeout.connect(self._render_preview)
        self.preview_job = self.pending_preview = None
        self.preview_visible = False
        self.overlay = _Outlines(self)
        self.toolbar = self.inline = None
        self.adjusting_parameter = False
        self._controls_active = False
        self.canvas.installEventFilter(self)
        editor.monitor.position.connect(self.sync)
        self.sync()

    def close(self):
        if self.closed:
            return
        self.closed = True
        self.end_preview()
        self.timer.stop()
        if self.job:
            self.job.cancel()
        self.canvas.removeEventFilter(self)
        self._clear_floating()
        self.overlay.hide()
        self.cache.clear()

    def item(self):
        if self.closed or self.editor.is_closed or len(self.doc.selection) != 1:
            return None
        item = self.doc.lookup(self.doc.selection[0])
        if (item and item.get("html_path")
                and item.get("motion_kind") != "rive"
                and Path(item["html_path"]).suffix.lower() != ".riv"):
            if item.get("type") == "motion" or (
                not item.get("type") and any(c is item for c in self.doc.data.get("clips", ()))
            ):
                return item
        return None

    def edits(self):
        return (self.item() or {}).get("elementEdits") or {}

    def element(self, key=None):
        if key is None:
            if len(self.selected) != 1:
                return None
            key = next(iter(self.selected))
        return next((e for e in self.elements if e["key"] == key), None)

    def active(self, item):
        return (
            item is not None
            and not item.get("title_scene_id")
            and self.canvas.crop is None
            and not self.canvas.skimming
            and not self.canvas.playing
            and not self.doc.locked(item)
            and not item.get("hidden")
            and ("motion" if item.get("type") == "motion" else "screen") not in self.doc.data.get("hidden", ())
            and item["start"] <= self.doc.position < item["start"] + item["duration"]
        )

    def placement(self):
        item = self.item()
        if not self.active(item) or not self.elements or self.canvas.width() < 5:
            return None
        frame = self.canvas.rect_for_frame()
        if item.get("type") != "motion":
            return Placement.main_track(frame, self.canvas.geometry_for_time(), self.elements[0])
        return Placement(frame, item, self.elements[0], self.doc.position)

    def sync(self, *_):
        if self.closed:
            return
        item = self.item()
        request = (
            _key(item, self.doc.data, self.doc.position) if self.active(item) else None
        )
        if request != self.request:
            self.end_preview()
            prior = self.request
            self.request = request
            self.timer.stop()
            if self.job:
                self.job.cancel()
                self.job = None
            self._clear_floating()
            self._cancel_drag()
            self.hover = self.pending_click = None
            self.elements = []
            if not request or not prior or prior[0] != request[0]:
                self.selected.clear()
                self.selection_anchor = None
            if request:
                if request in self.cache:
                    self.elements = self.cache[request]
                    self.cache.move_to_end(request)
                    self._filter_selection()
                    self._floating()
                else:
                    self.timer.start()
        # MotionElementInspector observes the layer selection directly;
        # EditorInspectorView's parent breadcrumb reads the shared editor
        # when the selected project object updates. Keep their clocks apart.
        revision = (item["id"], self.doc.revision) if item else None
        if self._header_revision != revision or not self.selected:
            self._header_revision = revision
            self._header_layer = None
            if item and self.selected:
                element = next((el for el in self.elements if el["key"] in self.selected), None)
                self._header_layer = _layer_name(element) if element else tr("元素")
                self._header(self.inspector)
        self._reposition()

    def _measure(self):
        request, item = self.request, self.item()
        if self.closed or not request or not self.active(item):
            return
        source = deepcopy(item)
        spec = video_spec(self.doc.data, source)
        resources = self.editor.resources

        def load(progress, cancel):
            return inspect_motion(spec, resources, source, request[4], cancel=cancel)

        def done(rows=None, error=None):
            if self.closed or self.job is not job or request != self.request:
                return
            self.job = None
            if error:
                if not isinstance(error, InterruptedError):
                    self.editor.notify(str(error))
                return
            self._remember(request, rows)
            self.elements = rows
            self._filter_selection()
            pos, self.pending_click = self.pending_click, None
            if pos is not None and (placement := self.placement()):
                key = placement.pick(rows, pos, self.edits())
                if key:
                    self.selected = {key}
            self._refresh()

        job = self.job = Job(load, done, lambda e: done(error=e))

    def _remember(self, request, rows):
        self.cache[request] = rows
        while len(self.cache) > 24:
            self.cache.popitem(last=False)

    def _filter_selection(self):
        self.selected.intersection_update(
            {e["key"] for e in self.elements}
            | {k for k, e in self.edits().items() if e.get("hidden")}
        )

    def _refresh(self):
        if self.closed or self.editor.is_closed:
            return
        self._clear_floating()
        self._floating()
        if self.inspector.page in ("effect", "clip") and self.item():
            self.inspector.refresh(True)
        self._reposition()

    def select(self, keys):
        self.end_preview()
        self.selected = set(keys)
        self._filter_selection()
        self._refresh()
        refresh = getattr(self.editor, "update_timeline_buttons", None)
        if refresh:
            refresh()

    def hide_selected(self):
        if not self.selected or self.busy or not self.active(self.item()):
            return
        self.revise("隐藏动效元素", changes={k: {"hidden": True} for k in self.selected})

    def preview(self, changes=None, values=None):
        """Coalesce HTML edits. Only one paused frame is in flight per view."""
        item = self.item()
        if self.busy or not self.active(item):
            return
        adjusting = any({"scale", "rotation", "opacity", "strokeWidth", "radius"}.intersection(fields)
                        for fields in (changes or {}).values())
        if adjusting != self.adjusting_parameter:
            self._adjust(adjusting)
        self.pending_preview = (item, self.request, changes, values)
        if self.preview_job is None and not self.preview_timer.isActive():
            self.preview_timer.start()

    def end_preview(self):
        self.preview_timer.stop()
        self.pending_preview = None
        if self.adjusting_parameter:
            self._adjust(False)
        if self.preview_job is not None:
            self.preview_job.cancel()
            self.preview_job = None
        if self.preview_visible and not self.closed:
            self.editor.monitor.request()
        self.preview_visible = False

    def _render_preview(self):
        if not self.pending_preview or self.closed:
            return
        item, request, changes, values = self.pending_preview
        self.pending_preview = None
        if self.item() is not item or not self.active(item) or self.request != request:
            return
        monitor = self.editor.monitor
        revision = monitor.render_rev, monitor.epoch
        data = deepcopy(self.doc.data)
        data["_paused_selection"] = monitor._paused_selection()
        track = "effects" if item.get("type") == "motion" else "clips"
        instance = next(e for e in data[track] if e["id"] == item["id"])
        edits = _updated(self.edits(), changes or {})
        params = (instance.get("properties") or {}) | (values or {})
        t = self.doc.position
        spec = video_spec(data, instance)
        sample_time = frame_time(data, instance, t)
        resources, cache = self.editor.resources, self.editor.cache_dir
        w, h = self.canvas.frame.width(), self.canvas.frame.height()
        if min(w, h) < 1:
            return

        def render(progress, cancel):
            from engine import Renderer
            from motion import preview_motion
            from .jobs import image_bgr
            from .timeline_frames import display_sdr

            doc = replace(MotionDocument.parse(read_local(Path(instance["html_path"]))), edits=edits)
            frame, = preview_motion(spec, resources, cache, doc, [sample_time],
                                    values=params, edits=edits, cancel=cancel)
            with TemporaryDirectory(prefix="motion-draft-", dir=cache) as directory:
                path = Path(directory) / "layer.png"
                path.write_bytes(frame)
                instance["path"] = str(path)
                if cancel():
                    return None
                with closing(Renderer(data)) as renderer:
                    renderer.media.display_transfer = display_sdr
                    return image_bgr(renderer.render(t, w, h)).copy()

        def done(frame):
            if self.closed or self.preview_job is not job:
                return
            self.preview_job = None
            if (frame is not None and self.item() is item and self.active(item)
                    and self.request == request and (monitor.render_rev, monitor.epoch) == revision):
                self.canvas.frame = frame
                self.canvas.update()
                self.preview_visible = True
            if self.pending_preview:
                self._render_preview()

        job = self.preview_job = Job(render, done, lambda _: done(None))

    def revise(self, name, *, changes=None, replacement=None, values=None):
        """Commit the completed pair as one history step. Cancellation changes nothing."""
        self.end_preview()
        item = self.item()
        if self.busy or not item or self.doc.locked(item) or self.doc._gesture:
            return False
        original = deepcopy(item)
        edits = (
            replacement
            if replacement is not None
            else _updated(self.edits(), changes or {})
        )
        values = {
            k: v
            for k, v in (values or {}).items()
            if (item.get("properties") or {}).get(k) != v
        }
        if not values and edits == self.edits():
            return False
        if item.get("title_scene_id") and values and edits == self.edits():
            # Commit the authored change now. Only the generated movie is
            # asynchronous, and can be superseded by the next text edit.
            from .title_design import label_for
            with self.doc.edit(name):
                item["properties"] = (item.get("properties") or {}) | values
                item["_title_pending"] = "edit"
                item["html_name"] = label_for(item)
                if "type" not in item:
                    item["inserted_name"] = item["html_name"]
            return True
        resources, cache = self.editor.resources, self.editor.cache_dir
        spec = video_spec(self.doc.data, item)
        t = frame_time(self.doc.data, item, self.doc.position)

        def render(progress, cancel):
            return revise_motion(
                spec,
                resources,
                cache,
                original,
                edits=edits,
                values=values,
                measure_time=t,
                progress=progress,
                cancel=cancel,
            )

        self.busy = True
        try:
            output = Progress.run(self.editor, tr("预渲染"), render)
            if output is None or self.closed or self.editor.is_closed:
                return False
            current = self.doc.lookup(original["id"])
            if current != original or self.doc.locked(current):
                return False
            updated, rows = output
            if updated.get("title_scene_id"):
                from .title_design import label_for
                updated["html_name"]=label_for(updated)
                if "type" not in updated:
                    updated["inserted_name"]=updated["html_name"]
            request = _key(updated, self.doc.data, self.doc.position)
            if rows and request[4] == t:
                self._remember(request, rows)
            with self.doc.edit(name):
                current.update(updated)
            self.sync()
            return True
        except Exception as exc:
            alerts(self.editor, "编辑动效", exc)
            return False
        finally:
            self.busy = False
            self._refresh()

    def change(self, key, field, value, name="调整动效元素"):
        return self.revise(name, changes={key: {field: value}})

    def set_property(self, field, value):
        # A page parameter may drive several text nodes. An explicit parameter
        # change takes precedence over a previous per-node text override.
        changes = {
            r["key"]: {"text": None} for r in self.elements if r.get("param") == field
        }
        return self.revise("调整动效参数", values={field: value}, changes=changes)

    def restore(self, all_layers=False):
        updated = (
            {}
            if all_layers
            else {k: v for k, v in self.edits().items() if k not in self.selected}
        )
        return self.revise("还原动效元素", replacement=updated)

    def restore_layout(self):
        item = self.item()
        if not item or self.doc.locked(item):
            return
        try:
            duration = item.get("html_duration")
            slot = item.get("html_camera_slot")
            if not duration or "html_camera_slot" not in item:
                path = Path(item["html_path"])
                doc = Progress.run(
                    self.editor,
                    tr("动效"),
                    lambda p, c: MotionDocument.parse(read_local(path)),
                )
                if not doc:
                    return
                duration, slot = doc.duration, doc.camera_slot
            if not duration or self.item() is not item:
                return
            available = self.doc.duration - item["start"]
            with self.doc.edit("恢复模板布局与时长"):
                item.update(x=0.5, y=0.5, w=1.0, h=1.0)
                if slot:
                    item["cameraSlot"] = deepcopy(slot)
                else:
                    item.pop("cameraSlot", None)
                if available > 0 and item.get("speed", 1) > 0:
                    item["in"] = 0.0
                    item["duration"] = min(duration / item.get("speed", 1.0), available)
            self._refresh()
        except Exception as exc:
            alerts(self.editor, "编辑动效", exc)

    def _header(self, inspector):
        item = self.item()
        if (not self._header_layer or not self.selected or not item or inspector.item is not item
                or inspector.page not in ("effect","clip")):
            return
        from .lens_inspector import breadcrumb
        if item.get("type") == "motion":
            title = "动效"
        else:
            index = next((i + 1 for i, c in enumerate(self.doc.data["clips"]) if c is item), None)
            if index is None:
                return
            title = tr("第 %lld 段").replace("%lld", str(index))

        def parent():
            if self.item() is item:
                self.select(set())

        breadcrumb(inspector, title, parent)
        inspector.title.setText(self._header_layer)

    def controls(self, inspector):
        self.sync()
        self._header(inspector)
        _Inspector(self, inspector).build()

    def clip_controls(self, inspector):
        self.sync()
        if self.item() is inspector.item:
            self._header(inspector)
            pane=_Inspector(self,inspector)
            if inspector.item.get("title_scene_id"):
                pane.title_scene()
            else:
                pane.elements()
            inspector.end_section()

    def _clear_floating(self):
        if self.inline:
            field, self.inline = self.inline, None
            field.draft = None
            field.window().close()
        if self.toolbar is not None:
            self.toolbar.retire(False)
            self.toolbar = None

    def _floating(self):
        element = self.element()
        if not element or not self.active(self.item()):
            return
        if self.edits().get(element["key"], {}).get("hidden"):
            return
        self.toolbar = _Toolbar(self, element)
        # Motion layers change within the same project selection. The native
        # opacity transition is keyed to that selection, not each layer edit.
        self.toolbar.present(False)

    def _adjust(self, active):
        self.adjusting_parameter = active
        self._reposition()

    def _reposition(self):
        if self.closed:
            return
        self._controls_active = editing(self.canvas)
        visible = bool(self.elements and self.active(self.item()) and not self.adjusting_parameter)
        self.overlay.setGeometry(self.canvas.rect())
        self.overlay.setVisible(visible)
        if not visible:
            if self.toolbar:
                self.toolbar.hide()
            return
        self.overlay.refresh()
        element, placement = self.element(), self.placement()
        if element is None or not placement:
            if self.toolbar:
                self.toolbar.hide()
            return
        box = placement.rect(element).translated(self.offset)
        panel = self.toolbar
        if panel is None:
            return
        # The element's name occupies the strip immediately above its box.
        bounds = box.adjusted(-6, -4, 6, 4).translated(0, -12).united(box)
        panel.place(bounds, self.canvas.rect_for_frame())
        panel.setVisible(not box.isEmpty() and self.press is None
                         and not self.adjusting_parameter and editing(self.canvas))

    def start_text(self):
        elem = self.element()
        if not self.toolbar or self.inline or not elem or elem.get("text") is None:
            return
        from .popover import EditorPopover

        key = elem["key"]
        old = self.edits().get(key, {}).get("text", elem["text"])
        item = self.item()
        anchor = self.toolbar.edit
        body = QWidget()
        body.setFixedSize(260, 48)
        edit = self.inline = _Text("文字", old, lambda text: None)
        edit.setFixedWidth(240)
        row(body, 10, 0).addWidget(edit)
        popup = EditorPopover(anchor, body, edge="bottom")

        def dismiss():
            if self.inline is not edit:
                return
            self.inline = None
            anchor.select(False)
            new = edit.text()
            if not edit.discarded and new != old:
                # Let Qt finish closing the text field before starting the
                # synchronous motion rendering dialog. Don't edit another clip.
                def commit():
                    if self.item() is item and self.selected == {key}:
                        self.change(key, "text", new, "修改动效文字")
                QTimer.singleShot(0, self, commit)

        anchor.select(True)
        popup.dismissed.connect(dismiss)
        edit.returnPressed.connect(popup.close)
        edit.editingFinished.connect(popup.close)
        popup.popup()
        edit.setFocus()
        edit.selectAll()

    def _cancel_drag(self):
        if self.press:
            self.end_preview()
        self.offset = QPointF()
        self.snap = (False, False)
        self.press = self.marquee = None

    def _move_updates(self, css):
        def rounded(value):
            # Swift Double.rounded() uses ties away from zero.
            return floor(value + .5) if value >= 0 else ceil(value - .5)

        changes = {}
        for key in self.selected - {"background"}:
            old = self.edits().get(key, {})
            changes[key] = dict(
                dx=rounded(old.get("dx", 0.0) + css.x()),
                dy=rounded(old.get("dy", 0.0) + css.y()),
            )
        return changes

    def _move(self, css):
        return self.revise("移动动效元素", changes=self._move_updates(css))

    def _key_event(self, event):
        key = event.key()
        if self.press and key != K.Key_Escape:
            return True
        if key == K.Key_Escape:
            if self.press:
                self._cancel_drag()
                self._reposition()
            elif self.selected and not event.modifiers():
                self.select(set())
            else:
                return False
            return True
        if not self.selected or event.modifiers() & ~(MOD.ShiftModifier):
            return False
        if key in (K.Key_Backspace, K.Key_Delete):
            if not event.isAutoRepeat():
                self.hide_selected()
            return True
        if key in (K.Key_Return, K.Key_Enter):
            self.start_text()
            return True
        directions = {
            K.Key_Left: (-1, 0),
            K.Key_Right: (1, 0),
            K.Key_Up: (0, -1),
            K.Key_Down: (0, 1),
        }
        if key in directions:
            self._move(
                QPointF(*directions[key])
                * (10 if event.modifiers() & MOD.ShiftModifier else 1)
            )
            return True
        return False

    def eventFilter(self, obj, event):
        if self.closed or self.busy or obj is not self.canvas:
            return False
        kind = event.type()
        if kind in (EV.Resize, EV.Show):
            self._reposition()
            return False
        if kind == EV.Paint:
            if self.request and not self.active(self.item()):
                self.sync()
            elif not self.request and self.doc.selection and self.active(self.item()):
                self.sync()
            elif self.toolbar and self._controls_active != editing(self.canvas):
                self._reposition()
            return False
        if kind == EV.Leave:
            self.hover = None
            self.overlay.refresh()
            return False
        if kind not in (
            EV.MouseButtonPress,
            EV.MouseMove,
            EV.MouseButtonRelease,
            EV.MouseButtonDblClick,
            EV.KeyPress,
        ):
            return False
        item = self.item()
        if not self.active(item) or self.adjusting_parameter:
            return False
        if kind == EV.KeyPress:
            return self._key_event(event)
        pos = event.position()
        place = self.placement()
        if not place:
            if kind == EV.MouseButtonPress and event.button() == LEFT:
                self.pending_click = QPointF(pos)
            if kind == EV.MouseMove and event.buttons() & LEFT:
                self.pending_click = None
            return False
        if kind == EV.MouseMove and not self.press:
            key = place.pick(self.elements, pos, self.edits())
            if key != self.hover:
                self.hover = key
                self.overlay.refresh()
            return False
        if kind in (EV.MouseButtonPress, EV.MouseButtonDblClick):
            if event.button() != LEFT or not place.clip.contains(pos):
                return False
            overlay = item.get("type") == "motion"
            shape = self.canvas.controls.shape(item) if overlay else None
            if shape and shape.hit(pos).startswith("corner"):
                return False
            key = place.pick(self.elements, pos, self.edits())
            slot = slot_for(item)
            if (not overlay or (not key and slot and slot.get("source") != "mainTrack")) and self.canvas.within_camera(pos):
                return False
            # Empty overlay space belongs to the clip, even when the motion
            # fills the frame. Only main-track pages can start a marquee.
            if not key and overlay:
                if self.selected:
                    self.select(set())
                return False
            self.canvas.setFocus()
            extend = bool(event.modifiers() & (MOD.ShiftModifier | MOD.ControlModifier))
            previous = self.selected.copy()
            if key:
                if kind == EV.MouseButtonDblClick and self.element(key).get("text") is not None:
                    self._cancel_drag()
                    self.select({key})
                    self.start_text()
                    return True
                if key not in previous:
                    self.select(previous | {key} if extend else {key})
            self.press = (QPointF(pos), key, previous)
            return True
        if not self.press:
            return False
        origin, key, base = self.press
        delta = pos - origin
        moved = hypot(delta.x(), delta.y()) >= 2
        if moved and kind in (EV.MouseMove, EV.MouseButtonRelease):
            if key is None:
                self.marquee = QRectF(origin, pos).normalized().intersected(place.clip)
            elif key in self.selected:
                bounds = QRectF()
                for e in self.elements:
                    if e["key"] in self.selected and e["kind"] != "background":
                        bounds = bounds.united(place.rect(e))
                shift = place.box.center() - bounds.center() - delta
                self.snap = (abs(shift.x()) < 5, abs(shift.y()) < 5)
                self.offset = delta + QPointF(
                    shift.x() if self.snap[0] else 0, shift.y() if self.snap[1] else 0
                )
                if kind == EV.MouseMove:
                    updates = self._move_updates(place.css_delta(self.offset, origin))
                    if updates:
                        self.preview(updates)
        elif self.marquee is not None or not self.offset.isNull():
            # Returning to the press point cancels the tentative displacement.
            self.marquee = None
            self.offset = QPointF()
            self.snap = (False, False)
            self.end_preview()
        if kind == EV.MouseButtonRelease:
            area, offset = self.marquee, self.offset
            self._cancel_drag()
            extend = bool(event.modifiers() & (MOD.ShiftModifier | MOD.ControlModifier))
            if area is not None:
                edits = self.edits()
                self.select(
                    (base if extend else set())
                    | {
                        e["key"]
                        for e in self.elements
                        if e["kind"] != "background"
                        and e.get("visible", True)
                        and not edits.get(e["key"], {}).get("hidden")
                        and area.intersects(place.rect(e))
                    }
                )
            elif not offset.isNull():
                self._move(place.css_delta(offset, origin))
            elif not key and not extend:
                self.select(set())
            elif not moved and extend and key in base and len(self.selected) > 1:
                self.select(self.selected - {key})
        self._reposition()
        return True


class _Outlines(QWidget):
    def __init__(self, owner):
        super().__init__(owner.canvas)
        self.owner = owner
        self.contacts = {}
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground)
        self.hide()

    def refresh(self):
        # The original layer animates hover and selection independently with
        # SpringMotion.contact. Retain only the currently drawn transitions.
        owner = self.owner
        active = {(key, True) for key in owner.selected}
        if owner.hover and owner.hover not in owner.selected:
            active.add((owner.hover, False))
        for state in active.union(self.contacts):
            motion = self.contacts.get(state)
            if motion is None:
                motion = self.contacts[state] = Motion(self, "contact", lambda _: self.update())
                motion.finished.connect(self._settled)
            if motion.end != float(state in active):
                motion.play(float(state in active))
        self.update()

    def _settled(self):
        for key, motion in list(self.contacts.items()):
            if motion.end == 0 and motion.current == 0:
                self.contacts.pop(key)
                motion.deleteLater()

    def hideEvent(self, event):
        for motion in self.contacts.values():
            motion.stop()
            motion.deleteLater()
        self.contacts.clear()
        super().hideEvent(event)

    def paintEvent(self, event):
        owner = self.owner
        place = owner.placement()
        if not place:
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        accent = QColor(ink.action)
        edits = owner.edits()
        for e in owner.elements:
            key = e["key"]
            selected, hovered = self.contacts.get((key, True)), self.contacts.get((key, False))
            if (
                e["kind"] == "background"
                or not (selected or hovered)
                or edits.get(key, {}).get("hidden")
            ):
                continue
            box = place.rect(e)
            if box.isEmpty():
                continue
            if key in owner.selected:
                box.translate(owner.offset)
            box.adjust(-6, -4, 6, 4)
            if hovered:
                painter.setOpacity(hovered.current)
                pen = QPen(QColor(255,255,255,235), 1)
                pen.setDashPattern([5.0, 3.0])
                pen.setCapStyle(Qt.PenCapStyle.FlatCap)
                painter.setPen(pen)
                painter.drawPath(continuous(box, 6, 1))
            if not selected:
                continue
            painter.setOpacity(selected.current)
            outline = continuous(box, 6)
            outline.addPath(continuous(box, 6, 3))
            painter.fillPath(outline, accent)
            if key in owner.selected and len(owner.selected) == 1:
                text = _layer_name(e)
                width = min(self.width(), ceil(_run(text, 11, 600)[-1]) + 12)
                tag = QRectF(
                    max(0.0, min(box.left() - 1, self.width() - width)),
                    max(0.0, box.top() - 22),
                    width,
                    18,
                )
                painter.fillPath(continuous(tag, 4), accent)
                painter.setPen(Qt.GlobalColor.white)
                draw_line(painter, tag.adjusted(6, 0, -6, 0), text, 11, 600, ALIGN.AlignCenter)
        painter.setOpacity(1)
        painter.setPen(QPen(accent, 1))
        if owner.marquee is not None:
            accent.setAlphaF(.8)
            painter.setPen(QPen(accent, 1))
            accent.setAlphaF(0.08)
            painter.setBrush(accent)
            painter.drawRect(owner.marquee.adjusted(.5, .5, -.5, -.5))
        if owner.snap[0]:
            painter.drawLine(
                QPointF(place.box.center().x(), place.box.top()),
                QPointF(place.box.center().x(), place.box.bottom()),
            )
        if owner.snap[1]:
            painter.drawLine(
                QPointF(place.box.left(), place.box.center().y()),
                QPointF(place.box.right(), place.box.center().y()),
            )
        painter.end()


class _Text(CommittingTextField):
    discarded = False

    def cancel(self):
        self.discarded = True
        self.draft = None
        self.window().close()


def _typography(owner, element, layout, compact):
    from .captions import FamilyMenu

    key = element["key"]
    override = owner.edits().get(key, {})
    bold = (override.get("fontWeight") or element.get("fontWeight") or 400) >= 600
    group = row(gap=1)
    def change_weight():
        owner.change(key, "fontWeight", 400 if bold else 700, "切换动效粗体")

    family = override.get("fontFamily")
    name = tr("字体") if compact else family or tr("原始字体")
    if compact:
        toggle = FloatButton("", "bold", "加粗", change_weight)
        toggle.select(bold, animate=False)
        face = FloatTextButton("字体")
    else:
        toggle = tool("bold", "加粗", change_weight, 28, 14, check=True)
        toggle.setChecked(bold)
        toggle.setFixedWidth(30)
        toggle.setStyleSheet(f"QToolButton:checked {{background:{ink.hover};}}")
        face = button("")
        face.setAccessibleName(name)
        face.setToolTip(name)
        face.setStyleSheet("padding:0 5px;font-size:12px;font-weight:500;")
        width = min(117, max(64, 16 + QFontMetrics(font(12)).horizontalAdvance(name)))
        face.setText(QFontMetrics(font(12)).elidedText(name, Qt.TextElideMode.ElideRight, width - 11))
        face.setFixedSize(width, 28)
    toggle.setObjectName("motionBold")
    group.addWidget(toggle)
    face.setObjectName("motionFont")
    group.addWidget(face)
    layout.addLayout(group)

    def picker():
        def chosen(value):
            if value != (family or "") and owner.item():
                owner.change(key, "fontFamily", value or None, "修改动效字体")
        picker = FamilyMenu(face, family or "", chosen, default="原始字体", edge="bottom")
        if compact:
            face.select(True)
            picker.popup.dismissed.connect(lambda: face.select(False))
    face.clicked.connect(picker)


class _SwatchSurface(QObject):
    """MotionElementSwatch, with the same 14pt chip in both layouts."""

    def __init__(self, control, compact):
        super().__init__(control)
        self.compact = compact
        self.control = control
        self.color = None
        self.lit = Motion(self, "micro", lambda _: self.control.update())
        control.installEventFilter(self)

    def highlight(self):
        if self.compact:
            self.lit.play(.08 if self.control.popup else .045 if self.control.underMouse() else 0.)

    def eventFilter(self, control, event):
        if event.type() in (EV.Enter, EV.Leave, EV.EnabledChange):
            self.highlight()
        if event.type() != EV.Paint:
            return False
        colors = measurements()["colors"]["dark" if ink.dark else "light"]
        with QPainter(control) as p:
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            if not control.isEnabled():
                p.setOpacity(.44)
            rect = QRectF(control.rect())
            if self.compact:
                if self.lit.current > 0:
                    p.fillPath(continuous(rect, 7), QColor.fromRgbF(*colors["title"][:3], self.lit.current))
                chip = QRectF(7, 7, 14, 14)
            else:
                p.fillPath(continuous(rect, 8), QColor.fromRgbF(*colors["controlWell"]))
                p.setPen(QColor(ink.title if self.color else ink.secondary))
                draw_line(p, rect.adjusted(29, 0, -9, 0), control.text(), 12, 500)
                chip = QRectF(9, 8, 14, 14)
            if self.color:
                shape = continuous(chip, 4)
                p.fillPath(shape, QColor(self.color))
                shape.addPath(continuous(chip, 4, 2))
                p.fillPath(shape, QColor.fromRgbF(*colors["hairline"]))
            else:
                glyph(p, "plus", chip, ink.secondary)
            if self.compact and control.isDown():
                from .button_surfaces import draw_plate
                draw_plate(p, control, "toolbar", pressed=True, radius=7)
        return True


def _swatch(owner, title, value, commit, compact=False, preview=None):
    from .color_palette import color_popover

    valid = isinstance(value, str) and TINT.fullmatch(value)
    control = button("")
    control.setAccessibleName(tr("选择%@").replace("%@", tr(title)))
    control.setToolTip(tr(title))
    control.setFixedHeight(28 if compact else 30)
    if compact:
        control.setFixedWidth(28)
    else:
        control.setMinimumWidth(65)
    control.popup = None
    control.setStyleSheet("border:none;padding:0;background:transparent;")
    surface = _SwatchSurface(control, compact)

    def update(color):
        surface.color = color
        control.setAccessibleDescription(color or tr("无填充"))
        if not compact:
            control.setText(control.accessibleDescription())
        control.update()
    initial = QColor(value[:7]).name().upper() if valid else None
    update(initial)

    def choose():
        if control.popup is not None:
            control.popup.close()
            return
        draft = None
        item = owner.item()

        def sample(color):
            nonlocal draft
            draft = color
            update(color)
            if preview is not None:
                preview(color)

        def finish():
            control.popup = None
            surface.highlight()
            if (draft and draft != initial and control.isVisible()
                    and item is not None and owner.item() is item):
                commit(draft + (value[7:] if valid and len(value)==9 else ""))
            else:
                update(initial)
                owner.end_preview()

        control.popup = color_popover(control,title,initial or "#FFFFFF",sample,
                                      edge="bottom" if compact else "trailing")
        surface.highlight()
        control.popup.dismissed.connect(finish)

    control.clicked.connect(choose)
    return control


class _Toolbar(FloatBar):
    def __init__(self, owner, element):
        super().__init__(owner.canvas)
        self.setObjectName("motionFloatBar")
        layout = self.content
        key = element["key"]
        if element.get("text") is not None:
            self.edit = FloatButton("", "pencil", "编辑文字", owner.start_text)
            layout.addWidget(self.edit)
            _typography(owner, element, layout, True)
        if element["kind"] != "image":
            field, title = (
                ("color", "文字颜色")
                if element.get("text") is not None
                else ("fill", "填充颜色")
            )
            tint = owner.edits().get(key, {}).get(field) or element.get(field)
            self.swatch = _swatch(owner, title, tint, lambda v: owner.change(key, field, v), True,
                                   lambda v: owner.preview({key:{field:v}}))
            layout.addWidget(self.swatch)
        def hide():
            if owner.change(key, "hidden", True, "隐藏动效元素"):
                owner.select(set())

        layout.addWidget(FloatButton("", "eye", "隐藏", hide))


def _replace_image(owner, key, path=None):
    if path is None:
        path, _ = QFileDialog.getOpenFileName(
            owner.editor, tr("替换图片"), "", " ".join("*"+ext for ext in EXTENSIONS)
        )
    if not path:
        return False
    try:
        if str(path).startswith(("\\\\","//")):
            raise ValueError(tr("请选择本地图片"))
        local = Path(path).resolve(strict=True)
        if (str(local).startswith(("\\\\", "//")) or not local.is_file()
                or local.suffix.lower() not in EXTENSIONS):
            raise ValueError(tr("请选择本地图片"))
        with local.open("rb") as stream:
            data = stream.read(MAX_BYTES+1)
        if len(data)>MAX_BYTES:
            raise ValueError(tr("图片文件过大"))
        decoded = normalize(data)
        if not decoded:
            raise ValueError(tr("图片格式无效"))
        fmt,data = decoded
        return owner.revise(
            "替换图片",
            changes={key:{"image":uri(fmt,data),"imageName":local.name}})
    except Exception as exc:
        alerts(owner.editor, "替换图片", exc)
        return False


class _Layer(QAbstractButton):
    """The original layer row and image well share one local-image drop path."""
    def __init__(self,owner,key,element,order,well=False):
        super().__init__()
        self.owner,self.key,self.order,self.well = owner,key,order,well
        self.name = _layer_name(element)
        self.kind = element["kind"]
        self.edits = owner.edits().get(key,{})
        self.selected = key in owner.selected
        self.hidden = self.edits.get("hidden",False)
        self.targeted = False
        self.hover_motion = Motion(self, "contact", lambda _: self.update())
        self.setFixedHeight(52 if well else 34)
        self.setSizePolicy(QSizePolicy.Policy.Expanding,QSizePolicy.Policy.Fixed)
        self.setObjectName("motionImage" if well else "motionLayer."+key)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setAttribute(Qt.WidgetAttribute.WA_Hover)
        self.setAcceptDrops(self.kind in ("image","background"))
        if well:
            action = tr("已替换图片" if self.edits.get("image") else "替换图片")
            note = self.edits.get("imageName") or tr("点选或拖入一张图片")
            self.setAccessibleName(action + ("、" if ink.language != "en" else ", ") + str(note))
        else:
            self.setAccessibleName(self.name)
        self.setToolTip(self.accessibleName())
        self.clicked.connect(self._picked)
        self.restore_button = None
        if well and self.edits.get("image"):
            self.restore_button = tool("refresh","还原原图",self._restore_image,22,12)
        elif not well and self.hidden:
            self.restore_button = tool("eyeOff","显示这个元素",self._show,22,13)
        if self.restore_button is not None:
            self.restore_button.setParent(self)

    def resizeEvent(self,event):
        if self.restore_button is not None:
            self.restore_button.move(self.width()-28,(self.height()-22)//2)

    def _restore_image(self):
        self.owner.revise("还原图片",changes={self.key:{"image":None,"imageName":None}})

    def _show(self):
        self.owner.change(self.key,"hidden",False,"显示动效元素")

    def _picked(self):
        if self.well:
            _replace_image(self.owner,self.key)
            return
        owner,key = self.owner,self.key
        mod = QApplication.keyboardModifiers()
        selected = owner.selected.copy()
        if mod & MOD.ShiftModifier and owner.selection_anchor in self.order:
            a,b = sorted((self.order.index(owner.selection_anchor),self.order.index(key)))
            span = set(self.order[a:b+1])
            selected = selected | span if mod & MOD.ControlModifier else span
        elif mod & MOD.ControlModifier:
            selected ^= {key}
            owner.selection_anchor = key if key in selected else None
        else:
            selected = {key}
            owner.selection_anchor = key
        owner.select(selected)

    @staticmethod
    def _file(event):
        urls = event.mimeData().urls()
        if not urls or not urls[0].isLocalFile() or urls[0].host():
            return None
        name = urls[0].toLocalFile()
        if Path(name).suffix.lower() in EXTENSIONS:
            return name
        return None

    def dragEnterEvent(self,event):
        if self._file(event):
            self.targeted = True
            self.update()
            event.acceptProposedAction()

    def dragLeaveEvent(self,event):
        self.targeted = False
        self.update()

    def dropEvent(self,event):
        self.targeted = False
        self.update()
        path = self._file(event)
        if path:
            event.acceptProposedAction()
            if _replace_image(self.owner,self.key,path):
                self.owner.select({self.key})

    def enterEvent(self, event):
        super().enterEvent(event)
        self.hover_motion.play(1.)

    def leaveEvent(self, event):
        super().leaveEvent(event)
        self.hover_motion.play(0.)

    def paintEvent(self,event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        rect = QRectF(self.rect())
        selected = self.selected and not self.well
        colors = measurements()["colors"]["dark" if ink.dark else "light"]
        if self.well or self.hover_motion.current or selected or self.targeted:
            highlighted = selected or self.targeted
            tint = QColor.fromRgbF(*colors["selection" if highlighted else "controlWell"])
            if not highlighted and not self.well:
                tint.setAlphaF(tint.alphaF()*.7*min(1.,max(0.,self.hover_motion.current)))
            p.fillPath(continuous(rect,8),tint)
        if self.targeted:
            p.setBrush(Qt.BrushStyle.NoBrush)
            pen = QPen(QColor(ink.action),1)
            pen.setDashPattern([4,3])
            p.setPen(pen)
            p.drawPath(continuous(rect,8,1))
        name = {"text":"list","image":"photoAdd","background":"layers","shape":"sparkle"}.get(self.kind,"grid")
        width = max(0,self.width()-68)
        if self.well:
            glyph(p,"photoAdd",QRectF(10,18,16,16),ink.secondary)
            p.setPen(QColor(ink.title))
            draw_line(p,QRectF(36,10,width,16),tr("已替换图片" if self.edits.get("image") else "替换图片"),13,500)
            note = self.edits.get("imageName") or tr("点选或拖入一张图片")
            p.setPen(QColor(ink.mark))
            elided = QFontMetrics(font(12)).elidedText(str(note),Qt.TextElideMode.ElideMiddle,width)
            draw_line(p,QRectF(36,27,width,15),elided,12)
        else:
            glyph(p,name,QRectF(11,10,14,14),ink.focus if selected else ink.mark)
            p.setPen(QColor(ink.mark if self.hidden else ink.title))
            draw_line(p,QRectF(36,0,width,34),self.name,13,600 if selected else 500)
            if self.hidden:
                end = min(width,QFontMetrics(font(13)).horizontalAdvance(self.name))
                p.drawLine(36,17,36+end,17)
            if self.edits and not self.hidden:
                p.setBrush(QColor(ink.action))
                p.setPen(Qt.PenStyle.NoPen)
                p.drawEllipse(QPointF(self.width()-13,17),2.5,2.5)
        p.end()


def _resolved(value):
    # Swift Double.rounded() breaks half-way ties away from zero.
    return floor(value + .5) if value >= 0 else ceil(value - .5)


class _ElementReadout(MixedReadout):
    """MotionElementParameter only previews the current paused frame.

    A live HTML edit must never begin a Document gesture. The one history
    entry is created by MotionEditor.revise after successful rendering.
    """
    def _begin(self):
        if not self.active:
            self.bar.defer.stop()
            self.typed = None
        super()._begin()

    def _update(self, text):
        value = parse_number(text)
        self.invalid = value is None or not self.edit.minimum() <= value <= self.edit.maximum()
        if self.draft.styleSheet() != self.normal:
            self.draft.setStyleSheet(self.normal)
        if self.invalid:
            return
        number = _resolved(value)
        if number == self.typed:
            return
        self.typed = number
        with QSignalBlocker(self.bar):
            self.bar.setValue(number)
        self.preview(number)

    def _finish(self, cancel=False):
        if not self.active:
            return
        if cancel:
            with QSignalBlocker(self.edit), QSignalBlocker(self.bar):
                self.edit.setValue(self.original[0])
                self.bar.setValue(self.original[1])
        super()._finish(cancel)
        if cancel or self.typed is None:
            self.bar.cancel()
        else:
            self.bar.finish(force=self.multiple)


class _Slider(ParameterSlider):
    def __init__(self, lo, hi, default, value, commit, cancel, *, points=False):
        super().__init__(lo, hi, value, default, max(1., (hi-lo)/8.) if points else 0.)
        self.cancel = cancel
        self.setFixedHeight(28)
        self.initial = value
        self.default = default
        self.commit = commit
        self.setMinimumWidth(23)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.defer = QTimer(self, interval=250, singleShot=True)
        self.defer.timeout.connect(self.finish)

    def finish(self, *, force=False):
        self.defer.stop()
        if force or self.value() != self.initial:
            self.initial = self.value()
            self.commit(self.value())
        else:
            self.cancel()

    def mouseReleaseEvent(self, event):
        super().mouseReleaseEvent(event)
        self.finish()

    def mouseDoubleClickEvent(self, event):
        self.setValue(self.default)
        self.finish()
        event.accept()

    def keyPressEvent(self, event):
        if event.key() == K.Key_Escape:
            self.defer.stop()
            self.setValue(self.initial)
            self.cancel()
            event.accept()
            return
        super().keyPressEvent(event)
        self.defer.start()

    def wheelEvent(self, event):
        event.ignore()


class _PropertyColor(ColorInput):
    """An HTML parameter needs a rendered revision before committing to history."""
    def __init__(self, ui, owner, field, key, color, update):
        self.owner, self.field, self.initial, self.update_color = owner, field, color, update
        super().__init__(ui, field, key, self.sample_draft)

    def sample_draft(self, value):
        self.owner.preview(values={self.field: value})

    def value(self):
        return self.pending or self.initial

    def finish(self, cancel=False):
        draft = self.pending
        self.pending = self.popup = None
        self.hex.setText(self.initial)
        self.show_color()
        if (not cancel and draft and draft != self.initial
                and self.owner.item() is self.item):
            self.update_color(draft)
        else:
            self.owner.end_preview()


class _Inspector:
    """EditorAnimationInspector and MotionElementInspector in the existing right pane."""

    def __init__(self, owner, inspector):
        self.owner, self.panel = owner, inspector
        self.item = inspector.item
        self.inputs = inspector.inputs

    @property
    def form(self):
        return self.panel.form

    def build(self):
        panel, item, owner = self.panel, self.item, self.owner
        self.form.setSpacing(16)
        margins = self.form.contentsMargins()
        self.form.setContentsMargins(margins.left(),margins.top(),margins.right(),margins.bottom()+6)
        if item.get("title_scene_id"):
            panel.title.setText(tr("标题"))
            self.title_scene()
        else:
            visual = item.get("html_name") or Path(item["html_path"]).name
            filename = label("", "small")
            filename.setText(
                QFontMetrics(font(11)).elidedText(
                    str(visual), Qt.TextElideMode.ElideMiddle, 188
                )
            )
            filename.setContentsMargins(0,13,0,0)
            self.form.addWidget(filename)
        panel.section("布局", "layout")
        def move(x,y):
            if owner.item() is item and not owner.doc.locked(item):
                with owner.doc.edit("移动动效",("motion.xy", item["id"])):
                    item.update(x=x,y=y)
        position(panel,on_change=move,edges=True)

        def scale(v):
            if owner.item() is not item or owner.doc.locked(item):
                return
            with owner.doc.edit("调整动效大小", ("motion.size", item["id"])):
                item.update(w=v, h=v)

        panel.slider("大小", "w", 5, 200, 1.0, "%", 100.0, fn=scale)
        restore = button("恢复模板布局与时长", owner.restore_layout)
        restore.setStyleSheet(f"padding:0;min-height:0;text-align:left;color:{ink.secondary};font-size:13px;")
        restore.setFixedHeight(16)
        self.form.addWidget(restore,0,ALIGN.AlignLeft)
        self.form.setContentsMargins(0,0,0,1)
        panel.section("外观", "halfCircle")
        self.form.setContentsMargins(0,0,0,1)
        panel.slider("不透明度", "opacity", 0, 100, 1.0, "%", 100.0)
        if item.get("soundtrack") and not item.get("title_scene_id"):
            panel.section("声音", "speaker")
            panel.slider("音量", "volume", 0, 100, 1.0, "%", 100.0)
        if not item.get("title_scene_id"):
            self.elements()
        panel.end_section()
        from .button_surfaces import install
        remove=button("删除标题" if item.get("title_scene_id") else "删除动效",
                      lambda:panel.action.emit("delete"),"trash","danger",15)
        remove.setFixedHeight(30)
        self.form.addWidget(install(remove,"destructive"))

    def title_scene(self):
        from . import title_design as art

        def style():
            from .title_workshop import edit_title
            edit_title(owner.editor, item, False)

        def save():
            from .title_workshop import capture_title
            capture_title(owner.editor, [item])

        panel,item,owner=self.panel,self.item,self.owner
        values=item.get("properties") or {}
        if item.get("_title_pending") is True:
            owner.editor.monitor.preview.warm_title(item)
        spec=art.SCENES.get(item["title_scene_id"],{})
        panel.section("标题文字","text",values.get("dogscTitleName") or tr(spec.get("name","自定义标题")))
        self.form.setSpacing(8)
        fields=list(spec.get("fields",()))
        try:
            source=art.bounded(item["html_path"],art.MAX_SIZE).decode("utf8")
            design=art.read_design(source,item["title_scene_id"])
            for i,layer in enumerate(a for a in design["layers"] if a["kind"]=="text"):
                fields.append(dict(name="title-"+layer["id"].upper(),label=tr("文字")+" "+str(i+1),
                                   limit=160,sample=layer["text"],multiline=True))
        except (TypeError,KeyError,ValueError,OSError):
            pass
        for field in fields:
            name=field["name"]
            def change(v,f=field):
                return owner.revise("修改标题文字",values={f["name"]:art.normalized(f,v)})
            self._text(tr(field.get("label",name)),str(values.get(name,field["sample"])),name,change)
            self.inputs[name].setMaxLength(field["limit"])
            def prepare(_text, control=self.inputs[name]):
                if not getattr(control, "_warm", False):
                    control._warm = True
                    owner.editor.monitor.preview.warm_title(item)
            self.inputs[name].textEdited.connect(prepare)
            self.inputs[name].setProperty("accessibilityIdentifier","editor.titleScene.field."+name)
        actions=row(gap=8)
        for key,title,mark,fn in (
                ("title_style","编辑样式","sliders",style),
                ("title_save","存为模板","folderAdd",save)):
            control=button(title,fn,mark,role="secondary")
            control.setFixedHeight(30)
            actions.addWidget(control,1)
            self.inputs[key]=control
        self.form.addLayout(actions)
        bed=item.get("soundtrack")
        main=not item.get("type")
        if main and item.get("audio_group"):
            panel.end_section()
            panel.form.addWidget(label("声音已分离到音频轨", "muted"))
            return
        if not bed:
            return
        cue=Path(bed["path"]).stem
        panel.section("音效","speaker",tr(art.SCENES.get(cue,{}).get("sound","我的音效")))
        target,mute=(item["style"],"system_muted") if main else (bed,"muted")
        def toggle(enabled):
            if owner.item() is item and not owner.doc.locked(item):
                with owner.doc.edit("切换标题音效"):
                    target[mute]=not enabled
                volume_row.setVisible(enabled)
                panel.adjust_form()
        def volume(v):
            if owner.item() is item and not owner.doc.locked(item):
                with owner.doc.edit("调整标题音量",("title.volume",item["id"])):
                    bed["volume"]=v
        enabled=not target.get(mute)
        toggle_btn=panel.check("播放音效","title_sound",value=enabled,fn=toggle)
        toggle_btn.setProperty("accessibilityIdentifier","editor.titleScene.sound")
        # Keep the switch, draft text, focus and scroll position mounted.
        volume_row = QWidget()
        outer = panel.form
        outer.addWidget(volume_row)
        panel.form = col(volume_row)
        try:
            panel.slider("音量","title_volume",0,100,1.,"%",100.,value=bed.get("volume",1.),fn=volume)
        finally:
            panel.form = outer
        volume_row.setVisible(enabled)

    def elements(self):
        panel, item, owner = self.panel, self.item, self.owner
        if owner.elements and owner.item() is item:
            panel.section("画面元素", "stack")
            self.form.setContentsMargins(0,0,0,1)
            self.form.setSpacing(10)
            selected = owner.element()
            if selected:
                self._detail(selected)
            elif owner.selected:
                self._slider("scale", "大小", 25, 300, 1.0, "%", 100)
            self._layers()
        properties = item.get("properties") or {}
        if properties:
            panel.section("动效参数", "sliders")
            self.form.setContentsMargins(0,0,0,1)
            for field, value in properties.items():
                self._property(field, value)

    def _slider(self, field, title, lo, hi, default, suffix, unit=1):
        owner, keys = self.owner, sorted(self.owner.selected)
        edits = owner.edits()
        value = next((edits[key][field] for key in keys if field in edits.get(key, {})), default)
        initial = _resolved(value * unit)
        layout = prop(title)
        caption = layout.itemAt(0).widget()
        caption.setFixedHeight(30)
        caption.point_size, caption.weight = 12, 500
        caption.setProperty("sourceSize",12)
        caption.setProperty("sourceWeight",500)

        def updates(n):
            return {key: {field: n / unit} for key in keys}

        def apply(n):
            if owner.item() is self.item and set(keys) == owner.selected:
                action = {"scale":"调整动效元素大小","rotation":"旋转动效元素","opacity":"调整动效元素不透明度",
                          "radius":"调整动效元素圆角","strokeWidth":"调整动效元素描边"}[field]
                owner.revise(tr(action), changes=updates(n))

        slider = _Slider(lo, hi, round(default * unit), initial, apply,
                         owner.end_preview, points=suffix == "px")
        slider.setAccessibleName(tr(title))
        spin = ValueBox()
        spin.setRange(lo,hi)
        spin.setDecimals(0)
        spin.setValue(initial)
        spin.setSuffix("" if suffix == "px" else suffix)
        spin.setButtonSymbols(QAbstractSpinBox.ButtonSymbols.NoButtons)
        spin.setKeyboardTracking(False)
        spin.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        spin.setAlignment(ALIGN.AlignRight | ALIGN.AlignVCenter)
        spin.setAccessibleName(tr("编辑")+tr(title))
        self.inputs["element." + field] = slider

        def changed(n):
            with QSignalBlocker(spin):
                spin.setValue(n)
            if owner.item() is self.item:
                owner.preview(updates(n))

        slider.valueChanged.connect(changed)
        spin.valueChanged.connect(apply)
        layout.addWidget(slider, 1)
        layout.addSpacing(8)
        layout.addWidget(spin)
        spin.bind_surface(slider,title,layout)
        spin.readout = _ElementReadout(
            slider, spin, lambda: spin.fit_number(spin.text()), lambda: None,
            doc=owner.doc, title=title, preview=changed
        )
        spin.readout.multiple = len(keys) > 1
        self.form.addLayout(layout)

    def _color(self, title, field, value, apply):
        key = self.owner.element()["key"]
        parameter = field.removeprefix("element.")
        layout = prop(title)
        caption = layout.itemAt(0).widget()
        caption.point_size, caption.weight = 12, 500
        caption.setProperty("sourceSize",12)
        caption.setProperty("sourceWeight",500)
        control = _swatch(self.owner, title, value, apply,
                          preview=lambda v:self.owner.preview({key:{parameter:v}}))
        if self.owner.edits().get(key,{}).get(parameter) is not None:
            group = row(gap=4)
            group.addWidget(control,1)
            group.addWidget(tool("undo","还原模板颜色",lambda:apply(None),28,14))
            layout.addLayout(group,1)
        else:
            layout.addWidget(control, 1)
        self.inputs[field] = control
        self.form.addLayout(layout)

    def _text(self, title, value, field, apply, *, numeric=False):
        def changed(new):
            if self.owner.item() is not self.item or self.owner.closed:
                return False
            return apply(new)
        control = CommittingTextField(title, value, changed)
        self.inputs[field] = control
        caption = LineLabel(title, 12, 500, ink.secondary)
        caption.setFixedHeight(15)
        if numeric:
            stack = row(gap=8)
            stack.addWidget(caption,1)
            control.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
            control.setFixedWidth(80)
        else:
            stack = col(gap=4)
            stack.addWidget(caption)
        stack.addWidget(control)
        self.form.addLayout(stack)

    def _detail(self, el):
        owner, key = self.owner, el["key"]
        edits = owner.edits().get(key, {})
        if el["kind"] in ("image", "background"):
            well = _Layer(owner,key,el,(),well=True)
            self.inputs["element.image"] = well
            self.form.addWidget(well)
        if el.get("text") is not None:
            self._text(
                "文字",
                edits.get("text", el["text"]),
                "element.text",
                lambda v: owner.change(key, "text", v, "修改动效文字"),
            )
            self._color(
                "文字颜色",
                "element.color",
                edits.get("color") or el.get("color"),
                lambda v: owner.change(key, "color", v),
            )
            layout = row(gap=4)
            layout.addWidget(label("字体", "muted"))
            layout.addStretch(1)
            _typography(owner, el, layout, False)
            self.form.addLayout(layout)
        if el["kind"] != "image":
            self._color(
                "背景颜色" if el["kind"] == "background" else "填充颜色",
                "element.fill",
                edits.get("fill") or el.get("fill"),
                lambda v: owner.change(key, "fill", v),
            )
        if el["kind"] != "background":
            self._slider("scale", "大小", 25, 300, 1.0, "%", 100)
            self._slider("rotation", "旋转", -180, 180, 0.0, "°")
            self._slider("opacity", "不透明度", 0, 100, 1.0, "%", 100)
            if el.get("text") is None:
                self._slider("radius", "圆角", 0, 200, 0.0, "px")
                self._slider("strokeWidth", "描边", 0, 24, 0.0, "px")
                if edits.get("strokeWidth", 0) > 0:
                    self._color(
                        "描边颜色",
                        "element.strokeColor",
                        edits.get("strokeColor", "#FFFFFF"),
                        lambda v: owner.change(key, "strokeColor", v),
                    )

    def _layers(self):
        owner = self.owner
        stack = col(margin=(0,2 if owner.selected else 0,0,0),gap=4)
        heading = LineLabel("图层", 12, 500, ink.mark)
        heading.setFixedHeight(15)
        stack.addWidget(heading)
        edits = owner.edits()
        layers = QWidget()
        layers.setObjectName("motionLayers")
        content = col(layers)
        self.inputs["layers"] = layers
        rows = {e["key"]: e for e in owner.elements}
        for k, v in sorted(edits.items()):
            if v.get("hidden") and k not in rows:
                name = (
                    k.removeprefix("#").partition(":")[-1]
                    if ":" in k
                    else k.removeprefix("#")
                )
                rows[k] = dict(
                    name=tr("元素") if k.startswith("path:") else name, kind="box"
                )
        order = tuple(rows)
        for key, element in rows.items():
            content.addWidget(_Layer(owner,key,element,order))
        stack.addWidget(layers)
        self.form.addLayout(stack)
        controls = row(margin=(0,2,0,0),gap=8)
        selected = button("还原所选", owner.restore, role="secondary")
        selected.setEnabled(bool(owner.selected & edits.keys()))
        controls.addWidget(selected)
        restore = button("全部还原", lambda: owner.restore(True), role="secondary")
        restore.setEnabled(bool(edits))
        from .button_surfaces import install
        for control in (selected,restore):
            control.setMinimumWidth(64)
            control.setStyleSheet("min-height:18px;max-height:18px;border:none;padding:0 8px;font-size:12px;border-radius:5px;")
            control.setFixedHeight(18)
            install(control, "small")
        controls.addWidget(restore)
        controls.addStretch()
        self.form.addLayout(controls)

    def _property(self, field, value):
        owner = self.owner

        def update(v):
            if owner.item() is self.item:
                return owner.set_property(field, v)
            return False

        key = "property." + field
        if isinstance(value, bool):
            self.panel.check(field, key, value=value, fn=update)
        elif isinstance(value, (int, float)):
            def number(text):
                try:
                    parsed = float(text)
                except ValueError:
                    parsed = None
                if parsed is not None and isfinite(parsed):
                    return update(parsed)
                return False
            self._text(field, f"{value:g}", key, number, numeric=True)
        elif isinstance(value, str) and TINT.fullmatch(value):
            _PropertyColor(self.panel, owner, field, key, QColor(value[:7]).name().upper(), update)
        elif isinstance(value, str):
            self._text(field, value, key, update)
