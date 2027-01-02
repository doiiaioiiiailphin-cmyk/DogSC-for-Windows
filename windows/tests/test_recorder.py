"""Isolated Qt recorder checks. Never open a desktop, microphone or camera.

Run from windows/ using python tests/test_recorder.py. Add --screenshots to
write the tested surfaces to docs/screenshots. All recording media is synthetic.
"""
from __future__ import annotations

import os
from pathlib import Path
import sys
import tempfile
from threading import current_thread
from time import monotonic, sleep
from types import SimpleNamespace
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
os.environ["QT_QPA_PLATFORM"] = "offscreen"
os.environ.setdefault("QT_LOGGING_RULES", "qt.multimedia.ffmpeg.*=false")
from PySide6.QtCore import QPoint, QPointF, QRect, QRectF, QSettings, Qt, QTimer
from PySide6.QtGui import QColor, QFont, QFontDatabase, QImage, QLinearGradient, QPainter, QRegion
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QLabel, QWidget
import av
import numpy as np

from capture.model import CaptureConfig, CaptureResult, Device
from recorder import RecorderShell
from recorder.geometry import Box, DisplayMapping, RATIOS, drag_box
from recorder.ownership import TakeOwnership
from recorder.paint import font, portrait, rounded_path
from recorder.selection import Selector, Target, display_caption, pair_screens
from recorder.shortcuts import hotkey_parts
from recorder.state import Preferences, clean_title, reserve_folder
from recorder.welcome import Welcome
from recorder.widgets import Action

SCREENSHOTS = "--screenshots" in sys.argv
if SCREENSHOTS: sys.argv.remove("--screenshots")


def setup_app():
    app = QApplication.instance() or QApplication([])
    if app.platformName() != "offscreen":
        raise unittest.SkipTest("Recorder checks require an isolated Qt offscreen session")
    for filename in ("segoeui.ttf", "seguisb.ttf", "segoeuib.ttf", "msyh.ttc", "seguisym.ttf",
                     "msyhbd.ttc", "consola.ttf", "consolab.ttf", "arial.ttf", "tahoma.ttf"):
        file = Path(os.environ.get("WINDIR", "C:/Windows"))/"Fonts"/filename
        if file.is_file():
            QFontDatabase.addApplicationFont(str(file))
    return app


def settle(ms=35):
    QApplication.processEvents()
    QTest.qWait(ms)
    QApplication.processEvents()


def synthetic_clip(path):
    """A procedural, local title card. No screen capture and no sound input."""
    path.parent.mkdir(exist_ok=True, parents=True)
    size = (960, 540)
    picture = QImage(*size, QImage.Format.Format_RGB888)
    picture.fill(QColor("#F4F9FF"))
    p = QPainter(picture)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    sky = QLinearGradient(40, 10, 650, 700)
    for n, c in enumerate(("#FFFFFF", "#E1F0FF", "#9BCFFF")):
        sky.setColorAt(n/2, QColor(c))
    p.fillRect(picture.rect(), sky)
    portrait(p, 480, 226, 262)
    p.setFont(font(52, 700))
    p.setPen(QColor("#142342"))
    p.drawText(QRectF(0, 365, 960, 70), Qt.AlignmentFlag.AlignCenter, "DogSC")
    p.end()
    base = np.frombuffer(picture.bits(), dtype=np.uint8).reshape(540, 960, 3).copy()
    with av.open(str(path), "w") as media:
        stream = media.add_stream("libx264", rate=30)
        stream.width, stream.height = size
        stream.pix_fmt = "yuv420p"
        stream.options = {"preset": "ultrafast", "crf": "17"}
        for i in range(60):
            base[-4:, :16*(i+1), :] = (17, 83, 168)
            image = av.VideoFrame.from_ndarray(base, format="rgb24")
            for packet in stream.encode(image):
                media.mux(packet)
        for packet in stream.encode(None):
            media.mux(packet)


class FakeRecorder:
    def __init__(self, config):
        self.config = config
        self.state = "idle"
        self.elapsed = .7
        self.error = None
        self.warnings = []
        self.mic_level = .3
        self.start_thread = self.stop_thread = None

    def start(self):
        self.start_thread = current_thread().name
        self.config.validate()
        self.state = "recording"
        sleep(.04)

    def stop(self):
        self.stop_thread = current_thread().name
        self.state = "stopped"
        path = self.config.folder / "media/screen-0001.mp4"
        synthetic_clip(path)
        return CaptureResult(path, 2., 960, 540, 30)

    def pause(self): self.state = "paused"
    def resume(self): self.state = "recording"
    def camera_frame(self): return None


class FakePreview:
    starts = 0
    stops = 0

    def __init__(self, *args, **kwargs):
        self.error = None
        self.mic_level = .2
        self.resolution = (1920, 1080)
        self.available_resolutions = ((1920,1080),(1280,720))
        self.runtime_format = (1920,1080,30.)
        self.active = False

    def start(self):
        FakePreview.starts += 1
        self.active = True

    def stop(self):
        FakePreview.stops += 1
        self.active = False

    def frame(self):
        return np.zeros((90, 160, 3), np.uint8) if self.active else None


def snapshot(name, cards, size):
    if not SCREENSHOTS: return
    folder = ROOT/"docs"/"screenshots"
    folder.mkdir(exist_ok=True, parents=True)
    canvas = QImage(size[0]*2, size[1]*2, QImage.Format.Format_ARGB32_Premultiplied)
    p = QPainter(canvas)
    p.scale(2., 2.)
    p.fillRect(QRectF(0, 0, *size), QColor("#E9EEF5"))
    for card, x, y in cards:
        card.render(p, QPoint(x, y))
    p.end()
    if not canvas.save(str(folder/f"{name}.png")):
        raise OSError(name)


class GeometryTests(unittest.TestCase):
    def test_mixed_dpi_display_identity_and_native_bounds(self):
        def screen(name, rect, scale):
            return SimpleNamespace(name=lambda:name, geometry=lambda:QRect(*rect),
                                   devicePixelRatio=lambda:scale)
        left = screen("DISPLAY2",(-2560,-180,1707,960),1.5)
        main = screen(r"\\.\Display1",(0,0,1536,864),1.25)
        top = screen("display3",(0,-2160,1920,1080),2.)
        a = Device("111","Primary",(0,0,1920,1080),True,display_name=r"\\.\DISPLAY1")
        b = Device("222","Secondary",(-2560,-180,2560,1440),display_name=r"\\.\DISPLAY2")
        c = Device("333","Above",(0,-2160,3840,2160),display_name=r"\\.\DISPLAY3")
        pairs = pair_screens([main,left,top],[b,c,a])
        self.assertEqual([d.id for _,d,_ in pairs],["111","222","333"])
        for _, device, mapping in pairs:
            origin = device.rect[:2]
            self.assertEqual(mapping.local_to_screen(0,0), origin)
            self.assertEqual(mapping.local_to_screen(mapping.logical.w,mapping.logical.h),
                             (mapping.native.right,mapping.native.bottom))
            for x,y in ((0,0),(31,17),(240,410),(1534,861)):
                rect = Box(mapping.native.x+x,mapping.native.y+y,320,180)
                self.assertEqual(mapping.local_to_screen(*mapping.screen_to_local(rect)[:2]),(rect.x,rect.y))
        # A replacement output with the same dimensions must not inherit a selection.
        other = Device("111","Replacement",a.rect,display_name=r"\\.\DISPLAY4")
        self.assertEqual(pair_screens([main,left],[b,other]),[])
        self.assertEqual(pair_screens([main,left],[a]),[])
        self.assertEqual(pair_screens([main,left],[a,b,c]),[])
        self.assertEqual(pair_screens([main,left],[a,a]),[])
        moved = screen("DISPLAY2",(-2560,-120,1707,960),1.5)
        self.assertEqual(pair_screens([main,moved],[a,b]),[])
        scaled = screen("DISPLAY2",(-2560,-180,1707,960),1.75)
        self.assertEqual(pair_screens([main,scaled],[a,b]),[])
        nameless = screen("",(-2560,-180,1707,960),1.5)
        self.assertIs(pair_screens([main,nameless],[b,a])[1][1], b)
        self.assertEqual(pair_screens([main,nameless],[c,a]),[])

    def test_odd_sized_multi_monitor(self):
        bounds = Box(-1920, -128, 1919, 1079)
        dp = DisplayMapping(bounds, Box(-1920, -128, 1279, 719))
        self.assertEqual(dp.local_to_screen(0, 0), (-1920, -128))
        self.assertEqual(dp.local_to_screen(1279, 719), (-1, 951))
        for ratio in RATIOS:
            for source in ((-1919, -127), (-188, 121), (-2, 950)):
                for dest in ((-1921, -131), (-501, 950), (1100, 900), source):
                    b = drag_box(bounds, source, dest, None, ratio=ratio)
                    self.assertEqual(b.intersect(bounds), b)
                    self.assertGreaterEqual(min(b.w, b.h), 64)
                    self.assertEqual(b.w % 2 + b.h % 2, 0)
                    if ratio: self.assertLess(abs(b.w/b.h - ratio), .036)

    def test_anchored_drag(self):
        b = Box(200, 200, 640, 360)
        resized = drag_box(Box(0, 0, 1920, 1080), (840, 380), (1160, 380), b, "r", 16/9)
        self.assertEqual(resized, Box(200, 110, 960, 540))
        self.assertEqual(resized.cy, b.cy)
        self.assertEqual(resized.move(5000, 5000, Box(0, 0, 1920, 1080)), Box(960, 540, 960, 540))

    def test_paths_and_hotkeys(self):
        name = "显示器 1  ·  3840 × 2160"
        self.assertEqual(display_caption(name, 3840, 2160), name)
        self.assertEqual(display_caption("Display 1920x1080", 1920, 1080), "Display 1920x1080")
        self.assertEqual(display_caption("Display", 1280, 720), "Display    1280 × 720")
        self.assertEqual(clean_title("CON"), "_CON")
        self.assertNotIn(":", clean_title("../video:danger.mov"))
        with tempfile.TemporaryDirectory() as temp:
            a = reserve_folder(Path(temp), "录制")
            b = reserve_folder(Path(temp), "录制")
            self.assertNotEqual(a, b)
            self.assertEqual(b.name, "录制 (2).dogscproject")
        self.assertEqual(hotkey_parts("Ctrl+Alt+M"), (0x4003, 0x4D))
        self.assertEqual(hotkey_parts("Ctrl+Shift+F10"), (0x4006, 0x79))
        self.assertIsNone(hotkey_parts("A"))


class RecorderTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls): cls.app = setup_app()

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.settings = QSettings(str(self.root/"isolated.ini"), QSettings.Format.IniFormat)
        self.settings.setValue("recorder/introduced", True)
        self.settings.setValue("recorder/show_guide", False)
        self.settings.setValue("ui/theme", "light")
        self.records, self.opened, self.quits = [], [], []
        self.err = []
        self.old_hook = sys.excepthook
        sys.excepthook = lambda t, value, trace: self.err.append((value, trace))
        screen = self.app.primaryScreen().geometry()
        self.backend = SimpleNamespace(
            Recorder=FakeRecorder, CaptureConfig=CaptureConfig, CameraPreview=FakePreview,
            MicMeter=FakePreview,
            list_displays=lambda: [Device("display", "Display", (screen.x(), screen.y(), screen.width(), screen.height()))],
            list_windows=lambda: [Device("window-a", "Sample A", (80, 70, 420, 310)),
                                  Device("window-b", "Sample B", (210, 110, 470, 360))],
            list_microphones=lambda: [Device("m", "Microphone")],
            list_cameras=lambda: [Device("c", "Sample camera"), Device("d", "Sample video input")],
        )
        self.shell = RecorderShell(
            self.settings, ROOT.parent/"dogsc"/"Resources", self.root, recent=lambda: [],
            open_file=self.opened.append, completed=lambda *a: self.records.append(a) or True,
            quit_app=lambda: self.quits.append(1), app_settings=lambda *a: None, backend=self.backend)
        self.shell.start()
        settle()

    def tearDown(self):
        s = self.shell
        if not s.shutdown():
            for i in range(100):
                settle(20)
                if s.phase == "idle":
                    s.shutdown()
                    break
        settle()
        sys.excepthook = self.old_hook
        self.temp.cleanup()
        if self.err: raise self.err[0][0].with_traceback(self.err[0][1])

    def wait(self, predicate, timeout=20):
        end = monotonic()+timeout
        while not predicate() and monotonic() < end and not self.err:
            settle(18)
            # QTest.qWait can retain the GIL on Windows. Give the encoder
            # worker a guaranteed opportunity to produce its synthetic clip.
            sleep(.008)
        self.assertTrue(predicate(), (self.shell.phase, self.err))

    def phase(self, state):
        self.wait(lambda: self.shell.phase == state)

    def test_standalone_bar_taskbar_and_capture_policy(self):
        s = self.shell
        s.show_bar()
        bar = s.bar
        self.assertEqual(bar.windowType(), Qt.WindowType.Window)
        self.assertEqual(bar.shortcut.windowType(), Qt.WindowType.Tool)
        self.assertFalse(bar.excluded or bar.shortcut.excluded)
        self.assertTrue(bar.windowFlags() & Qt.WindowType.WindowStaysOnTopHint)
        with patch.object(s, "exclude", return_value=True) as policy:
            s._set_phase("countdown")
            self.assertTrue(bar.excluded)
            policy.assert_any_call(bar)
            s._set_phase("starting")
            s._set_phase("recording")
            s._set_phase("paused")
            self.assertTrue(bar.excluded)
            s._set_phase("setup")
            policy.assert_any_call(bar, enabled=False)
            self.assertFalse(bar.excluded or bar.shortcut.excluded)
        with patch.object(s, "exclude", return_value=False):
            s._set_phase("starting")
            self.assertFalse(bar.excluded)
            s._set_phase("setup")
        s.hide_bar()
        s.show_bar(editor_open=True)
        self.assertEqual(bar.windowType(), Qt.WindowType.Tool)
        s.hide_bar()
        s.show_bar()
        self.assertEqual(bar.windowType(), Qt.WindowType.Window)
        self.assertFalse(bar.excluded)

    def test_welcome_caption_placement_colors_and_actions(self):
        home = self.shell.home
        replay = home.top.findChild(Action,"welcome.replay")
        note = home.bottom.layout().itemAt(1).widget()
        self.assertEqual(home.top.x()+replay.x()+replay.padding+replay.isize+replay.gap,
                         home.bottom.x()+note.x())
        with patch.object(self.shell,"replay_intro") as start:
            QTest.mouseClick(replay,Qt.MouseButton.LeftButton)
            start.assert_called_once_with(home)
        minimize, close = home.window_buttons
        self.assertEqual([b.objectName() for b in (minimize,close)], ["welcome.minimize","welcome.close"])
        for b, inset in ((minimize,28),(close,8)):
            self.assertEqual(b.geometry(), QRect(home.body.width()-home.px(inset)-home.px(12),
                                                 home.px(7),home.px(12),home.px(14)))
            self.assertFalse(b.geometry().intersects(home.top.geometry()))
            self.assertIs(home.body.childAt(b.geometry().center()), b)
        idle = {}
        for hover in (None, minimize, close, None):
            target = hover or home.body
            QTest.mouseMove(home.windowHandle(),target.mapTo(home,target.rect().center()))
            settle(15)
            for b, color in ((minimize,"#a6a6a6"),(close,"#ff5f57")):
                image = b.grab().toImage()
                x,y = image.width()//2,image.height()//2
                background = image.pixelColor(x, image.height()//4).name()
                self.assertNotEqual(image.pixelColor(x,y).name(),background)
                if b is hover:
                    self.assertEqual(background,color)
                else:
                    self.assertNotIn(background,("#a6a6a6","#ff5f57"))
                    self.assertEqual(image,idle.setdefault(b,image))
        QTest.mouseClick(minimize, Qt.MouseButton.LeftButton)
        settle()
        self.assertTrue(home.isMinimized())
        home.showNormal()
        settle()
        QTest.mouseClick(close, Qt.MouseButton.LeftButton)
        self.assertEqual(self.quits,[1])

    def test_intro_paints_welcome_portrait_before_removing_film(self):
        from PySide6.QtCore import QEvent, QObject
        from recorder import _opening

        s = self.shell
        for replay in (False, True):
            with self.subTest(replay=replay), patch.object(_opening, "LANDING_NS", 0):
                s.replay_intro(s.home if replay else None)
                film, dog = s.intro, s.home.portrait
                self.wait(lambda: film.landed)
                self.assertTrue(s.home.isVisible())
                self.assertFalse(dog.isVisible())
                events = []

                class Trace(QObject):
                    def eventFilter(self, widget, event):
                        if widget is dog and event.type() == QEvent.Type.Paint:
                            events.append("paint")
                        elif widget is film and event.type() == QEvent.Type.Hide:
                            events.append("hide")
                        return False

                trace = Trace()
                dog.installEventFilter(trace)
                film.installEventFilter(trace)
                film.finish()
                dog.removeEventFilter(trace)
                film.removeEventFilter(trace)
                self.assertTrue(dog.isVisible())
                self.assertIn("hide", events)
                self.assertIn("paint", events[:events.index("hide")])

    def test_startup_and_modes(self):
        s = self.shell
        self.assertEqual(s.phase, "home")
        self.assertEqual(s.home.accessibleIdentifier(),"cn.laogou.dogsc.permission-onboarding")
        self.assertEqual(s.home.body.accessibleIdentifier(),"recorder.permission-gate")
        self.assertEqual(s.home.body.findChild(Action,"welcome.open").detail,"Ctrl+O")
        with patch.object(s,"open_choice") as opened:
            QTest.keyClick(s.home,Qt.Key.Key_O,Qt.KeyboardModifier.ControlModifier)
            opened.assert_called_once_with(None)
        s.replay_intro(s.home)
        self.assertIsNotNone(s.intro)
        QTest.keyClick(s.intro, Qt.Key.Key_Escape)
        self.assertIsNone(s.intro)
        if SCREENSHOTS:
            # The standard offscreen platform advertises an 800-pixel screen.
            # Supply the size of a typical Windows display for the unscaled home.
            screen = SimpleNamespace(availableGeometry=lambda: QRect(0, 0, 1440, 900))
            w = Welcome(s, screen=screen)
            w.present(False)
            settle()
            snapshot("home", [(w, 10, 10)], (w.width()+20, w.height()+20))
            w.hide()
            w.deleteLater()
        QTest.keyClick(s.home, Qt.Key.Key_Return)
        settle()
        self.assertEqual((s.bar.body.width(), s.bar.body.height()), (358, 56))
        self.assertEqual(s.bar.body.accessibleIdentifier(),"recorder.phase.setup")
        self.assertEqual(s.bar.accessibleIdentifier(),"cn.laogou.dogsc.main-window")
        shot = (s.bar.shortcut, (440-s.bar.shortcut.width())//2, 74)
        snapshot("recorder", [(s.bar, 24, 8), shot], (440, 151))
        before = FakePreview.starts
        for mode in ("window", "region", "device", "camera", "display"):
            QTest.mouseClick(s.bar.wheel, Qt.MouseButton.LeftButton, pos=QPoint(15, 20))
            self.assertEqual(s.mode, mode)
            source = "area" if mode == "region" else mode
            self.assertEqual(s.bar.ready.accessibleIdentifier(),"recorder.capture-source."+source)
            self.assertEqual(s.bar.inputs[0].accessibleIdentifier(),"recorder.config.microphone")
            audio = "camera-beauty" if mode=="camera" else "system-audio"
            self.assertEqual(s.bar.inputs[2].accessibleIdentifier(),"recorder.config."+audio)
        self.assertEqual(FakePreview.starts, before)
        QTest.mouseClick(s.bar.wheel, Qt.MouseButton.LeftButton, pos=QPoint(82, 6))
        self.assertEqual(s.mode, "camera")
        s.show_bar(True)
        QTest.keyClick(s.bar, Qt.Key.Key_Escape)
        self.assertEqual(s.phase, "idle")
        self.assertFalse(s.bar.isVisible())

    def test_welcome_recent_popover_opens_only_the_chosen_project(self):
        from studio.editor_tools import EditorActionMenu
        from studio.popover import EditorPopover
        s = self.shell
        files = [self.root/"A & B.dogscproject"/"project.json",self.root/"回看.dogscproject"]
        files.extend(self.root/f"Demo {i}.dogscproject" for i in range(10))
        s._recent = lambda:files
        home = s.home
        home.refresh()
        settle()
        home.recent_button.click()
        panel = home._recent_menu
        self.assertIsInstance(panel,EditorPopover)
        self.assertIsInstance(panel.content,EditorActionMenu)
        rows = panel.content.rows
        self.assertEqual(len(rows),10)
        self.assertEqual([row.text() for row in rows[:2]],["A & B","回看"])
        self.assertEqual(rows[1].accessibleName(),"回看")
        self.assertEqual(panel.edge,"bottom")
        QTest.keyClick(panel,Qt.Key.Key_Escape)
        self.assertIsNone(home._recent_menu)
        self.assertEqual(self.opened,[])
        home.recent_button.click()
        QTest.keyClick(home._recent_menu.content.rows[1],Qt.Key.Key_Return)
        self.assertIsNone(home._recent_menu)
        self.assertEqual(self.opened,[files[1]])
        home.recent_button.click()
        home.refresh()
        settle()
        self.assertIsNone(home._recent_menu)
        self.assertEqual(self.opened,[files[1]])

    def test_welcome_open_states_project_name_and_menu_return(self):
        s = self.shell
        package = self.root/"One.dogscproject"
        package.mkdir()
        manifest = package/"project.json"
        manifest.write_text("{}",encoding="utf8")
        s._recent = lambda:[manifest, self.root/"Two.dogscproject"]
        home = s.home
        home.refresh()
        settle()
        self.assertEqual(home.page.findChild(Action,"welcome.resume").detail,"One")
        states=[]
        def observe():
            states.append((s.is_busy(),home.opening,home.page.findChild(Action,"welcome.opening").text()))
            QTest.keyClick(home,Qt.Key.Key_Return)
            states.append(s.phase)
        QTimer.singleShot(12,home,observe)
        result=home.run_open(lambda progress,cancel:(sleep(.13),42)[1])
        self.assertEqual(result,42)
        self.assertEqual(states,[(True,True,"正在打开项目"),"home"])
        self.assertFalse(s.is_busy())
        home.failed_open(manifest,"Test failure")
        settle()
        self.assertEqual(home.page.objectName(),"welcome.open.error")
        self.assertIn("One",[a.text() for a in home.page.findChildren(QLabel)])
        self.assertIn("Test failure",[a.text() for a in home.page.findChildren(QLabel)])
        home.page.findChild(Action,"welcome.open").click()
        self.assertEqual(self.opened,[None])
        QTimer.singleShot(10,home,lambda:QTest.keyClick(home,Qt.Key.Key_Escape))
        self.assertIsNone(home.run_open(lambda progress,cancel:(sleep(.12),1)[1]))
        self.assertEqual(home.open_error,("One","Test failure"))
        QTest.keyClick(home,Qt.Key.Key_Escape)
        self.assertIsNone(home.open_error)
        self.assertEqual(s.phase,"home")
        self.assertEqual(home.page.findChild(Action,"welcome.resume").detail,"One")

    def test_welcome_host_handles_missing_and_import_error_in_place(self):
        import app
        import motion
        s = self.shell
        host = SimpleNamespace(shell=s,editor=None,settings=self.settings,busy=False,quitting=False,
                               switching=False,bridge=None,stage=None,project_window=None,
                               resources=s.resources,cache_dir=self.root/"cache")
        path=self.root/"Sample.dogscproject"
        with patch.object(app,"alerts",side_effect=AssertionError("unexpected modal")), \
             patch.object(app.Progress,"run",side_effect=AssertionError("unexpected progress window")), \
             patch.object(app.logging,"exception"), \
             patch.object(app.storage,"load",return_value=({"clips":[{"html_path":"synthetic"}]},None,[])), \
             patch.object(motion,"prepare_project_motion",side_effect=ValueError("offline test")) as render:
            self.assertFalse(app.Host.open_file(host,path))
            self.assertEqual(s.home.open_error[0],"Sample")
            self.assertFalse(host.busy)
            path.mkdir()
            (path/"project.json").write_text("{}",encoding="utf8")
            self.assertFalse(app.Host.open_file(host,path))
            self.assertEqual(s.home.open_error,("Sample","offline test"))
            render.assert_called_once()
            self.assertEqual(s.phase,"home")
            self.assertFalse(host.busy or s.is_busy())

    def test_welcome_and_wheel_sample_original_motion(self):
        import ui_motion
        s = self.shell
        portrait=s.home.portrait
        portrait._target((.5,-.375,1.))
        portrait.tilt.setCurrentTime(83)
        self.assertAlmostEqual(portrait.heat,ui_motion.value("standard",.083))
        self.assertAlmostEqual(portrait.xshift,.5*portrait.heat)
        self.assertFalse(portrait.grab().isNull())
        portrait._target((0.,0.,0.))
        self.assertEqual(portrait.tilt.name,"envelope")
        self.wait(lambda:not portrait.tilt.state().value)
        self.assertEqual((portrait.heat,portrait.xshift,portrait.yshift),(0.,0.,0.))
        toggle=s.home.appearance
        toggle.click()
        self.assertIs(s.home.appearance,toggle)
        self.assertTrue(s.theme.dark)
        self.wait(lambda:not toggle.phase.state().value)
        self.assertEqual(toggle.phase.current,1.)
        s.show_bar()
        wheel=s.bar.wheel
        wheel.roll(1)
        wheel.anim.setCurrentTime(61)
        self.assertAlmostEqual(wheel.pos_f,ui_motion.value("standard",.061))
        wheel.roll(-1)
        self.wait(lambda:not wheel.anim.state().value)
        self.assertEqual(wheel.pos_f,0.)
        self.assertEqual(s.mode,"display")

    def test_programmatic_source_updates_visible_wheel_and_accessibility(self):
        s = self.shell
        s.show_bar()
        wheel = s.bar.wheel
        for index,mode in enumerate(("display","window","region","device","camera","display")):
            s.set_mode(mode)
            self.assertEqual(int(wheel.pos_f) % 5,index % 5)
            self.assertEqual(wheel.accessibleDescription(),wheel.titles[index % 5])

    def test_wheel_width_momentum_and_original_key_transitions(self):
        from PySide6.QtCore import QEvent
        from PySide6.QtGui import QKeyEvent, QWheelEvent
        s = self.shell
        s.show_bar()
        for language, width in (("en",115), ("zh",90)):
            s.set_appearance("language",language)
            bar = s.bar
            wheel = bar.wheel
            self.assertEqual(wheel.geometry().getRect(),(8,8,width,40))
            self.assertEqual(bar.body.size().toTuple(),(268+width,56))
            for expected in ("window","region","device","camera","display"):
                QTest.keyPress(wheel,Qt.Key.Key_Down)
                self.assertEqual(s.mode,expected)
                QTest.keyRelease(wheel,Qt.Key.Key_Down)
                self.assertEqual(s.mode,expected)
                self.assertEqual(bar.body.size().toTuple(),(268+width,56))
            with patch.object(bar,"activateWindow") as focus:
                def wheel_by(amount, phase):
                    event = QWheelEvent(QPointF(12,16),QPointF(12,16),QPoint(0,amount),QPoint(),
                                        Qt.MouseButton.NoButton,Qt.KeyboardModifier.NoModifier,phase,False)
                    QApplication.sendEvent(wheel,event)
                wheel_by(-8,Qt.ScrollPhase.ScrollBegin)
                self.assertEqual(s.mode,"display")
                focus.assert_not_called()
                wheel_by(-18,Qt.ScrollPhase.ScrollUpdate)
                self.assertEqual(s.mode,"window")
                focus.assert_called_once()
                wheel_by(26,Qt.ScrollPhase.ScrollMomentum)
                self.assertEqual(s.mode,"display")
                focus.assert_called_once()
            with patch.object(s,"begin") as begin, patch.object(s,"open_choice") as opening:
                for key,mods in [(Qt.Key.Key_Return,Qt.KeyboardModifier.NoModifier),
                                 (Qt.Key.Key_O,Qt.KeyboardModifier.ControlModifier)]:
                    repeat=QKeyEvent(QEvent.Type.KeyPress,key,mods,"",True,1)
                    QApplication.sendEvent(bar,repeat)
                begin.assert_not_called()
                opening.assert_not_called()
                QTest.keyPress(bar,Qt.Key.Key_Enter,Qt.KeyboardModifier.KeypadModifier)
                begin.assert_called_once()
                QTest.keyRelease(bar,Qt.Key.Key_Enter,Qt.KeyboardModifier.KeypadModifier)
                begin.assert_called_once()

    def test_picker_visibility_and_capture_barrier(self):
        import ui_motion
        s=self.shell
        s.show_bar()
        s.set_pref("countdown",5)
        s.begin()
        self.phase("selecting")
        panel=s.selector.active
        panel._visibility.setCurrentTime(84)
        self.assertAlmostEqual(panel.windowOpacity(),ui_motion.value("selectionReveal",.084),delta=.005)
        alpha=panel.windowOpacity()
        QTest.keyClick(panel,Qt.Key.Key_Escape)
        self.assertEqual(s.phase,"setup")
        self.assertIn(panel,s._retiring)
        panel._visibility.setCurrentTime(82)
        self.assertAlmostEqual(panel.windowOpacity(),alpha*(1-ui_motion.value("selectionIn",.082)),delta=.005)
        s.begin()
        self.assertFalse(s._retiring)
        self.phase("selecting")
        panel=s.selector.active
        QTest.keyClick(panel,Qt.Key.Key_R,Qt.KeyboardModifier.ControlModifier)
        self.assertEqual(s.phase,"countdown")
        self.assertIn(panel,s._retiring)
        s.skip_countdown()
        self.assertFalse(s._retiring)
        self.phase("recording")
        s.stop()
        self.phase("review")
        self.assertTrue(s.complete("save"))

    def test_window_icon_checks_selected_pid_before_and_after_copy(self):
        import ctypes
        from capture import devices
        # Only the icon generated below is copied or destroyed. The HWND and
        # every response from the class/owner lookups are synthetic.
        source=QImage(32,32,QImage.Format.Format_ARGB32)
        source.fill(QColor("#20b4ab"))
        handle=source.toHICON()
        self.assertTrue(handle)
        caller=ctypes.WinDLL("user32")
        caller.DestroyIcon.argtypes=[ctypes.c_void_p]
        self.addCleanup(caller.DestroyIcon,handle)
        with patch.object(devices,"_pid") as owner, patch.object(devices.user,"GetClassLongPtrW") as lookup:
            owner.return_value=33
            self.assertIsNone(devices.confirmed_window_icon(7,44,QImage.fromHICON))
            lookup.assert_not_called()
            owner.return_value=44
            lookup.side_effect=[0,handle]
            icon=devices.confirmed_window_icon(7,44,QImage.fromHICON)
            self.assertEqual(icon.pixelColor(8,8).name(),"#20b4ab")
            self.assertEqual([c.args for c in lookup.call_args_list],[(7,-14),(7,-34)])
            lookup.side_effect=None
            lookup.return_value=handle
            for responses in ([44,55],[44,44,55]):
                owner.side_effect=responses
                self.assertIsNone(devices.confirmed_window_icon(7,44,QImage.fromHICON))

    def test_window_icon_only_follows_current_locked_target(self):
        s=self.shell
        s.show_bar()
        self.backend.confirmed_window_icon=lambda hwnd,pid,decode:None
        targets=[Device("7","A",(80,80,300,220),pid=10),Device("9","B",(400,140,280,320),pid=20)]
        picker=Selector(s,"window",self.backend.list_displays(),targets,lambda *_:None,lambda:None)
        picture=QImage(32,32,QImage.Format.Format_ARGB32)
        picture.fill(QColor("#20b4ab"))
        try:
            picker.show()
            panel=picker.active
            with patch.object(s.jobs,"run") as worker:
                picker.move(panel,110,100)
                worker.assert_not_called()
                picker.press(panel,110,100,Qt.KeyboardModifier.NoModifier)
                worker.assert_called_once()
                late=worker.call_args.args[1]
                picker.select_index(1)
                self.assertEqual(worker.call_count,2)
                latest=worker.call_args.args[1]
                late(picture,None)
                self.assertIsNone(picker.window_icon)
                latest(picture,None)
                self.assertIs(picker.window_icon,picture)
                picker.refresh()
                self.assertEqual(worker.call_count,2)
                panel.tools.shadow.fade.setCurrentTime(panel.tools.shadow.fade.duration())
                self.assertEqual(panel.tools.grab().toImage().pixelColor(29,28).name(),"#20b4ab")
                with patch.object(s,"selector",picker):
                    picker._catalogue([Device("9","B",(400,140,280,320),pid=66)],None)
                self.assertFalse(picker.locked)
                self.assertIsNone(picker.window_icon)
                latest(picture,None)
                self.assertIsNone(picker.window_icon)
        finally:
            picker.dispose()

    def test_window_picker_requires_an_explicit_lock_and_uses_process_identity(self):
        s = self.shell
        s.show_bar()
        s.set_mode("window")
        s.set_pref("countdown",5)
        self.backend.list_windows = lambda: [Device("7","Sample",(80,90,470,300),pid=44)]
        s.begin()
        self.phase("selecting")
        selector = s.selector
        panel = selector.active
        selector.move(panel,120,100)
        self.assertIsNotNone(selector.window)
        self.assertFalse(panel.tools.start.isEnabled())
        QTest.keyClick(panel,Qt.Key.Key_Return)
        self.assertFalse(selector.locked)
        self.assertEqual(s.phase,"selecting")
        QTest.keyClick(panel,Qt.Key.Key_Tab)
        self.assertTrue(selector.locked)
        selector._rect_update(selector.window,(102,120,500,311),None)
        self.assertEqual(selector.window.rect,(102,120,500,311))
        selector._catalogue([],RuntimeError("temporary"))
        self.assertTrue(selector.locked)
        selector._catalogue([Device("7","Sample",(120,120,500,311),pid=56)],None)
        self.assertFalse(selector.locked)
        self.assertIsNone(selector.window)
        QTest.keyClick(panel,Qt.Key.Key_Tab)
        QTest.keyClick(panel,Qt.Key.Key_R,Qt.KeyboardModifier.ControlModifier)
        self.assertEqual(s.phase,"countdown")
        self.assertTrue(selector.highlight)
        self.assertEqual(s.target.window_pid,56)
        # Recheck between confirmation and actual capture start. The HWND
        # can be recycled while the countdown is still visible.
        from capture import devices
        from contextlib import nullcontext
        config = CaptureConfig(self.root, mode="window", target_id="7",window_pid=56)
        same = Device("7","Sample",(120,120,500,311),pid=56)
        with patch.object(devices,"physical_pixels",nullcontext), patch.object(devices,"_window_device") as resolve:
            resolve.return_value = same
            self.assertEqual(devices.resolve_desktop(config)[0],same)
            for invalid in (None,Device("7","Sample",(120,120,500,311),pid=44)):
                resolve.return_value = invalid
                with self.assertRaises(devices.CaptureError):
                    devices.resolve_desktop(config)
        self.assertFalse(panel.tools.isVisible())
        selector._catalogue([],None)
        self.assertEqual(s.phase,"setup")
        self.assertIsNone(s.recorder)

    def test_input_lists_wrap_and_scroll_as_one_menu_without_opening_hardware(self):
        from PySide6.QtWidgets import QScrollArea
        from PySide6.QtTest import QTest
        s = self.shell
        s.set_appearance("reduced_motion",True)
        s.show_bar()
        for topic, index in (("microphone",0),("camera",1)):
            with self.subTest(topic=topic):
                s.set_pref(topic+"_id","2")
                before = FakePreview.starts
                s.input_menu(index)
                self.wait(lambda:s.popup and not s.popup._loading)
                popup = s.popup
                if topic=="camera":
                    popup.page.findChild(Action,"menu.camera-choice").click()
                short = [Device(str(i),f"Sample {topic} {i}") for i in range(6)]
                popup._discovered(short[:2],None)
                settle()
                base = 64 if index==0 else 154
                self.assertEqual(popup.body.height(),base+2*36+2)
                self.assertFalse(popup.findChildren(QScrollArea))
                self.assertEqual([b.icon_name for b in popup.rows],["radio"]*2)
                self.assertEqual(popup.rows[1].y()-popup.rows[0].y(),38)
                QTest.keyClick(popup,Qt.Key.Key_Return)
                self.assertFalse(s.prefs.get(topic))
                self.assertEqual(FakePreview.starts,before)
                short[2] = Device("2","Sample Studio "+topic+" (Synthetic USB Input with a Long Display Name)")
                popup._discovered(short,None)
                settle()
                self.assertEqual(len(popup.rows),6)
                self.assertTrue(all(b.icon_name=="radio" for b in popup.rows))
                self.assertEqual(len(popup.rows[2]._title_lines),2)
                self.assertEqual(popup.rows[2].height(),46)
                self.assertEqual(popup.rows[2].toolTip(),short[2].name)
                self.assertEqual(popup.rows[2].accessibleName(),short[2].name)
                self.assertEqual(popup.page.height(),base+6*36+5*2+10)
                long = short + [Device(str(i),f"Test {topic} {i}") for i in range(6,56)]
                popup._discovered(long,None)
                settle()
                self.assertIsNotNone(popup.scroller)
                self.assertEqual(len(popup.findChildren(QScrollArea)),1)
                self.assertGreater(popup.scroller.verticalScrollBar().maximum(),0)
                QTest.keyClick(popup,Qt.Key.Key_Up)
                self.assertEqual(popup.focus_index,55)
                self.assertGreater(popup.scroller.verticalScrollBar().value(),0)
                self.assertFalse(s.prefs.get(topic))
                QTest.keyClick(popup,Qt.Key.Key_Return)
                self.wait(lambda:s.prefs.get(topic) and FakePreview.starts>before)
                self.assertEqual(s.prefs.get(topic+"_id"),"55")
                if topic=="microphone":
                    self.assertEqual(s.prefs.get("microphone_name"),long[55].name)
                popup.page.findChild(Action,"menu."+topic).click()
                self.assertFalse(s.prefs.get(topic))
                self.assertEqual(s.prefs.get(topic+"_id"),"55")
                s.close_menu()
                popup.select_device(0)
                self.assertFalse(s.prefs.get(topic))
                self.assertEqual(s.prefs.get(topic+"_id"),"55")
                self.wait(lambda:FakePreview.stops==FakePreview.starts)

    def test_empty_device_popover_refresh_and_late_selection_never_change_input(self):
        from threading import Event
        s=self.shell
        s.show_bar()
        for topic,index,preview in (("microphone",0,s.audio_preview),("camera",1,s.video_preview)):
            with self.subTest(topic=topic):
                ready=Event()
                self.addCleanup(ready.set)
                inventory=[]
                def scan():
                    ready.wait(4)
                    return list(inventory)
                setattr(self.backend,"list_"+topic+"s",scan)
                starts=FakePreview.starts
                s.input_menu(index)
                menu=s.popup
                if topic=="camera":
                    menu.page.findChild(Action,"menu.camera-choice").click()
                self.assertTrue(menu._loading)
                labels=[item.text() for item in menu.page.findChildren(QLabel)]
                self.assertIn(s.t("未发现设备","No Devices Found"),labels)
                menu._input_switch.click()
                self.assertFalse(menu._input_switch.isChecked())
                self.assertFalse(s.prefs.get(topic))
                ready.set()
                self.wait(lambda:not menu._loading)
                menu._input_switch.click()
                self.assertFalse(s.prefs.get(topic))
                self.assertEqual(FakePreview.starts,starts)
                inventory.append(Device("left","Synthetic left"))
                menu._scan_inputs()
                self.wait(lambda:not menu._loading and len(menu.rows)==1)
                expired=menu.rows[0]
                right=Device("right","Synthetic right")
                menu._discovered([right],None)
                expired.click()
                self.assertFalse(s.prefs.get(topic))
                self.assertIsNone(preview.source)
                menu._input_switch.click()
                self.wait(lambda:preview.source is not None and preview.source.active)
                self.assertEqual(preview.signature[0],"right")
                first=preview.source
                menu._discovered([right],None)
                self.assertIs(preview.source,first)
                menu._discovered(inventory,None)
                self.assertIsNone(preview.source)
                self.wait(lambda:not first.active)
                self.assertIsNone(menu.level)
                self.assertIsNone(menu.canvas)
                self.assertEqual(s.prefs.get(topic+"_id"),"right")
                menu._discovered([*inventory,right],None)
                self.wait(lambda:preview.source is not None and preview.source.active)
                self.assertEqual(preview.signature[0],"right")
                s.close_menu()
                menu._discovered(inventory,None)
                self.assertIsNone(preview.source)
                s.set_pref(topic,False)
                self.wait(lambda:FakePreview.stops==FakePreview.starts)

    def test_input_wave_and_scope_transitions_keep_focus_and_stop_sampling(self):
        import ui_motion
        s=self.shell
        s.show_bar()
        s.input_menu(0)
        menu=s.popup
        self.wait(lambda:bool(menu.rows))
        row=menu.rows[0]
        closed=menu.body.height()
        row.setFocus(Qt.FocusReason.TabFocusReason)
        row.click()
        self.assertIs(menu.focusWidget(),row)
        self.assertEqual(s.prefs.get("microphone_id"),"m")
        motion=menu._wave_motion
        motion.setCurrentTime(40)
        f=ui_motion.value("settle",.04)
        self.assertAlmostEqual(menu.level.view_opacity,f)
        self.assertEqual(menu._wave_slot.height(),max(0,round(58*f)-4))
        self.assertEqual(menu.level.y(),8-round(54*(1.-f)))
        motion.setCurrentTime(motion.duration())
        self.assertEqual(menu.body.height(),closed+58)
        self.assertEqual(menu.level.size().toTuple(),(246,40))
        self.assertTrue(menu.level._clock.isActive())
        menu._input_switch.click()
        self.assertIsNone(s.audio_preview.source)
        self.assertIsNone(menu.level)
        self.assertFalse(menu._wave._clock.isActive())
        motion.setCurrentTime(60)
        turning_off=motion.current
        menu._input_switch.click()
        self.assertAlmostEqual(motion.begin,turning_off)
        self.assertTrue(menu.level._clock.isActive())
        menu._input_switch.click()
        motion.setCurrentTime(motion.duration())
        self.assertEqual(menu.body.height(),closed)
        self.assertEqual(menu._wave.wave,[0.]*44)
        s.close_menu()
        s.set_pref("system_audio",True)
        s.input_menu(2)
        menu=s.popup
        all_audio=menu._scope_buttons["all"]
        window=menu._scope_buttons["window"]
        switch=menu._input_switch
        switch.click()
        self.assertIs(switch,menu._input_switch)
        self.assertFalse(all_audio.isEnabled())
        self.assertFalse(window.isEnabled())
        fade=menu._sound_fade
        fade.setCurrentTime(40)
        self.assertAlmostEqual(fade.current,1.-.6*f)
        self.assertAlmostEqual(all_audio.view_opacity*all_audio.disabled_opacity,fade.current)
        self.assertAlmostEqual(window.view_opacity*window.disabled_opacity,.4*fade.current)
        fade.setCurrentTime(fade.duration())
        self.assertAlmostEqual(window.disabled_opacity,.16)
        switch.click()
        self.assertTrue(all_audio.isEnabled())
        self.assertFalse(window.isEnabled())
        s.close_menu()
        s.set_appearance("reduced_motion",True)
        settle()
        s.input_menu(0)
        self.wait(lambda:bool(s.popup.rows))
        s.popup._input_switch.click()
        self.assertEqual(s.popup._wave_motion.current,1.)
        self.assertEqual(s.popup.body.height(),closed+58)
        s.close_menu()

    def test_popover_close_on_move_escape_and_native_hover_press_timing(self):
        import ui_motion
        s=self.shell
        s.show_bar()
        trigger=s.bar.inputs[3]
        s.input_menu(3)
        menu=s.popup
        self.assertEqual(trigger._presented.end,1.)
        button=menu.page.findChild(Action,"menu.file")
        button._hover_changed(True)
        button._wash.setCurrentTime(50)
        self.assertAlmostEqual(button._wash.current,ui_motion.value("hoverOut",.05))
        self.assertAlmostEqual(button._wash_alpha,.08)
        QTest.mousePress(button,Qt.MouseButton.LeftButton)
        button._press.setCurrentTime(50)
        self.assertAlmostEqual(button._press.current,ui_motion.value("contact",.05))
        self.assertEqual(menu.topic,"save")
        QTest.mouseRelease(button,Qt.MouseButton.LeftButton)
        self.assertEqual(menu.topic,"file")
        menu.title.setText("Synthetic")
        QTest.keyClick(menu.title,Qt.Key.Key_Escape)
        self.assertIsNone(s.popup)
        self.assertEqual(s.prefs.title,"Synthetic")
        self.assertEqual(trigger._presented.end,0.)
        s.input_menu(3)
        s.bar.move(s.bar.pos()+QPoint(2,0))
        self.assertIsNone(s.popup)

    def test_confirmed_window_audio_only_after_countdown_cancellation(self):
        from contextlib import nullcontext
        from capture import Recorder, recording
        s = self.shell
        device = Device("7","Private window title",(90,90,360,270),pid=44)
        self.backend.list_windows = lambda: [device]
        self.backend.confirmed_window = lambda hwnd,pid: (device,"Sample App")
        s.show_bar()
        s.set_mode("window")
        s.set_pref("countdown",5)
        s.set_pref("system_audio",True)
        s.input_menu(2)
        def choice():
            return s.popup.page.findChild(Action,"menu.scope.window")
        self.assertFalse(choice().isEnabled())
        choice().click()
        self.assertEqual(s.prefs.get("audio_scope"),"all")
        # Looking at the audio menu must not change the blue key's intent.
        s.begin()
        self.phase("selecting")
        self.assertFalse(s.selector.frame_only)
        s.selector.select_index(0)
        s.selector.confirm()
        self.assertEqual(s.phase,"countdown")
        s.cancel_countdown()
        self.wait(lambda: s.window_application=="Sample App")
        self.assertIsNone(s.recorder)
        self.assertFalse(list(self.root.glob("*.dogscproject")))
        s.input_menu(2)
        self.assertTrue(choice().isEnabled())
        self.assertEqual(choice().accessibleDescription(),"Sample App")
        self.assertEqual(choice().height(),46)
        self.assertEqual(s.popup.body.size().toTuple(),(290,148))
        self.assertNotIn(device.name,choice().accessibleDescription())
        choice().click()
        self.assertEqual(s.prefs.get("audio_scope"),"window")
        s.popup.page.findChild(Action,"menu.system_audio").click()
        self.assertFalse(choice().isEnabled())
        self.assertEqual(choice().disabled_opacity,.4)
        s.popup.page.findChild(Action,"menu.system_audio").click()
        # Reuse only the confirmed target. No second general discovery before lead-in.
        with patch.object(self.backend,"list_windows",side_effect=AssertionError("unexpected scan")) as scan:
            s.begin()
            self.phase("countdown")
            self.assertTrue(s.selector.highlight)
            self.assertTrue(s.selector.locked)
            self.assertEqual(s.selector.window,device)
            s.selector._poll_count = 7
            s.selector._refresh_catalogue()
            self.wait(lambda:not s.selector._pending)
            scan.assert_not_called()
            s.skip_countdown()
            self.phase("recording")
        config = s.recorder.config
        self.assertEqual((config.target_id,config.window_pid,config.audio_scope),("7",44,"window"))
        self.assertTrue(config.folder.stem.startswith("Sample App · "))
        self.assertNotIn(device.name,config.folder.name)
        self.assertTrue(config.system_audio)
        probe = Recorder(config)
        probe._target = device
        probe._paths["system_audio"] = self.root/"isolated.m4a"
        with patch.object(recording,"AudioInput") as opened, \
             patch.object(recording,"apartment",nullcontext), \
             patch.object(recording,"AudioWriter"), patch.object(probe,"_await_start",return_value=False):
            probe._audio_loop("system_audio")
            opened.assert_called_once_with(True,"",44)
            probe._target = Device("7","Expired")
            with self.assertRaises(recording.CaptureError):
                probe._audio_loop("system_audio")
            self.assertEqual(opened.call_count,1)
        s.stop()
        self.phase("review")
        self.assertTrue(s.complete("save"))
        self.assertIsNone(s.window_application)
        self.assertIsNone(s.target)
        self.assertFalse(any("Sample App" in str(self.settings.value(k)) for k in self.settings.allKeys()))
        s.input_menu(2)
        self.assertFalse(choice().isEnabled())

    def test_confirmed_window_refresh_rejects_stale_reply_and_wraps_names(self):
        s = self.shell
        device = Device("9","Sample",(90,90,360,270),pid=44)
        target = Target("window",device.id,device.name,window_pid=44)
        s.show_bar()
        s.set_mode("window")
        s._framed_window = target
        requests = []
        with patch.object(s.jobs,"run",side_effect=lambda query,done,**kw:requests.append(done)):
            s.refresh_window_app()
            s._forget_window()
            s._framed_window = target
            s.refresh_window_app()
            self.assertEqual(len(requests),2)
            requests[0](None,OSError("previous countdown"))
            self.assertIs(s._framed_window,target)
            requests[1]((device,"Sample App"),None)
        self.assertEqual(s.window_application,"Sample App")
        s.input_menu(2)
        row = s.popup.page.findChild(Action,"menu.scope.window")
        name = "Sample App " + "👩‍💻" * 40
        row.set_subtitle(name,87)
        self.assertEqual(row.accessibleDescription(),name)
        self.assertEqual(row.height(),60)
        self.assertEqual(len(row._subtitle),2)
        self.assertNotIn("\ufffd","".join(row._subtitle))
        self.assertTrue(row._subtitle[1].endswith("…"))

    def test_confirmed_window_preflight_failure_retry_and_replacement(self):
        s = self.shell
        device = Device("9","Sample",(90,90,360,270),pid=44)
        replacement = Device("9","New",(90,90,360,270),pid=56)
        self.backend.list_windows = lambda: [device]
        self.backend.confirmed_window = lambda hwnd,pid: (device,"Sample App")
        s.show_bar()
        s.set_mode("window")
        s.set_pref("countdown",0)
        with patch.object(FakeRecorder,"start",side_effect=OSError("synthetic failure")):
            s.begin()
            self.phase("selecting")
            s.selector.select_index(0)
            s.selector.confirm()
            self.wait(lambda:s.dialog and s.phase=="setup" and s.window_application=="Sample App")
        s.dialog.reject()
        self.wait(lambda:s.dialog is None)
        s.input_menu(2)
        s.popup.page.findChild(Action,"menu.scope.window").click()
        self.assertEqual(s.prefs.get("audio_scope"),"window")
        self.backend.list_windows = lambda: [replacement]
        self.backend.confirmed_window = lambda hwnd,pid: (replacement,"Different App")
        s.refresh_window_app()
        self.wait(lambda:s.window_application is None)
        self.assertFalse(s.popup.page.findChild(Action,"menu.scope.window").isEnabled())
        self.assertIsNone(s._framed_window)
        s.begin()
        self.phase("selecting")
        self.assertFalse(s.selector.locked)
        s.selector.select_index(0)
        s.selector.cancel()
        self.assertIsNone(s._framed_window)
        self.assertIsNone(s.recorder)
        s.set_pref("countdown",5)
        s.begin()
        self.phase("selecting")
        s.selector.select_index(0)
        s.selector.confirm()
        s.cancel_countdown()
        self.wait(lambda:s.window_application=="Different App")
        s.input_menu(2)
        app = s.popup.page.findChild(Action,"menu.scope.window")
        self.assertTrue(app.isEnabled())
        self.assertEqual(app.accessibleDescription(),"Different App")
        self.assertEqual(app.icon_name,"radio-on")
        self.assertEqual(s.popup.page.findChild(Action,"menu.scope.all").icon_name,"radio")
        self.assertEqual(s.prefs.capture_options(s._framed_window)["audio_scope"],"window")
        s.set_mode("region")
        self.assertIsNone(s._framed_window)
        self.assertIsNone(s.window_application)

    @unittest.skipUnless(os.name=="nt","Win32 process metadata")
    def test_confirmed_window_validates_pid_without_desktop_scan(self):
        from capture import devices
        from contextlib import nullcontext
        device = Device("7","Synthetic",(90,90,360,270),pid=44)
        def name(handle,flags,output,length):
            output.value = r"X:\Synthetic\Sample App.exe"
            return True
        with patch.object(devices,"physical_pixels",nullcontext), \
             patch.object(devices,"list_windows",side_effect=AssertionError("no desktop scan")), \
             patch.object(devices,"_window_device",return_value=device) as window, \
             patch.object(devices,"_pid",return_value=44) as pid, patch.object(devices,"kernel") as k:
            k.OpenProcess.return_value = 99
            k.QueryFullProcessImageNameW.side_effect = name
            self.assertEqual(devices.confirmed_window(7,44),(device,"Sample App"))
            k.OpenProcess.assert_called_once_with(0x1000,False,44)
            k.CloseHandle.assert_called_once_with(99)
            self.assertIsNone(devices.confirmed_window(7,43))
            window.assert_called_once_with(7)
            pid.side_effect = [44,56]
            self.assertIsNone(devices.confirmed_window(7,44))
            self.assertEqual(k.CloseHandle.call_count,2)

    @unittest.skipUnless(os.name=="nt","Win32 message-only test window")
    def test_confirmed_window_own_message_only_process(self):
        import ctypes
        from ctypes import wintypes as w
        from capture import devices
        # HWND_MESSAGE cannot be displayed, focused, enumerated as a desktop
        # surface, or captured. No desktop windows or capture APIs are opened.
        user = ctypes.WinDLL("user32", use_last_error=True)
        user.CreateWindowExW.argtypes = [
            w.DWORD, w.LPCWSTR, w.LPCWSTR, w.DWORD,
            ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
            w.HWND, w.HMENU, w.HINSTANCE, ctypes.c_void_p]
        user.CreateWindowExW.restype = w.HWND
        user.DestroyWindow.argtypes = [w.HWND]
        handle = user.CreateWindowExW(0,"STATIC","DogSC QA",0,0,0,0,0,w.HWND(-3),None,None,None)
        self.assertTrue(handle)
        try:
            pid = os.getpid()
            self.assertEqual(devices._pid(handle),pid)
            self.assertIsNone(devices.confirmed_window(handle,pid))
            device = Device(str(handle),"Synthetic",(90,90,360,270),pid=pid)
            # Substitute visibility and geometry only. The HWND, PID and
            # limited-information process handle all belong to this test.
            with patch.object(devices,"_window_device",return_value=device):
                source, app_name = devices.confirmed_window(handle,pid)
                self.assertEqual(source,device)
                self.assertEqual(app_name.casefold(),Path(sys.executable).stem.casefold())
        finally:
            self.assertTrue(user.DestroyWindow(handle))
        self.assertIsNone(devices.confirmed_window(handle,pid))

    def test_region_range_confirms_destination_not_animation(self):
        import ui_motion
        s = self.shell
        s.show_bar()
        s.set_mode("region")
        s.set_pref("countdown",5)
        s.begin()
        self.phase("selecting")
        selector=s.selector
        overlay=selector.active
        selector.box=Box(50,60,360,240)
        selector.refresh()
        self.assertTrue(overlay.tools.isVisible())
        selector.select_index(2)
        destination=selector.box.rect
        self.assertEqual(destination[2],destination[3])
        overlay._shape.setCurrentTime(52)
        overlay.tools._preset.setCurrentTime(52)
        self.assertAlmostEqual(overlay._shape.current,ui_motion.value("areaResize",.052))
        self.assertAlmostEqual(overlay.tools._preset.current,2*ui_motion.value("areaPreset",.052))
        self.assertNotEqual(round(overlay._box().width()),destination[2])
        QTest.keyClick(overlay,Qt.Key.Key_Return)
        self.assertEqual(s.phase,"countdown")
        self.assertEqual(s.target.region,destination)
        self.assertEqual(s.target.display_rect, overlay.display.rect)
        self.assertEqual(s.prefs.capture_options(s.target)["display_rect"], overlay.display.rect)
        self.assertIsNone(overlay._position)
        self.assertFalse(overlay.tools.isVisible())
        QTest.keyClick(s.bar,Qt.Key.Key_Escape)
        self.assertIsNone(s.recorder)

    def test_selection_available_frame_preserves_full_screen_and_native_edge(self):
        from PySide6.QtGui import QScreen
        s=self.shell
        s.show_bar()
        screen=self.app.primaryScreen()
        bounds=Box(0,0,1280,800)
        display=Device("TestSurface","TestSurface",bounds.rect)
        target=Device("42","TestSurface",bounds.rect,pid=81)
        pair=(screen,display,DisplayMapping(bounds,bounds))
        for mode,expected in (("region",QRect(367,725,546,51)),("window",QRect(437,22,406,56))):
            with patch("recorder.selection.pair_screens",return_value=[pair]), \
                 patch.object(QScreen,"availableGeometry",lambda _: QRect(0,31,1920,971)):
                picker=Selector(s,mode,[display],[target],lambda *_:None,lambda:None)
                panel=picker.active
                try:
                    panel.setGeometry(64,216,1280,800)
                    picker.show()
                    picker.window=None
                    picker.refresh()
                    self.assertEqual(panel._available(),QRectF(0,0,1280,786))
                    self.assertEqual(panel.hint.y(),371 if mode=="region" else 722)
                    if mode=="region":
                        picker.box=bounds
                    else:
                        picker.window=target
                        picker.locked=True
                    picker.refresh()
                    self.assertEqual(panel.tools.geometry(),expected)
                    if mode=="region":
                        self.assertEqual(picker.box,bounds)
                        image=panel.grab().toImage()
                        self.assertEqual([image.pixelColor(88,y).alpha() for y in range(4)],
                                         [234,26,6,0])
                finally:
                    picker.dispose()

    def test_selector_cancels_on_screen_change_before_start(self):
        self.assertEqual(self.app.platformName(),"offscreen")
        s = self.shell
        s.show_bar()
        s.set_mode("region")
        s.set_pref("countdown",5)
        for during_countdown in (False, True):
            s.begin()
            self.phase("selecting")
            selection = s.selector
            panel = selection.active
            selection.box = Box(40,40,320,180)
            selection.refresh()
            if during_countdown:
                selection.confirm()
                self.phase("countdown")
                panel.screen().logicalDotsPerInchChanged.emit(125.)
            else:
                panel.screen().geometryChanged.emit(QRect(-2560,-180,1707,960))
            self.phase("setup")
            self.assertFalse(selection._connections)
            self.assertIsNone(s.selector)
            self.assertIsNone(s.target)
            self.assertIsNone(s.recorder)
            self.assertIsNone(s.current_folder)

    def test_original_menu_transitions_retire_the_previous_page(self):
        import ui_motion
        s=self.shell
        s.show_bar()
        key=s.bar.ready
        key._set_pressed(True)
        key._press.setCurrentTime(35)
        self.assertAlmostEqual(key._press.current,ui_motion.value("barDown",.035))
        key._set_pressed(False)
        self.assertEqual(key._press.name,"barUp")
        s.input_menu(3)
        menu=s.popup
        settle()
        menu.navigate("file")
        self.assertTrue(menu._retiring.testAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents))
        menu._out.setCurrentTime(22)
        self.assertAlmostEqual(menu._out.current,1.-ui_motion.value("monoOut",.022))
        menu.anim.setCurrentTime(46)
        self.assertEqual(menu.anim.current,0.)
        # The return action remains usable even before the first transition settles.
        menu.navigate("save")
        self.wait(lambda:menu._retiring is None and not menu.anim.state().value)
        self.assertIsNone((menu.scroller or menu.page).graphicsEffect())
        self.assertEqual(menu.topic,"save")
        s.close_menu()
        s.show_settings()
        prefs=s.settings_dialog
        settle()
        self.assertEqual(prefs._page_view.geometry(),prefs._viewport.rect())
        for key in ("recording","overview","general","overview"):
            prefs.navigate(key)
            self.wait(lambda:prefs._old_page is None)
            self.assertEqual(prefs._page_view.geometry(),prefs._viewport.rect())
        prefs.close()

    def test_original_quit_label_and_action(self):
        from recorder.paint import quit_label
        s = self.shell
        s.show_bar()
        for language, width in (("zh", 117), ("en", 120)):
            for dark in (False, True):
                for scale in (1, 2):
                    image = quit_label(language, dark, scale)
                    self.assertEqual(image.devicePixelRatio(), scale)
                    self.assertEqual(image.height(), 32 * scale)
                    self.assertTrue(image.hasAlphaChannel())
                    self.assertTrue(abs(image.deviceIndependentSize().width() + 24 - width) <= 1)
                s.set_appearance("language", language)
                s.set_appearance("theme", "dark" if dark else "light")
                s.input_menu(3)
                button = s.popup.page.findChild(Action, "menu.quit")
                self.assertEqual(button.size().toTuple(), (width, 32))
                self.assertEqual(button.accessibleName(), "退出DogSC" if language=="zh" else "Quit DogSC")
                button.click()
                settle()
                self.assertIsNone(s.popup)
        self.assertEqual(self.quits, [1]*4)

    def test_file_quality_animation_preserves_title_and_hidden_compact_preference(self):
        import ui_motion
        s=self.shell
        s.show_bar()
        s.set_mode("window")
        s.set_pref("codec","hevc")
        s.set_pref("compact_window",True)
        s.input_menu(3)
        menu=s.popup
        menu.navigate("file")
        self.wait(lambda:not menu.anim.state().value)
        name=menu.title
        name.setText("A Sample")
        name.setCursorPosition(4)
        self.assertTrue(menu._compact.isVisible())
        menu.page.findChild(Action,"menu.codec.h264").click()
        self.assertFalse(menu._compact.isVisible())
        initial=menu.page.height()
        menu._quality.click()
        menu._quality_motion.setCurrentTime(50)
        menu._quality_opacity.setCurrentTime(50)
        self.assertEqual(menu._quality_opacity.current,0.)
        self.assertAlmostEqual(menu._quality.trailing_angle,180*ui_motion.value("overlayTracks",.05))
        self.wait(lambda:not menu._quality_motion.state().value)
        self.assertEqual(menu.page.height(),initial+116)
        self.assertTrue(menu._quality_rows["1080p"].isVisible())
        menu._quality_rows["1080p"].click()
        self.wait(lambda:not menu._quality_motion.state().value)
        self.assertEqual(menu.page.height(),initial)
        self.assertEqual(s.prefs.get("resolution"),"1080p")
        menu.page.findChild(Action,"menu.codec.hevc").click()
        self.assertIs(name,menu.title)
        self.assertEqual((name.text(),name.cursorPosition()),("A Sample",4))
        self.assertTrue(menu._compact.isVisible() and s.prefs.get("compact_window"))
        s.close_menu()

    def test_mic_history_only_uses_the_enabled_meter_and_resets_on_close(self):
        import ui_motion
        from recorder.widgets import Level
        meter=Level(self.shell.theme,bars=44)
        self.addCleanup(meter.close)
        meter.show()
        self.assertEqual(meter._clock.interval(),50)
        self.assertTrue(meter._clock.isActive())
        meter._clock.stop()
        self.assertEqual(meter.wave,[0.]*44)
        for v in (1.2,-1.,.25,.55):
            meter.value(v,True)
            meter._sample()
        self.assertEqual(meter.wave[-4:],[1.,0.,.25,.55])
        meter.value(.6,False)
        meter._sample()
        self.assertEqual(meter.wave[-1],0.)
        self.assertFalse(meter.grab().isNull())
        meter.hide()
        self.assertFalse(meter._clock.isActive())
        self.assertEqual(meter.wave,[0.]*44)
        meter.show()
        self.assertTrue(meter._clock.isActive())

        live=Level(self.shell.theme)
        self.addCleanup(live.close)
        live.show()
        live.value(.6,True)
        live._meter.setCurrentTime(42)
        self.assertAlmostEqual(live._meter.current,.6*ui_motion.value("level",.042))
        self.assertFalse(live.grab().isNull())
        self.assertFalse(live.wave)

    def test_selector_transport_modifiers_are_scoped(self):
        from PySide6.QtCore import QEvent
        from PySide6.QtGui import QKeyEvent
        s, K, M = self.shell, Qt.Key, Qt.KeyboardModifier
        def repeat(view, key, modifiers=M.NoModifier):
            self.app.sendEvent(view, QKeyEvent(QEvent.Type.KeyPress, key, modifiers, "", True))

        s.show_home()
        for mods in (M.ShiftModifier,M.AltModifier,M.ControlModifier,M.MetaModifier):
            QTest.keyClick(s.home,K.Key_Return,mods)
        self.assertEqual(s.phase, "home")
        QTest.keyClick(s.home,K.Key_Enter,M.KeypadModifier)
        self.phase("setup")
        s.set_pref("countdown",5)
        for mods in (M.ShiftModifier,M.AltModifier,M.ControlModifier,M.MetaModifier):
            QTest.keyClick(s.bar,K.Key_Return,mods)
            QTest.keyClick(s.bar,K.Key_Space,mods)
        QTest.keyClick(s.bar,K.Key_Escape)
        repeat(s.bar,K.Key_Return)
        self.assertEqual(s.phase,"setup")
        QTest.keyClick(s.bar,K.Key_Enter,M.KeypadModifier)
        self.phase("selecting")
        display = s.selector.active
        QTest.keyClick(display,K.Key_Return)
        QTest.keyClick(display,K.Key_Enter,M.KeypadModifier)
        QTest.keyClick(display,K.Key_Space)
        repeat(display,K.Key_R,M.ControlModifier)
        self.assertEqual(s.phase,"selecting")
        QTest.keyClick(display,K.Key_R,M.ControlModifier)
        self.assertEqual(s.phase,"countdown")
        repeat(s.bar,K.Key_Escape)
        QTest.keyClick(s.bar,K.Key_Space)
        QTest.keyClick(s.bar,K.Key_Enter,M.ShiftModifier|M.KeypadModifier)
        self.assertEqual(s.phase,"countdown")
        QTest.keyClick(s.bar,K.Key_Escape)
        self.assertEqual(s.phase,"setup")

        s.set_mode("region")
        s.begin()
        self.phase("selecting")
        overlay = s.selector.active
        QTest.keyClick(overlay,K.Key_2)
        bounds = s.selector.box
        self.assertIsNotNone(bounds)
        for mods in (M.ShiftModifier,M.AltModifier,M.ControlModifier,M.MetaModifier):
            QTest.keyClick(overlay,K.Key_R,mods)
            QTest.keyClick(overlay,K.Key_3,mods)
            QTest.keyClick(overlay,K.Key_Return,mods)
        repeat(overlay,K.Key_Return)
        repeat(overlay,K.Key_3)
        repeat(overlay,K.Key_Escape)
        self.assertEqual(s.phase,"selecting")
        self.assertEqual(s.selector.box,bounds)
        width = overlay.tools.fields[0]
        width.setFocus()
        QTest.keyClick(width,K.Key_Space)
        QTest.keyClick(width,K.Key_Escape)
        self.assertEqual(s.phase,"selecting")
        QTest.keyClick(overlay,K.Key_Space,M.ShiftModifier)
        self.assertEqual(s.phase,"countdown")
        s.cancel_countdown()
        s.set_mode("window")
        s.begin()
        self.phase("selecting")
        picker, panel = s.selector, s.selector.active
        picker.window = picker.windows[0]
        self.assertFalse(picker.locked)
        QTest.keyClick(panel,K.Key_Return,M.ShiftModifier)
        self.assertEqual(s.phase, "selecting")
        QTest.keyClick(panel,K.Key_Tab)
        self.assertEqual(picker.window, picker.windows[0])
        self.assertTrue(picker.locked)
        QTest.keyClick(panel,K.Key_Tab,M.ShiftModifier)
        self.assertEqual(picker.window, picker.windows[-1])
        repeat(panel,K.Key_Space)
        QTest.keyClick(panel,K.Key_R,M.ShiftModifier|M.ControlModifier)
        self.assertEqual(s.phase,"selecting")
        QTest.keyClick(panel,K.Key_Enter,M.ShiftModifier|M.KeypadModifier)
        self.assertEqual(s.phase,"countdown")
        s.cancel_countdown()
        self.assertIsNone(s.recorder)
        self.assertFalse(list(self.root.glob("*.dogscproject")))

    def test_studio_does_not_consume_global_transport_keys(self):
        s, K, M = self.shell, Qt.Key, Qt.KeyboardModifier
        s.show_bar()
        s.set_pref("countdown",5)
        s.set_pref("memo","Read this line")
        s.set_pref("studio_prompt",True)
        s.camera_studio()
        studio=s.studio
        self.wait(lambda:studio.ready)
        s.memo.begin_editing()
        QTest.keyClick(s.memo.editor,K.Key_Enter,M.KeypadModifier|M.ControlModifier)
        self.assertFalse(s.memo.editing)
        s.memo.begin_editing()
        studio.record.setFocus(Qt.FocusReason.TabFocusReason)
        QTest.keyClick(studio.record,K.Key_Return,M.ControlModifier)
        self.assertFalse(s.memo.editing)
        QTest.keyClick(studio.record,K.Key_Space,M.AltModifier)
        QTest.keyClick(studio.record,K.Key_Enter,M.MetaModifier|M.KeypadModifier)
        QTest.keyClick(studio,K.Key_Return)
        QTest.keyClick(studio,K.Key_Space)
        QTest.keyClick(s.bar,K.Key_Enter,M.KeypadModifier)
        self.assertEqual(s.phase,"studio")
        studio.record.click()
        self.assertEqual(s.phase,"countdown")
        QTest.keyClick(studio,K.Key_Return,M.ControlModifier)
        QTest.keyClick(studio,K.Key_Space)
        self.assertEqual(s.phase,"countdown")
        QTest.keyClick(studio,K.Key_Enter,M.KeypadModifier)
        self.phase("recording")
        QTest.keyClick(studio,K.Key_Space)
        QTest.keyClick(studio,K.Key_Return)
        self.assertEqual((s.phase,s.recorder.state),("recording","recording"))
        studio.record.click()
        self.phase("review")
        self.assertTrue(s.complete("save"))

    def test_selection_shortcuts(self):
        s = self.shell
        s.show_bar()
        s.set_mode("region")
        s.begin()
        self.phase("selecting")
        overlay = s.selector.active
        QTest.mousePress(overlay, Qt.MouseButton.LeftButton, pos=QPoint(120, 180))
        QTest.mouseMove(overlay, QPoint(620, 410))
        QTest.mouseRelease(overlay, Qt.MouseButton.LeftButton, pos=QPoint(620, 410))
        QTest.keyClick(overlay, Qt.Key.Key_2)
        old = s.selector.box
        QTest.keyClick(overlay, Qt.Key.Key_Right, Qt.KeyboardModifier.ShiftModifier)
        self.assertEqual(s.selector.box.x-old.x, 10)
        width, height = overlay.tools.fields
        width.setFocus()
        width.selectAll()
        QTest.keyClicks(width, "320")
        QTest.keyClick(width, Qt.Key.Key_Return)
        self.assertEqual((s.selector.box.w, s.selector.box.h), (320, 180))
        self.assertEqual(s.phase, "selecting")
        QTest.keyClick(overlay, Qt.Key.Key_Escape)
        self.assertEqual(s.phase, "setup")
        s.set_mode("window")
        s.set_pref("countdown", 5)
        s.begin()
        self.phase("selecting")
        QTest.keyClick(s.selector.active, Qt.Key.Key_2)
        self.assertEqual(s.selector.window.id, "window-b")
        QTest.keyClick(s.selector.active, Qt.Key.Key_Return)
        self.assertEqual(s.phase, "countdown")
        QTest.keyClick(s.bar, Qt.Key.Key_Escape)
        self.assertEqual(s.phase, "setup")
        self.assertFalse(list(self.root.glob("*.dogscproject")))

    def test_capture_pause_review_and_handoff(self):
        s = self.shell
        s.show_bar()
        s.prefs.title = "DogSC · Windows"
        s.set_pref("countdown", 3)
        QTest.keyClick(s.bar, Qt.Key.Key_Return)
        self.phase("selecting")
        QTest.keyClick(s.selector.active, Qt.Key.Key_R, Qt.KeyboardModifier.ControlModifier)
        self.phase("countdown")
        self.assertEqual(s.bar.body.accessibleIdentifier(),"recorder.phase.preparing")
        QTest.keyClick(s.bar, Qt.Key.Key_Return)
        self.phase("recording")
        self.assertEqual(s.bar.body.accessibleIdentifier(),"recorder.phase.recording")
        self.assertEqual(s.bar.pause.accessibleIdentifier(),"recorder.recording.pause-resume")
        self.assertEqual(s.bar.pause.accessibleName(),"暂停录制")
        self.assertEqual(s.bar.end.accessibleIdentifier(),"recorder.recording.stop")
        take = s.recorder
        self.assertNotEqual(take.start_thread, current_thread().name)
        self.assertEqual(take.config.folder.stem,"DogSC · Windows")
        self.assertEqual(take.config.codec, "hevc")
        self.assertEqual(take.config.fps, 60)
        self.assertTrue(take.config.system_audio)
        self.assertIsNone(take.config.microphone)
        self.assertIsNone(take.config.camera)
        s.hotkey("marker")
        QTest.keyClick(s.bar, Qt.Key.Key_Space)
        self.phase("paused")
        self.assertEqual(s.bar.pause.accessibleIdentifier(),"recorder.recording.pause-resume")
        self.assertEqual(s.bar.pause.accessibleName(),"继续录制")
        s.hotkey("pause")
        self.phase("recording")
        s.bar.toggle_compact()
        self.wait(lambda: s.bar.body.width() == 162)
        self.assertEqual(s.bar.body.height(), 40)
        QTest.keyClick(s.bar, Qt.Key.Key_Return)
        self.phase("review")
        self.assertNotEqual(take.stop_thread, current_thread().name)
        self.wait(lambda: s.review.canvas.image is not None)
        self.assertEqual(s.review.body.width(), 358)
        self.assertEqual(s.review.accessibleIdentifier(),"dogsc.recording-completion")
        self.assertEqual(s.review.body.accessibleIdentifier(),"recording.completion.card")
        for name in ("again","save","edit"):
            self.assertEqual(getattr(s.review,name).accessibleIdentifier(),"recording.completion."+name)
        s.review.toggle_play()
        self.wait(lambda: s.review.position > .25)
        s.review.toggle_play()
        s.review.seek_to(1000)
        settle(90)
        self.assertAlmostEqual(s.review.position, 1., delta=.10)
        snapshot("review", [(s.review, 12, 10)], (s.review.width()+24, s.review.height()+20))
        s.review.edit.click()
        self.phase("idle")
        result, markers, pos, edit = self.records[-1]
        self.assertTrue(result.screen.is_file())
        self.assertTrue(edit)
        self.assertEqual(markers, [.7])
        self.assertAlmostEqual(pos, 1., delta=.10)

    def test_review_inline_title_cancel_conflict_and_handoff(self):
        self._start_display()
        s = self.shell
        s.stop()
        self.phase("review")
        panel, old = s.review, s.current_folder
        self.wait(lambda: panel.canvas.image is not None)
        self.assertEqual(panel.name.accessibleIdentifier(), "recording.completion.name")
        self.assertEqual(panel.name.toolTip(), "点击重命名项目\n" + old.stem)
        self.assertEqual(panel.appearance.x() - panel.name.x() - panel.name.width(), 6)
        panel.name.click()
        self.assertEqual(panel.name_field.accessibleIdentifier(), "recording.completion.name.field")
        self.assertEqual(panel.name_field.selectedText(), old.stem)
        QTest.keyClicks(panel.name_field, "discarded")
        QTest.keyClick(panel.name_field, Qt.Key.Key_Escape)
        self.assertEqual(panel.name.text(), old.stem)
        self.assertEqual(s._review_title, old.stem)
        panel.name.click()
        panel.name_field.setText(" ../Cut:01.dogscproject ")
        QTest.keyClick(panel.name_field, Qt.Key.Key_Return)
        self.assertEqual(panel.name.text(), "-Cut-01")
        self.assertTrue(old.is_dir())
        taken = old.with_name("-Cut-01.dogscproject")
        taken.mkdir()
        panel.edit.click()
        self.phase("idle")
        result = self.records[-1][0]
        self.assertTrue(result.screen.is_file())
        self.assertEqual(result.screen.parent.parent.name, "-Cut-01-2.dogscproject")
        self.assertTrue(taken.is_dir())
        self.assertFalse(old.exists())

    def test_fullscreen_setup_review_and_wheel_preserve_foreground(self):
        from PySide6.QtGui import QWheelEvent
        s = self.shell
        s.show_bar()
        with patch("recorder.widgets._over_fullscreen", return_value=True), patch.object(
                s.bar, "activateWindow") as focus:
            s.bar.present(True)
            self.assertTrue(s.bar.testAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating))
            self.assertTrue(s.bar.isVisible())
            event = QWheelEvent(QPointF(12, 16), QPointF(12, 16), QPoint(0, -26), QPoint(),
                                Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier,
                                Qt.ScrollPhase.ScrollUpdate, False)
            QApplication.sendEvent(s.bar.wheel, event)
            self.assertEqual(s.mode, "window")
            s._restore_device_setup()
            s._bring_active()
            focus.assert_not_called()
            s.set_mode("display")
        self._start_display()
        with patch("recorder.widgets._over_fullscreen", return_value=True):
            s.stop()
            self.phase("review")
            self.assertTrue(s.review.testAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating))
            self.assertTrue(s.review.isVisible())
        s.review.present(True)
        self.assertFalse(s.review.testAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating))

    def test_agent_area_picker_returns_to_setup_and_rechecks_window_identity(self):
        from recorder.agent_recording import perform
        s = self.shell
        host = SimpleNamespace(shell=s, busy=False, quitting=False, switching=False, editor=None, bridge=None)
        device = Device("7", "Synthetic", (90, 90, 360, 270), pid=44)
        self.backend.list_windows = lambda: [device]
        self.backend.confirmed_window = lambda hwnd, pid: (device, "Sample App")
        s.show_bar()
        selecting = perform(host, "recording_prepare", dict(source="area"))
        self.assertEqual(selecting["state"], "selecting")
        self.assertTrue(s.selector.frame_only)
        s.selector.box = Box(50, 60, 360, 240)
        s.selector.confirm()
        self.phase("setup")
        area = perform(host, "recording_status", {})
        self.assertEqual(area["area"], dict(x=50, y=60, width=360, height=240))
        self.assertTrue(area["canStart"])
        self.assertIsNone(s.recorder)
        window = perform(host, "recording_prepare", dict(source="window", targetId=7))
        self.assertEqual(window["application"], "Sample App")
        self.assertNotEqual(window["planId"], area["planId"])
        self.backend.confirmed_window = lambda hwnd, pid: (Device("7", "Other", device.rect, pid=45), "Other")
        with self.assertRaisesRegex(ValueError, "expired"):
            perform(host, "recording_start", dict(planId=window["planId"]))
        self.assertIsNone(s.recorder)

    def test_control_visible_bar_fresh_plan_and_owned_take(self):
        from recorder.agent_recording import perform
        s = self.shell
        host = SimpleNamespace(shell=s, busy=False, quitting=False, switching=False, editor=None, bridge=None)
        self.backend.list_displays = lambda: [Device("23", "Display", (0, 0, 640, 480))]
        with self.assertRaises(ValueError):
            perform(host, "recording_prepare", dict(source="display", targetId=23))
        s.show_bar()
        plan = perform(host, "recording_prepare", dict(source="display", targetId=23))
        self.assertEqual(plan["state"], "ready")
        self.assertEqual(plan["displayId"], 23)
        s.prefs.title = "Revised"
        with self.assertRaises(ValueError):
            perform(host, "recording_start", dict(planId=plan["planId"]))
        plan = perform(host, "recording_status", {})
        args = dict(planId=plan["planId"])
        take = perform(host, "recording_start", args)["recordingId"]
        self.phase("recording")
        self.assertEqual(perform(host, "recording_start", args)["recordingId"], take)
        with self.assertRaises(ValueError):
            perform(host, "recording_control", dict(recordingId=plan["planId"], action="stop"))
        from studio.project_commands import perform as application
        for action, phase in (("pause", "paused"), ("resume", "recording"), ("stop", "review")):
            host.switching = action == "stop"
            application(host, "recording_control", dict(recordingId=take, action=action))
            self.phase(phase)
        self.assertFalse(application(host, "recording_status", dict(recordingId=take))["canEdit"])
        host.switching = False
        state = application(host, "recording_status", dict(recordingId=take))
        self.assertTrue(state["canEdit"])
        self.assertEqual(state["state"], "completed")
        perform(host, "recording_control", dict(recordingId=take, action="edit"))
        self.assertTrue(self.records[-1][-1])

    def test_manual_recording_and_window_only_audio_are_never_broadened(self):
        from recorder.agent_recording import perform
        from uuid import uuid4
        s = self.shell
        host = SimpleNamespace(shell=s, busy=False, quitting=False, switching=False, editor=None, bridge=None)
        s.show_bar()
        s.prefs.set("system_audio", True)
        s.prefs.set("audio_scope", "window")
        with self.assertRaisesRegex(ValueError, "audio scope"):
            perform(host, "recording_prepare", dict(source="display"))
        self.assertEqual(s.prefs.get("audio_scope"), "window")
        s.prefs.set("audio_scope", "all")
        self._start_display()
        self.assertFalse(perform(host, "recording_status", {})["controlled"])
        with self.assertRaises(ValueError):
            perform(host, "recording_control", dict(recordingId=str(uuid4()), action="stop"))
        self.assertEqual(s.phase, "recording")
        s.stop()
        self.phase("review")

    def _start_display(self):
        self.shell.show_bar()
        QTest.keyClick(self.shell.bar, Qt.Key.Key_Return)
        self.phase("selecting")
        QTest.keyClick(self.shell.selector.active, Qt.Key.Key_R, Qt.KeyboardModifier.ControlModifier)
        self.phase("recording")
        return self.shell.recorder

    def test_live_settings_toggle_only_the_camera_preview_and_next_audio_defaults(self):
        from PySide6.QtWidgets import QMenu
        s = self.shell
        s.prefs.set("camera",True)
        s.prefs.set("camera_overlay",True)
        s.prefs.set("microphone",True)
        s.prefs.set("system_audio",False)
        s.show_bar()
        s.capture_chosen(Target("window","window-a","Sample A"))
        self.phase("recording")
        take,overlay = s.recorder,s.overlay
        self.assertTrue(overlay.isVisible())
        self.assertEqual(take.config.microphone,"")
        with patch.object(QMenu,"exec") as menu:
            QTest.mouseClick(overlay,Qt.MouseButton.RightButton)
            menu.assert_not_called()
        QTest.keyClick(s.bar,Qt.Key.Key_Comma,Qt.KeyboardModifier.ControlModifier)
        settings = s.settings_dialog
        self.assertTrue(settings.excluded)
        settings.navigate("recording")
        with patch.object(s,"exclude",return_value=False):
            s.show_settings()
        self.assertIs(s.settings_dialog,settings)
        self.assertEqual(settings.section,"recording")
        toggle = lambda name: settings.page.findChild(Action,"settings."+name)
        toggle("microphone").click()
        toggle("system_audio").click()
        toggle("keyboard").click()
        take.mic_level = .69
        s.bar.refresh_live()
        self.assertTrue(s.bar.level.enabled)
        self.assertAlmostEqual(s.bar.level.level,.69)
        self.assertFalse(s.prefs.get("microphone"))
        self.assertTrue(s.prefs.get("system_audio"))
        self.assertEqual(take.config.microphone,"")
        self.assertFalse(take.config.system_audio)
        self.assertFalse(take.config.keyboard)
        toggle("camera_overlay").click()
        self.assertFalse(overlay.isVisible())
        self.assertFalse(toggle("camera_shape").isEnabled())
        self.assertIsNotNone(take.config.camera)
        toggle("camera_overlay").click()
        self.assertTrue(overlay.isVisible())
        self.assertTrue(toggle("camera_shape").isEnabled())
        s.set_pref("camera_shape","source")
        self.assertEqual(overlay.body.size().toTuple(),(312,186))
        s.set_pref("camera_shape","square")
        self.assertEqual(overlay.body.size().toTuple(),(264,264))
        self.assertEqual(overlay.canvas.radius,42)
        self.assertIs(s.recorder,take)
        self.assertEqual(take.state,"recording")
        settings.close()
        s.toggle_pause()
        s.show_settings()
        self.assertTrue(s.settings_dialog.isVisible())
        self.assertEqual(take.state,"paused")
        s.settings_dialog.close()
        s.stop()
        self.phase("review")
        self.assertTrue(s.complete("save"))

    def test_settings_while_recording_require_source_isolation_and_verified_exclusion(self):
        from recorder.settings import Settings
        s = self.shell
        take = self._start_display()
        with patch.object(Settings,"present") as show:
            for mode in ("display","region"):
                s.target = Target(mode,"display","Synthetic")
                take.config.mode = mode
                s.show_settings()
                self.assertIsNone(s.settings_dialog)
                s.toggle_pause()
                self.assertEqual(s.phase,"paused")
                with patch.object(s,"exclude",return_value=False):
                    s.show_settings()
                    self.assertIsNone(s.settings_dialog)
                take.state = "recording"
                s.show_settings()
                self.assertIsNone(s.settings_dialog)
                take.state = "paused"
                s.toggle_pause()
                self.assertEqual(s.phase,"recording")
            s.target = Target("window","window-a","Sample A")
            s.show_settings()
            self.assertIsNone(s.settings_dialog)
            take.config.mode = "window"
            with patch.object(s,"exclude",return_value=False):
                s.show_settings()
                self.assertIsNone(s.settings_dialog)
            show.assert_not_called()
        with patch.object(s,"exclude",side_effect=[True,False]):
            s.show_settings()
            self.assertIsNone(s.settings_dialog)
        self.assertIsNone(s.overlay)
        self.assertIs(s.recorder,take)
        s.stop()
        self.phase("review")
        self.assertTrue(s.complete("save"))

    def test_paused_screen_settings_guard_prompts_and_require_explicit_resume(self):
        from PySide6.QtWidgets import QDialog, QFileDialog, QMenu
        s = self.shell
        take = self._start_display()
        for mode in ("display","region"):
            with self.subTest(mode=mode):
                s.target = Target(mode,"display","Synthetic")
                take.config.mode = mode
                with patch.object(take,"pause"):
                    s.toggle_pause()
                    self.assertEqual(s.phase,"recording")
                    s.show_settings()
                    self.assertIsNone(s.settings_dialog)
                s.toggle_pause()
                self.assertEqual(take.state,"paused")
                with patch.object(s,"exclude",side_effect=[True,False]):
                    s.show_settings()
                    self.assertIsNone(s.settings_dialog)
                QTest.keyClick(s.bar,Qt.Key.Key_Comma,Qt.KeyboardModifier.ControlModifier)
                settings = s.settings_dialog
                self.assertTrue(settings.isVisible() and settings.excluded)
                settings.navigate("general")
                def outstanding(*args):
                    s.hotkey("pause")
                    s.bar.pause.click()
                    self.assertFalse(settings.close())
                    self.assertIs(s.settings_dialog,settings)
                    self.assertEqual((s.phase,take.state),("paused","paused"))
                    return ""
                with patch.object(take,"resume",wraps=take.resume) as resume:
                    with patch.object(QFileDialog,"getExistingDirectory",side_effect=outstanding) as pick:
                        s.choose_folder()
                        settings._library()
                        self.assertEqual(pick.call_count,2)
                    popup = QMenu(settings)
                    popup.addAction("Test")
                    popup.popup(settings.pos())
                    self.assertTrue(popup.isVisible())
                    s.toggle_pause()
                    popup.close()
                    modal = QDialog(settings)
                    modal.setModal(True)
                    modal.show()
                    s.toggle_pause()
                    modal.close()
                    self.assertIs(s.settings_dialog,settings)
                    s.hotkey("pause")
                    with patch("recorder.shell._settings_owner_enabled",return_value=False):
                        s.toggle_pause()
                    self.assertTrue(settings.isVisible())
                    with patch.object(settings,"_leave",return_value=False):
                        s.bar.pause.click()
                    self.assertTrue(settings.isVisible())
                    self.assertEqual((s.phase,take.state),("paused","paused"))
                    resume.assert_not_called()
                    settings.close()
                    settle()
                    self.assertIsNone(s.settings_dialog)
                    resume.assert_not_called()
                    s.hotkey("pause")
                    resume.assert_called_once()
                self.assertEqual((s.phase,take.state),("recording","recording"))
        s.stop()
        self.phase("review")
        self.assertTrue(s.complete("save"))

    def test_screen_resume_rechecks_after_closing_settings_and_ignores_reentrant_transport(self):
        from PySide6.QtWidgets import QDialog
        s = self.shell
        take = self._start_display()
        s.toggle_pause()
        s.show_settings()
        settings = s.settings_dialog
        late = QDialog()
        def closing():
            s.toggle_pause()
            late.show()
            return True
        try:
            with patch.object(settings,"_leave",side_effect=closing), patch.object(take,"resume") as resume:
                s.toggle_pause()
                self.assertIsNone(s.settings_dialog)
                self.assertEqual(s.phase,"paused")
                self.assertTrue(late.isVisible())
                s.hotkey("pause")
                resume.assert_not_called()
        finally:
            late.close()
        self.assertEqual((s.phase,take.state),("paused","paused"))
        s.show_settings()
        with patch.object(take,"resume") as resume:
            s.toggle_pause()
            resume.assert_called_once()
            self.assertIsNone(s.settings_dialog)
            self.assertEqual(s.phase,"paused")
        s.show_settings()
        self.assertTrue(s.settings_dialog.excluded)
        s.bar.pause.click()
        self.assertIsNone(s.settings_dialog)
        self.assertEqual((s.phase,take.state),("recording","recording"))
        s.stop()
        self.phase("review")
        self.assertTrue(s.complete("save"))

    def test_isolated_camera_and_usb_inputs_keep_original_configuration_across_settings(self):
        s = self.shell
        s.show_bar()
        s.set_pref("microphone",False)
        s.set_pref("system_audio",False)
        s.camera_studio()
        studio = s.studio
        self.wait(lambda:studio.ready)
        studio.record.click()
        self.phase("recording")
        camera = s.recorder
        self.assertEqual(camera.config.mode,"camera")
        QTest.keyClick(studio,Qt.Key.Key_Comma,Qt.KeyboardModifier.ControlModifier)
        settings = s.settings_dialog
        self.assertTrue(settings.isVisible())
        settings.navigate("recording")
        settings.page.findChild(Action,"settings.microphone").click()
        self.assertTrue(s.prefs.get("microphone"))
        self.assertIsNone(camera.config.microphone)
        studio.tick()
        self.assertFalse(studio.level.enabled)
        self.assertFalse(studio.mic.isEnabled())
        self.assertIsNone(s.overlay)
        settings.close()
        studio.record.click()
        self.phase("review")
        self.assertTrue(s.complete("save"))
        s.set_mode("device")
        s.begin()
        self.wait(lambda:s.popup and not s.popup._loading)
        QTest.keyClick(s.bar, Qt.Key.Key_Down)
        QTest.keyClick(s.bar, Qt.Key.Key_R, Qt.KeyboardModifier.ControlModifier)
        self.phase("recording")
        device = s.recorder
        self.assertEqual(device.config.mode,"device")
        self.assertEqual(device.config.microphone,"")
        s.show_settings()
        settings = s.settings_dialog
        self.assertTrue(settings.isVisible())
        settings.navigate("recording")
        settings.page.findChild(Action,"settings.system_audio").click()
        self.assertTrue(s.prefs.get("system_audio"))
        self.assertFalse(device.config.system_audio)
        self.assertIsNone(s.overlay)
        s.stop()
        self.phase("review")
        self.assertTrue(settings.close())
        self.assertTrue(s.complete("save"))

    def test_desktop_preferences_only_apply_to_selected_screen(self):
        s = self.shell
        self.backend.supports_desktop_filter = lambda: True
        s.show_settings()
        s.settings_dialog.navigate("recording")
        for name in ("hide_desktop", "hide_taskbar"):
            switch = s.settings_dialog.page.findChild(Action,"settings."+name)
            self.assertTrue(switch.isEnabled())
            self.assertFalse(switch.isChecked())
            switch.click()
            self.assertTrue(s.prefs.get(name))
        s.settings_dialog.close()
        take = self._start_display()
        self.assertTrue(take.config.hide_desktop and take.config.hide_taskbar)
        changes = []
        take.set_desktop_filter = lambda **kwargs: changes.append(kwargs) or True
        s.update_desktop_filter("hide_taskbar")
        self.assertEqual(changes,[{"hide_desktop":True,"hide_taskbar":False}])
        s.stop()
        self.phase("review")
        self.assertTrue(s.complete("save"))
        s.capture_chosen(Target("window","window-a","Sample A"))
        self.phase("recording")
        self.assertFalse(s.recorder.config.hide_desktop or s.recorder.config.hide_taskbar)
        self.assertFalse(s.can_filter_desktop(live=True))
        s.stop()
        self.phase("review")
        self.assertTrue(s.complete("save"))
        self.assertTrue(s.prefs.get("hide_desktop"))

    def test_desktop_filter_unavailable_does_not_bypass_or_lock_out(self):
        s = self.shell
        self.backend.supports_desktop_filter = lambda: False
        for name in ("hide_desktop", "hide_taskbar"):
            s.prefs.set(name,True)
        s.show_bar()
        s.capture_chosen(Target("display","display","Test"))
        self.wait(lambda: s.dialog is not None)
        self.assertIsNone(s.recorder)
        self.assertIsNone(s.current_folder)
        s.dialog.accept()
        s.input_menu(3)
        button = s.popup.findChild(Action,"menu.hide_desktop")
        self.assertTrue(button.isEnabled())
        button.click()
        self.assertFalse(button.isEnabled())
        s.close_menu()
        s.show_settings()
        s.settings_dialog.navigate("recording")
        page=s.settings_dialog.page
        self.assertFalse(page.findChild(Action,"settings.hide_desktop").isEnabled())
        button = page.findChild(Action,"settings.hide_taskbar")
        self.assertTrue(button.isEnabled())
        button.click()
        self.assertFalse(button.isEnabled())
        s.settings_dialog.close()
        self.assertFalse(s.prefs.get("hide_taskbar") or s.prefs.get("hide_desktop"))

    def test_recording_marker_uses_running_clock_and_original_debounce(self):
        s = self.shell
        take = self._start_display()
        self.assertTrue(take.config.folder.stem.startswith("屏幕 · "))
        s.live_menu()
        mark = s.popup.page.findChild(Action,"menu.marker")
        self.assertTrue(mark.isEnabled())
        self.assertEqual(mark.accessibleDescription(),"Ctrl+Alt+M")
        self.assertEqual(mark.detail,"")
        for value in (0.,.1,.299,.3,.51,.61,float("nan"),float("inf")):
            take.elapsed = value
            s.hotkey("marker")
        self.assertEqual(s.markers, [0.,.3,.61])
        self.assertIsNone(s.notice)
        s.popup.tick()
        self.assertFalse(mark.isEnabled())
        take.elapsed = 1.4
        s.toggle_pause()
        s.popup.tick()
        self.assertFalse(mark.isEnabled())
        s.hotkey("marker")
        self.assertEqual(s.markers,[0.,.3,.61])
        s.toggle_pause()
        s.popup.tick()
        self.assertTrue(mark.isEnabled())
        mark.click()
        self.wait(lambda:s.markers==[0.,.3,.61,1.4])
        self.assertIsNone(s.notice)
        s.stop()
        self.phase("review")
        self.assertTrue(s.complete("save"))

    def test_memo_hint_and_speed_popover_preserve_the_script(self):
        from PySide6.QtGui import QInputMethodEvent
        from studio.editor_tools import EditorActionMenu
        from studio.popover import EditorPopover

        s = self.shell
        s.set_appearance("language", "en")
        s.show_bar()
        s.toggle_memo()
        settle()
        memo = s.memo
        hint = memo.placeholder
        self.assertEqual(hint.text(), "Write or paste your talking points…")
        self.assertTrue(hint.isVisible())
        self.assertTrue(hint.testAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents))
        self.assertEqual(hint.mapTo(memo.body, QPoint()), QPoint(22,59))
        self.assertLessEqual(hint.heightForWidth(hint.width()), hint.fontMetrics().height()+1)
        memo._resize(300,280,memo.screen().availableGeometry())
        memo.resize_type(18)
        self.assertGreater(hint.heightForWidth(hint.width()), hint.fontMetrics().height())
        self.assertLessEqual(hint.heightForWidth(hint.width()), hint.height())
        memo.editor.setFocus()
        QApplication.sendEvent(memo.editor, QInputMethodEvent("abc", []))
        self.assertFalse(hint.isVisible())
        QApplication.sendEvent(memo.editor, QInputMethodEvent("", []))
        self.assertTrue(hint.isVisible())
        memo.editor.setPlainText("One\nTwo")
        self.assertFalse(hint.isVisible())
        memo.speed_button.click()
        menu = memo._speed_menu
        self.assertIsInstance(menu, EditorPopover)
        self.assertIsInstance(menu.content, EditorActionMenu)
        self.assertEqual(menu.edge, "bottom")
        self.assertEqual([r.text() for r in menu.content.rows],
                         ["0.3×","0.5×","0.75×","1×","1.25×","1.5×","2×","2.5×"])
        self.assertTrue(menu.content.rows[3].selected)
        QTest.keyClick(menu.content.rows[5], Qt.Key.Key_Return)
        self.assertEqual(s.prefs.get("memo_speed"), 150)
        self.assertIsNone(memo._speed_menu)
        memo.speed_button.click()
        self.assertTrue(memo._speed_menu.content.rows[5].selected)
        QTest.keyClick(memo._speed_menu, Qt.Key.Key_Escape)
        self.assertIsNone(memo._speed_menu)
        self.assertEqual(memo.editor.toPlainText(), "One\nTwo")
        memo.editor.clear()
        self.assertTrue(hint.isVisible())

    def test_live_menus_and_script_require_capture_exclusion(self):
        from recorder.studio import Teleprompter
        from PySide6.QtWidgets import QMenu
        s=self.shell
        s.set_pref("camera",True)
        s.set_pref("memo","Private synthetic text")
        self._start_display()
        self.assertIsNotNone(s.overlay)
        with patch.object(s,"exclude",return_value=False), patch.object(Teleprompter,"present") as shown:
            s.toggle_memo()
            shown.assert_not_called()
            self.assertIsNone(s.memo)
            self.assertIsNone(s.dialog)
            s.live_menu()
            self.assertIsNone(s.popup)
            self.assertEqual(s.prefs.get("memo"),"Private synthetic text")
            self.assertEqual(s.phase,"recording")
        s.toggle_memo()
        self.assertTrue(s.memo.isVisible())
        with patch.object(s,"exclude",return_value=False), patch.object(QMenu,"exec") as show_menu:
            s.memo._speeds()
            self.assertIsNone(s.memo._speed_menu)
            QTest.mouseClick(s.overlay,Qt.MouseButton.RightButton)
            show_menu.assert_not_called()
        s.stop()
        self.phase("review")
        self.assertTrue(s.complete("save"))

    def test_live_keyboard_indicator_and_native_decisions(self):
        s = self.shell
        s.prefs.set("keyboard", True)
        s.prefs.set("pointer", False)
        take = self._start_display()
        self.assertTrue(take.config.keyboard)
        self.assertTrue(take.config.cursor)
        self.assertFalse(take.config.cursor_visible)
        self.assertTrue(s.bar.keyboard.isVisible())
        self.assertEqual(s.bar.body.size().toTuple(), (322, 48))
        take.keyboard_last_activity = monotonic()
        s.bar.refresh_live()
        self.assertEqual(s.bar.keyboard.status, "lit")
        take.keyboard_last_activity = monotonic()-.75
        s.bar.refresh_live()
        self.assertEqual(s.bar.keyboard.status, "idle")
        for command in (s.request_restart, s.request_discard):
            QTimer.singleShot(35, lambda: QTest.keyClick(s.dialog, Qt.Key.Key_Return))
            command()
            self.assertIs(s.recorder, take)
            self.assertEqual(s.phase, "recording")
        live = s.bar.card()
        s.bar.toggle_compact()
        self.wait(lambda: s.bar.body.width()==184 and s.bar._shape_start is None)
        self.assertEqual(s.bar.card().x(), live.x()+14)
        self.assertEqual(s.bar.body.height(), 40)
        for _ in range(3):
            s.bar.toggle_compact()
            settle(24)
        self.wait(lambda: s.bar.body.width()==322 and s.bar._shape_start is None)
        self.assertEqual(s.bar.card(), live)
        # An independent stop must dismiss the confirmation with no discard.
        QTimer.singleShot(35, s.stop)
        timeout = QTimer()
        timeout.setSingleShot(True)
        timeout.timeout.connect(lambda: s.dialog and s.dialog.reject())
        timeout.start(2000)
        s.request_discard()
        self.assertTrue(timeout.isActive())
        timeout.stop()
        self.assertIsNone(s.dialog)
        self.phase("review")

    def test_native_progress_and_confirmation_text_fit(self):
        from PySide6.QtGui import QFontMetrics
        from studio.theme import ink
        s = self.shell
        s.show_bar()
        for lang, widths, height in (("zh", (196, 209, 157),134), ("en", (296, 249, 169),153)):
            s.set_appearance("language", lang)
            s.show_bar()
            for text, expected in zip(("正在检查设备与权限…", "正在结束所有录制轨道…", "正在保存项目…"), widths):
                s.bar.pending(s.t(text, text))
                self.assertEqual(s.bar.body.size().toTuple(), (expected, 44))
                self.assertEqual((s.bar._status_face.pixelSize(),s.bar._status_face.weight()),(13,500))
                self.assertAlmostEqual(QFontMetrics(s.bar._status_face).horizontalAdvance(s.bar._pending),
                                       expected-68,delta=1)
            s.bar.count(3)
            self.assertEqual(s.bar.body.size().toTuple(), (224, 48))
            if lang=="en":
                self.assertEqual(QFontMetrics(s.bar._title_face).horizontalAdvance(s.bar._count_title),87)
                self.assertEqual(QFontMetrics(s.bar._skip_face).horizontalAdvance(s.bar._count_skip),73)
            with patch.object(ink, "language", lang):
                for restart in (True, False):
                    dialog = s._take_confirmation(restart)
                    dialog.show()
                    settle()
                    try:
                        details = next(label for label in dialog.findChildren(QLabel)
                                       if label.textFormat()==Qt.TextFormat.RichText)
                        self.assertGreaterEqual(details.height(), details.heightForWidth(details.width()),
                                                (lang, restart, details.font().family()))
                        self.assertEqual(dialog.size().toTuple(), (340, height))
                        if not restart:
                            self.assertIn("Trash" if lang=="en" else "废纸篓", dialog.windowTitle())
                    finally:
                        dialog.reject()
                        dialog.deleteLater()

    def test_confirmation_hover_and_press_use_original_motion(self):
        import ui_motion
        dialog = self.shell._take_confirmation(False)
        dialog.show()
        settle()
        try:
            cancel = dialog.buttons[dialog.cancel_id]
            self.assertEqual(cancel._card_wash.name,"micro")
            self.assertEqual(cancel._card_press.name,"micro")
            for reduced in (False,True):
                with patch.object(ui_motion,"reduced",return_value=reduced):
                    cancel.setDown(True)
                    cancel.pressed.emit()
                    self.wait(lambda: cancel._card_wash.current==1 and
                              cancel._card_press.current==float(not reduced))
                    self.assertFalse(cancel.grab().isNull())
                    cancel.setDown(False)
                    cancel.released.emit()
                    self.wait(lambda:cancel._card_press.current==0)
                    self.assertIsNone(dialog.action_id)
        finally:
            dialog.reject()
            dialog.deleteLater()

    def test_countdown_uses_the_continuous_clock_and_original_numeric_frames(self):
        from recorder.paint import _recorded_frame
        from studio.theme import original_image
        s=self.shell
        s.show_bar()
        def glyph_region(image):
            img=image.convertToFormat(QImage.Format.Format_ARGB32)
            return np.frombuffer(img.bits(),np.uint8).reshape(36,36,4)[10:26,12:24,:3].astype(np.int16)
        for seconds in (3,5):
            for theme in ("light","dark"):
                s.set_appearance("theme",theme)
                s.set_pref("countdown",seconds)
                settle()
                still=[glyph_region(original_image(f"dial.{seconds}.{n}.{theme}",36,1))
                       for n in range(1,seconds+1)]
                with patch("recorder.shell.monotonic",return_value=100.) as clock:
                    s.capture_chosen(Target("display","display","Synthetic"))
                    self.assertEqual(s.phase,"countdown")
                    countdown=s.bar.countdown
                    self.assertEqual(countdown.initial,seconds)
                    for digit in range(seconds,0,-1):
                        elapsed=seconds-digit+.5
                        clock.return_value=100.+elapsed
                        s._step()
                        self.assertEqual(countdown.elapsed,elapsed)
                        self.assertEqual(countdown.number,digit)
                        key=_recorded_frame(f"count.{seconds}.{theme}",elapsed)
                        frame=glyph_region(original_image(key,36,1))
                        diff=[np.abs(candidate-frame).mean() for candidate in still]
                        self.assertEqual(int(np.argmin(diff))+1,digit)
                    s.cancel_countdown()
                self.assertIsNone(s.recorder)

    def test_original_review_caption_advances_and_tabular_times(self):
        s=self.shell
        s.show_bar()
        s.current_folder=reserve_folder(self.root,"DogSC")
        path=s.current_folder/"media/screen-0001.mp4"
        synthetic_clip(path)
        s.result=CaptureResult(path,2.,960,540,30)
        s._take_ownership=TakeOwnership.reserve(s.current_folder).seal(path)
        s._show_review()
        panel=s.review
        # RecorderViews captures in 52572362507, 52573502907 and 52573493051.
        for language,rule,save,edit in (("zh",67,(173,70),(247,101)),("en",87,(162,93),(259,89)),
                                         ("zh",67,(173,70),(247,101))):
            s.set_appearance("language",language)
            self.assertEqual(panel.rule_x,rule)
            self.assertEqual((panel.save.x(),panel.save.width()),save)
            self.assertEqual((panel.edit.x(),panel.edit.width()),edit)
            self.assertTrue(panel.again.text())
            for b in (panel.again,panel.save,panel.edit):
                self.assertTrue(b.text())
                self.assertGreaterEqual(b.width()-2*b.padding,b.fontMetrics().horizontalAdvance(b.text()))
            self.assertEqual(panel.metadata.fontMetrics().horizontalAdvance(panel.metadata.text()),106)
            widths=[panel.position_label.fontMetrics().horizontalAdvance(t)
                    for t in ("00:00","00:41","11:11","08:38")]
            self.assertEqual(widths,[35]*4)
        panel.save.click()

    def test_review_hover_keeps_fixed_deadlines_only_for_completion_strips(self):
        from recorder.review import Notice
        s=self.shell
        s.show_bar()
        with patch.object(Notice,"underMouse",return_value=True), patch("recorder.review.monotonic") as clock:
            for dimmed,seconds in ((False,3),(True,5)):
                clock.return_value=40.
                expired=[]
                s._review_strip("Sample","Sample",None,dimmed=dimmed,action_text="Button",
                                action=lambda:None,timeout=lambda:expired.append(dimmed),seconds=seconds)
                notice=s.notice
                clock.return_value=40.+seconds-.125
                notice._step()
                self.assertAlmostEqual(notice.remaining,.125)
                self.assertEqual(expired,[])
                clock.return_value=40.+seconds
                notice._step()
                notice._step()
                self.assertEqual(expired,[dimmed])
                self.assertIsNone(s.notice)
            clock.return_value=90.
            s._notify("Message","Sample")
            notice=s.notice
            clock.return_value=190.
            notice._step()
            self.assertIs(s.notice,notice)
            self.assertEqual(notice.remaining,notice.seconds)
            s.clear_notice()

    def test_review_completion_button_and_thumbnail_hairline(self):
        s = self.shell
        s.set_appearance("reduced_motion",True)
        s.show_bar()
        poster = QImage(64,36,QImage.Format.Format_RGB32)
        poster.fill(QColor("black"))
        # Native RecorderViews uses the same opaque black sample. Check both
        # per-theme border blending and the original 288 pt layout.
        for lang, theme, width in (("zh","light",50),("zh","dark",50),("en","light",58)):
            s.set_appearance("language",lang)
            s.set_appearance("theme",theme)
            for dimmed in (False,True):
                title = s.t("已移到废纸篓","Moved to Trash") if dimmed else s.t("已保存","Saved")
                button = s.t("撤销","Undo") if dimmed else s.t("打开","Open")
                s._review_strip(title,"DogSC",poster,dimmed=dimmed,action_text=button,
                                action=lambda:None,seconds=5)
                n = s.notice
                self.wait(lambda:n._target is None)
                self.assertEqual(n.body.size().toTuple(),(288,48))
                self.assertEqual(n.button.geometry().getRect(),(282-width,9,width,30))
                image = n.grab(n.body.geometry()).toImage()
                border = (24,25,25) if theme=="dark" else (119,120,120) if dimmed else (2,3,4)
                center = (13 if theme=="dark" else 124) if dimmed else 0
                for x in (10,61):
                    actual = image.pixelColor(x,24).getRgb()[:3]
                    self.assertTrue(all(abs(a-b)<=2 for a,b in zip(actual,border)),(actual,border))
                self.assertAlmostEqual(image.pixelColor(20,24).red(),center,delta=2)
                s.clear_notice()

    def test_review_transport_discard_undo_handoff(self):
        s = self.shell
        s.show_bar()
        s.current_folder = reserve_folder(self.root, "DogSC")
        path = s.current_folder/"media/screen-0001.mp4"
        synthetic_clip(path)
        s.result = CaptureResult(path, 2., 960, 540, 30)
        s._take_ownership = TakeOwnership.reserve(s.current_folder).seal(path)
        s._show_review()
        self.wait(lambda: s.review.canvas.image is not None)
        review = s.review
        self.assertEqual(review.body.size().toTuple(), (358, 328))
        self.assertTrue(review.metadata.isVisible())
        self.assertFalse(review.seek.isVisible())
        review.seek_to(0)
        QTest.mouseClick(review.seek, Qt.MouseButton.LeftButton, pos=review.seek.rect().center())
        settle(90)
        self.assertAlmostEqual(review.position, 1., delta=.15)
        with patch.object(s, "_recycle_and_continue") as recycle:
            review.trash.click()
            self.phase("discard")
            self.assertEqual(s.notice.body.size().toTuple(), (288, 48))
            QTest.keyClick(s.notice, Qt.Key.Key_Z, Qt.KeyboardModifier.ControlModifier)
            self.phase("review")
            recycle.assert_not_called()
        self.wait(lambda: s.review.canvas.image is not None)
        self.assertAlmostEqual(s.review.position, 1., delta=.15)
        s.review.edit.click()
        self.phase("idle")
        self.assertTrue(path.is_file())
        self.assertAlmostEqual(self.records[-1][2], 1., delta=.15)

    def test_review_focused_trash_return_opens_editor_once_without_discard(self):
        from PySide6.QtCore import QEvent
        from PySide6.QtGui import QKeyEvent
        s = self.shell
        s.show_bar()
        s.current_folder = reserve_folder(self.root, "Return target")
        path = s.current_folder / "media/screen-0001.mp4"
        synthetic_clip(path)
        s.result = CaptureResult(path, 2., 960, 540, 30)
        s._take_ownership = TakeOwnership.reserve(s.current_folder).seal_result(s.result)
        s._show_review(.8)
        self.wait(lambda:s.review.canvas.image is not None)
        panel = s.review
        panel.trash.setFocus(Qt.FocusReason.TabFocusReason)
        with patch.object(s,"request_discard") as discard, patch("recorder.shell.QFile") as trash:
            event=QKeyEvent(QEvent.Type.KeyPress,Qt.Key.Key_Return,Qt.KeyboardModifier.NoModifier,"",True,1)
            QApplication.sendEvent(panel.trash,event)
            QTest.keyClick(panel.trash,Qt.Key.Key_Return,Qt.KeyboardModifier.ControlModifier)
            self.assertFalse(self.records)
            QTest.keyPress(panel.trash,Qt.Key.Key_Return)
            self.assertEqual(len(self.records),1)
            QTest.keyRelease(panel.trash,Qt.Key.Key_Return)
            self.assertEqual(len(self.records),1)
            self.assertTrue(self.records[0][3])
            self.assertAlmostEqual(self.records[0][2],.8,delta=.04)
            discard.assert_not_called()
            trash.moveToTrash.assert_not_called()
            self.assertTrue(path.is_file())

    def test_review_retired_actions_do_not_affect_new_panel(self):
        s = self.shell
        s.show_bar()
        s.current_folder = reserve_folder(self.root, "Stale action")
        path = s.current_folder / "media/screen-0001.mp4"
        synthetic_clip(path)
        s.result = CaptureResult(path, 2., 960, 540, 30)
        s._take_ownership = TakeOwnership.reserve(s.current_folder).seal(path)
        s._show_review()
        previous = s.review
        with patch.object(s, "_recycle_and_continue") as recycle:
            previous.trash.click()
            undo = s.notice
            undo.button.click()
            current = s.review
            self.assertIsNot(previous, current)
            self.assertEqual(s.phase, "review")
            # Qt may deliver queued input before the previous panel's deferred deletion.
            with patch.object(s, "_show_review") as reopen, patch.object(s, "complete") as save:
                undo.button.click()
                undo.remaining = 0
                undo._step()
                previous.edit.click()
                previous.save.click()
                previous.again.click()
                previous.close_button.click()
                previous.trash.click()
                self.assertIs(s.review, current)
                reopen.assert_not_called()
                recycle.assert_not_called()
                save.assert_not_called()
            current.save.click()
            saved = s.notice
            s.clear_notice(animated=True)
            s._notify("Current", "Active")
            active = s.notice
            QTest.keyClick(saved, Qt.Key.Key_Escape)
            self.assertIs(s.notice, active)
            self.assertEqual(len(self.records), 1)
            self.assertTrue(path.is_file())

    def test_review_can_cancel_loading_and_retry_after_local_source_recovers(self):
        s=self.shell
        s.show_bar()
        s.current_folder=reserve_folder(self.root,"Temporary outage")
        path=s.current_folder/"media/screen-0001.mp4"
        s.result=CaptureResult(path,2.,960,540,30)
        s._show_review()
        review=s.review
        self.wait(lambda:review._needs_reload and bool(review.canvas.message))
        self.assertFalse(review.play.waiting)
        self.assertFalse(review.canvas.grab().isNull())
        synthetic_clip(path)
        review.toggle_play()
        self.assertTrue(review.play.waiting)
        self.assertEqual(review.play.accessibleName(),"取消")
        self.assertFalse(review.play.grab().isNull())
        review.toggle_play()
        self.assertTrue(review.player.source().isEmpty())
        self.assertFalse(review.play.waiting)
        self.assertFalse(review._want_play)
        self.assertEqual(review.play.accessibleName(),"播放")
        review.toggle_play()
        self.wait(lambda:review._want_play and review.player.isPlaying() and review.canvas.image is not None)
        self.assertFalse(review.play.waiting)
        self.assertEqual(review.play.accessibleName(),"暂停")
        self.assertFalse(review.canvas.message)
        self.assertTrue(s.complete("save"))

    def test_reduced_review_preserves_only_original_short_fades(self):
        import ui_motion
        s=self.shell
        s.show_bar()
        s.theme.reduced=True
        s.current_folder=reserve_folder(self.root,"Reduced")
        path=s.current_folder/"media/screen-0001.mp4"
        synthetic_clip(path)
        s.result=CaptureResult(path,2.,960,540,30)
        with patch.object(ui_motion,"reduced",return_value=True):
            s._show_review()
            view=s.review
            start=view.card()
            self.assertEqual(view._travel.name,"reviewInReduced")
            view._travel.setCurrentTime(70)
            self.assertEqual(view.card(),start)
            self.assertAlmostEqual(view.windowOpacity(),ui_motion.value("reviewInReduced",.070),delta=.005)
            view._travel.setCurrentTime(view._travel.duration())
            self.assertTrue(s.complete("edit"))
            self.assertEqual(view._travel.name,"reviewOutReduced")
            view._travel.setCurrentTime(40)
            self.assertEqual(view.card(),start)
            self.assertAlmostEqual(view.windowOpacity(),1.-ui_motion.value("reviewOutReduced",.040),delta=.005)
            self.wait(lambda:not s._retiring)
            self.assertEqual(len(self.records),1)

    def test_review_window_anchors_shortcuts_and_exit(self):
        import ui_motion
        s = self.shell
        s.show_bar()
        s.current_folder=reserve_folder(self.root,"Panel")
        path=s.current_folder/"media/screen-0001.mp4"
        synthetic_clip(path)
        s.result=CaptureResult(path,2.,960,540,30)
        s._take_ownership=TakeOwnership.reserve(s.current_folder).seal(path)
        s._show_review()
        review=s.review
        target=review.settled_frame()
        self.assertEqual(review.card(),target.translated(12,0))
        review._travel.setCurrentTime(55)
        value=ui_motion.value("reviewIn",.055)
        self.assertAlmostEqual(review.windowOpacity(),value,delta=.005)
        self.assertEqual(review.card(),target.translated(round(12*(1.-value)),0))
        review._travel.setCurrentTime(review._travel.duration())
        ctrl=Qt.KeyboardModifier.ControlModifier
        QTest.keyClick(review,Qt.Key.Key_Return,ctrl)
        self.assertFalse(self.records)
        review.trash.click()
        self.assertEqual(s.phase,"discard")
        self.assertEqual(s.notice.settled_frame().bottomRight(),target.bottomRight())
        QTest.keyClick(s.notice,Qt.Key.Key_W,ctrl)
        self.assertEqual(s.phase,"review")
        self.assertEqual(s.review.settled_frame(),target)
        s.review._travel.setCurrentTime(s.review._travel.duration())
        self.assertEqual(s.review.body.pos(),QPoint(s.review.pad,s.review.pad))
        QTest.keyClick(s.review,Qt.Key.Key_W,ctrl)
        self.assertEqual(len(self.records),1)
        self.assertFalse(self.records[-1][-1])
        strip=s.notice
        strip._travel.setCurrentTime(strip._travel.duration())
        self.assertEqual(strip.card().bottomRight(),target.bottomRight())
        start=strip.pos()
        QTest.keyClick(strip,Qt.Key.Key_W,ctrl)
        self.assertIsNone(s.notice)
        self.assertIn(strip,s._retiring)
        strip._travel.setCurrentTime(65)
        value=ui_motion.value("reviewOut",.065)
        self.assertEqual(strip.pos(),start+QPoint(round(10*value),0))
        self.assertAlmostEqual(strip.windowOpacity(),1.-value,delta=.005)
        self.wait(lambda:not s._retiring)
        self.assertTrue(path.is_file())

    def test_review_resumes_the_correct_decoded_frames_before_play(self):
        s = self.shell
        s.show_bar()
        s.current_folder = reserve_folder(self.root,"Review timebase")
        path = s.current_folder/"media/screen-0001.mp4"
        synthetic_clip(path)
        # Two independent decoders, both synthetic and silent.
        s.result = CaptureResult(path,2.,960,540,30,camera=path)
        def displayed(position):
            for sink in (s.review.video_sink,s.review.camera_sink):
                frame=sink.videoFrame()
                if not frame.isValid() or abs(frame.startTime()-position*1e6)>2:
                    return False
            return True
        s._show_review(1.)
        self.wait(lambda:displayed(1.))
        self.assertEqual(s.review.position,1.)
        self.assertFalse(any(node.isPlaying() for node in s.review.players))
        s._release_review()
        s._show_review()
        review=s.review
        review.seek_to(1250)
        review.seek_to(500)
        self.wait(lambda:displayed(.5))
        self.assertFalse(review._pending_seek)
        self.assertEqual(review.position,.5)
        review.seek_to(0)
        self.wait(lambda:displayed(0))
        for i in range(30):
            QTest.keyClick(review,Qt.Key.Key_Right)
        self.wait(lambda:displayed(1.))
        self.assertEqual(review.position,1.)
        review.seek_to(1850)
        review.set_playing(True)
        self.wait(lambda:review._ended)
        self.assertEqual(review.position,2.)
        review.seek_to(500)
        self.wait(lambda:displayed(.5))
        QTest.keyClick(review,Qt.Key.Key_Left)
        self.wait(lambda:displayed(14/30))
        review.edit.click()
        self.assertAlmostEqual(self.records[-1][2],14/30)

    def test_review_fractional_restore_pause_and_playing_handoff(self):
        s = self.shell
        s.show_bar()
        s.current_folder = reserve_folder(self.root,"Frame resume")
        path = s.current_folder/"media/screen-0001.mp4"
        synthetic_clip(path)
        s.result = CaptureResult(path,2.,960,540,30,camera=path)
        s._show_review(13/30)
        r = s.review
        def aligned(pts):
            return all(abs(sink.videoFrame().startTime()-pts)<2 for sink in (r.video_sink,r.camera_sink))
        self.wait(lambda: aligned(433333))
        self.assertEqual(r.position,13/30)
        r.set_playing(True)
        self.wait(lambda: r.video_sink.videoFrame().startTime() >= 600000)
        frame = round(r.video_sink.videoFrame().startTime()*30/1e6)
        r._position(round((frame-1)*1000/30))
        r.set_playing(False)
        self.assertEqual(r.position, frame/30)
        self.wait(lambda: aligned(frame*1e6/30))
        r.set_playing(True)
        self.wait(lambda: r.video_sink.videoFrame().startTime() >= (frame+2)*1e6/30)
        frame = round(r.video_sink.videoFrame().startTime()*30/1e6)
        r._position(round((frame-1)*1000/30))
        self.assertTrue(s.complete("edit"))
        self.assertEqual(self.records[-1][2],frame/30)

    def test_writer_measurement_matches_encoded_timestamps(self):
        from contextlib import nullcontext
        from capture import Recorder, recording
        from capture._native import VideoSample
        from capture._clock import TICKS

        # Real writer, synthetic samples, virtual capture clock. Two stale
        # updates cause repeats. The final jump forces an explicit backlog skip.
        cfg = CaptureConfig(self.root, mode="window", target_id="1", cursor=False, fps=30)
        rec = Recorder(cfg)
        self.assertIsNone(rec.live_measurement)
        rec.state = "recording"
        video = self.root/"synthetic.mp4"
        rec._paths["screen"] = video
        content = np.zeros((180, 320, 4), dtype=np.uint8)
        samples = []
        def read():
            samples.append(rec.live_measurement[1:])
            n = len(samples)
            if n == 4:
                rec._cancel.set()
            return VideoSample(content,320,180,"bgra",1 if n in (1,4) else 0)
        positions = iter((0,2,2,4,4,18,18,18))
        rec._clock = SimpleNamespace(elapsed=.6, snapshot=lambda:(next(positions)*TICKS//30,1))
        with patch.object(recording,"apartment",nullcontext), \
             patch.object(recording,"VideoInput",return_value=nullcontext(SimpleNamespace(read=read))), \
             patch.object(rec,"_await_start",return_value=True):
            rec._video_loop("screen")
        self.assertEqual(samples, [(0,0),(1,0),(2,0),(4,0)])
        self.assertEqual(rec.live_measurement,(.6,6,12))
        self.assertEqual(rec._video.duplicates, 4)
        with av.open(str(video)) as movie:
            decoded = [round(frame.time*30) for frame in movie.decode(video=0)]
        self.assertEqual(decoded,[0,1,2,3,16,17])
        rec.state = "stopped"
        self.assertIsNone(rec.live_measurement)

    def test_original_recording_writer_warning(self):
        from recorder.quality import QualityMeter
        meter = QualityMeter(60, "en")
        self.addCleanup(meter.close)
        self.assertIsNone(meter.sample(1, 1, 0))
        self.assertIsNone(meter.sample(2, 1, 0))   # No image during an idle interval.
        self.assertIsNone(meter.sample(3, 59, 2))  # Two drops below five percent.
        self.assertIsNone(meter.sample(3, 59, 2, paused=True))
        self.assertIsNone(meter.sample(4, 118, 3))
        two = meter.sample(5, 177, 4)
        self.assertEqual(two.recent,"Last 1.0 seconds: 1 dropped frames")
        self.assertEqual(two.written,"Written: 59 frames · Drop rate: 1.7%")
        self.assertEqual(two.total,"Dropped frames this recording: 4")
        self.assertEqual(meter.sample(5, 177, 4, paused=True), two)
        for n in range(1, 5):
            self.assertEqual(meter.sample(5+n, 177+60*n, 4), two)
        self.assertIsNone(meter.sample(10, 477, 4))
        self.assertEqual(meter.sample(11, 515, 6).title, "Video Frames Dropped")
        meter.close()
        with self.assertRaises(RuntimeError):
            meter.sample(12, 575, 6)

    def test_original_warning_size_across_languages(self):
        from recorder.menus import _InfoLine
        s=self.shell
        for language,height in (("zh",191),("en",221)):
            s.set_appearance("language", language)
            s.show_bar()
            take=SimpleNamespace(state="recording",config=SimpleNamespace(keyboard=False,fps=60),
                                 error=None, warnings=[],elapsed=1.,mic_level=0.,live_measurement=(1.,60,0))
            with patch.object(s,"recorder",take), patch.object(s,"phase","recording"):
                s.bar.live()
                for sample in ((1.,60,0),(2.,117,3)):
                    take.live_measurement=sample
                    take.elapsed=sample[0]
                    s.bar._health_next=0.
                    s.bar.refresh_live()
                s.bar.warn.click()
                self.wait(lambda:s.popup is not None and s.popup.body.height()==height)
                self.assertEqual(s.popup.body.size().toTuple(),(290,height))
                rows=s.popup.page.findChildren(_InfoLine)
                self.assertEqual(len(rows),6)
                # Direct Text.Layout line geometry from the stock RecorderActionList.
                expected = ([95.35,132.30,194.55,145.37,190.69,166.86] if language=="zh"
                            else [132.58,202.34,204.19,187.54,235.10,122.17,222.76,88.52])
                positions = ([30,57,82,107,145,170] if language=="zh"
                             else [30,57,82,107,145,160,185,200])
                widths,baselines=[],[]
                for row in rows:
                    for i in range(row.lines.lineCount()):
                        line=row.lines.lineAt(i)
                        # Text.Layout includes the trailing space before a wrap.
                        widths.append(line.cursorToX(line.textStart()+line.textLength())[0])
                        baselines.append(row.mapTo(s.popup.body,QPoint()).y()+line.y()+line.ascent())
                self.assertEqual(baselines,positions)
                for actual,target in zip(widths,expected):
                    self.assertAlmostEqual(actual,target,delta=3.)
                s.close_menu()
            s.hide_bar()

    def test_live_warning_popover_pause_and_clear(self):
        s = self.shell
        take = self._start_display()
        bar = s.bar
        def sample(elapsed, written, dropped):
            take.live_measurement = (elapsed, written, dropped)
            bar._health_next = 0
            bar.refresh_live()
        sample(1, 60, 0)
        self.assertFalse(bar.warn.isVisible())
        bar.toggle_compact()
        self.assertTrue(bar.compact)
        sample(2, 117, 3)
        self.assertFalse(bar.compact)
        self.assertEqual(bar.body.size().toTuple(), (324,48))
        self.assertEqual(bar.warn.geometry().getRect(), (126,10,24,28))
        self.assertTrue(bar.warn.isVisible())
        self.assertEqual(bar.warn.accessibleName(), "画面写入出现丢帧")
        self.assertIn("丢弃比例 5.0%",bar.warn.toolTip())
        bar.warn.click()
        self.assertEqual(s.popup.topic, "recording-quality")
        def texts():
            return [v.text() for v in s.popup.page.findChildren(QLabel)]
        self.assertIn("本次录制累计明确丢弃 3 帧", texts())
        self.assertIn("这是画面写入提示，与录音无关", texts())
        sample(3, 176, 4)
        self.assertIn("本次录制累计明确丢弃 4 帧", texts())
        s.toggle_pause()
        for _ in range(6):
            sample(3, 176, 4)
        self.assertIsNotNone(bar.write_warning)
        s.toggle_pause()
        for i in range(1, 5):
            sample(3+i, 176+60*i, 4)
        self.assertIsNone(s.popup)
        self.assertFalse(bar.warn.isVisible())
        self.assertEqual(bar.body.size().toTuple(), (300,48))
        meter = bar._meter
        s.stop()
        self.phase("review")
        self.assertFalse(meter.close.alive)
        self.assertTrue(s.complete("save"))

    def test_overlay_disconnect_and_warning(self):
        s = self.shell
        for key in ("camera", "microphone", "camera_overlay"):
            s.prefs.set(key, True)
        s.prefs.set("camera_shape", "source")
        take = self._start_display()
        self.assertEqual(s.overlay.body.size().toTuple(), (312, 186))
        take.camera_frame = lambda: np.zeros((100, 200, 3), np.uint8)
        s._step()
        self.assertEqual(s.overlay.body.size().toTuple(), (312, 168))
        self.assertIsNotNone(s.overlay.canvas.image)
        take.warnings[:] = ["麦克风录制异常。设备已断开", "摄像头录制异常。设备已断开"]
        s._step()
        self.assertEqual(s.overlay.canvas.status, "设备已断开")
        self.assertTrue(s.bar.level.warning)
        self.assertEqual(s.bar.level.accessibleDescription(), take.warnings[0])
        self.assertTrue(s.interruption.isVisible())
        s.interruption.buttons["dismiss"].click()
        s._step()
        self.assertIsNone(s.interruption)
        self.assertEqual(s.phase, "recording")
        take.warnings.clear()
        s.bar.live()
        self.assertFalse(s.bar.level.warning)
        self.assertEqual(s.bar.level.accessibleDescription(), "")
        self.assertEqual(s.bar.level.toolTip(),"麦克风实时音量")
        take.warnings.append("麦克风录制异常。设备已断开")
        s.bar.refresh_live()
        self.assertTrue(s.bar.level.warning)
        s.stop()
        self.phase("review")

    def test_studio_native_resolution_choices_and_runtime_measurement(self):
        from PySide6.QtWidgets import QScrollArea
        from recorder.widgets import Segments
        from recorder.state import camera_size
        class Formats(FakePreview):
            def __init__(self,identifier,resolution,*args):
                super().__init__()
                if identifier=="c":
                    self.available_resolutions=((4096,2160),(3840,2160),(2560,1440),(1920,1080),
                                                (1280,720),(1024,768),(800,600),(640,480))
                    self.runtime_format=(*(resolution or (1080,1920)),29.9)
                else:
                    self.available_resolutions=((3840,2160),(1920,1080))
        self.backend.CameraPreview=Formats
        sh=self.shell
        sh.show_bar()
        sh.camera_studio()
        studio=sh.studio
        self.wait(lambda:studio.ready)
        studio.options.click()
        menu=sh.popup
        self.assertEqual(menu.resolution.text(),"1080p · 9:16 · 29.9 FPS")
        self.assertGreaterEqual(menu.resolution.height(),menu.resolution.heightForWidth(menu.resolution.width()))
        sheet=menu.formats
        self.assertIsNone(sheet.findChild(Segments))
        self.assertEqual(sheet.height(),180)
        self.assertEqual([r.text() for r in sheet.rows.values()],
                         ["自动","DCI 4K","4K","1440p","1080p","720p","1024×768","800×600","640×480"])
        scroll=sheet.findChild(QScrollArea)
        self.assertGreater(scroll.verticalScrollBar().maximum(),0)
        row=sheet.rows["800x600"]
        row.setFocus(Qt.FocusReason.TabFocusReason)
        scroll.ensureWidgetVisible(row)
        QTest.keyClick(row,Qt.Key.Key_Return)
        self.wait(lambda:studio.ready and "800×600" in menu.resolution.text())
        self.assertEqual(menu.resolution.text(),"800×600 · 4:3 · 29.9 FPS")
        self.assertGreaterEqual(menu.resolution.height(),menu.resolution.heightForWidth(menu.resolution.width()))
        self.assertEqual(sh.video_preview.signature[1],(800,600))
        self.assertEqual(sheet.rows["800x600"].trailing,"check")
        self.assertEqual(sum(bool(r.trailing) for r in sheet.rows.values()),1)
        self.assertEqual(sh.prefs.capture_options(Target("camera","c","Test"))["camera_resolution"],(800,600))
        sh.close_menu()
        studio.use_device(studio.devices[1])
        self.wait(lambda:studio.ready)
        self.assertEqual(sh.prefs.get("camera_resolution"),"auto")
        studio.options.click()
        seg=sh.popup.formats.findChild(Segments)
        self.assertEqual(list(seg.items),["auto","4k","1080p"])
        self.assertEqual(sh.popup.formats.height(),30)
        seg.items["4k"].click()
        self.wait(lambda:studio.ready)
        self.assertEqual(sh.video_preview.signature[1],(3840,2160))
        sh.close_menu()
        sh.leave_studio()
        self.assertEqual(sh.prefs.get("camera_resolution"),"auto")
        for value in ("10001x2","0x2","1x2","23x10","12x128","../12","800x600?"):
            self.assertIsNone(camera_size(value))
            with self.assertRaises(ValueError):
                sh.prefs.set("camera_resolution",value)

    def test_opted_in_camera_bubble_shares_menu_frames_and_releases_before_capture(self):
        events = []
        class Samples(FakePreview):
            ready = False
            reads = 0
            def __init__(self,device,*args):
                super().__init__(*args)
                self.device = device
            def start(self):
                events.append(("start",self.device))
                super().start()
            def stop(self):
                events.append(("stop",self.device))
                super().stop()
            def frame(self):
                self.reads += 1
                if self.ready:
                    return super().frame()
                return None
        class Take(FakeRecorder):
            def start(self):
                events.append(("capture",self.config.camera))
                super().start()
        self.backend.CameraPreview = Samples
        self.backend.Recorder = Take
        s = self.shell
        s.show_bar()
        s.set_pref("camera_overlay",True)
        s.input_menu(1)
        self.wait(lambda:s.popup and s.popup.devices)
        menu = s.popup
        self.assertIsNone(s.video_preview.source)
        self.assertIsNone(menu.preview_bubble)
        self.assertEqual(events,[])
        work = QRect(-1600,60,1600,900)
        with patch("recorder.studio.screen_for",return_value=SimpleNamespace(availableGeometry=lambda:work)) as monitor, \
                patch.object(menu,"raise_",wraps=menu.raise_) as front:
            menu.select_device(0)
            self.wait(lambda:s.video_preview.source.active)
            monitor.assert_any_call(s.bar.card().center())
            front.assert_called()
        source = s.video_preview.source
        bubble = menu.preview_bubble
        self.assertEqual(bubble.card().right(),work.right()-24)
        self.assertEqual(bubble.card().center().y(),work.center().y())
        self.assertTrue(bubble.isVisible() and bubble.excluded)
        self.assertEqual(bubble.canvas.status,"正在连接")
        self.assertEqual(bubble.canvas.device,"Sample camera")
        self.assertIsNone(bubble.canvas.image)
        source.ready = True
        before = source.reads
        menu.tick()
        self.assertEqual(source.reads,before+1)
        self.assertIs(bubble.canvas.image,menu.canvas.image)
        self.assertIsNotNone(bubble.canvas.image)
        self.assertEqual(bubble.canvas.status,"")
        s.set_pref("camera_overlay",False)
        menu.tick()
        self.assertIsNone(menu.preview_bubble)
        self.assertTrue(source.active)
        s.set_pref("camera_overlay",True)
        menu.tick()
        self.assertIs(menu.preview_bubble.canvas.image,menu.canvas.image)
        self.assertEqual(events,[("start","c")])
        menu.select_device(1)
        self.wait(lambda:s.video_preview.source.active)
        self.assertFalse(source.active)
        self.assertEqual(menu.preview_bubble.canvas.device,"Sample video input")
        self.assertIsNone(menu.preview_bubble.canvas.image)
        retained = menu.preview_bubble
        second = s.video_preview.source
        retained.move(38,73)
        s.close_menu()
        self.assertIsNone(menu.preview_bubble)
        self.assertIs(s.video_preview.source,second)
        self.assertIs(s.setup_camera.bubble,retained)
        self.assertTrue(retained.isVisible() and s.tick.isActive())
        second.ready = True
        self.wait(lambda:retained.canvas.image is not None)
        self.assertEqual(retained.pos(),QPoint(38,73))
        self.assertEqual(events,[("start","c"),("stop","c"),("start","d")])
        s.input_menu(1)
        self.wait(lambda:s.popup and s.popup.canvas and s.popup.canvas.image is not None)
        menu = s.popup
        self.assertIs(s.video_preview.source,second)
        self.assertIs(menu.preview_bubble,retained)
        self.assertIs(menu.canvas.image,retained.canvas.image)
        s.capture_chosen(Target("window","window-a","Sample A"))
        self.assertIsNone(menu.preview_bubble)
        self.phase("recording")
        self.assertEqual(events,[("start","c"),("stop","c"),("start","d"),("stop","d"),("capture","d")])
        self.assertIsNone(s.setup_camera.bubble)
        self.assertIsNone(s.video_preview.source)
        self.assertTrue(s.overlay.isVisible())
        self.assertEqual(s.overlay.pos(),QPoint(38,73))
        s.stop()
        self.phase("review")
        self.assertIsNone(s.overlay)
        self.assertIsNone(s.setup_camera.center)
        self.assertTrue(s.complete("save"))

    def test_detached_preview_requires_both_current_choices_and_the_same_device(self):
        s = self.shell
        s.prefs.set("camera",True)
        s.prefs.set("camera_id","d")
        s.prefs.set("camera_overlay",True)
        s.show_bar()
        s.refresh_devices()
        self.assertIsNone(s.video_preview.source)
        # A saved camera plus a manual request for the floating window still
        # lacks an explicit camera selection for this setup.
        s.set_pref("camera_overlay",False)
        s.set_pref("camera_overlay",True)
        self.assertIsNone(s.video_preview.source)
        s.input_menu(1)
        self.wait(lambda:s.popup and s.popup.preview_bubble and s.popup.preview_bubble.canvas.image is not None)
        auto = s.video_preview.source
        s.close_menu()
        self.assertIsNone(s.setup_camera.bubble)
        self.wait(lambda:not auto.active)
        s.input_menu(1)
        self.wait(lambda:s.popup and s.popup.devices)
        s.popup._input_switch.click()
        self.assertFalse(s.prefs.get("camera"))
        s.popup._input_switch.click()
        self.wait(lambda:s.popup.preview_bubble and s.popup.preview_bubble.canvas.image is not None)
        retained = s.video_preview.source
        s.input_menu(0)
        self.wait(lambda:s.popup and s.popup.devices)
        self.assertIs(s.video_preview.source,retained)
        self.assertIsNone(s.audio_preview.source)
        self.assertTrue(s.setup_camera.bubble.isVisible())
        s.close_menu()
        s.set_pref("camera_id","c")
        self.assertIsNone(s.video_preview.source)
        self.assertIsNone(s.setup_camera.bubble)
        self.wait(lambda:not retained.active)
        s.set_pref("camera_overlay",False)
        s.set_pref("camera_overlay",True)
        self.assertIsNone(s.video_preview.source)

    def test_detached_preview_settings_stop_resume_exclusion_and_exit(self):
        s = self.shell
        s.show_bar()
        s.prefs.set("camera_overlay",True)
        s.input_menu(1)
        self.wait(lambda:s.popup and s.popup.devices)
        s.popup.select_device(1)
        self.wait(lambda:s.popup.preview_bubble and s.popup.preview_bubble.canvas.image is not None)
        first = s.video_preview.source
        s.show_settings()
        # Even a manually selected camera cannot keep streaming just because
        # the default floating-window preference was true.
        self.wait(lambda:not first.active)
        self.assertIsNone(s.setup_camera.bubble)
        settings = s.settings_dialog
        settings.navigate("recording")
        switch = settings.page.findChild(Action,"settings.camera_overlay")
        switch.click()
        for result in ([False],[True,False]):
            with patch.object(s,"exclude",side_effect=result), patch.object(self.backend,"CameraPreview") as start:
                switch.click()
                self.assertTrue(switch.isChecked())
                self.assertIsNone(s.setup_camera.bubble)
                self.assertIsNone(s.video_preview.source)
                start.assert_not_called()
                switch.click()
        switch.click()
        self.wait(lambda:s.setup_camera.bubble and s.setup_camera.bubble.canvas.image is not None)
        preview = s.video_preview.source
        self.assertEqual(s.video_preview.signature[0],"d")
        self.assertTrue(s.setup_camera.bubble.excluded)
        s.setup_camera.bubble.move(61,86)
        s.set_pref("camera_shape","source")
        self.assertEqual(s.setup_camera.bubble.body.size().toTuple(),(312,186))
        center = s.setup_camera.bubble.card().center()
        switch.click()
        self.assertIsNone(s.setup_camera.bubble)
        self.wait(lambda:not preview.active)
        switch.click()
        self.wait(lambda:s.video_preview.source and s.video_preview.source.active)
        self.assertEqual(s.setup_camera.bubble.card().center(),center)
        last = s.video_preview.source
        settings.close()
        self.assertIs(s.video_preview.source,last)
        self.assertTrue(s.shutdown())
        self.assertIsNone(s.setup_camera.bubble)
        self.wait(lambda:not last.active)

    def test_detached_preview_timeout_disconnect_and_no_automatic_reconnect(self):
        s = self.shell
        s.show_bar()
        s.set_pref("camera_overlay",True)
        for method in ("timeout","disconnect","hide","disable","hide_bar"):
            with self.subTest(method=method):
                s.input_menu(1)
                self.wait(lambda:s.popup and s.popup.devices)
                s.popup.select_device(0)
                source = s.video_preview.source
                if method=="timeout":
                    source.frame=lambda:None
                self.wait(lambda:source.active)
                s.close_menu()
                panel = s.setup_camera.bubble
                if method=="timeout":
                    s.setup_camera.deadline = monotonic()-1
                    s._step()
                elif method=="disconnect":
                    self.wait(lambda:panel.canvas.image is not None)
                    source.error="Synthetic disconnect"
                    s._step()
                    self.assertTrue(panel._dismiss.isActive())
                    self.assertEqual(panel.canvas.status,"设备已断开")
                    panel._dismiss.timeout.emit()
                elif method=="hide":
                    panel.hide()
                elif method=="disable":
                    s.set_pref("camera",False)
                else:
                    s.hide_bar()
                    s.show_bar()
                self.wait(lambda:not source.active)
                self.assertIsNone(s.setup_camera.bubble)
                self.assertIsNone(s.video_preview.source)
                s.refresh_devices()
                self.assertIsNone(s.video_preview.source)

    def test_queued_preview_cancelled_before_start_does_not_open(self):
        from threading import Event
        s = self.shell
        s.show_bar()
        s.set_pref("camera_overlay", True)
        s.input_menu(1)
        self.wait(lambda:s.popup and s.popup.devices)
        gate, done = Event(), Event()
        s.jobs.run(lambda:gate.wait(4))
        try:
            s.popup.select_device(0)
            source = s.video_preview.source
            s.close_menu()
            self.assertTrue(s.setup_camera.bubble.isVisible())
            with patch.object(source,"start",wraps=source.start) as start:
                s.set_pref("camera_overlay",False)
                s.jobs.run(done.set)
                gate.set()
                self.wait(done.is_set)
                start.assert_not_called()
        finally:
            gate.set()
        self.assertIsNone(s.video_preview.source)
        self.assertIsNone(s.setup_camera.bubble)

    def test_preview_bubble_never_bypasses_exclusion_or_outlives_setup(self):
        s = self.shell
        s.show_bar()
        s.input_menu(1)
        self.wait(lambda:s.popup and s.popup.devices)
        menu = s.popup
        with patch.object(s,"exclude",return_value=False):
            menu.select_device(0)
            self.wait(lambda:menu.canvas.image is not None)
            self.assertIsNone(menu.preview_bubble)
        menu.tick()
        self.assertIsNone(menu.preview_bubble)
        menu.select_device(1)
        self.wait(lambda:menu.preview_bubble and menu.preview_bubble.canvas.image is not None)
        source = s.video_preview.source
        source.error = "Synthetic disconnect"
        menu.tick()
        self.assertEqual(menu.preview_bubble.canvas.status,"设备已断开")
        self.assertTrue(menu.preview_bubble._dismiss.isActive())
        menu.page.findChild(Action,"menu.camera").click()
        self.assertIsNone(menu.preview_bubble)
        self.wait(lambda:not source.active)
        menu.select_device(0)
        self.wait(lambda:menu.preview_bubble and menu.preview_bubble.canvas.image is not None)
        source = s.video_preview.source
        s.hide_bar()
        self.assertIsNone(menu.preview_bubble)
        self.wait(lambda:not source.active)
        self.assertIsNone(s.video_preview.source)

    def test_camera_popover_ratio_and_settings_only_follow_its_own_preview(self):
        from recorder.widgets import Segments
        sh=self.shell
        sh.show_bar()
        sh.input_menu(1)
        self.wait(lambda:sh.popup and sh.popup.devices)
        self.assertIsNone(sh.video_preview.source)
        menu=sh.popup
        menu.select_device(0)
        self.wait(lambda:menu.camera_badge and menu.camera_badge.text()=="16:9")
        menu.camera_badge.click()
        seg=menu.formats.findChild(Segments)
        self.assertEqual(list(seg.items),["auto","1080p","720p"])
        seg.items["720p"].click()
        self.assertEqual(sh.prefs.get("camera_resolution"),"720p")
        self.assertEqual(sh.video_preview.signature[1],(1280,720))
        stream=sh.video_preview.source
        stream.runtime_format=(768,1024,45.)
        stream.available_resolutions=((1024,768),)
        self.wait(lambda:menu.camera_badge.text()=="3:4")
        self.assertEqual(list(menu.formats.rows),["auto","1024x768"])
        self.assertEqual(menu.formats.height(),72)
        menu.formats.rows["1024x768"].click()
        self.assertEqual(sh.video_preview.signature[1],(1024,768))
        menu.page.findChild(Action,"menu.camera").click()
        self.assertIsNone(sh.video_preview.source)
        self.assertEqual(sh.prefs.get("camera_resolution"),"auto")

    def test_studio_windows_caption_and_actions(self):
        s = self.shell
        s.show_bar()
        s.camera_studio()
        studio = s.studio
        self.wait(lambda: studio.ready)
        studio._resize(340, 300)
        minimize, maximize, close = studio.window_buttons
        self.assertEqual([b.objectName() for b in studio.window_buttons],
                         ["studio.minimize", "studio.maximize", "studio.close"])
        for state in (lambda: studio.count(3), lambda: studio.recording(True),
                      lambda: studio.recording(False)):
            state()
            middle = studio.time if studio.live else studio.choose
            self.assertLess(studio.appearance.geometry().right(), middle.x())
            self.assertLess(middle.geometry().right(), minimize.x())
            for button, inset in zip(studio.window_buttons, (114, 76, 38)):
                self.assertEqual(button.geometry(), QRect(studio.body.width()-inset, 0, 38, 48))
                self.assertIs(studio.body.childAt(button.geometry().center()), button)
        original = studio.card()
        QTest.mouseClick(maximize, Qt.MouseButton.LeftButton)
        self.assertEqual(maximize.toolTip(), "还原")
        self.assertGreater(studio.body.width(), original.width())
        studio.grab()
        QTest.mouseClick(maximize, Qt.MouseButton.LeftButton)
        self.assertEqual(maximize.toolTip(), "最大化")
        self.assertEqual(studio.card(), original)
        QTest.mouseClick(minimize, Qt.MouseButton.LeftButton)
        settle()
        self.assertTrue(studio.isMinimized())
        studio.showNormal()
        settle()
        QTest.mouseClick(close, Qt.MouseButton.LeftButton)
        self.assertIsNone(s.studio)

    def test_studio_action_menus_match_input_lists_and_keyboard_choices(self):
        import ctypes
        from ctypes.wintypes import MSG
        from studio.editor_tools import EditorActionMenu
        from recorder.widgets import device_inventory_changed
        message=MSG()
        message.message=0x0219
        message.lParam=0
        for code in (7,0x8000,0x8004,0x8001):
            message.wParam=code
            self.assertEqual(device_inventory_changed(b"windows_generic_MSG",ctypes.addressof(message)),
                             code!=0x8001)
        s=self.shell
        self.backend.list_microphones=lambda:[Device("A","Left"),Device("B","Right")]
        s.show_bar()
        s.camera_studio()
        studio=s.studio
        self.wait(lambda:studio.ready and len(studio.microphones)==2)
        studio.choose.click()
        self.assertIsInstance(s.popup.content,EditorActionMenu)
        self.assertEqual(s.popup.edge,"bottom")
        self.assertEqual([(r.text(),r.selected) for r in s.popup.content.rows],
                         [("Sample camera",True),("Sample video input",False)])
        QTest.keyClick(s.popup.content.rows[1],Qt.Key.Key_Return)
        self.wait(lambda:studio.ready and studio.device.id=="d")
        self.assertIsNone(s.popup)
        self.assertIsNone(s.audio_preview.source)
        studio.mic.click()
        self.assertIsInstance(s.popup.content,EditorActionMenu)
        self.assertEqual(s.popup.edge,"top")
        self.assertEqual([r.selected for r in s.popup.content.rows],[True,False,False])
        self.assertEqual([r.text() for r in s.popup.content.rows[1:]],["Left","Right"])
        QTest.keyClick(s.popup.content.rows[2],Qt.Key.Key_Space)
        self.assertIsNone(s.popup)
        self.assertEqual(s.audio_preview.signature,("B",))
        self.assertEqual(s.prefs.get("microphone_name"),"Right")
        self.assertEqual(studio.mic.accessibleDescription(),"Right")
        studio.mic.click()
        self.assertEqual([r.selected for r in s.popup.content.rows],[False,False,True])
        s.popup.content.rows[0].click()
        self.assertIsNone(s.audio_preview.source)
        self.assertFalse(s.prefs.get("microphone"))
        self.assertEqual(s.prefs.get("microphone_id"),"B")
        source=s.video_preview.source
        s.set_beauty(True)
        self.wait(lambda: not s.reconfigure.isActive())
        s.refresh_devices()
        self.assertIs(s.video_preview.source,source)
        self.assertIsNone(s.video_preview.signature[1])
        studio.choose.click()
        studio._hardware_changed()
        self.assertIsNone(s.popup)
        self.wait(lambda:studio.ready)
        self.assertIs(s.video_preview.source,source)
        studio.start_stop()
        self.phase("recording")
        self.assertIsNone(s.recorder.config.microphone)
        self.assertEqual(s.recorder.config.target_id,"d")
        self.assertFalse(studio.mic.isEnabled())
        self.assertFalse(studio.choose.isVisible())
        studio._hardware_changed()
        self.assertFalse(studio._loading)
        s.stop()
        self.phase("review")
        self.assertTrue(s.complete("save"))

    def test_studio_rescan_invalidates_ready_frame_and_never_opens_a_replacement(self):
        s=self.shell
        devices=[Device("one","First"),Device("two","Second")]
        self.backend.list_cameras=lambda:list(devices)
        s.show_bar()
        s.set_pref("microphone",True)
        s.camera_studio()
        studio=s.studio
        self.wait(lambda:studio.ready)
        self.assertIsNotNone(s.audio_preview.source)
        before=FakePreview.starts
        devices.pop(0)
        studio.reload()
        self.assertFalse(studio.record.isEnabled())
        self.assertFalse(studio.ready)
        self.assertIsNone(studio.canvas.image)
        QTest.keyClick(studio,Qt.Key.Key_Return)
        self.wait(lambda:not studio._loading)
        self.assertEqual(s.phase,"studio")
        self.assertIsNone(studio.device)
        self.assertIsNone(s.video_preview.source)
        self.assertIsNone(s.audio_preview.source)
        self.assertEqual(FakePreview.starts,before)
        self.assertFalse(studio.record.isEnabled())
        QTest.keyClick(studio,Qt.Key.Key_Space)
        self.assertIsNone(s.recorder)
        studio.use_device(studio.devices[0])
        self.wait(lambda:studio.ready)
        self.assertEqual(s.video_preview.signature[0],"two")
        devices.clear()
        studio.reload()
        self.wait(lambda:not studio._loading)
        self.assertFalse(studio.ready)
        self.assertIsNone(s.video_preview.source)
        self.assertIsNone(s.audio_preview.source)
        self.assertFalse(studio.record.isEnabled())
        devices.append(Device("two","Second"))
        self.assertFalse(studio.choose.isEnabled())
        studio._hardware_changed()
        self.wait(lambda:studio.ready)
        self.assertEqual(studio.device.id,"two")
        QTest.keyClick(studio,Qt.Key.Key_Escape)
        self.phase("setup")
        self.assertEqual(s.prefs.get("camera_id"),"")
        self.assertEqual(s.mode,"display")
        self.wait(lambda:FakePreview.stops==FakePreview.starts)

    def test_studio_prompter_native_layout_actions_and_lines(self):
        from recorder.prompter import StudioPrompter
        from studio.editor_tools import EditorActionMenu
        from studio.theme import configure
        s=self.shell
        for language, widths, caption in (("zh", (48,80,50), "偏离稿件时提示"),
                                          ("en", (70,122,57), "Hint when off script")):
            configure(ROOT.parent/"dogsc"/"Resources", language, "light")
            s.set_appearance("language",language)
            frame=QWidget()
            frame.resize(720,405)
            frame.show()
            s.prefs.set("memo","")
            s.prefs.set("memo_size",22)
            s.prefs.set("memo_warning",False)
            s.prefs.set("memo_x",.5)
            s.prefs.set("memo_y",.04)
            with patch.object(s,"studio",SimpleNamespace(canvas=frame)):
                memo=StudioPrompter(s)
                memo.present(True)
                settle()
                self.assertTrue(memo.placeholder.isVisible())
                self.assertFalse(memo.read.isEnabled())
                self.assertEqual((memo.rows.width(),memo.read.width(),memo.done.width()),widths)
                self.assertEqual(memo.choices.x(),54+widths[0])
                self.assertEqual(memo.geometry().getRect(),(110,32,500,341))
                self.assertEqual(memo.placeholder.mapTo(frame,QPoint()),QPoint(147,92))
                memo.options.click()
                self.assertIsInstance(memo._menu.content,EditorActionMenu)
                self.assertEqual(memo._menu.edge,"top")
                item=memo._menu.content.rows[0]
                self.assertEqual(item.text(),caption)
                self.assertFalse(item.selected)
                QTest.keyClick(item,Qt.Key.Key_Return)
                self.assertTrue(memo.warn and s.prefs.get("memo_warning"))
                self.assertIsNone(memo._menu)
                memo.options.click()
                self.assertTrue(memo._menu.content.rows[0].selected)
                memo._menu.close()
                memo.editor.setPlainText("A😀\nTwo\nThree\nFour")
                self.assertTrue(memo.read.isEnabled())
                self.assertFalse(memo.placeholder.isVisible())
                cursor=memo.editor.textCursor()
                cursor.setPosition(5)
                memo.editor.setTextCursor(cursor)
                memo.choices.items[1].click()
                memo.read.click()
                self.assertEqual((memo.index,memo.offset,memo.lines[1].text),(1,4,"Two"))
                self.assertEqual(memo.geometry().getRect(),(173,21,374,66))
                for count,y,height in ((2,20,96),(3,19,126)):
                    memo.edit.click()
                    self.assertEqual(memo.editor.textCursor().position(),4)
                    memo.choices.items[count].click()
                    QTest.keyClick(memo.editor,Qt.Key.Key_Return,Qt.KeyboardModifier.ControlModifier)
                    self.assertEqual((memo.index,memo.count),(1,count))
                    self.assertEqual(memo.geometry().getRect(),(173,y,374,height))
                start=memo.pos()
                QTest.mousePress(memo,Qt.MouseButton.LeftButton,pos=QPoint(100,36))
                QTest.mouseMove(memo,QPoint(103,36))
                QTest.mouseRelease(memo,Qt.MouseButton.LeftButton,pos=QPoint(103,36))
                self.assertEqual(memo.pos(),start)
                memo.next.click()
                self.assertEqual(memo.index,2)
                self.assertEqual(memo._movement.name,"prompter")
                memo.previous.click()
                self.assertEqual(memo.index,1)
                frame.resize(400,300)
                memo.resize_for_canvas()
                self.wait(lambda:not memo._reflow.isActive())
                self.assertEqual(memo.offset,4)
                memo.hide()
            frame.close()
            frame.deleteLater()
        configure(ROOT.parent/"dogsc"/"Resources", "zh", "light")

    def test_studio_follow_cues_track_current_microphone_not_next_take_preference(self):
        from threading import Event
        s = self.shell
        s.show_bar()
        s.set_pref("memo","DogSC\nOne\nTwo\nThree\nFour")
        s.set_pref("studio_prompt",True)
        s.set_pref("memo_warning",True)
        s.set_pref("microphone",True)
        s.camera_studio()
        self.wait(lambda:s.studio.ready)
        memo = s.memo
        normal = memo.height()
        s.studio.record.click()
        self.phase("recording")
        s.show_settings()
        s.settings_dialog.navigate("recording")
        s.settings_dialog.page.findChild(Action,"settings.microphone").click()
        self.assertFalse(s.prefs.get("microphone"))
        self.assertTrue(s.live_microphone())
        s.settings_dialog.close()
        feed = object()
        rec = s.recorder
        requests = []
        rec.microphone_window = lambda:requests.append(1) or feed
        with patch("speech.prompter.Follower") as factory:
            follower = factory.return_value.start.return_value
            follower.done = Event()
            follower.position = 10
            follower.script.off_script = True
            memo._hovered = False
            memo.follow(rec)
            memo.follow(rec)
            self.assertEqual(requests,[1])
            self.assertEqual(memo.index,2)
            self.assertTrue(memo._warning)
            self.assertEqual(memo.height(),normal+19)
            self.assertEqual(memo.previous.view_opacity,.45)
            memo._hovered = True
            memo._buttons()
            self.assertEqual(memo.previous.view_opacity,1.)
            memo.previous.click()
            self.assertEqual(memo.index,1)
            self.assertFalse(memo._warning)
            self.assertEqual(memo.height(),normal)
            follower.seek.assert_called_once_with(memo.offset)
            follower.done.set()
            follower.failed = True
            memo.follow(rec)
            self.assertTrue(memo._unavailable)
            self.assertEqual(memo.height(),normal+19)
            follower.stop.assert_called_once()
        s.stop()
        self.phase("review")
        self.assertTrue(s.complete("save"))

    def test_studio_prompter_unavailable_follow_keeps_manual_navigation(self):
        s=self.shell
        s.show_bar()
        s.set_pref("countdown",0)
        s.set_pref("memo","One\nTwo\nThree")
        s.set_pref("studio_prompt",True)
        s.camera_studio()
        self.wait(lambda:s.studio.ready)
        memo=s.memo
        normal=memo.height()
        s.studio.record.click()
        self.phase("recording")
        requested=[]
        # No real model, audio device, feed, or server is used.
        recorder=SimpleNamespace(microphone_window=lambda:requested.append(True))
        memo.follow(recorder)
        self.assertFalse(requested)
        with patch.object(s.prefs,"get",side_effect=lambda key,original=s.prefs.get:
                          True if key=="microphone" else original(key)):
            s.recorder.microphone_window = recorder.microphone_window
            memo.follow(s.recorder)
            self.assertFalse(requested)
            memo.follow(recorder)
            memo.follow(recorder)
        self.assertEqual(requested,[True])
        self.assertTrue(memo._unavailable)
        self.assertEqual(memo.height(),normal+19)
        memo.next.click()
        self.assertEqual(memo.index,1)
        self.assertTrue(memo._unavailable)
        memo.edit.click()
        memo.done.click()
        self.assertFalse(memo._unavailable)
        self.assertEqual(memo.height(),normal)
        s.stop()
        self.phase("review")
        self.assertTrue(s.complete("save"))

    def test_studio_discard_confirmed_retains_camera_script_and_returns_to_origin(self):
        s=self.shell
        s.show_bar()
        s.set_pref("countdown",0)
        s.set_pref("memo","One\nTwo\nThree\nFour")
        s.set_pref("studio_prompt",True)
        s.camera_studio()
        studio=s.studio
        self.wait(lambda:studio.ready)
        studio.use_device(studio.devices[1])
        self.wait(lambda:studio.ready)
        memo=s.memo
        memo.step(1)
        self.assertEqual(memo.offset,4)
        studio.record.click()
        self.phase("recording")
        memo.step(2)
        self.assertEqual(memo.index,3)
        folder=s.recorder.config.folder
        with patch("recorder.shell.QFile") as queue:
            queue.supportsMoveToTrash.return_value=True
            queue.moveToTrash.return_value=(True,"")
            with patch.object(s,"_confirm",return_value=False):
                s.request_discard()
            self.assertEqual(s.phase,"recording")
            self.assertEqual(memo.index,3)
            queue.moveToTrash.assert_not_called()
            with patch.object(s,"_confirm",return_value=True):
                s.request_discard()
            self.phase("studio")
            self.wait(lambda:studio.ready)
            queue.moveToTrash.assert_called_once_with(str(folder))
        self.assertIs(s.studio,studio)
        self.assertIs(s.memo,memo)
        self.assertEqual((memo.index,memo.offset),(1,4))
        self.assertEqual(studio.device.id,"d")
        self.assertFalse(studio.live)
        self.assertTrue(studio.record.isEnabled())
        self.assertIsNone(s.notice)
        self.assertIsNone(s.review)
        self.assertTrue((folder/"media/screen-0001.mp4").is_file())
        self.assertNotIn(folder,s.prefs.pending())
        s.leave_studio()

    def test_studio_abandon_failure_keeps_capture_and_review(self):
        s=self.shell
        s.show_bar()
        s.set_pref("countdown",0)
        for failure in ("trash","finalize"):
            s.camera_studio()
            studio=s.studio
            self.wait(lambda:studio.ready)
            studio.record.click()
            self.phase("recording")
            recorder=s.recorder
            folder=recorder.config.folder
            with patch("recorder.shell.QFile") as queue,patch.object(s,"_confirm",return_value=True):
                queue.supportsMoveToTrash.return_value=True
                queue.moveToTrash.return_value=(False,"")
                if failure=="finalize":
                    stop=recorder.stop
                    def partial():
                        result=stop()
                        recorder.error="Test interruption"
                        return result
                    recorder.stop=partial
                s.request_discard()
                self.phase("review")
                if failure=="trash":
                    queue.moveToTrash.assert_called_once_with(str(folder))
                    self.assertIsNotNone(s.dialog)
                    s.dialog.reject()
                else:
                    queue.moveToTrash.assert_not_called()
                    self.assertIn("Test interruption",s.result.warnings)
            self.assertIsNone(s.studio)
            self.assertIsNotNone(s.review)
            self.assertTrue((folder/"media/screen-0001.mp4").is_file())
            self.assertIn(folder,s.prefs.pending())
            self.assertTrue(s.complete("save"))
            s.show_bar()

    def test_studio_restart_preserves_transient_input_and_restores_screen_camera(self):
        from recorder.widgets import Segments
        s=self.shell
        s.show_bar()
        s.set_mode("region")
        s.set_pref("camera",True)
        s.set_pref("camera_id","c")
        s.set_pref("camera_resolution","720p")
        s.set_pref("countdown",3)
        s.input_menu(1)
        self.wait(lambda:s.popup and not s.popup._loading)
        s.popup.page.findChild(Action,"menu.camera_studio").click()
        self.wait(lambda:s.studio and s.studio.ready)
        studio=s.studio
        self.assertEqual(studio.device.id,"c")
        studio.use_device(studio.devices[1])
        self.assertFalse(studio.record.isEnabled())
        self.wait(lambda:studio.ready)
        studio.options.click()
        options=s.popup.findChild(Segments,"menu.camera_resolution")
        options.items["1080p"].click()
        self.assertFalse(studio.record.isEnabled())
        s.close_menu()
        self.wait(lambda:studio.ready)
        self.assertEqual(s.video_preview.signature[:2],("d",(1920,1080)))
        self.assertEqual(s.prefs.get("camera_id"),"d")
        self.assertEqual(self.settings.value("recorder/camera_id"),"c")
        self.assertEqual(self.settings.value("recorder/camera_resolution"),"720p")
        self.assertEqual(self.settings.value("recorder/mode"),"region")
        studio.record.click()
        self.phase("countdown")
        QTest.keyClick(studio,Qt.Key.Key_Escape)
        self.phase("studio")
        self.assertEqual(studio.device.id,"d")
        self.assertTrue(studio.record.isEnabled())
        studio.record.click()
        s.skip_countdown()
        self.phase("recording")
        cfg=s.recorder.config
        self.assertEqual((cfg.mode,cfg.target_id,cfg.camera_resolution),("camera","d",(1920,1080)))
        self.assertIsNone(cfg.camera)
        self.assertFalse(cfg.system_audio)
        with patch.object(s,"_confirm",return_value=True),patch("recorder.shell.QFile") as queue:
            queue.supportsMoveToTrash.return_value=True
            queue.moveToTrash.return_value=(True,"")
            s.request_restart()
            self.phase("countdown")
            queue.moveToTrash.assert_called_once_with(str(cfg.folder))
        self.assertTrue((cfg.folder/"media/screen-0001.mp4").is_file())
        self.assertEqual(s.studio.device.id,"d")
        s.skip_countdown()
        self.phase("recording")
        self.assertNotEqual(s.recorder.config.folder,cfg.folder)
        self.assertEqual(s.recorder.config.target_id,"d")
        self.assertEqual(s.recorder.config.camera_resolution,(1920,1080))
        s.stop()
        self.phase("review")
        self.assertIsNone(s.studio)
        self.assertEqual(s.mode,"region")
        self.assertEqual(s.prefs.get("camera_id"),"c")
        self.assertEqual(s.prefs.get("camera_resolution"),"720p")
        self.assertEqual(s.camera_name,"Sample camera")
        self.assertTrue(s.complete("save"))
        config=s.prefs.capture_options(Target("region","display","Sample",(0,0,320,180)))
        self.assertEqual((config["camera"],config["camera_resolution"]),("c",(1280,720)))

    def test_studio_empty_choices_and_camera_settings(self):
        from recorder.widgets import Segments
        self.backend.list_cameras = list
        s = self.shell
        s.show_bar()
        s.camera_studio()
        self.wait(lambda: not s.studio._loading)
        self.assertFalse(s.studio.record.isEnabled())
        self.assertEqual(s.studio.record.disabled_opacity, 1.)
        s.studio.options.click()
        settle()
        options = s.popup.findChild(Segments, "menu.camera_resolution")
        self.assertEqual(list(options.items), ["auto"])
        s.close_menu()
        s.recorder = FakeRecorder(CaptureConfig(folder=self.root))
        s.recorder.warnings = ["麦克风录制异常。设备已断开"]
        s.studio.recording(True)
        s.studio.tick()
        self.assertTrue(s.studio.level.warning)
        self.assertEqual(s.studio.level.accessibleDescription(), s.recorder.warnings[0])
        s.studio.recording(False)
        self.assertFalse(s.studio.level.warning)
        s.recorder = None
        s.leave_studio()
        self.phase("setup")

    def test_external_picker_rescan_removal_and_cancel(self):
        s = self.shell
        attached = []
        self.backend.list_cameras = lambda: list(attached)
        s.show_bar()
        s.set_mode("device")
        s.begin()
        self.wait(lambda: s.popup and not s.popup._loading)
        popup = s.popup
        self.assertEqual((popup.card().width(),popup.card().height()),(358,194))
        self.assertTrue(popup.scan.isVisible())
        self.assertFalse(popup.start.isEnabled())
        attached[:] = [Device(str(i),"USB Capture") for i in range(6)]
        popup.scan.click()
        self.wait(lambda: len(popup.rows) == 6)
        self.assertTrue(popup.refresh.isVisible())
        self.assertEqual(popup.card().height(),298)
        self.assertEqual(popup.focus_index,-1)
        QTest.keyClick(popup,Qt.Key.Key_Return)
        self.assertIsNone(s.recorder)
        QTest.keyClick(popup,Qt.Key.Key_Up)
        self.assertEqual(popup.focus_index,5)
        QTest.keyClick(popup,Qt.Key.Key_Down)
        self.assertEqual(popup.focus_index,5)
        popup.rows[1].click()
        self.assertEqual(popup.selected_id,"1")
        self.assertIsNone(s.recorder)
        attached.reverse()
        popup.refresh.click()
        self.wait(lambda: not popup._loading)
        self.assertEqual(popup.focus_index,4)
        self.assertTrue(popup.start.isEnabled())
        attached.pop(4)
        popup._hardware_changed()
        self.wait(lambda: len(popup.rows)==5)
        self.assertEqual(popup.focus_index,-1)
        self.assertFalse(popup.start.isEnabled())
        QTest.keyClick(popup,Qt.Key.Key_R,Qt.KeyboardModifier.ControlModifier)
        self.assertIsNone(s.recorder)
        QTest.keyClick(popup,Qt.Key.Key_Escape)
        self.wait(lambda: s.popup is None)
        self.assertEqual(s.phase,"setup")

    def test_external_picker_is_local_to_device_window_and_bar(self):
        s = self.shell
        attached = [Device("a","USB A"), Device("b","USB B")]
        self.backend.list_cameras = lambda: list(attached)
        s.show_bar()
        s.set_mode("device")
        s.toggle_memo()
        self.assertTrue(s.memo.isVisible())
        s.begin()
        self.wait(lambda: s.popup and not s.popup._loading)
        panel = s.popup
        self.assertIsNone(s.memo)
        self.assertEqual(panel.windowType(), Qt.WindowType.Tool)
        self.assertIsNone(self.app.activePopupWidget())
        old = panel.card()
        s.bar.place(s.bar.card().topLeft()+QPoint(40,0))
        settle(30)
        self.assertEqual(panel.card().x(), old.x()+40)
        QTest.keyClick(s.bar.wheel, Qt.Key.Key_Down)
        self.assertEqual(panel.selected_id, "a")
        self.assertEqual(s.mode, "device")
        QTest.keyClick(s.bar.ready, Qt.Key.Key_Down)
        self.assertEqual(panel.selected_id, "b")
        unrelated = QWidget()
        QTest.keyClick(unrelated, Qt.Key.Key_Up)
        self.assertEqual(panel.selected_id,"b")
        with patch.object(s, "capture_chosen") as chosen:
            QTest.keyClick(unrelated, Qt.Key.Key_R, Qt.KeyboardModifier.ControlModifier)
            chosen.assert_not_called()
            QTest.keyClick(s.bar, Qt.Key.Key_R, Qt.KeyboardModifier.ControlModifier)
            self.assertEqual(chosen.call_count,1)
            self.assertEqual(chosen.call_args.args[0].target_id,"b")
        QTest.keyClick(s.bar,Qt.Key.Key_Escape)
        self.wait(lambda: s.popup is None and s.memo and s.memo.isVisible())
        self.assertIsNone(s._device_panel)
        self.assertEqual(s.phase, "setup")

    def test_external_picker_retains_selection_behind_input_popover(self):
        s = self.shell
        attached = [Device("a","USB A"), Device("b","USB B")]
        self.backend.list_cameras = lambda: list(attached)
        s.show_bar()
        s.set_mode("device")
        s.begin()
        self.wait(lambda: s.popup and not s.popup._loading)
        panel = s.popup
        panel.rows[1].click()
        s.bar.inputs[2].click()
        self.assertEqual(s.popup.topic,"system_audio")
        self.assertTrue(panel.isVisible())
        attached.reverse()
        panel._hardware_changed()
        self.wait(lambda: not panel._loading)
        self.assertEqual(panel.focus_index,0)
        s.popup.close()
        self.wait(lambda: s.popup is panel)
        self.assertEqual(panel.selected_id,"b")
        self.assertTrue(panel.start.isEnabled())
        s.input_menu(3)
        self.assertEqual(s.popup.topic,"save")
        attached.pop(0)
        panel._hardware_changed()
        self.wait(lambda: not panel._loading)
        self.assertIsNone(panel.selected_id)
        self.assertFalse(panel.start.isEnabled())
        s.set_mode("display")
        self.assertIsNone(s.popup)
        self.assertIsNone(s._device_panel)
        self.assertFalse(panel.isVisible())
        self.assertIsNone(s.recorder)

    def test_external_picker_geometry_and_original_motion(self):
        import ui_motion
        s = self.shell
        self.backend.list_cameras = list
        for language in ("en","zh"):
            s.set_appearance("language",language)
            s.show_bar()
            s.set_mode("device")
            s.begin()
            self.wait(lambda: s.popup and not s.popup._loading)
            panel = s.popup
            self.assertEqual(panel.scan.geometry().getRect(),
                             (247,145,91,32) if language=="en" else (240,145,98,32))
            for label in panel.empty.findChildren(QLabel):
                self.assertTrue(label.text())
                self.assertEqual(label.width(),262)
            panel.update_devices([Device(str(i), f"USB {i}") for i in range(6)])
            settle()
            self.assertEqual(panel.start.geometry().getRect(),
                             (183,249,155,32) if language=="en" else (230,249,108,32))
            self.assertEqual(panel.start.toolTip(),"Ctrl+R")
            self.assertFalse(panel.start.isEnabled())
            self.assertEqual(panel.rows[0].geometry().getRect(),(0,2,313,42))
            self.assertEqual(panel.scroll.viewport().height(),184)
            QTest.keyClick(s.bar,Qt.Key.Key_Up)
            self.assertEqual(panel.selected_id,"5")
            self.assertTrue(panel.start.isEnabled())
            for motion in (panel._scroll, panel.rows[5]._chosen):
                self.assertEqual(motion.name,"snappy")
                motion.setCurrentTime(35)
                self.assertAlmostEqual(motion.current,motion.end*ui_motion.value("snappy",.035))
                motion.setCurrentTime(motion.duration())
            scroll = panel.scroll.verticalScrollBar()
            self.assertEqual(scroll.value(),scroll.maximum())
            self.assertEqual(panel.rows[5]._hover_curve.name,"fade")
            self.assertEqual(panel.start._hover_curve.name,"micro")
            self.assertEqual(panel.cancel._hover_curve.name,"hoverOut")
            panel.close()
            self.wait(lambda: not s.popup)

    def test_usb_capture_card_and_separate_microphone(self):
        s = self.shell
        card = Device(r"USB\VID_0001&PID_0002\card-B", "USB Capture")
        # Two identical marketing names: selection must pass the exact ID.
        self.backend.list_cameras = lambda: [Device("card-A", "USB Capture"), card]
        self.backend.list_microphones = lambda: [Device("voice-1", "USB Voice")]
        s.show_bar()
        s.set_mode("device")
        s.set_pref("microphone_id", "voice-1")
        s.set_pref("microphone", True)
        s.set_pref("audio_scope", "window")
        for enabled in (True, False):
            settle(100)
            if not enabled:
                s.input_menu(2)
                self.wait(lambda: s.popup and s.popup.topic == "system_audio")
                switch = s.popup.findChild(Action, "menu.system_audio")
                self.assertTrue(switch.isChecked())
                switch.click()
                s.close_menu()
                settle(80)
            s.begin()
            self.wait(lambda: s.popup and len(s.popup.rows) == 2)
            self.assertEqual(s.popup.card().height(),206)
            self.assertEqual(s.popup.focus_index, -1)
            QTest.keyClick(s.popup, Qt.Key.Key_Down)
            QTest.keyClick(s.popup, Qt.Key.Key_Down)
            self.assertEqual(s.popup.selected_id,card.id)
            self.assertIsNone(s.recorder)
            if enabled:
                QTest.keyClick(s.popup, Qt.Key.Key_Return)
            else:
                QTest.keyClick(s.popup,Qt.Key.Key_R,Qt.KeyboardModifier.ControlModifier)
            self.phase("recording")
            config = s.recorder.config
            self.assertEqual((config.mode, config.target_id), ("device", card.id))
            self.assertIs(config.system_audio, enabled)
            self.assertEqual(config.microphone, "voice-1")
            self.assertIsNone(config.camera)
            self.assertFalse(config.cursor)
            self.assertNotEqual(config.audio_scope, "window")
            s.stop()
            self.phase("review")
            self.assertTrue(s.complete("save"))

    def test_studio_error_only_shades_the_original_message_box(self):
        from recorder.studio import VideoCanvas
        view = VideoCanvas(self.shell)
        view.resize(360,200)
        view.camera_well = True
        image = QImage(360,200,QImage.Format.Format_RGB32)
        image.fill(QColor("#16547e"))
        view.update_video(image,"设备已断开")
        shot = view.grab().toImage()
        at = lambda x,y: shot.pixelColor(int(x*shot.devicePixelRatio()),int(y*shot.devicePixelRatio()))
        self.assertEqual(at(48,100),image.pixelColor(48,100))
        self.assertLess(at(180,81).blue(),60)
        self.assertEqual(at(180,60),image.pixelColor(180,60))
        view.close()

    def test_review_fits_the_camera_inside_the_recorded_screen_after_play(self):
        from recorder.review import _ReviewPicture
        from studio import scene_store
        from formats.styles import camera_style
        s = self.shell
        def picture(w,h):
            view = _ReviewPicture(s,None,SimpleNamespace(width=w,height=h,camera=True))
            view.resize(338,191)
            source = QImage(w,h,QImage.Format.Format_RGB32)
            source.fill(QColor("#126c55"))
            view.update_video(source)
            view.overlay = QImage(160,90,QImage.Format.Format_RGB32)
            view.overlay.fill(QColor("#fd4412"))
            return view
        for w,h in ((960,540),(540,960),(1920,400),(240,110)):
            view = picture(w,h)
            screen,frame,radius,border = view.placement()
            scale = min(338/w,191/h)
            edge = max(72,.29*min(w,h))*scale
            inset = (.035*min(w,h)+3)*scale
            self.assertTrue(screen.contains(frame))
            self.assertAlmostEqual(frame.width(),edge)
            self.assertAlmostEqual(frame.height(),edge)
            self.assertAlmostEqual(frame.left(),screen.left()+inset+.96*(screen.width()-edge-2*inset))
            self.assertAlmostEqual(frame.top(),screen.top()+inset+.47*(screen.height()-edge-2*inset))
            self.assertAlmostEqual(radius,edge*.25)
            self.assertAlmostEqual(border,3*scale)
            point = (frame.center()*view.devicePixelRatioF()).toPoint()
            self.assertEqual(view.grab().toImage().pixelColor(point),QColor("#126c55"))
            view.composed = True
            shot = view.grab().toImage()
            self.assertEqual(shot.pixelColor(point),QColor("#fd4412"))
            self.assertNotEqual(shot.pixelColor((QPointF(290,153)*view.devicePixelRatioF()).toPoint()),QColor("#fd4412"))
            view.close()
        for params in (dict(isHidden=True),dict(isFullscreen=True),dict(shape="圆形",position={"x":0,"y":1})):
            scene_store.store(s.settings,[dict(name="Test",id="one",version=3,style=camera_style(params,960,540))])
            s.settings.setValue(scene_store.DEFAULT,"one")
            view = picture(960,540)
            if params.get("isHidden"):
                self.assertIsNone(view.placement())
            else:
                screen,frame,radius,border = view.placement()
                if params.get("isFullscreen"):
                    self.assertEqual((frame,radius,border),(screen,0.,0.))
                else:
                    self.assertAlmostEqual(radius,frame.width()/2)
                    self.assertAlmostEqual(frame.left()-screen.left(),screen.bottom()-frame.bottom())
                    self.assertLess(frame.center().x(),screen.center().x())
            view.close()
        scene_store.store(s.settings,[dict(name="Test",id="one",version=3,style=dict(camera_w=None,camera_radius=[]))])
        view = picture(960,540)
        self.assertAlmostEqual(view.placement()[1].height(),.29*338*540/960)
        view.close()

    def _saved_take_with_default_scene(self,mode,overlay=False):
        import json
        from studio import storage,scene_store
        from formats.styles import camera_style
        media = self.root/"Synthetic.dogscproject"/"media"
        primary = media/"screen.mp4"
        synthetic_clip(primary)
        raw = primary.read_bytes()
        side = media/"second.mp4" if overlay else None
        if side:
            side.write_bytes(raw)
        recording = CaptureResult(primary,2.,960,540,30,camera=side,source_kind=mode,
            camera_mirror=False,camera_beauty=.42,camera_whitening=.34,
            camera_crop=(.04,0.,.92,1.) if side else None)
        style = camera_style(dict(isMirrored=True,isHidden=mode=="camera",shape="圆形",
            contentScale=1.8,contentPosition={"x":.25,"y":.75},
            beauty=dict(smoothing=.81,whitening=.92)),960,540)
        style["camera_crop"] = [.1,.1,.8,.8]
        preset = dict(id="one",name="Test",version=3,ratio="1:1",crop=[.1,.15,.7,.75],style=style)
        scene_store.store(self.settings,[preset])
        scene_store.set_default(self.settings,"one")
        self.settings.setValue(scene_store.WITH_CROP,"one")
        path = storage.capture_project(recording,[],False,settings=self.settings)
        doc,_,warnings = storage.load(path)
        self.assertFalse(warnings)
        self.assertEqual(primary.read_bytes(),raw)
        if side:
            self.assertEqual(side.read_bytes(),raw)
        saved = json.loads(path.read_text(encoding="utf8"))
        self.assertEqual(doc["scene_id"],"one")
        self.assertEqual(scene_store.by_id(self.settings,"one")["style"]["camera_beauty"],.81)
        return doc,saved

    def test_camera_track_pick_takes_priority_over_default_scene_after_reopening(self):
        doc,saved = self._saved_take_with_default_scene("window",overlay=True)
        style = doc["style"]
        self.assertEqual((style["camera_mirror"],style["camera_beauty"],style["camera_whitening"]),(False,.42,.34))
        self.assertEqual(style["camera_crop"],[.04,0.,.92,1.])
        self.assertEqual(style["camera_shape"],"circle")
        self.assertEqual(doc["clips"][0]["crop"],[.1,.15,.7,.75])
        self.assertEqual(doc["ratio"],"1:1")
        self.assertFalse(saved["camera"]["isMirrored"])
        self.assertEqual(saved["camera"]["beauty"],dict(smoothing=.42,whitening=.34))
        self.assertAlmostEqual(saved["camera"]["contentScale"],1.8)

    def test_camera_only_reopens_uncropped_and_fullscreen_even_with_a_default_scene(self):
        doc,saved = self._saved_take_with_default_scene("camera")
        style = doc["style"]
        self.assertEqual((doc["width"],doc["height"],doc["ratio"]),(960,540,"适应"))
        self.assertEqual(doc["clips"][0]["crop"],[0.,0.,1.,1.])
        self.assertTrue(doc["clips"][0]["camera_only"])
        self.assertTrue(style["camera_visible"] and style["camera_fullscreen"])
        self.assertNotIn("camera_crop",style)
        self.assertEqual((style["camera_mirror"],style["camera_beauty"],style["camera_whitening"]),(False,.42,.34))
        self.assertFalse(saved["camera"]["isMirrored"])
        self.assertEqual(saved["camera"]["beauty"],dict(smoothing=.42,whitening=.34))
        self.assertEqual(saved["camera"]["contentScale"],1.)
        self.assertEqual(saved["camera"]["contentPosition"],dict(x=.5,y=.5))
        self.assertEqual(saved["canvas"]["aspectRatio"],"适应")

    def test_screen_take_without_camera_preserves_default_scene_ratio_crop_and_style(self):
        doc,saved = self._saved_take_with_default_scene("display")
        self.assertEqual(doc["ratio"],"1:1")
        self.assertEqual(doc["clips"][0]["crop"],[.1,.15,.7,.75])
        self.assertNotIn("camera",doc["clips"][0])
        self.assertTrue(doc["style"]["camera_mirror"])
        self.assertEqual(saved["camera"]["beauty"],dict(smoothing=.81,whitening=.92))
        self.assertEqual(saved["canvas"]["aspectRatio"],"1:1")

    def test_review_camera_matches_export(self):
        from engine.overlays import _beauty
        from recorder.review import review_camera_frame
        from recorder.studio import display_image

        s = self.shell
        s.show_bar()
        screen = self.root / "Test.dogscproject" / "media" / "test.mp4"
        synthetic_clip(screen)
        result = CaptureResult(screen, 2., 960, 540, 30, camera=screen, camera_mirror=True,
                               camera_beauty=.8, camera_whitening=.65)
        s.result = result
        s._show_review()
        self.wait(lambda: s.review.canvas.overlay is not None and not s.review._camera_busy)
        canvas = s.review.canvas
        self.assertFalse(canvas.composed)
        s.review._show_transport(True)
        self.assertTrue(canvas.composed)
        size = .29 * min(canvas.width()*540/960,canvas.height()) * canvas.devicePixelRatioF()
        # Asymmetric, synthetic swatches. There is no actual camera input.
        swatches = np.full((120, 200, 3), (190, 134, 108), dtype=np.uint8)
        swatches[:, :50] = (20, 91, 197)
        swatches[::4, 60:] += 13
        source = display_image(swatches)
        original = source.copy()
        expected = _beauty(source.convertToFormat(QImage.Format.Format_RGB32), size*1.4, .8, .65)
        expected = expected.flipped(Qt.Orientation.Horizontal)
        s.review._camera_frame(SimpleNamespace(isValid=lambda: True, toImage=lambda: source))
        self.wait(lambda: not s.review._camera_busy)
        self.assertEqual(canvas.overlay, expected)
        # Skin-coloured swatches are not faces. Preserve them exactly.
        raw = original.convertToFormat(QImage.Format.Format_RGB32)
        raw = raw.scaled(expected.size(), Qt.AspectRatioMode.KeepAspectRatio,
                         Qt.TransformationMode.SmoothTransformation)
        self.assertEqual(canvas.overlay.pixelColor(2, 20).red(), raw.pixelColor(raw.width()-3, 20).red())
        self.assertEqual(source, original)
        untouched = CaptureResult(screen, 2., 960, 540, 30, camera=screen)
        self.assertEqual(review_camera_frame(source, untouched, size), original)
        self.assertTrue(s.complete("save"))

    def test_review_primary_camera_applies_style_to_poster_and_seeks_without_writing_raw_video(self):
        from engine.overlays import _beauty
        from recorder.review import first_frame
        from recorder.studio import display_image

        s = self.shell
        s.show_bar()
        path = self.root / "Camera.dogscproject" / "media" / "camera.mp4"
        synthetic_clip(path)
        original = path.read_bytes()
        s.result = CaptureResult(path, 2., 960, 540, 30, source_kind="camera",
                                 camera_mirror=True, camera_beauty=.7, camera_whitening=.4)
        s._show_review()
        review = s.review
        canvas = review.canvas
        size = max(canvas.width(), canvas.height()) * canvas.devicePixelRatioF()

        def expected(image):
            raw = image.convertToFormat(QImage.Format.Format_RGB32)
            return _beauty(raw, size*1.4, .7, .4).flipped(Qt.Orientation.Horizontal)

        self.wait(lambda: review.poster is not None and not review._camera_busy)
        self.assertEqual(review.poster, expected(display_image(first_frame(path))))
        self.assertIsNone(review.camera_player)
        # The decoder can publish a PTS on its own thread one event loop turn
        # before Review._frame receives the frame and starts its style job.
        delivered = []
        review.video_sink.videoFrameChanged.connect(
            lambda frame: delivered.append(frame.startTime()) if frame.isValid() else None,
            Qt.ConnectionType.QueuedConnection)
        review.seek_to(500)
        review.seek_to(1000)
        self.wait(lambda: delivered and delivered[-1] == 1000000 and not review._camera_busy)
        self.assertEqual(review.video_sink.videoFrame().startTime(), 1000000)
        raw = review.video_sink.videoFrame().toImage()
        self.assertEqual(canvas.image, expected(raw))
        self.assertIsNone(canvas.overlay)
        self.assertTrue(s.complete("save"))
        self.assertEqual(path.read_bytes(), original)

    def test_appearance_plates_and_original_interactions(self):
        from PySide6.QtCore import QEvent
        from PySide6.QtGui import QEnterEvent
        from recorder.settings import AppearanceChoices, Appearance, _appearance_plate
        import ui_motion

        illustrations = ["ring"]+[f"choice-{mode}-{flag}" for mode in ("system","light","dark")
                                  for flag in ("on","off")]
        for dark in (False,True):
            for scale in (1,2):
                for name in illustrations+["wash-idle","wash-hover","wash-press"]:
                    img = _appearance_plate(name,dark,scale)
                    self.assertEqual(img.devicePixelRatio(),scale)
                    self.assertEqual(img.deviceIndependentSize().toTuple(),
                                     (82,73 if name.startswith("wash-") else 52))
                    self.assertTrue(img.hasAlphaChannel())
                    if name.startswith("choice-"):
                        self.assertEqual(img.pixelColor(20*scale,0).alpha()>0,name.endswith("-on"))

        sh=self.shell
        sh.show_settings()
        dialog=sh.settings_dialog
        dialog.navigate("general")
        self.wait(lambda:not dialog._swap.state().value)
        def read():
            group=dialog.page.findChild(AppearanceChoices)
            self.assertEqual(group.size().toTuple(),(262,73))
            options={x.mode:x for x in group.findChildren(Appearance)}
            self.assertEqual([options[k].x() for k in ("system","light","dark")],[0,90,180])
            return group,options

        group,options=read()
        dark=options["dark"]
        self.assertTrue(options["light"].selected)
        enter=QEnterEvent(QPointF(40,20),QPointF(40,20),QPointF(40,20))
        self.app.sendEvent(dark,enter)
        self.wait(lambda:dark.wash.current==1.)
        self.assertEqual(dark.wash.name,"micro")
        hovered=dark.grab().toImage()
        dark.setDown(True)
        self.assertNotEqual(hovered,dark.grab().toImage())
        dark.setDown(False)
        self.app.sendEvent(dark,QEvent(QEvent.Type.Leave))
        self.wait(lambda:dark.wash.current==0.)
        self.assertNotEqual(hovered,dark.grab().toImage())

        with patch.object(ui_motion,"reduced",return_value=False):
            QTest.keyClick(dark,Qt.Key.Key_Space)
            group,options=read()
            self.assertTrue(sh.theme.dark)
            self.assertTrue(options["dark"].selected)
            self.assertEqual((group.indicator.name,group.indicator.begin,group.indicator.end),("panel",90.,180.))
            group.indicator.setCurrentTime(72)
            current=group.indicator.current
            self.assertAlmostEqual(current,90.+90.*ui_motion.value("panel",.072))
            self.assertFalse(group.grab().isNull())
            options["light"].click()
            group,options=read()
            self.assertAlmostEqual(group.indicator.begin,current)
            self.wait(lambda:group.indicator.current==90.)
        sh.set_appearance("reduced_motion",True)
        group,options=read()
        options["system"].click()
        group,options=read()
        self.assertEqual(self.settings.value("ui/theme"),"system")
        self.assertTrue(options["system"].selected)
        self.assertEqual(group.indicator.current,0.)
        self.assertFalse(group.indicator.state().value)

    def test_shortcut_reference_fits_the_native_scroll_range(self):
        from studio.shortcut_sheet import ShortcutReference, _ShortcutName
        from studio.theme import configure
        s=self.shell
        s.show_settings()
        dialog=s.settings_dialog
        self.addCleanup(configure,s.resources,"zh","light")
        for language in ("zh","en"):
            configure(s.resources,language,"light")
            s.set_appearance("language",language)
            dialog.navigate("overview")
            dialog.navigate("shortcuts")
            self.wait(lambda: not dialog._swap.state().value)
            reference=dialog.page.findChild(ShortcutReference)
            names=reference.findChildren(_ShortcutName)
            self.assertEqual(len(names),60)
            for text in names:
                self.assertGreaterEqual(text.height(),text.heightForWidth(text.width()),text.text())
            bar=dialog.scroll.verticalScrollBar()
            if language=="zh":
                self.assertEqual(bar.maximum(),2045)
                self.assertEqual(reference.query.height(),16)
                captions={caption.text():caption for caption in names}
                for title,width in (("在播放头切开片段",104),("在播放头添加或移除录制标记",168),("撤销",26)):
                    self.assertEqual(captions[title].size().toTuple(),(width,16))
            bar.setValue(bar.maximum())
            last=names[-1]
            self.assertLessEqual(last.mapTo(dialog.scroll.viewport(),QPoint(0,last.height())).y(),
                                 dialog.scroll.viewport().height())

    def test_settings_microphone_choices_survive_late_enumeration_and_unplug(self):
        from PySide6.QtWidgets import QMenu
        from recorder.widgets import Switch
        sh=self.shell
        sh.set_appearance("reduced_motion",True)
        sh.show_settings()
        holder=sh.settings_dialog
        callbacks=[]
        def hold(task,callback,**options):
            self.assertTrue(options["catalogue"])
            callbacks.append(callback)
        starts=FakePreview.starts
        with patch.object(sh.jobs,"run",side_effect=hold):
            holder.navigate("recording")
            holder.navigate("overview")
            holder.navigate("recording")
            previous,fresh=callbacks
            target=Target("window","1","Sample")
            devices=[Device("A","Sample & One"),Device("B","USB Mic")]
            fresh(devices,None)
            previous([Device("obsolete","Detached")],None)
            button=holder.microphones
            self.assertEqual(list(button.options),["","A","B"])
            self.assertEqual(sh.prefs.get("microphone_name"),"")
            self.assertFalse(sh.prefs.get("microphone"))

            def inspect(target):
                rows=[]
                def popup():
                    menu=self.app.activePopupWidget()
                    try:
                        if isinstance(menu,QMenu):
                            for item in menu.actions():
                                rows.append((item.data(),item.isEnabled()))
                            if target:
                                action=next(a for a in menu.actions() if a.data()==target)
                                menu.setActiveAction(action)
                                QTest.keyClick(menu,Qt.Key.Key_Return)
                    finally:
                        for menu in holder.findChildren(QMenu):
                            menu.close()
                QTimer.singleShot(35,holder,popup)
                holder.microphones.click()
                return rows
            for id_,label in (("A","Sample & One"),("B","USB Mic")):
                self.assertEqual(inspect(id_),[("A",True),("B",True)])
                self.assertEqual(sh.prefs.get("microphone_name"),label)
                self.assertEqual(sh.prefs.get("microphone_id"),id_)
                self.assertTrue(holder.page.findChild(Switch,"settings.microphone").isChecked())
                self.assertEqual(sh.prefs.capture_options(target)["microphone"],id_)
            holder.navigate("overview")
            holder.navigate("recording")
            self.assertEqual(holder.microphones.text(),"USB Mic")
            callbacks[-1]([],None)
            self.assertEqual(inspect(None),[(None,False)])
            self.assertEqual(holder.microphones.text(),"USB Mic")
            self.assertEqual(sh.prefs.capture_options(target)["microphone"],"B")
            holder.page.findChild(Switch,"settings.microphone").click()
            self.assertIsNone(sh.prefs.capture_options(target)["microphone"])
            self.assertEqual(sh.prefs.get("microphone_name"),"USB Mic")
            sh.set_pref("microphone_id","")
            self.assertEqual(sh.prefs.get("microphone_name"),"")
        self.assertEqual(FakePreview.starts,starts)

    def test_native_settings_metrics_keep_only_approved_labels(self):
        from tools.emit_recorder_metrics import static_sizes, WINDOW
        example = "\n".join((
            "AXWindow | DogSC [0, 0, 930, 634]",
            "  AXStaticText | 外观 [8, 5, 88, 16]",
            WINDOW+"[0, 0, 930, 634]",
            "  AXStaticText | 外观 [4, 29, 26, 16]",
            "  AXTextField | 编辑器 [5, 30, 99, 16]",
            "  AXStaticText | Unlisted input [6, 31, 82, 16]",
            "  AXHeading | 编辑器 [6, 33, 43, 17]",
            "  AXStaticText | 编辑器 [6, 34, 901, 16]",
            "AXWindow | Another [0, 0, 930, 634]",
            "  AXStaticText | 编辑器 [6, 35, 39, 16]",
        ))
        self.assertEqual(list(static_sizes(example,{"外观","编辑器"})),[(("外观",16),26)])

    def test_native_continuous_corner_geometry(self):
        import ui_motion
        cases=((358,56,14),(162,40,14),(288,48,18),(23,23,8),(26,24,9),(35,35,13))
        for w,h,r in cases:
            rect=QRectF(2,3,w,h)
            shape=rounded_path(rect,r)
            self.assertEqual(shape,ui_motion.continuous(rect,r))
            self.assertEqual(shape.boundingRect(),rect)
            # Qt coalesces zero-length straight joins on compact native contours.
            self.assertEqual(sum(shape.elementAt(i).isCurveTo()
                                 for i in range(shape.elementCount())),12)
            for i in range(shape.elementCount()):
                p=shape.elementAt(i)
                self.assertTrue(rect.contains(QPointF(p.x,p.y)))

    def test_shortcut_reset_and_explicit_marker(self):
        s = self.shell
        s.show_settings()
        dialog = s.settings_dialog
        dialog.navigate("shortcuts")
        keys = s.hotkeys
        conflict = "快捷键已被占用 (1409)"
        with patch.object(keys,"_register",return_value="") as register:
            keys.set_live(False)
            register.assert_not_called()
            keys.set_live(True)
            register.assert_called_once_with("marker","Ctrl+Alt+M")
            keys.set_live(False)
        with patch.object(keys, "_register", side_effect=lambda _, key: conflict if key == "Ctrl+Alt+M" else ""):
            self.assertEqual(keys.change("marker", "Ctrl+Alt+F6"), "")
            keys.set_live(True)
            self.assertEqual(keys.shortcut("marker"), "Ctrl+Alt+F6")
            keys.set_live(False)
            self.assertEqual(keys.restore_defaults(), [])
            self.assertFalse(self.settings.contains("recorder/key/marker"))
            keys.set_live(True)
            self.assertEqual(keys.shortcut("marker"), "Ctrl+Shift+F8")
            keys.set_live(False)
            self.assertEqual(keys.change("marker", ""), "")
            keys.set_live(True)
            self.assertEqual(keys.shortcut("marker"), "")
            keys.set_live(False)
        self.assertEqual(keys.change("stop", "Ctrl+Alt+F11"), "")
        self.assertEqual(keys.change("marker", "Ctrl+Alt+F6"), "")
        with patch.object(keys, "_register", side_effect=lambda _, key: conflict if key else ""):
            self.assertEqual(keys.restore_defaults(), [conflict])
            self.assertEqual(keys.shortcut("stop"), "Ctrl+Alt+F11")
            self.assertEqual(keys.shortcut("marker"), "Ctrl+Alt+F6")

    def test_native_hotkey_rebinding_ignores_delayed_messages(self):
        from ctypes import addressof, wintypes
        from recorder.shortcuts import ACTIONS, BASE_ID, MOD_NOREPEAT, WM_HOTKEY
        s, keys = self.shell, self.shell.hotkeys
        self.assertFalse(keys.available)
        user=SimpleNamespace(RegisterHotKey=lambda *_:True,UnregisterHotKey=lambda *_:True)
        text="Ctrl+Alt+F8"
        ident=BASE_ID+ACTIONS.index("pause")
        mods,vk=hotkey_parts(text)
        self.assertTrue(mods & MOD_NOREPEAT)
        message=wintypes.MSG()
        message.message=WM_HOTKEY
        message.wParam=ident
        def dispatch(key):
            message.lParam=(key<<16)|(mods & ~MOD_NOREPEAT)
            return keys.nativeEventFilter(b"windows_dispatcher_MSG",addressof(message))[0]
        self.assertEqual(keys.change("pause",text),"")
        self.assertTrue(keys.change("stop","Alt+Ctrl+F8"))
        # This object receives only locally allocated MSG structures. Never
        # install a native event filter or register a system hotkey.
        with patch.object(keys,"user",user,create=True),patch.object(keys,"available",True), \
                patch.object(s,"hotkey") as command:
            self.assertFalse(keys._register("pause",text))
            self.assertFalse(dispatch(vk+1))
            self.assertTrue(dispatch(vk))
            keys._unregister("pause")
            self.assertFalse(keys._register("pause",text))
            settle(5)
            command.assert_not_called()
            self.assertTrue(dispatch(vk))
            settle(5)
            command.assert_called_once_with("pause")
            keys._unregister("pause")
            self.assertFalse(dispatch(vk))

    def test_declined_recovery_keeps_the_project_in_the_queue(self):
        s=self.shell
        first=self.root/"Previous.dogscproject"
        second=self.root/"Latest.dogscproject"
        for path in (first,second):
            path.mkdir()
            (path/"project.json").write_text("{}",encoding="utf-8")
            s.prefs.track_pending(path)
        with patch.object(s,"_open_file",side_effect=[False,True,True]) as open_project:
            s.recover_last()
            self.assertEqual(s.prefs.pending(),[first,second])
            s.recover_last()
            self.assertEqual(s.prefs.pending(),[second])
            s.recover_last()
            self.assertFalse(s.prefs.pending())
            self.assertEqual([args.args[0] for args in open_project.call_args_list],[second,first,second])

    def _test_undo_notice(self):
        s = self.shell
        s.set_pref("countdown", 0)
        self._start_display()
        s.stop()
        self.phase("review")
        self.wait(lambda: s.review.canvas.image is not None)
        folder, clip = s.current_folder, s.result.screen
        self.assertEqual(folder.parent, self.root.resolve())
        self.assertEqual(clip.parent, folder / "media")
        self.assertTrue(s.owns_current_take())
        s.review.trash.click()
        self.phase("discard")
        self.assertIsNone(s.review)
        return folder, clip

    def test_review_same_name_replacement_during_undo_never_opens_saves_or_recycles(self):
        s = self.shell
        for action in ("timeout", "undo", "exit"):
            with self.subTest(action=action), patch("recorder.shell.QFile") as trash:
                folder, clip = self._test_undo_notice()
                backup = folder.with_name("original-"+action)
                folder.rename(backup)
                clip.parent.mkdir(parents=True)
                clip.write_bytes(b"unrelated fixture")
                with patch("recorder.review.Review") as opened:
                    if action == "undo":
                        s.notice.button.click()
                    elif action == "exit":
                        self.assertFalse(s.shutdown())
                    else:
                        s.notice.remaining = 0
                        s.notice._step()
                    self.wait(lambda: s.dialog is not None)
                    opened.assert_not_called()
                trash.moveToTrash.assert_not_called()
                self.assertTrue((backup/"media"/clip.name).is_file())
                self.assertEqual(clip.read_bytes(), b"unrelated fixture")
                self.assertFalse((folder/"project.json").exists())
                self.assertFalse(self.records)
                self.assertNotIn(folder, s.prefs.pending())
                s.dialog.accept()

    def test_review_rechecks_primary_file_on_worker_before_recycling(self):
        s = self.shell
        with patch("recorder.shell.QFile") as trash:
            folder, clip = self._test_undo_notice()
            original = folder / "preserved.mp4"
            def replaced():
                clip.rename(original)
                clip.write_bytes(b"unrelated fixture")
                return True
            trash.supportsMoveToTrash.side_effect = replaced
            s.notice.remaining = 0
            s.notice._step()
            self.wait(lambda: s.dialog is not None)
            trash.supportsMoveToTrash.assert_called_once()
            trash.moveToTrash.assert_not_called()
            self.assertTrue(original.is_file())
            self.assertEqual(clip.read_bytes(), b"unrelated fixture")
            self.assertFalse(self.records)
            s.dialog.accept()

    def test_review_unavailable_volume_stays_recoverable(self):
        s = self.shell
        with patch("recorder.shell.QFile") as trash:
            folder, clip = self._test_undo_notice()
            with patch("recorder.ownership._identity", side_effect=PermissionError):
                s.notice.remaining = 0.
                s.notice._step()
                self.wait(lambda: s.dialog is not None)
            trash.moveToTrash.assert_not_called()
            self.assertEqual(s.prefs.pending(), [folder])
            self.assertTrue(clip.is_file())
            self.assertFalse(self.records)
            s.dialog.accept()

    def test_review_lost_optional_track_retains_primary_clip_and_disables_trash(self):
        s = self.shell
        s.set_pref("countdown", 0)
        recorder = self._start_display()
        stop = recorder.stop
        def finished():
            result = stop()
            result.pointer = result.screen.parent.parent / "events" / "pointer.jsonl"
            result.pointer.parent.mkdir()
            result.pointer.write_bytes(b"{}\n")
            return result
        recorder.stop = finished
        with patch("recorder.shell.QFile") as trash:
            s.stop()
            self.phase("review")
            self.assertTrue(s.owns_current_take())
            s.review.trash.click()
            self.phase("discard")
            pointer = s.result.pointer
            self.assertEqual(pointer.resolve().parents[2], self.root.resolve())
            original = pointer.with_suffix(".original")
            pointer.rename(original)
            pointer.write_bytes(b"unrelated fixture")
            s.notice.remaining = 0.
            s.notice._step()
            self.phase("review")
            self.wait(lambda: s.review.canvas.image is not None)
            self.assertFalse(s.review.trash.isEnabled())
            self.assertIsNotNone(s.result.pointer)
            self.assertTrue(s.complete("edit"))
            self.assertIsNone(self.records[-1][0].pointer)
            self.assertTrue(self.records[-1][0].screen.is_file())
            self.assertEqual(original.read_bytes(),b"{}\n")
            self.assertEqual(pointer.read_bytes(),b"unrelated fixture")
            trash.moveToTrash.assert_not_called()

    def test_rejected_trash_and_handoff_restore_the_review_position(self):
        s=self.shell
        s.show_bar()
        s.current_folder=reserve_folder(self.root,"Retained")
        clip=s.current_folder/"media/screen-0001.mp4"
        synthetic_clip(clip)
        s.prefs.track_pending(s.current_folder)
        s.result=CaptureResult(clip,2.,960,540,30)
        s._take_ownership=TakeOwnership.reserve(s.current_folder).seal(clip)
        s._show_review()
        s.review.seek_to(1290)
        with patch("recorder.shell.QFile") as queue:
            queue.supportsMoveToTrash.return_value=False
            s.review.trash.click()
            self.phase("discard")
            s.notice.remaining=0.
            s.notice._step()
            self.wait(lambda:s.dialog is not None)
            self.phase("review")
            queue.moveToTrash.assert_not_called()
            s.dialog.accept()
        self.assertAlmostEqual(s.review.position,1.29)
        with patch.object(s,"_completed",return_value=False):
            (s.current_folder/"project.json").write_text("{}",encoding="utf8")
            self.assertFalse(s.complete("edit"))
            self.assertFalse(s.review.trash.isEnabled())
            self.assertAlmostEqual(s.review.position,1.29)
            self.assertEqual(s.prefs.pending(),[s.current_folder])
            s.dialog.accept()
        self.assertTrue(s.complete("save"))
        self.assertAlmostEqual(self.records[-1][2],1.29)
        self.assertTrue(clip.is_file())
        self.assertFalse(s.prefs.pending())

    def test_storage_worker_failure_precedes_the_start_barrier(self):
        from capture import recording
        rec=recording.Recorder(CaptureConfig(self.root/"Synthetic.dogscproject",cursor=False))
        rec._video=object()
        with patch.object(rec,"_reserve"),patch.object(rec,"_journal"), \
                patch.object(recording.threading.Thread,"start",side_effect=RuntimeError("worker unavailable")):
            with self.assertRaisesRegex(recording.CaptureError,"worker unavailable"):
                rec.start()
        self.assertFalse(rec._started)
        self.assertEqual(rec.elapsed,0.)

    def test_recovery_queue_survives_a_second_take_and_wrong_folder(self):
        s = self.shell
        old = self.root / "中断的项目,1.dogscproject"
        lost = self.root / "暂时不可用.dogscproject"
        path = old / "media" / "screen-0001.mp4"
        synthetic_clip(path)
        s.prefs.set("last_pending",str(old))
        s.prefs.track_pending(lost)
        persisted = Preferences(QSettings(str(self.root/"isolated.ini"),QSettings.Format.IniFormat),self.root)
        self.assertEqual(persisted.pending(),[lost,old])
        take = self._start_display()
        self.assertEqual(s.prefs.pending(),[take.config.folder,lost,old])
        s.stop()
        self.phase("review")
        self.assertTrue(s.complete("save"))
        self.assertEqual(s.prefs.pending(),[lost,old])
        calls = []
        def recover(folder):
            calls.append(folder)
            if folder == lost:
                raise OSError("offline")
            return CaptureResult(path,2.,960,540,30)
        self.backend.recover_recording = recover
        s.recover_last()
        self.wait(lambda:s.dialog is not None)
        self.assertEqual(calls,[lost])
        self.assertEqual(s.prefs.pending(),[old,lost])
        s.dialog.accept()
        s.recover_last()
        self.phase("review")
        self.assertEqual(calls,[lost,old])
        self.assertFalse(s.owns_current_take())
        self.assertTrue(s.complete("save"))
        self.assertEqual(s.prefs.pending(),[lost])
        self.assertTrue(path.is_file())

    def test_setup_folder_recovery_does_not_replace_an_existing_file(self):
        s = self.shell
        s.show_bar()
        occupied = self.root/"reserved"
        occupied.write_bytes(b"still here")
        s.prefs.set("folder",str(occupied))
        target = Target("window","window-a","Sample A")
        for option in ("cancel","default","choose"):
            s.capture_chosen(target)
            self.wait(lambda:s.dialog is not None)
            self.assertEqual(s.phase,"setup")
            self.assertEqual(set(s.dialog.buttons),{"cancel","default","choose"})
            replacement = self.root/"new"
            with patch("recorder.shell.QFileDialog.getExistingDirectory",return_value=str(replacement)) as choose:
                s.dialog.buttons[option].click()
                settle()
                self.assertEqual(choose.call_count,int(option=="choose"))
            self.assertIsNone(s.dialog)
            self.assertEqual(occupied.read_bytes(),b"still here")
            if option=="cancel":
                self.assertEqual(s.prefs.folder,occupied)
            elif option=="default":
                self.assertEqual(s.prefs.folder,self.root)
                self.assertFalse(self.settings.contains("recorder/folder"))
                s.prefs.set("folder",str(occupied))
            else:
                self.assertEqual(s.prefs.folder,replacement)
        self.assertEqual(self.records,[])

    def test_setup_recovery_only_on_explicit_permission_denial(self):
        s = self.shell
        s.show_bar()
        with patch.object(s,"privacy_settings") as settings:
            for role,reason,page in (
                ("microphone","麦克风录制异常。无法打开麦克风","microphone"),
                ("camera","摄像头录制异常。无法打开摄像头或外部设备","webcam"),
            ):
                s.prefs.set(role,True)
                s.prefs.set(role+"_id","my-input")
                for choice in ("settings","cancel"):
                    s._set_phase("starting")
                    s._failed(reason+"，访问被拒绝。 (0x80070005)")
                    self.assertEqual(set(s.dialog.buttons),{"settings","cancel"})
                    settings.assert_not_called()
                    s.dialog.buttons[choice].click()
                    self.assertEqual(s.prefs.get(role),choice=="settings")
                    self.assertEqual(s.prefs.get(role+"_id"),"my-input")
                    if choice=="settings":
                        settings.assert_called_once_with(page)
                        settings.reset_mock()
                    else:
                        settings.assert_not_called()
            for text in ("主画面录制异常。所选窗口已禁止录制。 (0x80070005)",
                         "设备声音录制异常。无法打开麦克风，访问被拒绝。 (0x80070005)",
                         "摄像头录制异常。无法打开摄像头或外部设备，等待设备响应超时。 (0x800705B4)"):
                s._set_phase("starting")
                s._failed(text)
                self.assertEqual(set(s.dialog.buttons),{"dismiss"})
                s.dialog.buttons["dismiss"].click()
            settings.assert_not_called()

    def test_start_failure_does_not_hide_recovery_or_prevent_exit(self):
        class Unavailable(FakeRecorder):
            def start(self):
                sleep(.05)
                raise OSError("fixture unavailable")
        s = self.shell
        old = self.root/"pending.dogscproject"
        s.prefs.set("last_pending",str(old))
        self.backend.Recorder = Unavailable
        s.show_bar()
        s.capture_chosen(Target("display","display","Test"))
        self.wait(lambda:s.dialog is not None)
        self.assertEqual(s.prefs.pending(),[old])
        s.dialog.accept()
        s.capture_chosen(Target("display","display","Test"))
        self.phase("starting")
        self.assertFalse(s.shutdown())
        self.wait(lambda:len(self.quits)==1)
        self.assertEqual(s.prefs.pending(),[old])
        self.assertIsNone(s.dialog)

    def test_failed_save_then_retry(self):
        s = self.shell
        s.show_bar()
        s.set_pref("open_editor", True)
        s._completed = lambda *_: False
        s.capture_chosen(Target("display", "display", "Test"))
        self.phase("recording")
        s.stop()
        self.wait(lambda: s.review is not None and s.dialog is not None)
        self.assertTrue(s.result.screen.is_file())
        s.dialog.accept()
        s._completed = lambda *args: self.records.append(args) or True
        self.assertTrue(s.complete("save"))
        self.assertEqual(s.phase, "setup")
        self.assertFalse(self.records[0][3])

    def test_replay_prefers_editor_and_preserves_pending_recorder_guide(self):
        from app import Host
        s = self.shell
        hits = []
        editor = SimpleNamespace(tour=SimpleNamespace(restart=lambda:hits.append("replayed")))
        host = SimpleNamespace(editor=editor,shell=s,quitting=False,raise_editor=lambda:hits.append("raised"))
        s.editor_tour = lambda:Host.replay_editor_tour(host)
        s.show_bar(editor_open=True)
        s.settings.setValue("onboarding.tour.editor.completed",True)
        s.tour()
        self.assertEqual(hits,["raised","replayed"])
        self.assertFalse(s.settings.value("onboarding.tour.editor.completed",type=bool))
        self.assertTrue(s.prefs.get("show_guide"))
        self.assertFalse(s.bar.isVisible())
        s.show_bar(editor_open=False)
        self.assertIsNotNone(s.bar.guide)
        s.bar.guide.content.skip.click()
        self.assertTrue(s.settings.value("onboarding.tour.recorder.completed",type=bool))

    def test_guide_original_paths_timing_and_interrupted_steps(self):
        import ui_motion
        from recorder.framing import focus
        from recorder.tour import recorder_outline

        s = self.shell
        for width in (90,115):
            bounds=QRect(0,0,width+268,56)
            for index,anchor in enumerate((QRect(8,8,width,40),QRect(width+14,6,132,44),QRect(width+146,6,44,44))):
                frame=focus(bounds,anchor)
                ring,stroke,alpha=recorder_outline(width,index,frame)
                self.assertEqual((ring.elementCount(),stroke,alpha),(42,1.6,.84))
                self.assertEqual(ring.boundingRect(),frame)
        s.tour()
        guide=s.bar.guide
        self.assertTrue(guide.delay.isActive())
        self.assertEqual(guide.delay.interval(),350)
        self.assertFalse(guide.isVisible())
        self.wait(guide.isVisible)
        guide.entrance.setCurrentTime(125)
        self.assertAlmostEqual(guide.ring_alpha,ui_motion.value("tourStart",.125))
        guide.entrance.setCurrentTime(guide.entrance.duration())
        old=guide.ring
        guide.next.click()
        guide.glide.setCurrentTime(65)
        guide.change.setCurrentTime(65)
        self.assertEqual(guide.origin,old)
        self.assertAlmostEqual(guide.change.current,ui_motion.value("tourStep",.065))
        f=ui_motion.value("tourGlide",.065)
        self.assertAlmostEqual(guide.ring.elementAt(0).x,
                               old.elementAt(0).x*(1.-f)+guide.destination.elementAt(0).x*f)
        presented=guide.ring
        guide.next.click()
        self.assertEqual(guide.origin,presented)
        guide.glide.setCurrentTime(guide.glide.duration())
        self.assertEqual(guide.ring.boundingRect(),focus(s.bar.body.rect(),guide.target()))
        QTest.keyClick(s.bar,Qt.Key.Key_Escape)
        self.assertIsNone(s.bar.guide)
        s.tour()
        self.assertTrue(s.bar.guide.delay.isActive())
        s.hide_bar()
        self.assertIsNone(s.bar.guide)

    def test_recording_copy_matches_upstream(self):
        s = self.shell
        upstream = ROOT.parent / "dogsc" / "Sources" / "DogSCApp"
        reference = (upstream / "Onboarding" / "FirstUseTour.swift").read_text(encoding="utf-8")
        s.tour()
        settle()
        for page in range(3):
            guide = s.bar.guide
            self.assertIn(guide.title.text().split("   ", 1)[-1], reference)
            self.assertIn(guide.main.text(), reference)
            guide.step(1)
        self.assertIsNone(s.bar.guide)
        s.show_settings()
        for section in ("overview", "shortcuts", "permissions", "about"):
            s.settings_dialog.navigate(section)
            settle(20)
            lines = [item.text() for item in s.settings_dialog.page.findChildren(QLabel) if item.text()]
            if section in ("overview", "about"):
                self.assertIn("版本 " + (self.app.applicationVersion() or "0.4.3"), lines)
            if section in ("about", "permissions", "shortcuts"):
                self.assertFalse([line for line in lines if "。" in line])

    def test_english_guide_ink_stays_inside_existing_label(self):
        s = self.shell
        s.set_appearance("language", "en")
        s.tour()
        settle(75)
        guide = s.bar.guide
        text = guide.main
        self.assertEqual((text.width(), text.font().pixelSize()), (270,12))
        self.assertEqual(guide.body.width(),302)
        self.assertEqual(text.height(),69)
        self.assertEqual(guide.content.height(),169)
        counter = guide.content.counter
        self.assertEqual(counter.font().featureValue(QFont.Tag("tnum")),1)
        self.assertEqual(counter.geometry().getRect(),(16,128,82,28))
        self.assertEqual(guide.content.next.geometry().getRect(), (233,128,53,28))
        original = ROOT.parent / "dogsc" / "Resources" / "en.lproj" / "Localizable.strings"
        self.assertIn(text.text(), original.read_text(encoding="utf-8"))
        lines = guide.main.lines
        if lines is None:
            self.assertLessEqual(text.heightForWidth(text.width()), text.height())
        else:
            self.assertEqual(sum(lines.lineAt(i).textLength() for i in range(lines.lineCount())),
                             len(text.text()))
            pad = 16
            def draw(actual):
                image = QImage(text.width()+pad*2, text.height()+pad*2, QImage.Format.Format_RGBA8888)
                image.fill(Qt.GlobalColor.transparent)
                painter = QPainter(image)
                if actual:
                    text.render(painter, QPoint(pad, pad), QRegion(), QWidget.RenderFlag.DrawChildren)
                else:
                    painter.setPen(QColor(guide.c.body))
                    lines.draw(painter, QPointF(pad, pad))
                painter.end()
                return np.frombuffer(image.constBits(), np.uint8).reshape(image.height(), image.width(), 4).copy()
            reference = draw(False)
            yy, xx = np.where(reference[:, :, 3] != 0)
            self.assertGreater(len(yy), 0)
            self.assertTrue(np.all((xx >= pad) & (xx < text.width()+pad)))
            self.assertTrue(np.all((yy >= pad) & (yy < text.height()+pad)))
            np.testing.assert_array_equal(draw(True), reference)
        for step in (1, 2):
            guide.step(1)
            settle(25)
            self.assertEqual(guide.content.counter.text(),f"{step+1} / 3")
            expected = (233,110,53,28) if step==1 else (230,110,56,28)
            self.assertEqual(guide.content.next.geometry().getRect(), expected)
            self.assertLess(guide.main.geometry().bottom(),guide.next.y())

    def test_guide_native_text_metrics_and_fractional_scales(self):
        from math import ceil
        from recorder.label_metrics import TOUR_COPY

        def render(label, scale, widget):
            pad = 16
            frame = QImage(ceil(scale*(label.width()+2*pad)), ceil(scale*(label.height()+2*pad)),
                           QImage.Format.Format_RGBA8888)
            frame.setDevicePixelRatio(scale)
            frame.fill(Qt.GlobalColor.transparent)
            with QPainter(frame) as painter:
                if widget:
                    label.render(painter, QPoint(pad, pad), QRegion(), QWidget.RenderFlag.DrawChildren)
                else:
                    painter.setPen(label.color)
                    label.lines.draw(painter, QPointF(pad, pad))
            return np.frombuffer(frame.constBits(), np.uint8).reshape(frame.height(),frame.width(),4).copy()

        seen = set()
        for language in ("en","zh"):
            self.shell.set_appearance("language", language)
            self.shell.tour()
            settle(80)
            guide = self.shell.bar.guide
            for step in range(3):
                for label in (guide.title, guide.main):
                    seen.add(label.text())
                    geometry = TOUR_COPY[label.text()]
                    layout = label.lines
                    self.assertEqual(layout.lineCount(), len(geometry))
                    self.assertEqual(sum(n for n,_,_ in geometry), len(label.text()))
                    self.assertEqual(len(layout.formats()), sum(len(r) for _,_,r in geometry))
                    for index, (count, base, _) in enumerate(geometry):
                        line = layout.lineAt(index)
                        self.assertEqual(line.textLength(), count)
                        self.assertAlmostEqual(line.y()+line.ascent(), base, delta=.02)
                    for scale in (1.,1.25,1.5,1.75,2.,3.):
                        with self.subTest(language=language, step=step, title=label is guide.title, scale=scale):
                            full = render(label,scale,False)
                            yy, xx = np.where(full[:,:,3] != 0)
                            self.assertGreater(len(yy),0)
                            self.assertGreaterEqual(min(yy.min(),xx.min()), 16*scale)
                            self.assertLess(xx.max(),ceil((label.width()+16)*scale))
                            self.assertLess(yy.max(),ceil((label.height()+16)*scale))
                            np.testing.assert_array_equal(render(label,scale,True),full)
                guide.step(1)
            self.assertIsNone(self.shell.bar.guide)
        self.assertEqual(seen,set(TOUR_COPY))

    def test_shortcuts_preferences_and_input_lifetime(self):
        s = self.shell
        s.show_settings()
        for page in ("recording", "general", "shortcuts", "permissions", "about", "overview"):
            s.settings_dialog.navigate(page)
            settle(16)
        self.assertIn("组合", s.hotkeys.change("stop", "Ctrl+Alt+M"))
        self.assertEqual(s.hotkeys.change("stop", "Ctrl+Alt+F11"), "")
        s.set_appearance("language", "en")
        s.set_appearance("theme", "dark")
        s.settings_dialog.close()
        s.show_bar()
        settle()
        self.assertTrue(s.theme.dark)
        self.assertIn("Screen", s.bar.wheel.titles)
        s.input_menu(3)
        settle()
        s.popup.navigate("file")
        s.popup.title.setText("demo")
        s.close_menu()
        self.assertEqual(s.prefs.title, "demo")
        before = FakePreview.starts
        s.input_menu(0)
        self.wait(lambda: s.popup and bool(s.popup.devices))
        self.assertEqual(FakePreview.starts, before)
        s.popup.select_device(0)
        self.wait(lambda: FakePreview.starts > before)
        s.close_menu()
        self.wait(lambda: FakePreview.stops == FakePreview.starts)
        s.toggle_memo()
        s.memo.editor.setPlainText("test script\n"*100)
        s.memo.editor.verticalScrollBar().setValue(0)
        s.memo.toggle()
        self.wait(lambda: s.memo.editor.verticalScrollBar().value() > 0)
        s.close_memo()
        self.assertIn("test script", s.prefs.get("memo"))
        s.camera_studio()
        self.wait(lambda: s.studio.ready)
        self.assertEqual(s.prefs.get("camera_id"), "c")
        s.leave_studio()
        self.wait(lambda: FakePreview.stops == FakePreview.starts)

    def test_shutdown_during_start_saves_before_quit(self):
        s = self.shell
        s.show_bar()
        s.capture_chosen(Target("display", "display", "Test"))
        self.assertEqual(s.phase, "starting")
        self.assertFalse(s.shutdown())
        self.wait(lambda: len(self.quits) == 1)
        self.assertEqual(len(self.records), 1)
        self.assertFalse(self.records[0][3])
        self.assertTrue(self.records[0][0].screen.is_file())
        self.assertTrue(s.shutdown())


if __name__ == "__main__":
    unittest.main(verbosity=2)
