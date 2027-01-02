"""Timeline menus from EditorTimelinePrimaryEditing, EditorTimelineOverlayTracks,
EditorEffectTransfer and NativeEditorTimelineScrollView in DogSC v0.4.3.
"""
from __future__ import annotations
from copy import deepcopy

from .document import finish, track, timecode, can_ripple, frame_time
from .timeline_transfer import copy_to_overlay, organize_tracks, overlay_speed, primary_rate
from .theme import ink, tr

_VISUAL = ("image","video","motion","text")


def command_target(editor,selected):
    """Highest-priority removable target, shared by shortcuts and buttons."""
    single=selected[0] if len(selected)==1 else {}
    if single.get("type")=="marker":return "marker"
    lane=getattr(getattr(editor,"timeline",None),"sync_lane",None)
    if lane and lane.selected_anchor():return "camera_sync"
    motion=getattr(editor,"motion_editor",None)
    if motion and motion.selected and motion.item():return "element"
    if single.get("type")=="key":return "key"
    if len(selected)>1:return "group"
    if selected:return "clip"


def toolbar_help(editor):
    """EditorTimelineLayout.timelineSegment, including remapped key names."""
    from .keymap import labels
    bindings=labels(editor._shortcuts)
    select=bindings.get("select","A")
    def describe(key,label,template,ident="",*values):
        b=editor.buttons[key]
        if ident:b.setProperty("accessibilityIdentifier","editor.timeline."+ident)
        b.setAccessibleName(tr(label))
        text=tr(template)
        for value in values:text=text.replace("%@",value,1)
        b.setToolTip(text)
    describe("select","选择","选择（%@）：点选、拖动移动、拖两端修剪","tool.select",select)
    describe("cut","切割","切割（%@）：点哪切哪，可以连续切，按 %@ 或 Esc 回到选择","tool.cut",bindings.get("cut","B"),select)
    describe("hand","平移","平移（%@） · 拖动查看其他位置，按 %@ 或 Esc 回到选择","tool.hand",bindings.get("hand","H"),select)
    describe("undo","撤销","撤销（Ctrl+Z）")
    describe("redo","重做","重做（Ctrl+Y）")
    for action,default in (("undo","Ctrl+Z"),("redo","Ctrl+Y")):
        button=editor.buttons[action]
        button.setToolTip(button.toolTip().replace(default,bindings.get(action,default)))
    describe("thumb","画面","片段显示画面缩略图与波形","display.film")
    describe("wave","波形","片段显示放大的音频波形","display.waveform")
    describe("voice","录制旁白","从播放头录制旁白","voiceover")
    describe("fit","显示完整时间线","显示完整时间线（%@）","zoom-to-fit",bindings.get("fit","F"))
    describe("shortcuts","键盘快捷键","键盘快捷键","keyboard")
    editor.zoom.setToolTip(tr("向左显示更多内容，向右放大查看细节")+" · "+tr("双击显示完整时间线"))
    editor.buttons["snap"].setAccessibleName(tr("时间线吸附"))
    editor.buttons["snap"].setToolTip((tr("吸附到播放头、片段边缘和字幕起止。拖动中按住 Alt 或 Ctrl 可临时关闭。")
        if editor.timeline.snapping else tr("吸附已关闭，点击开启"))+
        "  "+bindings.get("snap","N"))
    if editor.timeline.hover_enabled:
        describe("hover","时间线悬浮预览","扫视已开启。指针只预览画面，%@、%@、%@ 在播放头处剪辑",
                 "hover-preview-toggle",bindings.get("split","S"),bindings.get("trim_left","Q"),bindings.get("trim_right","W"))
    else:
        describe("hover","时间线悬浮预览","扫视：开启后指针扫过时间线即在画布显示该帧","hover-preview-toggle")
    for key in ("snap","hover"):
        b=editor.buttons[key]
        b.setAccessibleDescription(tr("开关状态 · 开启" if b.isChecked() else "开关状态 · 关闭").removeprefix("开关状态 · "))


