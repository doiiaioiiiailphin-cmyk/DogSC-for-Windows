"""Local CLI model catalogs and explicit, per-client DogSC MCP integrations."""

from __future__ import annotations

from dataclasses import dataclass, field
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
from tempfile import mkstemp
import tomllib
from urllib.request import Request, urlopen


PROVIDERS = {"codex": "Codex", "claude": "Claude Code", "agy": "Antigravity CLI"}
TARGETS = {**PROVIDERS, "opencode": "OpenCode"}
EFFORTS = {
    "minimal": "极简",
    "low": "低",
    "medium": "中",
    "high": "高",
    "xhigh": "很高",
    "max": "最高",
    "ultra": "超高",
}
PACKAGES = {"codex": "@openai/codex", "claude": "@anthropic-ai/claude-code"}
DOWNLOADS = {
    "codex": "https://openai.com/codex/",
    "claude": "https://claude.com/product/claude-code",
    "agy": "https://antigravity.google/download",
}
_LOCATIONS = {
    "codex": (".codex/config.toml", "mcp_servers", ".codex/skills/dogsc-editor"),
    "claude": (".claude.json", "mcpServers", ".claude/skills/dogsc-editor"),
    "agy": (
        ".gemini/config/mcp_config.json",
        "mcpServers",
        ".gemini/antigravity-cli/skills/dogsc-editor",
    ),
    "opencode": (".config/opencode/opencode.json", "mcp", None),
}
_SKILLS = (
    "DogSC-Skill.md",
    "Skill-SpeechCut.md",
    "Skill-Subtitles.md",
    "Skill-MotionPackaging.md",
)


@dataclass(frozen=True)
class Model:
    slug: str
    name: str
    efforts: tuple[str, ...] = ()
    default: str = ""
    variants: dict[str, str] = field(default_factory=dict)
    summary: str = ""


CLAUDE = (
    Model("opus", "Opus", ("low", "medium", "high", "xhigh"), "high"),
    Model("sonnet", "Sonnet", ("low", "medium", "high", "xhigh"), "medium"),
    Model("haiku", "Haiku", ("low", "medium", "high"), "low"),
)


def catalog(provider, output):
    if provider == "claude":
        return list(CLAUDE)
    if provider == "codex":
        data = json.JSONDecoder().raw_decode(output[output.index("{") :])[0]
        rows = (
            m for m in data["models"] if m.get("visibility") == "list" and m.get("slug")
        )
        return [
            Model(
                m["slug"],
                m.get("display_name") or m["slug"],
                tuple(
                    e["effort"]
                    for e in m.get("supported_reasoning_levels", [])
                    if e.get("effort")
                ),
                m.get("default_reasoning_level", "medium"),
                summary=str(m.get("description") or ""),
            )
            for m in sorted(rows, key=lambda r: r.get("priority", 0))
        ]
    if provider != "agy":
        return []
    groups, seen = {}, set()
    for line in output.splitlines():
        match = re.fullmatch(r"([a-zA-Z0-9][\w./-]*)(?:\t+|\s{2,})(.+)", line.strip())
        if not match:
            continue
        slug, name = match.groups()
        if slug.lower() in ("name", "slug", "id", "alias", "model") or slug in seen:
            continue
        seen.add(slug)
        pair = re.fullmatch(r"(.+?)\s*\(([A-Za-z]+)\)", name)
        if pair and pair[2].lower() in EFFORTS:
            groups.setdefault(("family", pair[1]), {}).setdefault(pair[2].lower(), slug)
        else:
            groups[("item", slug)] = Model(slug, name)
    result = []
    for (_, name), group in groups.items():
        if isinstance(group, Model):
            result.append(group)
        else:
            levels = tuple(k for k in EFFORTS if k in group)
            default = next((k for k in ("medium", "high") if k in group), levels[0])
            if len(group) == 1:
                result.append(
                    Model(group[default], name + " (" + default.title() + ")")
                )
            else:
                result.append(Model(group[default], name, levels, default, group))
    return result


