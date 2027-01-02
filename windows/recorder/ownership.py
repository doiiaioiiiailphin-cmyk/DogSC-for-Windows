"""Bind a discard operation to the package and recording created by this session."""
from __future__ import annotations

from copy import copy
from dataclasses import dataclass, replace
import os
from pathlib import Path
import stat

if os.name == "nt":
    import ctypes as ct
    from ctypes import wintypes as wt

    class _FileIdInfo(ct.Structure):
        _fields_ = [("volume", ct.c_uint64), ("identifier", ct.c_ubyte * 16)]

    class _FileBasicInfo(ct.Structure):
        _fields_ = [("creation", ct.c_int64), ("access", ct.c_int64),
                    ("write", ct.c_int64), ("change", ct.c_int64), ("attributes", wt.DWORD)]

    _kernel = ct.WinDLL("kernel32", use_last_error=True)
    _open = _kernel.CreateFileW
    _open.argtypes = [wt.LPCWSTR, wt.DWORD, wt.DWORD, wt.LPVOID, wt.DWORD, wt.DWORD, wt.HANDLE]
    _open.restype = wt.HANDLE
    _info = _kernel.GetFileInformationByHandleEx
    _info.argtypes = [wt.HANDLE, ct.c_int, wt.LPVOID, wt.DWORD]
    _info.restype = wt.BOOL
    _close = _kernel.CloseHandle
    _close.argtypes = [wt.HANDLE]
    _close.restype = wt.BOOL

    def _identity(path, directory):
        # Only query metadata. Allow the decoder and the owner to keep using the file.
        # BACKUP_SEMANTICS opens directories. OPEN_REPARSE_POINT inspects links in place.
        handle = _open(str(path), 0x80, 7, None, 3, 0x02200000, None)
        if handle is None or handle == wt.HANDLE(-1).value:
            return None
        try:
            attrs, key = _FileBasicInfo(), _FileIdInfo()
            if not _info(handle, 0, ct.byref(attrs), ct.sizeof(attrs)):  # FileBasicInfo
                return None
            if attrs.attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT:
                return None
            if bool(attrs.attributes & stat.FILE_ATTRIBUTE_DIRECTORY) != directory:
                return None
            if not _info(handle, 18, ct.byref(key), ct.sizeof(key)):    # FileIdInfo
                return None
            if key.volume and any(key.identifier):
                return key.volume, bytes(key.identifier), attrs.creation
        finally:
            _close(handle)
else:
    def _identity(path, directory):
        entry = path.lstat()
        expected = stat.S_ISDIR if directory else stat.S_ISREG
        if expected(entry.st_mode) and entry.st_dev and entry.st_ino:
            return entry.st_dev, entry.st_ino, getattr(entry, "st_birthtime_ns", 0)


def _read(path, directory):
    try:
        return _identity(path, directory)
    except (ValueError, OSError):
        return None


def _direct(path):
    try:
        return path.resolve(strict=True) == path
    except (OSError, RuntimeError, ValueError):
        return False


@dataclass(frozen=True, slots=True)
class _Track:
    name: str
    path: Path | None
    directory: tuple | None
    file: tuple | None

    @classmethod
    def bind(cls, name, path, folder):
        directory = folder / ("events" if name == "pointer" else "media")
        if path.parent != directory or not _direct(path):
            return cls(name, None, None, None)
        return cls(name, path, _read(directory, True), _read(path, False))

    def available(self, *, discard=False):
        if not self.path or (discard and not (self.directory and self.file)):
            return False
        if self.directory and _read(self.path.parent, True) != self.directory:
            return False
        return (not self.file or _read(self.path, False) == self.file) and _direct(self.path)


@dataclass(frozen=True, slots=True)
class TakeOwnership:
    folder: Path
    package: tuple | None
    screen: Path | None = None
    media: tuple | None = None
    video: tuple | None = None
    tracks: tuple[_Track, ...] = ()

    @classmethod
    def reserve(cls, folder):
        return cls(folder, _read(folder, True))

    def seal(self, screen):
        # The video may be atomically replaced during finalization. Bind to the
        # finalized file once, before any review or five-second undo window.
        if self.screen is not None or not screen:
            return self
        path = Path(screen)
        if path.parent != self.folder / "media" or (
                self.package and self.package != _read(self.folder, True)):
            return replace(self, screen=path)
        return replace(self, screen=path, media=_read(path.parent, True), video=_read(path, False))

    def seal_result(self, result):
        if self.screen is not None:
            return self
        bound = self.seal(result.screen)
        if not bound.matches(self.folder, result.screen):
            return bound
        # Bind only declared capture outputs, never enumerate neighboring files.
        tracks = tuple(_Track.bind(name, Path(path), self.folder)
                       for name in ("camera", "system_audio", "microphone", "pointer")
                       if (path := getattr(result, name, None)))
        return replace(bound, tracks=tracks)

    def available_result(self, result):
        # A lost or substituted optional input must not replace the valid main
        # recording. Keep the original result so a restored volume can retry.
        available = result
        for track in self.tracks:
            if track.path != getattr(result, track.name, None) or not track.available():
                if available is result:
                    available = copy(result)
                setattr(available, track.name, None)
        return available

    def rename_review(self, result, title):
        """Move a finalized, unsaved take without changing its ownership."""
        if not self.matches(self.folder, result.screen) or not _direct(self.folder):
            raise FileNotFoundError(self.folder)
        if (self.folder / "project.json").exists():
            raise FileExistsError(self.folder / "project.json")
        if not title or Path(title).name != title or title in (".", ".."):
            raise ValueError(title)
        parent = self.folder.parent
        for index in range(1, 10001):
            stem = title if index == 1 else f"{title}-{index}"
            target = parent / (stem + ".dogscproject")
            if target.name == self.folder.name:
                return self, result
            if target != self.folder and os.path.lexists(target):
                continue
            # Preserve the identity checks for every track across the move.
            def rebase(path):
                return target / Path(path).relative_to(self.folder) if path else None
            updated = copy(result)
            for key in ("screen", "camera", "system_audio", "microphone", "pointer"):
                path = getattr(result, key, None)
                if path:
                    setattr(updated, key, rebase(path))
            ticket = replace(self, folder=target, screen=updated.screen,
                             tracks=tuple(replace(t, path=rebase(t.path)) for t in self.tracks))
            try:
                # On Windows rename fails if a competing recording has just
                # reserved the destination. Never use replace() on packages.
                self.folder.rename(target)
            except FileExistsError:
                continue
            return ticket, updated
        raise FileExistsError(parent / (title + ".dogscproject"))

    def matches(self, folder, screen) -> bool | None:
        """Return None when a previously identified item is currently unavailable."""
        if folder != self.folder or not screen or self.screen != Path(screen):
            return False
        if self.screen.parent != self.folder / "media" or self.folder.suffix.lower() != ".dogscproject":
            return False
        for expected, path, directory in ((self.package, self.folder, True),
                                          (self.media, self.screen.parent, True),
                                          (self.video, self.screen, False)):
            if expected:
                observed = _read(path, directory)
                if observed is None:
                    return None
                if observed != expected:
                    return False
        try:
            return self.screen.resolve(strict=True) == self.screen
        except (OSError, RuntimeError, ValueError):
            return None

    def eligible(self, folder, screen):
        """Unknown identities, links and partially saved projects are never discarded."""
        if not (self.package and self.media and self.video and self.matches(folder, screen)):
            return False
        if not all(track.available(discard=True) for track in self.tracks):
            return False
        try:
            (self.folder / "project.json").lstat()
        except FileNotFoundError:
            return True
        except OSError:
            return False
        return False
