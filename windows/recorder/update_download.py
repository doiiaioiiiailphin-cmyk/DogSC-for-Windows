"""Windows release assets for the shared DogSC update dialog."""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
from pathlib import Path
import re

from PySide6.QtCore import QIODevice, QObject, QSaveFile, QUrl, Signal
from PySide6.QtNetwork import QNetworkReply, QNetworkRequest
from .support import WINDOWS_SOURCE


@dataclass(frozen=True)
class Installer:
    name: str
    url: str
    size: int
    digest: str

    @classmethod
    def find(cls, tag, assets):
        if not re.fullmatch(r"[vV]?[0-9]+(?:\.[0-9]+){2,3}", tag):
            return
        name = f"DogSC-Setup-{tag.lstrip('vV')}-x64.exe"
        url = f"{WINDOWS_SOURCE}/releases/download/{tag}/{name}"
        for asset in assets if isinstance(assets, list) else ():
            if not isinstance(asset, dict) or asset.get("name") != name:
                continue
            digest = re.fullmatch(r"sha256:([\da-fA-F]{64})", str(asset.get("digest")))
            size = asset.get("size")
            if (digest and type(size) is int and 0 < size < 2**31
                    and asset.get("browser_download_url") == url):
                return cls(name, url, size, digest[1].lower())


class Transfer(QObject):
    progress = Signal(float)
    finished = Signal(str, bool)

    def __init__(self, parent, folder, asset):
        super().__init__(parent)
        self.asset = asset
        folder = Path(folder)
        folder.mkdir(parents=True, exist_ok=True)
        self.target = folder / asset.name
        self.output = QSaveFile(str(self.target), self)
        if not self.output.open(QIODevice.OpenModeFlag.WriteOnly):
            raise OSError(self.output.errorString())
        self.received = 0
        self.cancelled = False
        self.failed = False
        self.digest = hashlib.sha256()

    def start(self, network):
        request = QNetworkRequest(QUrl(self.asset.url))
        request.setTransferTimeout(30000)
        request.setRawHeader(b"User-Agent", b"DogSC")
        self.reply = network.get(request)
        self.reply.setReadBufferSize(1024 * 1024)
        self.reply.readyRead.connect(self.drain)
        self.reply.finished.connect(self.finish)

    def abort(self):
        self.cancelled = True
        self.reply.abort()

    def drain(self):
        while not (self.failed or self.cancelled) and self.reply.bytesAvailable():
            chunk = bytes(self.reply.read(256 * 1024))
            if not chunk:
                break
            self.received += len(chunk)
            if self.received > self.asset.size or self.output.write(chunk) != len(chunk):
                self.failed = True
                if self.reply.isRunning():
                    self.reply.abort()
                return
            self.digest.update(chunk)
        if self.received and not (self.failed or self.cancelled):
            self.progress.emit(self.received / self.asset.size)

    def finish(self):
        self.drain()
        ok = (not self.failed and not self.cancelled
              and self.reply.error() == QNetworkReply.NetworkError.NoError
              and self.received == self.asset.size and self.digest.hexdigest() == self.asset.digest
              and self.output.commit())
        if not ok and self.output.isOpen():
            self.output.cancelWriting()
            # Close and discard the staging file now, even when the event
            # loop exits before the transfer's deferred destruction.
            self.output.commit()
        self.reply.deleteLater()
        self.finished.emit(str(self.target) if ok else "", self.cancelled)
        self.deleteLater()
