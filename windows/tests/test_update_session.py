"""Updater regression checks use a local fixture and never launch a program."""
from hashlib import sha256
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch, Mock

os.environ.setdefault("QT_QPA_PLATFORM","offscreen")
from PySide6.QtCore import QObject, QSettings, QUrl, QEventLoop, QTimer
from PySide6.QtNetwork import QNetworkAccessManager, QNetworkRequest
from PySide6.QtWidgets import QApplication
from recorder.settings import Updates
from recorder.support import WINDOWS_SOURCE
from recorder.update_download import Installer


class LocalNetwork(QNetworkAccessManager):
    def __init__(self, file):
        super().__init__()
        self.file = file

    def get(self, request):
        return super().get(QNetworkRequest(QUrl.fromLocalFile(str(self.file))))


class UpdatesTests(TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.shell = QObject()
        self.shell.settings = QSettings(str(self.root/"settings.ini"), QSettings.Format.IniFormat)
        self.shell.is_busy = Mock(return_value=False)
        self.shell.quit_app = Mock()
        version = patch("recorder.settings.QCoreApplication.applicationVersion", return_value="0.4.4")
        version.start()
        self.addCleanup(version.stop)
        run = patch("recorder.settings.QDesktopServices.openUrl", return_value=True)
        self.run_install = run.start()
        self.addCleanup(run.stop)
        self.file = self.root/"fixture.bin"
        data = b"simulated release"
        self.file.write_bytes(data)
        name = "DogSC-Setup-0.4.5-x64.exe"
        self.asset = dict(name=name, size=len(data), digest="sha256:"+sha256(data).hexdigest(),
                          browser_download_url=f"{WINDOWS_SOURCE}/releases/download/v0.4.5/{name}")
        self.manager = Updates(self.shell)
        self.manager.network = LocalNetwork(self.file)
        self.manager.release(dict(tag_name="v0.4.5", assets=[self.asset]))

    def download(self, cancel=False):
        loop = QEventLoop()
        timer = QTimer(singleShot=True, interval=3000)
        timer.timeout.connect(loop.quit)
        self.manager.download()
        if cancel:
            self.manager.cancel()
        if self.manager.transfer:
            self.manager.transfer.finished.connect(loop.quit)
            timer.start()
            loop.exec()
        self.assertIsNone(self.manager.transfer)

    def test_only_this_build_and_exact_asset(self):
        self.assertEqual(Updates(self.shell).tag,"v0.4.5")
        with patch("recorder.settings.QCoreApplication.applicationVersion", return_value="0.4.5"):
            self.assertFalse(Updates(self.shell).tag)
        for change in (dict(size=-1),dict(digest=None),dict(name="foo.exe"),dict(browser_download_url="https://example.org")):
            self.assertIsNone(Installer.find("v0.4.5",[self.asset | change]))
        self.run_install.assert_not_called()

    def test_failure_and_cancellation_do_not_publish(self):
        self.download(cancel=True)
        self.assertEqual(self.manager.status,"new")
        self.file.write_bytes(b"x"*self.asset["size"])
        self.download()
        self.assertEqual(self.manager.status,"error")
        self.assertEqual(list((self.root/"updates").iterdir()),[])
        self.run_install.assert_not_called()
        self.shell.quit_app.assert_not_called()

    def test_install_waits_until_idle(self):
        self.shell.is_busy.return_value = True
        self.download()
        self.assertEqual(self.manager.status,"waiting")
        self.run_install.assert_not_called()
        self.shell.is_busy.return_value = False
        loop = QEventLoop()
        timer = QTimer(singleShot=True, interval=2000)
        timer.timeout.connect(loop.quit)
        self.shell.quit_app.side_effect = loop.quit
        timer.start()
        loop.exec()
        self.run_install.assert_called_once()
        self.shell.quit_app.assert_called_once()
        installed = Path(self.run_install.call_args.args[0].toLocalFile())
        self.assertEqual(installed.read_bytes(), self.file.read_bytes())

    def test_update_cancel_shortcut_and_stale_context_item(self):
        from PySide6.QtCore import Qt
        from PySide6.QtGui import QContextMenuEvent
        from PySide6.QtTest import QTest
        from PySide6.QtWidgets import QWidget
        from studio.theme import configure
        from studio.update_card import UpdateButton
        configure(Path(__file__).resolve().parents[2]/"dogsc"/"Resources","zh","dark")
        rail=QWidget()
        rail.layout_buttons=Mock()
        self.addCleanup(rail.close)
        u=self.manager
        u.status="download"
        first=u.transfer=Mock()
        button=UpdateButton(rail,u)
        rail.show()
        self.app.processEvents()
        p=button.rect().center()
        self.app.sendEvent(button,QContextMenuEvent(QContextMenuEvent.Mouse,p,button.mapToGlobal(p)))
        popup=self.app.activePopupWidget()
        self.assertEqual(popup.actions()[0].text(),"取消下载")
        u.transfer=Mock()
        popup.actions()[0].trigger()
        popup.close()
        u.transfer.abort.assert_not_called()
        first.abort.assert_not_called()
        u.present()
        self.app.processEvents()
        self.assertEqual(u.card.later.text(),"取消")
        self.assertEqual(u.card.size().toTuple(),(360,146))
        self.assertEqual(u.card.bar.maximum(),100)
        download_style=u.card.bar.styleSheet()
        u.status="waiting"
        u.changed.emit()
        self.assertEqual(u.card.bar.maximum(),0)
        self.assertNotEqual(u.card.bar.styleSheet(),download_style)
        u.status="download"
        u.changed.emit()
        self.assertEqual(u.card.bar.styleSheet(),download_style)
        QTest.keyClick(u.card,Qt.Key_Escape)
        u.transfer.abort.assert_called_once()
        self.assertIsNone(u.card)
        u.downloaded("",False)
        self.assertIn("校验失败",button.toolTip())
        u.present()
        self.app.processEvents()
        self.assertIn("校验失败",u.card.details.toPlainText())
        QTest.keyClick(u.card,Qt.Key_Escape)
        self.assertEqual(u.status,"new")
        self.assertIsNone(u.card)
        self.run_install.assert_not_called()
