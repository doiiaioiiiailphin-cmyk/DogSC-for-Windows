"""Real editor idle scheduling, no manual ticks or foreground cache preparation."""
from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("DOGSC_TEST_OFFLINE", "1")
sys.path[:0] = [str(Path(__file__).resolve().parents[1]), str(Path(__file__).resolve().parent)]
import av
from test_engine_video import make_video
from test_studio import app, Host, until
from studio import background as bg, jobs
from studio.export_preferences import _state, summary
from studio.export_ui import show_export
from studio.theme import tr


class IdleEditor(unittest.TestCase):
    def test_live_observers_and_foreground_delivery(self):
        with tempfile.TemporaryDirectory(prefix="dogsc-scheduling-") as tmp, \
                patch("recorder.settings.start_updates"), patch.object(bg,"_interactive",return_value=True), \
                patch.object(bg,"_on_ac",return_value=True), patch.object(bg,"_IDLE",.35):
            folder=Path(tmp)
            video=make_video(folder/"take.mp4", w=192,h=108, fps=24,count=252)
            host=Host(app,folder/"settings",folder/"takes")
            for key in ("recorder/introduced","onboarding.tour.editor.completed","onboarding.editor.exportPreferences.v1.seen"):
                host.settings.setValue(key,True)
            for key in ("recorder/show_guide","export/hardware","export/sound"):
                host.settings.setValue(key,False)
            host.settings.setValue("export/directory",str(folder))
            host.settings.setValue("export/fps",24)
            host.start(video)
            w=host.editor
            w.monitor.output.setMuted(True)
            controller=w.background_export
            try:
                self.assertTrue(controller._timer.isActive())
                self.assertTrue(until(lambda:not controller._restore_pending and controller._future is None))
                self.assertFalse(controller._armed)
                self.assertFalse((w.cache_dir/"segments").exists())
                with w.doc.edit("test"):
                    w.doc.data["style"]["padding"]=.08
                w.monitor.skim(1.)
                w.header.options.click()
                prefs=w._export_preferences
                # Ready must propagate on the scheduler tick, independently
                # of the toolbar timer and the popover's refresh interval.
                w.header.options.clock.stop()
                self.assertTrue(until(lambda:controller.progress>0,15),controller.error)
                self.assertTrue(until(lambda:controller.ready,22),controller.error)
                self.assertEqual(w.header.options.text(),tr("成片就绪"))
                w.header.options.clock.start()
                self.assertTrue(until(lambda:prefs.status.text()==tr("成片已就绪")))
                self.assertEqual(w.header.options.text(),tr("成片就绪"))
                movie=controller._ready_path
                prefs.reject()
                w.monitor.skim(-1.)
                # A fresh controller on the same editor simulates reopening the
                # package. It may hash existing files, never start another write.
                controller.close()
                controller=w.background_export=bg.BackgroundExport(w)
                with patch.object(bg,"_prepare",side_effect=AssertionError("No writer on reopen")):
                    self.assertTrue(until(lambda:controller.ready,8),controller.error)
                    self.assertFalse(controller._armed)
                dialog=show_export(w)
                self.assertTrue(until(lambda:dialog.prepared.isVisible()))
                self.assertEqual(dialog.coverage.ranges,[(0.,10.5)])
                self.assertFalse(bg._busy(w))
                with patch("engine.export_video",side_effect=AssertionError("No re-encode on hit")):
                    dialog.launch()
                    self.assertTrue(bg._busy(w))
                    self.assertTrue(until(lambda:dialog.out is not None,8),dialog.error)
                self.assertTrue(dialog._copied)
                self.assertEqual(dialog.reuse,1.)
                self.assertEqual(dialog.out.read_bytes(),movie.read_bytes())
                with av.open(str(dialog.out)) as f:
                    self.assertEqual(len(list(f.decode(video=0))),252)
                dialog.reject()
            finally:
                w._force=True
                host.quit_app()
                self.assertTrue(until(lambda:not jobs.done and
                    (controller._future is None or controller._future.done()),10))

    def test_live_frames_are_distinct_from_committed_coverage(self):
        self.assertEqual(_state("rendering",.25,(23,892)),tr("已准备 %@ · 渲染中 %d 帧")
                         .replace("%@", "25%").replace("%d", "23"))
        self.assertEqual(summary("rendering",.009,True),tr("已准备 %@").replace("%@", tr("不到 1%")))
        self.assertEqual(summary("rendering",.999,True),tr("已准备 %@").replace("%@", "99%"))
        self.assertEqual(summary("mixing",1.,True),tr("合成中"))
        self.assertEqual(summary("ready",1.,True),tr("成片就绪"))
        self.assertEqual(summary("disabled",1.,False),tr("导出偏好"))


if __name__=="__main__":
    unittest.main()
