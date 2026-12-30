"""One scene per process. Enter before QApplication in both source and frozen builds."""
from __future__ import annotations

import json
import os
import sys

from .document import MAX_HTML_BYTES


def send(**message):
    stream = sys.stdout.buffer
    stream.write(json.dumps(message, ensure_ascii=False, allow_nan=False).encode("utf-8") + b"\n")
    stream.flush()


def main() -> int:
    try:
        payload = json.loads(sys.stdin.buffer.readline(2 * MAX_HTML_BYTES + 4096))
        if len(payload["html"].encode("utf-8")) > MAX_HTML_BYTES:
            raise ValueError("HTML 动效文件超过 64 MB")
        # Do not inherit debugging endpoints, command-line overrides or a parent
        # Qt scale factor. The renderer needs real raster pixels at every DPI.
        for key in ("QTWEBENGINE_DISABLE_SANDBOX", "QTWEBENGINE_REMOTE_DEBUGGING",
                    "QT_SCREEN_SCALE_FACTORS", "QT_DEVICE_PIXEL_RATIO", "QTWEBENGINE_PROCESS_PATH"):
            os.environ.pop(key, None)
        os.environ.update(
            QT_QPA_PLATFORM="offscreen", QT_OPENGL="software", QT_SCALE_FACTOR="1",
            QTWEBENGINE_CHROMIUM_FLAGS=(
                "--disable-gpu --disable-background-networking --disable-component-update "
                "--disable-sync --no-first-run --mute-audio --dns-prefetch-disable "
                "--disable-renderer-backgrounding --disable-background-timer-throttling "
                "--force-webrtc-ip-handling-policy=disable_non_proxied_udp "
                '--host-resolver-rules="MAP * ~NOTFOUND"'
            ),
        )
        from .web import render
        return render(payload, send)
    except Exception as exc:
        send(error=str(exc)[:500])
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
