"""Entry point used by the portable GUI, stdio bridge and motion helper."""

import ctypes
import io
import multiprocessing
import os
import sys


def attach_pipes():
    if os.name != "nt":
        return
    import msvcrt
    from ctypes import wintypes

    get_handle = ctypes.windll.kernel32.GetStdHandle
    get_handle.argtypes = [wintypes.DWORD]
    get_handle.restype = wintypes.HANDLE
    for field, code, read in [("stdin", -10, True), ("stdout", -11, False), ("stderr", -12, False)]:
        if getattr(sys, field, None) is not None:
            continue
        handle = get_handle(code)
        mode = "rb" if read else "wb"
        if handle and handle != wintypes.HANDLE(-1).value:
            flags = (os.O_RDONLY if read else os.O_WRONLY) | os.O_BINARY
            raw = os.fdopen(msvcrt.open_osfhandle(handle, flags), mode)
        else:
            raw = open(os.devnull, mode)
        setattr(sys, field, io.TextIOWrapper(raw, encoding="utf-8", errors="replace", line_buffering=True))


def run():
    multiprocessing.freeze_support()
    if sys.argv[1:] == ["--motion-worker"]:
        attach_pipes()
        from motion.worker import main

        return main()
    if "--mcp" in sys.argv[1:]:
        attach_pipes()
    if sys.argv[1:] in (["--self-test"], ["--test-window"]):
        from studio.diagnostics import verify

        return verify(native=sys.argv[1] == "--test-window")
    from app import main

    return main()


if __name__ == "__main__":
    raise SystemExit(run())
