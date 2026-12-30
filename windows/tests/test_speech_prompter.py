"""Prompter tests use synthetic PCM, a stub worker and no user input or audio."""
from __future__ import annotations

from base64 import b64decode
from pathlib import Path
import sys
import tempfile
from time import monotonic, sleep
import unittest
from unittest.mock import patch

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from capture._microphone import MicrophoneWindow
from speech import local
from speech.prompter import _encode, Script, Follower


class PrompterTests(unittest.TestCase):
    def test_utf16_offsets_and_hypotheses(self):
        script = Script("🎥 开始今天的录制，加入新的字幕，再读到最后。")
        self.assertEqual(script.language, "zh")
        self.assertEqual(script.update("开始今天的录制"), 10)
        self.assertEqual(script.update("开始今天的录制"), 10)
        self.assertEqual(script.update("开始今天的录制，加入新得字幕"), 17)
        self.assertEqual(script.update("不在这个文稿里面的一段无关消息"), 17)
        self.assertTrue(script.off_script)
        self.assertEqual(script.update("再读到最后"), 23)
        script.seek(0)
        self.assertEqual(script.update("开始今天的录制"), 10)
        if sys.platform == "win32":
            self.assertEqual(script.update("加入新的字幕，再讀到最後"), 23)
        english = Script("Hello, world! And now the final test.")
        self.assertEqual(english.language, "en")
        self.assertEqual(english.update("Hello world"), 12)
        self.assertEqual(english.update("world and now"), 21)

    def test_pcm_boundaries(self):
        feed = MicrophoneWindow()
        for _ in range(30):
            feed.offer(48000,np.zeros((12000,2),np.float32))
        sample, rate, data = feed.snapshot()
        self.assertEqual(sum(len(p) for p in data),48000*5)
        self.assertIsNone(_encode(data, rate, rate))
        self.assertIsNone(feed.snapshot(sample))
        feed.reset()
        self.assertIsNone(feed.snapshot())
        self.assertNotEqual(sample[0],feed.epoch)
        left = np.sin(np.arange(44100)*2*np.pi*400/44100).astype(np.float32)
        feed.offer(44100,np.stack((left,left),axis=1))
        _,rate,data = feed.snapshot()
        pcm = np.frombuffer(b64decode(_encode(data,rate,rate)),dtype="<i2")
        self.assertEqual(len(pcm),16000)
        self.assertEqual(np.argmax(abs(np.fft.rfft(pcm))),400)
        feed.close()
        feed.offer(44100,left[:,None])
        self.assertIsNone(feed.snapshot())

    def test_follower_lifecycle(self):
        work = Path(__file__).parents[1] / "speech" / ".work"
        work.mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=work) as tmp, \
                patch.object(local,"__file__",str(Path(tmp)/"local.py")):
            stub = Path(tmp)/"whisper_worker.py"
            stub.write_text(
                'import sys,json,time\n'
                'assert json.loads(sys.stdin.readline())["mode"]=="follow"\n'
                'print(json.dumps({"event":"ready"}),flush=True)\n'
                'for i,row in enumerate(sys.stdin):\n'
                ' assert set(json.loads(row))=={"pcm"}\n'
                ' if i: time.sleep(10)\n'
                ' print(json.dumps({"event":"words","text":"Here is the script"}),flush=True)\n',
                encoding="utf8")
            feed = MicrophoneWindow()
            f = Follower(feed, "Here is the script. Practice reading it.", model=tmp,program=sys.executable)
            f.start()
            try:
                feed.offer(48000,np.full((48000,1),.2,np.float32))
                limit = monotonic()+4
                while not f.position and monotonic()<limit:
                    sleep(.02)
                self.assertEqual(f.position,18)
                f.seek(0)
                self.assertIsNone(feed.snapshot())
                feed.offer(48000,np.full((48000,1),.2,np.float32))
                sleep(.18)
            finally:
                f.stop()
                self.assertTrue(f.done.wait(1.5))
                self.assertTrue(feed.closed)
            self.assertEqual(f.position,0)
            self.assertFalse(f.failed)
            self.assertIsNone(f._proc)

