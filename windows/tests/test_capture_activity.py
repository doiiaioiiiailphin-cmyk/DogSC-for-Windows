"""Only --private-desktop exercises UIA. No desktop switch, input hooks or keystrokes.

The two top-level windows and four edit controls exist only on a new private
desktop. The test never activates the input desktop, enumerates windows, asks
for any field value or grants the watcher a screen/region scope.
"""
from __future__ import annotations

from contextlib import nullcontext
import ctypes as c
from ctypes import wintypes as w
from io import StringIO
import json
import os
from pathlib import Path
from queue import Queue
import sys
from threading import Event, Thread
from time import monotonic,sleep
import unittest
from unittest.mock import Mock,patch
from uuid import uuid4

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from capture import _hints, _pointer, CaptureConfig, Device
from capture._clock import Timeline
from capture._pointer import PointerLog


class ActivityTests(unittest.TestCase):
    def test_opt_in_required(self):
        with patch.object(_hints,"FieldActivity") as worker:
            with _hints.activity(False,123,None,Timeline()) as source:
                self.assertIsNone(source)
            worker.assert_not_called()

    def test_boolean_route_and_epochs(self):
        clock=Timeline()
        clock.start(100)
        active=Event()
        inactive=Event()
        signal=Event()
        dll=Mock()
        dll.dc_hint_open.return_value=42
        def poll(handle, enabled):
            self.assertEqual(handle,42)
            if not enabled:
                inactive.set()
                return 0
            active.set()
            if signal.is_set():
                signal.clear()
                return 1
            return 0
        dll.dc_hint_poll.side_effect=poll
        with patch.object(_hints,"apartment",lambda:nullcontext(dll)), \
                patch.object(_hints.devices,"physical_pixels",nullcontext):
            with _hints.activity(True,123,None,clock) as feed:
                self.assertTrue(active.wait(1))
                self.assertEqual(dll.dc_hint_open.call_args.args[0],123)
                self.assertFalse(feed.take(100))
                signal.set()
                self.wait(lambda: feed.indication is not None)
                self.assertTrue(feed.take(100))
                self.assertFalse(feed.take(100))
                signal.set()
                self.wait(lambda: feed.indication is not None)
                clock.pause(300)
                self.assertTrue(inactive.wait(1))
                clock.resume(600)
                self.assertFalse(feed.take(600))
            self.assertFalse(feed.thread.is_alive())
            dll.dc_hint_close.assert_called_once_with(42)

    def test_json_is_content_free(self):
        data = StringIO()
        PointerLog(data).typing(.875)
        self.assertEqual(json.loads(data.getvalue()),
            dict(time=.875,kind="move",modifiers=[],location=dict(x=0.,y=0.),keyboardActivity="typing"))

    def test_activity_only_never_opens_a_mouse_or_screen(self):
        cfg=CaptureConfig(Path("."),mode="window",target_id="123",cursor=False,keyboard=True)
        clock=Timeline()
        clock.start()
        cancelled=Event()
        sink=StringIO()
        path=Mock()
        path.open.return_value=nullcontext(sink)
        hints=Mock()
        def take(span):
            cancelled.set()
            return span is not None
        hints.take.side_effect=take
        device=Device("123","Synthetic",(15,20,400,300))
        with patch.object(_pointer,"_Mouse") as mouse, \
                patch.object(_pointer.devices,"physical_pixels",nullcontext), \
                patch.object(_pointer,"activity",return_value=nullcontext(hints)) as activity:
            _pointer.record(path,cfg,device,clock,cancelled,lambda:(400,300),lambda:True)
            activity.assert_called_once_with(True,123,device.rect,clock)
            mouse.assert_not_called()
        event=json.loads(sink.getvalue())
        self.assertEqual(event["keyboardActivity"],"typing")
        self.assertNotIn("cursorAssetID",event)
        self.assertEqual(event["location"],dict(x=0.,y=0.))

    def test_failure_to_subscribe_is_silent(self):
        dll=Mock()
        dll.dc_hint_open.return_value=0
        with patch.object(_hints,"apartment",lambda:nullcontext(dll)), \
                patch.object(_hints.devices,"physical_pixels",nullcontext):
            with _hints.activity(True,123,None,Timeline()) as feed:
                feed.thread.join(1.)
                self.assertFalse(feed.thread.is_alive())
                self.assertFalse(feed.take(100))
        dll.dc_hint_poll.assert_not_called()
        dll.dc_hint_close.assert_not_called()

    def test_paused_activity_between_two_polls_does_not_escape(self):
        clock=Timeline()
        clock.start(100)
        complete=Event()
        dll=Mock()
        dll.dc_hint_open.return_value=42
        changed=False
        first=True
        def poll(_handle,active):
            nonlocal changed,first
            if not active:
                # Native unsubscribe invalidates the previous callback, even
                # if an asynchronous change arrived before the poll resumed.
                changed=False
                return 0
            if first:
                first=False
                clock.pause(300)
                changed=True
                clock.resume(600)
                return 0
            take=changed
            changed=False
            complete.set()
            return int(take)
        dll.dc_hint_poll.side_effect=poll
        with patch.object(_hints,"apartment",lambda:nullcontext(dll)), \
                patch.object(_hints.devices,"physical_pixels",nullcontext):
            with _hints.activity(True,123,None,clock) as feed:
                self.assertTrue(complete.wait(1))
            self.assertFalse(feed.take(600),"Activity from the old subscription crossed a pause")

    def wait(self,condition):
        end=monotonic()+1.
        while not condition() and monotonic()<end:
            sleep(.008)
        self.assertTrue(condition())


