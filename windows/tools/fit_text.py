"""Evaluate Windows UI faces against verified SwiftUI runs.

A fit records a font family, weight, optical size and scale, never a bitmap.
Each sample uses the release's measured advance, baseline and foreground.
The two palettes and widths reserved for validation are scored separately.
"""
from __future__ import annotations
import json, sqlite3, os, sys, math
from collections import defaultdict
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
os.environ.setdefault("QT_QPA_PLATFORM","offscreen")
import numpy as np
from PySide6.QtGui import QFont,QColor,QFontDatabase,QFontMetricsF,QPainter,QImage
from PySide6.QtCore import QPointF
from PySide6.QtWidgets import QApplication
from mac_controls import ROOT, BASE, AUDIT, DEST
sys.path.insert(0,str(ROOT))
from ui_fonts import register_fonts, CJK_FAMILY


@dataclass
class Record:
    family: str
    size: float
    weight: int
    parts: list
    top: float
    offset: float
    background: list
    label: list
    native: np.ndarray
    validation: bool


def as_array(image):
    h,w=image.height(),image.width()
    if image.isNull():raise ValueError("Empty image")
    return np.frombuffer(image.constBits(),np.uint8).reshape(h,w,4)[:,:,:3].copy()


@lru_cache(maxsize=24)
def reference(file):
    return as_array(QImage(str(BASE/file)).convertToFormat(QImage.Format.Format_RGB32))


def labels(db):
    # Stable stock labels only. Assistant weight definitions come from
    # Agent/EditorAIInspector.swift: turn header, hint, context and choices.
    viewed=set()
    rows=db.execute("""SELECT png,theme,language,state,font,extra FROM shots s JOIN controls c
            ON c.capture=s.id WHERE s.scene='AssistantViews' AND c.font IS NOT NULL
            AND s.status='ok' ORDER BY png,c.seq""")
    for png,theme,lang,state,font,extra in rows:
        meta=json.loads(extra)
        if not meta.get("samePNG") or not meta.get("lineText") or meta.get("hidden"):continue
        line=meta["line"]
        name=meta["lineText"]
        key=(lang,theme,name)
        if key in viewed or line["truncated"] or "/" in name:continue
        x,y,w,h=meta["lineBox"]
        size=round(json.loads(font)["points"],4)
        if not w or size not in (12.5,13,17):continue
        if size==13 and x not in (14,40) and not name.startswith("Sonnet"):continue
        if size==13:
            weight=400 if name.startswith("Sonnet") else (600 if x==14 else 500)
        else:
            weight=600 if size==17 else 400
        # Do not fit text hidden under the composer in a clipped ScrollView.
        a=reference(png)
        left,top=math.floor(x),math.floor(y)
        bottom,right=math.ceil(y+h),math.ceil(x+w)
        if left<0 or top<0 or bottom>a.shape[0] or right>a.shape[1]:continue
        if "empty" in state and y+h>a.shape[0]-104 and not name.startswith("Sonnet"):continue
        target=a[top:bottom,left:right].copy()
        if not target.size:continue
        bg=np.median(target.reshape(-1,3),axis=0)
        # Only uniformly backed native text belongs in a run calibration.
        if not name.startswith("Sonnet"):bg=np.full(3,20 if theme=="dark" else 252)
        color=np.round(np.array(meta["textRGBA"][:3][::-1])*255)
        if np.abs(color-bg).mean()<25:continue
        if np.abs(target-bg).max()<15:continue
        viewed.add(key)
        if lang=="en" and len(line.get("words",[]))>1:
            parts=[(entry["label"],entry["box"][0]-left,entry["box"][2]) for entry in line["words"]]
        else:
            if lang!="en":
                name=name.replace(",","，").replace("?","？")
            parts=[(name,x-left,w)]
        yield Record(lang,size,weight,parts,line['baseline'][1]-top,x-left,bg.astype(int).tolist(),
                     color.astype(int).tolist(),target,theme=="dark")