def _desktop_codex():
    # The Store app's CLI is not necessarily in Explorer's PATH. Resolve the
    # registered install, including updates and non-default package volumes.
    import ctypes as ct
    from ctypes import wintypes as w
    try:
        kernel = ct.WinDLL("kernel32")
        packages = kernel.GetPackagesByPackageFamily
        size = ct.POINTER(w.UINT)
        packages.argtypes = (w.LPCWSTR, size, ct.POINTER(w.LPWSTR), size, w.LPWSTR)
        lookup = kernel.GetPackagePathByFullName
        lookup.argtypes = (w.LPCWSTR, size, w.LPWSTR)
        family = "OpenAI.Codex_2p2nqsd0c76g0"
        count, length = w.UINT(), w.UINT()
        if packages(family, ct.byref(count), None, ct.byref(length), None) != 122:
            return ""
        names = (w.LPWSTR * count.value)()
        storage = ct.create_unicode_buffer(length.value)
        if packages(family, ct.byref(count), names, ct.byref(length), storage):
            return ""
        for name in names:
            n = w.UINT()
            if not name or lookup(name, ct.byref(n), None) != 122:
                continue
            folder = ct.create_unicode_buffer(n.value)
            if lookup(name, ct.byref(n), folder) == 0:
                cli = Path(folder.value) / "app/resources/codex.exe"
                if cli.is_file():
                    return str(cli)
    except (AttributeError, OSError, ValueError):
        pass
    return ""


def executable(provider, path=""):
    if provider not in (*TARGETS, "npm"):
        return ""
    if path:
        file = Path(path.strip('"')).expanduser()
        if file.is_absolute():
            return str(file) if file.is_file() else ""
        if file.name != path:
            return ""
        provider = path
    if sys.platform != "win32":
        return shutil.which(provider) or ""
    if provider == "codex" and not path:
        # An old npm shim earlier on PATH can return a restricted model list
        # for the same account. Use the desktop CLI for discovery and exec.
        desktop = _desktop_codex()
        if desktop:
            return desktop
    # Do not search the current project directory for a CLI.
    directories = [
        Path(x)
        for x in os.getenv("PATH", "").split(os.pathsep)
        if x and Path(x).is_absolute()
    ]
    directories.extend(
        (Path.home() / ".local/bin", Path.home() / "AppData/Roaming/npm")
    )
    for folder in directories:
        for suffix in (".exe", ".cmd", ".bat") if not Path(provider).suffix else ("",):
            file = folder / (provider + suffix)
            if file.is_file():
                return str(file)
    return ""


def _run(program, args, timeout=20):
    if not program or (
        Path(program).suffix.lower() in (".cmd", ".bat")
        and re.search('[&|<>%^!"\r\n]', program)
    ):
        raise ValueError(program)
    return subprocess.run(
        [program, *args],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        timeout=timeout,
        encoding="utf-8",
        errors="replace",
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )


def sign_in(program, provider):
    args = {"codex": ["login"], "claude": ["auth", "login"], "agy": ["auth", "login"]}[
        provider
    ]
    if not program or (
        Path(program).suffix.lower() in (".cmd", ".bat")
        and re.search('[&|<>%^!"\r\n]', program)
    ):
        raise ValueError(program)
    # The authentication prompt belongs to the client, with its own visible terminal.
    return subprocess.Popen(
        [program, *args], creationflags=getattr(subprocess, "CREATE_NEW_CONSOLE", 0)
    )


def account(program, provider):
    query = {
        "codex": ["login", "status"],
        "claude": ["auth", "status"],
        "agy": ["models"],
    }[provider]
    check = _run(program, query, 30)
    if check.returncode:
        return False, []
    if provider == "claude":
        logged_in = json.loads(check.stdout).get("loggedIn", False)
        return bool(logged_in), list(CLAUDE)
    if provider == "agy":
        models = catalog(provider, check.stdout)
        return bool(models), models
    data = _run(program, ["debug", "models"], 30)
    return True, catalog(provider, data.stdout) if data.returncode == 0 else []


