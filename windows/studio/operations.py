"""Actions shared by the keyboard, menus, inspector, media bin and timelines."""

from __future__ import annotations
from copy import deepcopy
from pathlib import Path
import json
import traceback
from PySide6.QtCore import QEventLoop
from PySide6.QtWidgets import QFileDialog
from .app_dialog import Action, decision

from .theme import tr, menu
from .document import uid, new_clip, clip_at, finish, track, project_for_render, MIN_CLIP
from .document import can_ripple, frame_time
from .dialogs import flag, hotkeys, alerts, Keys, AttributeDialog, Progress, ExportDialog, opener, safe_name
from .inspector import CAPTION_STYLE, TITLE_STYLE
from .jobs import Job
from . import storage, media, subtitles, zoom, recordings


def _export_selection(editor):
    from .export_scope import selected_scope
    from .keymap import label_for
    shortcut = label_for(getattr(editor, "_shortcuts", {}),"export_selected","Alt+X")
    return selected_scope(editor.doc, shortcut)


class EditorOperations:
    def invoke(self, cmd, *, targets=None):
        if (getattr(getattr(self, "monitor", None), "crop_session", None) is not None
                and cmd not in ("folder", "show_inspector", "find_asset", "settings", "close", "cancel_ai")):
            return
        try:
            if targets is None:
                return self._execute(cmd)
            live = [self.doc.lookup(item["id"]) for item in targets]
            if live and all(live):
                return self._execute(cmd,targets=live)
        except (ValueError, FileNotFoundError, FileExistsError) as exc:
            self.notify(str(exc))
        except Exception as exc:
            traceback.print_exc()
            alerts(self, "操作没有完成", str(exc))

    def _execute(self, cmd, *, targets=None):
        d = self.doc
        if cmd in ("next_five", "prev_five"):
            return self.monitor.step(5 if cmd == "next_five" else -5)
        if cmd in ("next_cut", "prev_cut"):
            times=[c["start"] for c in d.data["clips"]]+[d.duration]
            tolerance=1./60_000 # EditorCutNavigation.target
            target=(next((t for t in times if t>d.position+tolerance), d.duration) if cmd=="next_cut" else
                    next((t for t in reversed(times) if t<d.position-tolerance),0.))
            self.monitor.skim(-1.)
            self.monitor.pause()
            self.monitor.seek(target)
            self.timeline.ensure_visible()
            return
        if cmd == "focus_preview":
            return self.focus_preview()
        if cmd == "back":
            if self.inspector.back.isVisible() and self.inspector.back.isEnabled():
                self.inspector.back.click()
            return
        if cmd in ("play", "prev", "next", "start", "end"):
            return {
                "play": self.monitor.toggle,
                "prev": lambda: self.monitor.step(-1),
                "next": lambda: self.monitor.step(1),
                "start": lambda: self.monitor.seek(0),
                "end": lambda: self.monitor.seek(d.duration),
            }[cmd]()
        if cmd in ("select", "cut", "hand"):
            if self.timeline.mode!=cmd and self.timeline.drag:
                self.timeline.cancel_drag()
            self.timeline.mode = cmd
            if cmd=="hand":
                self.timeline.hover_x=None
                self.monitor.skim(-1.)
            self.buttons[cmd].setChecked(True)
            self.timeline.update()
            return
        if cmd in ("snap", "hover"):
            attr = "snapping" if cmd == "snap" else "hover_enabled"
            value = not getattr(self.timeline, attr)
            setattr(self.timeline, attr, value)
            self.buttons[cmd].setChecked(value)
            self.settings.setValue("edit/" + cmd, value)
            self.update_timeline_buttons()
            if cmd == "hover" and not value:
                self.monitor.skim(-1.0)
            return
        if cmd in ("thumb", "wave"):
            self.timeline.show_wave = cmd == "wave"
            self.buttons[cmd].setChecked(True)
            self.timeline.update()
            return
        if cmd in ("fit", "zoom_in", "zoom_out"):
            if cmd == "fit":
                self.timeline.fit()
            else:
                self.timeline.set_zoom(self.timeline.zoom * (1.5 if cmd == "zoom_in" else 1 / 1.5))
            return
        if cmd == "selection_only":
            self.sync()
            return
        if cmd == "fullscreen":
            return self.fullscreen()
        if cmd == "show_inspector":
            return self.inspector_visible(True)
        if cmd in ("music", "assistant"):
            self.switch(cmd)
            return
        if cmd=="find_asset":
            if self.library.section=="stickers" and self.library.isVisible():
                self.library.ink_shelf.search.setFocus()
                return
            self.switch("media")
            self.library.shelf.toggle_search(True)
            return
        if cmd=="sidebar":
            return self.collapse_library() if self.library.isVisible() else self.switch(self.library.section)
        if cmd == "cancel_ai":
            chat = getattr(self.library,"chat",None)
            if chat and chat.running:
                chat.stop()
            elif self._ai_job:
                self._ai_job.cancel()
            return
        self.monitor.pause()
        self.monitor.skim(-1.0)
        if cmd in ("delete","cut_selection","duplicate","copy") and targets is None:
            from .timeline_menu import handle_removal
            if handle_removal(self,cmd):return
        if cmd in ("undo", "redo"):
            d.undo(cmd == "redo")
            self.monitor.seek(d.position)
        elif cmd == "delete":
            from .timeline_transfer import remove_selection
            remove_selection(d,targets)
        elif cmd == "all":
            from .document import lock_key
            selected = d.selected()
            target = lock_key(selected[0]) if selected else "screen"
            d.choose(*(item for item in d.items(auxiliary=True) if lock_key(item) == target and not d.locked(item)))
            self.changed_selection()
        elif cmd == "split":
            at=frame_time(d.data,d.position)
            before=d.revision
            d.split(at)
            if d.revision!=before:
                self.monitor.seek(at)
        elif cmd in ("split_audio","join_audio"):
            self.audio_attachment(cmd,targets)
        elif cmd in ("trim_left", "trim_right"):
            # EditorTimelineZoomTransport only ripple-trims the primary track for a nil effect target.
            from .timeline_movement import end
            effects=[c for c in d.selected() if track(c) not in ("screen","marker")]
            at=frame_time(d.data,d.position)
            e = next((c for c in effects if c["start"]<at<end(c)),None) if effects else clip_at(d.data,at)
            if e and d.locked(e):return
            left = cmd=="trim_left"
            if e and (can_ripple(d.data,e,at,left) if track(e)=="screen" else e["start"] + MIN_CLIP < at < end(e) - MIN_CLIP):
                start = e["start"]
                before=d.revision
                if track(e)=="screen":
                    from .timeline_transfer import primary_trim
                    primary_trim(d,e,at,left)
                else:
                    d.trim(e, at, left)
                if d.revision==before:return
                if left and track(e) == "screen":
                    self.monitor.seek(start)
                elif track(e) in ("tilt","camera","zoom"):
                    self.monitor.seek(e["start"] if left else end(e))
                else:
                    self.monitor.seek(at)
                self.changed_selection()
        elif cmd == "freeze":
            from .freeze import freeze
            return freeze(self)
        elif cmd == "black":
            from .freeze import black
            return black(self)
        elif cmd == "merge":
            d.merge(next(iter(d.selected()), None))
        elif cmd in ("marker", "range"):
            self.mark(d.position, cmd == "range")
        elif cmd == "clear_markers":
            d.clear_markers()
        elif cmd == "cut_selection":
            if d.selected(True) and len(d.selected(True)) == len(d.selected()):
                from .timeline_transfer import remove_selection
                payload=d.copy_selection()
                remove_selection(d,keep_last=False)
                self.clipboard=payload
        elif cmd == "copy":
            selected=d.selected() if targets is None else targets
            if selected:
                self.clipboard = d.copy_selection(selected)
                if len(selected)>1:
                    message=tr("已复制 %d 个片段").replace("%d",str(len(selected)))
                else:
                    from .shortcut_sheet import _pretty
                    shortcut=next((key for key,value in getattr(self,"_shortcuts",{}).items() if value=="paste_attrs"),"")
                    message=tr("已复制画面 · %@ 选择要粘贴的属性" if self.clipboard["clips"]
                               else "已复制片段 · %@ 粘贴属性").replace("%@",_pretty(shortcut))
                self.notify(message)
        elif cmd == "duplicate":
            selected=d.selected() if targets is None else targets
            if selected:
                from .clip_placement import place_in_editor
                place_in_editor(self,d.copy_selection(selected),duplicate=True)
        elif cmd == "paste":
            if self.clipboard:
                from .clip_placement import place_in_editor
                place_in_editor(self,self.clipboard)
        elif cmd == "paste_attrs":
            return self.paste_attributes(targets)
        elif cmd == "crop":
            return self.monitor.start_crop()
        elif cmd == "ratio":
            return self.ratio_menu()
        elif cmd in ("subtitle", "text", "zoom", "tilt", "blur", "spotlight", "key"):
            return self.add_effect(cmd)
        elif cmd == "subtitle_style":
            e = next(
                (e for e in d.data["effects"] if e["type"] == "subtitle" and e["id"] in d.selection), None
            )
            e = e or next((e for e in d.data["effects"] if e["type"] == "subtitle"), None)
            if e:
                self.open_item(e)
            else:
                self.add_effect("subtitle")
        elif cmd == "add":
            self.add_menu()
        elif cmd in ("open", "home", "record", "close", "settings"):
            return {
                "open": lambda: self.host.open_file(None),
                "home": self.host.home,
                "record": self.host.toggle_record,
                "close": self.close,
                "settings": self.host.show_settings,
            }[cmd]()
        elif cmd == "preferences":
            from .export_ui import show_preferences
            return show_preferences(self,self.header.options)
        elif cmd == "agent_preferences":
            self.host.app_settings("ai")
        elif cmd == "folder":
            base = self.origin or self.source
            opener(base if base.is_dir() else base.parent)
        elif cmd in ("save", "save_as"):
            self.save_project(cmd == "save_as")
        elif cmd == "shortcuts":
            if Keys(self, self.settings).exec():
                self._shortcuts = hotkeys(self.settings)
                self.refresh_shortcut_hints()
        elif cmd in ("export", "export_selected"):
            from .export_ui import show_export
            return show_export(self,scope=_export_selection(self) if cmd == "export_selected" else None)
        elif cmd in ("import_asset", "import_audio", "camera_file"):
            self.import_files(cmd)
        elif cmd == "insert_sticker":
            path,_=QFileDialog.getOpenFileName(self,tr("添加贴图"),"",tr("图片")+" (*.png *.jpg *.jpeg *.bmp *.tiff *.webp *.gif)")
            if path:self.add_media(path,d.position,"sticker")
        elif cmd == "import_project":
            paths, _ = QFileDialog.getOpenFileNames(self, tr("导入录屏项目"), "", "DogSC (project.json *.dogscproject *.json)")
            if paths:
                self.import_recordings(paths)
        elif cmd in ("srt_in", "srt_out"):
            return self.srt(cmd)
        elif cmd in ("subtitle_tidy","subtitle_align"):
            return self.process_captions(cmd)
        elif cmd == "auto_zoom":
            zooms = Progress.run(
                self, tr("按点击生成运镜"), lambda progress, cancel: zoom.automatic_zoom(d.data)
            )
            if not zooms:
                self.notify(tr("当前素材没有可用于运镜的点击。"))
                return
            with d.edit("自动运镜"):
                manual = [e for e in d.data["effects"] if e["type"] != "zoom" or not e.get("automatic")]
                chosen = [
                    z
                    for z in zooms
                    if not any(
                        e["type"] == "zoom" and finish(e) > z["start"] and finish(z) > e["start"]
                        for e in manual
                    )
                ]
                d.data["effects"] = manual + chosen
                d.choose(*chosen)
            self.changed_selection()
            self.notify(tr("已生成运镜") + f"  {len(chosen)}")
        elif cmd in ("prepare", "prepare_all", "cancel_cache", "clear_preview"):
            self.prepare_cache(cmd,targets)
        elif cmd in ("transcribe", "voice", "silences"):
            self.speech(cmd)
        elif cmd in ("motion_new", "motion_import", "edit_motion"):
            self.motion(cmd)
        else:
            raise ValueError("未知命令 " + cmd)

    def audio_attachment(self,cmd,targets=None):
        from engine import split_audio,join_audio
        doc=self.doc
        target=next(iter(doc.selected(True) if targets is None else targets),None)
        if not target or doc.locked(target):
            return
        if cmd=="split_audio":
            if target.get("audio_group") or (track(target)!="screen" and target.get("type") not in ("video","motion")):
                return
            parts=split_audio(doc.data,target)
            if not parts:
                raise ValueError("没有可分离的音频。")
            if any(doc.locked(x) for x in parts):
                raise ValueError("此轨道已锁定。")
            with doc.edit("分离音频"):
                target.update(audio_parts=[],audio_group=parts[0]["video_origin"]["group"])
                doc.data["effects"].extend(parts)
                doc.choose(*parts)
        else:
            group=target.get("audio_group") or (target.get("video_origin") or {}).get("group")
            if not group:
                return
            originals=[e for e in doc.items() if e.get("audio_group")==group]
            components=[e for e in doc.data["effects"] if (e.get("video_origin") or {}).get("group")==group]
            if not components or not originals:
                raise ValueError("找不到原视频或分离的音频。")
            if any(doc.locked(e) for e in originals+components):
                raise ValueError("此轨道已锁定。")
            with doc.edit("重新关联到原视频"):
                for item in originals:
                    item.update(audio_parts=join_audio(item,components),volume=1.,muted=False)
                    item.pop("audio_group",None)
                    if track(item)=="screen":
                        item.setdefault("style",{}).update(volume=1.,system_volume=1.,mic_volume=1.,
                                                           system_muted=False,mic_muted=False)
                ids={e["id"] for e in components}
                doc.data["effects"]=[e for e in doc.data["effects"] if e["id"] not in ids]
                doc.choose(*originals)
        self.changed_selection()

    def add_effect(self, kind, **kw):
        d = self.doc
        if kind in ("zoom","tilt") and not kw:
            return self.inspector.place_movement("hold" if kind=="zoom" else "tilt",d.position)
        values = {
            "zoom": dict(scale=1.6, x=0.5, y=0.5, transition=0.7, easing="spring"),
            "tilt": dict(pitch=10, yaw=-14, roll=0, scale=1.0, perspective=1.0, transition=0.7),
            "blur": dict(x=.5,y=.5,w=.30,h=.22,radius=22.,roundness=.08,shape="rounded",mode="blur",space="source",transition_style="none",fade_in=.3,fade_out=.3),
            "spotlight": dict(x=.5,y=.5,w=.30,h=.22,radius=22.,opacity=.22,roundness=.08,shape="rounded",space="source",transition_style="smooth",fade_in=.3,fade_out=.3),
            "text": dict(TITLE_STYLE, text=tr("标题"), x=0.5),
            "key": dict(TITLE_STYLE, text="Ctrl + S", x=0.5, y=0.81, box=0.8),
            "subtitle": dict(CAPTION_STYLE, text=tr("新字幕"), second="", x=0.5)
            | d.data.get("caption_style", {}),
        }
        opts = values.get(kind, {}) | kw
        start = opts.pop("start", d.position)
        dur = opts.pop("duration", 2.0 if kind == "subtitle" else 3.0)
        if kind=="video" and opts.get("path"):
            from .video_inspector import placement
            info=media.probe(opts["path"])
            start,dur,look=placement(d,self.settings,start,dur,info)
            opts=look|opts
        if kind=="text":
            from .title_library import card_spec
            start=max(0,min(start,d.duration-.25))
            if not kw or "face" in kw:
                opts=card_spec(opts.get("face","bold"),kw.get("text",tr("输入标题")),min(dur,d.duration-start))|{k:v for k,v in kw.items() if k not in ("start","duration")}
                if "layer" not in opts:
                    from .sticker_creation import layer_for
                    opts["layer"] = layer_for(d, start, min(dur, d.duration - start))
        if kind in ("blur", "spotlight"):
            start = min(max(0., start), max(0., d.duration - .25))
            self.monitor.pause()
            self.monitor.seek(start)
        if kind == "subtitle":
            start = max(0.,min(start,d.duration-.3))
            for c in d.data["effects"]:
                if c["type"] != "subtitle":
                    continue
                if c["start"] <= start < finish(c):
                    start = finish(c)
                elif c["start"] > start:
                    dur = min(dur, c["start"] - start)
                    break
            if min(dur,d.duration-start)<=.1:
                return
        reveal = kind in ("text", "image", "motion", "video", "blur", "spotlight", "audio")
        obj = d.add_effect(kind, start, dur, _reveal=reveal, **opts)
        if reveal:
            from .clip_placement import reveal_tracks
            reveal_tracks(self.timeline, [obj])
        if kind == "text" and obj.get("face"):
            # The native title preview lands after its entrance, not on a
            # fully transparent first frame. This also covers drag placement.
            self.monitor.pause()
            self.monitor.seek(obj["start"] + min(obj["duration"] / 2, obj["enter_duration"] + .08))
            self.timeline.ensure_visible()
        if kind == "subtitle":
            # Selecting an inserted cue preserves the programme playhead,
            # even if an occupied interval moved the insertion to the right.
            self.monitor.pause()
            self.switch("captions")
            self.changed_selection()
        elif kind in ("text", "key") and not obj.get("face"):
            self.open_item(obj)
        else:
            self.inspector_visible(True)
            self.changed_selection()
        return obj

    def mark(self, t, span=False, duration=None):
        from .marker_menu import mark
        return mark(self.doc, t, duration if duration is not None else (2.0 if span else None))

    def attribute_options(self,targets=None):
        from .attribute_sheet import groups
        from .clip_attributes import eligible
        payload=self.clipboard
        selected=eligible(self.doc,payload,targets)
        if not selected:
            return None
        revision=self.doc.revision
        items=[(tr(title),lambda keys=keys:self._apply_attributes(payload,revision,selected,keys))
               for title,keys in groups(payload)]
        return items or None

    def _apply_attributes(self,payload,revision,targets,keys):
        if self.clipboard is not payload:
            raise ValueError(tr("剪贴板内容已更改，请重新复制源片段。"))
        if self.doc.revision!=revision:
            raise ValueError(tr("所选片段已改变，请重新选择。"))
        self.doc.paste_attributes(payload,keys,targets)
        self.inspector.refresh(True)

    def paste_attributes(self,targets=None):
        from .clip_attributes import eligible
        payload=self.clipboard
        if not payload:
            raise ValueError(tr("请先复制一个片段"))
        if not payload.get("role"):
            raise ValueError(tr("请只复制一个源片段"))
        if not payload.get("groups"):
            raise ValueError(tr("没有可粘贴的属性"))
        selected=eligible(self.doc,payload,targets)
        if not selected:
            raise ValueError(tr("请选择同类片段"))
        revision=self.doc.revision
        dialog=AttributeDialog(self,payload,len(selected))
        try:
            if dialog.exec():
                self._apply_attributes(payload,revision,selected,dialog.selected())
        finally:
            dialog.deleteLater()

    def ratio(self, name, values=None):
        from .canvas_ratio import set_ratio, show_ratio
        if name == "自定义" and values is None:
            return show_ratio(self, edit=True)
        try:
            return set_ratio(self.doc, name, values)
        except (OSError, ValueError, RuntimeError) as exc:
            self.notify(str(exc))
            return False

    def import_files(self, cmd):
        if cmd == "import_asset" and self.library.shelf and self.library.shelf.type_filter == "recording":
            return self.invoke("import_project")
        if cmd == "camera_file":
            path, _ = QFileDialog.getOpenFileName(self, tr("选择相机视频"), "", media.OPEN_FILTER)
            if path and media.probe(path)["kind"] == "video":
                c = self.inspector.item or clip_at(self.doc.data, self.doc.position)
                with self.doc.edit("选择相机视频"):
                    c["camera"] = path
                self.inspector.refresh()
            return
        spec = (
            "音频 (" + " ".join("*" + x for x in sorted(media.AUDIO)) + ")"
            if cmd == "import_audio"
            else media.MEDIA_FILTER
        )
        paths, _ = QFileDialog.getOpenFileNames(self, tr("导入素材"), "", spec)
        if not paths:
            return
        self.import_paths(paths,cmd)

    def import_paths(self,paths,cmd="import_asset"):
        try:
            recordings_in=[p for p in paths if Path(p).is_dir() or media.kind(p)=="project"]
            if recordings_in:
                self.import_recordings(recordings_in)
            paths=[p for p in paths if p not in recordings_in]
            if paths:
                self._import_files(paths,cmd)
        except Exception as exc:
            alerts(self,"导入失败",exc)

    def _import_files(self,paths,cmd):
        self.monitor.pause()
        shelf=self.library.shelf
        destination=(shelf.drop_destination or shelf.current) if shelf and not shelf.shared else None
        cache_dir=self.cache_dir
        def read(progress, cancel):
            result = []
            for i, p in enumerate(paths):
                if cancel():
                    return None
                if Path(p).suffix.lower() in media.MOTION:
                    from motion.local_assets import import_path
                    result.append(media.probe(import_path(p,cache_dir,cancel)))
                else:
                    result.append(media.probe(p))
                progress((i + 1) / len(paths))
            return result

        info = Progress.run(self, tr("导入素材"), read)
        if not info:
            return
        from .asset_bin import add_asset, move_assets
        # Import always targets the project. Only the explicit favorite command
        # owns copies in the persistent library, even when that tab is visible.
        names={Path(p):p for p in self.doc.data["assets"]}
        added=[]
        with self.doc.edit("导入素材"):
            for item in info:
                path=names.setdefault(Path(item["path"]),item["path"])
                add_asset(self.doc.data,path,item["kind"])
                added.append(path)
            if destination:
                move_assets(self.doc.data,added,destination)
        self.switch("music" if cmd=="import_audio" else "media")
        if self.library.shelf:
            self.library.shelf.reveal(added[0],kind=info[0]["kind"])
        else:
            self.library.reveal(added[0])

    def import_recordings(self, paths):
        from .dialogs import RecordingImport

        self.monitor.pause()
        previews=Progress.run(self,tr("导入录屏项目"),lambda p,c:recordings.preview(paths,self.origin or self.source,c))
        if not previews:
            return
        options=RecordingImport(self,previews)
        parent=recordings.import_directory(self)
        snapshot=deepcopy(self.doc.data)
        options.perform=lambda copy,others,p,c:recordings.prepare(snapshot,previews,parent,copy,others,p,c)
        if not options.exec():
            return
        result=getattr(options,"result_value",None)
        if result is None:
            copy,others=options.copy.isChecked(),options.others.isChecked()
            result=Progress.run(self,tr("正在导入录制…"),lambda p,c:options.perform(copy,others,p,c))
        if result is None:
            return
        path=recordings.apply(self.doc,result)
        self.library.reveal_recording(path)

    def add_media(self, path, t, destination="", span=None):
        try:
            return self._add_media(Path(path), t, destination, span)
        except Exception as exc:
            alerts(self, "导入失败", exc)

    def _add_media(self, path, t, destination, span=None):
        self.monitor.pause()
        d = self.doc
        if path.suffix.lower() in (".srt", ".vtt"):
            self.import_cues(subtitles.read_srt(path, d.duration, multiline=True))
            return
        if path.is_dir() or media.kind(path) == "project":
            return self.import_recordings([path])
        if path.suffix.lower() in (".html", ".htm", ".dmhtml"):
            return self.motion("motion_import", path, start=t, destination=destination, span=span)
        info = media.probe(path)
        path = info["path"]
        typ = info["kind"]
        from .timeline_drop import insertion_time, lane_number
        if typ=="audio":
            from .sound_library import add_score, score_for
            cue=score_for(path,getattr(self,"resources",None))
            item=add_score(self,cue,info,t,span,dropped=bool(destination and destination.startswith("audio:")),
                           preferred=lane_number(destination,"audio"))
            if not cue and self.library.media is not None:
                self.library._populate()
            return item
        layer=lane_number(destination,"layer")
        record=recordings.selected(d.data,path) if typ=="video" else None
        if destination=="screen" or (not destination and typ=="video"):
            if "screen" in d.data["locks"]:
                raise ValueError(tr("此轨道已锁定。"))
            if record:
                recordings.insert(d,record,t,span)
                self.changed_selection()
                self.timeline.ensure_visible()
                return
            typ="screen"
        full=(record or {}).get("source_duration") or info["duration"]
        # EditorPostProductionInspectors.insertOnMainTrack inserts an image
        # for three seconds, with a one-minute editable stand-in. A still
        # has no source range, even when an old tile retained I/O marks.
        if typ=="screen" and info["kind"]=="image":
            a,b=0.,3.
        else:
            a,b=recordings.interval(full,span)
        duration=b-a
        d.begin("导入素材")
        try:
            if typ == "screen":
                from formats.project import FLAT
                c = new_clip(path, duration, has_audio=info["has_audio"], source_duration=info["duration"],
                             source_width=info["width"],source_height=info["height"],
                             inserted_id=uid(), inserted_name=Path(path).stem,
                             uses_frame_style=False, style=dict(FLAT))
                c["in"]=a
                if info["kind"] == "image":
                    c.update(speed=0.0, muted=True, inserted_image=True, native_in=0., native_rate=1.,
                             source_duration=60.)
                    c["in"]=0.
                else:
                    c["style"].update(system_volume=1.,system_muted=False)
                d.insert([c], insertion_time(d, max(0., t)))
            else:
                if typ=="image":
                    from .sticker_creation import image_placement
                    t,duration,appearance=image_placement(d,self.settings,t,duration if span else None)
                else:
                    from .video_inspector import placement
                    t,duration,appearance=placement(d,self.settings,t,duration,info)
                    if record:
                        from .timeline_transfer import recording_parts
                        # addRecordingOverlay links sound on the entire source's
                        # clock. The selected source range belongs to the clip.
                        appearance.update(recording_id=record["id"],
                                          audio_parts=recording_parts(d.data,record,full),
                                          main_origin=deepcopy(record),has_audio=record.get("has_audio",False),
                                          source_width=info["width"],source_height=info["height"])
                if layer is not None:
                    appearance["layer"]=layer
                d.add_effect(typ,t,duration,_reveal=True,path=path,source_duration=full,
                             speed=1.,**{"in":a},**appearance)
                self.monitor.seek(t)
            with d.edit("加入素材库"):
                from .asset_bin import add_asset
                add_asset(d.data,path,info["kind"])
            d.commit()
        except Exception:
            d.commit(cancel=True)
            raise
        if typ != "screen":
            from .clip_placement import reveal_tracks
            reveal_tracks(self.timeline, d.selected())
        self.changed_selection()
        if self.library.media is not None:
            self.library._populate()

    def import_cues(self, cues):
        if not cues:
            return
        d = self.doc
        if "subtitle" in d.data["locks"]:
            raise ValueError("字幕轨已锁定。")
        existing = [e for e in d.data["effects"] if e["type"] == "subtitle"]
        if existing and decision(self,"替换字幕","替换现有字幕？可用撤销恢复。",
                [Action("cancel","取消","cancel"),Action("replace","替换","primary")])!="replace":
            return
        with d.edit("导入字幕"):
            styles = CAPTION_STYLE | d.data.get("caption_style", {})
            d.data["effects"] = [e for e in d.data["effects"] if e["type"] != "subtitle"]
            captions = [styles | e | {"type": "subtitle", "id": uid()} for e in cues]
            d.data["effects"].extend(captions)
            d.choose(captions[0])
        self.switch("captions")
        self.open_item(captions[0])

    def process_captions(self,cmd):
        from .captions import clean_text
        d=self.doc
        if "subtitle" in d.data["locks"]:
            raise ValueError(tr("字幕轨已锁定。"))
        entries=[deepcopy(e) for e in d.data["effects"] if e["type"]=="subtitle"]
        if not entries:return
        if cmd=="subtitle_tidy":
            title="整理字幕"
            for cue in entries:
                for key in ("text","second"):
                    cue[key]=clean_text(cue.get(key,""))
            entries=[e for e in entries if e["text"]]
        else:
            from speech.analysis import analyze
            title="对齐语音"
            project=project_for_render(d.data)
            settings={k:self.settings.value(k) for k in self.settings.allKeys() if k.startswith("speech/")}
            result=Progress.run(self,tr(title),lambda progress,cancel:analyze(
                project,self.cache_dir,settings,"subtitles_align_to_speech",{},cancel=cancel))
            if not result:return
            entries=result["cues"]
        with d.edit(title):
            d.data["effects"]=[e for e in d.data["effects"] if e["type"]!="subtitle"]+entries
        self.changed_selection()

    def srt(self, cmd):
        if cmd == "srt_in":
            path, _ = QFileDialog.getOpenFileName(self, tr("导入字幕"), "", "SRT / WebVTT (*.srt *.vtt)")
            if path:
                self.import_cues(subtitles.read_srt(path, self.doc.duration, multiline=True))
        else:
            primary, secondary = subtitles.native_tracks(self.doc.data["effects"])
            if not primary and not secondary:
                raise ValueError("还没有可导出的字幕。")
            path, _ = QFileDialog.getSaveFileName(
                self, tr("导出 SRT"), safe_name(self.doc.data["title"]) + ".srt", "SRT (*.srt)"
            )
            if path:
                main = Path(path)
                outputs = [(main, primary)]
                if secondary:
                    extra = main.with_suffix(".secondary.srt")
                    if extra.exists():
                        chosen, _ = QFileDialog.getSaveFileName(
                            self, tr("导出 SRT"), str(extra), "SRT (*.srt)"
                        )
                        if not chosen or Path(chosen).resolve() == main.resolve():
                            return
                        extra = Path(chosen)
                    outputs.append((extra, secondary))
                subtitles.write_tracks(outputs)
                self.notify(tr("字幕已导出"))

    def speech(self, cmd):
        import speech

        project = project_for_render(self.doc.data)
        if cmd == "voice":
            effect = speech.voiceover(self, project, self.doc.position, self.settings, self.cache_dir)
            if effect:
                m = effect.copy()
                m.pop("type", None)
                m.pop("id", None)
                self.add_effect("audio", **m)
        else:
            self.switch("assistant")
            prompt=tr("用 AI 生成字幕" if cmd=="transcribe" else "剪掉静音")
            self.library.ask.setPlainText(prompt)
            self.library._send()

    def motion(self, cmd, path=None, *, start=None, destination="", span=None):
        from motion import edit_motion

        if cmd == "motion_import" and path is None:
            name, _ = QFileDialog.getOpenFileName(self, tr("导入 HTML 动效"), "", "HTML (*.html *.htm *.dmhtml)")
            if not name:
                return
            path = Path(name)
        old = next(iter(self.doc.selected(True)), None) if cmd == "edit_motion" else None
        effect = edit_motion(
            self,
            self.render_doc(),
            self.settings,
            self.resources,
            self.cache_dir,
            item=deepcopy(old),
            source=path,
        )
        if effect:
            if old:
                with self.doc.edit("编辑动效"):
                    old.update({k: v for k, v in effect.items() if k not in ("id", "start")})
                self.inspector.refresh()
            else:
                from .motion_editor import place_motion
                from .timeline_drop import lane_number
                self.doc.begin("添加动效")
                try:
                    when = self.doc.position if start is None else start
                    placed = place_motion(self.doc, effect, when, main=destination=="screen",
                                          span=span, source=path,layer=lane_number(destination,"layer"))
                    self.doc.commit()
                except Exception:
                    self.doc.commit(cancel=True)
                    raise
                self.monitor.pause()
                self.monitor.seek(placed["start"])
                self.inspector_visible(True)
                self.changed_selection()
                self.library._populate()
                return placed

    def export_range(self):
        return _export_selection(self).region

    def preset_menu(self):
        from .scene_presets import show_menu
        return show_menu(self)

    def cache_check(self):
        from .preview_jobs import check
        check(self)

    def prepare_cache(self, cmd, targets=None):
        from .preview_jobs import prepare
        prepare(self, cmd, targets)

    def save_project(self, as_copy=False):
        if self._manual_save:
            return False
        self._manual_save = True
        try:
            self.finish_autosave()
            return self._save_project(as_copy)
        finally:
            self._manual_save = False
            if self.doc.dirty and not self.is_closed and not self._closing:
                self.auto_timer.start(1400)

    def _save_project(self, as_copy):
        d = self.doc
        d.commit()
        from .title_scenes import wait_titles
        if not wait_titles(self):
            return False
        create = as_copy or self.origin is None
        if create:
            base = self.source if self.source.is_dir() else self.source.parent
            if base.suffix.lower() == ".dogscproject":
                base = base.parent
            suggestion = base / (
                safe_name(d.data["title"])
                + (" - 副本" if self.source.name == "project.json" or self.origin else "")
                + ".dogscproject"
            )
            path, _ = QFileDialog.getSaveFileName(
                self, tr("另存为…"), str(suggestion), "DogSC (*.dogscproject)"
            )
            if not path:
                return False
            folder = Path(path)
            if folder.suffix.lower() != ".dogscproject":
                folder = folder.with_name(folder.name + ".dogscproject")
        else:
            folder = self.origin.parent
        self.auto_timer.stop()
        doc = deepcopy(d.data)
        expected = self._saved_signature
        try:
            conversations = None
            if create:
                from .assistant_threads import Threads
                chat = self.library.chat
                pending = [*chat.pending,*(a for q in chat.queued for a in q.attachments)] if chat else []
                conversations = (chat.files if chat else Threads(self)).copy_for_save(pending)
            result = Progress.run(
                self,
                tr("保存项目"),
                lambda p, c: storage.save(
                    doc, folder, create=create, progress=p, cancel=c, expected=expected,
                    conversations=conversations
                ),
            )
        except Exception as exc:
            alerts(self, "保存失败", exc)
            return False
        if result is None:
            return False
        self.host.forget_recovery(self.source)
        self.origin = folder / "project.json"
        self.source = self.origin
        self._saved_signature = storage.signature(self.origin)
        self.host.remember(self.source)
        # History must keep referring to the new media when a source is moved.
        relocation = dict(zip(storage.files_in(doc), storage.files_in(result)))
        if any(a != b for a, b in relocation.items()):

            def relink(data):
                return storage.map_files(data, lambda p: relocation.get(p, p))

            for stack in (d.undo_stack, d.redo_stack):
                for i, (title, (data, selection, pos)) in enumerate(stack):
                    stack[i] = (title, (relink(data), selection, pos))
            if self.clipboard:
                payload = self.clipboard
                if payload.get("assets"):
                    payload["assets"] = {key:relocation.get(path,path) for key,path in payload["assets"].items()}
                if (payload.get("appearance") or {}).get("image") in relocation:
                    payload["appearance"]["image"]=relocation[payload["appearance"]["image"]]
                items = payload.get("items", []) + payload.get("effects", [])
                for obj in payload.get("clips", []) + items:
                    for part in [*(obj.get("audio_parts") or ()),obj.get("soundtrack")]:
                        if part and part.get("path") in relocation:
                            part["path"]=relocation[part["path"]]
                    for key in storage.FILE_KEYS:
                        if obj.get(key) in relocation:
                            obj[key] = relocation[obj[key]]
                    style = obj.get("style") or {}
                    if style.get("image") in relocation:
                        style["image"] = relocation[style["image"]]
            d.data = relink(d.data)
        d.saved = result
        self._autosave_error = ""
        d.revision += 1
        d._coalesce = None
        self.inspector.refresh(True)
        self.monitor.refresh()
        if self.library.media is not None:
            self.library._populate()
        self.sync()
        self.notify(tr("已保存"))
        return not d.dirty

    def finish_autosave(self):
        self.auto_timer.stop()
        if self._auto_job is not None:
            loop = QEventLoop()
            # Wait for the main-thread commit even when the worker has already
            # emitted finished and only its queued callback is outstanding.
            self._auto_job.delivered.connect(loop.quit)
            loop.exec(QEventLoop.ProcessEventsFlag.ExcludeUserInputEvents)

    def autosave(self):
        if self.is_closed or self._closing or self._manual_save or self._auto_job:
            return
        from .title_scenes import titles_busy
        if self.doc._gesture is not None or titles_busy(self):
            self.auto_timer.start(1400)
            return
        if not self.doc.dirty:
            self.host.forget_recovery(self.source)
            self._autosave_error = ""
            self.header.status.refresh()
            return
        source, origin = self.source, self.origin
        expected = self._saved_signature
        snapshot = deepcopy(self.doc.data)
        position = self.doc.position
        store = bool(origin and flag(self.settings, "edit/autosave", True))

        def work(progress, cancel):
            self.host.write_recovery(source, snapshot, position)
            from .recordings import referenced_files
            linked = referenced_files(snapshot)
            if store and all(Path(p).is_relative_to(origin.parent) or Path(p) in linked for p in storage.files_in(snapshot)):
                storage.save(snapshot, origin.parent, expected=expected, cancel=cancel)
                return storage.signature(origin)
            return None

        def complete(signature=None, error=None):
            self._auto_job = None
            if self.is_closed or self.source != source:
                return
            self._autosave_error = (str(error) or type(error).__name__) if error is not None else ""
            if signature:
                self._saved_signature = signature
                self.doc.saved = snapshot
                self.sync()
            else:
                self.header.status.refresh()
            if not self.doc.dirty:
                self.host.forget_recovery(source)
            elif self.doc.data != snapshot and not (self._closing or self._manual_save):
                self.auto_timer.start(300)

        self._auto_job = Job(work, complete, lambda e: complete(error=e))
        self._autosave_error = ""
        self.header.status.refresh()

    def may_close(self):
        self.doc.flush_text()
        self.doc.commit()
        if not self.doc.dirty:
            self.host.forget_recovery(self.source)
            return True
        attempted=bool(self.origin and flag(self.settings, "edit/autosave", True))
        if attempted and self.save_project():
            return True
        result=decision(self,"关闭项目前要保存吗？","保存对当前项目的修改？",
                        [Action("cancel","取消","cancel"),Action("discard","放弃修改","destructive"),
                         Action("save","保存副本" if attempted else "保存项目","primary")],
                        item_title=self.doc.data["title"],layout="projectDecision")
        if result=="save":
            return self.save_project(as_copy=attempted)
        if result!="discard":
            return False
        self.host.forget_recovery(self.source)
        return True

    def run_assistant(self, prompt):
        from .assistant import run_request

        chat = getattr(self.library,"chat",None)
        if chat is not None and chat.running:
            return chat.dispatch(prompt)
        return run_request(self, prompt)
