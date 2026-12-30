"""Measure the original TakeKey dot and ring at the device pixel ratio of a Qt window.

All data and input surfaces are isolated. No recorder, physical input or camera.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

ROOT=Path(__file__).resolve().parents[1]
HERE=Path(__file__).resolve()


def radial(image,x,y,dpr,*,minimum=6.45,maximum=10.95):
    """Return the weighted centroids in pixels relative to a logical hit point."""
    import numpy as np
    from PySide6.QtGui import QImage
    image=image.convertToFormat(QImage.Format.Format_RGBA8888)
    red=np.frombuffer(image.constBits(),np.uint8).reshape(image.height(),image.width(),4)[:,:,0]
    left,top=round((x-12)*dpr),round((y-12)*dpr)
    width=round(24*dpr)
    red=red[top:top+width,left:left+width].astype(float)
    yy,xx=np.indices(red.shape,dtype=float)+.5
    xx+=left-x*dpr
    yy+=top-y*dpr
    distance=np.hypot(xx,yy)/dpr
    back=np.median(red[distance>=maximum+.5])
    front=np.median(red[distance<1.8])
    if abs(front-back)<10:
        raise ValueError((front,back,x,y))
    # Use only the measured blue plate under the artwork as the background.
    coverage=np.clip((red-back)/(front-back),0,1)
    return [[round(float(np.average(z[mask],weights=coverage[mask])),4) for z in (xx,yy)]
            for mask in (distance<minimum,(distance<maximum)&(distance>=minimum))]


def inline_pixels(image,button_left,centre_y,dpr,kind,dark):
    """Read the icon's actual colour coverage, excluding the adjacent label."""
    import numpy as np
    from PySide6.QtGui import QImage
    image=image.convertToFormat(QImage.Format.Format_RGBA8888)
    red=np.frombuffer(image.constBits(),np.uint8).reshape(image.height(),image.width(),4)[:,:,0]
    y=centre_y
    if kind in ("window","display"):
        # The complete group (dot, label and Ctrl+R / Enter) is centered.
        # Its leading edge depends on glyph advances. Locate the first solid
        # run horizontally and measure Y against the unchanged button center.
        start=round((button_left+4)*dpr)
        band=red[round((y-9)*dpr):round((y+9)*dpr),start:round((button_left+38)*dpr)]
        contrast=np.abs(band.astype(float)-np.median(band[:,:2]))
        columns=np.flatnonzero(contrast.max(axis=0)>35)
        run=np.split(columns,np.flatnonzero(np.diff(columns)>1)+1)[0]
        if not 6*dpr<=len(run)<=12*dpr:
            raise AssertionError((kind,"missing or malformed recording dot",len(run),dpr))
        x=(start+(run[0]+run[-1]+1)/2)/dpr
    else:
        x=button_left+{"welcome":24.5,"device":23.}[kind]
    radius={"window":6.8,"display":6.2,"device":7.6,"welcome":9.}[kind]
    left,top=round((x-radius)*dpr),round((y-radius)*dpr)
    a=red[top:round((y+radius)*dpr),left:round((x+radius)*dpr)].astype(float)
    yy,xx=np.indices(a.shape,dtype=float)+.5
    xx+=left-x*dpr
    yy+=top-y*dpr
    back=np.median([a[0,0],a[-1,0],a[0,-1],a[-1,-1]])
    front=a.min() if dark else a.max()
    if abs(front-back)<35:
        raise AssertionError((kind,front,back))
    weight=np.clip((a-back)/(front-back),0.,1.)
    mid=[np.average(z,weights=weight) for z in (xx,yy)]
    data={"dotY":round(float(mid[1]),4)}
    if kind in ("device","welcome"):
        inside=np.hypot(xx-mid[0],yy-mid[1]) < dpr*(4.85 if kind=="welcome" else 4.)
        data["inlineMismatchPx"]=[round(float(np.average(z[inside],weights=weight[inside])-
                            np.average(z[~inside],weights=weight[~inside])),4) for z in (xx,yy)]
    return data


