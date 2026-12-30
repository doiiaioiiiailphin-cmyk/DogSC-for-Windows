"""Recycle one catalog-owned copy and restore that exact Shell item.

IFileOperation and IFileOperationProgressSink, shobjidl_core.h. We keep
the PIDL returned for the operation in memory, never search the user's bin
and never invoke Explorer's globally scoped 'Undo'. All calls run on the
editor's UI thread. The caller verifies ownership and identity first.
"""

from __future__ import annotations

from contextlib import contextmanager
import ctypes as c
import os
from pathlib import Path
from uuid import UUID

P = c.c_void_p
WORD = c.c_uint32
HR = c.c_int32
WIDE = c.c_wchar_p
PTR = c.POINTER(P)
CLSID_OP = UUID("3AD05575-8857-4850-9277-11B85BDB8E09").bytes_le
IID_OP = UUID("947AAB5F-0A5C-4C13-B4D6-4BF7836FC9F8").bytes_le
IID_ITEM = UUID("43826D1E-E718-42EE-BC55-A1E261C37BFE").bytes_le
IID_SINK = UUID("04B0F1A7-9490-44BC-96E1-4296A31252E2").bytes_le
IID_BASE = UUID("00000000-0000-0000-C000-000000000046").bytes_le
E_ABORT = -2147467260
E_NOINTERFACE = -2147467262
RECYCLE_IF_POSSIBLE = 0x80
RECYCLE_ON_DELETE = 0x00080000
SILENT = 0x0004
NO_CONFIRMATION = 0x0010
NO_ERROR_UI = 0x0400
EARLY_FAILURE = 0x00100000
RENAME_ON_COLLISION = 0x0008


def _valid_pidl(ticket):
    """An absolute ITEMIDLIST contains sized SHITEMIDs and one trailing zero."""
    if not isinstance(ticket, bytes) or not 4 <= len(ticket) <= 1024 * 1024:
        return False
    offset = 0
    while offset + 2 <= len(ticket):
        size = int.from_bytes(ticket[offset : offset + 2], "little")
        if size == 0:
            return offset > 0 and offset + 2 == len(ticket)
        if size < 2:
            return False
        offset += size
    return False


def _check(hr):
    if hr < 0:
        raise OSError(f"IFileOperation HRESULT 0x{hr & 0xFFFFFFFF:08x}")


def _method(obj, index, *parameters):
    vtable = c.cast(obj, c.POINTER(PTR))[0]
    return c.WINFUNCTYPE(HR, P, *parameters)(vtable[index])


def _api(lib, name, ret, *arguments):
    fn = getattr(lib, name)
    fn.argtypes = arguments
    fn.restype = ret
    return fn


class _Shell:
    def __init__(self):
        self.ole = c.WinDLL("ole32")
        sh = c.WinDLL("shell32")
        self.fixed = _api(c.WinDLL("kernel32"), "GetDriveTypeW", WORD, WIDE)
        self.init = _api(self.ole, "CoInitializeEx", HR, P, WORD)
        self.finish = _api(self.ole, "CoUninitialize", None)
        self.free = _api(self.ole, "CoTaskMemFree", None, P)
        self.create = _api(self.ole, "CoCreateInstance", HR, P, P, WORD, P, PTR)
        self.parse = _api(sh, "SHCreateItemFromParsingName", HR, WIDE, P, P, PTR)
        self.pidl = _api(sh, "SHGetIDListFromObject", HR, P, PTR)
        self.length = _api(sh, "ILGetSize", WORD, P)
        self.bind = _api(sh, "SHCreateItemFromIDList", HR, P, P, PTR)

    def absolute_name(self, item):
        name = P()
        _check(_method(item, 5, WORD, PTR)(item, 0x80058000, c.byref(name)))  # SIGDN_FILESYSPATH
        try:
            return Path(c.wstring_at(name))
        finally:
            self.free(name)

    def token(self, item):
        result = P()
        _check(self.pidl(item, c.byref(result)))
        try:
            size = self.length(result)
            if not 2 < size <= 1024 * 1024:
                raise ValueError("Invalid Shell identifier")
            return c.string_at(result, size)
        finally:
            self.free(result)


