"""Project-scoped conversation files compatible with AgentConversationPersistence."""
from __future__ import annotations

from copy import deepcopy
from pathlib import Path, PureWindowsPath
import json
import os
import re
import shutil
import stat

from PySide6.QtCore import QBuffer, QIODevice
from PySide6.QtGui import QImage

from .document import uid
from .jobs import fingerprint
from .storage import safe_child as checked_name, write_json

IMAGES = {".png",".jpg",".jpeg",".heic",".gif",".webp",".tiff",".bmp"}
TEXTS = {".txt",".md",".markdown",".srt",".vtt",".csv",".json"}
LIMIT = 6
_ID = re.compile(r"(?:conversation|[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12})")
_ATTACHMENT = re.compile(r"[0-9a-fA-F]{8}-[^/\\:]+")
_PREVIEW_NAME = re.compile(r"[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}\.png",re.I)
_LINK_TYPES = IMAGES | TEXTS | {".mp4",".mov",".m4v",".webm",".mp3",".wav",".m4a",".flac",".aac"}
_ROLES = {"user","assistant","error","steps","activity","result"}


def safe_child(folder, relative):
    parent = Path(folder).resolve()
    path = Path(checked_name(parent,relative))
    if path != parent / relative:
        raise ValueError("对话文件夹不能使用重定向路径。")
    return path


def _local_file(root, parts, *, missing=False):
    """Check from a trusted local root down, without following directory junctions."""
    path = Path(root)
    if not path.is_absolute() or path.drive.startswith("\\") or not parts:
        return None
    for part in parts:
        if (part in ("",".","..") or part.endswith((" ",".")) or PureWindowsPath(part).is_reserved()
                or any(x in part for x in '/\\:<>|"?*\0') or any(ord(c)<32 for c in part)):
            return None
    try:
        for index,part in enumerate(parts):
            path = path/part
            try:
                info = path.lstat()
            except FileNotFoundError:
                return path.joinpath(*parts[index+1:]) if missing else None
            if (getattr(info,"st_file_attributes",0)&stat.FILE_ATTRIBUTE_REPARSE_POINT
                    or stat.S_ISLNK(info.st_mode)):
                return None
            if index<len(parts)-1:
                if not stat.S_ISDIR(info.st_mode):
                    return None
            elif not stat.S_ISREG(info.st_mode) or info.st_nlink!=1:
                return None
    except (OSError,ValueError):
        return None
    return path


def title(messages):
    return next((item["text"] for item in messages if item.get("role")=="user"),"")


def recorded(message):
    """A live call is activity only. Only completed attempts are part of the history."""
    if message["role"]!="steps":
        return message
    steps = message.get("steps") or []
    finished = [step for step in steps if step.get("phase") not in ("running","cancelled")]
    if not finished:
        return None
    return message if len(finished)==len(steps) else dict(message,steps=finished)


def _valid(messages):
    if not isinstance(messages,list):
        return False
    for row in messages:
        if (not isinstance(row,dict) or not isinstance(row.get("role"),str) or row["role"] not in _ROLES
                or not isinstance(row.get("text"),str) or not isinstance(row.get("id"),str)
                or row.get("turn") is not None and not isinstance(row["turn"],str)):
            return False
        for key in ("steps","changes","attachments"):
            value = row.get(key)
            if value is not None and (not isinstance(value,list) or not all(isinstance(x,dict) for x in value)):
                return False
        if any(not all(isinstance(item.get(key),str) for key in ("kind","name","path"))
               or item["kind"] not in ("image","text") for item in row.get("attachments") or ()):
            return False
    return True


