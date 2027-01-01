"""Project recordings, imported media and reusable favorites share one source bin."""
from __future__ import annotations

from contextlib import contextmanager
from pathlib import Path
from PySide6.QtCore import Qt, Signal,QSignalBlocker,QTimer
from PySide6.QtWidgets import QListWidgetItem,QInputDialog,QFileDialog,QWidget

from .asset_bin import (PATH, CLASS, DURATION, FOLDER, MISSING, MediaList, AssetStore, TYPES,
                        folder_title, move_assets)
from .theme import tr, ink, button, tool, line, row, col, menu, MenuLiteral
from . import media, storage, jobs
from .document import uid
from .dialogs import Progress, opener, alerts


class Shelf(QWidget):
    request=Signal(str)
    insert=Signal(str,str,object)
    play=Signal()
    dropped=Signal(list)

    def __init__(self,library):
        super().__init__()
        self.library=library
        self.doc=library.doc
        self.host=library.host
        self.settings=self.host.settings
        self.music=library.section=="music"
        self.current=None
        self.shared=False
        self.drop_destination=None
        self.type_filter="audio" if self.music else ""
        self.meta={}
        self.media_info={}
        self.preview_pending=None
        self.waiting={}
        self.pending=[]
        self.closed=False
        self.info_job=None
        self.scopes={}
        self.filters={}
        self.body=col(self,0,6)
        if not self.music:
            self.body.setContentsMargins(0,12,0,0)
            self.body.setSpacing(0)
        from .media_controls import (MediaFilters,MediaSearch,FolderHeader,MediaScope,toolbar,
                                     MediaLayout,ThumbnailSize)
        self.search_bar=MediaSearch(self.open_library)
        self.search=self.search_bar.field
        self.search.textChanged.connect(self._query)
        self.search_bar.dismissed.connect(lambda:self.toggle_search(False))
        self.search_bar.hide()
        self.body.addWidget(self.search_bar)
        if self.music:
            r=row(gap=4)
            r.addWidget(button("导入音频",lambda:self.request.emit("import_audio"),"plus","secondary"),1)
            r.addWidget(tool("microphone","录制旁白",lambda:self.request.emit("voice"),26))
            self.body.addLayout(r)
        else:
            self.shared=self.settings.value("media/shared",False,type=bool)
            self.type_filter=self.settings.value("media/filter","",type=str)
            if self.type_filter not in TYPES or self.shared and self.type_filter=="recording":
                self.type_filter=""
            bar=row(margin=(12,0,12,9),gap=6)
            self.switch=MediaScope(self.shared,self.go)
            self.scopes=self.switch.buttons
            bar.addWidget(self.switch,1)
            bar.addWidget(toolbar("folderAdd","新建文件夹",lambda:self.create_folder([]),28,16,radius=7))
            self.body.addLayout(bar)
            self.chips=MediaFilters(TYPES,self.type_filter,self.choose_type)
            self.filters=self.chips.buttons
            self.chips.sync(self.shared,self.type_filter)
            self.filter_line=filters=row(margin=(12,0,12,10))
            filters.addWidget(self.chips)
            self.body.addLayout(filters)
        self.folder_header=FolderHeader(self)
        self.back=self.folder_header.back
        self.folder_header.hide()
        self.body.addWidget(self.folder_header)
        self.view=MediaList(library.samples,self.settings,library.spans)
        self.view.backRequested.connect(lambda:self.current and self.folder(None))
        self.view.importRequested.connect(lambda:self.request.emit("import_project"))
        self.view.favoriteRequested.connect(self.toggle_favorite)
        self.view.nameCommitted.connect(self.rename)
        self.body.addWidget(self.view,1)
        self.view.itemDoubleClicked.connect(self.insert_item)
        self.view.insertRequested.connect(self.insert_item)
        self.view.previewRequested.connect(self.preview_item)
        self.view.playRequested.connect(self.play.emit)
        self.view.filesDropped.connect(self.dropped.emit)
        self.view.filesToFolder.connect(self._drop_into_folder)
        self.view.moveRequested.connect(self.organize)
        self.view.removeRequested.connect(lambda:self.remove(self.targets()))
        self.view.customContextMenuRequested.connect(self.actions)
        self.body.addWidget(line())
        footer=row(margin=(8,5,8,5),gap=2)
        self.layout_choice=MediaLayout(self.view.grid,self.layout_mode)
        self.layout_buttons=self.layout_choice.buttons
        footer.addWidget(self.layout_choice)
        self.size=ThumbnailSize()
        self.size.parameterChanged.connect(self.resize_items)
        self.shrink=toolbar("minus","缩小缩略图",lambda:self.size.increment(-12),24,12,color=ink.body)
        self.grow=toolbar("plus","放大缩略图",lambda:self.size.increment(12),24,12,color=ink.body)
        self.shrink.setFixedHeight(26)
        self.grow.setFixedHeight(26)
        footer.addSpacing(6)
        controls=QWidget()
        controls.setMaximumWidth(205)
        controls.setFixedHeight(28)
        scale=row(controls,gap=1)
        scale.addWidget(self.shrink)
        scale.addWidget(self.size,1)
        scale.addWidget(self.grow)
        footer.addStretch()
        footer.addWidget(controls,1000)
        footer.addStretch()
        footer.addSpacing(5)
        self.more=toolbar("ellipsis","素材箱",self.bin_menu,30,16,color=ink.body)
        footer.addWidget(self.more)
        self.body.addLayout(footer)
        self.view.cardMetrics.connect(self._card_metrics)
        self.view.resize_cards()
        self.populate()
        previous=getattr(library,"bin_state",None)
        if previous and not self.music:
            self.current,query,searching,selected,y=previous
            self.search.setText(query)
            self.populate()
            if searching:
                self.search_bar.set_open(True,animate=False)
                self.library.find_button.setChecked(True)
            for index in range(self.view.count()):
                current=self.view.item(index)
                current.setSelected(current.data(PATH) in selected)
            QTimer.singleShot(0,self.view,lambda:self.view.verticalScrollBar().setValue(y))

    @property
    def store(self):
        return AssetStore(self.settings.value("library/folder",str(self.host.data/"Library")))

    def shutdown(self):
        if self.closed:
            return
        if not self.music:
            self.library.bin_state=(self.current,self.search.text(),self.search_bar.opened,
                                    set(self.targets()),self.view.verticalScrollBar().value())
        self.closed=True
        self.view.stop()
        if self.view.motion_frames is not None:
            self.view.motion_frames.close()
        if self.info_job:
            self.info_job.cancel()

    def layout_mode(self,grid):
        self.view.reset_tap()
        self.view.grid=grid
        self.settings.setValue("media/grid",grid)
        self.layout_choice.select(grid)
        if self.type_filter=="recording" and not self.shared:
            self.populate()
        else:
            self.view.resize_cards()

    def resize_items(self,value):
        self.view.zoom=-1 if value==self.size.default else value
        self.settings.setValue("media/tile_width",self.view.zoom)
        self.view.resize_cards()

    def _card_metrics(self,maximum,default,actual):
        with QSignalBlocker(self.size):
            self.size.setMaximum(max(65,maximum))
            self.size.default=default
            self.size.setValue(actual)
            self.size.setEnabled(maximum>64)
            columns=max(1,int((maximum+14)/(actual+14)+1e-8))
            self.size.setAccessibleDescription(f"{int(actual+.5)} pt · "+tr("每行 %ld 项").replace("%ld",str(columns)))
        for item in (self.size,self.shrink,self.grow):
            item.setVisible(self.view.grid)
        self.shrink.setEnabled(actual>64)
        self.grow.setEnabled(actual<maximum)

    def go(self,shared):
        if self.shared!=shared:
            self.view.stop()
            self.view.clearSelection()
        self.shared=shared
        self.settings.setValue("media/shared",shared)
        self.current=None
        if self.scopes:
            self.switch.select(shared)
        if self.filters:
            self.choose_type("" if shared and self.type_filter=="recording" else self.type_filter)
        else:
            self.populate()

    def choose_type(self,typ):
        self.type_filter=typ
        if self.filters:
            self.settings.setValue("media/filter",typ)
            self.chips.sync(self.shared,typ)
        self.populate()

    def _query(self):
        self.view.clearSelection()
        self.view.stop()
        self.populate()

    def toggle_search(self,show=None):
        on=not self.search_bar.opened if show is None else show
        self.search_bar.set_open(on)
        self.library.find_button.setChecked(bool(on))
        if on:
            self.search.setFocus()
            self.search.selectAll()
        else:
            self.search.clear()

    def populate(self,*unused):
        if self.closed:
            return
        selected=set(self.targets())
        self.view.trigger=self.view.edge=None
        self.view.hover_folder=None
        self.view.clear()
        try:
            library=self.store.load()
        except (OSError,ValueError,TypeError,KeyError):
            library={"assets":[],"asset_folders":[]}
        project=self.doc.data
        data=library if self.shared else project
        if self.scopes:
            self.scopes[False].set_count(len(project.get("assets",())))
            self.scopes[True].set_count(len(library["assets"]))
        self.view.poster={e["html_path"]:e["path"] for e in (*project["effects"], *project["clips"]) if e.get("html_path") and e.get("path")}
        motion_names = {e["html_path"]: e["html_name"] for e in (*project["effects"], *project["clips"])
                        if e.get("html_path") and e.get("html_name")}
        recordings_by_path={r["path"]:r for r in project.get("recordings",[]) if r.get("path")}
        for clip in project["clips"]:
            if clip.get("path") and not clip.get("inserted_id") and any(clip.get(k) for k in ("pointer","microphone","camera","system_audio","source_id")):
                recordings_by_path.setdefault(clip["path"],clip)
        self.recordings={} if self.shared else recordings_by_path
        self.folders=data.get("asset_folders",[])
        self.view.folders={f["id"]:f["assets"] for f in self.folders}
        self.view.generated_folders={f["id"] for f in self.folders if f.get("generatedKind")}
        folder=next((f for f in self.folders if f["id"]==self.current),None)
        self.folder_header.sync(folder)
        if not self.music:
            self.filter_line.setContentsMargins(12,0,12,9 if folder else 10)
        if not folder:
            self.current=None
        search=self.search.text().strip().casefold()
        children={x for f in self.folders for x in f["assets"]}
        if not self.music and not folder and not self.type_filter:
            for f in self.folders:
                if search in f["name"].casefold():
                    item=QListWidgetItem(f["name"])
                    item.setToolTip(f["name"])
                    item.setData(FOLDER,f["id"])
                    item.setData(CLASS,"folder")
                    item.setFlags(Qt.ItemFlag.ItemIsEnabled)
                    item.setSizeHint(self.view.gridSize())
                    self.view.addItem(item)
        if self.current:
            paths=folder["assets"]
        else:
            paths=[s for s in data.get("assets",[]) if self.music or search or self.type_filter or s not in children]
            paths.sort(key=lambda path:path not in self.recordings)
        self.pending=[]
        for path in paths:
            if not path:
                continue
            source=None if self.shared else recordings_by_path.get(path)
            meta=data.get("asset_info",{}).get(path,{})
            kind="recording" if source else meta.get("kind") or media.kind(path)
            if self.type_filter and self.type_filter!=kind:
                continue
            title=Path(motion_names.get(path) or meta.get("name") or path).stem
            if self.shared and len(title)>25 and title[24]=="-":
                title=title[25:]
            if source:
                title=(tr("本项目录制") if not source.get("name") or source.get("name")==project.get("title") else source["name"])
            if search and search not in (title+" "+Path(path).name).casefold():
                continue
            item=QListWidgetItem(title)
            item.setData(PATH,path)
            item.setData(CLASS,kind)
            item.setSizeHint(self.view.gridSize())
            item.setToolTip(meta.get("name") or Path(path).name)
            self.view.addItem(item)
            if path in selected:
                item.setSelected(True)
            if path in self.meta:
                self._set_meta(item,path)
            else:
                self.pending.append(path)
        count=self.view.count()
        if count and not self.current:
            count-=sum(1 for i in range(self.view.count()) if self.view.item(i).data(FOLDER))
        if count and not self.shared and self.view.grid and self.type_filter=="recording":
            add=QListWidgetItem(tr("导入录屏项目"))
            add.setData(CLASS,"import_recording")
            add.setFlags(Qt.ItemFlag.ItemIsEnabled)
            self.view.addItem(add)
        self.view.resize_cards()
        self.search_bar.sync(self.shared,search or self.type_filter or self.current,count)
        self.view.shared=self.shared
        self.view.favorites=self.store.favorites(library,data.get("assets",()))
        if self.view.session and self.view.session.path not in self.targets():
            self.view.stop()
        message=("没有找到相关素材" if search else
                 "文件夹为空，可从素材右键菜单移入" if self.current and not self.type_filter else
                 "点素材上的星标收藏，所有项目都能在这里找到它" if self.shared and not library["assets"] else
                 "这一类还没有素材")
        self.view.message(tr(message) if not self.view.count() else "")
        self._load_meta()

    def _set_meta(self,item,path):
        duration=self.meta[path]
        item.setData(DURATION,duration)
        item.setData(MISSING,duration is None)

    def _load_meta(self):
        if self.closed or self.info_job or not self.pending:
            return
        batch=self.pending[:16]
        del self.pending[:len(batch)]
        def work(p,c):
            values={}
            for path in batch:
                if c():
                    break
                try:
                    values[path]=media.probe(path)
                except Exception:
                    values[path]=None
            return values
        def ready(results):
            self.info_job=None
            if self.closed:
                return
            self.meta.update({p:info["duration"] if info else None for p,info in results.items()})
            self.media_info.update(results)
            for i in range(self.view.count()):
                item=self.view.item(i)
                path=item.data(PATH)
                if path in results:
                    self._set_meta(item,path)
                    if path == self.preview_pending and item.isSelected():
                        self.preview_item(item)
            self.view.viewport().update()
            self._load_meta()
        self.info_job=jobs.Job(work,ready,lambda e:ready({}),executor=jobs.thumb_pool)

    def reveal(self,path,shared=False,*,kind=None):
        self.preview_pending=None
        self.view.stop()
        self.view.clearSelection()
        with QSignalBlocker(self.search):
            self.search.clear()
        # Revealing a recording explicitly opens the project's Recordings filter.
        # Ordinary file imports only keep an already compatible filter.
        if kind=="recording" and not shared:
            self.type_filter=kind
        elif self.type_filter!=kind:
            self.type_filter=""
        self.go(shared)
        for f in self.folders:
            if path in f["assets"]:
                self.current=f["id"]
                self.populate()
                break
        for i in range(self.view.count()):
            item=self.view.item(i)
            if item.data(PATH)==path:
                self.view.setCurrentItem(item)
                self.view.scrollToItem(item,self.view.ScrollHint.PositionAtCenter)
                self.view.setFocus()
                break

    def folder(self,key):
        self.view.stop()
        self.view.clearSelection()
        if key is not None:
            with QSignalBlocker(self.search):
                self.search.clear()
            self.type_filter=""
            self.settings.setValue("media/filter","")
            if self.filters:
                self.chips.sync(self.shared,"")
        self.current=key
        self.populate()
        self.view.scrollToTop()
        self.view.setFocus()

    def preview_item(self,item):
        from .asset_preview import AssetSession
        if item.data(FOLDER):
            self.folder(item.data(FOLDER))
            return
        self.preview_pending=None
        path=item.data(PATH)
        if not path or item.data(FOLDER) or item.data(MISSING):
            self.view.stop()
            return
        if self.view.session is not None and self.view.session.path==path:
            return
        self.view.stop()
        if path not in self.media_info:
            self.preview_pending=path
            return
        info=self.media_info[path]
        if info and hasattr(self.window(),"monitor"):
            # media.probe resolves junctions and 8.3 aliases. The marker key is
            # the source's identity in this specific bin, as used by drag/drop.
            self.view.session=AssetSession(self,dict(info,path=path),item.text(),item.data(CLASS),
                                           self.recordings.get(path))
            self.view.session.start()

    def insert_item(self,item,dest=""):
        if not item:
            return
        if item.data(CLASS)=="import_recording":
            self.request.emit("import_project")
            return
        if item.data(FOLDER):
            self.folder(item.data(FOLDER))
            return
        path=item.data(PATH)
        if item.data(MISSING):
            self.relink(path)
            return
        kind=item.data(CLASS)
        span=self.view.span(path)
        session=self.view.session
        if kind in ("recording","animation") and session and session.path==path:
            span=span or session.preview_view._range()
        if not span:
            self.view.stop()
        elif kind=="audio":
            # Placement pauses an audition; the marked monitor stays available
            # at its current playhead for the next selection.
            self.view.player.stop()
            if session:
                session.pause()
        if not dest:
            dest="music" if kind=="audio" else "screen" if kind=="recording" else "sticker"
        self.insert.emit(path,dest,span)

    def targets(self,item=None):
        valid=[i.data(PATH) for i in self.view.selectedItems() if i.data(PATH)]
        if item and item.data(PATH) not in valid:
            return [item.data(PATH)]
        return valid

    @contextmanager
    def modify(self,action):
        if self.shared:
            with self.store.edit() as data:
                yield data
        else:
            with self.doc.edit(action):
                yield self.doc.data
        self.populate()

    def new_folder(self,paths):
        name,ok=QInputDialog.getText(self,tr("新建文件夹"),tr("名称"))
        if ok and name.strip():
            key=uid()
            with self.modify("新建文件夹") as data:
                data.setdefault("asset_folders",[]).append({"id":key,"name":folder_title(data,name),"assets":[]})
                move_assets(data,paths,key)
            self.folder(key)

    def create_folder(self,paths):
        self.view.stop()
        self.search.clear()
        self.current=None
        self.choose_type("")
        key=uid()
        with self.modify("新建文件夹") as data:
            title=folder_title(data,tr("未命名文件夹"))
            data.setdefault("asset_folders",[]).insert(0,{"id":key,"name":title,"assets":[]})
            move_assets(data,paths,key)
        for index in range(self.view.count()):
            item=self.view.item(index)
            if item.data(FOLDER)==key:
                self.view.rename(item,key)
                break

    def rename(self,key,name):
        name=name.strip()
        if not name:
            return
        folder=next((f for f in self.folders if f["id"]==key),None)
        if folder and folder["name"]!=name:
            with self.modify("重命名文件夹") as data:
                for item in data.get("asset_folders",()):
                    if item["id"]==key:
                        item["name"]=folder_title(data,name,key)
        elif not self.shared and key in self.recordings:
            with self.modify("重命名录制") as data:
                for item in data.get("recordings",()):
                    if item["path"]==key:
                        item["name"]=name

    def manage_folder(self,f,delete):
        if not delete:
            name,ok=QInputDialog.getText(self,tr("重命名文件夹"),tr("名称"),text=f["name"])
            if not ok or not name.strip():
                return
        with self.modify("解散文件夹" if delete else "重命名文件夹") as data:
            folder=next(x for x in data["asset_folders"] if x["id"]==f["id"])
            if delete:
                data["asset_folders"].remove(folder)
            else:
                folder["name"]=folder_title(data,name,f["id"])

    def organize(self,paths,key=None):
        self.view.stop()
        self.view.clearSelection()
        with self.modify("移到文件夹") as data:
            move_assets(data,paths,key)
        self.view.setFocus()

    def _drop_into_folder(self,paths,key):
        if self.shared or key not in self.view.folders:
            return
        self.drop_destination=key
        try:
            self.dropped.emit(paths)
        finally:
            self.drop_destination=None

    def favorite(self,paths):
        store=self.store
        folder=self.current if self.shared else None
        try:
            added=Progress.run(self,tr("导入素材"),lambda p,c:store.add(paths,folder,p,c))
            if added:
                if self.shared:
                    self.reveal(added[-1],True)
                else:
                    self.populate()
        except Exception as exc:
            alerts(self,tr("导入失败"),exc)

    def toggle_favorite(self,path):
        copied=self.view.favorites.get(path)
        if not copied:
            self.favorite([path])
            return
        try:
            self.view.stop()
            self.library.removals.remove(self.store,[copied])
            self.populate()
        except (OSError,ValueError,KeyError) as exc:
            alerts(self,tr("取消收藏"),exc)

    def relink(self,path):
        from .recording_sheet import relinked
        document = self.doc
        version = document.revision
        shared = self.shared
        name,_=QFileDialog.getOpenFileName(self,Path(path).name,"",media.MEDIA_FILTER)
        if not name:
            return

        def valid():
            return (not self.closed and self.doc is document and document.revision==version
                    and self.shared==shared)

        def failed(exc):
            if valid():
                alerts(self,tr("重新关联素材"),exc)

        def complete(info):
            if not valid():
                return
            try:
                if info["kind"]!=media.kind(path):
                    raise ValueError(tr("请选择相同类型的素材。"))
                if shared:
                    self.favorite([info["path"]])
                    return
                updated = relinked(document.data,path,info)
                if updated!=document.data:
                    self.view.stop()
                    with document.edit("重新关联素材"):
                        document.data=updated
                self.populate()
            except Exception as exc:
                failed(exc)

        if media.kind(name)!=media.kind(path):
            failed(ValueError(tr("请选择相同类型的素材。")))
            return
        jobs.Job(lambda _progress,_cancel:media.probe(name),complete,failed)

    @property
    def primary_recording(self):
        from formats.common import PRIMARY
        return next((path for path,item in self.recordings.items() if item.get("id")==PRIMARY),
                    next(iter(self.recordings),None))

    def _confirm(self,title,message,action,role="destructive"):
        from .app_dialog import Action,AppDialog
        dialog=AppDialog(self.window(),title,message,[
            Action("cancel","取消","cancel"),Action("remove",action,role)])
        try:
            return dialog.respond()[0]=="remove"
        finally:
            dialog.deleteLater()

    def remove(self,paths):
        if not paths:
            return
        self.view.stop()
        targets=set(paths)
        if self.shared:
            try:
                self.library.removals.remove(self.store,targets)
                self.populate()
            except (OSError,ValueError,KeyError) as error:
                alerts(self,tr("从素材库移除"),error)
            return
        targets.discard(self.primary_recording)
        if not targets:
            return
        sources=set(self.recordings).intersection(targets)
        in_use=[c for c in self.doc.data["clips"] if c.get("path") in sources]
        used=self._used_assets().intersection(targets-sources)
        if in_use:
            message=("录制和对应片段会一起移除。其他素材只从素材箱移除，时间线上的片段会保留。Ctrl+Z 可撤销。"
                     if used else "录制及其时间线片段会一起移除，Ctrl+Z 可撤销。")
            title=tr("有 %ld 段录制在时间线上，确认移除？").replace("%ld",str(len(in_use)))
            if not self._confirm(title,tr(message),"一起删除"):
                return
            if any(self.doc.locked(c) for c in in_use):
                return
        elif used:
            title=tr("时间线正在使用其中 %ld 项素材").replace("%ld",str(len(used)))
            message=tr("只从素材箱移除，时间线上的片段和原文件都会保留。Ctrl+Z 可撤销。")
            if not self._confirm(title,message,"仅从素材箱移除","primary"):
                return
        self.doc.begin("从项目移除")
        try:
            if in_use:
                self.doc.choose(*in_use)
                self.doc.delete()
            with self.modify("从项目移除") as data:
                if "recordings" in data:
                    data["recordings"]=[r for r in data["recordings"] if r["path"] not in sources]
                move_assets(data,targets)
                data["assets"]=[x for x in data["assets"] if x not in targets]
                for path in targets:
                    data.get("asset_info",{}).pop(path,None)
        except ValueError as error:
            self.doc.commit(cancel=True)
            alerts(self,tr("从项目移除"),error)
        except BaseException:
            self.doc.commit(cancel=True)
            raise
        else:
            self.doc.commit()

    def _used_assets(self):
        return {item.get(k) for item in self.doc.items() for k in storage.FILE_KEYS}

    def _clear_bin(self,all_items=False):
        data=self.doc.data
        keep=set(self.recordings)
        keep.update(i["path"] for i in data.get("recordings",()))
        keep.update(c["path"] for c in data.get("clips",()) if c.get("source_id") or c.get("pointer"))
        if not all_items:
            keep.update(self._used_assets())
        elif not self._confirm("移除全部素材？","只从素材箱移除，不删除文件，也不影响已放到时间线上的片段。可以撤销。","全部移除"):
            return
        remove=[x for x in data.get("assets",()) if x not in keep]
        if remove:
            with self.doc.edit("全部移除" if all_items else "移除未使用的素材"):
                move_assets(data,remove)
                data["assets"]=[x for x in data["assets"] if x in keep]
                for path in remove:
                    data.get("asset_info",{}).pop(path,None)
            self.populate()

    def bin_menu(self):
        from .editor_tools import action_menu
        return action_menu(self.more,"素材箱",[
            ("打开包装模板文件夹",self.open_templates),
            ("打开共享素材文件夹",self.open_library),None,
            ("移除未使用的素材",self._clear_bin),("全部移除…",lambda:self._clear_bin(True))
        ],edge="bottom")

    def open_templates(self):
        from PySide6.QtCore import QStandardPaths
        root=Path(QStandardPaths.writableLocation(QStandardPaths.StandardLocation.MoviesLocation))/"DogSC"/"模板"
        root.mkdir(exist_ok=True,parents=True)
        opener(root)

    def open_library(self):
        root=self.store.root
        root.mkdir(exist_ok=True,parents=True)
        opener(root)

    def _organize_actions(self,paths):
        items=[(tr("用所选 %lld 项新建文件夹").replace("%lld",str(len(paths))),lambda:self.create_folder(paths))]
        if self.folders:
            choices=[(MenuLiteral(f["name"]),None if set(paths).issubset(f["assets"])
                      else lambda k=f["id"]:self.organize(paths,k)) for f in self.folders]
            items.append(("移到文件夹",choices))
            if any(set(paths).intersection(f["assets"]) for f in self.folders):
                items.append(("移出文件夹",lambda:self.organize(paths)))
        return items

    def _reset_range(self,path):
        if self.view.session and self.view.session.path==path:
            self.view.session.select(None)
        self.view.spans.pop(path,None)
        self.view.viewport().update()

    def actions(self,point):
        item=self.view.itemAt(point)
        if not item or item.data(CLASS)=="import_recording":
            items=[("新建文件夹",lambda:self.create_folder([]))]
            if (paths:=self.targets()):
                items+=self._organize_actions(paths)
            if self.current:
                folder=self.folder_header.folder
                items+=[None,("返回上一级",lambda:self.folder(None)),
                        ("重命名文件夹",self.folder_header.rename),None,
                        ("解散文件夹并保留素材",lambda:self.manage_folder(folder,True))]
        elif item.data(FOLDER):
            f=next(x for x in self.folders if x["id"]==item.data(FOLDER))
            items=[("打开文件夹",lambda:self.folder(f["id"]))]
            if (paths:=self.targets()):
                items.append(("将所选素材移到这里",lambda:self.organize(paths,f["id"])))
            items.extend([("重命名文件夹",lambda:self.view.rename(item,f["id"])),None,
                          ("解散文件夹并保留素材",lambda:self.manage_folder(f,True))])
        else:
            paths=self.targets(item)
            kind=item.data(CLASS)
            path=item.data(PATH)
            favorite=("取消收藏" if path in self.view.favorites else "收藏",lambda:self.toggle_favorite(path))
            if kind=="recording":
                items=self._organize_actions(paths)+[None,("插入到主轨",lambda:self.insert_item(item,"screen")),favorite]
                if path!=self.primary_recording:
                    items.append(("重命名录制",lambda:self.view.rename(item,path)))
                if path!=self.primary_recording or len(paths)>1:
                    items.extend([None,("移除所选素材" if len(paths)>1 else "从项目移除",lambda:self.remove(paths))])
            else:
                items=[]
                if not item.data(MISSING):
                    items.append(("添加到播放头",lambda:self.insert_item(item)))
                    if self.view.span(path) and kind in ("audio","video"):
                        items.append(("恢复整段",lambda:self._reset_range(path)))
                items.append(favorite)
                if not self.shared:
                    items.append(("重新关联",lambda:self.relink(path)))
                items.extend([("在资源管理器中显示",lambda:opener(Path(path).parent)),None])
                items+=self._organize_actions(paths)
                title="移除所选素材" if len(paths)>1 else "从素材库移除" if self.shared else "从素材箱移除"
                if self.shared and len(paths)==1 and kind!="video":
                    from .library_removal import owned_entry
                    from .library_notice import recycle_label
                    try:
                        if path not in storage.files_in(self.doc.data) and owned_entry(self.store,self.store.load(),path):
                            title=recycle_label("移到废纸篓")
                    except (OSError,ValueError,KeyError):
                        pass
                items.extend([None,(title,lambda:self.remove(paths))])
        return menu(self.view,items,self.view.viewport().mapToGlobal(point))
