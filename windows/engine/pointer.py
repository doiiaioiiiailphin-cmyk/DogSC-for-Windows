"""Recorded-pointer IO and composition using the upstream Swift PointerTrack."""
from __future__ import annotations
import json
import math
from array import array
from pathlib import Path

import numpy as np
from . import cursor_art
from .native_core import NativePointer
from .recorded_cursor import RecordedCursors
from .errors import EngineError
from .media import local_file


class PointerTrack:
    def __init__(self, path: str | Path):
        raw = array("d")
        images = array("d")
        self.cursors = RecordedCursors()
        symbols, names = {}, []
        try:
            with local_file(path).open("r", encoding="utf-8-sig") as events:
                for line_number, line in enumerate(events, 1):
                    if not line.strip():
                        continue
                    event = json.loads(line)
                    if event.get("keyboardActivity"):
                        continue
                    where = event.get("location", event)
                    t, x, y = float(event["time"]), float(where["x"]), float(where["y"])
                    if not all(map(math.isfinite, (t, x, y))):
                        continue
                    kind = event.get("kind")
                    click = 1 if kind in ("leftClick", "click", "down") else 2 if kind=="rightClick" else 0
                    asset = str(event.get("cursorAssetID") or "")
                    if asset not in symbols:
                        symbols[asset] = len(names)
                        names.append(asset)
                    raw.extend((t, x, y, click, symbols[asset], int(bool(event.get("isDragging")))))
                    images.extend(self.cursors.event(event))
        except (KeyError, ValueError, OSError, TypeError, AttributeError) as exc:
            raise EngineError(f"无法读取指针轨道 {path}，第 {locals().get('line_number', 1)} 行：{exc}") from exc
        rows = np.asarray(raw).reshape(-1,6)
        self.images = np.asarray(images).reshape(-1, 2)
        if len(rows)>1 and np.any(rows[1:,0]<rows[:-1,0]):
            order = np.argsort(rows[:,0],kind="stable")
            rows = rows[order]
            self.images = self.images[order]
        self.times,self.x,self.y = rows[:,0],rows[:,1],rows[:,2]
        self.shape_changes = None
        if len(rows) and any(cursor.steps for cursor in self.cursors.sprites.values()):
            self.shape_changes = np.flatnonzero(np.r_[True, np.diff(self.images[:,0]) != 0])
        self.ids = rows[:,4].astype(np.int32)
        self.assets = names
        self.clicks = np.flatnonzero(rows[:,3])
        self.click_times = self.times[self.clicks]
        self.model = NativePointer(rows,names) if len(rows) else None

    def position(self, stamp, strength):
        if self.model:
            result = self.model.evaluate(stamp,strength)
            if result:
                return result[:2]
        return None

    def paint(self, painter, layout, pose, style, stamp, fps=30):
        if style["cursor"]=="none" or not self.model:
            return
        sample=self.model.evaluate(stamp,style)
        if len(sample)<10:
            return
        idx=int(sample[7])
        recorded=self.assets[idx] if 0<=idx<len(self.assets) else None
        if recorded == "system.hidden":
            return
        shape=cursor_art.resolve(style["cursor"],recorded)
        if shape is None:
            return
        if self.cursors.sprites and style["cursor"] in ("system", "automatic", "system.automatic"):
            i = max(0, self.times.searchsorted(stamp, side="right") - 1)
            key, span = self.images[i]
            elapsed = 0.
            if self.shape_changes is not None:
                start = self.shape_changes[self.shape_changes.searchsorted(i, side="right") - 1]
                elapsed = stamp - self.times[start]
            shape = self.cursors.resolve(int(key), float(span), layout, shape,
                                         elapsed=elapsed, size=style["cursor_size"])
        local=layout.source.map(sample[8],sample[9])
        if not all(0<=v<=1 for v in local):
            return
        center=pose.project(*local)
        vx=sample[5]*pose.rect.width()/max(1e-6,layout.source.w*layout.source.cover.width())
        vy=sample[6]*pose.rect.height()/max(1e-6,layout.source.h*layout.source.cover.height())
        if not pose.projection.isIdentity() and (vx or vy):
            direction=pose.project(local[0]+vx/pose.rect.width(),local[1]+vy/pose.rect.height())-center
            a=math.atan2(direction.y(),direction.x())
            distance=math.hypot(vx,vy)
            vx,vy=math.cos(a)*distance,math.sin(a)*distance
        painter.save()
        try:
            cursor_art.render(painter,center,shape,style,sample,min(layout.width,layout.height),(vx,vy),fps)
        finally:
            painter.restore()