class Threads:
    def __init__(self, editor):
        self.editor = editor
        identity = (editor.doc.data["id"],str(editor.source).casefold())
        self.fallback = safe_child(Path(editor.host.data), "AI/"+fingerprint(identity)[:32])

    def folders(self):
        # Imports leave the Mac project untouched. A new or unsaved project
        # keeps its scratch files until the editor owns a saved Windows package.
        path = getattr(self.editor,"origin",None)
        # History belongs to a particular package even if Save As retained its project ID.
        if path:
            try:
                return [safe_child(Path(path).resolve().parent,"AI")]
            except (OSError, ValueError):
                return [self.fallback]
        roots = [self.fallback]
        source = Path(self.editor.source)
        if source.name=="project.json" and source.parent.suffix.lower()==".dogscproject":
            try:
                roots.append(safe_child(source.resolve().parent,"AI"))
            except (OSError, ValueError):
                pass
        return roots

    def _path(self, ident, root=None):
        if not _ID.fullmatch(ident):
            raise ValueError("无效的对话标识。")
        name = "conversation.json" if ident=="conversation" else f"conversations/{ident}.json"
        return safe_child(root or self.folders()[0],name)

    def _files(self, roots=None):
        entries = {}
        for root in roots if roots is not None else self.folders():
            if not root.is_dir():
                continue
            try:
                directory = safe_child(root,"conversations")
                candidates = [self._path("conversation",root)]
                if directory.is_dir():
                    candidates.extend(directory.glob("*.json"))
            except (OSError,ValueError):
                continue
            for path in candidates:
                try:
                    if (path.stem in entries or not _ID.fullmatch(path.stem)
                            or path.is_symlink() or not path.is_file()
                            or self._path(path.stem,root) != path.resolve()):
                        continue
                    meta = path.stat()
                    if 0 < meta.st_size <= 32 << 20:
                        entries[path.stem] = (meta.st_mtime,path)
                except (OSError, ValueError):
                    continue
        return entries

    @staticmethod
    def _read(path):
        try:
            messages = json.loads(path.read_text(encoding="utf-8"))
            if _valid(messages):
                return messages
        except (OSError,ValueError,TypeError,RecursionError):
            pass
        return []

    def load(self, ident):
        row = self._files().get(ident)
        return self._read(row[1]) if row else []

    def _history(self):
        for ident,(date,path) in sorted(self._files().items(),key=lambda e:-e[1][0]):
            messages = self._read(path)
            if title(messages):
                yield ident,date,messages

    def latest(self):
        entry = next(self._history(),None)
        return (entry[0],entry[2]) if entry else (uid(),[])

    def summaries(self):
        return [(ident,title(messages),date) for ident,date,messages in self._history()]

    def save(self, ident, messages):
        history = [item for message in messages if (item:=recorded(message)) is not None]
        if not history:
            return
        path = self._path(ident)
        path.parent.mkdir(parents=True,exist_ok=True)
        # Keep the latest turns in full and compact old tool traces.
        records = deepcopy(history[-84:])
        for record in records:
            for item in record.get("attachments") or ():
                owned = self.owned(item)
                if owned is not None:
                    item["path"] = str(owned)
        for record in records[:-24]:
            record.pop("detail",None)
            for step in record.get("steps") or ():
                step.pop("images",None)
                step.pop("detail",None)
        write_json(path, records)

    def delete(self, ident):
        roots = self.folders()
        path = self._path(ident,roots[0])
        if len(roots)>1 and ident in self._files(roots[1:]):
            # Shadow a read-only imported conversation with an empty local record.
            path.parent.mkdir(parents=True,exist_ok=True)
            write_json(path,[])
        elif path.is_file() and self._read(path):
            path.unlink()

    def workspace(self, ident):
        if not _ID.fullmatch(ident):
            raise ValueError("无效的对话标识。")
        directory = safe_child(self.folders()[0],f"工作区/{ident}")
        directory.mkdir(parents=True,exist_ok=True)
        return directory

    def preview_file(self, value, *, missing=False):
        """Only an editor-generated PNG from this project's own review/import cache."""
        if not isinstance(value,str) or not value or len(value)>32767 or "\0" in value:
            return None
        path = Path(value)
        if (not path.is_absolute() or path.drive.startswith("\\") or ".." in path.parts
                or not _PREVIEW_NAME.fullmatch(path.name)):
            return None
        cache = Path(self.editor.cache_dir)
        identity = fingerprint(self.editor.doc.data["id"])
        for folder,length in (("reviews",20),("imports",24)):
            parts = (folder,identity[:length],path.name)
            if path == cache.joinpath(*parts):
                return _local_file(cache,parts,missing=missing)
        return None

    def message_file(self, ident, value, *, missing=False):
        """Resolve a clicked, decoded Markdown path. Reading a reply creates no workspace."""
        if not isinstance(ident,str) or not _ID.fullmatch(ident) or not isinstance(value,str):
            return None
        if not value or len(value)>32767 or "\0" in value or value.startswith(("~","\\","//")):
            return None
        path = Path(value)
        if (path.drive.startswith("\\") or ".." in path.parts or path.suffix.lower() not in _LINK_TYPES
                or path.anchor and not path.is_absolute()):
            return None
        if path.is_absolute():
            preview = self.preview_file(value,missing=missing)
            if preview:
                return preview
        absent = None
        for root in self.folders():
            workspace = root/"工作区"/ident
            if path.is_absolute() and not path.is_relative_to(workspace):
                continue
            relative = path.relative_to(workspace) if path.is_absolute() else path
            parts = ("工作区",ident,*relative.parts)
            result = _local_file(root,parts)
            if result:
                return result
            if missing and absent is None:
                absent = _local_file(root,parts,missing=True)
        return absent

    def attach(self, ident, value):
        if isinstance(value,QImage):
            if value.isNull():
                return None
            name = "pasted.png"
            output = QBuffer()
            output.open(QIODevice.OpenModeFlag.WriteOnly)
            if not value.save(output,"PNG"):
                return None
            data = bytes(output.data())
            original = None
        else:
            original = Path(value)
            if (not original.is_absolute() or original.drive.startswith("\\") or original.is_reserved()
                    or original.suffix.lower() not in IMAGES|TEXTS or not original.is_file()):
                return None
            original = original.resolve(strict=True)
            if original.drive.startswith("\\") or original.suffix.lower() not in IMAGES|TEXTS:
                return None
            name = original.name
        kind = "text" if Path(name).suffix.lower() in TEXTS else "image"
        identifier = uid()
        path = safe_child(self.workspace(ident),f"attachments/{identifier[:8]}-{name}")
        path.parent.mkdir(parents=True,exist_ok=True)
        with path.open("xb") as file:
            if original:
                with original.open("rb") as source:
                    shutil.copyfileobj(source,file)
            else:
                file.write(data)
        attachment = dict(id=identifier, kind=kind, path=str(path), name=name, byteSize=path.stat().st_size)
        if kind=="text":
            with path.open("rb") as f:
                attachment["lineCount"] = 1+sum(chunk.count(b"\n") for chunk in iter(lambda:f.read(65536),b""))
        return attachment

    def owned(self, attachment, roots=None, *, missing=False):
        """A restored transcript never grants access to arbitrary absolute paths."""
        # Only the generated suffix is portable. Never resolve an old Mac or device path.
        path = PureWindowsPath(str(attachment.get("path","")))
        formats = IMAGES if attachment.get("kind")=="image" else TEXTS
        if (path.drive.startswith("\\") or path.parent.name!="attachments"
                or not _ATTACHMENT.fullmatch(path.name) or path.parent.parent.parent.name!="工作区"
                or not _ID.fullmatch(path.parent.parent.name) or path.suffix.lower() not in formats):
            return None
        absent = None
        parts = ("工作区",path.parent.parent.name,"attachments",path.name)
        for root in roots if roots is not None else self.folders():
            resolved = _local_file(root,parts)
            if resolved:
                return resolved
            if missing and absent is None:
                absent = _local_file(root,parts,missing=True)
        return absent

    def copy_for_save(self, pending=()):
        """Capture current roots on the GUI thread. Stage validated files on the save worker."""
        roots = self.folders()
        if not any(root.is_dir() for root in roots):
            return None
        pending = deepcopy(list(pending))

        def stage(temporary, destination, cancel):
            out = safe_child(temporary,"AI")
            copied = set()

            def transfer(item):
                source = self.owned(item,roots)
                if source is None:
                    return None
                relative = f"工作区/{source.parent.parent.name}/attachments/{source.name}"
                path = safe_child(out,relative)
                if path not in copied:
                    path.parent.mkdir(parents=True,exist_ok=True)
                    with source.open("rb") as file, path.open("xb") as target:
                        while True:
                            if cancel():
                                raise InterruptedError("已取消保存。")
                            buf = file.read(1<<20)
                            if not buf:
                                break
                            target.write(buf)
                    copied.add(path)
                return str(destination/"AI"/relative)

            for ident,(stamp,path) in self._files(roots).items():
                if cancel():
                    raise InterruptedError("已取消保存。")
                records = self._read(path)
                if not records:
                    continue
                for message in records:
                    if message.get("attachments"):
                        message["attachments"] = [
                            {**item,"path":new_path} for item in message["attachments"]
                            if (new_path:=transfer(item)) is not None]
                    for step in message.get("steps") or ():
                        # A transcript cannot authorize a copy of an arbitrary image path.
                        step.pop("images",None)
                dest = self._path(ident,out)
                dest.parent.mkdir(parents=True,exist_ok=True)
                write_json(dest,records)
                os.utime(dest,(stamp,stamp))
            for item in pending:
                transfer(item)
        return stage

