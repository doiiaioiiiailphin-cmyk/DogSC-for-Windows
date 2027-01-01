"""Windows editor shortcuts. Primary bindings also drive hints and menus."""
from PySide6.QtGui import QKeySequence

ACTIONS = {
    "play": ("播放或暂停", "Space"),
    "prev": ("上一帧", "Left"),
    "next": ("下一帧", "Right"),
    "split": ("分割片段", "S"),
    "delete": ("删除", "Delete"),
    "trim_left": ("修剪左侧", "Q"),
    "trim_right": ("修剪右侧", "W"),
    "select": ("选择", "A"),
    "cut": ("切割", "B"),
    "hand": ("平移", "H"),
    "snap": ("吸附", "N"),
    "fit": ("显示完整时间线", "F"),
    "marker": ("添加标记", ""),
    "freeze": ("插入定格", "Shift+F"),
    "undo": ("撤销", "Ctrl+Z"),
    "redo": ("重做", "Ctrl+Y"),
    "copy": ("复制", "Ctrl+C"),
    "cut_selection": ("剪切", "Ctrl+X"),
    "prev_five": ("后退 5 帧", "Shift+Left"),
    "next_five": ("前进 5 帧", "Shift+Right"),
    "prev_cut": ("上一个剪辑点", "Up"),
    "next_cut": ("下一个剪辑点", "Down"),
    "focus_preview": ("专注预览", "Ctrl+Shift+F"),
    "paste": ("粘贴", "Ctrl+V"),
    "paste_attrs": ("粘贴属性", "Ctrl+Alt+V"),
    "duplicate": ("制作副本", "Ctrl+D"),
    "all": ("全选", "Ctrl+A"),
    "save": ("保存项目", "Ctrl+S"),
    "save_as": ("另存为…", "Ctrl+Shift+S"),
    "open": ("打开项目…", "Ctrl+O"),
    "import_asset": ("导入素材", "Ctrl+I"),
    "find_asset": ("搜索素材", "Ctrl+F"),
    "sidebar": ("收起", "Ctrl+Alt+L"),
    "import_project": ("导入录制工程", "Ctrl+Alt+I"),
    "export": ("导出", "Ctrl+E"),
    "export_selected": ("导出选中的主片段范围", "Alt+X"),
    "assistant": ("AI 剪辑", "Ctrl+K"),
    "shortcuts": ("快捷键", "Ctrl+/"),
    "fullscreen": ("全屏预览", "F11"),
    "record": ("显示或隐藏录制条", "Ctrl+R"),
    "settings": ("设置", "Ctrl+,"),
    "back": ("返回上一级设置", "Alt+Left"),
    "close": ("关闭剪辑台", "Ctrl+W"),
    "zoom_in": ("放大时间线", "="),
    "zoom_out": ("缩小时间线", "-"),
    "start": ("跳到开头", "Home"),
    "end": ("跳到结尾", "End"),
}

# Compatibility chords never take precedence over an explicit assignment.
EXTRA = {
    "D": "delete", "Del": "delete", "Backspace": "delete",
    "Ctrl+Shift+Z": "redo", "Ctrl+[": "back",
    "Ctrl+Shift+V": "paste_attrs",
    "Ctrl++": "zoom_in", "Ctrl+=": "zoom_in", "Ctrl+Shift++": "zoom_in",
    "Ctrl+Shift+=": "zoom_in", "Ctrl+-": "zoom_out",
}


def portable(seq):
    return QKeySequence(seq).toString(QKeySequence.SequenceFormat.PortableText)


def key_label(seq):
    """Qt's portable names are also Windows legends, except for a few key names."""
    prefix, sep, key = seq.rpartition("+")
    return prefix + sep + {"Del": "Delete", "Return": "Enter", "Ins": "Insert"}.get(key, key)


def bindings(settings):
    primary = {cmd: portable(settings.value("shortcuts/" + cmd, default) if settings else default)
               for cmd, (_, default) in ACTIONS.items()}
    # Alt+Left was assignable before inspector navigation was introduced.
    if primary["back"] == "Alt+Left" and list(primary.values()).count("Alt+Left") > 1:
        primary["back"] = "Ctrl+["
    # Reclaim Ctrl+N, keeping independent overrides and valid exchanges.
    conflicts = {"Ctrl+N"}
    while conflicts:
        restored = set()
        for cmd, seq in primary.items():
            if seq in conflicts and seq != portable(ACTIONS[cmd][1]):
                primary[cmd] = portable(ACTIONS[cmd][1])
                restored.add(primary[cmd])
        conflicts = restored
    return primary


def resolve(primary):
    keys = {seq: cmd for cmd, seq in primary.items() if seq}
    for seq, cmd in EXTRA.items():
        if primary.get(cmd) == portable(ACTIONS[cmd][1]) or seq in ("Del", "Backspace"):
            keys.setdefault(seq, cmd)
    return keys


def hotkeys(settings):
    return resolve(bindings(settings))


def labels(keys):
    """The first matching sequence is the primary, later entries are aliases."""
    result = {}
    for seq, cmd in keys.items():
        result.setdefault(cmd, key_label(seq))
    return result


def label_for(keys, action, fallback=""):
    seq = next((k for k, cmd in keys.items() if cmd == action), fallback)
    return key_label(seq)
