"""Editor non-client controls. Run --native-own-window for the private HWND probe."""
from __future__ import annotations

import ctypes as ct
from ctypes import wintypes as wt
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest

import numpy as np


NATIVE = __name__ == "__main__" and "--native-own-window" in sys.argv
os.environ.setdefault("DOGSC_TEST_OFFLINE", "1")
if NATIVE:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    os.environ["QT_QPA_PLATFORM"] = "windows"
else:
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QPoint, QRect, QSettings, QSize, Qt
from PySide6.QtGui import QImage
from PySide6.QtWidgets import QApplication, QMainWindow
from studio import theme
from studio.chrome import TitleBar, ToolbarAction
from studio.editor import Editor
from studio.editor_focus import ScreeningTitle
from studio.windows_frame import apply_native_frame, hit_test, normal_bounds, window_flags


RESOURCES = Path(__file__).resolve().parents[2] / "dogsc" / "Resources"


class FrameHost(Editor):
    """The real editor's frame event path without a project, plugins or device inputs."""

    def __init__(self, folder):
        QMainWindow.__init__(self)
        self.layout_ready = self.is_closed = False
        self._focus_view = self.origin = self.source = None
        self.settings = QSettings(str(Path(folder) / "frame.ini"), QSettings.IniFormat)
        self.doc = SimpleNamespace(data={"title": "合成测试项目", "clips": []},
                                   selection=set(), position=0.)
        self.setWindowFlags(window_flags())
        self.setAttribute(Qt.WA_ContentsMarginsRespectsSafeArea, False)
        self.setAttribute(Qt.WA_ShowWithoutActivating)
        apply_native_frame(self)
        self.setMinimumSize(840, 600)
        self.setWindowTitle("DogSC — Frame test")
        self.setStyleSheet(theme.style_sheet())
        self.root = theme.panel()
        self.setCentralWidget(self.root)
        self.top = theme.col(self.root)
        self.header = TitleBar(self)
        self.top.addWidget(self.header)
        self.top.addStretch(1)
        self.monitor_mode = SimpleNamespace(title=ScreeningTitle(self))
        self.top.insertWidget(0, self.monitor_mode.title)
        self.resize(1040, 640)

    def closeEvent(self, event):
        self.is_closed = True
        event.accept()


