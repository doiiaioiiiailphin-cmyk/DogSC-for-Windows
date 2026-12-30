"""Responsive line layout for the original assistant's labels, hint and prompts."""
from __future__ import annotations

import unicodedata
from math import ceil

from PySide6.QtCore import QPointF, QRectF, Qt, QSize
from PySide6.QtGui import QColor, QPainter, QTextLayout, QTextOption
from PySide6.QtWidgets import QLabel, QSizePolicy

from .measurements import data
from .measured_text import _run, draw_line
from .theme import tr, ink


def _norm(text):
    return unicodedata.normalize("NFKC", text)


def _variants(text, size):
    lang = "en" if ink.language == "en" else "zh-Hans"
    table = data().get("assistant", {}).get(lang, {})
    return table.get(f"{size:.8g}|{_norm(text)}", ())


def advance(text, size=13, weight=400):
    records = _variants(text, size)
    if records:
        return sum(row["w"] for row in records[0])
    return _run(text, size, weight)[-1]


def elide(text, width, size=13):
    """Use a captured single-line truncation if its entire run fits."""
    if advance(text, size) <= width:
        return text
    lang = "en" if ink.language == "en" else "zh-Hans"
    table = data().get("assistant", {}).get(lang, {})
    candidates = [seq[0] for key, layouts in table.items() for seq in layouts
                  if len(seq) == 1 and seq[0]["truncated"] and key.startswith(f"{size:.8g}|")
                  and seq[0]["w"] <= width and _norm(text).startswith(seq[0]["text"][:-3])]
    if candidates:
        return max(candidates,key=lambda row:row["w"])["text"][:-3]+"…"
    _,scale,metrics,_,_,_ = _run(text,size,400)
    return metrics.elidedText(text,Qt.TextElideMode.ElideRight,max(1,width)*scale)


def _breaks(text, rows):
    # Restore the application's original punctuation. NFKC is used only to
    # compare the spelling printed by Core Text with the localized string.
    end = 0
    for row in rows:
        start = end
        count = 0
        while count < len(row["text"]) and end < len(text):
            count += len(_norm(text[end]))
            end += 1
        yield text[start:end], row


def lines(text, size, weight, width):
    width = max(1, width)
    for variant in _variants(text, size):
        if max(row["w"] for row in variant) <= width + .5:
            return list(_breaks(text, variant))
    # The document summary, thread title and CLI model names are dynamic.
    face, scale, _, _, (h, a), _ = _run(text, size, weight)
    layout = QTextLayout(text, face)
    options = QTextOption()
    options.setWrapMode(QTextOption.WrapMode.WrapAtWordBoundaryOrAnywhere)
    layout.setTextOption(options)
    layout.beginLayout()
    result = []
    while (line := layout.createLine()).isValid():
        line.setLineWidth(width*scale)
        start = line.textStart()
        raw = text.encode("utf-16-le")
        bit = raw[2*start:2*(start+line.textLength())].decode("utf-16-le", "replace")
        result.append((bit, dict(h=h, a=a, w=line.naturalTextWidth()/scale, words=[])))
    layout.endLayout()
    return result


def _paint(p, text, size, weight, x, baseline, width):
    face, scale, _, natural, _, _ = _run(text, size, weight)
    if natural <= .01 or width <= 0:
        return
    p.save()
    p.setFont(face)
    p.translate(x, baseline)
    p.scale(width/natural/scale, 1/scale)
    p.drawText(QPointF(0, 0), text)
    p.restore()


def paint(p, rect, rows, size, weight, color, spacing=0, centre=True):
    if not rows:
        return
    height = sum(r["h"] for _, r in rows) + spacing*(len(rows)-1)
    y = rect.y() + ((rect.height()-height)/2 if centre else 0)
    p.save()
    p.setClipRect(rect, Qt.ClipOperation.IntersectClip)
    p.setRenderHint(QPainter.RenderHint.TextAntialiasing)
    p.setPen(QColor(color))
    for text, info in rows:
        baseline = y + info["a"]
        words = info["words"]
        if words and text.split() == [w[0] for w in words]:
            for word, x, width in words:
                _paint(p, word, size, weight, rect.x()+x, baseline, width)
        else:
            _paint(p, text, size, weight, rect.x(), baseline, info["w"])
        y += info["h"] + spacing
    p.restore()


class AssistantLabel(QLabel):
    def __init__(self, text, size, color=None, weight=400, parent=None, *, spacing=0, wrap=False):
        super().__init__(tr(text), parent)
        self.em, self.weight, self.spacing, self.wrap = size, weight, spacing, wrap
        self.tone = color
        self.setTextFormat(Qt.TextFormat.PlainText)
        self.setAccessibleName(self.text())
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)

    def line_height(self, width):
        pieces = lines(self.text(), self.em, self.weight, width)
        return ceil(sum(row["h"] for _, row in pieces) + self.spacing*max(0, len(pieces)-1))

    def sizeHint(self):
        if not hasattr(self, "em"):
            return super().sizeHint()
        return QSize(ceil(advance(self.text(), self.em, self.weight)), self.line_height(4096))

    def minimumSizeHint(self):
        return QSize(0, 0)

    def paintEvent(self, event):
        if not self.text():
            return
        with QPainter(self) as p:
            r = QRectF(self.rect())
            if not self.isEnabled():
                p.setOpacity(.45)
            if self.wrap or _variants(self.text(), self.em):
                paint(p, r, lines(self.text(), self.em, self.weight, self.width()),
                      self.em, self.weight, self.tone or ink.title, self.spacing)
            else:
                p.setPen(QColor(self.tone or ink.title))
                draw_line(p, r, self.text(), self.em, self.weight)
