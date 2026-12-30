"""Original v0.4.3 OutputViews / CameraOutputViews samples, independent of capture files."""
import os
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import numpy as np
from PySide6.QtGui import QColor, QImage
from PySide6.QtWidgets import QApplication

from engine import native_background, native_chrome
from engine.errors import EngineError


class FrameRendering(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def background(self, name, opacity=1., scale=1., time=0.):
        img = QImage(640, 360, QImage.Format.Format_ARGB32_Premultiplied)
        img.fill(QColor(255, 0, 255))
        native_background.paint(img, name, scale, opacity, time)
        return img

    def test_fractional_grid_repetition_and_opacity(self):
        for opacity, values in [(1., [53, 15, 33, 45, 53]), (.5, [40, 15, 27, 34, 40]),
                                (0., [15] * 5)]:
            img = self.background("obsidianGrid", opacity)
            for offset in (0, 16, 608):
                pixels = [img.pixelColor(offset + x, 1).red() for x in (0, 1, 14, 15, 16)]
                np.testing.assert_allclose(pixels, values, atol=1, rtol=0)

    def test_aurora_centres_and_motion(self):
        for opacity, scale, t, expected in (
            (1., 1., 0., [(6, 19, 45), (98, 108, 115), (18, 98, 225)]),
            (.5, 1., .2, [(6, 19, 45), (78, 86, 94), (12, 71, 166)]),
            (0., 6., 13.5, [(6, 19, 45), (5, 16, 38), (4, 11, 29)])):
            img = self.background("auroraFluid", opacity, scale, t)
            actual = [img.pixelColor(x, y).getRgb()[:3] for x, y in ((0, 0), (320, 180), (550, 180))]
            np.testing.assert_allclose(actual, expected, rtol=0, atol=1)
        def graph(t):
            return native_background.graph("auroraFluid", 640, 360, 1., 1., t)
        self.assertFalse(np.array_equal(graph(0.), graph(2.)))
        np.testing.assert_array_equal(graph(0.), graph(0.))

    def test_windows_desktop_controls_and_custom_text(self):
        from engine.media import image_as_array
        for family in ("window","browser"):
            for theme in ("Light","Dark"):
                key=family+theme
                bar=40
                w,h=768,320+bar
                rects=(0,0,w,h,0,0,w,bar,0,bar-1,w,321,10,0)
                def render(text):
                    rows,images=native_chrome.graph(key,rects,w,h,text,text)
                    image=native_chrome.draw(rows,images,w,h,0,h)
                    return image_as_array(image).copy()
                with self.subTest(style=key):
                    plain=render("")
                    filled=render("example.com" if family=="browser" else "DogSC")
                    long=render("example.com/"+"abc"*36)
                    # Check glyph shapes, even when a one-pixel stroke spans two rows.
                    y=bar//2
                    glyphs=[]
                    for offset in (70,47,24):
                        area=np.s_[y-8:y+8,w-offset-8:w-offset+8,:3]
                        patch=plain[area].mean(axis=2)
                        glyphs.append(np.abs(patch-patch[:,0,None])>16)
                        np.testing.assert_array_equal(plain[area],filled[area])
                        np.testing.assert_array_equal(plain[area],long[area])
                    minus,box,cross=glyphs
                    self.assertTrue(minus[7:9,4:12].any(axis=0).all())
                    self.assertFalse(minus[[3,12]].any())
                    self.assertFalse(box[6:10,6:10].any())
                    for side in (box,box.T):
                        self.assertTrue(side[3:5,5:11].any(axis=0).all())
                        self.assertTrue(side[11:13,5:11].any(axis=0).all())
                    for diag in (cross,np.fliplr(cross)):
                        self.assertTrue(diag.diagonal()[4:12].all())
                    self.assertFalse(cross[[3,12],7:9].any())
                    # No red, yellow or green traffic lights on the left.
                    b,g,r=plain[7:31,6:110,:3].astype(int).transpose(2,0,1)
                    self.assertFalse(((r-b>45)|((g-r>45)&(g-b>45))).any())
                    dy,dx=np.nonzero(np.abs(plain[:bar,:,:3].astype(int)-filled[:bar,:,:3]).max(axis=2)>8)
                    self.assertGreater(len(dx),20)
                    self.assertAlmostEqual((dy.min()+dy.max())/2,y,delta=3)
                    if family=="window":
                        self.assertLess(dx.min(),bar*.65)
                        self.assertLess(dx.max(),w/4)
                        self.assertGreater(np.ptp(plain[:bar-2,w//2,0]),10)
                    else:
                        self.assertAlmostEqual((dx.min()+dx.max())/2,w/2,delta=5)
                    self.assertEqual(plain[0,0,3],0)
                    self.assertEqual(plain[h//2,w//2,3],255)

    def test_desktop_projection_shares_caption_and_clipping(self):
        for key in ("windowLight","windowDark","browserLight","browserDark"):
            for radius in (0,12,64):
                for front in (2,3):
                    with self.subTest(style=key,radius=radius,front=front):
                        rects=(13,14,360,248,13,14,360,50,13,62,360,200,radius,2)
                        rows,images=native_chrome.graph(key,rects,400,300,"Test","example.com",
                                                       front,(2,.8,0x808080),(720,400))
                        self.assertEqual(np.count_nonzero(rows[:,0]==0),1)
                        symbols=[int(rows[i,8]) for i in images if rows[i,0]==12]
                        self.assertEqual(sorted(symbols),list(range(9)) if key.startswith("browser") else [6,7,8])
                        self.assertEqual(sum(rows[i,0]==13 for i in images),1)
                        for index in images:
                            self.assertIn(rows[index,0],(12,13))
                        for i,row in enumerate(rows):
                            self.assertTrue(np.all(row[1:4]<i))

    def test_browser_glyph_weight_tint_and_spacing(self):
        for key in ("browserLight","browserDark"):
            # Exact glyph sizes skip a transform in the original Swift graph.
            for h in (22.,25.,34.25,50.,52.,80.,100.):
                w=768
                rects=(0,0,w,400,0,0,w,h,0,h-1,w,401-h,12,0)
                rows,images=native_chrome.graph(key,rects,w,400,"","example.com")
                icons={int(rows[i,8]):i for i in images if rows[i,0]==12}
                plus=icons[4]
                transforms={int(r[1]):i for i,r in enumerate(rows) if r[0]==1}
                positions=[]
                for kind in (5,4,6,7,8):
                    i=icons[kind]
                    np.testing.assert_array_equal(rows[i,9:14],rows[plus,9:14])
                    self.assertEqual(images[i].size(),images[plus].size())
                    self.assertIn(i,transforms)
                    while i in transforms:
                        i=transforms[i]
                    positions.append(rows[i,12:14])
                distances=np.diff(positions,axis=0)
                self.assertGreater(distances[0,0],0)
                np.testing.assert_allclose(distances[:,0],distances[0,0])
                np.testing.assert_allclose(distances[:,1],0.,atol=1e-8)

    def test_browser_address_stays_centred_even_when_narrow(self):
        for w in (292,380,580,960):
            for address in ("","example.com","https://example.com/"+"a"*210):
                with self.subTest(width=w,address=address[:20]):
                    rects=(0,0,w,300,0,0,w,40,0,39,w,261,12,0)
                    rows,_=native_chrome.graph("browserLight",rects,w,300,"",address)
                    fields=[r for r in rows if r[0]==10 and abs(r[11]-40*.52)<.01]
                    self.assertEqual(len(fields),1)
                    x,y,width,height=fields[0][8:12]
                    self.assertAlmostEqual(x+width/2,w/2)
                    self.assertAlmostEqual(y+height/2,280)
                    self.assertGreater(x,0)
                    self.assertLess(x+width,w-65)

    def test_custom_icon_transparency_and_browser_isolation(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from engine.window_icon import import_icon,icon_image
        from engine.media import image_as_array
        with TemporaryDirectory() as tmp:
            path=Path(tmp)/"test.png"
            logo=QImage(20,20,QImage.Format.Format_ARGB32)
            logo.fill(0)
            for x in range(10):
                for y in range(20):
                    logo.setPixelColor(x,y,QColor("#ef1234"))
            self.assertTrue(logo.save(str(path)))
            value=import_icon(path)
        self.assertIsNone(icon_image("broken"))
        self.assertEqual(icon_image(value).size(),logo.size())
        rects=(0,0,800,400,0,0,800,40,0,39,800,361,12,0)
        def render(key,icon):
            rows,images=native_chrome.graph(key,rects,800,400,"DogSC","example.com",icon=icon)
            pixels=native_chrome.draw(rows,images,800,400,0,400)
            return image_as_array(pixels).copy()
        with_icon=render("windowLight",value)
        plain=render("windowLight","")
        np.testing.assert_allclose(with_icon[20,21,:3],[52,18,239],atol=1)
        np.testing.assert_array_equal(with_icon[20,33,:3],plain[20,400,:3])
        np.testing.assert_array_equal(render("windowLight","!"),plain)
        np.testing.assert_array_equal(render("browserLight",value),render("browserLight",""))

    def test_camera_mirror_and_overscan(self):
        rows, meta = native_chrome.camera_card(
            (157.728, 169.68, 211.2, 211.2), (640, 480), (640, 480), (.73, .71),
            1.7, 90.816, 0., True, False, (832, 480), 0xffffff)
        self.assertEqual(sum(rows[:, 0] == 17), 1)
        np.testing.assert_allclose(meta[:4], (263.1231217239371, 142.31426907396624,
                                              279.557367501456, 279.557367501456), atol=1e-10, rtol=0.)

    def test_camera_drag_direction_snap_and_limits(self):
        for flip in (False, True):
            def drag(delta):
                return native_chrome.camera_drag(200, 200, 4/3, flip, 1.7, (.5, .5), delta)
            self.assertEqual(drag((1, 0)), (.5, .5))
            self.assertEqual(drag((200, -200)), (float(flip), 1.))
            np.testing.assert_allclose(drag((20, 20)), (
                .577559462254395 if flip else .422440537745605, .3605299860529986), rtol=0, atol=1e-12)

    def test_partial_layer_and_shadow_are_linear(self):
        fmt = QImage.Format.Format_ARGB32_Premultiplied
        layer = QImage(3, 1, fmt)
        layer.fill(QColor(0, 0, 0, 0))
        layer.setPixelColor(0, 0, QColor(255, 255, 255))
        target = QImage(3, 1, fmt)
        target.fill(QColor(0, 0, 0))
        target.setPixelColor(1, 0, QColor(255, 255, 255))
        native_chrome.merge(target, layer, .5, np.array([[0, 255, 0]], dtype=np.uint8), 1.)
        self.assertEqual([target.pixelColor(x, 0).getRgb() for x in range(3)],
                         [(188, 188, 188, 255), (188, 188, 188, 255), (0, 0, 0, 255)])
        with self.assertRaises(EngineError):
            native_chrome.merge(target, layer, shadow=np.zeros((3, 1), dtype=np.uint8))
        with self.assertRaises(EngineError):
            native_chrome.merge(target, QImage(1, 3, fmt))


if __name__ == "__main__":
    unittest.main()
