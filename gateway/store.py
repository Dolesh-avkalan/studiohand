# SPDX-License-Identifier: GPL-3.0-or-later
"""The person's settings: one JSON file, checked on every change. The keys are made at first start."""

import json
import os
import re
import secrets
import socket
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit

from probe import runs_anything

_PROGRAM_NAME_RE = re.compile(r"^[a-z][a-z0-9_-]{0,23}$")
_GATEWAY_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,31}$")

def _new_secret(exclude=None):
    exclude = set(exclude or ())
    while True:
        value = secrets.token_urlsafe(32)
        if value not in exclude:
            return value

def _default_gateway_name():
    try:
        raw = socket.gethostname().lower()
    except Exception:
        raw = ""
    safe = re.sub(r"[^a-z0-9_-]", "-", raw)
    safe = re.sub(r"^[^a-z0-9]+", "", safe)[:32]
    return safe or "pc"

def _resolve_loose(path):
    try:
        return Path(path).resolve(strict=False)
    except (OSError, RuntimeError):
        return Path(path)

def _path_key(path):
    text = os.fspath(path)
    if isinstance(text, bytes):
        text = os.fsdecode(text)
    key = os.path.normpath(os.path.abspath(text))
    if os.name == "nt":
        key = os.path.normcase(key)
    return key

def _same_path(a, b):
    return _path_key(a) == _path_key(b)

def _same_or_inside(child, parent):
    child_key = _path_key(child)
    parent_key = _path_key(parent)
    if child_key == parent_key:
        return True
    if parent_key.endswith(os.sep):
        return child_key.startswith(parent_key)
    return child_key.startswith(parent_key + os.sep)

def _windows_protected_paths():
    if os.name != "nt":
        return []
    windows = Path(os.environ.get("SystemRoot") or os.environ.get("WINDIR") or r"C:\Windows")
    program_files = Path(os.environ.get("ProgramFiles") or r"C:\Program Files")
    program_files_x86 = Path(os.environ.get("ProgramFiles(x86)") or r"C:\Program Files (x86)")
    return [
        ("The Windows folder", _resolve_loose(windows)),
        ("Program Files", _resolve_loose(program_files)),
        ("Program Files (x86)", _resolve_loose(program_files_x86)),
    ]

def _system_drive_root():
    if os.name != "nt":
        return None
    drive = os.environ.get("SystemDrive") or "C:"
    return _resolve_loose(Path(drive + os.sep))

def _replace_with_retry(source, target, attempts=20, delay=0.05):
    for attempt in range(attempts):
        try:
            os.replace(source, target)
            return
        except PermissionError:
            if attempt == attempts - 1:
                raise
            time.sleep(delay)