def _version(output):
    match = re.search(r"\b[vV]?(\d+\.\d+(?:\.\d+)?)\b", output)
    if not match:
        raise ValueError(output[:180])
    return match[1]


def versions(program, provider):
    current = _version(_run(program, ["--version"], 10).stdout)
    newer = ""
    if provider in PACKAGES:
        req = Request(
            "https://registry.npmjs.org/" + PACKAGES[provider] + "/latest",
            headers={"User-Agent": "DogSC"},
        )
        with urlopen(req, timeout=10) as reply:
            version = _version(json.loads(reply.read(1_000_000))["version"])
        if tuple(map(int, version.split("."))) > tuple(map(int, current.split("."))):
            newer = version
    return current, newer


def install(provider, current=""):
    if provider == "agy" or (
        provider == "claude" and current and Path(current).suffix.lower() == ".exe"
    ):
        result = _run(current, ["update"], 180)
    else:
        npm = executable("npm")
        if not npm:
            raise FileNotFoundError("npm")
        result = _run(npm, ["install", "-g", PACKAGES[provider] + "@latest"], 180)
    if result.returncode:
        raise RuntimeError(result.stdout.strip()[-600:])
    program = executable(provider) or current
    return _version(_run(program, ["--version"], 10).stdout)


def mcp_entry(data, target=""):
    args = (
        []
        if getattr(sys, "frozen", False)
        else [str(Path(__file__).resolve().parents[1] / "bootstrap.py")]
    )
    args += ["--mcp", "--data-dir", str(Path(data).resolve())]
    if target == "opencode":
        return dict(
            type="local", command=[sys.executable, *args], enabled=True, timeout=900000
        )
    command = dict(command=sys.executable, args=args)
    if target == "agy":
        command["timeoutSeconds"] = 900
    if target == "codex":
        command["tool_timeout_sec"] = 900
    return command


