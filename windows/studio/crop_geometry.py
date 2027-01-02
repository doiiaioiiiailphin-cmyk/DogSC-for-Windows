"""Pixel and normalized geometry from EditorCropAspect.swift and EditorCropInspector.swift."""
from __future__ import annotations

from math import ceil, copysign, floor

from formats.common import FULL, crop

ASPECTS = ("自由", "原始", "16:9", "9:16", "1:1", "4:3")


def pixels(value):
    # CGPoint.rounded() chooses the nearest integer away from zero on ties.
    return int(copysign(floor(abs(value) + .5), value))


def constrain(value, upper, lower=0.):
    return min(max(value, lower), upper)


def minimum(pixels):
    n = max(1, pixels)
    return min(.5, max(24, ceil(.02 * n)) / n)


def ratio_of(label, size):
    if label == "自由":
        return None
    if label == "原始":
        return 1.
    a, b = label.split(":")
    return float(a) / float(b) * size[1] / size[0]


def matching(box, size):
    if list(box) != list(FULL):
        ratio = box[2] * size[0] / max(box[3] * size[1], 1)
        for label in (*ASPECTS[2:], "原始"):
            target = ratio_of(label, size) * size[0] / size[1]
            if abs(ratio / target - 1) < .004:
                return label
    return "自由"


def edges(box):
    x, y, w, h = box
    return [x, max(0., 1 - x - w), y, max(0., 1 - y - h)]


def margins(box, size):
    w, h = size
    return tuple(pixels(k * d) for k, d in zip(edges(box), (w, w, h, h)))


def limits(box, size):
    w, h = size
    e = edges(box)
    return tuple(max(0, pixels((1 - e[i ^ 1] - minimum(d)) * d)) for i, d in enumerate((w, w, h, h)))


def with_margins(box, size, axis, a, b):
    values = edges(box)
    n = size[axis]
    for i, raw in enumerate((a, b), axis * 2):
        values[i] = constrain(pixels(raw) / n, max(0., 1 - values[i ^ 1] - minimum(n)))
    left, right, top, bottom = values
    return crop([left, top, 1 - left - right, 1 - top - bottom])


def pixel_size(box, size):
    l, r, t, b = margins(box, size)
    return max(1, size[0] - l - r), max(1, size[1] - t - b)


def aligned(box, size):
    x, _, y, _ = margins(box, size)
    w, h = pixel_size(box, size)
    return crop([x / size[0], y / size[1], w / size[0], h / size[1]])


def fitted(ratio, box, requested=1.):
    x, y, old_w, old_h = box
    ratio = max(.001, ratio)
    w = min(requested, 1., ratio)
    h = w / ratio
    return crop([constrain(x + (old_w - w) / 2, 1 - w), constrain(y + (old_h - h) / 2, 1 - h), w, h])


def moved(box, size, dx, dy):
    x, y, w, h = box
    return [constrain(x + pixels(dx * size[0]) / size[0], 1 - w),
            constrain(y + pixels(dy * size[1]) / size[1], 1 - h), w, h]


def drawn(start, end, ratio, size):
    x, y = (constrain(v, 1.) for v in start)
    dx, dy = constrain(end[0], 1.) - x, constrain(end[1], 1.) - y
    min_w, min_h = map(minimum, size)
    w, h = max(min_w, abs(dx)), max(min_h, abs(dy))
    if ratio:
        room = min(x if dx < 0 else 1 - x, (y if dy < 0 else 1 - y) * ratio)
        w = min(1., ratio, max(min_w, min_h * ratio, min(max(w, h * ratio), room)))
        h = w / ratio
    box = crop([constrain(x - w if dx < 0 else x, 1 - w), constrain(y - h if dy < 0 else y, 1 - h), w, h])
    return box if ratio else aligned(box, size)


def resized(box, handle, dx, dy, ratio, size):
    l, t, w, h = box
    r, b = l + w, t + h
    min_w, min_h = map(minimum, size)
    if not ratio:
        if "l" in handle:
            l = min(max(l + dx, 0), r - min_w)
        if "r" in handle:
            r = max(min(r + dx, 1), l + min_w)
        if "t" in handle:
            t = min(max(t + dy, 0), b - min_h)
        if "b" in handle:
            b = max(min(b + dy, 1), t + min_h)
        return aligned(crop([l, t, r - l, b - t]), size)

    ratio = max(.001, ratio)
    min_w = max(min_w, min_h * ratio)
    fwd, down = "r" in handle, "b" in handle
    max_w, max_h = 1 - l if fwd else r, 1 - t if down else b
    width, height = w + (dx if fwd else -dx), h + (dy if down else -dy)
    if len(handle) == 2:
        proposed = width if abs(width - w) >= abs(height * ratio - w) else height * ratio
        width = constrain(proposed, min(max_w, max_h * ratio), min_w)
        height = width / ratio
        x, y = l if fwd else r - width, t if down else b - height
    elif handle in ("l", "r"):
        width = constrain(width, min(max_w, ratio), min_w)
        height = width / ratio
        x, y = l if fwd else r - width, constrain(t + (h - height) / 2, 1 - height)
    else:
        height = constrain(height, min(max_h, 1 / ratio), min_w / ratio)
        width = height * ratio
        x, y = constrain(l + (w - width) / 2, 1 - width), t if down else b - height
    return crop([x, y, width, height])

