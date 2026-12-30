"""Project-bin changes made by the same media_action path as assisted edits."""
from __future__ import annotations

from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from PySide6.QtGui import QImage

from studio.bridge_media import media_action
from studio.document import Document, new_project, new_clip, uid
from studio.media_catalog import add_asset, asset_ids, move_assets, reconcile_agent
from studio.theme import tr


class AgentBin(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.doc = Document(new_project("合成", [new_clip("media/source.mp4", 4.)], 320, 180, 30))

    def call(self, command, **params):
        return media_action(self.doc, command, params, self.root, self.root, lambda _:None, lambda:False)

    def picture(self, name):
        image = QImage(24, 16, QImage.Format.Format_ARGB32)
        image.fill(0xff8833cc)
        path = self.root / name
        self.assertTrue(image.save(str(path)))
        return str(path.resolve())

    def test_new_agent_asset_does_not_take_over_user_folder(self):
        data = self.doc.data
        manual = dict(id=uid(), name=tr("AI 图片"), assets=[])
        data["asset_folders"] = [manual]
        first = self.call("media_import", paths=[self.picture("a.png")])["assets"][0]
        self.assertEqual(set(first), {"assetId", "path", "name", "kind"})
        folder = data["asset_folders"][1]
        self.assertEqual(folder["name"], manual["name"] + " 2")
        self.assertEqual(folder["generatedKind"], "image")
        self.assertEqual(folder["assets"], [first["path"]])
        self.assertEqual(manual["assets"], [])
        folder["name"] = "自定义分类"
        move_assets(data, [first["path"]], manual["id"])
        second = self.call("media_import", paths=[first["path"], self.picture("b.png")])["assets"]
        self.assertEqual(first, second[0])
        self.assertEqual(len(data["asset_folders"]), 2)
        self.assertEqual(folder["name"], "自定义分类")
        self.assertEqual(folder["assets"], [second[1]["path"]])
        self.assertEqual(manual["assets"], [first["path"]])

    def test_generated_folder_order_and_retain_previous_root_assets(self):
        data = self.doc.data
        add_asset(data, "old.mp4")
        previous = asset_ids(data)
        for path in ("a.html", "b.png", "c.wav", "d.mov", "e.webp"):
            add_asset(data, path)
        reconcile_agent(data, previous)
        folders = data["asset_folders"]
        self.assertEqual([item["generatedKind"] for item in folders], ["video", "image", "audio", "animation"])
        self.assertEqual([item["assets"] for item in folders], [["d.mov"], ["b.png","e.webp"], ["c.wav"], ["a.html"]])
        move_assets(data, ["d.mov"], "nonexistent")
        self.assertEqual(folders[0]["assets"], ["d.mov"])

    def test_revised_html_retains_name_id_time_and_folder(self):
        data = self.doc.data
        def prepared(n):
            return dict(type="motion", x=.5, y=.5, w=1., h=1., duration=1.,
                        path=f"media/r{n}.mov", html_path=f"media/r{n}.html")
        with patch("motion.render_motion", side_effect=[prepared(i) for i in range(3)]):
            first = self.call("html_create", name="标题", html="<body>1</body>")
            meta = deepcopy(data["asset_info"][first["path"]])
            self.assertEqual(meta["name"], "标题.html")
            folder = data["asset_folders"][0]
            self.assertEqual(folder["assets"], [first["path"]])
            folder["name"] = "自定义动效"
            second = self.call("html_update", id=first["id"], html="<body>2</body>")
            self.assertEqual(folder["assets"], [second["path"]])
            self.assertEqual(data["asset_info"], {second["path"]:meta})
            self.assertEqual(folder["name"], "自定义动效")
            move_assets(data, [second["path"]])
            third = self.call("html_update", id=first["id"], html="<body>3</body>")
            self.assertEqual(folder["assets"], [])
            self.assertEqual(data["assets"], [third["path"]])
            self.assertEqual(data["asset_info"], {third["path"]:meta})


if __name__ == "__main__":
    unittest.main()

