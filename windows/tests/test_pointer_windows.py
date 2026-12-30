"""Windows cursor capture to edited and exported frames. Only synthetic movements."""
from __future__ import annotations

import base64
import ctypes as c
from io import StringIO
import json
import os
from pathlib import Path
import sys
import tempfile
import time
import unittest
from unittest.mock import patch
import zlib

os.environ.setdefault('QT_QPA_PLATFORM','offscreen')
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
sys.path.insert(0,str(Path(__file__).resolve().parent))

import av
import numpy as np
from PySide6.QtWidgets import QApplication

from capture import devices, _pointer, recording, CaptureConfig, Device, Recorder
from capture._cursor_image import CursorImages, RecordedShape, read_cursor
from engine import DEFAULT_STYLE, Renderer, export_video
from engine.geometry import Layout
from engine.native_core import pointer_layout
from engine.pointer import PointerTrack
from engine.recorded_cursor import RecordedCursors
from studio import storage
from studio.document import project_for_render
from test_capture_session import Pattern
from test_engine_layers import write_image
from test_engine_video import document


def image(width=18, height=26, hotspot=(2,6), color=(251,55,42,255)):
    pixels=np.full((height,width,4),color,np.uint8)
    return dict(width=width,height=height,x=hotspot[0],y=hotspot[1],
                bgra=base64.b64encode(zlib.compress(pixels.tobytes())).decode('ascii'))


