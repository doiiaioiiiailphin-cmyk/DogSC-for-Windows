"""ProjectLibraryWindow and per-page navigation, catalog and selection state."""
from __future__ import annotations
from dataclasses import dataclass
import re
import subprocess
from PySide6.QtCore import Qt, QEvent, QTimer
from PySide6.QtGui import QKeySequence, QShortcut
from . import jobs, projects
from .theme import ink, tr, MenuLiteral
from .timeline_menu import menu
from .project_widgets import Window, HistoryButton, button, search
from .project_art import Artwork
from .project_trace import Trace
from .project_sheets import FolderSheet, NewProject, RemoveFolder
from .project_view import ProjectView

SORTS=("最近修改","最近打开","名称")
HEADINGS={"home":"最近打开","all":"全部项目","recent":"最近打开","favorites":"已收藏"}


@dataclass
class Page:
    scope: str="home"
    query: str=""
    grid: bool=False
    expanded: str|None=None
    sort: str=SORTS[0]


class Library(Window):
    def __init__(self,host):
        super().__init__(host,tr("项目库"),1000,640,(805,540),57)
        self.setObjectName("projectLibrary")
        self.index=host.index
        if not hasattr(self.index,"art"):
            self.index.art=Artwork(self.index)
        self.art=self.index.art
        self.page=Page()
        self.past=[]
        self.future=[]
        self.records=[]
        self.results=[]
        self.members={}
        self.traces={}
        self.pending={}
        self.loaded_positions={}
        self.loaded=False
        self.listing_revision=None
        self.dead=False
        self.generation=0
        self.selected=set()
        self.anchor=None
        title=button(self,"项目库",self.home,"projects",size=16,icon_size=17,spacing=8,bold=True,tip="返回项目库")
        self.head.addWidget(title)
        from .theme import row
        history=row(None,0,2)
        self.arrows=[]
        for step,tip,mark in ((-1,"后退","chevronLeft"),(1,"前进","chevron")):
            w=HistoryButton(self,step,tip,mark)
            history.addWidget(w)
            self.arrows.append(w)
        self.head.addLayout(history)
        self.head.addStretch(1)
        self.search=search(self.header,"搜索项目",True)
        self.search.setFixedSize(176,31)
        self.search.textChanged.connect(self.filter)
        self.head.addWidget(self.search)
        self.pick=button(self,"打开项目",lambda:self.open_project(None),"folder",spacing=7)
        self.head.addWidget(self.pick)
        self.new=button(self,"新建项目",self.new_project,"plus",spacing=7,primary=True)
        self.new.setFixedSize(103 if ink.language=="zh" else 135,33)
        self.new.setAccessibleIdentifier("library.newProject")
        self.head.addWidget(self.new)
        self.head.addWidget(self.header.caption)
        self.view=ProjectView(self)
        self.body.addWidget(self.view,1)
        self.view.setFocus()
        for key,fn in [("Ctrl+[",lambda:self.travel(-1)),("Ctrl+]",lambda:self.travel(1)),
                       ("Alt+Left",lambda:self.travel(-1)),("Alt+Right",lambda:self.travel(1)),
                       ("Ctrl+O",self.pick.click),("Ctrl+W",self.close)]:
            QShortcut(QKeySequence(key),self,activated=lambda fn=fn:None if self.sheet else fn())
        self.refresh()
        self.reload()

    def refresh_appearance(self):
        other=Library(self.host)
        other.past,other.future=self.past,self.future
        other.records,other.loaded=self.records,self.loaded
        other.listing_revision=self.listing_revision
        other.traces=self.traces
        other.show_page(self.page)
        other.selected,other.anchor=set(self.selected),self.anchor
        if self.search.hasFocus():
            other.search.setFocus()
            other.search.setCursorPosition(self.search.cursorPosition())
        if self.sheet:
            self.sheet.restore_into(other)
        for key in ("side","shelf","scroll"):
            bar=getattr(other.view,key)
            value=getattr(self.view,key).value()
            QTimer.singleShot(0,bar,lambda bar=bar,value=value:bar.setValue(value))
        self.host.project_window=other
        self.replace_with(other)

    @property
    def folder_id(self):
        return None if self.page.scope in HEADINGS else self.page.scope

    @property
    def heading(self):
        if self.page.scope=="home" and self.page.query.strip():
            return tr("搜索结果")
        if self.folder_id:
            return next((f["name"] for f in self.index.folders if f["id"]==self.folder_id),"")
        return tr(HEADINGS[self.page.scope])

    def sample(self,id,compact=False):
        members=self.members.get(id,[])
        if members:
            item=members[0]
            trace=None if compact else self.trace(item)
            return (getattr(trace,"first",None),item.title,trace.markers[0] if trace and trace.markers else None)

    def reload(self):
        self.generation+=1
        gen=self.generation
        revision=self.index.listing_revision
        known=self.index.known()
        root=self.host.recordings
        def loaded(records):
            if self.dead or gen!=self.generation:
                return
            if revision!=self.index.listing_revision:
                self.reload()
                return
            self.listing_revision=revision
            self.records=self.index.order(records)
            self.loaded=True
            self.refresh()
        self.run("listing",lambda progress,cancel:projects.scan(root,known,cancel),loaded,lambda exc:loaded([]))

    def run(self,key,fn,ok,fail=None):
        if key in self.pending:
            self.pending[key].cancel()
        def complete(value,callback):
            if self.dead or self.pending.get(key) is not task:
                return
            self.pending.pop(key)
            if callback:
                callback(value)
            self.view.update()
        task=jobs.Job(fn,lambda result:complete(result,ok),lambda exc:complete(exc,fail),executor=jobs.thumb_pool)
        self.pending[key]=task

    def trace(self,item,expanded=False):
        entry=self.index.details(item.source)
        if "identity" in entry:
            pos=entry.get("time",0.) if entry["identity"]==item.identity else 0.
        else:
            if item.id not in self.loaded_positions:
                self.loaded_positions[item.id]=self.host.settings.value(
                    "positions/"+jobs.fingerprint(str(item.source).casefold()),0.,type=float)
            pos=self.loaded_positions[item.id]
        token=(item.id,item.modified,pos)
        t=self.traces.get(token)
        if t is None and token not in self.pending:
            self.run(token,lambda _,cancel:Trace.read(item,pos) if not cancel() else None,
                     lambda value:self.traces.__setitem__(token,value),
                     lambda e:self.traces.__setitem__(token,Trace(0,0,[],[],[],0,error=str(e))))
        if t and expanded and t.duration:
            for name,read in [("frames",t.samples),("peaks",t.waveform)]:
                if not getattr(t,name) and (token,name) not in self.pending:
                    self.run((token,name),lambda _,cancel,read=read:read(cancel),
                             lambda data,n=name:setattr(t,n,data or (None,) if n=="frames" else data or (0.,)),
                             lambda e,n=name:setattr(t,n,(None,) if n=="frames" else (0.,)))
        return t

    def refresh(self,reset=False):
        scope=self.page.scope
        q=self.page.query.strip().casefold()
        self.members={f["id"]:[] for f in self.index.folders}
        items=[]
        for r in self.records:
            info=self.index.details(r.source)
            folder=info.get("folder")
            if folder in self.members:
                self.members[folder].append(r)
            if scope=="favorites" and not info.get("favorite") or self.folder_id and folder!=scope:
                continue
            if q in r.title.casefold():
                items.append(r)
        if scope=="home" and not q:
            items=items[:8]
        elif scope=="recent":
            items=items[:20]
        elif self.page.sort==SORTS[0]:
            items.sort(key=lambda r:r.modified,reverse=True)
        elif self.page.sort==SORTS[2]:
            items.sort(key=lambda r:[int(x) if x.isdigit() else x for x in re.split(r"(\d+)",r.title.casefold())])
        if self.view.press and [r.id for r in items]!=[r.id for r in self.results]:
            self.view.cancel()
        self.results=items
        self.selected.intersection_update(i.id for i in items)
        if self.anchor not in self.selected:
            self.anchor=None
        self.update_history()
        self.view.refresh(reset)

    def update_history(self):
        self.arrows[0].setEnabled(bool(self.past) and not self.view.drag)
        self.arrows[1].setEnabled(bool(self.future) and not self.view.drag)

    def show_page(self,page):
        self.view.cancel()
        self.page=page
        self.selected.clear()
        self.search.blockSignals(True)
        self.search.setText(page.query)
        self.search.blockSignals(False)
        self.search.reset_btn.setVisible(bool(page.query))
        self.view.setFocus()
        self.refresh(True)

    def visit(self,scope):
        if scope!=self.page.scope:
            self.past.append(self.page)
            self.future.clear()
            self.show_page(Page(scope,grid=scope not in HEADINGS or self.page.grid,sort=self.page.sort))

    def home(self):
        self.visit("home")
        self.search.clear()

    def travel(self,step):
        stack,dest=(self.past,self.future) if step<0 else (self.future,self.past)
        if stack and not self.view.press and not self.sheet:
            dest.append(self.page)
            self.show_page(stack.pop())

    def filter(self,query):
        self.view.cancel()
        self.page.query=query
        self.selected.clear()
        self.refresh(True)

    def select(self,item,mods):
        add=mods & Qt.KeyboardModifier.ControlModifier
        ids=[r.id for r in self.results]
        anchor=self.anchor or next((id for id in ids if id in self.selected),None)
        if mods & Qt.KeyboardModifier.ShiftModifier and anchor in ids:
            a,b=sorted((ids.index(anchor),ids.index(item.id)))
            self.selected=(self.selected if add else set()).union(ids[a:b+1])
            self.anchor=anchor
        elif add and item.id in self.selected:
            self.selected.remove(item.id)
            if self.anchor==item.id:
                self.anchor=None
        else:
            self.selected=(self.selected if add else set())|{item.id}
            self.anchor=item.id
        self.view.update()

    def move_projects(self,ids,target):
        if self.listing_revision!=self.index.listing_revision:
            self.reload()
            return
        records=[r for r in self.results if r.id in ids]
        if len(records)==len(ids) and all(r.source.is_file() for r in records):
            self.index.assign([r.source for r in records],target)
            self.refresh()

    def new_project(self):
        if not self.sheet and self.host.project_available():
            NewProject(self)

    def edit_folder(self,f=None):
        if not self.sheet:
            FolderSheet(self,f)

    def remove_folder(self,f):
        if not self.sheet:
            RemoveFolder(self,f)

    def confirm_remove_folder(self,f):
        self.index.remove(f)
        self.past=[p for p in self.past if p.scope!=f["id"]]
        self.future=[p for p in self.future if p.scope!=f["id"]]
        if self.folder_id==f["id"]:
            self.show_page(self.past.pop() if self.past else Page(grid=self.page.grid,sort=self.page.sort))
        else:
            self.refresh()

    def favorite(self,item):
        self.index.favorite(item.source)
        self.refresh()

    def open_project(self,source):
        if not self.sheet and self.host.project_available():
            self.host.open_file(source)

    def actions(self,target,point=None,*,anchor=None):
        if isinstance(target,dict):
            choices=[("打开",lambda:self.visit(target["id"])),("编辑文件夹",lambda:self.edit_folder(target)),
                     None,("移除文件夹",lambda:self.remove_folder(target))]
        else:
            info=self.index.details(target.source)
            ids=set(self.selected) if target.id in self.selected else {target.id}
            folders=[(MenuLiteral(f["name"]),lambda id=f["id"]:self.move_projects(ids,id),
                      "check" if len(ids)==1 and info.get("folder")==f["id"] else "folder")
                     for f in self.index.folders]
            if info.get("folder") or len(ids)>1:
                folders.append(("移出文件夹",lambda:self.move_projects(ids,None)))
            choices=[("打开项目",lambda:self.open_project(target.source)),
                     ("取消收藏" if info.get("favorite") else "收藏",lambda:self.favorite(target)),
                     ("移到文件夹",folders if self.index.folders else None),None,
                     ("在文件资源管理器中显示" if ink.language=="zh" else "Show in File Explorer",
                      lambda:subprocess.Popen(["explorer.exe","/select,",str(target.source.parent)]))]
        return menu(self.view,choices,point,anchor=anchor)

    def changeEvent(self,event):
        super().changeEvent(event)
        if event.type()==QEvent.Type.ActivationChange and hasattr(self,"view") and not self.dead:
            if self.isActiveWindow() and self.loaded and not self.sheet:
                self.reload()
            else:
                self.view.cancel()

    def keyPressEvent(self,event):
        k=event.key()
        if self.sheet:
            self.sheet.keyPressEvent(event)
        elif self.search.hasFocus():
            super().keyPressEvent(event)
        elif k==Qt.Key.Key_Escape:
            if not self.view.cancel():
                self.selected.clear()
                self.anchor=None
                self.view.update()
        elif self.view.press:
            event.ignore()
        elif event.matches(QKeySequence.StandardKey.SelectAll):
            self.selected={r.id for r in self.results}
            self.anchor=self.results[0].id if self.results else None
            self.view.update()
        elif (k in (Qt.Key.Key_Return,Qt.Key.Key_Enter) and len(self.selected)==1 and not event.isAutoRepeat()
              and not (event.modifiers() & ~Qt.KeyboardModifier.KeypadModifier)):
            self.open_project(next(r.source for r in self.results if r.id in self.selected))
        else:
            super().keyPressEvent(event)

    def closeEvent(self,event):
        if self.sheet and self.sheet.busy:
            event.ignore()
            return
        self.dead=True
        for job in self.pending.values():
            job.cancel()
        self.pending.clear()
        super().closeEvent(event)
        if self.host.project_window is self:
            self.host.project_window=None
            if self.host.return_bar and not self.host.busy and not self.host.quitting:
                self.host.shell.show_bar(bool(self.host.editor or self.host.stage))
