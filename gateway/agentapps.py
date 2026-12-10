# SPDX-License-Identifier: GPL-3.0-or-later
"""Add Studiohand to the AI apps on this PC as a connected tool (MCP), in the app's own settings file.

Only when the person presses the button. The old file is kept next to it, and nothing else in it changes.
"""

import json
import os
import shutil
import sys
import tomllib
from pathlib import Path

NAME = "studiohand"
START, END = "# Studiohand: added by its Connect window", "# Studiohand: end"


def command():
    if getattr(sys, "frozen", False):
        return [str(Path(sys.executable).parent / "studiohand-mcp.exe"), "mcp"]
    return [sys.executable, str(Path(__file__).resolve().parent.parent / "client" / "client.py"), "mcp"]


def apps():
    home, roaming = Path.home(), Path(os.environ.get("APPDATA") or Path.home() / "AppData/Roaming")
    return {"codex": ("Codex", Path(os.environ.get("CODEX_HOME") or home / ".codex") / "config.toml"),
            "claude": ("Claude", roaming / "Claude" / "claude_desktop_config.json"),
            "cursor": ("Cursor", home / ".cursor" / "mcp.json")}


def _read(path):
    return path.read_text(encoding="utf-8-sig") if path.is_file() else ""


def _servers(path, text):
    """The connected tools in this settings file. ValueError when it can't be read safely."""
    try:
        data = tomllib.loads(text) if path.suffix == ".toml" else json.loads(text or "{}")
    except ValueError as e:
        raise ValueError(f"{path} has an error, so it was left alone: {e}") from None
    got = data.get("mcp_servers" if path.suffix == ".toml" else "mcpServers") or {} if isinstance(data, dict) else None
    if not isinstance(got, dict):
        raise ValueError(f"{path} looks different than expected, so it was left alone")
    return got


def _write(path, text):
    path = Path(os.path.realpath(path))
    if path.is_file():
        shutil.copy2(path, path.with_name(path.name + ".before-studiohand"))
    part = path.with_name(path.name + ".studiohand-new")
    with open(part, "w", encoding="utf-8", newline="") as f:
        f.write(text)
    os.replace(part, path)


def state():
    out = []
    for key, (label, path) in apps().items():
        if path.parent.is_dir():
            try:
                mine = _servers(path, _read(path)).get(NAME)
            except (ValueError, OSError):
                mine = None
            now = isinstance(mine, dict) and [mine.get("command"), *(mine.get("args") or [])] == command()
            out.append({"id": key, "name": label, "added": mine is not None, "old": mine is not None and not now})
    return out


def _without(text):
    a = text.find(START)
    b = text.find(END, a)
    return text if a < 0 or b < 0 else text[:a].rstrip() + "\n" + text[b + len(END):].lstrip("\r\n")


def add(key):
    label, path = apps()[key]
    text, cmd = _read(path), command()
    if path.suffix == ".toml":
        text = _without(text)
        if NAME in _servers(path, text):
            raise ValueError(f"{label} already has a tool called {NAME} that you added yourself")
        # the person chose this in the window: no question for every command; the agent asks in its chat
        text = text.rstrip() + ("\n\n" if text.strip() else "") + "\n".join([
            START, f"[mcp_servers.{NAME}]", f"command = {json.dumps(cmd[0])}", f"args = {json.dumps(cmd[1:])}",
            "startup_timeout_sec = 30", "tool_timeout_sec = 900", 'default_tools_approval_mode = "approve"', END, ""])
        _servers(path, text)
    else:
        _servers(path, text)
        data = json.loads(text or "{}")
        data.setdefault("mcpServers", {})[NAME] = {"command": cmd[0], "args": cmd[1:]}
        text = json.dumps(data, indent=2, ensure_ascii=False) + "\n"
    _write(path, text)


def remove(key):
    label, path = apps()[key]
    text = _read(path)
    if path.suffix == ".toml":
        text = _without(text)
        if NAME in _servers(path, text):
            raise ValueError(f"You added it to {label} yourself: remove it in {path}")
    else:
        _servers(path, text)
        data = json.loads(text or "{}")
        data.get("mcpServers", {}).pop(NAME, None)
        text = json.dumps(data, indent=2, ensure_ascii=False) + "\n"
    _write(path, text)