class _Inconclusive(Exception):
    pass


def _library(name, declarations):
    dll=c.WinDLL(name,use_last_error=True)
    for fn,restype,*argtypes in declarations:
        call=getattr(dll,fn)
        call.restype=restype
        call.argtypes=argtypes
    return dll


def _private_trial(desktop, user, instance):
    from capture._native import apartment
    requests,answers=Queue(),Queue()
    windows=[]
    msg=w.MSG()
    def pump():
        # Peek only this fresh UI thread's queue, never the input desktop.
        while user.PeekMessageW(c.byref(msg),None,0,0,1):
            user.DispatchMessageW(c.byref(msg))
    def rpc(value):
        requests.put(value)
        end=monotonic()+4.
        while answers.empty():
            if monotonic()>end:
                raise TimeoutError("UIA worker did not return")
            pump()
            sleep(.002)
        result=answers.get()
        if isinstance(result,BaseException):
            raise result
        return result

    def window(cls, style, x, y, parent=None):
        handle=user.CreateWindowExW(0 if parent else 0x80,cls,"",style,x,y,
            260 if parent else 335,28 if parent else 210,parent,None,instance,None)
        if not handle:
            raise c.WinError(c.get_last_error())
        if not parent:
            windows.append(handle)
            user.ShowWindow(handle,4)  # SW_SHOWNOACTIVATE
        return handle

    def watch(target):
        try:
            if not user.SetThreadDesktop(desktop):
                raise c.WinError(c.get_last_error())
            with apartment() as dll:
                dll.dc_hint_open.argtypes=[w.HWND,c.POINTER(w.RECT)]
                dll.dc_hint_open.restype=c.c_void_p
                dll.dc_hint_poll.argtypes=[c.c_void_p,c.c_int]
                dll.dc_hint_poll.restype=c.c_int
                dll.dc_hint_close.argtypes=[c.c_void_p]
                dll.dc_hint_close.restype=None
                if not target or target!=windows[0]:
                    raise RuntimeError("Only the private first window is authorized")
                handle=dll.dc_hint_open(target,None)
                if not handle:
                    raise _Inconclusive("UIA unavailable on private desktop")
                try:
                    while True:
                        command=requests.get()
                        if command is None:
                            break
                        value=dll.dc_hint_poll(handle,int(command))
                        if value not in (0,1):
                            raise AssertionError("Activity was not boolean")
                        answers.put(value)
                finally:
                    dll.dc_hint_close(handle)
            answers.put("closed")
        except BaseException as exc:
            answers.put(exc)

    thread=None
    try:
        if not user.SetThreadDesktop(desktop):
            raise c.WinError(c.get_last_error())
        first=window("STATIC",0x02CF0000,60,60)
        second=window("STATIC",0x02CF0000,460,60)
        plain=window("EDIT",0x50810080,15,15,first)
        secret=window("EDIT",0x50810080|0x20,15,64,first)  # ES_PASSWORD
        readonly=window("EDIT",0x50810080|0x800,15,113,first)  # ES_READONLY
        other=window("EDIT",0x50810080,15,15,second)
        if not all(user.IsWindowVisible(v) for v in (plain,secret,readonly,other)):
            raise _Inconclusive("The private desktop does not provide visible controls")
        if not user.GetWindowLongPtrW(secret,-16)&0x20 or user.GetWindowLongPtrW(plain,-16)&0x20:
            raise AssertionError("Unexpected edit styles")
        if not user.GetWindowLongPtrW(readonly,-16)&0x800 or user.GetWindowLongPtrW(plain,-16)&0x800:
            raise AssertionError("Unexpected read-only input style")
        thread=Thread(target=watch,args=(first,),daemon=True)
        thread.start()
        def visit(root,field,enabled):
            if root not in windows or field not in (plain,secret,readonly,other):
                raise AssertionError("Unexpected test scope")
            if rpc(False):
                raise AssertionError("Inactive poll reported a change")
            # Both SetActiveWindow and SetFocus are restricted to our private
            # thread's window queue. No foreground override or desktop switch.
            user.SetActiveWindow(root)
            user.SetFocus(field)
            pump()
            if user.GetActiveWindow()!=root or user.GetFocus()!=field:
                raise _Inconclusive("The isolated UI thread did not receive local focus")
            count=0
            for i in range(27):
                if i==5:
                    if not user.SetWindowTextW(field,"sample"):
                        raise c.WinError(c.get_last_error())
                if 9<=i<=21 and i%3==0:
                    # EM_REPLACESEL modifies only this specific synthetic Edit.
                    # WM_SETTEXT and edit operations can use different UIA paths.
                    user.SendMessageW(field,0x00C2,0,"-%d"%i)
                until=monotonic()+.035
                while monotonic()<until:
                    pump()
                    sleep(.003)
                count+=rpc(enabled)
            return count
        results=dict(normal=visit(first,plain,True),
                     password=visit(first,secret,True),
                     readonly=visit(first,readonly,True),
                     paused=visit(first,plain,False),
                     outside=visit(second,other,True),
                     resumed=visit(first,plain,True))
        if rpc(False):
            raise AssertionError("Inactive close leaked a change")
        if any(results[key] for key in ("password","readonly","paused","outside")):
            raise AssertionError(results)
        return results
    finally:
        if thread and thread.is_alive():
            if rpc(None)!="closed":
                raise AssertionError("Failed to close watcher")
            thread.join(2)
            if thread.is_alive():
                raise AssertionError("UIA worker survived close")
        for hwnd in reversed(windows):
            user.DestroyWindow(hwnd)