def sync_tools(editor):
    """EditorTimelineZoomTransport commandTarget and EditorTimelineLayout help."""
    buttons=editor.buttons
    state=(id(editor._shortcuts),editor.timeline.snapping,editor.timeline.hover_enabled)
    if state!=getattr(editor,"_toolbar_help_state",None):
        editor._toolbar_help_state=state
        toolbar_help(editor)
    doc=editor.doc
    selected=doc.selected()
    item=selected[0] if len(selected)==1 else None
    kind=item.get("type","screen") if item else None
    if kind=="key" and not editor.timeline.keys_expanded:
        editor.timeline.set_keys_expanded(True)
    from .keymap import labels
    shortcuts=labels(editor._shortcuts)
    names={"zoom":"缩放动画","tilt":"屏幕 3D","camera_motion":"摄像运动","screen_effects":"画面效果",
           "image":"贴图","text":"贴图","motion":"动效","audio":"音频","subtitle":"字幕",
           "video":"视频","blur":"柔化","spotlight":"突出"}
    focus=doc.selection_focus(selected)
    split_kind=focus.get("type","screen") if focus else None
    if split_kind=="key":
        split,help_text="分割按键提示","在播放头处分割按键提示（%@）"
    elif split_kind in names:
        split="分割选中的"+names[split_kind]
        help_text="在播放头处"+split+"（%@）"
    else:
        split="在播放头处分割主片段"
        help_text=split+"（%@）；按住 Alt 点击片段可直接切开"
    buttons["split"].setAccessibleName(tr(split))
    buttons["split"].setToolTip(tr(help_text).replace("%@",shortcuts.get("split","S")))
    buttons["split"].setEnabled(doc.split_target() is not None)
    target=command_target(editor,selected)
    removable=bool(selected)
    duplicate=target in ("group","clip")
    if target=="marker":
        delete="删除录制标记"
    elif target=="camera_sync":
        delete="删除选中的摄像头同步点"
        removable=True
    elif target=="element":
        delete="隐藏动效元素"
        motion=editor.motion_editor
        removable=not motion.busy and motion.active(item)
    elif target=="key":
        delete="移除此处按键"
    elif target=="group":
        delete="删除所选"
    elif kind=="screen":
        delete="删除选中的主片段"
    elif kind in names:
        delete="删除选中的"+names[kind]
    else:
        delete="删除当前时间线选中项"
    buttons["delete"].setProperty("accessibilityIdentifier","editor.timeline.primary.delete")
    buttons["delete"].setAccessibleName(tr(delete))
    primary = shortcuts.get("delete","Delete")
    other = "D" if primary == "Delete" else "Del"
    if editor._shortcuts.get(other) == "delete":
        primary += (" or " if ink.language=="en" else " 或 ") + ("Delete" if other=="Del" else "D")
    buttons["delete"].setToolTip(tr(delete) + (f" ({primary})" if ink.language=="en" else f"（{primary}）"))
    buttons["delete"].setEnabled(removable)
    buttons["duplicate"].setAccessibleName(tr("制作副本"))
    buttons["duplicate"].setToolTip(tr("在所选片段后制作副本（%@）").replace("%@",shortcuts.get("duplicate","Ctrl+D")))
    buttons["duplicate"].setEnabled(duplicate)
    buttons["freeze"].setAccessibleName(tr("定格"))


def handle_removal(editor,cmd):
    doc=editor.doc
    target=command_target(editor,doc.selected())
    if doc._gesture is not None or getattr(getattr(editor,"timeline",None),"drag",None):
        return True
    if cmd!="delete":
        return target not in ("group","clip")
    if target=="camera_sync":
        from .camera_layout import adjust_sync
        lane=editor.timeline.sync_lane
        adjust_sync(doc,"delete",anchor=lane.selected_anchor())
        lane.select(None)
        return True
    if target=="element":
        editor.motion_editor.hide_selected()
        return True
    return False


