"""Transient VoiceoverTimelineClip. No edits or thumbnail cache writes."""
from __future__ import annotations

from math import ceil, floor, sqrt

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QFont, QPainter, QPainterPath, QPen, QPolygonF

from studio.theme import font, ink, tr
from .voice import Waveform


def _contour(area, peaks, duration):
    fraction = min(1., len(peaks) / max(duration * Waveform.rate, 1.))
    width = area.width() * fraction
    count = min(len(peaks), max(1, min(2400, ceil(width))))
    if not count:
        return QPolygonF()
    center = area.center().y()
    above, below = [], []
    for i in range(count):
        a, b = i*len(peaks)//count, (i+1)*len(peaks)//count
        peak = max(peaks[a:b], default=0.)
        gain = min(1., sqrt(max(0., peak))*1.35)
        dy = max(area.height()*.46*gain, .32)
        x = area.x() + (i+.5)*width/count
        above.append(QPointF(x, center-dy))
        below.append(QPointF(x, center+dy))
    return QPolygonF([QPointF(area.left(), above[0].y()), *above,
                      QPointF(area.x()+width, above[-1].y()), QPointF(area.x()+width, below[-1].y()),
                      *reversed(below), QPointF(area.left(), below[0].y())])


def paint_voiceover(painter, timeline, rect, session):
    if not session or not session.active or session.elapsed <= 0 or timeline.pps <= 0:
        return
    device = painter.device()
    scale = max(1.e-6, timeline.pps * (device.devicePixelRatioF() if device else 1.))
    elapsed = floor(session.elapsed * scale + .5) / scale
    row = QRectF(rect)
    frame = QRectF(timeline.x(session.start), row.top(), elapsed*timeline.pps, row.height())
    visible = frame.intersected(row)
    if visible.width() <= 2. or visible.height() <= 0.:
        return
    start = (visible.left() - frame.left()) / timeline.pps
    end = (visible.right() - frame.left()) / timeline.pps
    peaks = session.peaks_between(start, end)
    box = visible.adjusted(1., 0., -1., 0.)
    shape = QPainterPath()
    shape.addRoundedRect(box, 6., 6.)
    painter.save()
    try:
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setClipPath(shape, Qt.ClipOperation.IntersectClip)
        fill = QColor(ink.action)
        fill.setAlphaF(.10)
        painter.fillPath(shape, fill)
        focus = QColor(ink.focus)
        painter.setPen(focus)
        header = 16. if box.width() >= 48. else 0.
        if header:
            face = font(11)
            face.setWeight(QFont.Weight.Medium)
            painter.setFont(face)
            painter.drawText(QRectF(box.x()+10., box.y(), box.width()-10., 16.),
                             Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, tr("旁白"))
        area = QRectF(box.left()+1., box.top()+header, box.width()-2., max(1., box.height()-header-2.))
        if area.width() > 0 and peaks:
            painter.setBrush(focus)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.drawPolygon(_contour(area, peaks, end-start))
        focus.setAlphaF(.45)
        painter.setPen(QPen(focus, 1.))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawRoundedRect(box.adjusted(.5, .5, -.5, -.5), 5.5, 5.5)
    finally:
        painter.restore()