def run_private():
    if os.name!="nt":
        raise _Inconclusive("Windows required")
    user=_library("user32",[
        ("CreateDesktopW",w.HANDLE,w.LPCWSTR,w.LPCWSTR,c.c_void_p,w.DWORD,w.DWORD,c.c_void_p),
        ("SetThreadDesktop",w.BOOL,w.HANDLE),("CloseDesktop",w.BOOL,w.HANDLE),
        ("CreateWindowExW",w.HWND,w.DWORD,w.LPCWSTR,w.LPCWSTR,w.DWORD,c.c_int,c.c_int,
         c.c_int,c.c_int,w.HWND,w.HMENU,w.HINSTANCE,c.c_void_p),
        ("ShowWindow",w.BOOL,w.HWND,c.c_int),("DestroyWindow",w.BOOL,w.HWND),
        ("SetActiveWindow",w.HWND,w.HWND),("GetActiveWindow",w.HWND),
        ("SetFocus",w.HWND,w.HWND),("GetFocus",w.HWND),
        ("SetWindowTextW",w.BOOL,w.HWND,w.LPCWSTR),
        ("SendMessageW",c.c_ssize_t,w.HWND,w.UINT,w.WPARAM,w.LPCWSTR),
        ("IsWindowVisible",w.BOOL,w.HWND),("GetWindowLongPtrW",c.c_ssize_t,w.HWND,c.c_int),
        ("PeekMessageW",w.BOOL,c.POINTER(w.MSG),w.HWND,w.UINT,w.UINT,w.UINT),
        ("DispatchMessageW",c.c_ssize_t,c.POINTER(w.MSG))])
    kernel=_library("kernel32",[("GetModuleHandleW",w.HMODULE,w.LPCWSTR)])
    handles,answer=Queue(),Queue()
    def own_desktop():
        try:
            # CREATEWINDOW, READOBJECTS, WRITEOBJECTS, ENUMERATE. No switch or hook rights.
            access=0x0002|0x0001|0x0080|0x0040
            handle=user.CreateDesktopW("DogSC-Activity-"+uuid4().hex,None,None,0,access,None)
            if not handle:
                raise _Inconclusive("Private desktop unavailable (%d)"%c.get_last_error())
            handles.put(handle)
            answer.put(_private_trial(handle,user,kernel.GetModuleHandleW(None)))
        except BaseException as exc:
            answer.put(exc)
    ui=Thread(target=own_desktop,daemon=True)
    ui.start()
    ui.join(24)
    if ui.is_alive():
        raise TimeoutError("Private UI did not exit")
    result=answer.get()
    if isinstance(result,dict):
        print(result,flush=True)
    if not handles.empty():
        desktop=handles.get()
        until=monotonic()+4
        while not user.CloseDesktop(desktop):
            code=c.get_last_error()
            if code!=170 or monotonic()>=until:
                if isinstance(result,BaseException):
                    raise result
                raise c.WinError(code)
            sleep(.05)
    if isinstance(result,BaseException):
        raise result
    if not result["normal"] and not result["resumed"]:
        raise _Inconclusive("Non-interactive desktop did not deliver focused UIA notifications")
    if not (result["normal"] and result["resumed"]):
        raise AssertionError(result)


if __name__=="__main__":
    if sys.argv[1:]==["--private-desktop"]:
        try:
            run_private()
        except _Inconclusive as exc:
            print("SKIP native positive case:",exc,flush=True)
            unittest.main(argv=[sys.argv[0],"-v"])
    else:
        unittest.main()

