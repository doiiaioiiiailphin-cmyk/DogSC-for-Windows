"""Verify that only the tested contents of a fresh portable ZIP are published."""
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, mock
from zipfile import ZipFile
import sys

with mock.patch.object(sys, "path", [str(Path(__file__).resolve().parents[1] / "tools"), *sys.path]):
    import package as release


class PortableRelease(TestCase):
    def test_compression_only_touches_a_fresh_package_workspace(self):
        with TemporaryDirectory() as base, mock.patch.object(release, "BUILD", Path(base)):
            folder=Path(base)/"package-sample"
            folder.mkdir()
            (folder/"unrelated").write_text("existing",encoding="utf8")
            with mock.patch.object(release.subprocess,"run") as call:
                with self.assertRaises(ValueError):
                    release.compact_workspace(folder)
                with self.assertRaises(ValueError):
                    release.compact_workspace(Path(base))
                call.assert_not_called()
            self.assertEqual((folder/"unrelated").read_text(encoding="utf8"),"existing")

    def setUp(self):
        folder = TemporaryDirectory(prefix="便携版验证 ")
        self.addCleanup(folder.cleanup)
        self.work = Path(folder.name).resolve()
        self.out = self.work / "dist"
        self.out.mkdir()
        self.archive = self.out / release.ARCHIVE
        source = self.work / "input"
        source.mkdir()
        (source / "DogSC.exe").write_bytes(b"sample")
        (source / "assets").mkdir()
        (source / "assets" / "字幕 样例.txt").write_text("示例", encoding="utf8")
        self.expected = release.inventory(source)
        with ZipFile(self.archive, "x") as z:
            for name in self.expected:
                z.write(source / name, "DogSC/" + name)
        self.check = mock.Mock()
        for name, fn in (("validate_model", mock.Mock()), ("check", self.check)):
            patch = mock.patch.object(release, name, fn)
            patch.start()
            self.addCleanup(patch.stop)

    def extract(self):
        release.check_archive(self.archive, self.expected, self.work, publish=True)

    def test_publishes_tested_files_without_modifying_archive(self):
        expected_archive = release.digest(self.archive)
        self.extract()
        self.assertEqual(release.inventory(self.out / "DogSC"), self.expected)
        self.assertIn("便携版 解压 ", str(self.check.call_args.args[0]))
        self.assertEqual(release.digest(self.archive), expected_archive)
        self.assertTrue(all("便携版 解压 " not in x.name for x in self.work.iterdir()))

    def test_does_not_touch_existing_destination(self):
        output = self.out / "DogSC"
        output.mkdir()
        other = output / "keep.txt"
        other.write_bytes(b"preserved")
        with self.assertRaisesRegex(RuntimeError, "release path"):
            self.extract()
        self.assertEqual(other.read_bytes(), b"preserved")
        self.assertFalse((output / "DogSC.exe").exists())

    def test_rejects_changes_by_self_test(self):
        self.check.side_effect = lambda path, **kw: path.write_bytes(b"modified")
        with self.assertRaisesRegex(RuntimeError, "modified"):
            self.extract()
        self.assertFalse((self.out / "DogSC").exists())

    def test_rejects_missing_file_before_launch(self):
        self.expected["absent.txt"] = "0"*64
        with self.assertRaisesRegex(RuntimeError, "archive entries"):
            self.extract()
        self.check.assert_not_called()
        self.assertFalse((self.out / "DogSC").exists())

    def test_rejects_hash_mismatch_before_launch(self):
        self.expected["DogSC.exe"] = "0"*64
        with self.assertRaisesRegex(RuntimeError, "Archive verification"):
            self.extract()
        self.check.assert_not_called()
        self.assertFalse((self.out / "DogSC").exists())
