"""Synthetic PCM/ASR fixtures for the six read-only MCP backend tools."""
from __future__ import annotations

from copy import deepcopy
from concurrent.futures import ThreadPoolExecutor
from threading import Event
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
import wave

import av
import numpy as np

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from speech import analysis
from speech.local import SpeechError, Cancelled


def wave_file(path):
    rate=48000
    data=np.zeros((rate*6,2),np.int16)
    for a,b in ((.5,1.),(2.,2.5),(4.5,5.15)):
        n=round((b-a)*rate)
        s=np.rint(np.sin(np.arange(n)*2*np.pi*440/rate)*12000).astype(np.int16)
        data[round(a*rate):round(b*rate),0]=s
        data[round(a*rate):round(b*rate),1]=-s
    data[round(1.5*rate):round(1.51*rate),0]=16000
    with wave.open(str(path),"wb") as wav:
        wav.setparams((2,2,rate,len(data),"NONE",""))
        wav.writeframes(data.tobytes())


def asr():
    words=[[.32,.55,"嗯"],[.55,.79,"本地"],[.79,1.2,"录制。"],
           [1.8,2.22,"本地"],[2.22,2.6,"录制。"],[4.2,4.8,"版本"],[4.8,5.4," 1.2.3。"]]
    return dict(language="zh",device="test",transcribe=[dict(start=.32,end=5.4,
                text="".join(w[2] for w in words),words=words)])


def owned_animation(path):
    with av.open(str(path),"w") as mux:
        stream=mux.add_stream("libx264",rate=10)
        stream.width,stream.height,stream.pix_fmt=160,96,"yuv420p"
        for i in range(60):
            image=av.VideoFrame.from_ndarray(np.full((96,160,3),(i*7)%255,np.uint8),format="rgb24")
            mux.mux(stream.encode(image))
        mux.mux(stream.encode(None))


