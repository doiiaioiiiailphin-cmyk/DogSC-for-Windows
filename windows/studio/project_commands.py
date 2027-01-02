"""Application MCP scope. Editor tools remain bound to a separate, short-lived pipe."""
from pathlib import Path
from PySide6.QtCore import QEventLoop
from . import projects, storage, jobs


def absolute(value):
    if not isinstance(value,str) or not value or "\0" in value or not Path(value).is_absolute():
        raise ValueError("Expected an absolute local path.")
    result=Path(value).resolve()
    if result.drive.startswith("\\\\"):
        raise ValueError("Expected a local drive.")
    return result


def batch(args):
    values=args.get("paths")
    if not isinstance(values,list) or not values:
        raise ValueError("Provide a nonempty array of absolute local video or image paths.")
    return [absolute(value) for value in values]


def package(window):
    path=Path(window.source).resolve()
    return path.parent if path.name.casefold()=="project.json" else path


def validate(window,args):
    if "projectPath" in args and (not window or package(window)!=absolute(args["projectPath"])):
        raise ValueError("The active project changed. Check app_status and the intended project before continuing.")


def monitoring(name, args):
    """These calls remain available during an asynchronous project handoff."""
    return name in ("app_status", "recording_status") or (
        name == "recording_control" and isinstance(args, dict) and args.get("action") == "stop")


def available(host):
    return (host.project_available() and not host.switching and not getattr(host.bridge,"confirming",False)
            and not getattr(host.project_window,"sheet",None) and not getattr(host.editor,"_ai_job",None)
            and not getattr(host.editor,"_mcp_job",None) and not getattr(host.editor,"_preparing",None)
            and not getattr(getattr(host.editor,"_export_dialog",None),"task",None))


def status(host):
    can_switch=available(host)
    result=dict(running=True,canSwitchProject=can_switch,bundleID="DogSC.Windows",
                version=host.app.applicationVersion(),state="idle" if can_switch else "busy",editorReady=False)
    window=host.stage or host.editor
    importing=bool(host.stage and host.stage.busy)
    if (host.switching or host.quitting or host.busy and not importing or not window
            or getattr(window,"_closing",False) or getattr(window,"_manual_save",False)):
        return result
    empty=bool(host.stage)
    ready=not empty and host.bridge is not None and host.bridge.editor is window and host.bridge.server.isListening()
    return result | dict(state="importing" if importing else "empty" if empty else "ready" if ready else "opening",
                         editorReady=ready, projectPath=str(package(window)),title=window.doc.data["title"],
                         awaitingFirstImport=empty)


def background(work):
    loop=QEventLoop()
    output=[]
    def done(value,exc):
        output.append((value,exc))
        loop.quit()
    task=jobs.Job(work,lambda v:done(v,None),lambda e:done(None,e))
    loop.exec(QEventLoop.ProcessEventsFlag.ExcludeUserInputEvents)
    if not output:
        task.cancel()
        raise InterruptedError()
    result,error=output[0]
    if error:
        raise error
    return result


def list_projects(host,args):
    query=args.get("search","")
    offset=args.get("offset",0)
    limit=args.get("limit",50)
    if not isinstance(query,str) or type(limit)!=int or not 1<=limit<=200 or type(offset)!=int or offset<0:
        raise ValueError("Expected search text, an offset >= 0 and a limit from 1 to 200.")
    known=host.index.known()
    root=host.recordings
    records=background(lambda _,cancel:projects.scan(root,known,cancel))
    matches=sorted((r for r in records if query.casefold() in r.title.casefold()),key=lambda r:(-r.modified,r.id))
    folders={f["id"]:f["name"] for f in host.index.folders}
    current=host.stage or host.editor
    rows=[]
    for record in matches[offset:offset+limit]:
        info=host.index.details(record.source)
        rows.append(dict(title=record.title,path=str(record.source.parent),folder=folders.get(info.get("folder"),""),
                         favorite=bool(info.get("favorite")),active=bool(current and record.source==current.source)))
    return dict(projects=rows,total=len(matches),offset=offset)