def arrange(doc, item, direction):
    if doc.locked(item):
        return
    if item.get("type")=="audio":
        with doc.edit("调整音轨"):
            item["lane"] = max(0,item.get("lane",0)+direction)
            if doc.locked(item):
                raise ValueError(tr("此轨道已锁定。"))
        return
    items = [e for e in doc.data["effects"] if e.get("type") in _VISUAL]
    order = sorted({e.get("layer",0) for e in items})
    number = order.index(item.get("layer",0))
    target = {"front":len(order)-1, "back":0,
              "forward":min(len(order)-1,number+1), "backward":max(0,number-1)}[direction]
    with doc.edit("调整层级"):
        proposed={e["id"]:e.get("layer",0)*2 for e in items}
        proposed[item["id"]]=order[target]*2+(1 if direction in ("forward","front") else -1)
        levels={level:i for i,level in enumerate(sorted(set(proposed.values())))}
        for entry in items:
            number=levels[proposed[entry["id"]]]
            if number==entry.get("layer",0):
                continue
            if doc.locked(entry) or doc.locked(entry|{"layer":number}):
                raise ValueError(tr("此轨道已锁定。"))
            entry["layer"]=number


def primary_speed(doc,item,rate):
    if doc.locked(item) or not item.get("speed",1) or rate<=0:
        return
    if track(item)=="screen":
        primary_rate(doc,item,rate)
    elif item.get("type")=="video":
        overlay_speed(doc,item,rate)


def _speed(doc,item,finished=None):
    current = item.get("speed",1.)
    primary = track(item)=="screen"
    values = ([] if primary else [.25,.5,.8])+[1.,1.5,2.,4.,8.,12.,20.,50.,100.]
    if current>0 and not any(abs(current-v)<1e-4 for v in values):
        values = sorted([*values,current])
    def set_rate(rate):
        primary_speed(doc,item,rate)
        # The native primary retime replaces the clip graph. Rebind the
        # inspector even when the replacement retained the same occurrence ID.
        if finished:
            finished()
    options = [(f"{v:g}×",(lambda r=v:set_rate(r)) if current and not doc.locked(item) else None,
                None,abs(current-v)<1e-4) for v in values]
    if primary:
        options.extend([None,("按住 Control 拖右端自由变速",None)])
    return "片段速度",options


def _copy_overlay(editor,item):
    entry=copy_to_overlay(editor.doc,item,getattr(editor,"settings",None))
    if entry:
        editor.timeline.folded.discard("layers")
        editor.timeline._all_layers=True
        editor.changed_selection()


def junction(doc,left,right):
    """Resolve a cut on the source clock, including an outer trim.

    See ProjectTimelineEditing.restorePrimary*Gap. Restore creates a normal
    speed segment with the previous clip's style; the two neighbors keep
    their own trims, rates, and audio overrides.
    """
    owner=left or right
    if not owner or doc.locked(owner) or not owner.get("path") or not owner.get("speed",1.):
        return None
    both=left is not None and right is not None
    if both and any(left.get(k)!=right.get(k) for k in ("path","source_id","inserted_id")):
        return None
    first=(left.get("in",0.)+left["duration"]*left.get("speed",1.)) if left else 0.
    last=right.get("in",0.) if right else owner.get("source_duration") or first
    gap=last-first
    if gap>1/120000 and not owner.get("inserted_id"):
        def restore():
            clip=deepcopy(owner)
            clip.update(duration=gap,speed=1.)
            clip["in"]=first
            doc.insert([clip],finish(left) if left else 0.)
        return gap,restore
    if both and abs(gap)<=1/120000:
        keys=("speed","camera","microphone","system_audio","crop","style","muted","volume",
              "audio_group","audio_parts","soundtrack","sync","offsets")
        if all(left.get(k)==right.get(k) for k in keys):
            return 0.,lambda:doc.merge(left)
    return None


