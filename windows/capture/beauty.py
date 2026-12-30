"""Shared nondestructive skin processing for recorder previews and edited frames."""
from __future__ import annotations

from pathlib import Path
from threading import local
import sys

import numpy as np


_cache = local()


def _load_detector():
    """Each worker owns a classifier. FileStorage supports Unicode portable paths."""
    import cv2
    paths = [Path(cv2.__file__).resolve().parent / "data"]
    if getattr(cv2,"data",None):
        paths.append(Path(cv2.data.haarcascades))
    if hasattr(sys,"_MEIPASS"):
        paths.insert(0,Path(sys._MEIPASS)/"cv2"/"data")
    for path in dict.fromkeys(paths):
        try:
            xml = (path/"haarcascade_frontalface_alt2.xml").read_text("utf8")
            content = cv2.FileStorage(xml,cv2.FILE_STORAGE_MEMORY | cv2.FILE_STORAGE_READ)
            classifier = cv2.CascadeClassifier()
            try:
                if classifier.read(content.getFirstTopLevelNode()) and not classifier.empty():
                    return classifier
            finally:
                content.release()
        except (cv2.error, OSError, ValueError):
            continue
    return None


def _detect(gray):
    import cv2
    if min(gray.shape)<24 or np.ptp(gray)<15:
        return ()
    if not hasattr(_cache,"classifier"):
        _cache.classifier = _load_detector()
    if _cache.classifier is None:
        return ()
    bounds = _cache.classifier.detectMultiScale(cv2.equalizeHist(gray),
        scaleFactor=1.12, minNeighbors=5, minSize=(24,24))
    return tuple(tuple(map(float, box)) for box in bounds)


class FaceTracker:
    """Per-stream detection cadence. Unrelated clips and stills share no history."""
    def __init__(self):
        self._faces = ()
        self._previous = None
        self._wait = 0
        self._missed = False

    def locate(self, gray):
        import cv2
        small = cv2.resize(gray,(32,24),interpolation=cv2.INTER_AREA)
        if (self._previous is None or self._previous[0] != gray.shape
                or np.mean(cv2.absdiff(small,self._previous[1]))>27):
            self._wait = 0
            self._faces = ()
            self._missed = False
        self._previous = (gray.shape,small)
        if self._wait > 0:
            self._wait -= 1
            return self._faces
        found = _detect(gray)
        if not found and self._faces and not self._missed:
            self._missed = True
            self._wait = 1
            return self._faces
        stable = []
        for box in found:
            def distance(old):
                return (box[0]-old[0])**2 + (box[1]-old[1])**2 + (box[2]-old[2])**2
            previous = min(self._faces,key=distance,default=None)
            if previous and distance(previous)<(.22*box[2])**2:
                box = tuple(.58*cur+.42*old for cur,old in zip(box,previous))
            stable.append(box)
        self._faces = tuple(stable)
        self._missed = False
        self._wait = 3 if found else 7
        return self._faces


def _smoothstep(x, lo, hi):
    t = np.clip((x-lo)/(hi-lo),0.,1.)
    return t*t*(3.-2.*t)


_ramp = np.arange(256,dtype=np.float32)/255
_gate = np.stack((_smoothstep(_ramp,.055,.19),
                  _smoothstep(_ramp,.47,.525)*(1.-_smoothstep(_ramp,.78,.87)),
                  _smoothstep(_ramp,.22,.30)*(1.-_smoothstep(_ramp,.54,.62))),axis=1)[None]
_light = _smoothstep(_ramp,.05,.28)


def _mask(shape, boxes):
    import cv2
    mask = np.zeros(shape,np.uint8)
    for x,y,w,h in boxes:
        def ellipse(cx,cy,a,b,color):
            cv2.ellipse(mask,(round(x+w*cx),round(y+h*cy)),(max(1,round(w*a)),max(1,round(h*b))),
                        0.,0.,360.,color,-1,cv2.LINE_AA)
        ellipse(.5,.50,.46,.56,255)
        # Protect eye/brow and mouth regions as well as high-frequency detail.
        ellipse(.30,.38,.17,.105,0)
        ellipse(.70,.38,.17,.105,0)
        ellipse(.50,.76,.20,.082,0)
    blur = max(.9,min(7.,min(w for _,_,w,_ in boxes)*.025))
    return cv2.GaussianBlur(mask,(0,0),blur).astype(np.float32)/255


def beautify(rgb: np.ndarray, beauty: float, whitening: float = 0., *, tracker=None) -> np.ndarray:
    """Input is uint8 RGB. Never touch pixels outside the detected face regions."""
    import cv2
    amount = max(0., min(1., float(beauty)))
    white = max(0., min(1., float(whitening)))
    if not amount and not white:
        return rgb
    h, w = rgb.shape[:2]
    scale = min(1.,320/max(w,h))
    thumb = cv2.resize(rgb,(max(1,round(w*scale)),max(1,round(h*scale))),
                       interpolation=cv2.INTER_LINEAR) if scale < 1 else rgb
    gray = cv2.cvtColor(thumb,cv2.COLOR_RGB2GRAY)
    found = tracker.locate(gray) if tracker is not None else _detect(gray)
    if not found:
        return rgb
    x0 = max(0,int(min(x-.12*a for x,y,a,b in found)/scale))
    y0 = max(0,int(min(y-.2*b for x,y,a,b in found)/scale))
    x1 = min(w,int(max(x+1.12*a for x,y,a,b in found)/scale)+1)
    y1 = min(h,int(max(y+1.20*b for x,y,a,b in found)/scale)+1)
    roi = rgb[y0:y1,x0:x1]
    if not roi.size:
        return rgb
    rh,rw = roi.shape[:2]
    factor = min(1.,640/max(rh,rw))
    reduced = cv2.resize(roi,(round(rw*factor),round(rh*factor)),
                         interpolation=cv2.INTER_AREA) if factor < 1 else roi
    boxes = [((x/scale-x0)*factor,(y/scale-y0)*factor,a*factor/scale,b*factor/scale)
             for x,y,a,b in found]
    ycc = cv2.cvtColor(reduced,cv2.COLOR_RGB2YCrCb)
    mask = _mask(ycc.shape[:2],boxes)
    gates = cv2.LUT(ycc, _gate)
    skin = mask * gates[:,:,0] * gates[:,:,1] * gates[:,:,2]
    if not np.any(skin>.001):
        return rgb
    out = rgb.copy()
    tile = out[y0:y1,x0:x1]
    if amount:
        radius = max(1.8,min(h,w)*factor*.0085*(.45+.55*amount))
        smooth = cv2.GaussianBlur(reduced,(0,0),radius)
        delta = cv2.absdiff(reduced,smooth).astype(np.float32)/255
        distance = np.sqrt(np.einsum("ijk,ijk->ij",delta,delta))
        weight = skin*(amount*.88)*(1.-.92*_smoothstep(distance,.055,.165))
        if factor < 1:
            weight = cv2.resize(weight,(rw,rh))
            smooth = cv2.resize(smooth,(rw,rh))
        cv2.blendLinear(roi,smooth,1.-weight,weight,dst=tile)
    if white:
        weight = skin * cv2.LUT(ycc[:,:,0],_light)
        if factor < 1:
            weight = cv2.resize(weight,(rw,rh))
        gain = np.array([1.03,1.005,1.055],np.float32)
        curve = _ramp[:,None] + (1.-_ramp[:,None])*(white*.175)*gain
        lifted = cv2.LUT(tile,np.rint(curve[None]*255).astype(np.uint8))
        cv2.blendLinear(tile,lifted,1.-weight,weight,dst=tile)
    return out