def perform(host,name,args):
    if not isinstance(args,dict):
        raise ValueError("Invalid arguments.")
    if name=="app_status":
        return status(host)
    if host.quitting or ((host.switching or host.busy) and not monitoring(name, args)):
        raise RuntimeError("DogSC is closing or changing projects. Check app_status before continuing.")
    if name in ("recording_status","recording_prepare","recording_start","recording_control"):
        from recorder.agent_recording import perform as recording
        return recording(host,name,args)
    if name=="project_list":
        return list_projects(host,args)
    if name=="app_launch":
        show=args.get("showLibrary",False)
        if type(show)!=bool:
            raise ValueError("showLibrary must be a boolean.")
        recorder=args.get("showRecorder",False)
        if type(recorder)!=bool or show and recorder:
            raise ValueError("Choose either showRecorder or showLibrary with a boolean value.")
        if recorder:
            if not available(host):
                raise RuntimeError("DogSC is busy.")
            host.shell.show_bar(editor_open=host.editor is not None)
        elif show:
            if not available(host) or not host.show_library():
                raise RuntimeError("DogSC is busy.")
        elif host.project_window:
            host.project_window.front()
        elif host.editor or host.stage:
            host.raise_editor()
        elif host.status:
            host.status._foreground()
        return status(host)
    if host.stage:
        if name=="project_summary":
            return status(host)|dict(outputDuration=0,markers=[],media=0)
        if name=="media_list":
            if args.get("scope","project")!="project":
                raise ValueError("Shared media is available after the first import.")
            return []
        if name=="timeline_get":
            return dict(outputDuration=0,segments=[],markers=[],awaitingFirstImport=True)
        if name=="media_import":
            if not available(host):
                raise RuntimeError("DogSC is busy.")
            validate(host.stage,args)
            paths=batch(args)
            loop=QEventLoop()
            errors=[]
            host.stage.accept_files(paths,lambda e:(errors.append(e),loop.quit()))
            loop.exec()
            if not errors or errors[0] or not host.editor:
                raise RuntimeError(str(errors[0]) if errors else "First import did not complete.")
            return status(host)|dict(mainTrackItems=len(paths))
    if name not in ("project_open","project_create"):
        raise ValueError("No ready editor. Check app_status first.")
    if not available(host):
        raise RuntimeError("DogSC is busy. Finish the current operation and dismiss any dialogs first.")
    previous=host.editor or host.stage
    paths=[]
    host.switching=True
    try:
        if name=="project_create":
            ratio=args.get("aspectRatio","adaptive")
            fps=args.get("frameRate",60)
            title=args.get("title")
            if (ratio not in ("adaptive",*projects.RATIOS[1:]) or type(fps)!=int or fps not in (30,60)
                    or not isinstance(title,str) or not title.strip()):
                raise ValueError("Supply a title, a supported aspectRatio and 30 or 60 fps.")
            paths=batch(args) if "paths" in args else []
            root=host.recordings
            source=background(lambda progress,cancel:projects.create(root,title,"适应" if ratio=="adaptive" else ratio,
                                                                    fps,paths,cancel=cancel,progress=progress))
            host.index.remember(source)
        else:
            path=absolute(args.get("path"))
            source=path/"project.json"
            if path.suffix.lower() not in projects.SUFFIXES or not source.is_file():
                raise ValueError("No DogSC project at that path.")
            if not previous or previous.source!=source:
                background(lambda *_:storage.load(source))
        if (previous is not (host.editor or host.stage) or not host.project_available()
                or not host.open_file(source,_switch=True) or (host.editor or host.stage).source!=source):
            if name=="project_create":
                raise RuntimeError(f"Saved {source.parent} but could not confirm opening it. Check app_status or use project_open. Do not create it again.")
            raise RuntimeError(f"Could not confirm opening {source.parent}. Check app_status before continuing.")
    finally:
        host.switching=False
    result=status(host)
    if name=="project_create":
        result["mainTrackItems"]=len(paths)
    return result