class MouseFeed:
    """Exercise the native polling contract without a live mouse or real clicks."""
    def __init__(self):
        self.arrow=devices.user.LoadCursorW(None,32512)
        self.beam=devices.user.LoadCursorW(None,32513)
        self.hand=devices.user.LoadCursorW(None,32649)
        self.n=0
        self.failures=0
        self.owner=88

    def sample(self,ptr):
        info=c.cast(ptr,c.POINTER(_pointer._Info)).contents
        if info.size != c.sizeof(info):
            self.failures+=1
            return False
        self.n+=1
        info.size=0
        info.flags=1
        info.pos.x=-320+40+(self.n%60)*4
        info.pos.y=80
        info.cursor=(self.arrow,self.beam,self.hand)[(self.n//10)%3]
        return True

    def button(self,button):
        return -32768 if ((button==1 and self.n in (5,6)) or (button==2 and self.n==13)) else 0

    def install(self):
        return patch.multiple(devices.user, GetCursorInfo=self.sample,
            WindowFromPoint=lambda pt:self.owner,GetAncestor=lambda hwnd,kind:hwnd,
            GetAsyncKeyState=self.button)


@unittest.skipUnless(os.name=='nt','Windows')
class RecordedPointerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app=QApplication.instance() or QApplication([])

    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root=Path(self.temp.name)

    def test_win32_sample_size_reset_every_poll(self):
        mouse=_pointer._Mouse(None)
        feed=MouseFeed()
        log=_pointer.PointerLog(StringIO())
        with feed.install(),patch.object(devices,'_pid',return_value=88):
            for k in range(120):
                state=mouse.read((-320,0,320,180),(320,180))
                log.push(k/120,state,mouse.sprite)
        events=list(map(json.loads,log.file.getvalue().splitlines()))
        self.assertEqual(feed.failures,0)
        self.assertEqual(len(events),120)
        self.assertEqual(len({r["location"]["x"] for r in events}),60)
        self.assertEqual(sum("windowsImage" in r for r in events),3)
        self.assertEqual({r["cursorAssetID"] for r in events},
                         {"system.ibeam","system.arrow","system.pointing-hand"})
        self.assertEqual(events[4]['kind'],'leftClick')
        self.assertTrue(events[5]['isDragging'])
        self.assertEqual(events[12]['kind'],'rightClick')

    def test_out_of_scope_does_not_copy_images(self):
        mouse=_pointer._Mouse(45)
        feed=MouseFeed()
        with feed.install(),patch.object(devices,"window_rect",return_value=(-320,0,320,180)):
            for _ in range(25):
                self.assertIsNone(mouse.read((-320,0,320,180),(320,180)))
            self.assertIsNone(mouse.sprite)
            self.assertFalse(mouse.images.handles)
            feed.owner=45
            with patch.object(devices,'_pid',return_value=os.getpid()):
                self.assertIsNone(mouse.read((-320,0,320,180),(320,180)))
            self.assertFalse(mouse.images.handles)

    def test_resume_outside_capture_hides_cursor_and_resets_buttons(self):
        log=_pointer.PointerLog(StringIO())
        log.push(0.,((.3,.5),'system.arrow',False,False))
        log.push(.3,None,resumed=True)
        log.push(.5,None)
        log.push(.6,((.6,.5),'system.arrow',False,False))
        log.push(.7,((.6,.5),'system.arrow',True,False),resumed=True)
        events=list(map(json.loads,log.file.getvalue().splitlines()))
        self.assertEqual(len(events),4)
        self.assertEqual(events[1]['cursorAssetID'],'system.hidden')
        self.assertEqual(events[1]['location'],events[0]['location'])
        self.assertTrue(events[-1]['isDragging'])
        self.assertEqual(events[-1]['kind'],'move')

    def test_hide_pointer_setting_keeps_editable_desktop_data_only(self):
        from types import SimpleNamespace
        from PySide6.QtCore import QSettings
        from recorder.state import Preferences
        from studio import scene_store
        from capture import CaptureResult
        settings=QSettings(str(self.root/'input.ini'),QSettings.Format.IniFormat)
        prefs=Preferences(settings,self.root)
        profile=dict(name='Test',id='profile',version=2,ratio='适应',
                     style=dict(cursor='none',cursor_size=3.,cursor_hidden_style='system.ibeam'))
        scene_store.store(settings,[profile])
        scene_store.set_default(settings,profile['id'])
        self.assertFalse(prefs.get("pointer"))
        prefs.set('pointer',True)
        self.assertTrue(settings.value("recorder/pointer",False,type=bool))
        prefs.set('pointer',False)
        self.assertFalse(settings.contains('recorder/pointer'))
        settings.setValue('editor/cursor_theme','dogsc.ink.coral')
        for mode in ('display','region','window','camera','device'):
            options=prefs.capture_options(SimpleNamespace(mode=mode,target_id="1",region=None))
            if mode in ('camera','device'):
                self.assertFalse(options["cursor"])
                self.assertIsNone(options["cursor_visible"])
            else:
                self.assertTrue(options["cursor"])
                self.assertFalse(options["cursor_visible"])
        root=self.root/'切换光标.dogscproject'
        (root/'media').mkdir(parents=True)
        (root/'events').mkdir()
        screen=root/'media'/'screen-0001.mp4'
        from test_engine_video import make_video
        make_video(screen)
        pointer=root/'events'/'pointer.jsonl'
        with pointer.open('w',encoding='utf8') as f:
            _pointer.PointerLog(f).push(0.,((.5,.5),'system.arrow',False,False))
        take=CaptureResult(screen,2.,320,180,24,pointer=pointer,source_kind='display',cursor_visible=False)
        result=storage.capture_project(take,[],auto=False,settings=settings)
        doc,_,_=storage.load(result)
        self.assertEqual(doc['style']['cursor'],'none')
        self.assertEqual(doc['style']['cursor_hidden_style'],'dogsc.ink.coral')
        self.assertEqual(doc['style']['cursor_size'],1.3)
        self.assertEqual(len(PointerTrack(doc['clips'][0]['pointer']).times),1)

    def test_bitmap_and_hotspot_match_native_resource(self):
        _pointer._Mouse(None)
        cache=CursorImages()
        for cursor in (32512,32513,32515,32642,32648,32649):
            handle=devices.user.LoadCursorW(None,cursor)
            shape=cache.get(handle)
            self.assertIsNotNone(shape)
            self.assertIs(cache.get(handle),shape)
            w,h,x,y,data=read_cursor(handle)
            self.assertEqual(zlib.decompress(base64.b64decode(shape.image["bgra"])),data)
            self.assertEqual(tuple(shape.image[k] for k in ('width','height','x','y')),(w,h,x,y))

    def test_bad_cursor_only_falls_back_without_losing_the_track(self):
        good=image()
        for bad in [dict(good,width=99999),dict(good,x=-10),dict(good,bgra='//??'),
                    dict(good,height=1),dict(good,bgra=base64.b64encode(zlib.compress(b'0'*30000)).decode())]:
            r=RecordedCursors()
            r.event(dict(windowsCursor=0,windowsHeight=1080,windowsImage=bad))
            self.assertFalse(r.sprites)
        self.assertEqual(RecordedCursors().event(dict(windowsCursor=True,windowsHeight=-1)),(-1,0.))

    def test_logical_cursor_size_uses_native_artwork_and_ani_clock(self):
        source=image(32,32,(2,2))
        blue=image(48,48,(3,3),(255,0,0,255))
        red=image(96,96,(7,6),(0,0,255,255))
        green=image(96,96,(7,6),(0,255,0,255))
        source.update(displayHeight=48,frames=[[blue,red],[green]],steps=[[0,3],[1,6]])
        repo=RecordedCursors()
        key,span=repo.event(dict(windowsCursor=0,windowsHeight=1080,windowsImage=source))
        layout=Layout.create(1920,1080,{},DEFAULT_STYLE|dict(padding=0),1920,1080)
        def rendered(size,elapsed):
            shape=repo.resolve(key,span,layout,dict(rgb=0),size=size,elapsed=elapsed)
            geometry=pointer_layout(1080,size,(*shape['hotspot'],*shape['size'],shape['reference']))
            return geometry[:4],shape["image"].pixelColor(5,5).name()
        (bounds,color)=rendered(1.3,0.)
        np.testing.assert_allclose(bounds,[-3,-3,48,48])
        self.assertEqual(color,"#0000ff")
        bounds,color=rendered(2.6,0.)
        np.testing.assert_allclose(bounds,[-7,-6,96,96])
        self.assertEqual(color,"#ff0000")
        self.assertEqual(rendered(2.6,.05)[1],"#00ff00")
        self.assertEqual(rendered(2.6,.15)[1],"#ff0000")

    def test_unknown_and_reused_handles_and_bad_extra_data(self):
        cache=CursorImages()
        first=(32,32,2,3,bytes([12,23,34,255])*1024)
        second=(32,32,5,6,bytes([20,45,90,255])*1024)
        with patch.object(cache.theme,"lookup",return_value=(None,0)), \
                patch("capture._cursor_image.read_cursor",side_effect=[first,second,second]), \
                patch("capture._cursor_image.monotonic",side_effect=[0.,.55,1.1]):
            a,b,c_=[cache.get(777) for _ in range(3)]
        self.assertNotEqual(a.index,b.index)
        self.assertIs(b,c_)
        self.assertNotIn('displayHeight',b.image)
        bad=dict(b.image,frames=[[image()]],steps=[[99,0]],displayHeight=-1)
        repo=RecordedCursors()
        repo.event(dict(windowsCursor=0,windowsHeight=1080,windowsImage=bad))
        self.assertEqual(repo.sprites[0].height,32)
        self.assertFalse(repo.sprites[0].frames)

    def test_recorded_scale_at_normal_and_half_resolution(self):
        for scale in (1,.5,1.5):
            repo=RecordedCursors()
            key,span=repo.event(dict(windowsCursor=0,windowsHeight=1440,windowsImage=image()))
            layout=Layout.create(2560,1440,{},DEFAULT_STYLE|dict(padding=0),int(2560*scale),int(1440*scale))
            shape=repo.resolve(key,span,layout,dict(rgb=0))
            metrics=(*shape['hotspot'],*shape['size'],shape['reference'])
            geometry=pointer_layout(layout.height,1.3,metrics)
            np.testing.assert_allclose(geometry[:4],np.array([-2,-6,18,26])*scale,atol=1.e-6)
            enlarged=pointer_layout(layout.height,2.6,metrics)
            np.testing.assert_allclose(enlarged[:4],np.array([-2,-6,18,26])*scale*2,atol=1.e-6)

    def test_frame_location_hidden_state_and_export(self):
        plate=write_image(self.root/'合成.png',np.full((180,320,3),125,np.uint8))
        project=document(plate)
        path=self.root/'pointer.jsonl'
        glyph=RecordedShape(0,image())
        with path.open('w',encoding='utf8') as f:
            log=_pointer.PointerLog(f)
            for t,loc in [(0,.25),(.1,.25),(.4,.75),(.5,.75),(.8,None),(1.0,.5)]:
                log.push(t,((loc,.5),'system.arrow',False,False) if loc else None,(glyph,180) if loc else None)
        project["style"].update(cursor='system',cursor_size=1.3,cursor_smoothing=0.,
                                cursor_tilt=0.,cursor_press=False,click="none")
        project["clips"][0]["pointer"]=str(path)
        def bounds(frame):
            yy,xx=np.nonzero(frame[:,:,0].astype(float)-frame[:,:,2]>75)
            return [int(xx.min()),int(yy.min()),int(xx.max()+1),int(yy.max()+1)]
        with Renderer(project) as renderer:
            self.assertEqual(bounds(renderer.render(0.,320,180)),[78,84,96,110])
            self.assertEqual(bounds(renderer.render(.6,320,180)),[238,84,256,110])
            self.assertEqual(bounds(renderer.render(1.1,320,180)),[158,84,176,110])
            for mode in ('system','dot','dogsc.ink.coral'):
                project['style']['cursor']=mode
                self.assertLess(renderer.render(.95,320,180).std(),1.)
        project['style']['cursor']='system'
        output=self.root/'导出.mp4'
        export_video(project,output,width=320,height=180,codec='h264',fps=30,quality='high',end=1.3)
        with av.open(str(output)) as movie:
            frames=[f.to_ndarray(format='bgr24') for f in movie.decode(video=0)]
        self.assertEqual(len(frames),39)
        np.testing.assert_allclose(bounds(frames[1]),[78,84,96,110],atol=1.)
        np.testing.assert_allclose(bounds(frames[18]),[238,84,256,110],atol=1.)
        self.assertLess(frames[28].std(),2.)
        np.testing.assert_allclose(bounds(frames[34]),[158,84,176,110],atol=1.)

    def test_native_sampler_to_record_save_reopen_and_render(self):
        mouse=_pointer._Mouse(None)
        feed=MouseFeed()
        folder=self.root/'录制.dogscproject'
        display=Device("15","Test",(-320,0,320,180),pid=88)
        with (patch.object(recording,'VideoInput',Pattern),
              patch.object(recording,'resolve_desktop',return_value=(display,(0,0,0,0))),
              patch.object(recording,'verify_display',return_value=True),
              patch.object(devices,'_pid',return_value=88),
              patch.object(_pointer,'_Mouse',return_value=mouse),feed.install()):
            recorder=Recorder(CaptureConfig(folder,cursor=True,system_audio=False,fps=60))
            recorder.start()
            try:
                time.sleep(.43)
                recorder.pause()
                time.sleep(.06)
                recorder.resume()
                time.sleep(.4)
            finally:
                result=recorder.stop()
        self.assertFalse(recorder.error)
        self.assertEqual(feed.failures,0)
        path=storage.capture_project(result,[],auto=False)
        restored,_,_=storage.load(path)
        self.assertTrue(restored['clips'][0]['pointer'])
        track=PointerTrack(restored['clips'][0]['pointer'])
        self.assertGreater(len(track.times),20)
        self.assertGreater(len(track.cursors.sprites),1)
        self.assertGreater(len(track.clicks),0)
        self.assertGreater(np.ptp(track.x),.15)
        data=project_for_render(restored)
        with Renderer(data) as renderer:
            a=renderer.render(.1,320,180)
            b=renderer.render(.35,320,180)
            self.assertGreater(np.count_nonzero(a!=b),20)

if __name__ == '__main__':
    unittest.main()
