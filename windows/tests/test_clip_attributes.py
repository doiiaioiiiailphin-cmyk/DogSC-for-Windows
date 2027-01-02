"""EditorAttributePasteSheet / EditorEffectTransfer with synthetic content only."""
from __future__ import annotations

from copy import deepcopy
import json
import os
from pathlib import Path
import tempfile
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("DOGSC_TEST_OFFLINE", "1")

from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from studio import storage
from studio.attribute_sheet import AttributeDialog
from studio.clip_attributes import eligible
from studio.document import uid
from studio.timeline_transfer import Projection
from test_clip_placement import session
from test_storage import make_video


APP = QApplication.instance() or QApplication([])


class AttributeTests(unittest.TestCase):
    def setUp(self):
        self.d = session()

    def test_source_singleton_groups_and_non_destructive_native_dialog(self):
        doc = self.d
        copied = doc.copy_selection(doc.data["clips"][:1])
        self.assertEqual(copied["groups"], ["背景、布局与样机", "旋转与调平", "光标样式与运动", "摄像头样式",
                                            "运镜样式与镜头效果", "音量与静音"])
        self.assertEqual(doc.copy_selection(doc.data["clips"][:2])["groups"], [])
        before = doc._snapshot()
        sheet = AttributeDialog(None, copied, 1)
        self.addCleanup(sheet.close)
        self.assertEqual(sheet.width(), 344)
        self.assertEqual(sheet.selected(), copied["groups"])
        self.assertTrue(sheet.apply.isEnabled())
        sheet.select_all.click()
        self.assertEqual(sheet.selected(), [])
        self.assertFalse(sheet.apply.isEnabled())
        next(field for field, keys in sheet.fields if "光标样式与运动" in keys).click()
        self.assertEqual(sheet.selected(), ["光标样式与运动"])
        sheet.select_all.click()
        self.assertEqual(sheet.selected(), copied["groups"])
        QTest.keyClick(sheet, Qt.Key.Key_Escape)
        self.assertEqual(doc._snapshot(), before)

    def test_primary_cursor_keeps_motion_crop_and_audio_relationship(self):
        d = self.d
        src, dst = d.data["clips"][:2]
        src.update(style=dict(radius=12., cursor="dot", cursor_stiffness=528.,
                              screen_spring_mass=4.9, camera_scale=1.8), volume=.61, muted=True)
        group = uid()
        dst.update(style=dict(radius=3.,cursor="cross",screen_spring_mass=2.6, camera_scale=1.2),
                   crop=[.05,.01,.88,.93], audio_group=group, audio_parts=[], volume=.3)
        payload = d.copy_selection([src])
        src["style"]["cursor"] = "none"
        d.choose(dst)
        before = d._snapshot()
        d.paste_attributes(payload, ["光标样式与运动"])
        self.assertEqual(dst["style"]["cursor"], "dot")
        self.assertEqual(dst["style"]["cursor_stiffness"], 528.)
        self.assertEqual(dst["style"]["screen_spring_mass"], 2.6)
        self.assertEqual(dst["style"]["radius"], 3.)
        self.assertEqual(dst["style"]["camera_scale"], 1.2)
        self.assertEqual(dst["volume"], .3)
        self.assertEqual(dst["audio_group"], group)
        self.assertEqual(dst["crop"], [.05,.01,.88,.93])
        d.undo()
        self.assertEqual(d._snapshot(), before)
        d.paste_attributes(payload, payload["groups"])
        target, = d.selected()
        self.assertEqual(target["style"]["radius"], 12.)
        self.assertEqual(target["style"]["screen_spring_mass"], 4.9)
        self.assertEqual(target["volume"], .61)
        self.assertTrue(target["muted"])
        self.assertEqual(target["audio_group"], group)
        self.assertEqual(target["crop"], [.05,.01,.88,.93])
        self.assertEqual((target["in"],target["start"],target["duration"]), (1.,1.,1.))

    def test_title_and_sticker_share_groups_while_text_is_unchanged(self):
        d = self.d
        title = d.add_effect("text", .2, .5, text="A", color="#1155cc", x=.35, w=.41,
                             rotation=13., border=7., shadow_radius=12., backdrop_blur=8.)
        other = d.add_effect("text", 1., 1., text="B", color="#2244bb", w=.12, border=2.)
        image = d.add_effect("image", 2., 1., path="fixture.png", x=.72, w=.3)
        audio = d.add_effect("audio", 2., 1., path="clip.wav")
        payload = d.copy_selection([title])
        self.assertEqual(payload["groups"], ["位置与大小","不透明度","圆角、描边与阴影",
                                             "背景虚化与图层可见性","过渡与动效"])
        d.choose(image, other, audio)
        self.assertEqual(eligible(d,payload), [image,other])
        before, count = d._snapshot(), len(d.undo_stack)
        self.assertEqual(d.paste_attributes(payload,payload["groups"]), 2)
        self.assertEqual((other["text"], other["color"]), ("B","#2244bb"))
        self.assertEqual(image["path"], "fixture.png")
        for target in (image, other):
            self.assertEqual((target["x"],target["w"],target["rotation"]), (.35,.41,13.))
            self.assertEqual((target["border"],target["shadow_radius"],target["backdrop_blur"]), (7.,12.,8.))
        self.assertEqual(len(d.undo_stack), count+1)
        d.undo()
        self.assertEqual(d._snapshot(), before)

    def test_audio_fades_capped_by_destination_and_source_not_replaced(self):
        d = self.d
        src = d.add_effect("audio", 0., 2., path="source.wav", volume=.46, muted=True,
                           fade_in=.83, fade_out=.23, duck=True)
        dst = d.add_effect("audio", 4., .35, path="target.wav", volume=.3, lane=2,
                           speed=1.25, **{"in":.8})
        payload = d.copy_selection([src])
        self.assertEqual(payload["groups"], ["音量与静音","淡入与淡出","人声避让"])
        d.choose(dst)
        d.paste_attributes(payload, ["淡入与淡出"])
        self.assertEqual((dst["fade_in"],dst["fade_out"]), (.35,.23))
        self.assertEqual((dst["path"],dst["start"],dst["in"],dst["speed"],dst["lane"]),
                         ("target.wav",4.,.8,1.25,2))
        self.assertEqual(dst["volume"], .3)
        d.paste_attributes(payload, ["音量与静音","人声避让"])
        self.assertEqual(dst["volume"], .46)
        self.assertTrue(dst["muted"] and dst["duck"])

    def test_subtitle_content_and_independent_style_fields(self):
        d=self.d
        src=d.add_effect("subtitle", .1, 1., text="First", second="一", font="Arial", size=24,
                         bold=False, color="#aa7733", y=.73, animation="fade",second_visible=False)
        dst=d.add_effect("subtitle", 2., .5, text="Second", second="二", font="Calibri", size=39,
                         color="#aa7733", y=.86, animation="none",second_visible=True)
        payload=d.copy_selection([src])
        self.assertEqual(payload["groups"], ["字体与字号","文字颜色与背景","底部边距","显示副字幕","过渡与动效"])
        d.paste_attributes(payload, ["字体与字号","显示副字幕"])
        self.assertEqual((dst["font"], dst["size"], dst["second_visible"]), ("Arial",24.,False))
        self.assertEqual((dst["text"],dst["second"],dst["animation"],dst["y"]), ("Second","二","none",.86))

    def test_screen_effect_active_groups_and_motion_links(self):
        d=self.d
        one=dict(id=uid(),type="screen_effects",start=.1,duration=.4,vignette=.43)
        two=dict(id=uid(),type="screen_effects",start=1.2,duration=.6,texture="none",texture_strength=.3)
        d.data["screen_effects"]=[one,two]
        payload=d.copy_selection([one])
        self.assertEqual(payload["groups"], ["暗角"])
        d.choose(two)
        d.paste_attributes(payload,payload["groups"])
        self.assertEqual((two["vignette"], two["texture_strength"]),(.43,.3))
        src=d.add_effect("zoom",.1,.75,scale=2.6, group_id=uid(), x=.46)
        dst=d.add_effect("zoom",3.1,.65,scale=1.7,group_id=uid(),x=.55)
        payload=d.copy_selection([src])
        d.paste_attributes(payload,["构图与定位"])
        self.assertEqual(dst["scale"],2.6)
        self.assertNotIn("group_id", dst)
        self.assertEqual((dst["start"],dst["duration"]), (3.1,.65))

    def test_masks_rebase_legacy_coordinates_once(self):
        d=self.d
        src=d.add_effect("spotlight",.1,.75,x=.31,y=.27,w=.32,h=.22,space="source",opacity=.43)
        dst=d.add_effect("blur",2.,1.,x=.7,y=.75,w=.19,h=.14)
        payload=d.copy_selection([src])
        d.paste_attributes(payload, ["位置与大小","遮罩样式与强度"])
        self.assertEqual((dst["type"],dst["space"]),("spotlight","source"))
        self.assertEqual((dst["x"],dst["y"],dst["w"],dst["h"]),(.31,.27,.32,.22))
        masks=Projection(d.data).timeline["mosaicClips"]
        self.assertEqual(masks[0]["sourceRect"],masks[1]["sourceRect"])

    def test_animation_and_video_have_distinct_paste_groups(self):
        d=self.d
        motion=d.add_effect("motion",0.,.8,html_path="sample.dmhtml",w=.31,opacity=.73)
        video=d.add_effect("video",1.,.4,path="example.mp4",w=.43,opacity=.6)
        payload=d.copy_selection([motion])
        self.assertEqual(payload["groups"],["位置与大小","不透明度"])
        self.assertFalse(eligible(d,payload,[video]))
        payload=d.copy_selection([video])
        self.assertEqual(payload["groups"],["位置与大小","旋转与调平","不透明度","形状与圆角","画面取景","摄像头模式","音量"])

    def test_project_reopen_preserves_pasted_positions_masks_and_target_text(self):
        with tempfile.TemporaryDirectory(prefix="dogsc-attributes-") as td:
            root=Path(td)
            movie=root/"example.mp4"
            make_video(movie,640,360,6,30)
            d=session(movie)
            source=d.add_effect("text",.1,1.,text="titleA",x=.15,w=.45,rotation=15.,border=3.)
            dest=d.add_effect("text",2.,1.,text="titleB",x=.76,w=.27,rotation=2.)
            payload=d.copy_selection([source])
            d.paste_attributes(payload,["位置与大小","圆角、描边与阴影"])
            src=d.add_effect("spotlight",.1,.6,x=.37,y=.25,w=.4,h=.31,space="source")
            dst=d.add_effect("blur",2.3,.5,x=.57,y=.6,w=.15,h=.31,space="source")
            payload=d.copy_selection([src])
            d.paste_attributes(payload,["位置与大小"])
            target=root/"attributes.dogscproject"
            storage.save(d.data,target,create=True)
            wire=json.loads((target/"project.json").read_text("utf8"))
            for key in ("dogscWindows","edit","upstream"):
                wire.pop(key,None)
            native,notes=storage.import_mac(wire,target)
            self.assertFalse(notes)
            for data in (storage.load(target)[0],native):
                rows={e["id"]:e for e in data["effects"]}
                title=rows[dest["id"]]
                self.assertEqual((title["text"],title["rotation"],title["border"]),("titleB",15.,3.))
                mask=rows[dst["id"]]
                self.assertEqual((mask["type"],mask["x"],mask["w"]),("blur",.37,.4))


if __name__=="__main__":
    unittest.main()