def _join(doc,item):
    clips=doc.data["clips"]
    index=clips.index(item)
    commands=[]
    for before in (True,False):
        left=index-1 if before else index
        a=clips[left] if left>=0 else None
        b=clips[left+1] if left+1<len(clips) else None
        plan=junction(doc,a,b)
        if not plan:
            continue
        gap,command=plan
        if gap>0:
            if a and b:
                title="还原前侧剪切缺口（已剪 %@）" if before else "还原后侧剪切缺口（已剪 %@）"
            else:
                title="还原开头剪辑（已剪 %@）" if before else "还原结尾剪辑（已剪 %@）"
            label=tr(title).replace("%@",timecode(gap))
        else:
            label="合并与前一片段" if before else "合并与后一片段"
        commands.append((label,command))
    return commands


def _preview(editor,targets,marker=False):
    from .preview_jobs import allowed, frames, requested, subtract
    intervals = requested(targets)
    if not intervals:
        return []
    if getattr(editor,"_preparing",None):
        return [("取消预渲染",lambda:editor.invoke("cancel_cache"))]
    if not allowed(editor):
        return []
    missing = subtract(intervals,frames(editor.timeline.cache_ranges))
    items = []
    if missing:
        title = "预渲染标记范围" if marker else "预渲染所选范围" if len(targets)>1 else "预渲染此片段"
        items.append((title,lambda:editor.invoke("prepare",targets=targets)))
    if missing != intervals:
        items.append(("清除预渲染",lambda:editor.invoke("clear_preview",targets=targets)))
    return items


def _audio(editor,item):
    doc = editor.doc
    if item.get("audio_group") or (item.get("video_origin") or {}).get("group"):
        return [("重新关联到原视频",None if doc.locked(item) else lambda:editor.invoke("join_audio",targets=[item]))]
    if track(item)=="screen" or item.get("type")=="video":
        active = (item.get("system_audio") or item.get("microphone") or item.get("audio_parts") or
                  (item.get("path") and item.get("has_audio",True)))
        enabled = active and item.get("speed",1.) and not doc.locked(item)
        return [("分离音频",(lambda:editor.invoke("split_audio",targets=[item])) if enabled else None)]
    return []


def _attributes(editor,targets):
    payload = editor.clipboard or {}
    copied = payload.get("clips",[]) + payload.get("items",[])
    hint = None
    matching = []
    if not copied:
        hint = "请先复制一个片段"
    elif len(copied)>1:
        hint = "请只复制一个源片段"
    elif not payload.get("groups"):
        hint = "没有可粘贴的属性"
    elif not targets:
        hint = "请选择要应用属性的片段"
    else:
        from .clip_attributes import eligible
        matching = eligible(editor.doc,payload,targets)
        if not matching:
            hint = "请选择同类片段"
    if hint:
        label = tr("粘贴属性（%@）").replace("%@",tr(hint))
    elif len(matching)>1:
        label = tr("粘贴属性到 %d 个片段").replace("%d",str(len(matching)))
    else:
        label = tr("粘贴属性")
    return label,matching


def _clipboard(editor,targets,t):
    from .clip_placement import place_in_editor
    d = editor.doc
    copy = lambda:editor.invoke("copy",targets=targets)
    duplicate = lambda:editor.invoke("duplicate",targets=targets)
    paste = lambda:place_in_editor(editor,editor.clipboard,t)
    label,matching = _attributes(editor,targets)
    commands = [("复制片段",copy),("制作副本",duplicate if any(not d.locked(e) for e in targets) else None),
                ("粘贴片段",paste if editor.clipboard else None),
                (label,(lambda:editor.invoke("paste_attrs",targets=matching)) if matching else None)]
    if matching and track(matching[0])=="screen":
        choices = editor.attribute_options(matching)
        if choices:
            commands.append(("仅粘贴",choices))
    preview = _preview(editor,targets)
    if preview:
        commands.extend([None,*preview])
    return commands