class _Sink:
    """Strict callbacks for a single file. No fallback permanent deletion."""

    def __init__(self, shell, path, guard, restoring):
        self.shell = shell
        self.path = path
        self.guard = guard
        self.restoring = restoring
        self.ticket = None
        self.moved = False
        self.refs = 1
        # Keep the callback wrappers and their table alive through the
        # operation and the final Release of the Shell object.
        entries = [
            (self.query, P, PTR),
            (self.addref,),
            (self.release,),
            (self.ok,),
            (self.ok, HR),
            (self.reject, WORD, P, WIDE),
            (self.ok, WORD, P, WIDE, HR, P),  # rename
            (self.before_move, WORD, P, P, WIDE),
            (self.after_move, WORD, P, P, WIDE, HR, P),
            (self.reject, WORD, P, P, WIDE),
            (self.ok, WORD, P, P, WIDE, HR, P),  # copy
            (self.before_delete, WORD, P),
            (self.after_delete, WORD, P, HR, P),
            (self.reject, WORD, P, WIDE),
            (self.ok, WORD, P, WIDE, WIDE, WORD, HR, P),  # new
            (self.ok, WORD, WORD),
            (self.ok,),
            (self.ok,),
            (self.ok,),
        ]
        self.callbacks = [c.WINFUNCTYPE(HR, P, *args)(fn) for fn, *args in entries]
        self.table = (P * len(entries))(*(c.cast(fn, P) for fn in self.callbacks))
        self.obj = c.pointer(c.cast(self.table, P))

    def query(self, ctx, iid, output):
        if c.string_at(iid, 16) in (IID_BASE, IID_SINK):
            self.addref(ctx)
            output[0] = ctx
            return 0
        output[0] = None
        return E_NOINTERFACE

    def addref(self, ctx):
        self.refs += 1
        return self.refs

    def release(self, ctx):
        self.refs -= 1
        return self.refs

    def ok(self, *_):
        return 0

    def reject(self, *_):
        return E_ABORT

    def before_delete(self, ctx, flags, item):
        if not self.restoring and flags & RECYCLE_IF_POSSIBLE:
            try:
                if item and self.shell.absolute_name(item) == self.path and self.guard():
                    return 0
            except Exception:
                pass
        return E_ABORT

    def after_delete(self, ctx, flags, item, status, trash):
        try:
            if status >= 0 and trash and not self.restoring:
                self.ticket = self.shell.token(trash)
                return 0
        except Exception:
            pass
        return E_ABORT

    def before_move(self, ctx, flags, item, destination, name):
        try:
            if (
                self.restoring
                and destination
                and self.shell.absolute_name(destination) == self.path.parent
                and name == self.path.name
                and self.guard()
                and not os.path.lexists(self.path)
            ):
                return 0
        except Exception:
            pass
        return E_ABORT

    def after_move(self, ctx, flags, item, destination, name, status, result):
        try:
            if self.restoring and status >= 0 and result and self.shell.absolute_name(result) == self.path:
                self.moved = True
                return 0
        except Exception:
            pass
        return E_ABORT


@contextmanager
def _operation(shell, source, dest=None):
    op, item, folder = P(), P(), P()
    _check(shell.init(None, 2))  # COINIT_APARTMENTTHREADED
    try:
        _check(shell.create(CLSID_OP, None, 1, IID_OP, c.byref(op)))
        flags = SILENT | NO_CONFIRMATION | NO_ERROR_UI | EARLY_FAILURE
        if dest is None:
            flags |= RECYCLE_ON_DELETE
            _check(shell.parse(str(source), None, IID_ITEM, c.byref(item)))
        else:
            flags |= RENAME_ON_COLLISION
            _check(shell.bind(source, IID_ITEM, c.byref(item)))
            _check(shell.parse(str(dest), None, IID_ITEM, c.byref(folder)))
        _check(_method(op, 5, WORD)(op, flags))
        yield op, item, folder
    finally:
        for obj in (folder, item, op):
            if obj.value:
                _method(obj, 2)(obj)
        shell.finish()


def recycle(path, guard):
    """Return the exact Recycle Bin identifier, or None if unavailable."""
    if os.name != "nt" or not guard():
        return None
    shell = _Shell()
    if shell.fixed(path.anchor) != 3:  # DRIVE_FIXED
        return None
    sink = _Sink(shell, path, guard, False)
    with _operation(shell, path) as (op, item, _):
        _check(_method(op, 18, P, P)(op, item, sink.obj))  # DeleteItem
        _check(_method(op, 21)(op))  # PerformOperations
    return sink.ticket


def restore(ticket, path, guard):
    if os.name != "nt" or not _valid_pidl(ticket) or not guard() or os.path.lexists(path):
        return False
    shell = _Shell()
    sink = _Sink(shell, path, guard, True)
    with _operation(shell, ticket, path.parent) as (op, item, folder):
        _check(_method(op, 14, P, P, WIDE, P)(op, item, folder, path.name, sink.obj))  # MoveItem
        _check(_method(op, 21)(op))
    return sink.moved
