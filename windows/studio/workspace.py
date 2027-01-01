"""Window-local DogSC workspace metrics, panel state and source exchange."""
from pathlib import Path
from math import ceil
from tempfile import TemporaryDirectory
from PySide6.QtCore import QFile, QEvent
from PySide6.QtGui import QCursor
from PySide6.QtWidgets import QApplication, QFileDialog, QMessageBox
from .theme import menu,tr
from project_locations import exports, open_folder
from .dialogs import alerts,flag,opener,safe_name,Progress
from .document import clamp
from . import recordings,storage


def metrics(w,h,sw,sh):
    load=max((1320-w)/240,(820-h)/220,(2048-sw)/640,(1200-sh)/260)
    return int(clamp(load,0.,1.)*100+.5)/100


def panel_widths(width,library,inspector,prefer_library):
    budget=width-402
    shared=budget<631
    has_bin=library is not None and (inspector is None or not shared or prefer_library)
    has_inspector=inspector is not None and not (shared and has_bin)
    right=min(clamp(inspector,320,480),budget-(311 if has_bin else 60)) if has_inspector else 0
    left=min(61+clamp(library,250,480),budget-right) if has_bin else 60
    return int(left),int(right)


def panel_extent(preferred,height,t,user_height=0):
    """EditorWorkspaceLayout.timelineHeight, prior to backing pixel alignment."""
    surrounding=28-10*t
    budget=max(height-320+60*t-surrounding,170)
    maximum=max(150,height-338,min(302,height-252))
    if user_height>0:
        return min(max(user_height,150),maximum)
    compact=max(min(budget,height*.44),min(maximum,302))
    return min(maximum,ceil(preferred or (300-72*t)),budget+(compact-budget)*t)


def panel_height(preferred,height,t,user_height=0):
    return int(panel_extent(preferred,height,t,user_height)+.5)


def preferred_height(tracks,t):
    # EditorTimelineTransportUtilities. Round once, after adding fractional pitches.
    ruler=18+32-4*t
    controls=48-6*t
    overview=30-4*t
    return ruler+tracks+controls+overview+1+16*(1-t)


def export_sources(project,parent,progress=lambda x:None,cancel=lambda:False):
    parent=Path(parent).resolve(strict=True)
    name=safe_name(project["title"])+"-源文件"
    items=recordings.raw_sources(project)
    if not items:
        raise FileNotFoundError(project["title"])
    plans=[]
    for i,record in enumerate(items):
        relative=Path() if not i else Path(f"{i}-"+safe_name(record.get("name") or str(i)))
        for key,stem in (("path","屏幕"),("camera","摄像头"),("microphone","麦克风"),("pointer","鼠标"),("system_audio","系统声音")):
            if record.get(key):
                src=Path(record[key]).resolve(strict=True)
                suffix=src.suffix.lower() or (".m4a" if key in ("microphone","system_audio") else ".mov")
                plans.append((src,relative/(stem+suffix),src.stat().st_size))
    count=sum(length for _,_,length in plans)
    done=0
    with TemporaryDirectory(prefix=".DogSC-",dir=parent) as work:
        stage=Path(work)/"media"
        for src,relative,length in plans:
            target=stage/relative
            target.parent.mkdir(parents=True,exist_ok=True)
            with src.open("rb") as reader,target.open("xb") as writer:
                while block:=reader.read(2**20):
                    if cancel():
                        return None
                    writer.write(block)
                    done+=len(block)
                    progress(done/max(1,count))
            if target.stat().st_size!=length:
                raise OSError(str(src))
        if cancel():
            return None
        for n in range(1,100001):
            folder=parent/(name if n==1 else f"{name}-{n}")
            if folder.exists():
                continue
            try:
                stage.rename(folder)
            except FileExistsError:
                continue
            return folder
        raise FileExistsError(str(parent/name))