def context_items(editor,item,t):
    """Build from live selections. A context click never seeks the playhead."""
    from .clip_placement import place_in_editor
    from .timeline_transfer import remove_selection
    d = editor.doc
    targets = d.selected()
    group = len(targets)>1
    editable = bool(item and not d.locked(item))
    group_delete = (tr("删除所选（%lld 项）").replace("%lld",str(len(targets))),lambda:editor.invoke("delete",targets=targets))
    def remove():
        if item and not d.locked(item):
            remove_selection(d,[item])
    at = frame_time(d.data,d.position)
    def split():
        if d.split_target(at,item):
            d.split(at,item)
            editor.timeline.seek.emit(at)
    can_split = d.split_target(at,item) is not None
    if not item:
        entries = [*_preview(editor,targets),group_delete,None] if group else []
        return entries + [
            ("粘贴",(lambda:place_in_editor(editor,editor.clipboard,t)) if editor.clipboard else None),
            ("在播放头分割",split if can_split else None),None,
            ("在播放头添加字幕",lambda:editor.invoke("subtitle")),
            ("在播放头插入黑场",lambda:editor.invoke("black")),
            ("整理轨道",lambda:organize_tracks(d)),None,
            ("显示全部轨道",lambda:editor.timeline.show_all_tracks(manager=False))]
    key = track(item)
    if key=="key":
        from .keyboard_track import context
        entries=context(editor,item)
        preview=_preview(editor,[item])
        return entries+([None,*preview] if preview else [])
    if key=="marker":
        commands = [("跳转到标记",lambda:editor.timeline.seek.emit(item["start"]))]
        if item["duration"]>0:
            commands.append(("重命名标记",(lambda:editor.timeline.rename_marker(item)) if editable else None))
            preview = _preview(editor,[item],True)
            if preview:
                commands.extend([None,*preview,None])
        return commands+[("删除录制标记",remove if editable else None),None,
                         ("清除所有标记",(lambda:editor.invoke("clear_markers")) if editable else None)]
    # EditorEffectTransfer.timelineCopyTargets: a context press outside the
    # active group targets only that clip, without changing the selection.
    clipboard = _clipboard(editor,targets if item["id"] in d.selection else [item],t)
    from .title_workshop import can_capture, capture_title
    title_items=targets if item["id"] in d.selection else [item]
    if can_capture(title_items):
        clipboard=[*clipboard,("存为标题模板…",lambda:capture_title(editor,title_items))]
    if key=="screen":
        def trim(left):
            if not editable or not can_ripple(d.data,item,at,left):
                return
            from .timeline_transfer import primary_trim
            start = item["start"]
            primary_trim(d,item,at,left)
            editor.timeline.seek.emit(start if left else at)
            editor.timeline.selected.emit()
        commands = [*clipboard,
                    ("复制到画面叠加",(lambda:_copy_overlay(editor,item)) if item.get("path") and
                     "sticker" not in d.data["locks"] else None),
                    *_audio(editor,item),None,("在播放头处分割",split if can_split else None),None,
                    _speed(d,item,editor.timeline.selected.emit),None,
                    ("波纹删除播放头之前",(lambda:trim(True)) if editable and can_ripple(d.data,item,at,True) else None),
                    ("波纹删除播放头之后",(lambda:trim(False)) if editable and can_ripple(d.data,item,at,False) else None)]
        extra = _join(d,item)
        if extra:
            commands.extend([None,*extra])
        commands.extend([None,("删除主片段",remove if editable and len(d.data["clips"])>1 else None)])
        return commands
    if key in ("zoom","camera","tilt"):
        label = "删除缩放动画" if key=="zoom" else "删除动画"
        return [*clipboard,None,(label,remove if editable else None)]
    commands = [group_delete,None] if group and item["id"] in d.selection else []
    commands.append(("在播放头分割",split if can_split else None))
    if item["type"]=="video":
        commands.append(_speed(d,item,editor.timeline.selected.emit))
    commands.extend([("删除",remove if editable else None),None])
    if item["type"] in _VISUAL:
        for label,action in (("置于顶层","front"),("上移一层","forward"),
                             ("下移一层","backward"),("置于底层","back")):
            commands.append((label,(lambda move=action:arrange(d,item,move)) if editable else None))
        commands.append(None)
    elif item["type"]=="audio":
        commands.extend([("移到上一条音轨",(lambda:arrange(d,item,-1)) if editable and item.get("lane",0)>0 else None),
                         ("移到下一条音轨",(lambda:arrange(d,item,1)) if editable else None),None])
    commands.extend([("整理轨道",lambda:organize_tracks(d)),None,*clipboard,*_audio(editor,item)])
    return commands


