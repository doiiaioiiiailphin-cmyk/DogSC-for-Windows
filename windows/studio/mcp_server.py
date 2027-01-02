"""External MCP routing and session-pinned in-editor chat transport."""

from __future__ import annotations
import json
import sys
import time
import subprocess
from copy import deepcopy
from pathlib import Path
from PySide6.QtCore import QCoreApplication, QSettings
from PySide6.QtNetwork import QLocalSocket
from .connector import CATALOG, tools_for


APPLICATION = {t["name"]:t for t in json.loads(Path(__file__).with_name("application_tools.json").read_bytes())}
APPLICATION["recording_prepare"]["description"] = APPLICATION["recording_prepare"]["description"].replace(
    "macOS window ID", "Windows window handle (HWND)")
EMPTY = {"project_summary", "media_list", "timeline_get", "media_import"}


def external_tools(codex):
    tools=deepcopy(tools_for(codex))
    media=next(tool for tool in tools if tool["name"]=="media_import")
    media["inputSchema"]["properties"]["projectPath"]={"type":"string","description":
        "Optional absolute project path from project_create, project_open or app_status. Refuse to import into any other project."}
    media["description"]=("Import local files into the active project. For a new empty project, the first batch "
                          "must be ordered absolute video/image paths and becomes the main track. In an existing "
                          "edit this copies files into the project bin without inserting clips.")
    export=next(tool for tool in tools if tool["name"]=="video_export")
    export["inputSchema"]["properties"]["projectPath"]={"type":"string","description":
        "Exact projectPath from app_status for the requested editor."}
    export["inputSchema"]["required"].append("projectPath")
    return [*APPLICATION.values(),*tools]


def endpoint(data, file):
    try:
        return json.loads((Path(data)/file).read_bytes())
    except FileNotFoundError:
        return None


def running(data):
    # Probe this configuration's single-instance endpoint without activating
    # a window or passing a project path to an older executable.
    from .jobs import fingerprint
    channel = QLocalSocket()
    channel.connectToServer("DogSC-Windows-" + fingerprint(str(Path(data).resolve()).casefold())[:24])
    alive = channel.waitForConnected(200)
    channel.abort()
    return alive


def request(data, name, arguments, *, private=False):
    info=endpoint(data,"bridge.json")
    if private:
        if not info or info.get("scope")!="private" or name in APPLICATION:
            raise RuntimeError("发起本次对话的 DogSC 编辑器连接已失效。")
        return exchange(info,name,arguments)
    if name not in APPLICATION and info and info.get("scope")=="editor":
        return exchange(info,name,arguments)
    if name not in APPLICATION and name not in EMPTY:
        raise RuntimeError("当前没有就绪的编辑器。请先用 app_status 确认项目。")
    app=endpoint(data,"application.json")
    if app:
        try:
            return exchange(app,name,arguments)
        except ConnectionError:
            # Only a failed connection is safe to retry. A delivered call is never replayed.
            pass
    if name=="app_status":
        if running(data):
            return dict(running=True,editorReady=False,canSwitchProject=False,state="restartRequired")
        return dict(running=False,editorReady=False,canSwitchProject=False,state="stopped")
    if name not in {"app_launch","project_open","project_create"}:
        raise RuntimeError("DogSC 未运行。需要使用时请先调用 app_launch。")
    settings=QSettings(str(Path(data)/"preferences.ini"),QSettings.Format.IniFormat)
    if not settings.value("ai/mcp",False,type=bool):
        raise RuntimeError("请在 DogSC 的 AI 设置中启用 MCP。")
    cmd=[sys.executable]
    if not getattr(sys,"frozen",False):
        cmd.append(str(Path(__file__).resolve().parents[1]/"bootstrap.py"))
    if not running(data):
        subprocess.Popen(cmd+["--data-dir",str(Path(data).resolve())],stdin=subprocess.DEVNULL,
                         stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,
                         creationflags=getattr(subprocess,"CREATE_NO_WINDOW",0))
    deadline=time.monotonic()+15
    while time.monotonic()<deadline:
        current=endpoint(data,"application.json")
        if current and current!=app:
            return exchange(current,name,arguments)
        time.sleep(.08)
    raise RuntimeError("DogSC 尚未连接项目服务。请检查应用启动状态。")


def exchange(info,name,arguments):
    channel = QLocalSocket()
    channel.connectToServer(info["name"])
    if not channel.waitForConnected(3000):
        raise ConnectionError("请打开项目，在 AI 设置中启用 MCP。")
    channel.write(
        (json.dumps(dict(name=name, arguments=arguments, token=info["token"])) + "\n").encode("utf8")
    )
    channel.flush()
    data = bytearray()
    started = time.monotonic()
    while time.monotonic() - started < 900 and len(data) < 16_000_000:
        if channel.bytesAvailable() or channel.waitForReadyRead(1000):
            data.extend(channel.readAll().data())
        if b"\n" in data:
            break
        if channel.state() == QLocalSocket.LocalSocketState.UnconnectedState:
            break
    channel.disconnectFromServer()
    if b"\n" not in data:
        raise RuntimeError("DogSC 的连接已变更。请先核对当前项目，勿自动重复操作。")
    response = json.loads(data)
    if "error" in response:
        raise ValueError(response["error"])
    return response["result"]


def protocol(packet, data, codex=False, *, private=False):
    method = packet.get("method")
    args = packet.get("params", {})
    if "id" not in packet:
        return None
    ret = {"id": packet["id"], "jsonrpc": "2.0"}
    if method == "initialize":
        version = args.get("protocolVersion")
        if version not in {"2024-11-05", "2025-03-26", "2025-06-18", "2025-11-25"}:
            version = "2025-06-18"
        result = dict(
            protocolVersion=version,
            capabilities={"tools": {"listChanged": False}},
            serverInfo={"name": "DogSC-Windows", "version": "0.4.5"},
        )
    elif method == "ping":
        result = {}
    elif method == "tools/list":
        result = dict(tools=tools_for(codex) if private else external_tools(codex))
    elif method == "tools/call":
        try:
            if (args["name"] not in CATALOG and (private or args["name"] not in APPLICATION)
                    or codex and args["name"] == "sound_create"):
                raise ValueError("未知工具")
            values = request(data, args["name"], args.get("arguments", {}),private=private)
            result = {"content": [dict(type="text", text=json.dumps(values, ensure_ascii=False))]}
        except Exception as exc:
            result = {"isError": True, "content": [dict(type="text", text=str(exc))]}
    else:
        return ret | dict(error=dict(code=-32601, message="Method not found"))
    return ret | dict(result=result)


def serve(data):
    _core = QCoreApplication.instance() or QCoreApplication([])
    private=(endpoint(data,"bridge.json") or {}).get("scope")=="private"
    codex = False
    for line in sys.stdin.buffer:
        try:
            packet = json.loads(line)
            if packet.get("method") == "initialize":
                client = packet.get("params", {}).get("clientInfo", {})
                codex = "codex" in client.get("name", "").casefold()
            result = protocol(packet, data, codex,private=private)
        except (ValueError, TypeError, AttributeError):
            result = dict(jsonrpc="2.0", id=None, error=dict(code=-32700, message="Parse error"))
        if result is not None:
            sys.stdout.buffer.write((json.dumps(result, ensure_ascii=False) + "\n").encode("utf8"))
            sys.stdout.buffer.flush()
    return 0
