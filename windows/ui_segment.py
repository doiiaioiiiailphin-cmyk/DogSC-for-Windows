"""AppSegmentedChoice plates. SwiftUI source images are in ui_motion.zip."""
from __future__ import annotations

from functools import lru_cache
from PySide6.QtCore import QRectF
from ui_motion import plate

@lru_cache(maxsize=96)
def _recess_width(width):
    # MotionViews.swift samples the actual widths used by the application.
    from ui_motion import source
    names = source()[0].namelist()
    widths = [int(n.split("-")[1]) for n in names if n.startswith("track-") and n.endswith("-light-1x.png")]
    return min(widths,key=lambda w:(abs(w-width),w))

def _draw(painter,rect,dark,name,cap):
    if rect.width()<=0 or rect.height()<=0:
        return
    dpr = painter.device().devicePixelRatioF()
    img = plate(name,dark,dpr)
    scale = 2 if dpr>1 else 1
    sw,sh = img.width()/scale,img.height()/scale
    if sw==rect.width() and sh==rect.height():
        painter.drawImage(rect,img)
        return
    # Copy all edges at the measured thickness. Stretch only centre bands
    # when the native plate uses another width or non-compact height.
    xcap = min(cap,sw/2,rect.width()/2)
    ycap = min(cap,sh/2,rect.height()/2)
    sx=(0,xcap,sw-xcap,sw)
    sy=(0,ycap,sh-ycap,sh)
    dx=(0,xcap,rect.width()-xcap,rect.width())
    dy=(0,ycap,rect.height()-ycap,rect.height())
    for y in range(3):
        for x in range(3):
            target=QRectF(rect.x()+dx[x],rect.y()+dy[y],dx[x+1]-dx[x],dy[y+1]-dy[y])
            src=QRectF(sx[x]*scale,sy[y]*scale,(sx[x+1]-sx[x])*scale,(sy[y+1]-sy[y])*scale)
            if not target.isEmpty():
                painter.drawImage(target,img,src)

def track(painter,rect,dark):
    """Draw the full native background. The reference compact height is 30."""
    r=QRectF(rect)
    _draw(painter,r,dark,f"track-{_recess_width(round(r.width()))}",11)

def thumb(painter,rect,dark):
    """Draw a choice at its content rect, with the original six-point apron."""
    r=QRectF(rect)
    if not r.isEmpty():
        width=max(38,min(146,round(r.width())))
        _draw(painter,r.adjusted(-6,-6,6,6),dark,f"thumb-{width}",15)

