"""Output-only filtering of the selected WGC viewport.

The native boundary supplies physical rectangles in z order, never another
image.  A plan is immutable and stores only offsets and small clipping masks.
Only the current, already-cropped BGRA sample supplies replacement colours.
"""
from __future__ import annotations

import ctypes as ct
from functools import lru_cache
import os
from time import monotonic

import numpy as np

from ._clock import ticks
from .model import CaptureError, Device, Rect
from ._native import VideoSample, library

_COVER, _ICON, _TRAY, _UNCERTAIN = range(4)
_UNAVAILABLE = "无法确认桌面图标或任务栏的位置。"
_CHANGED = "录制区域或桌面布局持续变化，无法安全隐藏桌面内容。"
_BOUNDS = ct.c_int32 * 4


class _Area(ct.Structure):
    _fields_ = [("kind", ct.c_int32), ("rect", _BOUNDS)]


@lru_cache(maxsize=1)
def _binding():
    module = library()
    module.dc_desktop_open.argtypes = (ct.c_size_t, ct.POINTER(_BOUNDS), ct.POINTER(_BOUNDS),
                                       ct.POINTER(ct.c_void_p))
    module.dc_desktop_open.restype = ct.c_int32
    module.dc_desktop_layout.argtypes = (ct.c_void_p, ct.c_int, ct.c_int, ct.POINTER(_Area),
                                         ct.c_int, ct.POINTER(ct.c_int))
    module.dc_desktop_layout.restype = ct.c_int32
    module.dc_desktop_close.argtypes = (ct.c_void_p,)
    module.dc_desktop_close.restype = None
    return module


def supports_desktop_filter() -> bool:
    """Check the installed ABI, without touching Explorer or enumerating windows."""
    if os.name != "nt":
        return False
    try:
        _binding()
        return True
    except (AttributeError, OSError, CaptureError):
        return False


class _Geometry:
    """Used only on the video MTA thread and only while a filter is on."""

    def __init__(self, target: Device, viewport: Rect):
        self.dll = _binding()
        self.handle = ct.c_void_p()
        self.buffer = (_Area * 8192)()
        x, y, width, height = target.rect
        left, top, w, h = viewport
        self.origin = left, top
        result = self.dll.dc_desktop_open(int(target.id), _BOUNDS(x,y,x+width,y+height),
                                           _BOUNDS(left,top,left+w,top+h),ct.byref(self.handle))
        if result < 0 or not self.handle:
            raise CaptureError(_UNAVAILABLE)

    def scan(self, icons: bool, taskbar: bool):
        count = ct.c_int()
        hr = self.dll.dc_desktop_layout(self.handle, icons, taskbar, self.buffer,
                                         len(self.buffer), ct.byref(count))
        if hr < 0 or not 0 <= count.value <= len(self.buffer):
            raise CaptureError(_UNAVAILABLE)
        x, y = self.origin
        rows = []
        for i in range(count.value):
            item = self.buffer[i]
            left, top, right, bottom = item.rect
            rows.append((item.kind, left-x, top-y, right-x, bottom-y))
        return tuple(rows)

    def close(self):
        if self.handle:
            self.dll.dc_desktop_close(self.handle)
            self.handle = None