class Workspace:
    def _initial_layout(self):
        self._bin_shown=flag(self.settings,"window/library",True)
        self._inspector_shown=flag(self.settings,"window/inspector",True)
        # EditorView.prefersBin is window-local @State, initially false.
        self._prefers_bin=False
        self._library_width=self.settings.value("window/library_width",316,type=int)
        self._inspector_width=self.settings.value("window/inspector_width",322,type=int)
        self._timeline_height=self.settings.value("window/timeline_height",0,type=int)
        self._track_motion=None
        self._reflow=False

    def _layout_window(self):
        screen=QApplication.screenAt(QCursor.pos()) or QApplication.primaryScreen()
        area=screen.availableGeometry()
        self.resize(area.size())
        self.move(area.topLeft())
        stored=self.settings.value("window/geometry")
        if stored:
            self.restoreGeometry(stored)
        self.split.splitterMoved.connect(self._pane_drag)
        self.stack.splitterMoved.connect(self._bar_drag)
        for splitter in (self.split,self.stack):
            for n in range(1,splitter.count()):
                splitter.handle(n).installEventFilter(self)
                splitter.handle(n).setToolTip(tr("拖动调整宽度，双击恢复默认" if splitter is self.split
                                                  else "拖动调整时间线高度，双击恢复自动"))
        self.layout_ready=True
        self.reflow()

    def eventFilter(self,obj,event):
        if self.layout_ready and event.type()==QEvent.Type.MouseButtonDblClick:
            if obj is self.split.handle(1):
                self._library_width=316
            elif obj is self.split.handle(2):
                self._inspector_width=322
            elif obj is self.stack.handle(1):
                self._timeline_height=0
            else:
                return super().eventFilter(obj,event)
            self._store_panels()
            self.reflow()
            return True
        return super().eventFilter(obj,event)

    def _store_panels(self):
        for key,value in (("library",self._bin_shown),("inspector",self._inspector_shown),
                          ("library_width",self._library_width),
                          ("inspector_width",self._inspector_width),("timeline_height",self._timeline_height)):
            self.settings.setValue("window/"+key,value)

    def _pane_drag(self,pos,index):
        if self._reflow:return
        if index==1 and not self.library.isHidden():
            self._library_width=clamp(self.split.sizes()[0]-61,250,480)
        elif index==2 and not self.inspector.isHidden():
            self._inspector_width=clamp(self.split.sizes()[2],320,480)
        self._store_panels()

    def _bar_drag(self,pos,index):
        if not self._reflow:
            if self._track_motion:
                self._track_motion.stop()
            self._timeline_height=self.stack.sizes()[1]
            self._store_panels()

    def resizeEvent(self,event):
        super().resizeEvent(event)
        if self.layout_ready:self.reflow()

    def _set_track_extent(self, extent):
        # Snap the two outer edges independently, not the controls first.
        # The track origins still depend on the fractional compact budget.
        bottom=int(extent+.5)
        controls=48-6*self.timeline.compression
        self.bar.setFixedHeight(bottom-int(extent-controls+.5))
        self.timeline.panel_extent=extent
        return bottom

    def _track_frame(self, extent):
        if (self._timeline_height or self._full or self._focus_view is not None or
                not self.layout_ready or getattr(self,"is_closed",False)):
            self._track_motion.stop()
            return
        bottom=self._set_track_extent(extent)
        self.stack.setSizes([self.height()-54-bottom,bottom])
        self.timeline.update()

    def reflow_tracks(self):
        # EditorView.updatePreferredTimelineHeight -> performWorkspaceReflow
        # uses SpringMotion.standard. EditorTimelineLayout suppresses implicit
        # animations on the individual upper and lower rows. Keep those rows
        # live while moving the panel. Window and splitter drags stay direct.
        from ui_motion import Motion,reduced
        tl=self.timeline
        if (self._reflow or not self.layout_ready or self._timeline_height or
                self._full or self._focus_view is not None):
            return
        if (not self.isVisible() or tl.panel_extent is None or reduced() or
                tl.drag or tl.drag_line is not None):
            self.reflow()
            return
        t=tl.compression
        end=panel_extent(preferred_height(tl.natural_tracks_height(),t),self.height()-53,t)
        if self._track_motion is None:
            self._track_motion=Motion(self,"standard",self._track_frame)
        self._track_motion.play(end,start=tl.panel_extent)

    def reflow(self):
        if self._reflow or not self.layout_ready or self._full or self._focus_view is not None:
            return
        if self._track_motion:
            self._track_motion.stop()
        self._reflow=True
        try:
            size=self.screen().availableGeometry()
            w,h=self.width(),self.height()
            t=metrics(w,h,max(w,size.width()),max(h,size.height()))
            compact=w<1320
            self.assistant_toolbar.configure(w)
            for button in ("select","cut","hand","thumb","wave"):
                self.buttons[button].setFixedWidth(29 if compact else 35)
            for n,sep in enumerate(self.bar_seps):
                sep.setFixedWidth(5 if compact else 15)
                sep.setVisible(not (compact and n==1))
            self.zoom.setFixedWidth(64 if compact else 96)
            self.timeline.compression=t
            self.timeline.update()
            natural=preferred_height(self.timeline.natural_tracks_height(),t)
            extent=panel_extent(natural,h-53,t,self._timeline_height)
            bottom=self._set_track_extent(extent)
            if hasattr(self.monitor,"set_compression"):
                self.monitor.set_compression(t)
            left,right=panel_widths(w,self._library_width if self._bin_shown else None,
                                    self._inspector_width if self._inspector_shown else None,self._prefers_bin)
            if self._wide_view is not None:
                self.left.hide()
                self.inspector.hide()
                self.show_inspector.hide()
                self.stack.setSizes([h-54-bottom,bottom])
                return
            self.left.show()
            self.library.setVisible(left>60)
            self.divider.setVisible(left>60)
            self.rail.choose(self.library.section if left>60 else "")
            self.left.setMinimumWidth(311 if left>60 else 60)
            self.left.setMaximumWidth(541 if left>60 else 60)
            self.inspector.setVisible(bool(right))
            self.show_inspector.setVisible(not right)
            self.split.setSizes([left,max(400,w-left-right-1-int(bool(right))),right])
            self.stack.setSizes([h-54-bottom,bottom])
        finally:
            self._reflow=False

    def activate_page(self,k):
        if self.library.section==k and self.library.isVisible():
            self.collapse_library()
        else:
            self.switch(k)

    def switch(self,k):
        self.library.switch(k)
        if not self._bin_shown or not self.library.isVisibleTo(self):
            self._bin_shown=True
            self._prefers_bin=True
            self._store_panels()
        self.reflow()
        if k=="assistant":
            self.library.ask.setFocus()

    def collapse_library(self):
        if self.library.media:self.library.media.player.pause()
        self._bin_shown=False
        self._prefers_bin=False
        self._store_panels()
        self.reflow()

    def inspector_visible(self,on):
        self._inspector_shown=on
        self._prefers_bin=not on
        self._store_panels()
        self.reflow()

    def can_delete_project(self):
        origin=self.origin or getattr(self,"_opened_package",None)
        if not origin or self._manual_save or getattr(self.voiceover,"active",False):
            return False
        origin=Path(origin)
        return (origin.name=="project.json" and origin.parent.suffix.lower()==".dogscproject"
                and origin.is_file() and not origin.is_symlink()
                and (self.origin is not None or self._opened_signature is not None)
                and origin.parent.is_dir() and not origin.parent.is_symlink()
                and not getattr(origin.parent,"is_junction",lambda:False)()
                and hasattr(self,"monitor") and self.monitor.canvas.crop is None
                and not getattr(getattr(self,"_export_dialog",None),"task",None))

    def delete_project(self):
        if not self.can_delete_project():
            return
        self.monitor.pause()
        from .app_dialog import confirm_delete_project
        if not confirm_delete_project(self) or not self.can_delete_project():
            return
        self.finish_autosave()
        try:
            file=Path(self.origin or self._opened_package)
            storage.check_version(file,self._saved_signature if self.origin else self._opened_signature)
            folder=file.parent.resolve(strict=True)
            if not QFile.supportsMoveToTrash() or folder!=file.parent.absolute() or file.is_symlink():
                raise OSError(str(folder))
            self.background_export.pause()
            result=QFile.moveToTrash(str(folder))
            if not (result[0] if isinstance(result,tuple) else result):
                raise OSError(str(folder))
        except Exception as exc:
            alerts(self,"删除失败",exc)
            return
        self.host.remove_recent(self.source)
        self.host.forget_recovery(self.source)
        self._force=True
        self.close()

    def project_menu(self,where):
        from .editor_tools import action_menu
        directory=exports(self.settings)
        return action_menu(where,"项目",[("打开项目…",lambda:self.invoke("open")),
                    ("打开导出文件夹",lambda:open_folder(directory)),None,
                    ("导出项目源文件…",lambda:self.save_sources(directory)) if recordings.raw_sources(self.doc.data) else ("导出项目源文件…",None),
                    None,("键盘快捷键",lambda:self.invoke("shortcuts"),"keyboard"),None,
                    ("删除当前项目…",self.delete_project if self.can_delete_project() else None,"trash")])

    def save_sources(self,directory):
        parent=QFileDialog.getExistingDirectory(self,tr("选择源文件导出文件夹"),str(directory))
        if not parent:return
        try:
            out=Progress.run(self,tr("导出项目源文件…"),lambda p,c:export_sources(self.doc.data,parent,p,c))
            if out:opener(out)
        except Exception as exc:
            alerts(self,"导出失败",exc)

    def paste_sticker(self):
        from .document import uid
        image = QApplication.clipboard().image()
        if image.isNull():
            return False
        folder = self.host.data / "pasted"
        folder.mkdir(exist_ok=True)
        file = folder / (uid()+".png")
        if not image.save(str(file)):
            raise OSError(tr("无法保存图片"))
        self.add_media(file, self.doc.position, "sticker")
        return True

    def canvas_menu(self):
        cb=QApplication.clipboard()
        def picture():
            filename,_=QFileDialog.getOpenFileName(self,tr("导入贴图…"),"","*.png *.jpeg *.jpg *.heic *.bmp *.webp *.avif *.tif *.tiff")
            if filename:self.add_media(filename,self.doc.position,"sticker")
        from .editor_tools import action_menu
        return action_menu(self.monitor.plus,"添加到画面",[("柔化或突出",lambda:self.invoke("blur"),"camera.metering.spot"),
                           ("导入贴图…",picture,"photo.badge.plus"),
                           ("粘贴图片",self.paste_sticker if cb.mimeData() and cb.mimeData().hasImage() else None,"doc.on.clipboard")])
