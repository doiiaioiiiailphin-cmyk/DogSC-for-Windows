"""Verify the frozen app with an isolated PATH and working directory."""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]


def synthetic_dialogue(path):
    try:
        import win32com.client
    except ImportError:
        return False
    voice=win32com.client.Dispatch("SAPI.SpVoice")
    cn=[token for token in voice.GetVoices() if "Chinese" in token.GetDescription()]
    if not cn:
        return False
    voice.Voice=cn[0]
    stream=win32com.client.Dispatch("SAPI.SpFileStream")
    stream.Open(str(path),3,False)
    try:
        voice.AudioOutputStream=stream
        voice.Rate=-1
        voice.Speak("今天天气很好，我们一起去公园散步。接下来我们学习如何录制视频。",0)
    finally:
        stream.Close()
    return True


def check(program, native=False):
    source = program is None
    command = [sys.executable, str(ROOT / "bootstrap.py")] if source else [str(program.resolve(strict=True))]
    env = {
        k: v
        for k, v in os.environ.items()
        if not k.upper().startswith(("PYTHON", "QT_", "QML_", "QTWEBENGINE_", "_PYI_"))
    }
    env["PYTHONUTF8"] = "1"
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    root = os.environ["SystemRoot"]
    env["PATH"] = os.pathsep.join([str(Path(root) / "System32"), root])
    with tempfile.TemporaryDirectory(prefix="DogSC-独立验证 ") as tmp:
        folder = Path(tmp)
        env["DOGSC_TEST_BRIDGE"]="1"
        env.pop("CUDA_PATH",None)
        if not source and (program.parent/"DogSCSpeech"/"DogSCSpeech.exe").exists():
            if synthetic_dialogue(folder/"synthetic.wav"):
                env["DOGSC_TEST_SPEECH"]="1"

        def run(args, payload=None):
            result = subprocess.run(
                command + args, env=env, cwd=tmp, capture_output=True, timeout=150, input=payload
            )
            if result.returncode:
                print(result.stderr.decode("utf8", "replace")[-1400:], file=sys.stderr)
            return result

        reports = []
        errors = []
        for test in ["--self-test"] + (["--test-window"] if native else []):
            tested = run([test])
            report = next(p for p in folder.glob("dogsc-diagnostics*.json") if p not in reports)
            reports.append(report)
            text = report.read_text(encoding="utf8")
            print(text, flush=True)
            state = json.loads(text)
            if tested.returncode or not state["ok"] or state["frozen"] == source:
                errors.append(f"{test} failed, exit={tested.returncode}")
        calls = [
            dict(id=1, method="initialize", params=dict(protocolVersion="2025-06-18")),
            dict(method="notifications/initialized"),
            dict(id=2, method="ping"),
            dict(id=3, method="tools/list"),
        ]
        payload = "".join(json.dumps(dict(r, jsonrpc="2.0")) + "\n" for r in calls).encode("utf8")
        proc = run(["--mcp", "--data-dir", tmp], payload)
        packets = [json.loads(row) for row in proc.stdout.splitlines()]
        if proc.returncode or [m["id"] for m in packets] != [1, 2, 3]:
            raise RuntimeError("MCP stdio protocol failed")
        tools = packets[-1]["result"]["tools"]
        names = {tool["name"] for tool in tools}
        required = {"app_status", "app_launch", "project_list", "project_create", "project_open",
                    "timeline_get", "timeline_cut", "marker_add", "recording_prepare", "recording_control",
                    "title_read", "title_create", "sticker_list", "video_export"}
        if len(tools) != 56 or len(tools) != len(names) or not required <= names:
            raise RuntimeError("MCP tool declarations missing or duplicated")
        print(f"MCP OK · {len(tools)} tools")
        if errors:
            raise RuntimeError("; ".join(errors))
        return True


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("exe", nargs="?", type=Path)
    parser.add_argument("--native", action="store_true")
    options = parser.parse_args()
    check(options.exe, options.native)
