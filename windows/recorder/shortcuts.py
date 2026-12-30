"""Register explicit recorder commands only. No keyboard hook or typed-text capture."""
from __future__ import annotations

import ctypes
import sys
from ctypes import wintypes

from PySide6.QtCore import QAbstractNativeEventFilter, QCoreApplication, QTimer, Qt
from PySide6.QtGui import QGuiApplication, QKeySequence

from .state import DEFAULTS

ACTIONS = ("start", "stop", "pause", "marker")
WM_HOTKEY = 0x0312
MOD_NOREPEAT = 0x4000
BASE_ID = 0x5420


def hotkey_parts(text):
    """Return Win32 modifiers and virtual key for one supported chord."""
    seq = QKeySequence.fromString(text, QKeySequence.SequenceFormat.PortableText)
    if seq.count() != 1: return None
    combo = seq[0]
    key = int(combo.key())
    m = combo.keyboardModifiers()
    mods = int(bool(m & Qt.KeyboardModifier.AltModifier))
    mods |= 2 * int(bool(m & Qt.KeyboardModifier.ControlModifier))
    mods |= 4 * int(bool(m & Qt.KeyboardModifier.ShiftModifier))
    if m & Qt.KeyboardModifier.MetaModifier:
        return None
    if int(Qt.Key.Key_F1) <= key <= int(Qt.Key.Key_F24):
        vk = 0x70 + key - int(Qt.Key.Key_F1)
    elif 0x30 <= key <= 0x39 or 0x41 <= key <= 0x5A:
        if not mods & 3: return None
        vk = key
    else:
        return None
    return mods | MOD_NOREPEAT, vk


class HotKeys(QAbstractNativeEventFilter):
    def __init__(self, shell):
        super().__init__()
        self.shell = shell
        self.active = {}
        self._bindings = {}
        self.errors = {}
        self.marker_fallback = ""
        self.live = False
        self.installed = False
        self.available = sys.platform == "win32" and QGuiApplication.platformName() == "windows"
        if self.available:
            self.user = ctypes.WinDLL("user32", use_last_error=True)
            self.user.RegisterHotKey.argtypes = (wintypes.HWND, ctypes.c_int, wintypes.UINT, wintypes.UINT)
            self.user.RegisterHotKey.restype = wintypes.BOOL
            self.user.UnregisterHotKey.argtypes = (wintypes.HWND, ctypes.c_int)
            self.user.UnregisterHotKey.restype = wintypes.BOOL

    def shortcut(self, action):
        if action == "marker" and self.marker_fallback:
            return self.marker_fallback
        return self.shell.prefs.get("key/"+action)

    def _register(self, action, text):
        if not text:
            return ""
        t = self.shell.t
        parts = hotkey_parts(text)
        if not parts:
            return t("请选择组合键或功能键。", "Choose a modified key or a function key.")
        key = QKeySequence(text).toString()
        if key in ("Ctrl+Q", "Ctrl+0") or key in getattr(self.shell,"editor_shortcuts",dict)():
            return t("快捷键已被占用", "Shortcut in use") + " (1409)"
        if not self.available: return ""
        ident = BASE_ID + ACTIONS.index(action)
        if not self.user.RegisterHotKey(None, ident, *parts):
            err = ctypes.get_last_error()
            return (t("快捷键已被占用", "Shortcut in use") if err == 1409 else
                    t("无法注册快捷键", "Could not register shortcut")) + f" ({err})"
        self.active[ident] = action
        self._bindings[ident] = (parts[0] & ~MOD_NOREPEAT, parts[1])
        return ""

    def _unregister(self, action):
        ident = BASE_ID + ACTIONS.index(action)
        self._bindings.pop(ident, None)
        if self.active.pop(ident, None) and self.available:
            self.user.UnregisterHotKey(None, ident)

    def _register_marker_alternative(self, used):
        for alternate in ("Ctrl+Shift+F8", "Ctrl+Alt+Shift+M"):
            if alternate not in used and not self._register("marker", alternate):
                return alternate
        return ""

    def restore_defaults(self):
        """Keep all explicit choices intact until the reset can succeed."""
        errors = []
        defaults = {action: DEFAULTS["key/"+action] for action in ACTIONS}
        for action in ACTIONS:
            self._unregister(action)
        try:
            for action, value in defaults.items():
                message = self._register(action, value)
                if (action == "marker" and "1409" in message and
                        self._register_marker_alternative(defaults.values())):
                    continue
                if message:
                    errors.append(message)
            if not errors:
                for action in ACTIONS:
                    # A missing key denotes a factory binding. An empty value
                    # is an explicit opt-out and must never cause fallback.
                    self.shell.settings.remove("recorder/key/"+action)
        finally:
            self.set_live(self.live)
        return errors

    def set_live(self, is_live):
        if self.available and not self.installed:
            QCoreApplication.instance().installNativeEventFilter(self)
            self.installed = True
        self.live = bool(is_live)
        self.errors.clear()
        self.marker_fallback = ""
        for action in ACTIONS:
            self._unregister(action)
        for action in ACTIONS:
            if (action == "start") == self.live: continue
            shortcut = self.shortcut(action)
            if not shortcut:
                continue
            message = self._register(action, shortcut)
            if (message and action == "marker" and "1409" in message and
                    not self.shell.settings.contains("recorder/key/marker")):
                # The macOS binding is often owned by Windows GPU utilities.
                # Substitute only an uncustomized default during this recording.
                used = {self.shortcut(name) for name in ACTIONS if name != action}
                self.marker_fallback = self._register_marker_alternative(used)
                if self.marker_fallback:
                    message = ""
            if message:
                self.errors[action] = message

    def change(self, action, text):
        text = text.strip()
        chord = hotkey_parts(text) if text else None
        if chord and any(hotkey_parts(self.shortcut(k)) == chord for k in ACTIONS if k != action):
            return self.shell.t("此组合已用于另一项录制操作。", "Another recorder command uses this shortcut.")
        old = self.shortcut(action)
        self._unregister(action)
        error = self._register(action, text)
        if error:
            if (action == "start") != self.live:
                self._register(action, old)
            return error
        if (action == "start") == self.live:
            self._unregister(action)
        self.errors.pop(action, None)
        self.shell.prefs.set("key/"+action, text)
        return ""

    def close(self):
        if self.installed:
            QCoreApplication.instance().removeNativeEventFilter(self)
            self.installed = False
        for command in ACTIONS:
            self._unregister(command)

    def nativeEventFilter(self, event_type, message):
        if bytes(event_type) in (b"windows_dispatcher_MSG", b"windows_generic_MSG"):
            msg = wintypes.MSG.from_address(int(message))
            if msg.message == WM_HOTKEY:
                ident = int(msg.wParam)
                binding = self._bindings.get(ident)
                parts = (msg.lParam & 0xffff & ~MOD_NOREPEAT, (msg.lParam >> 16) & 0xffff)
                if binding and parts == binding:
                    # A delayed event must not operate the next take, even if
                    # it has registered the same chord under the same Win32 ID.
                    def dispatch():
                        if self._bindings.get(ident) is binding:
                            self.shell.hotkey(self.active[ident])
                    QTimer.singleShot(0, dispatch)
                    return True, 0
        return False, 0
