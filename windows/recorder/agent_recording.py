"""Automation of a visible recording bar, using the same capture lifecycle."""
from __future__ import annotations

from time import monotonic
from uuid import UUID, uuid4

from PySide6.QtWidgets import QApplication

from .selection import Selector, Target


_WRONG_RUN = "This automation take is not current. Manual recordings and other takes were left unchanged."
_EXPIRED = ("Recording plan expired or changed. Nothing started. Recheck recording_status "
            "and the user's requested target and tracks.")
_STATES = {
    "discovering":"selecting", "selecting":"selecting", "countdown":"preparing", "starting":"preparing",
    "recording":"recording", "paused":"paused", "stopping":"finishing", "review":"completed", "handoff":"opening",
}


def _id(params, key):
    try:
        return str(UUID(str(params.get(key))))
    except ValueError:
        raise ValueError(f"Use the current {key} returned by DogSC.") from None


def _visible(shell):
    return bool(shell.bar and shell.bar.isVisible() and not shell.bar.isMinimized())


def _busy(host):
    shell, editor = host.shell, host.editor
    return (host.busy or host.quitting or host.switching or shell.dialog or shell.settings_dialog
            or shell.studio or shell.popup or shell._handing_off or QApplication.activeModalWidget()
            or getattr(editor, "_closing", False) or getattr(editor, "_manual_save", False)
            or getattr(editor, "_ai_job", None) or getattr(editor, "_mcp_job", None)
            or getattr(getattr(editor, "_export_dialog", None), "task", None)
            or getattr(getattr(editor, "voiceover", None), "active", False))


def _ready(host):
    return host.shell.phase == "setup" and _visible(host.shell) and not _busy(host)


def _target(shell, displays):
    target = shell._prepared_target or shell._framed_window
    if not target or target.mode != shell.mode:
        return None
    if target.mode == "window":
        matched = shell._resolve_window(target)
        if not matched:
            return None
        if shell.prefs.get("system_audio") and shell.prefs.get("audio_scope") == "window" and not matched[1]:
            return None
        shell.window_application = matched[1]
    elif not any(str(d.id) == target.target_id and d.rect == target.display_rect and
                 getattr(d, "display_name", "") == target.display_name for d in displays):
        return None
    if shell.prefs.get("system_audio") and shell.prefs.get("audio_scope") == "window" and target.mode != "window":
        return None
    return target


def _prepare(host, params):
    shell = host.shell
    if not _ready(host):
        raise ValueError("Show the DogSC recording bar and finish setup before selecting a recording target.")
    source = params.get("source")
    if source not in ("window", "display", "area"):
        raise ValueError("Use window, display or area.")
    ident = params.get("targetId")
    if "targetId" in params and (source == "area" or type(ident) is not int or not 0 < ident < 2**64):
        raise ValueError("A window or display targetId must be a positive integer.")
    if shell.prefs.get("system_audio") and shell.prefs.get("audio_scope") == "window" and source != "window":
        raise ValueError("Select a window or change the visible audio scope in DogSC first.")
    shell._recording_plan = None
    mode = "region" if source == "area" else source
    displays = shell.backend.list_displays()
    windows = shell.backend.list_windows() if mode == "window" else []

    def selected(target):
        if shell.phase == "selecting":
            shell.selector = None
            shell._set_phase("idle")
            shell.show_bar(shell.editor_open)
        if not _ready(host):
            return
        shell.set_mode(mode)
        shell._forget_window()
        shell._prepared_target = target
        if mode == "window":
            shell._framed_window = target
            shell.refresh_window_app()

    if mode != "display" and ident is None:
        # Explicit, visible framing only. Confirm returns to Setup, never Start.
        picker = Selector(shell, mode, displays, windows, selected, shell.cancel_selection, frame_only=True)
        shell.set_mode(mode)
        shell._forget_window()
        shell._finish_guide()
        shell.bar.remember_position()
        shell.bar.hide()
        shell.bar.shortcut.hide()
        shell.selector = picker
        shell._set_phase("selecting")
        try:
            picker.show()
        except Exception:
            shell.cancel_selection()
            raise
        return
    if mode == "display":
        display = next((d for d in displays if str(d.id) == str(ident) or
                        (ident is None and len(displays) == 1)), None)
        if display is None:
            raise ValueError("Choose a display ID from recording_status.")
        selected(Target(mode, str(display.id), display.name, display_name=getattr(display, "display_name", ""),
                        display_rect=display.rect))
    else:
        window = next((w for w in windows if str(w.id) == str(ident) and w.pid), None)
        if window is None:
            raise ValueError("Choose an available window.")
        target = Target(mode, str(window.id), window.name, window_pid=window.pid)
        matched = shell._resolve_window(target)
        if not matched:
            raise ValueError("The requested window is unavailable.")
        if shell.prefs.get("system_audio") and shell.prefs.get("audio_scope") == "window" and not matched[1]:
            raise ValueError(shell.t("没有找到所选窗口所属的 App", "Could not find the app for the selected window."))
        selected(target)


