"""Apply RecorderCore's crop-local affine transform in a single resample."""
from PySide6.QtCore import QRectF, QSize, Qt
from PySide6.QtGui import QImage, QPainter, QTransform
from formats.rotation import evaluate


def project(transform, x, y):
    aspect, swaps, cosine, sine = transform
    u, v = (x - .5) * aspect, y - .5
    return (.5 + (cosine*u - sine*v) / (1 if swaps else aspect),
            .5 + (sine*u + cosine*v) / (aspect if swaps else 1))


def orient(image, crop, coefficients):
    x, y, w, h = crop
    src = QRectF(x * image.width(), y * image.height(), w * image.width(), h * image.height())
    _, swaps, cosine, sine = coefficients
    width, height = max(1, round(src.width())), max(1, round(src.height()))
    output = QSize(height, width) if swaps else QSize(width, height)
    if isinstance(image, QSize):
        return output
    if cosine == 1 and not sine and (x,y,w,h) == (0,0,1,1):
        return image
    result = QImage(output, QImage.Format.Format_ARGB32_Premultiplied)
    result.fill(Qt.GlobalColor.transparent)
    with QPainter(result) as painter:
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, bool(cosine and sine))
        painter.translate(output.width() * .5, output.height() * .5)
        painter.setWorldTransform(QTransform(cosine, sine, -sine, cosine, 0, 0), True)
        painter.drawImage(QRectF(-width * .5, -height * .5, width, height), image, src)
    return result
