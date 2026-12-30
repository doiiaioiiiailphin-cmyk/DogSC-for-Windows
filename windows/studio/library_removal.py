"""AssetLibrary.remove/undoLastRemoval for the editor's shared favorites."""

from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass, field
import hashlib
import os
from pathlib import Path
import stat

from . import library_recycle, media, storage
from .media_catalog import move_assets


def _identity(path):
    info = path.lstat()
    if (
        not stat.S_ISREG(info.st_mode)
        or info.st_nlink != 1
        or info.st_ino <= 0
        or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
    ):
        return None
    return [info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns]


def register_copy(catalog, path, digest):
    """Only the successful exclusive creation of a new copy grants ownership."""
    proof = _identity(path)
    if proof:
        catalog.setdefault("owned", {})[path.name] = {"identity": proof, "sha256": digest.hex()}


def _direct(root, path):
    folder = root / "Media"
    try:
        return (
            path.parent == folder
            and folder.resolve(strict=True) == folder
            and not (getattr(folder.lstat(), "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT)
        )
    except OSError:
        return False


def _eligible(root, path, proof, *, contents=False):
    if not isinstance(proof, dict) or not _direct(root, path):
        return False
    if path.suffix.lower() not in (media.IMAGE | media.AUDIO | media.MOTION):
        return False
    try:
        identity = _identity(path)
        if not identity or identity != proof.get("identity") or path.resolve(strict=True) != path:
            return False
        if contents:
            with path.open("rb") as f:
                digest = hashlib.file_digest(f, "sha256").hexdigest()
            if digest != proof.get("sha256") or _identity(path) != identity:
                return False
        return True
    except OSError:
        return False


def owned_entry(store, catalog, path):
    file = Path(path)
    return _eligible(store.root, file, catalog.get("owned", {}).get(file.name))


def retained_video(store, catalog, origin):
    """Restore a favorite video from its verified local copy, even if its
    original project has since moved. The original path is never persisted.
    """
    name = catalog.get("sources", {}).get(store._identity(origin))
    if not isinstance(name, str) or Path(name).name != name or ":" in name:
        return None
    if Path(origin).suffix.lower() not in media.VIDEO or Path(name).suffix.lower() not in media.VIDEO:
        return None
    proof = catalog.get("owned", {}).get(name)
    path = store.root / "Media" / name
    try:
        if isinstance(proof, dict) and _direct(store.root, path):
            identity = _identity(path)
            if identity and identity == proof.get("identity"):
                return path
    except OSError:
        pass
    return None


@dataclass
class Removal:
    root: Path
    entries: list[tuple[int, str]]
    folders: dict
    sources: dict
    metadata: dict
    owned: dict
    trashed: dict[str, bytes] = field(default_factory=dict, repr=False)

    def _put_back(self):
        for path, token in tuple(self.trashed.items()):
            file = Path(path)
            proof = self.owned[file.name]
            if os.path.lexists(path):
                # The user may already have restored the item in Explorer.
                if not _eligible(self.root, file, proof, contents=True):
                    raise FileExistsError(path)
            elif not library_recycle.restore(token, file, lambda: _direct(self.root, file)):
                raise OSError(path)
            if not _eligible(self.root, file, proof, contents=True):
                raise OSError(path)
            del self.trashed[path]

    def undo(self, store):
        if store.root != self.root:
            raise ValueError(str(self.root))
        with store.edit() as catalog:
            self._put_back()
            # Merge into the current catalog. Other edits after the removal
            # (including new folder names or new favorites) must survive.
            added = set()
            for index, path in self.entries:
                if path not in catalog["assets"]:
                    catalog["assets"].insert(index, path)
                    added.add(path)
                    if path in self.metadata:
                        catalog.setdefault("asset_info", {})[path] = self.metadata[path]
                    file = Path(path)
                    proof = self.owned.get(file.name)
                    if proof and _eligible(self.root, file, proof):
                        catalog.setdefault("owned", {})[file.name] = proof
            for row in catalog["asset_folders"]:
                for index, path in self.folders.get(row["id"], ()):
                    if path in added:
                        row["assets"].insert(index, path)
            for key, name in self.sources.items():
                catalog.setdefault("sources", {}).setdefault(key, name)


def remove(store, paths, project):
    """Forget favorites, recycling only verified, unreferenced managed copies.

    Original user sources, favorite videos and legacy/unverified entries are
    removed from this list only. Never fall back to a permanent file delete.
    """
    selected = {Path(p) for p in paths}
    if not selected:
        return None
    protected = {Path(path) for path in storage.files_in(project)}
    removal = None
    try:
        with store.edit() as catalog:

            def rows(items):
                return [(i, path) for i, path in enumerate(items) if Path(path) in selected]

            entries = rows(catalog["assets"])
            if not entries:
                return None
            names = {Path(path).name for _, path in entries}
            metadata = catalog.get("asset_info", {})
            folders = {row["id"]: rows(row["assets"]) for row in catalog["asset_folders"]}
            sources = {k: v for k, v in catalog.get("sources", {}).items() if v in names}
            owned = {k: v for k, v in catalog.get("owned", {}).items() if k in names}
            removal = Removal(
                store.root,
                entries,
                folders,
                sources,
                {s: deepcopy(metadata[s]) for _, s in entries if s in metadata},
                owned,
            )
            move_assets(catalog, selected)
            catalog["assets"] = [s for s in catalog["assets"] if Path(s) not in selected]
            for _, path in entries:
                metadata.pop(path, None)
                file = Path(path)
                proof = owned.get(file.name)
                if file in protected or not _eligible(store.root, file, proof, contents=True):
                    continue
                try:
                    token = library_recycle.recycle(file, lambda: _eligible(store.root, file, proof))
                except (OSError, AttributeError):
                    # Unavailable Shell facilities leave the copy untouched.
                    token = None
                if token:
                    removal.trashed[path] = token
                    catalog.get("owned", {}).pop(file.name, None)
        return removal
    except BaseException:
        if removal is not None:
            removal._put_back()
        raise
