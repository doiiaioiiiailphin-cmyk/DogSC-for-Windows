"""Non-destructive camera content bounds. Coordinates are x, y, width, height."""
from __future__ import annotations

import numpy as np


def valid_crop(crop):
    if not isinstance(crop, (tuple, list)) or len(crop) != 4:
        return None
    if not all(type(v) in (int,float) and 0 <= v <= 1 for v in crop):
        return None
    x,y,w,h = crop
    if w < .15 or h < .15 or x+w > 1.000001 or y+h > 1.000001:
        return None
    return tuple(map(float,crop))


def _inset(start, end, length):
    """Exclude interpolated boundary samples, retaining uncropped edges exactly."""
    return (0. if start == 0 else (start+1)/length,
            1. if end == length else (end-1)/length)


def _detail_band(y):
    height = len(y)
    detail = np.abs(np.diff(y, axis=1)).mean(axis=1)
    filtered = np.convolve(detail, np.full(5,.2), mode="same")
    threshold = max(2.2, np.median(filtered)*.45)
    active = np.flatnonzero(filtered >= threshold)
    if not active.size:
        return None
    # Bridge thin blank rows inside the content. Reject top/bottom corruption.
    groups = np.split(active,np.flatnonzero(np.diff(active)>max(3,height*.012))+1)
    bands = [(int(g[0]), int(g[-1])+1) for g in groups if len(g) >= height*.08]
    if not bands:
        return None
    a,b = min(bands,key=lambda ab:(abs(sum(ab)-height),ab[0]-ab[1]))
    if not height*.2 <= b-a <= height*.8 or not a < height/2 < b:
        return None
    # Pull back through the smoothing ramp, then inset by one grid cell.
    raw = np.flatnonzero(detail[a:b] >= threshold)
    if not raw.size:
        return None
    return _inset(a+int(raw[0]), a+int(raw[-1])+1, height)


def detect_bounds(luma):
    y = np.asarray(luma,dtype=np.float32)
    h,w = y.shape
    if min(h,w)<16:
        return None
    if h > w:
        band = _detail_band(y)
        if band:
            top,bottom = band
            return valid_crop((0.,top,1.,bottom-top))
    rows = np.flatnonzero(y.mean(axis=1)>8)
    cols = np.flatnonzero(y.mean(axis=0)>8)
    if not rows.size and not cols.size:
        return None
    x,x2 = (int(cols[0]),int(cols[-1])+1) if cols.size else (0,w)
    y,y2 = (int(rows[0]),int(rows[-1])+1) if rows.size else (0,h)
    if x2-x < w*.2 or y2-y < h*.2 or (x2-x > w*.97 and y2-y > h*.97):
        return None
    left,right = _inset(x,x2,w)
    top,bottom = _inset(y,y2,h)
    return valid_crop((left,top,right-left,bottom-top))


def stable_crop(samples):
    """A single dark or corrupt frame must never reframe a whole take."""
    valid = [value for value in samples if value is not None]
    if len(valid) < 2:
        return None
    values = np.asarray(valid)
    count = np.sum(np.max(np.abs(values[:,None]-values),axis=2) <= .065, axis=1)
    best = int(np.argmax(count))
    if count[best]*2 < len(samples):
        return None
    group = values[np.max(np.abs(values - values[best]),axis=1) <= .065]
    return valid_crop(np.median(group,axis=0).tolist())


class CameraFraming:
    """Sample the encoder's luma plane, retaining only a bounded set of rectangles."""
    def __init__(self):
        self._next = 0.
        self._interval = .11
        self._samples = []
        self.crop = None

    def observe(self, frame, at):
        if at < self._next:
            return
        import cv2
        self._next = at+self._interval
        p = frame.planes[0]
        wide = frame.format.name == "yuv422p10le"
        pixels = np.frombuffer(p, np.uint16 if wide else np.uint8).reshape(p.height,-1)[:,:p.width]
        ratio = min(1., 640/max(pixels.shape))
        image = cv2.resize(pixels, (max(1,round(p.width*ratio)),max(1,round(p.height*ratio))),
                           interpolation=cv2.INTER_AREA).astype(np.float32)
        # The capture writer encodes BT.709 limited-range YUV.
        image = (image/(4 if wide else 1)-16)*(255/219)
        self._samples.append(detect_bounds(image))
        self.crop = stable_crop(self._samples) if at>=.2 else None
        if len(self._samples)>=24:
            self._samples = self._samples[1::2]
            self._interval *= 2