class Settings:
    def __init__(self, home=None):
        self.recovered = False

        if home is None:
            env_home = os.environ.get("STUDIOHAND_HOME")
            if env_home:
                home = env_home
            elif os.name == "nt":
                appdata = os.environ.get("APPDATA")
                if appdata:
                    home = Path(appdata) / "Studiohand"
                else:
                    home = Path.home() / "AppData" / "Roaming" / "Studiohand"
            else:
                home = Path.home() / ".config" / "studiohand"

        self.home = Path(home)
        self.path = self.home / "config.json"

        try:
            self.home.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            raise ValueError(f"Cannot create settings folder: {exc.strerror or exc}") from exc

        if not self.path.exists():
            self.data = self._defaults()
            self.save()
            return

        try:
            with self.path.open("r", encoding="utf-8") as handle:
                loaded = json.load(handle)
        except (json.JSONDecodeError, UnicodeDecodeError):
            self._quarantine_broken()
            self.data = self._defaults()
            self.recovered = True
            self.save()
            return

        if not isinstance(loaded, dict):
            self._quarantine_broken()
            self.data = self._defaults()
            self.recovered = True
            self.save()
            return

        self.data = loaded
        defaults = self._defaults()
        changed = False
        if self.data.get("version") == 1:       # up to 0.2 the window asked about files and programs
            self.data["version"] = 2
            if self.data.get("ask_tiers") == ["C"]:
                self.data["ask_tiers"] = []
            changed = True
        for key, value in defaults.items():
            if key in self.data:
                continue
            if key in ("relay_auth", "e2e_key"):
                other_key = "e2e_key" if key == "relay_auth" else "relay_auth"
                other = self.data.get(other_key)
                if value == other:
                    value = _new_secret({other})
            self.data[key] = value
            changed = True

        if changed:
            self.save()

    def _defaults(self):
        relay_auth = _new_secret()
        e2e_key = _new_secret({relay_auth})
        return {
            "version": 2,
            "gateway_name": _default_gateway_name(),
            "primary": True,
            "relay_auth": relay_auth,
            "e2e_key": e2e_key,
            "local_port": 9870,
            "broker_url": "",
            "web_link": False,      # the MCP link for apps that take one: the broker can read those messages
            "workspace": str(Path.home() / "Documents" / "Studiohand"),
            "allow_tiers": ["A", "B", "C"],
            "ask_tiers": [],        # the agent decides when to ask, in its chat; B, C = ask in the window too
            "folders": [],
            "programs": {},
            "script_programs": [],      # programs that may run scripts the agent wrote
            "blender_exe": None,
            "comfy_url": "http://127.0.0.1:8188",
            "worker": False,
            "agents": [],       # paired agents on other computers, each with its own key
        }

    def _quarantine_broken(self):
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
        target = self.home / f"config.broken-{stamp}.json"
        counter = 1
        while target.exists():
            target = self.home / f"config.broken-{stamp}-{counter}.json"
            counter += 1
        os.replace(self.path, target)

    def save(self):
        self.home.mkdir(parents=True, exist_ok=True)
        text = json.dumps(self.data, indent=2, ensure_ascii=False) + "\n"
        fd, temp_name = tempfile.mkstemp(prefix=".config.", suffix=".tmp", dir=str(self.home))
        temp_path = Path(temp_name)
        try:
            with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
                handle.write(text)
                handle.flush()
                os.fsync(handle.fileno())
            if os.name != "nt":
                os.chmod(temp_path, 0o600)
            _replace_with_retry(temp_path, self.path)
        finally:
            try:
                if temp_path.exists():
                    temp_path.unlink()
            except OSError:
                pass

    def _protected_edit_reason(self, resolved_path):
        user_home = _resolve_loose(Path.home())
        if _same_path(resolved_path, user_home):
            return "Your home folder cannot be edited."

        for label, protected in _windows_protected_paths():
            if _same_or_inside(resolved_path, protected):
                return f"{label} cannot be edited."

        root = _system_drive_root()
        if root is not None and _same_path(resolved_path, root):
            return "The system drive root cannot be edited."

        return None

    def set_folder(self, path, access):
        if access not in ("off", "read", "edit"):
            raise ValueError("Access must be off, read or edit.")

        try:
            folder = Path(path)
        except TypeError as exc:
            raise ValueError("Folder path must be text.") from exc

        if not folder.is_absolute():
            raise ValueError("Folder path must be absolute.")
        if not folder.exists():
            raise ValueError("Folder does not exist.")
        if not folder.is_dir():
            raise ValueError("Path is not a folder.")

        try:
            resolved = folder.resolve(strict=True)
        except (OSError, RuntimeError) as exc:
            raise ValueError("Folder path could not be resolved.") from exc

        home_resolved = _resolve_loose(self.home)
        if access in ("read", "edit"):
            if _same_or_inside(resolved, home_resolved) or _same_or_inside(home_resolved, resolved):
                raise ValueError("That folder is inside or contains Studiohand's settings folder.")

        if access == "edit":
            reason = self._protected_edit_reason(resolved)
            if reason:
                raise ValueError(reason)

        folders = self.data.setdefault("folders", [])
        if not isinstance(folders, list):
            folders = []
            self.data["folders"] = folders

        entry = {"path": str(folder), "access": access}
        for index, old in enumerate(folders):
            if not isinstance(old, dict):
                continue
            old_path = old.get("path")
            if isinstance(old_path, (str, os.PathLike)) and _same_path(old_path, folder):
                folders[index] = entry
                break
        else:
            folders.append(entry)

        self.save()

    def remove_folder(self, path):
        try:
            target_key = _path_key(path)
        except (TypeError, ValueError):
            target_key = None

        folders = self.data.get("folders", [])
        if isinstance(folders, list):
            kept = []
            for entry in folders:
                if not isinstance(entry, dict):
                    kept.append(entry)
                    continue
                entry_path = entry.get("path")
                if target_key is not None and isinstance(entry_path, (str, os.PathLike)):
                    try:
                        if _path_key(entry_path) == target_key:
                            continue
                    except (TypeError, ValueError):
                        pass
                kept.append(entry)
            self.data["folders"] = kept

        self.save()

    def roots(self):
        reads = []
        edits = []
        folders = self.data.get("folders", [])
        if isinstance(folders, list):
            for entry in folders:
                if not isinstance(entry, dict):
                    continue
                path = entry.get("path")
                access = entry.get("access")
                if not isinstance(path, str):
                    continue
                if access == "read":
                    reads.append(path)
                elif access == "edit":
                    edits.append(path)
        return reads, edits

    def add_program(self, name, exe, scripts=False):
        if not isinstance(name, str) or not _PROGRAM_NAME_RE.fullmatch(name):
            raise ValueError("Program name must start with a letter and use only a-z, 0-9, _ or - (max 24).")
        if name in ("blender", "worker", "comfy"):
            raise ValueError("That program name is reserved.")

        try:
            program = Path(exe)
        except TypeError as exc:
            raise ValueError("Program path must be text.") from exc

        if not program.is_absolute():
            raise ValueError("Program path must be absolute.")
        if not program.exists():
            raise ValueError("Program file does not exist.")
        if not program.is_file():
            raise ValueError("Program path is not a file.")
        if os.name == "nt" and program.suffix.lower() not in (".exe", ".bat", ".cmd"):
            raise ValueError("Program must be a .exe, .bat or .cmd file.")

        if runs_anything(program) and scripts is not True:
            raise ValueError("This program can run anything. Tick the box to allow that, or leave it out.")

        programs = self.data.setdefault("programs", {})
        if not isinstance(programs, dict):
            programs = {}
            self.data["programs"] = programs

        programs[name] = str(program)
        self._set_scripts(name, scripts is True)
        self.save()

    def _set_scripts(self, name, on):
        names = {n for n in self.data.get("script_programs") or [] if isinstance(n, str)} - {name}
        self.data["script_programs"] = sorted(names | ({name} if on else set()))

    def set_program_scripts(self, name, on):
        """May an agent hand this program scripts it wrote itself? Only the person decides, in the window."""
        exe = (self.data.get("programs") or {}).get(name)
        if not exe:
            raise ValueError("This program is not in the list.")
        if not on and runs_anything(exe):
            raise ValueError("This program runs nothing but scripts. Remove it instead.")
        self._set_scripts(name, on is True)
        self.save()

    def remove_program(self, name):
        programs = self.data.get("programs", {})
        if isinstance(programs, dict):
            programs.pop(name, None)
        self._set_scripts(name, False)
        self.save()

    def _prepare_workspace(self, value):
        if not isinstance(value, (str, os.PathLike)):
            raise ValueError("Workspace must be an absolute path.")

        workspace = Path(value)
        if not workspace.is_absolute():
            raise ValueError("Workspace must be an absolute path.")

        resolved = _resolve_loose(workspace)
        user_home = _resolve_loose(Path.home())
        if _same_path(resolved, user_home):
            raise ValueError("Your home folder cannot be used as the workspace.")

        for label, protected in _windows_protected_paths():
            if _same_or_inside(resolved, protected):
                raise ValueError(f"{label} cannot be used as the workspace.")

        root = _system_drive_root()
        if root is not None and _same_path(resolved, root):
            raise ValueError("The system drive root cannot be used as the workspace.")

        settings = _resolve_loose(self.home)
        if _same_or_inside(resolved, settings) or _same_or_inside(settings, resolved):
            raise ValueError("That folder is inside or contains Studiohand's settings folder.")

        if workspace.exists():
            if not workspace.is_dir():
                raise ValueError("Workspace path is not a folder.")
        else:
            try:
                workspace.mkdir(parents=True, exist_ok=True)
            except OSError as exc:
                raise ValueError("Workspace folder could not be created.") from exc
            if not workspace.is_dir():
                raise ValueError("Workspace path is not a folder.")

        return workspace

    def set(self, key, value):
        allowed = {
            "gateway_name", "ask_tiers", "broker_url", "workspace",
            "worker", "comfy_url", "blender_exe", "web_link",
        }
        if key not in allowed:
            raise ValueError("That setting cannot be changed.")

        new_value = value

        if key == "ask_tiers":
            if not isinstance(value, (list, tuple)):
                raise ValueError("Ask tiers must be a list.")
            tiers = list(value)
            if any(tier not in ("B", "C") for tier in tiers):
                raise ValueError("Ask tiers can only be B or C.")
            new_value = tiers

        elif key == "broker_url":
            if not isinstance(value, str):
                raise ValueError("Broker URL must be text.")
            if value:
                try:
                    parts = urlsplit(value)
                except ValueError as exc:
                    raise ValueError("Broker URL is not valid.") from exc
                if parts.scheme != "https" or not parts.hostname:
                    raise ValueError("Broker URL must be an https address with a host.")
                new_value = value.rstrip("/")

        elif key == "comfy_url":
            if not isinstance(value, str):
                raise ValueError("ComfyUI URL must be text.")
            try:
                parts = urlsplit(value)
            except ValueError as exc:
                raise ValueError("ComfyUI URL is not valid.") from exc
            if parts.scheme != "http" or parts.hostname not in ("127.0.0.1", "localhost"):
                raise ValueError("ComfyUI URL must be http://127.0.0.1 or http://localhost.")

        elif key == "gateway_name":
            if not isinstance(value, str) or not _GATEWAY_NAME_RE.fullmatch(value):
                raise ValueError("The PC name uses only a-z, 0-9, _ or - (max 32).")

        elif key == "web_link":
            new_value = value is True

        elif key == "worker":
            new_value = bool(value)

        elif key == "blender_exe":
            if value is not None:
                exe = Path(str(value))
                if not exe.is_absolute() or not exe.is_file() or not exe.stem.lower().startswith("blender"):
                    raise ValueError("That is not a Blender program file.")
                new_value = str(exe)

        elif key == "workspace":
            new_value = str(self._prepare_workspace(value))

        self.data[key] = new_value
        self.save()

    def new_keys(self):
        relay_auth = _new_secret()
        e2e_key = _new_secret({relay_auth})
        self.data["relay_auth"] = relay_auth
        self.data["e2e_key"] = e2e_key
        self.data["agents"] = []
        self.save()

    def add_agent(self, name, **more):
        agent = {"id": secrets.token_hex(8), "name": name, "key": _new_secret(),
                 "added": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), **more}
        self.data["agents"] = [*self.data["agents"], agent]
        self.save()
        return agent

    def remove_agent(self, agent_id):
        self.data["agents"] = [a for a in self.data["agents"] if a["id"] != agent_id]
        self.save()

    def connection(self):
        """How an agent on this PC connects. Agents elsewhere are paired and get their own key."""
        return {
            "live_url": f"http://127.0.0.1:{self.data.get('local_port', 9870)}",
            "relay_auth": self.data.get("relay_auth", ""),
            "e2e_key": self.data.get("e2e_key", ""),
        }