def _with_shortcuts(editor,items):
    bindings = {"复制片段":"copy","制作副本":"duplicate","粘贴片段":"paste",
                "在播放头处分割":"split","波纹删除播放头之前":"trim_left","波纹删除播放头之后":"trim_right"}
    pressed = {}
    for key,cmd in getattr(editor,"_shortcuts",{}).items():
        pressed.setdefault(cmd,key)
    def guard(callback):
        def action():
            try:
                callback()
            except (ValueError,OSError,RuntimeError) as error:
                editor.notify(str(error))
        return action
    result = []
    for entry in items:
        if not entry:
            result.append(None)
            continue
        label,command,*other = entry
        shortcut = pressed.get("paste_attrs" if label.startswith(tr("粘贴属性")) else bindings.get(label))
        if shortcut:
            label = tr(label)+"\t"+shortcut
        if isinstance(command,list):
            command = _with_shortcuts(editor,command)
        elif command:
            command = guard(command)
        result.append((label,command,*other))
    return result


def _shortcut_labels(popup):
    """Keep the native trailing shortcut column independent of the Qt tab gap."""
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QLabel
    from ui_fonts import ui_width
    from .shortcut_sheet import _pretty
    from .theme import ink
    popup.ensurePolished()
    fm=popup.fontMetrics()
    labels=[]
    required=0
    for action in popup.actions():
        text,tab,key=action.text().partition("\t")
        if not tab or not key:
            continue
        action.setText(text)
        action.setProperty("shortcutLabel",key)
        display=_pretty(key)
        hint=QLabel(display,popup)
        hint.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        hint.setAlignment(Qt.AlignmentFlag.AlignRight|Qt.AlignmentFlag.AlignVCenter)
        hint.setEnabled(action.isEnabled())
        hint.setProperty("compact",len(display)>8)
        tone=ink.dim if ink.dark else "#b3b3b4"
        hint.setStyleSheet(
            f"QLabel{{background:transparent;color:{tone};font-size:12px;}}"
            "QLabel[compact=true]{font-size:11px;letter-spacing:-0.5px;}"
            f"QLabel:disabled{{color:{tone};}}"
            "QLabel[highlighted=true]{color:white;}")
        hint.ensurePolished()
        width=hint.sizeHint().width()
        # The column is painted separately, so Qt's built-in tab measurement
        # cannot reserve space for a Windows chord or a longer custom binding.
        required=max(required,16+fm.horizontalAdvance(text)+12+width+16)
        # AppKit reserves a modifier column even when the paste command
        # is disabled. The 0.4.3 AX menus measure 208 pt with a compatible
        # clipboard, 247 for the type hint and 260 for an empty clipboard.
        if text.startswith(tr("粘贴属性")):
            required=max(required,78+ui_width(popup.font(),text))
        labels.append((action,hint,width))
    if not labels:
        return
    popup.setMinimumWidth(max(required,208))
    popup.adjustSize()
    for action,hint,width in labels:
        box=popup.actionGeometry(action)
        hint.setGeometry(box.right()+1-16-width,box.y(),width,box.height())
    def highlight(selected):
        for action,hint,width in labels:
            hint.setProperty("highlighted",action is selected)
            hint.style().unpolish(hint)
            hint.style().polish(hint)
            hint.update()
    popup.hovered.connect(highlight)