def _write(path, data, previous):
    """Atomic replacement, refusing to clobber changes made since the original read."""
    if data == previous:
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temp = mkstemp(prefix=".dogsc-", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as fp:
            fp.write(data)
        if (
            path.is_symlink()
            or (path.read_bytes() if path.exists() else None) != previous
        ):
            raise FileExistsError(str(path))
        os.replace(temp, path)
    finally:
        Path(temp).unlink(missing_ok=True)


def _skill_files():
    resources = (
        Path(sys._MEIPASS)
        if getattr(sys, "frozen", False)
        else Path(__file__).resolve().parents[2] / "dogsc"
    ) / "Resources/Agent"
    files = {
        ("SKILL.md" if name == _SKILLS[0] else name): (resources / name).read_bytes()
        for name in _SKILLS
    }
    guide = files["SKILL.md"].decode("utf8").replace("\r\n","\n")
    start = guide.index("```sh\n", guide.index("<!-- external-client -->"))
    end = guide.index("```", start+6) + 3
    example = """```powershell
$app = Get-ItemPropertyValue 'HKCU:\\Software\\Microsoft\\Windows\\CurrentVersion\\Uninstall\\DogSC.Windows' -Name InstallLocation
'{"jsonrpc":"2.0","id":1,"method":"tools/call","params":{"name":"app_status","arguments":{}}}' | & (Join-Path $app 'DogSC.exe') --mcp
```"""
    files["SKILL.md"] = (guide[:start]+example+guide[end:]).encode("utf8")
    return files


def _old_guide(data):
    # Only upgrade byte-identical copies distributed by upstream.
    return hashlib.sha256(data.replace(b"\r\n",b"\n")).hexdigest() in {
        "60ac8a1b749ba15ff32cdc4570fdac1eec739c7f140613ae2135e30dc1b8460c",
        "051cd46d2e70b253b68e3ed01f87dd13ae4cb9e757f318f11de1c4aacce3c305",
    }


def _skills(folder, connect):
    if not folder:
        return
    for name, data in _skill_files().items():
        path = folder / name
        previous = path.read_bytes() if path.is_file() else None
        if connect:
            # User-edited skill files are preserved.
            if previous is None or name=="SKILL.md" and _old_guide(previous):
                _write(path, data, previous)
        elif previous == data and not path.is_symlink():
            path.unlink()
    if not connect and folder.is_dir() and not any(folder.iterdir()):
        folder.rmdir()


def copy_config(data, instructions=False):
    entry = mcp_entry(data)
    config = json.dumps({"mcpServers": {"dogsc": entry}}, ensure_ascii=False, indent=2)
    if not instructions:
        return config
    skill = Path(data) / "skills/dogsc-editor"
    _skills(skill, True)
    return (
        "请帮我配置 DogSC（丝滑录屏）的 MCP，方便我从这里启动应用、新建或打开项目、导入素材和剪辑。\n"
        f'1. 添加用户级 stdio MCP 服务器 "dogsc"，超时建议 900 秒。\n{config}\n'
        f"2. 如支持 Agent Skills，请将 {skill} 目录同步到你的技能目录（名称 dogsc-editor）；不支持可跳过，MCP 连接会自动提供核心指南。\n"
        "3. 配置完成后调用 dogsc 的 app_status 验证连接，应用未运行时也可检查，无需新建测试项目。"
    )


def _codex_config(text, updated, entry):
    # Only touch the standalone dogsc table. Verify the parsed document after
    # the splice so quoted keys, inline tables and multiline strings stay safe.
    marker = re.compile(r"(?m)^[ \t]*\[mcp_servers\.dogsc\][ \t]*(?:#[^\n]*)?(?:\n|$)")
    match = marker.search(text)
    if match:
        after = re.search(r"(?m)^[ \t]*\[", text[match.end() :])
        end = match.end() + after.start() if after else len(text)
        text = text[: match.start()] + text[end:]
    if entry:
        text += "\n[mcp_servers.dogsc]\n"
        text += "".join(
            f"{k} = {json.dumps(v, ensure_ascii=False)}\n" for k, v in entry.items()
        )
    actual = tomllib.loads(text)
    if not updated["mcp_servers"] and "mcp_servers" not in actual:
        del updated["mcp_servers"]
    if actual != updated:
        raise ValueError("mcp_servers.dogsc")
    return text


def integration(target, data, connect=None, *, home=None):
    """Read, explicitly connect or explicitly remove only DogSC in one user profile."""
    home = Path(home) if home is not None else Path.home()
    name, key, skills = _LOCATIONS[target]
    folder = (home / skills) if skills else None
    path = home / name
    prior = path.read_bytes() if path.is_file() else None
    text = (prior or b"").decode("utf-8-sig")
    conf = tomllib.loads(text) if target == "codex" else json.loads(text or "{}")
    if not isinstance(conf, dict) or not isinstance(conf.get(key, {}), dict):
        raise ValueError(str(path))
    servers = conf.setdefault(key, {})
    old = servers.get("dogsc")
    entry = mcp_entry(data, target)
    if connect is None:
        if old is None:
            return "connect"
        if not isinstance(old, dict) or any(old.get(k) != v for k, v in entry.items()):
            return "update"
        if folder:
            installed = folder / "SKILL.md"
            if not installed.is_file() or _old_guide(installed.read_bytes()):
                return "update"
        return "remove"
    if connect:
        servers["dogsc"] = entry
    elif old is not None:
        # The client's config may have changed since the button was displayed.
        if not isinstance(old, dict) or any(old.get(k) != v for k, v in entry.items()):
            raise FileExistsError(str(path))
        del servers["dogsc"]
    else:
        return "connect"
    serialized = (
        _codex_config(text, conf, entry if connect else None)
        if target == "codex"
        else json.dumps(conf, ensure_ascii=False, indent=2) + "\n"
    )
    _write(path, serialized.encode("utf-8"), prior)
    try:
        _skills(folder, connect)
    except OSError:
        if prior is not None:
            _write(path, prior, serialized.encode("utf-8"))
        elif path.read_bytes() == serialized.encode("utf-8"):
            path.unlink()
        raise
    return "remove" if connect else "connect"