def sample(folder,scale):
    os.environ.update(QT_QPA_PLATFORM="offscreen:configfile=take.json",QT_FONT_DPI="96",
                      DOGSC_TEST_OFFLINE="1",QT_SCALE_FACTOR=str(scale),
                      QT_LOGGING_RULES="qt.qpa.*=false;qt.multimedia.*=false")
    sys.path.insert(0,str(ROOT))
    import numpy as np
    from PySide6.QtCore import Qt,QSettings,QPoint,QEvent,QEventLoop,QTimer,QRect
    from PySide6.QtWidgets import QApplication
    from PySide6.QtTest import QTest
    from recorder import RecorderShell
    from recorder.widgets import Action
    from studio.theme import configure,font
    from capture.model import Device
    from recorder.geometry import Box,DisplayMapping
    from recorder.selection import Selector
    from recorder.device_picker import DevicePicker

    class SyntheticCamera:
        def __init__(self,*args,**kwargs):
            self.error=None
            self.runtime_format=(1280,720,30)
            self.available_resolutions=((1280,720),)
        def start(self): pass
        def stop(self): pass
        def frame(self): return np.full((180,320,3),25,np.uint8)

    def wait(ms):
        loop=QEventLoop()
        QTimer.singleShot(ms,loop.quit)
        loop.exec()

    result=[]
    folder.mkdir(parents=True,exist_ok=True)
    with tempfile.TemporaryDirectory() as tmp, patch.object(Path,"home",return_value=Path(tmp)):
        base=Path(tmp)
        config={"screens":[dict(name="Synthetic",x=0,y=0,width=round(1920*scale),
                                  height=round(1080*scale),logicalDpi=96,devicePixelRatio=1.)]}
        (base/"take.json").write_text(json.dumps(config))
        old=Path.cwd()
        os.chdir(tmp)
        try:
            app=QApplication([])
        finally:
            os.chdir(old)
        assert app.platformName()=="offscreen"
        app.setQuitOnLastWindowClosed(False)
        app.setApplicationName("DogSC")
        app.setStyle("Fusion")
        for dark in (False,True):
            theme="dark" if dark else "light"
            resources=ROOT.parent/"dogsc"/"Resources"
            settings=QSettings(str(base/(theme+".ini")),QSettings.IniFormat)
            settings.setFallbacksEnabled(False)
            for key,value in {"ui/language":"zh","ui/theme":theme,"ui/reduced_motion":False,
                              "recorder/introduced":True,"recorder/show_guide":False,
                              "recorder/camera":False,"recorder/microphone":False,
                              "updates/auto":False,"recorder/folder":tmp}.items():
                settings.setValue(key,value)
            configure(resources,"zh",theme)
            app.setFont(font(12))
            backend=SimpleNamespace(list_displays=list,list_windows=list,list_microphones=list,
                                    list_cameras=list, CameraPreview=SyntheticCamera,
                                    exclude_from_capture=lambda *_:False)
            shell=RecorderShell(settings,resources,base,recent=list,open_file=lambda *_:None,
                                completed=lambda *_:False,quit_app=lambda:None,app_settings=lambda *_:None,
                                backend=backend)
            assert not shell.hotkeys.available
            def capture(name,window,key,kind="key",pressed=False):
                assert window.isVisible() and key.isVisible(),name
                dpr=window.devicePixelRatioF()
                assert abs(dpr-scale)<1e-6
                image=window.grab().toImage()
                pos=key.mapTo(window,QPoint(0,0))
                x,y=pos.x()+key.width()/2,pos.y()+key.height()/2
                px,py=x*dpr,y*dpr
                hit=key.hitButton(key.rect().center())
                assert hit and not key.hitButton(QPoint(-1,key.height()//2))
                assert not key.hitButton(QPoint(key.width(),key.height()//2))
                area=window if not hasattr(window,"tools") else window.tools
                origin=area.mapTo(window,QPoint()) if area!=window else QPoint()
                region=QRect(round(origin.x()*scale),round(origin.y()*scale),
                             round(area.width()*scale),round(area.height()*scale))
                path=f"{theme}-{name}.png"
                assert image.copy(region).save(str(folder/path))
                row={"file":path,"dpi":scale,"kind":kind,"hit":bool(hit),"logicalHit":
                     [pos.x()-origin.x(),pos.y()-origin.y(),key.width(),key.height()],
                     "pixelCenter":[px-region.x(),py-region.y()],"enabled":key.isEnabled()}
                if kind=="key":
                    dot,ring=radial(image,x,y,scale,minimum=5.92 if pressed else 6.45)
                    row.update(dotOffsetPx=dot,ringOffsetPx=ring,
                               mismatchPx=[round(a-b,4) for a,b in zip(dot,ring)])
                elif kind in ("welcome","device","window","display"):
                    row.update(inline_pixels(image,pos.x(),y,dpr,kind,dark))
                result.append(row)
            def series(label,owner,key):
                app.sendEvent(key,QEvent(QEvent.Type.Leave))
                wait(30)
                capture(label,owner,key)
                key._hover=True
                key.update()
                wait(40)
                capture(label+"-hover",owner,key)
                QTest.mousePress(key,Qt.LeftButton,pos=key.rect().center())
                wait(200)
                assert key.isDown()
                capture(label+"-down",owner,key,pressed=True)
                # Release outside so neither camera nor display capture can start.
                QTest.mouseRelease(key,Qt.LeftButton,pos=QPoint(-8,-8))
                key._hover=False
                wait(190)
                assert not key.isDown() and shell.recorder is None
            try:
                shell.show_home()
                wait(300)
                capture("welcome",shell.home,shell.home.findChild(Action,"welcome.record"),"welcome")
                shell.show_bar()
                wait(480)
                b=shell.bar
                series("bar",b,b.ready)
                for mode in ("window","region","device","camera"):
                    shell.set_mode(mode)
                    wait(270)
                    capture("bar-"+mode,b,b.ready,"preview" if mode=="camera" else "key")
                shell.set_mode("display")
                wait(220)
                shell.hide_bar()
                logical=Box(0,0,1280,800)
                display=SimpleNamespace(id="display",name="DogSC",rect=logical.rect,refresh_rate=60)
                target=SimpleNamespace(id="test",name="Demo",app_name="DogSC",title="Demo",rect=(240,140,800,450))
                for mode in ("display","window","region"):
                    s=app.primaryScreen()
                    with patch("recorder.selection.pair_screens",return_value=[
                            (s,display,DisplayMapping(logical,logical))]):
                        picker=Selector(shell,mode,[display],[target],lambda *_:None,lambda:None)
                    try:
                        panel=picker.active
                        panel.setGeometry(0,0,1280,800)
                        picker.show()
                        if mode=="window":
                            picker.window=target
                            picker.locked=True
                        elif mode=="region":
                            picker.box=Box(240,140,800,450)
                        else:
                            picker.chosen_display=panel
                        picker.refresh()
                        wait(350)
                        for _ in range(20):
                            if panel.tools.shadow.amount>.99:
                                break
                            wait(30)
                        capture("selector-"+mode,panel,panel.tools.start,mode)
                    finally:
                        picker.dispose()
                shell.show_bar()
                shell.set_mode("device")
                shell.begin()
                wait(180)
                device=shell.popup
                assert isinstance(device,DevicePicker)
                device.update_devices([Device("synthetic","Test")])
                QTest.keyClick(device,Qt.Key_Down)
                wait(140)
                capture("device",device,device.start,"device")
                device.close()
                shell.camera_studio()
                wait(320)
                camera=shell.studio
                assert not camera.ready
                capture("camera-disabled",camera,camera.record)
                shell.leave_studio()
                backend.list_cameras=lambda:[Device("sample","Simulated")]
                shell.camera_studio()
                wait(480)
                camera=shell.studio
                assert camera.ready
                series("camera",camera,camera.record)
                shell.leave_studio()
            finally:
                shell.shutdown()
                wait(50)
    (folder/"centres.json").write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding="utf-8")


class TakeAlignment(unittest.TestCase):
    def test_100_125_150_including_pressed_and_disabled(self):
        with tempfile.TemporaryDirectory() as tmp:
            for scale in (1.,1.25,1.5):
                path=Path(tmp)/str(scale)
                subprocess.run([sys.executable,"-I","-B","-X","utf8",str(HERE),"--sample",
                                str(path),str(scale)],timeout=80,check=True)
                rows=json.loads((path/"centres.json").read_text("utf-8"))
                self.assertEqual(len(rows),32)
                for row in rows:
                    with self.subTest(file=row["file"],scale=scale):
                        self.assertTrue(row["hit"])
                        if row["kind"]=="key":
                            self.assertEqual(row["logicalHit"][2:],[44,44])
                            self.assertLess(max(map(abs,row["mismatchPx"])),.13,row)
                            self.assertLess(max(map(abs,row["dotOffsetPx"])),.12,row)
                        if "dotY" in row:
                            self.assertLess(abs(row["dotY"]),.56,row)
                        if "inlineMismatchPx" in row:
                            self.assertLess(max(map(abs,row["inlineMismatchPx"])),.21,row)


if __name__=="__main__":
    if len(sys.argv)==4 and sys.argv[1]=="--sample":
        sample(Path(sys.argv[2]).resolve(),float(sys.argv[3]))
    else:
        unittest.main()

