"""Round-trip synthetic local images through the editor, package and preview."""
from __future__ import annotations

from io import BytesIO
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase,skipUnless
from unittest.mock import Mock,patch

os.environ.setdefault("QT_QPA_PLATFORM","offscreen")
from PIL import Image
from PySide6.QtCore import QMimeData,QUrl
from PySide6.QtGui import QImage
from PySide6.QtWidgets import QApplication

from engine.media import MediaPool
from formats.common import Package
from formats.motion import element_edits
from formats.motion_images import EXTENSIONS,normalize
from formats.resources import Resources
from motion import preview_motion
from studio.media import probe,thumbnail
from studio.motion_editor import _Layer, _replace_image


def heic_fixture(color=(37,130,215)):
    """Make one 64px test image. Use a local HEVC packet and a single HEIF item."""
    import io, struct
    import av
    import numpy as np

    def pack(*values):
        return struct.pack(">"+"I"*len(values),*values)
    def box(name,data):
        return pack(8+len(data)) + name + data
    def version(name,fields,v=0):
        return box(name,pack(v<<24)+fields)
    pixels = np.zeros((64,64,3),np.uint8)
    pixels[:] = color
    output = io.BytesIO()
    with av.open(output,"w",format="mp4") as media:
        stream = media.add_stream("libx265",rate=1)
        stream.width = stream.height = 64
        stream.pix_fmt = "yuv420p"
        stream.options = {"preset":"ultrafast",
                          "x265-params":"log-level=error:pools=none:frame-threads=1:keyint=1"}
        media.mux(stream.encode(av.VideoFrame.from_ndarray(pixels,format="rgb24")))
        media.mux(stream.encode())
    with av.open(io.BytesIO(output.getvalue()),format="mov") as media:
        config = media.streams.video[0].codec_context.extradata
        packet = bytes(next(packet for packet in media.demux(video=0) if packet.size))
    kind = box(b"ftyp",b"heic"+pack(0)+b"mif1heic")
    def metadata(offset):
        return version(b"meta",
            version(b"hdlr",pack(0)+b"pict"+pack(0,0,0)+b"\0")+
            version(b"pitm",b"\0\1")+
            version(b"iloc",b"\x44\0\0\1\0\1\0\0\0\1"+pack(offset,len(packet)))+
            version(b"iinf",b"\0\1"+version(b"infe",b"\0\1\0\0hvc1image\0",2))+
            box(b"iprp",box(b"ipco",box(b"hvcC",config)+version(b"ispe",pack(64,64))+
                version(b"pixi",b"\x03\x08\x08\x08"))+
                version(b"ipma",pack(1)+b"\0\1\3\x81\2\3")))
    return kind+metadata(len(kind)+len(metadata(0))+8)+box(b"mdat",packet)


def grid_fixture(*, rotate=False, flip=False):
    """Build a two-tile, cropped HEIC. Metadata order intentionally differs from stream order."""
    import struct
    def box(name,data):
        return struct.pack(">I",len(data)+8)+name+data
    def full(name,data,ver=0):
        return box(name,bytes((ver,0,0,0))+data)
    def b16(*values):
        return struct.pack(">"+"H"*len(values),*values)
    def b32(*values):
        return struct.pack(">"+"I"*len(values),*values)
    def part(data,name):
        start = data.index(name)-4
        return data[start+8:start+int.from_bytes(data[start:start+4],"big")]
    first = heic_fixture()
    second = heic_fixture((181,42,28))
    config = part(first,b'hvcC')
    left,right = part(first,b'mdat'),part(second,b'mdat')
    kind = box(b"ftyp",b"heic"+b32(0)+b"mif1heic")
    grid = b"\0\0\0\1"+b16(120,56)
    def metadata(offset):
        loc = b"\x44\0"+b16(3)
        for ident,packet in [(1,right),(2,left),(3,grid)]:
            loc+=b16(ident,0,1)+b32(offset,len(packet))
            offset+=len(packet)
        infos = b16(3)+b"".join(full(b"infe",b16(i,0)+typ+b"image\0",2)
                                  for i,typ in [(1,b"hvc1"),(2,b"hvc1"),(3,b"grid")])
        extra = (box(b"irot",b"\1") if rotate else b"") + (box(b"imir",b"\1") if flip else b"")
        refs = bytes([4,3]+list(range(5,5+int(rotate)+int(flip))))
        ipco=box(b"ipco",box(b"hvcC",config)+full(b"ispe",b32(64,64))+
                 full(b"pixi",b"\x03\x08\x08\x08")+full(b"ispe",b32(120,56))+extra)
        ipma=full(b"ipma",b32(3)+b16(1)+b"\3\x81\2\3"+b16(2)+b"\3\x81\2\3"+
                  b16(3)+bytes((len(refs),))+refs)
        return full(b"meta",full(b"hdlr",b32(0)+b"pict"+b32(0,0,0)+b"\0")+
                    full(b"pitm",b16(3))+full(b"iloc",loc)+full(b"iinf",infos)+
                    full(b"iref",box(b"dimg",b16(3,2,2,1)))+box(b"iprp",ipco+ipma))
    return kind+metadata(len(kind)+len(metadata(0))+8)+box(b"mdat",right+left+grid)