def _status(host):
    shell = host.shell
    info = dict(visible=_visible(shell), canStart=False, editorReady=False)
    if shell.phase == "setup":
        info["state"] = "needsSetup"
        if _ready(host):
            displays = shell.backend.list_displays()
            info["displays"] = [dict(id=int(d.id), name=d.name, width=d.rect[2], height=d.rect[3])
                                for d in displays if str(d.id).isdecimal()]
            target = _target(shell, displays)
            if target:
                opts = shell.prefs.capture_options(target)
                identity = (target, opts, shell.prefs.get("countdown"), shell.prefs.folder, shell.prefs.title,
                            shell.prefs.get("hide_desktop"), shell.prefs.get("hide_taskbar"))
                plan = getattr(shell, "_recording_plan", None)
                if not plan or plan[1] != identity or monotonic() >= plan[2]:
                    plan = shell._recording_plan = (str(uuid4()), identity, monotonic()+60)
                info.update(state="ready", canStart=True, planId=plan[0], target=target.name,
                            source="area" if target.mode == "region" else target.mode, frameRate=opts["fps"],
                            microphone=opts["microphone"] is not None, camera=opts["camera"] is not None,
                            systemAudio=opts["system_audio"])
                if opts["system_audio"]:
                    info["systemAudioScope"] = "selectedApplication" if opts["audio_scope"] == "window" else "all"
                if str(target.target_id).isdecimal():
                    info["windowId" if target.mode == "window" else "displayId"] = int(target.target_id)
                if shell.window_application:
                    info["application"] = shell.window_application
                if target.region:
                    info["area"] = dict(zip(("x", "y", "width", "height"), target.region))
                return info
        shell._recording_plan = None
        return info | {"message": "Show the DogSC recording bar and select a target."}
    shell._recording_plan = None
    phase = _STATES.get(shell.phase, "needsSetup")
    if shell._changing_pause:
        phase = "transitioning"
    if shell.phase == "starting" and shell._stop_requested:
        phase = "finishing"
    info.update(state=phase, controlled=False)
    receipt = getattr(shell, "_agent_take", None)
    if not receipt:
        return info
    run = receipt[1]
    if shell._recording_id == run and shell.phase in _STATES and phase != "selecting":
        info.update(controlled=True, recordingId=run)
        if shell.phase == "review":
            info.update(projectPath=str(shell.result.screen.parent.parent), canEdit=not _busy(host))
            if shell.result.warnings:
                info["warning"] = "\n".join(shell.result.warnings)
    elif shell._completed_recording and shell._completed_recording[0] == run and shell._completed_recording[2]:
        from studio.project_commands import package
        if host.editor and package(host.editor) == shell._completed_recording[1]:
            ready = bool(host.bridge and host.bridge.editor is host.editor and host.bridge.server.isListening())
            info.update(controlled=True, recordingId=run, state="editorReady" if ready else "opening",
                        projectPath=str(shell._completed_recording[1]), canEdit=False, editorReady=ready)
    return info


def perform(host, name, params):
    """External MCP only. A retry identifies the same plan, not a second take."""
    shell = host.shell
    if name == "recording_prepare":
        _prepare(host, params)
        return _status(host)
    info = _status(host)
    previous = getattr(shell, "_agent_take", None)
    if name == "recording_status":
        if "recordingId" in params:
            run = _id(params, "recordingId")
            if not previous or previous[1] != run:
                raise ValueError(_WRONG_RUN)
            if info.get("recordingId") != run:
                return dict(state="ended", recordingId=run, editorReady=False,
                            message=shell._last_error or "The take is no longer current.")
        return info
    if name == "recording_start":
        plan = _id(params, "planId")
        if previous and previous == (plan, info.get("recordingId")):
            return info
        if not info["canStart"] or info.get("planId") != plan:
            raise ValueError(_EXPIRED)
        target = shell._recording_plan[1][0]
        shell._recording_plan = None
        shell._finish_guide()
        shell.bar.remember_position()
        shell.capture_chosen(target)
        if not shell._recording_id or shell.phase not in ("countdown", "starting", "recording"):
            raise ValueError(shell._last_error or "DogSC could not start the selected recording.")
        shell._agent_take = plan, shell._recording_id
    elif name == "recording_control":
        if _id(params, "recordingId") != info.get("recordingId") or not info.get("controlled"):
            raise ValueError(_WRONG_RUN)
        action = params.get("action")
        if action == "stop":
            if shell.phase == "countdown":
                shell.cancel_countdown()
            elif shell.phase in ("starting", "recording", "paused"):
                shell.stop()
        elif action in ("pause", "resume"):
            if shell.phase not in ("recording", "paused"):
                raise ValueError("The take is not recording.")
            if not shell._changing_pause and (shell.phase == "paused") != (action == "pause"):
                shell.toggle_pause()
        elif action == "edit":
            if info["state"] in ("editorReady", "opening"):
                return info
            if not info.get("canEdit"):
                raise ValueError("Wait for the take to finish and resolve any open dialog before editing it.")
            shell.complete("edit")
        else:
            raise ValueError("Use pause, resume, stop or edit.")
    else:
        raise ValueError("Unknown recording command.")
    return _status(host)