class SpeechAnalysisTests(unittest.TestCase):
    def setUp(self):
        root=Path(__file__).parents[1]/"speech"/".work"
        root.mkdir(exist_ok=True)
        temp=tempfile.TemporaryDirectory(dir=root)
        self.addCleanup(temp.cleanup)
        self.folder=Path(temp.name)
        self.voice=self.folder/"声音.wav"
        wave_file(self.voice)
        (self.folder/"model.bin").write_bytes(b"local-test")
        self.settings={"speech/model":str(self.folder),"speech/python":"test","speech/language":"zh-CN"}
        self.project=dict(id="test",duration=6.,fps=30,width=640,height=360,style={},
                          clips=[dict(id="one",path="",duration=6.,start=0.,speed=1.)],
                          effects=[dict(id="narrator",type="audio",audio_kind="voiceover",path=str(self.voice),
                                        start=0.,duration=6.)])
        context=patch.object(analysis,"recognize",return_value=asr())
        self.recognize=context.start()
        self.addCleanup(context.stop)
        self.addCleanup(analysis._analysis_cache.clear)
        self.addCleanup(analysis._recognition_cache.clear)

    def call(self,name,**params):
        before=deepcopy(self.project)
        response=analysis.analyze(self.project,self.folder,self.settings,name,params)
        self.assertEqual(before,self.project)
        json.dumps(response,allow_nan=False)
        if (self.folder/"speech").exists():
            self.assertEqual(list((self.folder/"speech").iterdir()),[])
        return response

    def test_numbered_words_and_timeline(self):
        page=self.call("audio_transcribe",fromWord=0,model="untrusted",python="ignored")
        self.assertEqual(page["wordCount"],7)
        self.assertEqual(page["words"][0]["captionText"],"")
        self.assertEqual(page["subtitleAlignment"]["breakBeforeWords"],[3,5])
        self.assertEqual(page["words"][2]["captionEnd"],1.02)
        self.assertEqual(page["words"][3]["captionStart"],1.985)
        self.assertNotIn("nextWord",page)
        self.assertEqual(self.recognize.call_args.args[1]["python"],"test")
        self.assertEqual(self.recognize.call_args.args[1]["language"],"zh")
        pin=page["analysisId"]
        page["words"][0]["t"]="tampered"
        review=self.call("audio_analyze_edits",analysisId=pin,speechReview=True,includeWords=True)
        self.assertEqual(review["wordRows"][0], [0,.32,.55,"嗯"])
        self.assertEqual(review["takeAnchors"][0]["wordIDs"],[1,3])
        self.assertTrue(review["edgeRows"])
        self.assertGreaterEqual(len(review["pauseGroups"]),4)
        self.assertEqual(review["screenReview"][0]["screen"],"unknown")
        detail=self.call("audio_analyze_edits",analysisId=pin,includeWaveform=True,includeWords=True)
        self.assertEqual(len(detail["acoustic"]["waveform"]["peakDBFS"]),600)
        self.assertGreater(len(detail["pauses"]),len(detail["pauseGroups"]))
        self.assertEqual(len(detail["words"]),7)
        self.assertEqual(self.recognize.call_count,1)

    def prepare(self):
        pool=ThreadPoolExecutor(1)
        self.addCleanup(pool.shutdown)
        prep=analysis.ShortcutPreparation(pool,deepcopy(self.project),self.folder,self.settings)
        self.addCleanup(prep.cancel)
        return prep

    def claim(self,prep,**params):
        return analysis.analyze(self.project,self.folder,self.settings,"audio_transcribe",params,
                                preparation=prep)

    def test_shortcut_hidden_until_matching_tool_claims(self):
        prep=self.prepare()
        value=prep.future.result(timeout=12)
        self.assertTrue(value)
        self.assertEqual(analysis.cached_words(self.project,self.folder,0,6),[])
        with self.assertRaises(SpeechError):
            self.call("audio_transcribe",analysisId=value.id)
        actual=self.claim(prep)
        self.assertTrue(actual["reused"])
        self.assertEqual(value.id,actual["analysisId"])
        self.assertEqual(self.recognize.call_count,1)
        self.assertTrue(analysis.cached_words(self.project,self.folder,0,6))
        self.assertIsNone(self.prepare().future.result(timeout=12))

    def test_shortcut_changed_audio_and_language_recompute(self):
        prep=self.prepare()
        first=prep.future.result(timeout=12)
        self.project["effects"][0]["volume"]=.3
        actual=self.claim(prep)
        self.assertNotEqual(actual["analysisId"],first.id)
        self.assertFalse(actual["reused"])
        analysis._analysis_cache.clear()
        prep=self.prepare()
        first=prep.future.result(timeout=12)
        other=self.claim(prep,language="en-US")
        self.assertNotEqual(other["analysisId"],first.id)
        self.assertFalse(other["reused"])

    def test_shortcut_cancellation_or_failure_is_never_an_edit(self):
        started=Event()
        def block(path,options,notify,cancel):
            started.set()
            while not cancel():
                Event().wait(.005)
            raise Cancelled()
        self.recognize.side_effect=block
        prep=self.prepare()
        self.assertTrue(started.wait(10))
        prep.cancel()
        with self.assertRaises(Cancelled):
            prep.future.result(timeout=12)
        self.assertEqual(analysis.cached_words(self.project,self.folder,0,6),[])
        self.recognize.side_effect=SpeechError("offline fixture error")
        other=self.prepare()
        with self.assertRaises(SpeechError):
            other.future.result(timeout=12)
        self.recognize.side_effect=None
        self.assertFalse(self.claim(other)["reused"])
        self.assertEqual(self.recognize.call_count,3)

    def test_caption_generation(self):
        pin=self.call("audio_transcribe")["analysisId"]
        captions=self.call("subtitles_set_from_words",analysisId=pin,cues=[{"from":0,"to":6}])
        self.assertEqual([c["text"] for c in captions["cues"]],["本地录制","本地录制","版本 1.2.3"])
        self.assertAlmostEqual(captions["cues"][0]["duration"],.8)
        custom=self.call("subtitles_set_from_words",cues=[
            {"from":0,"to":0,"text":"嗯","keepInterjection":True,"holdToNext":False},
            {"from":1,"to":2,"secondary":"Record locally.","end":1.1},
            {"from":5,"to":6,"secondary":"Release 1 point 2 point 3."}])
        self.assertEqual(custom["cues"][0]["text"],"嗯")
        self.assertEqual(custom["cues"][1]["second"],"Record locally")
        self.assertEqual(custom["cues"][2]["second"],"Release 1.2.3")
        for rows in ([{"from":0,"to":6,"secondary":"Cannot span a gap"}],
                     [{"from":3,"to":5},{"from":2,"to":2}],
                     [{"from":2,"to":2,"holdToNext":1}],[{"from":False,"to":2}],
                     [{"from":1,"to":2,"end":-1}],[]):
            with self.assertRaises(SpeechError):
                self.call("subtitles_set_from_words",analysisId=pin,cues=rows)

    def test_alignment_without_model(self):
        self.settings={}
        self.project["effects"].append(dict(id="default",type="subtitle",start=.10,duration=1.3,
                                            text="原文",second="Translation",size=49))
        with patch.object(analysis,"local_models",side_effect=AssertionError("ASR is unnecessary")):
            aligned=self.call("subtitles_align_to_speech")
        self.assertEqual(aligned["count"],1)
        cue=aligned["cues"][0]
        self.assertEqual((cue["id"],cue["size"],cue["second"]),("default",49,"Translation"))
        self.assertAlmostEqual(cue["start"],.485)
        self.assertAlmostEqual(cue["duration"],.535)
        self.recognize.assert_not_called()

    def test_preview_matches_commit_and_blocks_syllable(self):
        detail=self.call("audio_analyze_edits")
        pin=detail["analysisId"]
        gap=next(g for g in detail["pauseGroups"] if g["start"]==1.)
        self.assertAlmostEqual(gap["briefActivitySeconds"],.01)
        params=dict(analysisId=pin,pauseGroups=[dict(id=gap["id"])])
        preview=self.call("audio_preview_cuts",**params)
        actual=self.call("timeline_cut",**params)
        self.assertTrue(preview["previewOnly"])
        self.assertEqual(preview["ranges"],actual["ranges"])
        self.assertAlmostEqual(preview["estimatedDuration"],5+2/30)
        self.assertTrue(actual["remainingPauses"])
        self.assertFalse(preview["blockedCuts"])
        self.assertEqual(preview["retained"][1]["from"],3)
        risky=dict(analysisId=pin,ranges=[dict(start=.58,end=.74)])
        self.assertTrue(self.call("audio_preview_cuts",**risky)["blockedCuts"])
        with self.assertRaises(SpeechError):
            self.call("timeline_cut",**risky)
        names=dict(analysisId=pin,wordRanges=[{"from":0,"to":2,"start":0.}])
        review=self.call("audio_preview_cuts",**names)
        self.assertEqual(review["retained"][0]["from"],3)
        self.assertEqual(self.call("timeline_cut",**names)["ranges"],[dict(start=0.,end=1.2)])

    def test_pacing_and_exact(self):
        bare=self.call("timeline_cut",ranges=[dict(start=1,end=2),dict(start=1.7,end=3.)])
        self.assertEqual(bare["ranges"],[dict(start=1.,end=3.)])
        self.recognize.assert_not_called()
        page=self.call("audio_analyze_edits")
        pin=page["analysisId"]
        gap=next(g for g in page["pauseGroups"] if g["start"]==1.)
        params=dict(analysisId=pin,tightenPausesIn=[dict(start=.7,end=4.6)],
                    pauseGroups=[dict(id=gap["id"],keep=.4)])
        preview=self.call("audio_preview_cuts",**params)
        self.assertAlmostEqual(preview["ranges"][0]["start"],1.2)
        self.assertEqual(len(preview["ranges"]),2)
        self.assertEqual(preview["widePauseRequests"][0]["frames"],12)
        self.assertEqual(self.call("timeline_cut",**params)["ranges"],preview["ranges"])
        for invalid in (dict(analysisId=pin,pauses=[dict(id=0),dict(id=0)]),
                        dict(analysisId=pin,pauseGroups=[dict(id=0,keep=-.1)]),
                        dict(analysisId=pin,wordRanges=[{"from":1,"to":8}]),
                        dict(wordRanges=[]),dict(analysisId=pin,ranges=[dict(start=0.,end=6.)]),
                        dict(ranges=[dict(start=0.,end=float("inf"))])):
            with self.assertRaises(SpeechError):
                self.call("timeline_cut",**invalid)

    def test_pin_invalidation(self):
        first=self.call("audio_transcribe")
        pin=first["analysisId"]
        self.project["style"].update(radius=42,background="#fff")
        self.project["effects"].append(dict(type="text",start=1.,duration=.5,text="Overlay"))
        self.assertEqual(self.call("audio_transcribe",analysisId=pin)["analysisId"],pin)
        self.assertEqual(self.recognize.call_count,1)
        for change in (dict(refresh=True),dict(speechInput="recording"),dict(language="en-US"),
                       dict(fromWord=-1),dict(fromWord=True)):
            with self.assertRaises(SpeechError):
                self.call("audio_transcribe",analysisId=pin,**change)
        self.project["effects"][0]["volume"]=.5
        with self.assertRaises(SpeechError):
            self.call("audio_preview_cuts",analysisId=pin)
        self.project["effects"][0].pop("volume")
        self.voice.write_bytes(self.voice.read_bytes()+b"x")
        with self.assertRaises(SpeechError):
            self.call("audio_transcribe",analysisId=pin)
        other=self.call("audio_transcribe",refresh=True)["analysisId"]
        self.assertNotEqual(other,pin)
        self.assertEqual(self.recognize.call_count,2)
        with self.assertRaises(SpeechError):
            self.call("subtitles_set_from_words",analysisId=pin,cues=[{"from":1,"to":2}])
        with self.assertRaises(Cancelled):
            analysis.analyze(self.project,self.folder,self.settings,"audio_transcribe",{},lambda:True)

    def test_pagination(self):
        words=[[i*.025,i*.025+.02,"词"] for i in range(220)]
        self.recognize.return_value=dict(language="zh",transcribe=[
            dict(start=0,end=5.5,text="词"*len(words),words=words)])
        page=self.call("audio_transcribe",fromWord=0)
        self.assertEqual(page["nextWord"],180)
        page2=self.call("audio_transcribe",analysisId=page["analysisId"],fromWord=180)
        self.assertEqual(page2["words"][0]["i"],180)
        self.assertEqual(len(page2["words"]),40)
        self.assertEqual(len(self.call("audio_transcribe")["words"]),220)
        self.assertEqual(self.recognize.call_count,1)

    def test_visual_review_synthetic_video(self):
        path=self.folder/"动画.mp4"
        owned_animation(path)
        self.project["clips"][0]["path"]=str(path)
        detail=self.call("audio_analyze_edits",speechReview=True)
        self.assertEqual(detail["screenReview"][0]["screen"],"changing")
        hidden=self.call("audio_analyze_edits",includeVisualActivity=False,speechReview=True)
        self.assertNotIn("screenReview",hidden)

    def test_recording_and_narration(self):
        self.project["clips"][0].update(microphone=str(self.voice),system_audio=str(self.voice))
        self.project["style"].update(motion_sounds=True,click_sounds=True)
        self.project["effects"].append(dict(type="audio",path="excluded_music"))
        narrator=analysis.source_project(self.project,"dialogue")
        recording=analysis.source_project(self.project,"recording")
        self.assertTrue(narrator["clips"][0]["style"]["system_muted"])
        self.assertFalse(recording["clips"][0]["style"].get("system_muted"))
        self.assertFalse(recording["style"]["motion_sounds"])
        self.assertEqual(len(recording["effects"]),1)
        self.project["style"]["mic_volume"]=0
        fallback=analysis.source_project(self.project,"dialogue")
        self.assertFalse(fallback["clips"][0]["style"].get("system_muted"))


if __name__=="__main__":
    unittest.main(verbosity=2)

