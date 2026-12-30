"""Drive a generated capture through the real editor, native v28 graph and MP4 delivery."""
from __future__ import annotations

from collections import Counter
from copy import deepcopy
import hashlib
import json
from pathlib import Path
import tempfile
import unittest
import wave
from unittest.mock import patch

import av
import numpy as np
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest

from test_studio import Host,app,project,until
from test_storage import make_video
from capture import CaptureResult
from engine import Renderer, export_video
from formats import load_mac
from studio import storage
from studio.export_ui import ExportDialog
from studio.document import project_for_render


def checksum(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def read_audio(path):
    with av.open(str(path)) as source:
        stream=source.streams.audio[0]
        pcm=av.AudioResampler(format="fltp",layout="mono",rate=48000)
        samples=[x.to_ndarray().reshape(-1) for f in source.decode(stream) for x in pcm.resample(f)]
        samples.extend(x.to_ndarray().reshape(-1) for x in pcm.resample(None))
        return np.concatenate(samples)


@unittest.skipUnless(app.platformName()=="offscreen","Requires isolated Qt test platform")
class EditDeliveryTests(unittest.TestCase):
    def setUp(self):
        self.metrics={}
        temp=tempfile.TemporaryDirectory(prefix="dogsc-delivery-")
        self.addCleanup(temp.cleanup)
        root=self.root=Path(temp.name)
        self.source=project(root)  # Generated 30 fps video, a 375 Hz test tone and synthetic pointer events.
        self.insert=root/"补充素材.mp4"
        make_video(self.insert,320,180,1,30)
        self.captions=root/"字幕.srt"
        self.captions.write_text("1\n00:00:00,300 --> 00:00:01,700\n第一段\nFirst\n\n"
                                 "2\n00:00:03,250 --> 00:00:04,425\n第二段\nSecond\n",encoding="utf8")
        self.originals={p:checksum(p) for p in (self.source.screen,self.source.system_audio,self.source.pointer,
                                                self.insert,self.captions)}
        path=storage.capture_project(self.source,[.45,3.75],False,loudness=False)
        host=self.host=Host(app,root/"prefs",root/"clips")
        for k,v in {"recorder/introduced":True,"recorder/show_guide":False,
                    "onboarding.tour.editor.completed":True,
                    "onboarding.editor.exportPreferences.v1.seen":True,
                    "edit/autosave":False,"ui/theme":"light","ui/language":"zh","cache/enabled":False,
                    "export/sound":False,"export/hardware":False,"export/directory":str(root),
                    "export/side":0,"export/fps":60,"export/codec":"h264"}.items():
            host.settings.setValue(k,v)
        host.start(path)
        self.w=host.editor
        self.addCleanup(self.close_editor)
        self.w.monitor.output.setMuted(True)
        self.w.resize(1200,760)
        self.assertTrue(until(lambda:not self.w.monitor.canvas.frame.isNull()))

    def close_editor(self):
        self.w._force=True
        self.host.quit_app()
        QTest.qWait(300)

    def test_import_clip_overlay_captions_movement_and_full_delivery(self):
        w=self.w
        doc=w.doc
        w._add_media(self.insert,2.,"screen")
        self.assertEqual([c["duration"] for c in doc.data["clips"]],[2.,1.,3.])
        w.invoke("undo")
        self.assertEqual(len(doc.data["clips"]),1)
        w.invoke("redo")
        self.assertEqual([m["start"] for m in doc.data["markers"]],[.45,4.75])
        w._add_media(self.insert,.1,"sticker",(.1,.75))
        w._add_media(self.captions,0.,"")
        self.assertIsNotNone(w.inspector.place_movement("hold",3.2,4.3))
        with patch("studio.operations.alerts",side_effect=lambda parent,title,error:self.fail(str(error))):
            self.assertTrue(w.save_project())
        self.assertFalse(doc.dirty)
        loaded,origin,notice=storage.load(w.origin)
        self.assertEqual((origin,notice),(w.origin,[]))
        self.assertEqual(loaded,doc.data)
        data=json.loads(w.origin.read_bytes())
        self.assertEqual(data["version"],28)
        self.assertNotIn(str(self.root),json.dumps(data,ensure_ascii=False).replace("\\\\","\\"))
        for k in ("dogscWindows","edit","upstream"):
            data.pop(k,None)
        native,notice=load_mac(w.origin,data)
        compat,other=storage.import_mac(deepcopy(data),w.origin.parent)
        self.assertEqual((notice,other),([],[]))
        for graph in (loaded,native,compat):
            self.assertAlmostEqual(graph["duration"],6.)
            self.assertEqual([c["start"] for c in graph["clips"]],[0.,2.,3.])
            self.assertEqual([m["start"] for m in graph["markers"]],[.45,4.75])
            self.assertEqual(Counter(e["type"] for e in graph["effects"] if e["type"]!="audio"),
                             dict(video=1,subtitle=2,zoom=1))
            # A standalone Windows playback WAV becomes timed audioClips in v28.
            audio=sorted((e for e in graph["effects"] if e["type"]=="audio"),key=lambda e:e["start"])
            self.assertEqual([(e["start"],e["duration"]) for e in audio],
                             [] if graph is loaded else [(0.,2.),(3.,3.)])
            cues=sorted((e for e in graph["effects"] if e["type"]=="subtitle"),key=lambda e:e["start"])
            self.assertEqual([c["text"] for c in cues],["第一段\nFirst","第二段\nSecond"])
            self.assertAlmostEqual(next(e for e in graph["effects"] if e["type"]=="video")["duration"],.65)
        dest=self.root/"已剪辑.mp4"
        dialog=ExportDialog(w,w.render_doc(),self.host.settings)
        try:
            dialog.target.setText(str(dest))
            dialog.show()
            QTest.mouseClick(dialog.go,Qt.MouseButton.LeftButton)
            self.assertTrue(until(lambda:dialog.task is None,90))
            self.assertEqual(dialog.out,dest,dialog.feedback.text())
        finally:
            dialog.reject()
        self.assert_movie(loaded,native,dest)
        self.assertEqual({p:checksum(p) for p in self.originals},self.originals)

    def media_drop(self,path,key,at,span=None,*,accept=True,layer=None,title=None):
        from PySide6.QtCore import QMimeData,QPointF,QUrl
        from PySide6.QtGui import QDragEnterEvent,QDragMoveEvent,QDropEvent
        from studio.title_library import TITLE_MIME
        w=self.w
        tl=w.timeline
        tl.snapping=False
        QTest.qWait(160)
        def target():
            row=next(r for (k,r),entry in zip(tl.track_rects,tl._projected)
                     if k==key and (layer is None or entry.layer==layer))
            return QPointF(tl.x(at),row.center().y())
        mime=QMimeData()
        sender=None
        if title:
            sender=title
            mime.setData(TITLE_MIME,b"fixture")
        else:
            mime.setUrls([QUrl.fromLocalFile(str(path))])
            if span is not None:
                sender=w.library.media
                sender.spans[str(path)]=span
        class Move(QDragMoveEvent):
            def source(self):
                return sender
        class Drop(QDropEvent):
            def source(self):
                return sender
        class Enter(QDragEnterEvent):
            def source(self):
                return sender
        args=(Qt.DropAction.CopyAction,mime,Qt.MouseButton.LeftButton,Qt.KeyboardModifier.NoModifier)
        try:
            enter=Enter(target().toPoint(),*args)
            tl.dragEnterEvent(enter)
            self.assertTrue(enter.isAccepted())
            # EditorTimelineOverlayTracks adds temporary drop rows on entry.
            # Move to the requested live row after the editor has reflowed.
            point=target()
            move=Move(point.toPoint(),*args)
            tl.dragMoveEvent(move)
            self.assertEqual(move.isAccepted(),accept)
            self.assertEqual(tl.drag_line is not None,accept)
            event=Drop(point,*args)
            with patch("studio.operations.alerts",side_effect=lambda parent,title,error:self.fail(str(error))):
                tl.dropEvent(event)
            self.assertEqual(event.isAccepted(),accept)
            self.assertIsNone(tl.drag_line)
            self.assertIsNone(tl.snap_line)
            if accept:
                return w.doc.selected()[0]
        finally:
            if span is not None:
                sender.spans.pop(str(path),None)

    def test_marked_drop_targets_exact_lane_and_never_converts_video_to_sound(self):
        from studio.title_library import TitleTile
        d=self.w.doc
        path=d.data["clips"][0]["system_audio"]
        music=self.media_drop(path,"screen",2.45,(.5,1.))
        self.assertEqual((music["audio_kind"],music["lane"],music["start"],music["in"],
                          music["duration"],music["volume"]),("music",0,2.45,.5,.5,.4))
        self.assertAlmostEqual(music["fade_in"],.125)
        self.assertAlmostEqual(music["fade_out"],.5/3)
        entry=self.media_drop(self.insert,"music",1.1)
        self.assertEqual(entry["type"],"video")
        self.assertEqual(entry["layer"],0)
        self.assertAlmostEqual(entry["start"],1.1)
        previous=deepcopy(d.data)
        self.media_drop(d.data["clips"][0]["path"],"music",.65,accept=False)
        self.media_drop(self.insert,"zoom",.7,accept=False)
        self.assertEqual(d.data,previous)
        visual=self.media_drop(self.insert,"music",1.35)
        self.assertEqual(visual["layer"],1)
        count=len(d.undo_stack)
        title=TitleTile(self.w.library,"bold")
        try:
            self.media_drop(None,"music",2.4,title=title,accept=False)
            placed=self.media_drop(None,"sticker",1.4,title=title,layer=0)
            self.assertEqual((placed["type"],placed["layer"]),("text",0))
            self.assertEqual(len(d.undo_stack),count+1)
            self.w.invoke("undo")
        finally:
            title.deleteLater()
        self.assertFalse(any(e["type"]=="text" for e in d.data["effects"]))
        overlapped=self.media_drop(path,"music",2.5,(1.5,2.))
        self.assertEqual(overlapped["lane"],1)
        with d.edit("测试"):
            d.data["locks"].append("audio:0")
        free=self.media_drop(path,"music",.1,(2.,2.4))
        self.assertEqual(free["lane"],1)
        tail=self.media_drop(path,"screen",4.99,(1.,1.1))
        self.assertAlmostEqual(tail["start"],4.9)
        self.assertAlmostEqual(tail["in"],1.)
        self.assertAlmostEqual(d.duration,5.)
        self.assertTrue(self.w.save_project())
        native,notes=load_mac(self.w.origin,json.loads(self.w.origin.read_bytes()))
        self.assertEqual(notes,[])
        for graph in (storage.load(self.w.origin)[0],native):
            copied=next(e for e in graph["effects"] if e["id"]==music["id"])
            self.assertEqual((copied["lane"],copied["volume"],copied["in"]),(0,.4,.5))
            self.assertAlmostEqual(copied["fade_in"],.125)
            self.assertEqual(next(e for e in graph["effects"] if e["id"]==tail["id"])["lane"],1)

    def test_recording_layer_marked_trim_export_preserves_relative_audio_clock(self):
        from studio import recordings
        folder=self.root/"secondary.dogscproject"/"media"
        folder.mkdir(parents=True)
        video=folder/"screen-0001.mp4"
        video.write_bytes(self.insert.read_bytes())
        tone=folder/"system.wav"
        t=np.arange(48000)/48000
        samples=2000*np.sin(2*np.pi*750*t)*((t>=.35)&(t<.55))
        with wave.open(str(tone),"wb") as audio:
            audio.setparams((1,2,48000,0,"NONE","not compressed"))
            audio.writeframes(np.int16(samples).tobytes())
        other=storage.capture_project(CaptureResult(video,1.,320,180,30,system_audio=tone),[],False,loudness=False)
        w=self.w
        doc=w.doc
        previews=recordings.preview([other],w.origin)
        items=recordings.prepare(doc.data,previews,w.origin.parent/"media",copy=True)
        path=recordings.apply(doc,items)
        with doc.edit("测试"):
            doc.data["clips"][0]["muted"]=True
        w._add_media(self.insert,3.,"sticker")
        layer=self.media_drop(path,"sticker",1.2,(.2,.9),layer=0)
        self.assertEqual(layer["recording_id"],recordings.selected(doc.data,path)["id"])
        self.assertAlmostEqual(layer["audio_parts"][0]["volume"],.82)
        self.assertEqual((layer["in"],layer["start"]),(.2,1.2))
        doc.trim(layer,1.3,True,dragging=True)
        doc.trim(layer,1.7,False,dragging=True)
        self.assertAlmostEqual(layer["in"],.3)
        self.assertAlmostEqual(layer["duration"],.4)
        self.assertTrue(w.save_project())
        native,notes=load_mac(w.origin,json.loads(w.origin.read_bytes()))
        self.assertEqual(notes,[])
        for index,graph in enumerate((storage.load(w.origin)[0],native)):
            copied=next(e for e in graph["effects"] if e.get("recording_id"))
            self.assertEqual(copied["recording_id"],layer["recording_id"])
            self.assertAlmostEqual(copied["in"],.3)
            self.assertAlmostEqual(copied["audio_parts"][0]["volume"],.82)
            dest=self.root/f"clock-{index}.mp4"
            data=project_for_render(graph)
            data["hardware_encoding"]=False
            export_video(data,dest,width=320,height=180,fps=30,codec="h264",quality="high",start=1.,end=2.)
            sound=read_audio(dest)
            active=np.flatnonzero(abs(sound)>.006)/48000
            self.assertGreater(len(active),2000)
            self.assertAlmostEqual(active[0],.35,delta=.004)
            self.assertAlmostEqual(active[-1],.55,delta=.004)
            self.metrics[index]=[float(active[0]),float(active[-1])]

    def test_mixed_capture_clocks_match_aac_and_h264_boundaries(self):
        from engine.native_scene import _key, _payload, snapshot
        from studio import recordings
        from studio.document import frame_rate
        folder=self.root/"第二路.dogscproject"/"media"
        folder.mkdir(parents=True)
        video=folder/"screen-0001.mp4"
        sound=folder/"system.wav"
        with av.open(str(video),"w") as out:
            stream=out.add_stream("libx264",rate=60)
            stream.width,stream.height,stream.pix_fmt=320,180,"yuv420p"
            for n in range(90):
                rgb=np.full((180,320,3),(24,36,216),np.uint8)
                rgb[34:50,2*n:2*n+15]=240
                out.mux(stream.encode(av.VideoFrame.from_ndarray(rgb,format="rgb24")))
            out.mux(stream.encode())
        with wave.open(str(sound),"wb") as audio:
            audio.setparams((1,2,48000,0,"NONE","not compressed"))
            audio.writeframes(np.int16(950*np.sin(np.arange(72000)*2*np.pi*750/48000)).tobytes())
        other=storage.capture_project(CaptureResult(video,1.5,320,180,60,system_audio=sound,source_kind="region"),
                                      [],False,loudness=False)
        w=self.w
        previews=recordings.preview([other],w.origin)
        added=recordings.prepare(w.doc.data,previews,w.origin.parent/"media",copy=True)
        path=recordings.apply(w.doc,added)
        w._add_media(Path(path),1.5,"screen",(.25,1.25))
        self.assertTrue(w.save_project())
        local=storage.load(w.origin)[0]
        opened,notes=load_mac(w.origin,json.loads(w.origin.read_bytes()))
        self.assertEqual(notes,[])
        for data in (local,opened):
            self.assertEqual([frame_rate(data,t) for t in (1.49,1.5,2.49,2.5)],[30,60,60,30])
            self.assertEqual(data["clips"][1]["source_kind"],"region")
            payload,_=_payload(data)
            self.assertEqual(payload["project"]["capture"]["captureFrameRate"],30)
            self.assertEqual(payload["project"]["additionalSources"][0]["capture"]["captureFrameRate"],60)
            alternative=deepcopy(data)
            alternative["clips"][1]["capture_fps"]=30
            self.assertNotEqual(_key(data),_key(alternative))
            scene=snapshot(data)
            for t in (1.49,1.5,2.49,2.5):
                self.assertTrue(np.isfinite(scene.frame(t,320,180,16/9)).all())
        for data,rate in ((local,60),(opened,30)):
            dest=self.root/f"mixed-{rate}.mp4"
            graph=project_for_render(data)
            graph["hardware_encoding"]=False
            export_video(graph,dest,width=320,height=180,fps=rate,codec="h264",
                         quality="high",start=1.,end=3.)
            with av.open(str(dest)) as source:
                sample=[]
                for i,frame in enumerate(source.decode(video=0)):
                    self.assertAlmostEqual(frame.time,i/rate,places=5)
                    sample.append(frame.to_ndarray(format="rgb24")[90,160,2]>165)
            self.assertEqual(len(sample),2*rate)
            self.assertEqual(np.flatnonzero(np.diff(sample)).tolist(),[rate//2-1,3*rate//2-1])
            pcm=read_audio(dest)
            self.assertLess(abs(len(pcm)-2*48000),2048)
            self.metrics[rate]=dict(frameCount=len(sample),audioLengthSamples=len(pcm),
                    firstChangedFrame=(np.flatnonzero(np.diff(sample))+1).tolist(),spectralCrossingErrorMs=[])
            # Classify 16 ms windows in 1 ms steps. Both tone frequencies
            # have whole cycles in this analysis window.
            for edge in (.5,1.5):
                vote=[]
                for ms in range(-24,25):
                    at=round(edge*48000)+48*ms
                    energy=abs(np.fft.rfft(pcm[at-384:at+384]))
                    vote.append(energy[12]>energy[6])
                cross=np.flatnonzero(np.diff(vote))
                self.assertEqual(len(cross),1)
                self.metrics[rate]["spectralCrossingErrorMs"].append(float(cross[0])-23.5)
                self.assertAlmostEqual(float(cross[0])-23.5,0.,delta=4.)
                self.assertEqual(vote[0],edge==1.5)

    def test_disjoint_move_delete_undo_reopen_and_export_subrange(self):
        from PySide6.QtCore import QPoint
        w=self.w
        d=w.doc
        for at in (1.,2.,3.):
            d.split(at)
        self.assertEqual([e["in"] for e in d.data["clips"]],[0.,1.,2.,3.])
        with d.edit("测试"):
            for clip in d.data["clips"]:
                clip["muted"]=True
        first=d.add_effect("subtitle",.1,.45,text="A")
        second=d.add_effect("subtitle",1.15,.4,text="B")
        third=d.add_effect("subtitle",2.4,.45,text="C")
        last=d.add_effect("subtitle",3.4,.7,text="D")
        # This generated calibration tone is heard only over the selected
        # third clip, independently of the muted capture tracks.
        item=w._add_media(self.source.system_audio,2.1,"audio:0",(.25,.75))
        d.choose(d.data["clips"][0],d.data["clips"][2])
        w.changed_selection()
        w.reflow()
        QTest.qWait(250)
        tl=w.timeline
        tl.snapping=False
        tl.fit()
        tl.repaint()
        y=round(next(r.center().y() for key,r in tl.track_rects if key=="screen"))
        points=[QPoint(round(tl.x(x)),y) for x in (.5,2.)]
        original=deepcopy(d.data)
        chosen=d.selection[:]
        QTest.mousePress(tl,Qt.MouseButton.LeftButton,pos=points[0])
        QTest.mouseMove(tl,points[1])
        self.assertEqual(tl.primary_draft.index,2)
        self.assertFalse(tl.primary_draft.error)
        self.assertEqual(original,d.data)
        QTest.mouseRelease(tl,Qt.MouseButton.LeftButton,pos=points[1])
        self.assertEqual(chosen,d.selection)
        self.assertEqual([c["in"] for c in d.data["clips"]],[1.,3.,0.,2.])
        self.assertAlmostEqual(d.position,3.)
        self.assertAlmostEqual(d.lookup(item["id"])["start"],4.1)
        moved=deepcopy(d.data)
        w.invoke("delete")
        self.assertFalse(d.lookup(item["id"]))
        self.assertEqual([e["text"] for e in d.data["effects"]],["B","D"])
        self.assertEqual(d.duration,3.)
        w.invoke("undo")
        self.assertEqual(d.data,moved)
        self.assertEqual(chosen,d.selection)
        self.assertTrue(w.save_project())
        native,notes=load_mac(w.origin,json.loads(w.origin.read_bytes()))
        self.assertFalse(notes)
        for i,graph in enumerate((storage.load(w.origin)[0],native)):
            cues=[e for e in graph["effects"] if e["type"]=="subtitle"]
            self.assertEqual([e["id"] for e in cues],[x["id"] for x in (second,last,first,third)])
            np.testing.assert_allclose([e["start"] for e in cues],[.15,1.4,3.1,4.4],atol=1e-6)
            music=next(e for e in graph["effects"] if e["id"]==item["id"])
            self.assertAlmostEqual(music["in"],.25)
            self.assertAlmostEqual(music["start"],4.1)
            self.assertAlmostEqual(music["duration"],.5)
            dest=self.root/f"slice-{i}.mp4"
            render=project_for_render(graph)
            render["hardware_encoding"]=False
            export_video(render,dest,width=320,height=180,fps=60,codec="h264",
                         quality="high",start=3.5,end=5.)
            with av.open(str(dest)) as source:
                frames=list(source.decode(video=0))
                self.assertEqual(len(frames),90)
                np.testing.assert_allclose([f.time for f in frames],np.arange(90)/60,atol=1e-5)
            sound=read_audio(dest)
            # The original cue's 125/167ms attack/release masks the exact
            # ends. Check both silence windows and its sustained centre.
            self.assertLess(abs(sound[:int(.58*48000)]).max(),.001)
            self.assertLess(abs(sound[int(1.12*48000):]).max(),.001)
            active=sound[int(.76*48000):int(.88*48000)]
            self.assertGreater(abs(active).max(),.003)
            peak=np.argmax(abs(np.fft.rfft(active)))*48000/len(active)
            self.assertAlmostEqual(peak,375.,delta=1.)
            self.metrics[i]=dict(frames=len(frames),toneHz=peak,cueStart=music["start"],cueIn=music["in"],
                                 subtitleStarts=[e["start"] for e in cues])

    def test_keyboard_mixed_duplicate_source_markers_and_delivery(self):
        # Synthetic, widget-local Qt commands only. No OS clipboard, input or
        # capture device is used. The fifth cut provides space for both runs.
        w=self.w
        d=w.doc
        for at in (1.,2.,3.,4.):
            d.split(at)
        with d.edit("测试"):
            for clip in d.data["clips"]:
                clip["muted"]=True
        first=d.add_effect("subtitle",.1,.45,text="A")
        d.add_effect("subtitle",1.1,.45,text="B")
        third=d.add_effect("subtitle",2.1,.45,text="C")
        item=w._add_media(self.source.system_audio,2.1,"audio:0",(.25,.75))
        d.choose(d.data["clips"][2],d.data["clips"][0],first,third,item)
        w.changed_selection()
        t=w.timeline
        t.setFocus()
        QTest.qWait(80)

        def command(key):
            QTest.keyClick(t,key,Qt.KeyboardModifier.ControlModifier)
            QTest.qWait(60)

        command(Qt.Key.Key_C)
        self.assertEqual(len(w.clipboard["clips"]),2)
        self.assertEqual(len(w.clipboard["items"]),3)
        before=deepcopy(d.data)
        selection=d.selection[:]
        history=len(d.undo_stack)
        command(Qt.Key.Key_D)
        self.assertEqual(len(d.undo_stack),history+1)
        self.assertEqual(d.duration,7.)
        self.assertEqual(d.position,3.)
        self.assertEqual([e["start"] for e in d.selected()],[3.,5.,5.1,3.1,5.1])
        inserted=d.selected()[2]["id"]
        self.assertEqual([e["start"] for e in d.data["markers"]],[.45,3.45,4.75])
        self.assertEqual([e["text"] for e in w.clipboard["items"] if e["type"]=="subtitle"],["A","C"])
        command(Qt.Key.Key_Z)
        self.assertEqual(d.data,before)
        self.assertEqual(d.selection,selection)
        w.invoke("redo")
        self.assertEqual(d.selected()[2]["id"],inserted)
        self.assertTrue(w.save_project())
        native,notes=load_mac(w.origin,json.loads(w.origin.read_bytes()))
        self.assertFalse(notes)
        for index,data in enumerate((storage.load(w.origin)[0],native)):
            self.assertEqual([e["in"] for e in data["clips"]],[0.,1.,2.,0.,3.,2.,4.])
            self.assertEqual([e["start"] for e in data["markers"]],[.45,3.45,4.75])
            subtitles=[e["text"] for e in data["effects"] if e["type"]=="subtitle"]
            self.assertEqual(subtitles,["A","B","C","A","C"])
            tone=next(e for e in data["effects"] if e["id"]==inserted)
            self.assertEqual((tone["start"],tone["duration"],tone["in"]),(5.1,.5,.25))
            dest=self.root/f"duplicate-{index}.mp4"
            render=project_for_render(data)
            render["hardware_encoding"]=False
            export_video(render,dest,width=320,height=180,fps=60,codec="h264",quality="high",start=4.5,end=6.)
            with av.open(str(dest)) as source:
                frames=[f.time for f in source.decode(video=0)]
                np.testing.assert_allclose(frames,np.arange(90)/60,atol=1e-5)
            samples=read_audio(dest)
            self.assertLess(abs(samples[:int(.58*48000)]).max(),.001)
            self.assertLess(abs(samples[int(1.12*48000):]).max(),.001)
            active=samples[int(.76*48000):int(.88*48000)]
            self.assertGreater(abs(active).max(),.003)
            peak=np.argmax(abs(np.fft.rfft(active)))*48000/len(active)
            self.assertAlmostEqual(peak,375.,delta=1.)
            self.metrics[index]=dict(frames=len(frames),toneHz=peak,cueStart=tone["start"],
                                     markerTimes=[e["start"] for e in data["markers"]],subtitles=subtitles)

    def assert_movie(self,loaded,native,dest):
        samples={}
        with av.open(str(dest)) as source:
            video=source.streams.video[0]
            self.assertEqual(len(source.streams.audio),1)
            self.assertEqual((video.codec_context.name,video.average_rate,video.width,video.height),("h264",60,640,360))
            count=0
            for i,f in enumerate(source.decode(video)):
                self.assertAlmostEqual(f.time,i/60,places=5)
                if i in (1,25,91,130,170,215,319):
                    samples[i]=f.to_ndarray(format="bgr24").astype(np.int16)
                count+=1
            self.assertEqual(count,360)
            self.metrics.update(frameCount=count,renderPairs={})
        with Renderer(project_for_render(loaded)) as local, Renderer(project_for_render(native)) as official:
            for i,decoded in samples.items():
                frame=local.render(i/60,640,360).astype(np.int16)
                mac=official.render(i/60,640,360).astype(np.int16)
                video_error=float(np.abs(frame-decoded).mean())
                native_error=float(np.abs(frame-mac).mean())
                self.metrics["renderPairs"][i]=dict(outputMAE=round(video_error,4),v28MAE=round(native_error,4))
                self.assertLess(video_error,7.,f"output frame {i}")
                self.assertLess(native_error,3.,f"v28 frame {i}")
        audio=read_audio(dest)
        self.metrics.update(audioLengthSamples=len(audio),tone={})
        self.assertLess(abs(len(audio)-6*48000),2048)
        for start in (.4,2.3,4.5):
            i=int(48000*start)
            cut=audio[i:i+19200]
            self.metrics["tone"][start]=dict(rms=round(float(np.sqrt(np.mean(cut**2))),7),
                     peakHz=float(abs(np.fft.rfft(cut)).argmax()*48000/len(cut)))
            if start==2.3:
                self.assertLess(float(np.sqrt(np.mean(cut**2))),.0005)
            else:
                self.assertGreater(float(np.sqrt(np.mean(cut**2))),.001)
                self.assertAlmostEqual(abs(np.fft.rfft(cut)).argmax()*48000/len(cut),375.,delta=3.)


if __name__=="__main__":
    unittest.main()
