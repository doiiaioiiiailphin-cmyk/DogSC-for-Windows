"""Stdio MCP transport for the currently open DogSC Windows project."""

from __future__ import annotations
import json
import sys
import time
from pathlib import Path
from PySide6.QtCore import QCoreApplication
from PySide6.QtNetwork import QLocalSocket
from .connector import CATALOG, tools_for


def request(data, name, arguments):
    info = json.loads((Path(data) / "bridge.json").read_text("utf8"))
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
    while time.monotonic() - started < 300 and len(data) < 16_000_000:
        if channel.bytesAvailable() or channel.waitForReadyRead(1000):
            data.extend(channel.readAll().data())
        if b"\n" in data:
            break
        if channel.state() == QLocalSocket.LocalSocketState.UnconnectedState:
            break
    channel.disconnectFromServer()
    response = json.loads(data)
    if "error" in response:
        raise ValueError(response["error"])
    return response["result"]


def protocol(packet, data, codex=False):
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
            serverInfo={"name": "DogSC-Windows", "version": "0.4.3"},
        )
    elif method == "ping":
        result = {}
    elif method == "tools/list":
        result = dict(tools=tools_for(codex))
    elif method == "tools/call":
        try:
            if args["name"] not in CATALOG or (codex and args["name"] == "sound_create"):
                raise ValueError("未知工具")
            values = request(data, args["name"], args.get("arguments", {}))
            result = {"content": [dict(type="text", text=json.dumps(values, ensure_ascii=False))]}
        except Exception as exc:
            result = {"isError": True, "content": [dict(type="text", text=str(exc))]}
    else:
        return ret | dict(error=dict(code=-32601, message="Method not found"))
    return ret | dict(result=result)


def serve(data):
    _core = QCoreApplication.instance() or QCoreApplication([])
    codex = False
    for line in sys.stdin.buffer:
        try:
            packet = json.loads(line)
            if packet.get("method") == "initialize":
                client = packet.get("params", {}).get("clientInfo", {})
                codex = "codex" in client.get("name", "").casefold()
            result = protocol(packet, data, codex)
        except (ValueError, TypeError, AttributeError):
            result = dict(jsonrpc="2.0", id=None, error=dict(code=-32700, message="Parse error"))
        if result is not None:
            sys.stdout.buffer.write((json.dumps(result, ensure_ascii=False) + "\n").encode("utf8"))
            sys.stdout.buffer.flush()
    return 0