def points(w):
    W, H = w.width(), w.height()
    return [(2, 2, 13), (W//2, 2, 12), (W-3, 2, 14),
            (2, H//2, 10), (W-3, H//2, 11),
            (2, H-3, 16), (W//2, H-3, 15), (W-3, H-3, 17)]


def center(widget, parent):
    return widget.mapTo(parent, widget.rect().center())


class FrameTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.before = (getattr(theme.ink, "language", "zh"),
                      "dark" if getattr(theme.ink, "dark", False) else "light")

    @classmethod
    def tearDownClass(cls):
        theme.configure(RESOURCES, *cls.before)

    def host(self, mode="light"):
        theme.configure(RESOURCES, "zh", mode)
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        w = FrameHost(folder.name)
        self.addCleanup(w.deleteLater)
        self.addCleanup(w.close)
        w.show()
        self.app.processEvents()
        return w

    def test_hit_zones_and_editable_title(self):
        w = self.host()
        h = w.header
        for x, y, hit in points(w):
            self.assertEqual(hit_test(w, QPoint(x, y), False), hit)
            self.assertNotIn(hit_test(w, QPoint(x, y), True), range(10, 18))
        self.assertEqual(hit_test(w, QPoint(420, 26), False), 2)
        for widget in (h.name, h.pencil, h.disclosure, h.theme, h.preset, h.options,
                       h.export, h.caption.minimize, h.caption.close_button):
            self.assertEqual(hit_test(w, center(widget, w), False), 1, widget.objectName())
        self.assertEqual(hit_test(w, center(h.caption.maximize, w), False), 9)
        h.begin()
        self.app.processEvents()
        self.assertEqual(hit_test(w, center(h.edit, w), False), 1)
        h.commit(True)
        h.hide()
        title = w.monitor_mode.title
        title.show()
        self.app.processEvents()
        self.assertEqual(title.caption.height(),title.height())
        self.assertEqual(hit_test(w, QPoint(450, 26), False), 2)
        self.assertEqual(hit_test(w, center(title.caption.maximize, w), False), 9)

    def test_default_and_previous_work_area_geometry(self):
        minimum = QSize(840, 600)
        for area in (QRect(-1707,-40,1707,923), QRect(0,0,1920,1040),
                     QRect(1920,-1050,850,610), QRect(-1024,0,1024,600)):
            normal = normal_bounds(area, area, minimum, initial=True)
            self.assertTrue(area.contains(normal))
            self.assertEqual(normal.center(), area.center())
            self.assertGreaterEqual(normal.width(), minimum.width())
            self.assertGreaterEqual(normal.height(), minimum.height())
            self.assertEqual(normal_bounds(area, area, minimum, initial=False), normal)
            manual = area.adjusted(1,0,-1,0)
            self.assertEqual(normal_bounds(manual, area, minimum, initial=False), manual)

    def test_caption_layout_and_controls(self):
        for mode in ("light", "dark"):
            w = self.host(mode)
            h = w.header
            w.doc.data["title"] = "测试长标题" * 35
            h.reveal.show()
            for width in (1440, 1120, 1119, 840):
                w.resize(width, 640)
                self.app.processEvents()
                self.assertEqual(h.logo.x(), 14)
                self.assertEqual(h.caption.x() + h.caption.width(), width)
                self.assertLess(h.export.geometry().right(), h.caption.x())
                self.assertLess(h.folder.geometry().right(), h.reveal.x())
                self.assertLess(h.reveal.geometry().right(), h.preset.x())
                self.assertEqual(center(h.caption.close_button, w), QPoint(width-24, 25))
            h.caption.maximize.click()
            self.app.processEvents()
            self.assertTrue(w.isMaximized())
            self.assertEqual(h.caption.maximize.accessibleName(), "还原")
            h.caption.maximize.click()
            self.app.processEvents()
            self.assertFalse(w.isMaximized())
            h.caption.minimize.click()
            self.assertTrue(w.isMinimized())
            w.showNormal()
            h.caption.close_button.click()
            self.assertTrue(w.is_closed)

    def test_native_maximize_press_cancel_and_release(self):
        w = self.host()
        b = w.header.caption.maximize
        b.press_caption()
        self.assertTrue(b.isDown())
        b.release_caption(False)
        self.assertFalse(b.isDown())
        self.assertFalse(w.isMaximized())
        b.press_caption()
        b.release_caption(True)
        self.assertTrue(w.isMaximized())
        self.assertFalse(b.isDown())
        b.release_caption(True)
        self.assertTrue(w.isMaximized())

    def test_pause_ink_center_at_fractional_scaling(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        settings = QSettings(str(Path(folder.name)/"progress.ini"), QSettings.IniFormat)
        background = SimpleNamespace(state="battery", ready=False, progress=.4)
        source = SimpleNamespace(settings=settings, background_export=background)
        for mode in ("light", "dark"):
            theme.configure(RESOURCES, "zh", mode)
            b = ToolbarAction("options", "导出偏好", lambda: None, source)
            b.clock.stop()
            b.check_progress()
            self.assertEqual(b._signature[0], "battery")
            self.assertIn("接通电源后继续",b.toolTip())
            self.assertIn("\n原始 · 60 FPS · H.264 · 高质量",b.toolTip())
            settings.setValue("export/side",2560)
            b.check_progress()
            self.assertIn("\n1440p · 60 FPS",b.toolTip())
            settings.remove("export/side")
            b.setAttribute(Qt.WA_TranslucentBackground)
            for compact in (False, True):
                b.update_width(compact)
                for dpr in (1., 1.25, 1.5, 2., 3.):
                    with self.subTest(mode=mode, compact=compact, dpr=dpr):
                        img = QImage(round(b.width()*dpr), round(b.height()*dpr),
                                     QImage.Format_ARGB32_Premultiplied)
                        img.setDevicePixelRatio(dpr)
                        img.fill(Qt.transparent)
                        b.render(img)
                        alpha = np.frombuffer(img.bits(), dtype=np.uint8).reshape(
                            img.height(), img.width(), 4)[:, :, 3]
                        y, x = np.indices(alpha.shape, dtype=float)+.5
                        x -= (16 if compact else 15) * dpr
                        y -= 16 * dpr
                        ink = np.where(x*x+y*y <= (6*dpr)**2, alpha, 0)
                        self.assertGreater(ink.sum(), 1000*dpr*dpr)
                        for axis in (x, y):
                            self.assertLess(abs(np.average(axis, weights=ink)), .12)


def verify_native():
    """Send messages only to a known process-local test window, with no pointer input."""
    if "--scale-150" in sys.argv:
        os.environ["QT_SCALE_FACTOR"] = "1.5"
    app = QApplication([])
    assert app.platformName() == "windows"
    api = ct.WinDLL("user32")
    api.GetWindowThreadProcessId.argtypes = (wt.HWND, ct.POINTER(wt.DWORD))
    api.GetWindowLongW.argtypes = (wt.HWND, ct.c_int)
    api.GetWindowLongW.restype = wt.LONG
    api.ClientToScreen.argtypes = (wt.HWND, ct.POINTER(wt.POINT))
    api.GetClientRect.argtypes = (wt.HWND, ct.POINTER(wt.RECT))
    api.GetWindowRect.argtypes = (wt.HWND, ct.POINTER(wt.RECT))
    api.SendMessageW.argtypes = (wt.HWND, wt.UINT, ct.c_size_t, ct.c_ssize_t)
    api.SendMessageW.restype = ct.c_ssize_t
    dwm = ct.WinDLL("dwmapi")
    dwm.DwmGetWindowAttribute.argtypes = (wt.HWND, wt.DWORD, ct.c_void_p, wt.DWORD)
    with tempfile.TemporaryDirectory() as temp:
        theme.configure(RESOURCES, "zh", "light")
        w = FrameHost(temp)
        w.move(-9500, -9100)
        w.show()
        app.processEvents()
        try:
            hwnd = int(w.winId())
            pid = wt.DWORD()
            if not api.GetWindowThreadProcessId(hwnd, ct.byref(pid)) or pid.value != os.getpid():
                raise RuntimeError("not the isolated test window")
            def packed(x, y):
                dpr = w.devicePixelRatioF()
                pt = wt.POINT(round(x*dpr), round(y*dpr))
                assert api.ClientToScreen(hwnd, ct.byref(pt))
                return ((pt.y & 65535) << 16) | (pt.x & 65535)
            def send(msg, key, point=0):
                r = api.SendMessageW(hwnd, msg, key, point)
                app.processEvents()
                return r
            def report(name):
                client, frame = wt.RECT(), wt.RECT()
                api.GetClientRect(hwnd, ct.byref(client))
                api.GetWindowRect(hwnd, ct.byref(frame))
                print(name, w.geometry(), w.frameGeometry(), w.windowHandle().frameMargins(),
                      "Win32", client.right, client.bottom, frame.right-frame.left,
                      frame.bottom-frame.top, hex(api.GetWindowLongW(hwnd, -16) & 0xffffffff), flush=True)
                assert abs(w.width()*w.devicePixelRatioF()-client.right) <= 1
                assert abs(w.height()*w.devicePixelRatioF()-client.bottom) <= 1
            style = api.GetWindowLongW(hwnd, -16) & 0xffffffff
            radius = wt.DWORD(0)
            status = dwm.DwmGetWindowAttribute(hwnd, 33, ct.byref(radius), ct.sizeof(radius))
            h = w.header
            print("style", hex(style), "corner", status, radius.value, "dpr", w.devicePixelRatioF(),
                  "toolbar", h.geometry(), "insets", w.windowHandle().safeAreaMargins(), flush=True)
            assert style & 0xcf0000 == 0xcf0000 and not style & 0x80000000
            assert status != 0 or radius.value == 2
            assert h.mapTo(w, QPoint(0, 0)) == QPoint(0, 0)
            probes = points(w) + [(420, 26, 2)]
            for widget, hit in ((h.name, 1), (h.export, 1), (h.caption.minimize, 1),
                                (h.caption.maximize, 9), (h.caption.close_button, 1)):
                c = center(widget, w)
                probes.append((c.x(), c.y(), hit))
                if widget.parentWidget() is h.caption:
                    probes.append((c.x(), 0, hit))
                    probes.append((c.x(), h.height()-1, hit))
            hits = [send(0x84, 0, packed(x, y)) for x, y, _ in probes]
            print("WM_NCHITTEST", hits, flush=True)
            assert hits == [n for _, _, n in probes]
            report("initial")
            assert (w.width(), w.height()) == (1040, 640)
            w.resize(1120, 690)
            app.processEvents()
            report("resize")
            assert (w.width(), w.height()) == (1120, 690)
            send(0xa3, 2, packed(420, 26))
            report("zoom")
            assert w.isMaximized()
            assert h.caption.maximize.accessibleName() == "还原"
            send(0x112, 0xf120)
            report("restored")
            assert not w.isMaximized()
            assert (w.width(), w.height()) == (1120, 690)
            send(0x112, 0xf020)
            assert w.isMinimized()
            send(0x112, 0xf120)
            assert not w.isMinimized()
            w.showFullScreen()
            app.processEvents()
            assert w.isFullScreen()
            report("fullscreen")
            w.showNormal()
            app.processEvents()
            report("exit-fullscreen")
            assert (w.width(),w.height()) == (1120,690)
            assert send(0x84, 0, packed(420, 26)) == 2
            assert send(0x84, 0, packed(w.width()-3, w.height()-3)) == 17
            send(0x112, 0xf060)
            assert w.is_closed
            print("Double-click, restore, minimize, restore, close OK", flush=True)
        finally:
            w.close()


if __name__ == "__main__":
    if NATIVE:
        verify_native()
    else:
        unittest.main()