def _position_child(parent,action,child):
    """AppKit flyouts overlap the parent by 5 pt and share its screen inset."""
    from PySide6.QtGui import QGuiApplication
    if not child.isVisible() or not parent.isVisible():
        return
    anchor=parent.geometry()
    screen=QGuiApplication.screenAt(anchor.center()) or parent.screen()
    if not screen:
        return
    bounds=screen.availableGeometry()
    x=anchor.right()+1-5
    if x+child.width()>bounds.right()+1:
        x=anchor.left()+5-child.width()
    y=anchor.top()+parent.actionGeometry(action).top()-5
    child.move(max(bounds.left(),x),max(bounds.top(),min(y,bounds.bottom()+1-6-child.height())))


def menu(parent,items,point=None,*,lane=None,anchor=None):
    """Timeline AXMenu metrics from editor-keys/context, in both appearances."""
    from PySide6.QtCore import Qt, QPoint, QTimer, QRectF
    from PySide6.QtGui import QGuiApplication, QPainter
    from PySide6.QtWidgets import QMenu
    from .theme import _menu_items, context_menu_style, ink, glyph

    class FlyoutMenu(QMenu):
        def paintEvent(self,event):
            super().paintEvent(event)
            with QPainter(self) as p:
                p.setRenderHint(QPainter.RenderHint.Antialiasing)
                for a in self.actions():
                    if not a.menu() or not a.isVisible():
                        continue
                    box=self.actionGeometry(a)
                    p.save()
                    p.translate(box.right()-16,box.y()+box.height()/2)
                    p.rotate(-90)
                    glyph(p,"chevronDown",QRectF(-7,-7,14,14),
                          "white" if a==self.activeAction() else fg if a.isEnabled() else dim)
                    p.restore()

    popup = FlyoutMenu(parent)
    popup.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
    popup.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
    fg,dim=("#dbdbdc",ink.dim) if ink.dark else ("#252525","#b3b3b4")
    # A full-width closing bracket already provides most of the trailing
    # white space in the track-clear menu (editor-timeline-context-more).
    trailing=16
    if lane is not None and items and items[0] and items[0][0]=="取消本轨所有片段的静音" and ink.language!="en":
        # AXMenu width for this 11-character option is 174 pt in
        # editor-track-states/audio-menu-muted, both appearances.
        trailing=15
    if items and items[0] and items[0][0].endswith("）"):
        if lane is not None:
            trailing=5
        elif len(items)==1:
            # AppKit's proportional "1" has a narrower advance.
            trailing=max(3,6-2*items[0][0].rsplit("（",1)[-1].count("1"))
    popup.setStyleSheet(context_menu_style(trailing,custom_arrow=True))
    _menu_items(popup,items)
    _shortcut_labels(popup)
    for page in (popup,*popup.findChildren(QMenu)):
        # QMenu positions the icon before the item's left padding. Keep the
        # check and folder glyphs inside the rounded edge in icon-bearing menus.
        if any(not a.icon().isNull() for a in page.actions()):
            page.setProperty("hasMenuIcons",True)
            # Folder pickers reserve a wider gutter than the checkmark column.
            inset=13 if page.property("menuHasUserItems") else 0
            if inset:
                page.setMinimumWidth(61)
            page.setStyleSheet(page.styleSheet()+
                'QMenu[hasMenuIcons="true"]{padding:5px 5px;}'
                f'QMenu[hasMenuIcons="true"]::item{{height:24px;padding:0 5px 0 {inset}px;}}'
                f'QMenu[hasMenuIcons="true"]::item:selected{{margin:0;padding:0 5px 0 {inset}px;}}'
                'QMenu[menuHasUserItems="true"]::icon{padding-left:22px;}')
        for action in page.actions():
            if action.isSeparator():
                action.setEnabled(False)
            child=action.menu()
            if child is not None:
                child.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
                if action.text()==tr("排序"):
                    page.setMinimumWidth(89)
                    child.setMinimumWidth(91)
                if action.text()==tr("仅粘贴"):
                    from ui_fonts import ui_width
                    child.setMinimumWidth(32+max((ui_width(popup.font(),a.text()) for a in child.actions()),default=0))
                # The SwiftUI current-rate custom label is exposed as a plain
                # title in the AppKit submenu. Retain the checked QAction state.
                child.setStyleSheet(
                    "QMenu::indicator{width:0px;height:0px}"
                    "QMenu::item{height:24px;padding:0 14px 0 16px}"
                    "QMenu::item:selected{margin:0 5px;padding:0 9px 0 11px}")
                def place(p=page,a=action,c=child):
                    QTimer.singleShot(0,c,lambda:_position_child(p,a,c))
                child.aboutToShow.connect(place)
    # Size before showing so Qt can keep the menu inside the active screen.
    if anchor is not None:
        from ui_popups import DismissOnTrigger
        popup.anchor_rect=anchor
        DismissOnTrigger(popup,parent)
        point=parent.mapToGlobal(anchor.bottomLeft().toPoint())+QPoint(0,2)
        screen=QGuiApplication.screenAt(point) or parent.screen()
        height=popup.sizeHint().height()
        if screen and point.y()+height>screen.availableGeometry().bottom()+1-6:
            point=parent.mapToGlobal(anchor.topLeft().toPoint())-QPoint(0,height+2)
    elif lane is not None:
        # TimelineLaneMenu anchors to the eye/sound button, not to the
        # pointer. Keep the 20 x 22 control visible when opening above it.
        screen=QGuiApplication.screenAt(lane) or parent.screen()
        height=popup.sizeHint().height()
        point=lane+QPoint(0,16)
        if screen and point.y()+height>screen.availableGeometry().bottom()+1-6:
            point=lane-QPoint(0,16+height)
    elif point is None:
        point=parent.mapToGlobal(parent.rect().bottomLeft())
    else:
        point=point+QPoint(1,-6)
        screen=QGuiApplication.screenAt(point) or parent.screen()
        if screen and screen.availableGeometry().contains(point):
            floor=screen.availableGeometry().bottom()+1-6
            point.setY(max(screen.availableGeometry().top(),min(point.y(),floor-popup.sizeHint().height())))
    popup.popup(point)
    return popup


def context_menu(editor,pos,item,t):
    from PySide6.QtCore import QPoint
    editor.monitor.skim(-1.)
    items = context_items(editor,item,t)
    # The background menu with the preview section has a hidden leading
    # AppKit entry. The first visible item opens 5pt lower than other menus
    # (editor-fold-group/group-empty, 52702671404 and 52702677311).
    if item is None and len(editor.doc.selected())>1:
        pos=pos+QPoint(0,5)
    popup=menu(editor.timeline,_with_shortcuts(editor,items),pos)
    for action in popup.actions():
        if action.text().split("\t",1)[0]==tr("复制到画面叠加"):
            action.setToolTip(tr("保留主轨片段，在相同时间创建静音副本"))
            popup.setToolTipsVisible(True)
            break
    if item is None:
        split=editor.buttons["split"]
        for action in popup.actions():
            if action.text()==tr("在播放头分割"):
                # EditorTimelineOverlayTracks.timelineContextMenu provides
                # distinct visible and accessibility titles for this action.
                action.setProperty("accessibilityLabel",split.accessibleName())
                action.setToolTip(split.toolTip())
                popup.setToolTipsVisible(True)
                break
    return popup

