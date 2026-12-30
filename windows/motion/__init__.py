"""DogSC HTML motion import, revision and pre-rendering."""
from __future__ import annotations

from pathlib import Path
import re

from .document import MotionDocument, read_local, title_document
from .render import inspect_motion, prepare_project_motion, preview_motion, render_motion, revise_motion

__all__ = ["MotionDocument", "edit_motion", "preview_motion", "render_motion", "title_document",
           "inspect_motion", "revise_motion", "prepare_project_motion"]


def _change_field(parent, fields, title, en):
    from PySide6.QtGui import QColor
    from PySide6.QtWidgets import QColorDialog, QInputDialog

    keys = list(fields)
    key = keys[0]
    if len(keys) > 1:
        key, ok = QInputDialog.getItem(parent, title, "", keys, editable=False)
        if not ok:
            return None
    old = fields[key]
    # Use a window title for authored field names, never an auto-rich-text label.
    if isinstance(old, bool):
        choices = ["Off", "On"] if en else ["关闭", "开启"]
        value, ok = QInputDialog.getItem(parent, key, "", choices, int(old), False)
        value = value == choices[1]
    elif isinstance(old, (int, float)):
        value, ok = QInputDialog.getDouble(parent, key, "", old, -1e12, 1e12, 6)
        if isinstance(old, int) and value.is_integer():
            value = int(value)
    elif re.fullmatch(r"#(?:[0-9a-fA-F]{3}|[0-9a-fA-F]{6}|[0-9a-fA-F]{8})", old):
        # HTML's eight hex digits are RRGGBBAA. QColor accepts AARRGGBB.
        color = QColor(old[:7])
        options = QColorDialog.ColorDialogOption(0)
        if len(old) == 9:
            color.setAlpha(int(old[-2:], 16))
            options = QColorDialog.ColorDialogOption.ShowAlphaChannel
        chosen = QColorDialog.getColor(color, parent, key, options)
        if not chosen.isValid():
            return None
        value, ok = chosen.name().upper(), True
        if len(old) == 9:
            value += f"{chosen.alpha():02X}"
    elif "\n" in old:
        value, ok = QInputDialog.getMultiLineText(parent, key, "", old)
    else:
        value, ok = QInputDialog.getText(parent, key, "", text=old)
    return {key: value} if ok else None


def edit_motion(parent, project: dict, settings, resources: Path, cache_dir: Path, *,
                item: dict | None = None, source: Path | None = None) -> dict | None:
    """Use the editor's existing actions, standard input dialogs and cancellable job."""
    from PySide6.QtWidgets import QInputDialog
    from studio.dialogs import Progress

    en = settings.value("ui/language", "zh") == "en"
    render_title = "Pre-render" if en else "预渲染"
    values = None
    if source is not None:
        document = Path(source)
    elif item is not None:
        path = item.get("html_path") or item.get("source_html")
        if not path:
            raise ValueError("Missing HTML motion source" if en else "缺少 HTML 动效源文件")
        document = Path(path)
        title = "Edit motion" if en else "编辑动效"
        fields = item.get("properties")
        if not fields:
            text = Progress.run(parent, title, lambda progress, cancel: read_local(document))
            if text is None:
                return None
            document = MotionDocument.parse(text)
            fields = document.fields
        if fields:
            values = _change_field(parent, fields, title, en)
            if values is None:
                return None
        else:
            document, ok = QInputDialog.getMultiLineText(parent, title, "", text)
            if not ok:
                return None
    else:
        text, ok = QInputDialog.getText(parent, "New motion" if en else "新建动效",
                                       "Title" if en else "标题", text=project.get("title") or "DogSC")
        if not ok or not text.strip():
            return None
        document = title_document(text, en)

    def render(progress, cancel):
        prepared = document
        if source is not None:
            # Explicit file-picker/drop imports may resolve local neighbors.
            # A template from an existing project stays offline and self-contained.
            from .local_assets import bundle
            bundled = bundle(document,cancel)
            if bundled is not None:
                prepared = MotionDocument.parse(bundled.decode("utf-8"))
        effect = render_motion(project, resources, cache_dir, prepared, values=values, item=item,
                               progress=progress, cancel=cancel)
        if source is not None:
            effect["html_name"] = Path(source).name
        elif item is None:
            effect["html_name"] = ("Title" if en else "标题") + ".html"
        return effect

    return Progress.run(parent, render_title, render)