@lru_cache(maxsize=4096)
def font_at(family,size,weight,opsz):
    face=QFont()
    face.setFamilies([family,"Segoe UI",CJK_FAMILY,"Microsoft YaHei UI","Segoe UI Symbol"])
    face.setPixelSize(round(4*size))
    face.setHintingPreference(QFont.HintingPreference.PreferNoHinting)
    if family=="Segoe UI Variable":
        face.setVariableAxis(QFont.Tag("wght"),weight)
        face.setVariableAxis(QFont.Tag("opsz"),opsz)
    else:
        face.setWeight(QFont.Weight(weight))
    return face,QFontMetricsF(face)


def draw(sample,face,metrics,scale):
    h,w=sample.native.shape[:2]
    result=QImage(w,h,QImage.Format.Format_RGB32)
    result.fill(QColor(*sample.background[::-1]))
    with QPainter(result) as p:
        p.setRenderHint(QPainter.RenderHint.TextAntialiasing)
        p.setFont(face)
        p.setPen(QColor(*sample.label[::-1]))
        for text,x,width in sample.parts:
            natural=metrics.horizontalAdvance(text)
            if natural<=0:continue
            p.save()
            p.translate(x,sample.top)
            p.scale(width/natural,scale)
            p.drawText(QPointF(0,0),text)
            p.restore()
    return as_array(result)


def score(samples, family, weight, opsz, stretch):
    face,metrics=font_at(family,samples[0].size,weight,opsz)
    totals=np.zeros((2,4))
    for row in samples:
        target=row.native.astype(np.float32)
        win=draw(row,face,metrics,row.size*stretch/face.pixelSize()).astype(np.float32)
        bg=np.float32(row.background)
        totals[int(row.validation)]+=[np.abs(target-win).sum(),target.size,
                                      np.abs(target-bg).sum(),np.abs(win-bg).sum()]
    def error(values):
        delta,points,ref,mass=values
        return [round(float(delta/max(1,points)),4),round(float(mass/max(1,ref)),5)]
    return [error(v) for v in totals]


def candidates(lang):
    if lang=="en":
        for step in (8,12,16,22,32):
            for weight in range(350,721,25):
                yield "Segoe UI Variable", weight, step
        for family in ("Segoe UI","Arial","Tahoma","Calibri"):
            for weight in (400,600,700):
                yield family,weight,0
    else:
        for family in (CJK_FAMILY,"Microsoft YaHei UI","Segoe UI"):
            for weight in (400,500,600,700):
                yield family,weight,0


def fit():
    app=QApplication.instance() or QApplication([])
    register_fonts(ROOT.parent/"dogsc"/"Resources")
    for file in ("SegUIVar","segoeui","seguisb","segoeuib","seguisym","msyh","msyhbd",
                 "arial","arialbd","tahoma","tahomabd","calibri","calibrib"):
        folder=Path(os.environ["SystemRoot"])/"Fonts"
        QFontDatabase.addApplicationFont(str(folder/(file+(".ttc" if file.startswith("msyh") else ".ttf"))))
    groups=defaultdict(list)
    with sqlite3.connect(DEST/"控件参数.sqlite3") as db:
        for row in labels(db):
            groups[row.family,row.size,row.weight].append(row)
    output={}
    for (lang,size,weight),samples in sorted(groups.items()):
        key=f"{lang}/{size:g}/{weight}"
        scores=[]
        for name,w,opsz in candidates(lang):
            for scale in (.94,.97,1,1.03,1.06,1.09):
                a,b=score(samples,name,w,opsz,scale)
                cost=a[0]+8*abs(1-a[1])
                scores.append(dict(family=name,w=w,opsz=opsz,height=scale,
                                   train=a,validation=b,loss=round(cost,5)))
        scores.sort(key=lambda v:v["loss"])
        old=score(samples,"Segoe UI",weight,0,1)
        output[key]=dict(count=len(samples),previous=old,lowest=scores[:8])
        print(key,len(samples),old,scores[0],flush=True)
    (AUDIT/"text-fit.json").write_text(json.dumps(output,ensure_ascii=False,indent=2),encoding="utf-8")


if __name__=="__main__":
    fit()
