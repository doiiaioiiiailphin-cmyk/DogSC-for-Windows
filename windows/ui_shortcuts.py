"""Adapt the read-only upstream localization catalog at load time.

Apply only to catalog entries, never to project content or typed text.
"""
import re

_CHORD = re.compile(r"([⌃⌘⌥⇧]+)(Tab|[A-Z/,\[])?")
_KEYS = {"↩": "Enter", "⌫": "Backspace", "Option-drag": "Alt-drag",
         "Option-click": "Alt-click", "按 Return": "按 Enter",
         "Press Return": "Press Enter", "press Return": "press Enter",
         "Return to skip": "Enter to skip", "回车跳过倒计时": "按 Enter 跳过倒计时",
         "回车完成": "按 Enter 完成", "按回车确认": "按 Enter 确认",
         "空格（裁切）": "Space（裁切）", "（空格）": "（Space）"}


def _chord(match):
    mods, key = match.groups()
    if match[0] in ("⌘⇧Z", "⇧⌘Z"):
        return "Ctrl+Y"
    if match[0] == "⌘[":
        return "Alt+Left"
    parts = [name for symbol, name in (("⌃", "Ctrl"), ("⌘", "Ctrl"), ("⌥", "Alt"), ("⇧", "Shift"))
             if symbol in mods]
    if key:
        parts.append(key)
    return "+".join(parts)


def catalog_text(text):
    text = _CHORD.sub(_chord, text)
    for source, target in _KEYS.items():
        text = text.replace(source, target)
    return text
