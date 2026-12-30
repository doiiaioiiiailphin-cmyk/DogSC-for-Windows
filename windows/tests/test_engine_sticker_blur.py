"""Synthetic linear-light backdrop, spotlight and camera-plane regression tests."""
from __future__ import annotations

from pathlib import Path
import tempfile
import unittest

import av
import cv2
import numpy as np

from test_engine_video import document
from test_engine_layers import write_image
from engine import Renderer, export_video
from engine.drawing import surface
from engine.media import image_as_array
from engine.sticker_blur import apply


def decode(value):
    return np.where(value <= .04045, value / 12.92, ((value+.055)/1.055)**2.4)


def encode(value):
    return np.where(value <= .0031308, value * 12.92, 1.055 * value**(1/2.4) - .055)


def reference(frame, radius):
    """Slow independent implementation of fastGaussianBlur in linear sRGB."""
    height, width = frame.shape[:2]
    coverage = frame[...,3:4] / 255.
    straight = frame[...,:3] / np.maximum(1, frame[...,3:4]).astype(np.float64)
    linear = np.concatenate((decode(straight) * coverage, coverage), axis=2)
    scale = np.clip(8/radius,.25,.5) if radius > 8 and min(width,height) >= 64 else 1.
    if scale < 1:
        linear = cv2.resize(linear, (int(np.ceil(width*scale)),int(np.ceil(height*scale))))
    linear = cv2.GaussianBlur(linear, (0,0), radius*scale, borderType=cv2.BORDER_REPLICATE)
    if scale < 1:
        linear = cv2.resize(linear, (width,height))
    coverage = linear[...,3:4]
    rgb = encode(linear[...,:3] / np.maximum(coverage,1e-12)) * coverage
    return np.rint(np.concatenate((rgb, coverage), axis=2)*255)


class StickerBlurTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="dogsc-linear-")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def test_filter_matches_linear_convolution_and_keeps_premultiplication(self):
        rng = np.random.default_rng(2312)
        for height,width in ((9,13),(67,113),(160,256)):
            for alpha in (False,True):
                image = surface(width,height,not alpha)
                data = image_as_array(image)
                pixels = rng.integers(0,256,data.shape,np.uint8)
                if alpha:
                    pixels[...,:3] = np.minimum(pixels[...,:3],pixels[...,3:4])
                else:
                    pixels[...,3] = 255
                for radius in (2.,8.,8.1,20.,72.):
                    with self.subTest(shape=(height,width),alpha=alpha,radius=radius):
                        np.copyto(data, pixels)
                        apply(image,radius)
                        self.assertTrue(np.all(data[...,:3] <= data[...,3:4]))
                        np.testing.assert_allclose(data, reference(pixels,radius), atol=1.5)

    def test_linear_spotlight_keeps_the_source_and_dims_outside(self):
        for color in ((236,77,18),(19,178,237),(248,248,248),(8,8,8)):
            path = write_image(self.root/"base.png",np.full((180,320,3),color,np.uint8))
            project = document(path)
            project["effects"] = [dict(id="spot",type="spotlight",x=.5,y=.5,w=.35,h=.45,
                                       opacity=.22,space="source",transition_style="none",
                                       start=0.,duration=2.)]
            with Renderer(project) as renderer:
                frame = renderer.render(.5,320,180)
            np.testing.assert_allclose(frame[90,160],color,atol=1.)
            expected = 255*encode(.78*decode(np.array(color)/255.))
            np.testing.assert_allclose(frame[38,47],expected,atol=1.)

    def _project(self):
        target = np.zeros((360,640,3),np.uint8)
        target[:,320:] = 255
        source = write_image(self.root / "source.png", target)
        project = document(source)
        patch = write_image(self.root / "sticker.png", np.full((40,40,3),(0,225,0),np.uint8))
        project["effects"] = [
            dict(id="sticker",type="image",path=patch,x=.12,y=.12,w=.06,h=.1,
                 start=0.,duration=2.,backdrop_blur=20.,animation="none",opacity=1.)]
        return project

    def test_radius_in_preview_and_encoded_output_is_in_output_pixels(self):
        project = self._project()
        with Renderer(project) as renderer:
            for w,h in ((640,360),(960,540),(1920,1080)):
                frame = renderer.render(.5,w,h)
                transition = frame[h//2,:,0]
                self.assertLess(abs(int(transition[w//2])-190),4)
                width = np.count_nonzero((transition >= 110) & (transition <= 236))
                self.assertAlmostEqual(width,40,delta=3)
            preview = renderer.render(.5,640,360)
        output = self.root / "clip.mp4"
        export_video(project,output,width=640,height=360,fps=24,codec="h264",quality="high",
                     start=.5,end=.75)
        with av.open(str(output)) as movie:
            frames = [f.to_ndarray(format="bgr24") for f in movie.decode(video=0)]
        self.assertEqual(len(frames),6)
        for encoded in (frames[0],frames[-1]):
            np.testing.assert_allclose(encoded[180,265:375],preview[180,265:375],atol=6.)

    def test_blur_camera_preserves_foreground_and_background_order(self):
        for behind in (False,True):
            for soft in (False,True):
                with self.subTest(behind=behind,soft=soft):
                    project = self._project()
                    project["style"].update(camera_x=.5,camera_y=.5,camera_w=.52,camera_h=.52,
                                            camera_shadow=0.,camera_behind=behind)
                    project["clips"][0]["camera"] = write_image(self.root / "camera.png",
                            np.full((180,320,3),(12,26,233),np.uint8))
                    project["effects"][0].update(x=.5,y=.5,w=.32,h=.38,blur_camera=soft)
                    with Renderer(project) as renderer:
                        frame = renderer.render(.5,640,360)
                    expected = (0,225,0) if behind else (12,26,233)
                    np.testing.assert_allclose(frame[180,320],expected,atol=2.)


if __name__ == "__main__":
    unittest.main()