def _neighbours(layers, left, top, right, bottom):
    """Choose sparse positions outside all icons, windows and taskbars.

    Only nearby exposed desktop pixels are candidates. A wholly covered crop
    uses opaque black, never pixels of an application or a wider capture.
    """
    height, width = layers.shape
    for gap in (1, 5, 15, 36, 80, 128):
        points = []
        for x in range(left, right, max(1,(right-left)//9)):
            for y in (top-gap,bottom-1+gap):
                if 0 <= y < height and layers[y,x] == 0:
                    points.append((y,x))
        for y in range(top, bottom, max(1,(bottom-top)//9)):
            for x in (left-gap,right-1+gap):
                if 0 <= x < width and layers[y,x] == 0:
                    points.append((y,x))
        if points:
            # Keep the per-frame gather bounded, even for a long taskbar.
            return [points[i*len(points)//16] for i in range(16)]
    return []


class _Plan:
    def __init__(self, width, height, rows, icons, taskbar):
        self.patches = []
        self.signature = []
        requested = {_ICON: icons, _TRAY: taskbar}
        # Only geometry within the native crop is accepted. Half-open bounds
        # avoid borrowing padding from a mapped, strided D3D texture.
        for kind, l, t, r, b in rows:
            if kind not in (_COVER, _ICON, _TRAY, _UNCERTAIN) or not (0 <= l < r <= width and 0 <= t < b <= height):
                raise CaptureError(_UNAVAILABLE)
        if not any(requested.get(row[0]) for row in rows):
            return
        # The rows are sorted front to back. A window above the tray stays
        # visible. A window *behind* the tray is never sampled or reconstructed.
        canvas = np.zeros((height,width), np.uint8)
        for kind,l,t,r,b in reversed(rows):
            area = canvas[t:b,l:r]
            if kind == _UNCERTAIN and np.any(area == 1):
                raise CaptureError(_UNAVAILABLE)
            area.fill(1 if requested.get(kind) else 2)
        samples = []
        for kind,l,t,r,b in rows:
            if not requested.get(kind):
                continue
            # A short strip samples locally along a long taskbar.
            dx = 96 if kind == _TRAY and r-l > b-t else r-l
            dy = 96 if kind == _TRAY and b-t > r-l else b-t
            for y in range(t,b,dy):
                for x in range(l,r,dx):
                    end_x, end_y = min(r,x+dx),min(b,y+dy)
                    view = canvas[y:end_y,x:end_x]
                    hidden = view == 1
                    if not hidden.any():
                        continue
                    coords = _neighbours(canvas,x,y,end_x,end_y)
                    index = len(samples) if coords else -1
                    if coords:
                        samples.append(coords)
                    fragmented = not hidden.all()
                    self.patches.append((slice(y,end_y),slice(x,end_x),hidden if fragmented else None,index))
                    self.signature.append((x,y,end_x,end_y,hidden.tobytes() if fragmented else None))
                    # Also exclude pixels belonging to a neighbouring patch.
                    view[hidden] = 2
        if samples:
            self.py, self.px = np.asarray(samples,dtype=np.intp).transpose(2,0,1)
            # A window can cover the entire edge of one strip. Prefer the
            # nearest known desktop donor to an isolated black patch.
            centers = np.mean(samples,axis=1)
            for n,(yy,xx,mask,index) in enumerate(self.patches):
                if index < 0:
                    center = ((yy.start+yy.stop)/2,(xx.start+xx.stop)/2)
                    nearest = np.argmin(np.sum((centers-center)**2,axis=1))
                    self.patches[n] = (yy,xx,mask,int(nearest))
        else:
            self.py = None
        # A foreground window can move off a colour sample while leaving the
        # icon's own visible shape unchanged. A queued pre-move video frame
        # would then provide a window colour instead of a desktop colour.
        self.signature.append(tuple(map(tuple,samples)))

    def apply(self, sample: VideoSample, out=None):
        if not self.patches:
            return sample
        pixels = sample.pixels
        if self.py is not None:
            neighbourhoods = pixels[self.py,self.px,:3]
            # Actual pixel nearest median brightness. No text/texture synthesis.
            brightness = neighbourhoods.sum(axis=2,dtype=np.int32)
            idx = np.argpartition(brightness,8,axis=1)[:,8]
            colors = np.empty((len(idx),4),np.uint8)
            colors[:,:3] = neighbourhoods[np.arange(len(idx)),idx]
            colors[:,3] = 255
            colors = colors.view(np.uint32).ravel()
        # WGC's staging surface has D3D11_CPU_ACCESS_READ only.
        if out is None:
            out = np.empty(pixels.shape,dtype=np.uint8)
        np.copyto(out,pixels)
        packed = out.view(np.uint32).reshape(out.shape[:2])
        for yy,xx,mask,i in self.patches:
            color = colors[i] if i >= 0 else np.uint32(0xFF000000)
            if mask is None:
                packed[yy,xx] = color
            else:
                np.copyto(packed[yy,xx],color,where=mask)
        return sample._replace(pixels=out)


class DesktopFilter:
    """Scoped to one recording's screen thread. No worker or UIA when disabled."""

    def __init__(self, target: Device, crop: Rect, request=None):
        self._target = target
        self._initial = request
        x,y,w,h = target.rect
        a,b,c,d = crop
        self._viewport = (x+a, y+b, c, d) if c and d else (x,y,w,h)
        self._source = None
        self._output = None
        self._rows = self._plan = None
        self._waiting = None
        self._not_before = 0
        self.selected = None
        self.fresh = False

    def __enter__(self):
        # Establish and timestamp a valid layout *before* WGC can queue its
        # first frame. A static desktop need only deliver one initial sample.
        if self._initial is not None:
            try:
                self.select(self._initial)
            except BaseException:
                self.close()
                raise
        return self

    def __exit__(self, *_):
        self.close()

    def close(self):
        if self._source is not None:
            self._source.close()
            self._source = None
        self._rows = self._plan = self._waiting = self.selected = None
        self._not_before = 0
        self._output = None

    def select(self, request):
        if request is self.selected:
            return
        self.close()
        self.selected = request
        icons, taskbar, _ = request
        self.fresh = bool(icons or taskbar)
        if self.fresh:
            try:
                self._source = _Geometry(self._target, self._viewport)
                self._scan()
                self._not_before = ticks()
                self._waiting = monotonic()
            except (OSError, AttributeError, TypeError, ValueError) as exc:
                raise CaptureError(_UNAVAILABLE) from exc

    def _scan(self):
        icons, taskbar, _ = self.selected
        rows = self._source.scan(icons, taskbar)
        if rows == self._rows:
            return False
        old = self._plan
        self._rows = rows
        self._plan = _Plan(*self._viewport[2:], rows, icons, taskbar)
        # Only changes to the protected pixels or their donor coordinates
        # need a new frame. Unrelated window motion does not delay output.
        if old is None:
            return False
        return old.signature != self._plan.signature

    def apply(self, sample: VideoSample | None):
        if self._source is None:
            return sample
        if self._waiting is not None and monotonic()-self._waiting > 2.5:
            raise CaptureError(_CHANGED)
        if sample is None:
            return None
        if (sample.format != "bgra" or (sample.width,sample.height) != self._viewport[2:]
                or sample.pixels.shape != (sample.height,sample.width,4)
                or sample.pixels.dtype != np.uint8):
            raise CaptureError(_CHANGED)
        if self._scan():
            # WGC queues frames. Discard any frame the Shell might have drawn
            # before this region change; repeat only a previously safe frame.
            self._not_before = ticks()
            if self._waiting is None:
                self._waiting = monotonic()
            return None
        if sample.ticks < self._not_before:
            return None
        self._waiting = None
        if not self._plan.patches:
            self._output = None
            return sample
        # VideoWriter.prepare converts this borrowed buffer synchronously to
        # its own YUV frame before the next read. Keep the 4K BGRA allocation
        # across frames, drop it immediately on pause, opt-out or stop.
        if self._output is None:
            self._output = np.empty(sample.pixels.shape,dtype=np.uint8)
        return self._plan.apply(sample,self._output)

    def paused(self):
        self._output = None

    def resumed(self):
        if self._waiting is not None:
            self._waiting = monotonic()

    def advance(self, writer, target, frame):
        """Do not duplicate unfiltered frames across a live opt-in boundary."""
        if self.fresh:
            if frame is None or target <= writer.count:
                return False
            writer.last = None
            self.fresh = False
        writer.advance(target, frame)
        return True