def sample(ext):
    if ext==".svg":
        return (b'<svg width="64" height="64" xmlns="http://www.w3.org/2000/svg">'
                b'<rect width="64" height="64" fill="#2582d7"/></svg>')
    if ext==".heic":
        return heic_fixture()
    fmt = "JPEG" if ext in (".jpg",".jpeg") else ext[1:].upper()
    buf = BytesIO()
    image = Image.new("RGB",(64,64),(37,130,215))
    kwargs = {}
    if ext==".gif":
        second = image.copy()
        second.putpixel((0,0),(255,255,255))
        kwargs = {"save_all":True,"append_images":[second],"duration":100}
    image.save(buf,format=fmt,**kwargs)
    return buf.getvalue()


class MotionImages(TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        d = TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.root = Path(d.name)
        self.folder = self.root/"project.dogscproject"
        self.folder.mkdir()
        self.pkg = Package(self.folder)
        self.resources = Resources({},folder=self.folder)

    def test_original_extensions_import_drop_and_package(self):
        for ext in EXTENSIONS:
            with self.subTest(ext=ext):
                path = self.root/("图"+ext)
                raw = sample(ext)
                path.write_bytes(raw)
                mime = QMimeData()
                mime.setUrls([QUrl.fromLocalFile(str(path))])
                event = Mock()
                event.mimeData.return_value = mime
                self.assertEqual(Path(_Layer._file(event)),path)
                owner = Mock()
                owner.revise.return_value = True
                with patch("studio.motion_editor.alerts") as alerts:
                    self.assertTrue(_replace_image(owner,"#photo",path))
                    alerts.assert_not_called()
                edit = owner.revise.call_args.kwargs["changes"]
                self.assertEqual(edit["#photo"]["imageName"],path.name)
                stored = element_edits(edit,resources=self.resources)
                original = self.folder/stored["#photo"]["image"]
                self.assertTrue(original.is_file())
                if ext in (".heic",".tiff"):
                    self.assertEqual(original.suffix,".png")
                else:
                    self.assertEqual(original.read_bytes(),raw)
                self.assertEqual(element_edits(stored,pkg=self.pkg)["#photo"]["image"],
                                 edit["#photo"]["image"])
                second = element_edits(edit,resources=self.resources)
                self.assertEqual(second,stored)
                native = self.folder/path.name
                native.write_bytes(raw)
                loaded = element_edits({"#photo":{"image":native.name}},pkg=self.pkg)
                self.assertEqual(loaded["#photo"]["image"],edit["#photo"]["image"])
                self.assertFalse(self.pkg.warnings)

    def test_heic_thumbnail_and_placement(self):
        source = self.root/"test.heic"
        source.write_bytes(heic_fixture())
        info = probe(source)
        self.assertEqual((info["kind"],info["width"],info["height"]),("image",64,64))
        thumb = thumbnail(source)
        pool = MediaPool()
        try:
            pixel = pool.frame(source,0).pixelColor(32,32)
            self.assertEqual([pixel.blue(),pixel.green(),pixel.red()],thumb[4,4].tolist())
        finally:
            pool.close()

    def test_heic_grid_decode_order_crop_rotation_and_mirror(self):
        from studio.assistant_transcript import _image
        for rotate,flip in [(False,False),(True,False),(True,True)]:
            with self.subTest(rotate=rotate,flip=flip):
                raw = grid_fixture(rotate=rotate,flip=flip)
                source = self.root/f"tiled{rotate}{flip}.heic"
                source.write_bytes(raw)
                width,height = (56,120) if rotate else (120,56)
                info = probe(source)
                self.assertEqual((info["kind"],info["width"],info["height"]),
                                 ("image",width,height))
                thumb = thumbnail(source,width=width,height=height)
                attachment = _image(source,1,width,height,False)
                fmt,payload = normalize(raw)
                self.assertEqual(fmt,"png")
                png = QImage.fromData(payload,"PNG")
                pool = MediaPool()
                try:
                    image = pool.frame(source,4)
                    self.assertEqual((image.width(),image.height()),(width,height))
                    for x,y in [(0,0),(width-1,height-1),(width//2,height//2)]:
                        color = image.pixelColor(x,y)
                        self.assertEqual(png.pixelColor(x,y),color)
                        self.assertEqual(attachment.pixelColor(x,y),color)
                        self.assertEqual(thumb[y,x].tolist(), [color.blue(),color.green(),color.red()])
                    blue = image.pixelColor(0,0)
                    red = image.pixelColor(width-1,height-1)
                    if rotate and not flip:
                        red,blue = blue,red
                    self.assertGreater(blue.blue(),190)
                    self.assertGreater(red.red(),160)
                finally:
                    pool.close()

    def test_heic_reject_partial_grid_and_oversize(self):
        from engine.heif import decode_heic
        data = grid_fixture()
        for broken in (data[:100],data[:data.index(b"mdat")],data.replace(b"dimg",b"thmb"),
                       data.replace(b"\0\0\0x\0\0\08",b"\0\0\xff\xff\0\0\xff\xff")):
            self.assertIsNone(normalize(broken))
        self.assertTrue(decode_heic(data,max_pixels=64*64).isNull())

    def test_reject_non_local_and_active_svg(self):
        base = '<svg xmlns="http://www.w3.org/2000/svg" width="64" height="64">{}</svg>'
        for fragment in ('<script/>','<image href="file:///x"/>','<foreignObject/>',
                         '<rect onclick="f()"/>','<style>@import url(https://example.invalid/);</style>',
                         '<rect style="fill:url(https://example.invalid/)" />',
                         '<use href="file:///x"/>','<use href="data:image/png;base64,Zg=="/>'):
            with self.subTest(case=fragment):
                self.assertIsNone(normalize(base.format(fragment).encode()))
        self.assertIsNone(normalize(b"<!DOCTYPE svg><svg/>"))
        self.assertIsNone(normalize(b"not a PNG"))
        self.assertIsNone(normalize(b"GIF89a"))
        self.assertIsNone(normalize(b"II*\0"))
        with patch("studio.motion_editor.alerts") as alerts:
            owner = Mock()
            self.assertFalse(_replace_image(owner,"#photo","//untrusted/test.png"))
            alerts.assert_called_once()
            owner.revise.assert_not_called()

    @skipUnless(os.getenv("DOGSC_TEST_MOTION")=="1","Opt-in isolated WebEngine test")
    def test_motion_worker_renders_all_eight_types(self):
        edits,images = {},[]
        for i,ext in enumerate(EXTENSIONS):
            path = self.folder/("asset"+ext)
            path.write_bytes(sample(ext))
            edits[f"#a{i}"] = {"image":path.name}
            images.append(f'<img id="a{i}">')
        html = ('<meta name="dogsc-duration" content="1"><style>body{display:flex;margin:0}'
                'img{display:block;width:12.5vw;height:100vh}</style><body>'+''.join(images)+
                '<script>window.dogsc={seek(t){}};</script></body>')
        resources = Path(__file__).resolve().parents[2]/"dogsc"/"Resources"
        frame = preview_motion({"width":512,"height":128,"fps":15},resources,
                               self.root,html,[0.],edits=element_edits(edits,pkg=self.pkg))[0]
        image = QImage.fromData(frame,"PNG")
        for i,ext in enumerate(EXTENSIONS):
            with self.subTest(ext=ext):
                rgb = image.pixelColor(32+64*i,64).getRgb()[:3]
                self.assertLess(max(abs(x-y) for x,y in zip(rgb,(37,130,215))),7,rgb)

