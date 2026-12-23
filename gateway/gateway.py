#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Studiohand gateway: every command from an agent passes through handle().

  tier A  read           ping, status, shot, inspect, ls, get ...
  tier B  open scene     exec, undo, run_and_verify, comfy_edit
  tier C  files, programs save, render, put, rm, job, app, comfy_run ...

handle() checks the tier, asks the person when the settings say so (cfg["_approve"]),
vets code and paths, then talks to the Blender add-on, ComfyUI or Windows.
service.py owns the settings, the approval queue and the connections.

The checks on scripts are a guard rail, not a sandbox: code that runs inside Blender
can do what Blender can do. The real controls are the person's approval, the private
keys and the pause button.
"""

import ast
import base64
import fnmatch
import hashlib
import json
import types
import importlib
import os
import re
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

DEFAULTS = {
    "addon_host": "127.0.0.1",
    "addon_port": 9890,
    "allow_tiers": ["A", "B", "C"],
    "command_timeout": 120,
    "verify_timeout": 300,
    "project_root": "workspace",   # the workspace: one folder per project
    "managed_root": None,          # same folder; "@/x" in a path = <managed_root>/<project>/x
    "readable_roots": [],          # folders the person opened for reading
    "writable_roots": [],          # ... and for editing
    "denied_roots": [],            # folders set to Off: they win over everything else
    "auto_snapshot": True,         # copy an unsaved .blend before the first agent change
    "auto_snapshot_keep": 8,       # newest safety copies kept per project (0 = all)
    "max_file_mb": None,           # optional total transfer limit; None = no artificial size cap
    "file_exts": None,             # put/get file types (None = any file type)
    "gateway_name": "main",        # this PC's name; agents target it with --pc NAME
    "primary": True,               # also run commands that name no PC
    "blender_exe": None,
    "blender_file": None,          # .blend to open on a restart when none is given
    "blender_args": [],
    "restart_wait_seconds": 120,
    "auto_restart_on_crash": False,
    "watchdog_poll_seconds": 30,
    "blenders": {},                # background Blenders: {"worker": {"port": 9891}}
    "jobs_dir": "jobs",            # scripts + manifest.json; each needs the person's approval
    "job_python": None,
    "job_max_timeout": 3600,
    "job_default_timeout": 900,
    "job_foreground_max": 100,     # a job that holds the command open ends before the caller gives up
    "job_max_concurrent": 4,       # different programs side by side; the same one waits its turn
    "job_log_cap_mb": 20,
    "job_approvals": None,
    "job_env": {},
    "apps": {},                    # programs agents may open and close: {"reaper": "C:\\...\\reaper.exe"}
    "comfy_url": "http://127.0.0.1:8188",
    "comfy_max_model_gb": 40,
    "comfy_keep_free_gb": 20,
    "hf_token": None,
    "civitai_token": None,
}

PC_NAME = re.compile(r"^[a-z0-9][a-z0-9_-]{0,31}$")


def check_pc_config(cfg):
    name = str(cfg.get("gateway_name") or "main").strip().lower()
    if not PC_NAME.match(name):
        raise SystemExit(f"gateway_name {name!r}: use a-z, 0-9, '-' or '_' (max 32)")
    cfg["gateway_name"] = name
    return name


def targets_me(cfg, cmd):
    """Does this command belong to this PC? A command naming a PC runs only on
    that PC; one naming none runs on the primary gateway (older clients)."""
    pc = cmd.get("pc")
    if pc:
        return str(pc).strip().lower() == cfg.get("gateway_name", "main")
    return bool(cfg.get("primary", True))

TIERS = {
    "ping": "A", "scene": "A", "shot": "A", 
    "inspect": "A", "inspect_and_shot": "A", "gn_inspect": "A",
    "gn_attributes": "A", "gn_screenshot": "A", "batch": "A",
    "status": "A", "ls": "A",
    "get": "A", "audio": "A", "strips": "A",
    "exec": "B", "undo": "B", "run_and_verify": "B",
    "save": "C", "export": "C", "self_update": "C",
    "put": "C", "mixdown": "C",
    "open": "C", "render": "C",       # switch .blend files; background render
    "folder": "C",                    # create/list the project's managed folder
    "rm": "C",                        # move files to _trash / empty it
    "render_cancel": "C",             # stop a running render (agent's or user's)
    "restart_blender": "C",           # end a frozen Blender and start it again
    "job": "C",                       # run an approved script on this PC (outside Blender)
    "worker_list": "A", "worker_history": "A", "worker_status": "A", "worker_result": "A",
    "worker_submit": "C", "worker_cancel": "C", "worker_approve": "C", "worker_reject": "C",
    "worker_tools": "A", "worker_transcript": "A",
    "web_search": "A", "web_fetch": "A", "web_image_search": "A", "web_image": "A",
    "job_status": "A",                # state / log / list of jobs (read-only)
    "feature": "A",                   # read the saved features of programs
    "feature_save": "B",              # save or remove one (runs nothing)
    "app": "C",                       # open / close / list programs on this PC
    "blenders": "A",                  # the user's Blender and the headless workers
    "project_read": "A", "project_list": "A",
    "project_write": "B",             # the project's notes and recorded scripts
    "kicad": "A",                     # native PCB IPC inspection
    "kicad_edit": "B",                # live PCB edits with document guard
    "kicad_file": "C",                # save, rule checks, production exports
    "freecad": "A",                   # live FreeCAD status, inspect, viewport
    "freecad_edit": "B",              # live document edits, view, undo, new
    "freecad_file": "C",              # open, save, export
    "omniverse": "A",                 # read the live USD stage
    "omniverse_edit": "B",            # edit isolated USD session-layer previews and twins
    "omniverse_file": "C",            # export a managed USD layer
    "comfy": "A",                     # read ComfyUI (status, nodes, models, runs, canvas)
    "comfy_edit": "B",                # change the open graph; cancel a run; free VRAM
    "comfy_run": "C",                 # run a workflow, results into the project folder
    "comfy_download": "C",            # fetch a model file into ComfyUI's model folders
}

# the managed project folder layout ("folder" creates it)
MANAGED_LAYOUT = ["blend", "renders", "edit", "ai", "reference", "audio", "final"]
PATH_KEYS = ("path", "dest", "output", "against")

# names: letters, digits, space and a few punctuation marks; no separators
AUDIO_EXTS = {".wav", ".mp3", ".flac", ".ogg", ".m4a", ".aac", ".aif", ".aiff",
              ".mp4", ".mov", ".mkv", ".webm", ".avi"}
SAFE_FILE_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 _\-\.\(\)\[\],+&']{0,119}$")
CHUNK_MAX = 8 * 1024 * 1024      # bytes per put/get chunk (before base64)

ALLOWED_MODULES = {"bpy", "mathutils", "bmesh", "math", "json", "re", "random", "time",
                   "numpy",
                   # pure-computation stdlib (no files, processes or imports)
                   "itertools", "functools", "collections", "statistics"}
# numpy is allowed for pixel/sample maths; its file I/O is not (the gate bans
# open(), so these would be a way around it). Checked on the numpy module name
# (np.save(...)) because bpy has unrelated .save()/.load() methods.
NUMPY_FORBIDDEN = {"save", "savez", "savez_compressed", "savetxt", "load", "loadtxt",
                   "fromfile", "genfromtxt", "fromregex", "memmap", "lib", "ctypeslib",
                   "f2py", "distutils", "testing", "DataSource", "show_config",
                   "rec", "core", "_core", "ma", "char"}   # rec/ma: fromfile, pickle load
FORBIDDEN_NAMES = {
    "__import__", "__builtins__", "eval", "exec", "compile", "open", "input",
    "globals", "locals", "vars", "delattr", "breakpoint",
}
FORBIDDEN_ATTRS = {"system", "popen", "spawn", "spawnv", "fork", "forkpty", "launch",
                   "tofile", "dump",    # ndarray.tofile / ndarray.dump write files
                   "ctypes", "_ctypes",  # ndarray.ctypes reaches the ctypes module
                   # ways to run unchecked code or reach other modules from inside Blender
                   "as_module", "run_script", "python_file_run", "execute_preset", "execfile",
                   "use_module", "modules_from_path", "load_scripts_extensions",
                   "keyconfig_set", "keyconfig_activate", "keyconfig_import", "bltns",
                   "load_scripts", "driver_namespace", "url_open", "addon_install",
                   "package_install", "package_install_files", "package_install_marked",
                   "package_uninstall", "package_uninstall_marked", "package_uninstall_system",
                   "package_upgrade_all", "package_disable", "userpref_allow_online",
                   "script_directory_add",
                   "os", "_os", "sys", "_sys", "modules", "builtins", "importlib", "subprocess",
                   "shutil", "codecs", "attrgetter", "methodcaller",
                   # stack frames lead to every module's globals
                   "gi_frame", "cr_frame", "ag_frame", "tb_frame", "f_back", "f_globals",
                   "f_builtins", "f_locals", "gi_code", "cr_code", "ag_code",
                   # Blender operators that start programs, or change its settings and add-ons
                   "path_open", "external_edit", "project_edit", "external_operation",
                   "play_rendered_anim", "jump_to_file_at_point", "addon_enable", "addon_disable", "addon_remove",
                   "addon_refresh", "app_template_install", "save_userpref", "save_homefile",
                   "read_homefile", "read_factory_settings", "read_factory_userpref",
                   "read_userpref", "quit_blender",
                   # .blend files: the save / open commands check the path and protect unsaved work
                   "save_as_mainfile", "save_mainfile", "open_mainfile", "revert_mainfile",
                   "recover_last_session", "recover_auto_save"}
# getattr/setattr are allowed ONLY as direct calls with a literal attribute
# name that is not a dunder and not forbidden — enough for version-proof bpy
# code (Blender renames things between releases) without opening a way to
# reach __globals__/__builtins__ through computed names.
LITERAL_ATTR_FUNCS = {"getattr", "setattr"}
# _names are a module's own business, and often the modules it imported (bpy.utils._os)
PRIVATE_OK = {"_asdict", "_replace", "_fields", "_make"}        # namedtuple's public methods
# The standard modules above import others under plain names (re.enum.bltns is builtins), so
# only their own functions and classes may be used, never a module inside them.
PLAIN_MODULES = ALLOWED_MODULES - {"bpy", "bmesh", "mathutils", "numpy"}
SUBMODULES_OK = {"collections": {"abc"}}


def _attr_refused(name):
    return (name in FORBIDDEN_ATTRS or (name.startswith("_") and name not in PRIVATE_OK)) \
        and name not in ("__name__", "__doc__")


def _leads_to_module(module, attr):
    """Is `module.attr` another module (or not there at all)?"""
    if attr in SUBMODULES_OK.get(module, ()):
        return False
    value = getattr(importlib.import_module(module), attr, None)
    return value is None or isinstance(value, types.ModuleType)


def _literal_attr_ok(call):
    if len(call.args) < 2:
        return False
    a = call.args[1]
    if not (isinstance(a, ast.Constant) and isinstance(a.value, str)):
        return False
    return not _attr_refused(a.value) and a.value != "expression"


# ---------------------------------------------------------------- code safety

def check_code(code: str):
    """Return None if the code passes the AST allowlist, else a reason string.
    Imperfect by design (documented): the tier/approval system is the real defense."""
    try:
        tree = ast.parse(code)
    except SyntaxError as e:
        return f"syntax error: {e}"
    ok_funcs = set()   # getattr/setattr Name nodes used as vetted direct calls
    np_names = set()   # names bound to the numpy module (import numpy [as np])
    plain = {}         # names bound to a standard module -> that module
    plain_ok = set()   # their Name nodes used as the base of an attribute access
    expr_ok = set()    # driver expressions written as checked text
    np_ok = set()      # numpy Name nodes used as the base of an attribute access
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) \
                and node.func.id in LITERAL_ATTR_FUNCS:
            if not _literal_attr_ok(node):
                return (f"{node.func.id}() needs a literal attribute name "
                        f"(no dunders), e.g. {node.func.id}(obj, 'name', ...)")
            ok_funcs.add(id(node.func))
        elif isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name.split(".")[0] == "numpy":
                    if alias.name != "numpy":
                        return f"import not allowed: {alias.name} (only 'import numpy')"
                    np_names.add(alias.asname or "numpy")
                if alias.name in PLAIN_MODULES:
                    plain[alias.asname or alias.name] = alias.name
                elif alias.name.split(".")[0] in PLAIN_MODULES and alias.name != "collections.abc":
                    return f"import not allowed: {alias.name}"
        elif isinstance(node, ast.Assign) and isinstance(node.value, ast.Constant) \
                and isinstance(node.value.value, str):
            for t in node.targets:
                if isinstance(t, ast.Attribute) and t.attr == "expression":
                    reason = check_code(node.value.value.strip() or "0")
                    if reason:
                        return f"driver expression: {reason}"
                    expr_ok.add(id(t))
        elif isinstance(node, ast.ImportFrom) and node.module \
                and node.module.split(".")[0] == "numpy":
            if node.module != "numpy":
                return f"import not allowed: {node.module} (only 'import numpy')"
            for alias in node.names:
                if alias.name == "*" or alias.name in NUMPY_FORBIDDEN:
                    return f"numpy.{alias.name} not allowed (numpy file I/O is blocked)"
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name) \
                and node.value.id in np_names:
            if node.attr in NUMPY_FORBIDDEN or node.attr.startswith("_"):
                return f"numpy.{node.attr} not allowed (numpy file I/O is blocked)"
            np_ok.add(id(node.value))
        elif isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name) \
                and node.value.id in plain:
            if _leads_to_module(plain[node.value.id], node.attr):
                return f"attribute not allowed: {plain[node.value.id]}.{node.attr}"
            plain_ok.add(id(node.value))
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                parts = alias.name.split(".")
                if parts[0] not in ALLOWED_MODULES or any(p in FORBIDDEN_ATTRS or p.startswith("_") for p in parts):
                    return f"import not allowed: {alias.name}"
        elif isinstance(node, ast.ImportFrom):
            if node.module and node.module.split(".")[0] not in ALLOWED_MODULES:
                return f"import not allowed: {node.module}"
            names = [*(node.module or "").split(".")[1:], *(a.name for a in node.names)]
            for name in names:          # `from random import _os` would hand over the os module
                if name == "*" or _attr_refused(name) or (
                        node.module in PLAIN_MODULES and name in {a.name for a in node.names}
                        and _leads_to_module(node.module, name)):
                    return f"import not allowed: {node.module}.{name}"
        elif isinstance(node, ast.MatchClass):      # case object(__globals__=g)
            for name in node.kwd_attrs:
                if _attr_refused(name):
                    return f"attribute not allowed: {name}"
        elif isinstance(node, ast.Name):
            if node.id in FORBIDDEN_NAMES:
                return f"name not allowed: {node.id}"
            if node.id in LITERAL_ATTR_FUNCS and id(node) not in ok_funcs:
                return f"name not allowed: {node.id} (only as a direct call with a literal name)"
            if node.id in plain and id(node) not in plain_ok and not isinstance(node.ctx, ast.Store):
                return f"name not allowed: {node.id} (use the module only as {node.id}.something)"
            if node.id in np_names and id(node) not in np_ok \
                    and not isinstance(node.ctx, ast.Store):
                return (f"name not allowed: {node.id} (use the numpy module only as "
                        f"{node.id}.something, not as a value)")
        elif isinstance(node, ast.Attribute):
            if _attr_refused(node.attr):
                return f"attribute not allowed: {node.attr}"
            if node.attr == "expression" and not isinstance(node.ctx, ast.Load) and id(node) not in expr_ok:
                return ("a driver expression must be plain text, e.g. "
                        "driver.expression = 'frame / 24' (Blender runs it, so it is checked)")
    return None


# ------------------------------------------------------------ addon client

def call_addon(host, port, payload, timeout):
    """Send one newline-delimited JSON command to the add-on, return response."""
    with socket.create_connection((host, port), timeout=10) as s:
        s.settimeout(timeout)
        s.sendall((json.dumps(payload) + "\n").encode())
        buf = b""
        while not buf.endswith(b"\n"):
            chunk = s.recv(1 << 16)
            if not chunk:
                break
            buf += chunk
    if not buf:
        raise ConnectionError("empty response from add-on")
    return json.loads(buf.decode())



# ---- Blender process: restart a frozen / crashed Blender (v9.8) -------------
# The add-on runs inside Blender, so a frozen or crashed Blender can't help
# itself. The gateway is a separate process: it can end Blender and start it
# again. Only the Blender at cfg["blender_exe"] is touched.

def _blender_image(cfg):
    """Process name to watch / end. blender-launcher.exe only starts blender.exe
    and exits, so the process that matters is blender.exe."""
    img = os.path.basename(cfg["blender_exe"])
    if img.lower().startswith("blender-launcher"):
        return "blender" + os.path.splitext(img)[1]
    return img


# a console tool started by a program without a console would flash a window
HIDDEN = {"creationflags": 0x08000000} if os.name == "nt" else {}       # CREATE_NO_WINDOW


def _windows_processes():
    """[(pid, executable name)] straight from Windows: asked every 2 s, so no tool is started."""
    import ctypes
    from ctypes import wintypes

    class Entry(ctypes.Structure):
        _fields_ = [("dwSize", wintypes.DWORD), ("cntUsage", wintypes.DWORD),
                    ("th32ProcessID", wintypes.DWORD), ("th32DefaultHeapID", ctypes.c_size_t),
                    ("th32ModuleID", wintypes.DWORD), ("cntThreads", wintypes.DWORD),
                    ("th32ParentProcessID", wintypes.DWORD), ("pcPriClassBase", wintypes.LONG),
                    ("dwFlags", wintypes.DWORD), ("szExeFile", wintypes.WCHAR * 260)]
    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    k.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
    for fn in (k.Process32FirstW, k.Process32NextW):
        fn.argtypes = [wintypes.HANDLE, ctypes.POINTER(Entry)]
    k.CloseHandle.argtypes = [wintypes.HANDLE]
    snap = k.CreateToolhelp32Snapshot(2, 0)             # TH32CS_SNAPPROCESS
    if snap in (None, wintypes.HANDLE(-1).value):
        raise OSError("Windows gave no list of processes")
    try:
        e, out = Entry(), []
        e.dwSize = ctypes.sizeof(Entry)
        more = k.Process32FirstW(snap, ctypes.byref(e))
        while more:
            out.append((e.th32ProcessID, e.szExeFile))
            more = k.Process32NextW(snap, ctypes.byref(e))
        return out
    finally:
        k.CloseHandle(snap)


def _image_pids(img):
    """PIDs of every process with this executable name."""
    try:
        if os.name == "nt":
            return [pid for pid, name in _windows_processes() if name.lower() == img.lower()]
        r = subprocess.run(["pgrep", "-x", os.path.splitext(img)[0]],
                           capture_output=True, text=True, timeout=20)
        return [int(x) for x in r.stdout.split() if x.isdigit()]
    except (OSError, subprocess.TimeoutExpired):
        return []


def _kill_pid(pid, force=True):
    """End one process (and, on Windows, its children). Never a process group:
    a Blender started from a terminal shares the terminal's group."""
    try:
        if os.name == "nt":
            subprocess.run(["taskkill", "/PID", str(int(pid)), "/T"] + (["/F"] if force else []),
                           capture_output=True, timeout=30, **HIDDEN)
        else:
            os.kill(int(pid), signal.SIGKILL if force else signal.SIGTERM)
    except (OSError, ValueError, subprocess.TimeoutExpired):
        pass


def _user_pids(cfg, img):
    """Processes of `img` that are not a headless worker the gateway started:
    ending or watching "Blender" must never touch the worker, and the reverse."""
    workers = set(_worker_pids(cfg))
    return [p for p in _image_pids(img) if p not in workers]


def _blender_running(cfg):
    """True when the user's (headed) Blender runs; workers don't count."""
    return bool(_user_pids(cfg, _blender_image(cfg)))


def _terminate_blender(cfg, wait=20):
    """End the user's Blender (never a worker); True when it is gone."""
    for pid in _user_pids(cfg, _blender_image(cfg)):
        _kill_pid(pid)
    deadline = time.time() + wait
    while time.time() < deadline:
        if not _blender_running(cfg):
            return True
        time.sleep(1)
    return not _blender_running(cfg)


# ---- headless worker Blenders (v9.13) --------------------------------------
# "blenders": {"worker": {"port": 9891, "file": "..."}}: extra
# Blenders the gateway starts itself with `blender -b` on their own port. Any
# command can go to one (`--blender worker`); "main" is the user's Blender on
# addon_port. A .blend open in one Blender can't be opened or saved over in
# another (the last save would silently win).

BLENDER_NAME = re.compile(r"^[a-z][a-z0-9_-]{0,23}$")
HEADLESS_EXPR = ("import sys, addon_utils; addon_utils.enable('studiohand_addon'); m = [x for x in list(sys.modules.values()) "
                 "if isinstance(getattr(x, 'bl_info', None), dict) "
                 "and x.bl_info.get('name') == 'Studiohand' "
                 "and hasattr(x, 'headless_serve')]; "
                 "m[0].headless_serve() if m else sys.exit('the Studiohand add-on "
                 "(0.13 or newer) is not enabled in this Blender')")
_LAST_FILE = {}                  # Blender name -> the .blend it last reported


def _blenders(cfg):
    # handle() points addon_port at the worker while it runs a worker's command
    out = {"main": {"port": int(cfg.get("_main_port") or cfg["addon_port"]), "headless": False}}
    for name, b in (cfg.get("blenders") or {}).items():
        if not isinstance(name, str) or not BLENDER_NAME.match(name) or name == "main":
            raise ValueError(f"bad Blender name in config \"blenders\": {name!r}")
        b = b if isinstance(b, dict) else {"port": b}
        port = int(b.get("port") or 0)
        if not 1024 <= port <= 65535 or port in [x["port"] for x in out.values()]:
            raise ValueError(f"Blender {name!r}: port must be a free number 1024-65535, "
                             "different from the others")
        out[name] = {"port": port, "file": b.get("file"), "headless": True}
    return out


def _workers_path(cfg):
    return os.path.join(cfg.get("_config_dir") or os.getcwd(), "blender_workers.json")


def _workers_state(cfg):
    try:
        with open(_workers_path(cfg), encoding="utf-8") as fh:
            st = json.load(fh)
        return st if isinstance(st, dict) else {}
    except (OSError, ValueError):
        return {}


def _worker_pids(cfg):
    return [int(w["pid"]) for w in _workers_state(cfg).values()
            if isinstance(w, dict) and str(w.get("pid", "")).isdigit()]


def _worker_exe(cfg):
    """`-b` needs blender.exe itself (the launcher returns at once)."""
    exe = cfg["blender_exe"]
    d, img = os.path.split(exe)
    if img.lower().startswith("blender-launcher"):
        exe = os.path.join(d, "blender" + os.path.splitext(img)[1])
    if not os.path.isfile(exe):
        raise ValueError(f"no Blender executable at {exe}")
    return exe


def _launch_worker(cfg, name, port, blend):
    argv = [_worker_exe(cfg), "-b", *([blend] if blend else []), "--python-expr", HEADLESS_EXPR]
    env = dict(os.environ, STUDIOHAND_PORT=str(port))
    log = os.path.join(cfg.get("_config_dir") or os.getcwd(), f"blender_worker_{name}.log")
    kw = {"stdin": subprocess.DEVNULL, "env": env, "close_fds": True,
          "cwd": os.path.dirname(argv[0])}
    if os.name == "nt":
        kw["creationflags"] = (getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
                               | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x200)
                               | getattr(subprocess, "BELOW_NORMAL_PRIORITY_CLASS", 0x4000))
    else:
        kw["start_new_session"] = True
    with open(log, "ab") as fh:
        p = subprocess.Popen(argv, stdout=fh, stderr=subprocess.STDOUT, **kw)
    st = _workers_state(cfg)
    st[name] = {"pid": p.pid, "port": port, "file": blend, "started": utcnow(), "log": log}
    _job_write(_workers_path(cfg), st)
    return p.pid


def _blender_file(cfg, name, port):
    """The .blend a Blender has open: asked live, else what it last reported."""
    try:
        r = call_addon(cfg["addon_host"], port,
                       {"id": "gw-file", "cmd": "ping", "args": {"_probe": True}}, 3)
        f = ((r.get("data") or {}).get("_session") or {}).get("file")
        if f:
            _LAST_FILE[name] = f
            return f
    except (OSError, ValueError, ConnectionError):
        pass
    return _LAST_FILE.get(name) or (_workers_state(cfg).get(name) or {}).get("file")


def _check_file_free(cfg, path, me):
    """Refuse when `path` is open in another Blender."""
    if not path:
        return
    for name, b in _blenders(cfg).items():
        if name == me:
            continue
        f = _blender_file(cfg, name, b["port"])
        if f and f != "<unsaved>" and _norm(f) == _norm(path):
            raise ValueError(f"{os.path.basename(path)} is open in the other Blender ({name!r}): "
                             "one .blend can be open in only one Blender at a time. Save a copy "
                             "(save --dest @/blend/NAME_worker.blend) and work on that")


def cmd_worker(cfg, name, payload):
    """Start / restart / stop a headless worker Blender."""
    b = _blenders(cfg)[name]
    if not cfg.get("blender_exe"):
        raise ValueError("Blender was not found on this PC")
    st = _workers_state(cfg).get(name) or {}
    pid = st.get("pid")
    if payload.get("stop"):
        was = bool(pid and _pid_alive(pid))
        if was:
            _kill_pid(pid)
            for _ in range(20):
                if not _pid_alive(pid):
                    break
                time.sleep(0.5)
        s = _workers_state(cfg)
        s.pop(name, None)
        _job_write(_workers_path(cfg), s)
        _LAST_FILE.pop(name, None)
        return {"blender": name, "stopped": not (pid and _pid_alive(pid)), "was_running": was}
    version = _addon_ping(cfg)
    if version and not payload.get("force"):
        raise ValueError(f"the worker {name!r} answers (add-on {version}): it is not frozen. "
                         "Pass force to restart it anyway (its unsaved changes are lost), or "
                         "open another file with `open`")
    if pid and _pid_alive(pid):
        _kill_pid(pid)
        for _ in range(20):
            if not _pid_alive(pid):
                break
            time.sleep(0.5)
    blend = payload.get("path") or b.get("file")
    _check_file_free(cfg, blend, name)
    new = _launch_worker(cfg, name, b["port"], blend)
    deadline = time.time() + float(cfg.get("restart_wait_seconds") or 120)
    back = None
    while time.time() < deadline:
        time.sleep(2)
        back = _addon_ping(cfg)
        if back or not _pid_alive(new):
            break
    log = (_workers_state(cfg).get(name) or {}).get("log")
    return {"blender": name, "started": True, "pid": new, "port": b["port"], "file": blend,
            "addon_version": back, "back": bool(back),
            "note": None if back else (f"the worker did not answer: see {log} (is the add-on "
                                       "switched on in Blender's preferences?)")}


def cmd_blenders(cfg):
    """Every Blender the gateway knows: port, running, file, add-on version."""
    out = {}
    st = _workers_state(cfg)
    for name, b in _blenders(cfg).items():
        try:
            r = call_addon(cfg["addon_host"], b["port"],
                           {"id": "gw-list", "cmd": "ping", "args": {"_probe": True}}, 3)
            d = r.get("data") or {}
            info = {"online": r.get("status") == "ok", "addon_version": d.get("addon_version"),
                    "file": (d.get("_session") or {}).get("file")}
        except (OSError, ValueError, ConnectionError):
            info = {"online": False}
        info.update(port=b["port"], headless=b["headless"])
        if name in st:
            info["pid"] = st[name].get("pid")
            info["process_alive"] = _pid_alive(st[name].get("pid"))
        out[name] = info
    return {"blenders": out}


def _launch_blender(cfg, blend=None):
    """Start Blender detached from the gateway (it outlives a gateway restart)."""
    argv = [cfg["blender_exe"], *list(cfg.get("blender_args") or [])]
    if blend:
        argv.append(blend)
    kw = {"stdin": subprocess.DEVNULL, "stdout": subprocess.DEVNULL,
          "stderr": subprocess.DEVNULL, "close_fds": True}
    if os.name == "nt":
        # a hidden console, not none: console tools the program starts use it instead of opening their own
        kw["creationflags"] = (getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
                               | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x200))
    else:
        kw["start_new_session"] = True
    subprocess.Popen(argv, **kw)


def _addon_ping(cfg, timeout=5):
    """The add-on's version when it answers, else None."""
    try:
        r = call_addon(cfg["addon_host"], cfg["addon_port"],
                       {"id": "restart-check", "cmd": "ping", "args": {"_probe": True}},
                       timeout)
    except (OSError, ValueError, ConnectionError):
        return None
    if r.get("status") != "ok":
        return None
    return (r.get("data") or {}).get("addon_version") or "?"


def cmd_restart_blender(cfg, payload):
    """End Blender (when it runs) and start it again, then wait for the add-on."""
    if not cfg.get("blender_exe"):
        raise ValueError("Blender was not found on this PC")
    if not os.path.isfile(cfg["blender_exe"]):
        raise ValueError(f"blender_exe not found: {cfg['blender_exe']}")
    version = _addon_ping(cfg)
    if version and not payload.get("force"):
        raise ValueError(f"Blender answers (add-on {version}): it is not frozen. For a stuck "
                         "render use cancel-render; pass force to restart it anyway "
                         "(unsaved changes are lost)")
    running = _blender_running(cfg)
    ended = _terminate_blender(cfg) if running else True
    if not ended:
        raise ValueError("Blender did not end; it still runs")
    blend = payload.get("path") or cfg.get("blender_file")
    _launch_blender(cfg, blend)
    deadline = time.time() + float(cfg.get("restart_wait_seconds") or 120)
    back = None
    while time.time() < deadline:
        time.sleep(3)
        back = _addon_ping(cfg)
        if back:
            break
    return {"was_running": running, "was_answering": bool(version), "ended": running,
            "started": True, "file": blend or None, "addon_version": back,
            "back": bool(back),
            "note": None if back else "Blender was started but the add-on did not answer "
                                      "yet: check `status` in a minute"}


_watch = {"seen_alive": False, "restarts": []}


def blender_watchdog(cfg):
    """Start Blender again when its process is gone (crash). Never ends a
    running Blender: a long render or a freeze is left alone."""
    poll = max(5, int(cfg.get("watchdog_poll_seconds") or 30))
    print(f"[gateway] watchdog: Blender is started again if it crashes ({cfg['blender_exe']})")
    while True:
        try:
            watchdog_tick(cfg)
        except Exception as e:      # keep watching
            print(f"[gateway] watchdog error: {e}", file=sys.stderr)
        time.sleep(poll)


def watchdog_tick(cfg, now=None):
    """One watchdog check; returns what it did ('alive', 'restarted', ...)."""
    now = now or time.time()
    if _blender_running(cfg):
        _watch["seen_alive"] = True
        return "alive"
    if not _watch["seen_alive"]:
        return "not started yet"        # the user hasn't started Blender: not a crash
    recent = [t for t in _watch["restarts"] if now - t < 600]
    if len(recent) >= 3:
        return "gave up"                # crashing over and over: leave it to a person
    _watch["restarts"] = recent + [now]
    _watch["seen_alive"] = False
    print(f"[gateway] watchdog: Blender is gone, starting it again "
          f"({cfg.get('blender_file') or 'no file'})")
    _launch_blender(cfg, cfg.get("blender_file"))
    return "restarted"


# ---- host jobs: approved scripts on this PC, outside Blender (v9.9) --------
# `job NAME` runs <jobs_dir>/NAME.py outside Blender. Two checks before it runs:
#   1. the script matches its fingerprint in manifest.json;
#   2. the person approved exactly that fingerprint on this PC (they see the whole
#      script in the window). An edited script has to be approved again.
# The bytes that were checked are the bytes that run (copied to a private temp
# folder, started with `python -I`). Arguments stay inside the project folder, but a
# job is a real program: approving it is the control.

JOB_NAME = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")
JOB_ID = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}-\d{8}T\d{6}-[0-9a-f]{6}$")
JOB_SCRIPT_MAX = 1 << 20
JOB_TAIL_BYTES = 200 * 1024
JOB_MAX_ARGS = 64
JOB_ARG_MAX = 2048
_JOBS = {}                       # job id -> live record of a job this gateway started
_JOBS_LOCK = threading.Lock()


def _jobs_dir(cfg):
    return Path(cfg["jobs_dir"]).resolve()


def _job_approvals_path(cfg):
    return os.path.abspath(cfg.get("job_approvals") or os.path.join(
        cfg.get("_config_dir") or os.getcwd(), "job_approvals.json"))


def _job_hash(data):
    """sha256 of the script text with line endings normalised (a Windows
    checkout must hash like the committed file)."""
    return hashlib.sha256(data.replace(b"\r\n", b"\n")).hexdigest()


def _job_manifest(cfg):
    f = _jobs_dir(cfg) / "manifest.json"
    try:
        m = json.loads(f.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise ValueError(f"no manifest.json in the jobs folder ({f})")
    except (OSError, ValueError) as e:
        raise ValueError(f"jobs/manifest.json unreadable: {e}")
    if not isinstance(m, dict):
        raise ValueError("jobs/manifest.json must be an object {name: {sha256, desc, timeout}}")
    return m


def _job_approvals(cfg):
    try:
        with open(_job_approvals_path(cfg), encoding="utf-8") as fh:
            a = json.load(fh)
        return a if isinstance(a, dict) else {}
    except (OSError, ValueError):
        return {}


def _job_load(cfg, name, need_approval=True):
    """Vet a job: returns {name, data, sha256, desc, timeout, path}; raises
    ValueError with the reason (agent- and user-readable)."""
    if not isinstance(name, str) or not JOB_NAME.match(name):
        raise ValueError(f"unsafe job name: {name!r} (letters, digits, - and _ only)")
    jobs = _jobs_dir(cfg)
    script = (jobs / f"{name}.py")
    real = os.path.realpath(script)
    if not _inside(real, str(jobs)) or _norm(os.path.dirname(real)) != _norm(str(jobs)):
        raise ValueError(f"{name}.py is not a script directly inside jobs/")
    if not os.path.isfile(real):
        raise ValueError(f"no such job: {name} (`job --list` shows what this PC has)")
    if os.path.getsize(real) > JOB_SCRIPT_MAX:
        raise ValueError(f"{name}.py is larger than {JOB_SCRIPT_MAX // 1024} KB")
    entry = _job_manifest(cfg).get(name)
    if not isinstance(entry, dict) or not entry.get("sha256"):
        raise ValueError(f"{name} is not listed in jobs/manifest.json")
    with open(real, "rb") as fh:
        data = fh.read().replace(b"\r\n", b"\n")
    sha = hashlib.sha256(data).hexdigest()
    if sha != str(entry["sha256"]).lower():
        raise ValueError(f"{name}.py does not match its jobs/manifest.json fingerprint "
                         f"(file {sha[:12]}, manifest {str(entry['sha256'])[:12]}): refused")
    ok = (_job_approvals(cfg).get(name) or {}).get("sha256")
    if need_approval and ok != sha:
        raise ValueError(
            f"job {name} ({sha[:12]}) is {'changed since it was approved' if ok else 'not approved'}"
            f" on this PC: the person approves it in the Studiohand window")
    return {"name": name, "data": data, "sha256": sha, "path": real,
            "desc": str(entry.get("desc") or ""), "timeout": entry.get("timeout")}


def approve_job(cfg, name, sha):
    """Remember the person's yes for exactly this script."""
    job = _job_load(cfg, name, need_approval=False)
    if job["sha256"] != sha:
        raise ValueError(f"{name}.py changed while it was waiting for approval")
    a = _job_approvals(cfg)
    a[name] = {"sha256": sha, "approved": utcnow()}
    _job_write(_job_approvals_path(cfg), a)


_PATHLIKE = re.compile(r"^([A-Za-z]:[\\/]|[\\/]|~)")


def _job_args(cfg, proj, raw_args):
    """Vet and expand the arguments: '@/x' = the project's folder; anything
    that is a path must stay inside that folder (also in --key=value)."""
    if raw_args is None:
        return []
    if not isinstance(raw_args, list) or not all(isinstance(a, (str, int, float)) for a in raw_args):
        raise ValueError("args must be a list of strings")
    if len(raw_args) > JOB_MAX_ARGS:
        raise ValueError(f"at most {JOB_MAX_ARGS} arguments")
    mdir = managed_dir(cfg, proj)
    out = []
    for a in map(str, raw_args):
        if len(a) > JOB_ARG_MAX or any(c in a for c in "\x00\r\n"):
            raise ValueError(f"bad argument (too long or control characters): {a[:60]!r}")
        key, sep, val = a.partition("=") if a.startswith("--") and "=" in a else ("", "", a)
        v = expand_managed(cfg, val, proj)
        pathlike = (v != val or bool(_PATHLIKE.match(v)) or v.startswith("//")
                    or ".." in v.replace("\\", "/").split("/"))
        if pathlike and not _inside(v, mdir):
            raise ValueError(f"argument points outside the project folder ({mdir}): {a!r}")
        if v != val:                    # an @/ path: make sure its folder exists
            os.makedirs(os.path.dirname(v) or mdir, exist_ok=True)
        out.append(f"{key}={v}" if sep else v)
    return out


def _job_kill(cfg, proj, jid):
    """Stop a running job (the whole process tree)."""
    if not isinstance(jid, str) or not JOB_ID.match(jid):
        raise ValueError(f"bad job id: {jid!r}")
    with _JOBS_LOCK:
        live = _JOBS.get(jid)
    if live is None or live.get("project") != proj or live["done"]:
        raise ValueError(f"{jid} is not running under this gateway (`job --status {jid}`)")
    live["rec"]["killed"] = True
    _kill_tree(live["proc"].pid)
    for _ in range(40):
        if live["done"]:
            break
        time.sleep(0.25)
    return {"id": jid, "killed": True, "state": live["rec"].get("state"),
            "ended": bool(live["done"])}


class _Tail:
    """Keeps the last `cap` bytes of a stream and writes the first `disk_cap`
    bytes to a log file."""
    def __init__(self, path, cap=JOB_TAIL_BYTES, disk_cap=20 << 20):
        self.buf, self.cap, self.written, self.disk_cap = bytearray(), cap, 0, disk_cap
        self.total = 0
        self.fh = open(path, "wb")

    def feed(self, chunk):
        self.total += len(chunk)
        self.buf += chunk
        if len(self.buf) > self.cap:
            del self.buf[:len(self.buf) - self.cap]
        if self.written < self.disk_cap:
            part = chunk[:self.disk_cap - self.written]
            self.fh.write(part)
            self.fh.flush()
            self.written += len(part)

    def text(self, n=JOB_TAIL_BYTES):
        return bytes(self.buf[-n:]).decode("utf-8", "replace") if n else ""

    def close(self):
        try:
            self.fh.close()
        except OSError:
            pass


def _job_pump(stream, tail):
    try:
        while True:
            chunk = stream.read1(65536)      # what is there now: read() would wait for 64 KB
            if not chunk:
                break
            tail.feed(chunk)
    except (OSError, ValueError):
        pass


def _feed(stream, data):
    try:
        with stream:
            stream.write(data)
    except (OSError, ValueError):
        pass                        # the program ended without reading it all


def _kill_tree(pid):
    try:
        if os.name == "nt":
            subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"],
                           capture_output=True, timeout=30, **HIDDEN)
        else:
            os.killpg(os.getpgid(pid), signal.SIGKILL)
    except (OSError, subprocess.TimeoutExpired, ProcessLookupError):
        pass


def _pid_alive(pid):
    if not pid:
        return False
    try:
        if os.name == "nt":
            return any(p == int(pid) for p, _ in _windows_processes())
        try:                        # a child we started and that ended: collect it
            done, _ = os.waitpid(int(pid), os.WNOHANG)
            if done:
                return False
        except ChildProcessError:
            pass
        os.kill(int(pid), 0)
        return True
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return False


def _job_write(path, rec):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(rec, fh, ensure_ascii=False, indent=1)
    for attempt in range(20):
        try:
            os.replace(tmp, path)
            break
        except PermissionError:
            if attempt == 19: raise
            time.sleep(.05)


def _job_supervise(live, rec, path, timeout, tmpdir):
    """Wait for the process, enforce the timeout (kills the whole tree), keep
    the status file current, then record how it ended."""
    proc, out_t, err_t = live["proc"], live["out"], live["err"]
    started, last, state = rec["started_ts"], 0.0, None
    try:
        while True:
            try:
                proc.wait(timeout=0.5)
                break
            except subprocess.TimeoutExpired:
                pass
            if time.time() - started > timeout:
                state = "timeout"
                _kill_tree(proc.pid)
                try:
                    proc.wait(timeout=15)
                except subprocess.TimeoutExpired:
                    pass
                break
            if time.time() - last > 5:
                last = time.time()
                rec.update(stdout_tail=out_t.text(4000), stderr_tail=err_t.text(4000))
                try:
                    _job_write(path, rec)
                except OSError:
                    pass
        for t in live["threads"]:
            t.join(timeout=5)
        rc = proc.returncode
        state = state or ("killed" if rec.get("killed") else "done" if rc == 0 else "failed")
        rec.update(state=state, exit_code=rc,
                   ended=utcnow(), elapsed_s=round(time.time() - started, 1),
                   stdout_tail=out_t.text(), stderr_tail=err_t.text(),
                   truncated={"stdout": out_t.total > JOB_TAIL_BYTES,
                              "stderr": err_t.total > JOB_TAIL_BYTES})
        rec.pop("started_ts", None)
        try:
            _job_write(path, rec)
        except OSError as e:
            print(f"[gateway] job {rec['id']}: status file not written: {e}", file=sys.stderr)
    finally:
        for stream in (proc.stdout, proc.stderr):
            try:
                stream.close()
            except OSError:
                pass
        out_t.close()
        err_t.close()
        shutil.rmtree(tmpdir, ignore_errors=True)
        live["done"] = True
        live["rec"] = dict(rec)


def cmd_job(cfg, payload, proj):
    if payload.get("kill"):
        return _job_kill(cfg, proj, payload["kill"])
    program = payload.get("program")        # a program of this PC, by its command line
    py = cfg.get("job_python")
    if program:
        exe = _app_entry(cfg, program)
        job = {"name": str(program).lower(), "data": None, "sha256": None, "timeout": None}
    elif not py:
        raise ValueError("no Python for jobs on this PC (Blender's own is used when Blender is found)")
    elif not os.path.isfile(py):
        raise ValueError(f"job_python not found: {py}")
    else:
        job = _job_load(cfg, payload.get("script"))
    argv_args = (_app_args if program else _job_args)(cfg, proj, payload.get("args"))
    files, stdin = _app_scripts(cfg, program, payload)
    detach = bool(payload.get("detach"))
    cap = int(cfg.get("job_max_timeout") or 3600)
    fg_max = int(cfg.get("job_foreground_max") or 100)
    default = job["timeout"] if isinstance(job["timeout"], (int, float)) else cfg.get("job_default_timeout", 900)
    timeout = payload.get("timeout")
    if timeout is None:
        timeout = default if detach else min(default, fg_max)
    try:
        timeout = float(timeout)
    except (TypeError, ValueError):
        raise ValueError(f"bad timeout: {timeout!r}")
    if timeout <= 0:
        raise ValueError("timeout must be positive")
    timeout = min(timeout, cap)
    if not detach and timeout > fg_max:
        raise ValueError(f"a job that holds the command open may run at most {fg_max} s (the "
                         "command gives up after about 120 s): pass detach, then `job --status ID`")
    mdir = managed_dir(cfg, proj)
    jobdir = os.path.join(mdir, "_jobs")
    os.makedirs(jobdir, exist_ok=True)
    with _JOBS_LOCK:
        running = {i: j["rec"]["script"] for i, j in _JOBS.items() if not j.get("done")}
        same = [i for i, name in running.items() if name == job["name"]]
        if same or len(running) >= int(cfg.get("job_max_concurrent") or 1):
            raise ValueError(f"{job['name'] if same else f'{len(running)} jobs'} already running "
                             f"({', '.join(same or running)}), maybe for another agent: wait and try again "
                             "(`job --status ID` shows how far it is). Stop it with `job --kill ID` only if it is yours")
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S")
        jid = f"{job['name']}-{stamp}-{os.urandom(3).hex()}"
        tmpdir = tempfile.mkdtemp(prefix="studiohand-job-")
        try:
            if program:
                for n, text in files.items():
                    with open(os.path.join(tmpdir, n), "w", encoding="utf-8", newline="") as fh:
                        fh.write(text)
                argv = [exe, *(re.sub(r"\{file:([^{}]+)\}", lambda m: os.path.join(tmpdir, m[1])
                                      if m[1] in files else m[0], a) for a in argv_args)]
            else:
                script = os.path.join(tmpdir, f"{job['name']}.py")
                with open(script, "wb") as fh:  # the bytes that were hashed are the bytes that run
                    fh.write(job["data"])
                argv = [py, "-I", "-u", script, *argv_args]
            env = {k: v for k, v in os.environ.items()
                   if not any(w in k.upper() for w in ("TOKEN", "SECRET", "PASSWORD", "STUDIOHAND"))}
            env.update({str(k): str(v) for k, v in (cfg.get("job_env") or {}).items()})
            env.update(PYTHONIOENCODING="utf-8", PYTHONUNBUFFERED="1", JOB_ID=jid,
                       JOB_PROJECT=proj, JOB_DIR=mdir)
            kw = {"cwd": mdir, "env": env, "stdin": subprocess.DEVNULL if stdin is None else subprocess.PIPE,
                  "stdout": subprocess.PIPE, "stderr": subprocess.PIPE}
            if os.name == "nt":
                kw["creationflags"] = (getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x200)
                                       | getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
                                       | getattr(subprocess, "BELOW_NORMAL_PRIORITY_CLASS", 0x4000))
            else:
                kw["start_new_session"] = True
                kw["preexec_fn"] = lambda: os.nice(10)     # Blender and the user come first
            proc = subprocess.Popen(argv, **kw)
        except Exception:
            shutil.rmtree(tmpdir, ignore_errors=True)
            raise
        cap_b = int(float(cfg.get("job_log_cap_mb") or 20) * (1 << 20))
        out_t = _Tail(os.path.join(jobdir, f"{jid}.out.log"), disk_cap=cap_b)
        err_t = _Tail(os.path.join(jobdir, f"{jid}.err.log"), disk_cap=cap_b)
        threads = [threading.Thread(target=_job_pump, args=(proc.stdout, out_t), daemon=True),
                   threading.Thread(target=_job_pump, args=(proc.stderr, err_t), daemon=True)]
        rec = {"id": jid, "script": job["name"], "sha256": job["sha256"], "args": argv_args,
               "project": proj, "state": "running", "started": utcnow(), "started_ts": time.time(),
               "pid": proc.pid, "timeout": timeout, "detach": detach,
               "logs": [f"_jobs/{jid}.out.log", f"_jobs/{jid}.err.log"]}
        live = {"proc": proc, "out": out_t, "err": err_t, "threads": threads, "rec": rec,
                "done": False, "project": proj}
        _JOBS[jid] = live
        while len(_JOBS) > 64:                  # forget the oldest finished ones
            old = next((i for i, j in _JOBS.items() if j.get("done")), None)
            if old is None:
                break
            del _JOBS[old]
    for t in threads:
        t.start()
    if stdin is not None:
        threading.Thread(target=_feed, args=(proc.stdin, stdin.encode("utf-8")), daemon=True).start()
    status_path = os.path.join(jobdir, f"{jid}.json")
    try:
        _job_write(status_path, {k: v for k, v in rec.items() if k != "started_ts"})
    except OSError:
        pass
    sup = threading.Thread(target=_job_supervise,
                           args=(live, rec, status_path, timeout, tmpdir), daemon=True)
    sup.start()
    if detach:
        return {"id": jid, "state": "running", "detach": True, "timeout": timeout,
                "status_file": f"@/_jobs/{jid}.json",
                "next": f"job --status {jid}   (job --log {jid} for the full output)"}
    sup.join()
    return {k: v for k, v in live["rec"].items() if k != "started_ts"}


def _job_record(cfg, proj, jid, tail):
    """Status of one job: live while this gateway runs it, the status file after."""
    if not isinstance(jid, str) or not JOB_ID.match(jid):
        raise ValueError(f"bad job id: {jid!r}")
    with _JOBS_LOCK:
        live = _JOBS.get(jid)
    if live is not None and live.get("project") != proj:
        live = None
    if live is not None and not live["done"]:
        rec = {k: v for k, v in live["rec"].items() if k != "started_ts"}
        rec["elapsed_s"] = round(time.time() - live["rec"]["started_ts"], 1)
        rec["stdout_tail"], rec["stderr_tail"] = live["out"].text(tail), live["err"].text(tail)
        return rec
    path = os.path.join(managed_dir(cfg, proj), "_jobs", f"{jid}.json")
    try:
        with open(path, encoding="utf-8") as fh:
            rec = json.load(fh)
    except FileNotFoundError:
        raise ValueError(f"no such job in this project: {jid}")
    if rec.get("state") == "running" and live is None:
        # a status file of a job that no gateway process is watching any more
        if _pid_alive(rec.get("pid")):
            rec["note"] = "the gateway restarted since: output and timeout are no longer tracked"
        else:
            rec.update(state="lost", note="the process is gone and the gateway never saw it end "
                                          "(gateway restarted or PC rebooted)")
            try:
                _job_write(path, rec)
            except OSError:
                pass
    for k in ("stdout_tail", "stderr_tail"):
        if isinstance(rec.get(k), str):
            rec[k] = rec[k][-tail:] if tail else ""
    return rec


def cmd_job_status(cfg, payload, proj):
    """job_status: {list: true} | {id, tail}"""
    if payload.get("list"):
        man = _job_manifest(cfg)
        appr = _job_approvals(cfg)
        jobs_dir = _jobs_dir(cfg)
        listing = {}
        for name, e in sorted(man.items()):
            if not isinstance(e, dict) or not JOB_NAME.match(str(name)):
                continue
            f = jobs_dir / f"{name}.py"
            sha = _job_hash(f.read_bytes()) if f.is_file() else None
            state = ("missing" if sha is None else
                     "changed (manifest mismatch)" if sha != str(e.get("sha256", "")).lower() else
                     "approved" if (appr.get(name) or {}).get("sha256") == sha else
                     "not approved on this PC")
            listing[name] = {"state": state, "desc": e.get("desc"), "timeout": e.get("timeout"),
                             "sha256": sha[:12] if sha else None}
        recent = []
        d = os.path.join(managed_dir(cfg, proj), "_jobs")
        if os.path.isdir(d):
            files = sorted((f for f in os.listdir(d) if f.endswith(".json")), reverse=True)[:10]
            for f in files:
                try:
                    r = _job_record(cfg, proj, f[:-5], 0)
                    recent.append({k: r.get(k) for k in ("id", "state", "exit_code", "started", "elapsed_s")})
                except ValueError:
                    pass
        return {"jobs": listing, "recent": recent, "job_python": bool(cfg.get("job_python")),
                "max_timeout": cfg.get("job_max_timeout")}
    tail = max(0, min(int(payload.get("tail") or 4000), JOB_TAIL_BYTES))
    return _job_record(cfg, proj, payload.get("id"), tail)


# ---- programs: open / close / list, or run one from its command line --------
# Only programs the person added ({name: path to .exe}); agents can't add one. Arguments: '@/'
# = the project's folder; anything path-like must be inside the file roots.

APP_NAME = re.compile(r"^[a-z0-9][a-z0-9_-]{0,31}$")


_APP_CFG = {}                    # the config, for the worker PIDs app commands must skip


def _image_running(img):
    return bool(_user_pids(_APP_CFG, img))


def _image_close(img, force):
    """Ask the program to close (it may ask to save); force ends it. Never a worker."""
    for pid in _user_pids(_APP_CFG, img):
        _kill_pid(pid, force=force)


def _app_image(exe):
    img = os.path.basename(exe)
    if img.lower().startswith("blender-launcher"):
        return "blender" + os.path.splitext(img)[1]
    return img


def _app_entry(cfg, name):
    apps = {str(k).lower(): v for k, v in (cfg.get("apps") or {}).items()}
    if not isinstance(name, str) or not APP_NAME.match(name.lower()):
        raise ValueError(f"bad app name: {name!r}")
    exe = apps.get(name.lower())
    if not exe:
        raise ValueError(f"{name!r} is not one of this PC's programs "
                         f"({', '.join(sorted(apps)) or 'none yet'}): the person adds it in the Studiohand window")
    if not os.path.isfile(exe):
        raise ValueError(f"{name}: program not found at {exe}")
    return exe


def _app_roots(cfg, proj):
    roots = file_roots(cfg, True, None)
    try:
        roots.append(managed_dir(cfg, proj))
    except ValueError:
        pass
    return roots


def _app_args(cfg, proj, raw_args):
    if raw_args is None:
        return []
    if not isinstance(raw_args, list) or len(raw_args) > JOB_MAX_ARGS:
        raise ValueError(f"args must be a list of at most {JOB_MAX_ARGS} strings")
    roots = _app_roots(cfg, proj)
    out = []
    for a in map(str, raw_args):
        if len(a) > JOB_ARG_MAX or any(c in a for c in "\x00\r\n"):
            raise ValueError(f"bad argument: {a[:60]!r}")
        key, sep, val = a.partition("=") if a.startswith("-") and "=" in a else ("", "", a)
        v = expand_managed(cfg, val, proj)
        pathlike = (v != val or bool(_PATHLIKE.match(v)) or v.startswith("//")
                    or ".." in v.replace("\\", "/").split("/"))
        if pathlike:
            if not any(_inside(v, r) for r in roots):
                raise ValueError(f"argument outside the allowed folders: {a!r}")
            _check_not_protected(cfg, v)
            check_not_off(cfg, v)
            if v != val:                # an @/ path: its folder has to exist
                os.makedirs(os.path.dirname(v), exist_ok=True)
        out.append(f"{key}={v}" if sep else v)
    return out


SCRIPT_FILE = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,79}")


def _app_scripts(cfg, program, payload):
    """The agent's own files and input for a program run. Only where the person switched that on."""
    files, stdin = payload.get("files") or {}, payload.get("stdin")
    if not files and stdin is None:
        return {}, None
    if not program or str(program).lower() not in (cfg.get("app_scripts") or []):
        raise ValueError(f"own scripts are switched off for {program or 'jobs'}: the person can allow them in the "
                         "Studiohand window (Programs, Allow scripts)")
    if not isinstance(files, dict) or len(files) > 10 or not all(
            isinstance(k, str) and SCRIPT_FILE.fullmatch(k) and isinstance(v, str) for k, v in files.items()):
        raise ValueError("files: at most 10, plain file names to text")
    if stdin is not None and not isinstance(stdin, str):
        raise ValueError("stdin must be a text")
    if sum(map(len, files.values())) + len(stdin or "") > 1_000_000:
        raise ValueError("the scripts are larger than 1 MB together")
    return files, stdin


def cmd_app(cfg, payload, proj):
    _APP_CFG.clear()
    _APP_CFG.update(cfg)
    action = payload.get("action") or "list"
    if action == "list":
        out = {}
        for name, exe in sorted((cfg.get("apps") or {}).items()):
            out[name] = {"path": exe, "installed": os.path.isfile(exe),
                         "running": _image_running(_app_image(exe)),
                         "own_scripts": name in (cfg.get("app_scripts") or [])}
        return {"apps": out, "note": None if out else
                "no programs yet: the person adds them in the Studiohand window"}
    name = payload.get("name")
    exe = _app_entry(cfg, name)
    img = _app_image(exe)
    if action in ("open", "close") and name.lower() in (cfg.get("app_console") or []):
        raise ValueError(f"{name} has no window of its own: use `app run {name}`")      # closing would end every shell
    if action == "open":
        args = _app_args(cfg, proj, payload.get("args"))
        cwd = payload.get("cwd")
        if cwd:
            cwd = expand_managed(cfg, cwd, proj)
            if not any(_inside(cwd, r) for r in _app_roots(cfg, proj)):
                raise ValueError(f"cwd outside the allowed folders: {cwd}")
            os.makedirs(cwd, exist_ok=True)
        kw = {"stdin": subprocess.DEVNULL, "stdout": subprocess.DEVNULL,
              "stderr": subprocess.DEVNULL, "close_fds": True,
              "cwd": cwd or os.path.dirname(exe)}
        if os.name == "nt":
            # a hidden console, not none: console tools the program starts use it instead of opening their own
            kw["creationflags"] = (getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
                                   | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x200))
        else:
            kw["start_new_session"] = True
        p = subprocess.Popen([exe, *args], **kw)
        time.sleep(2)
        return {"opened": name, "pid": p.pid, "args": args,
                "running": p.poll() is None or _image_running(img)}
    if action == "close":
        if not _image_running(img):
            return {"closed": name, "was_running": False}
        _image_close(img, bool(payload.get("force")))
        for _ in range(20):
            if not _image_running(img):
                return {"closed": name, "was_running": True, "forced": bool(payload.get("force"))}
            time.sleep(1)
        return {"closed": False, "still_running": True,
                "note": "it is still open (probably asking to save): close again with force "
                        "to end it (unsaved work is lost), or let the user decide"}
    raise ValueError(f"unknown app action: {action!r} (open, close, list)")


def utcnow():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


# --------------------------------------------------------------- path scope

SAFE_NAME = re.compile(r"^[A-Za-z0-9_\-\.]{1,80}$")


SAFE_SLUG = re.compile(r"^[a-z0-9][a-z0-9\-]{0,48}$")

def safe_slug(project):
    """Validate a project slug; default when absent."""
    p = (project or "default").strip() if isinstance(project, str) else "default"
    if p == "default" or SAFE_SLUG.match(p):
        return p
    raise ValueError(f"unsafe project slug: {p!r}")

def safe_relpath(project_root, folder, name, suffix):
    """Build an absolute path strictly inside project_root/<folder>; reject escapes."""
    if not SAFE_NAME.match(name or ""):
        raise ValueError(f"unsafe name: {name!r}")
    root = Path(project_root).resolve()
    target_dir = (root / folder).resolve()
    target_dir.mkdir(parents=True, exist_ok=True)
    target = (target_dir / f"{name}{suffix}").resolve()
    if not str(target).startswith(str(root)):
        raise ValueError("path escapes project root")
    return target


# ------------------------------------------------------------ file access
# put/get/audio/mixdown/save --beside take a path from the agent. The gateway
# resolves it and checks it against the allowed roots BEFORE anything touches
# the disk; the add-on only ever receives an already-vetted absolute path.

def _open_blend_dir(cfg):
    """Folder of the .blend open in Blender (None if unsaved or Blender offline)."""
    try:
        # _probe: the add-on answers without touching its "since the last
        # command" state, so the real command still reports the user's edits
        r = call_addon(cfg["addon_host"], cfg["addon_port"],
                       {"id": "gw-probe", "cmd": "ping", "args": {"_probe": True}}, 10)
        f = ((r.get("data") or {}).get("_session") or {}).get("file") or ""
    except (OSError, ValueError, ConnectionError):
        return None
    if not f or f == "<unsaved>":
        return None
    return os.path.dirname(f)


def _norm(p):
    return os.path.normcase(os.path.realpath(p))


def _inside(path, root):
    path, root = _norm(path), _norm(root)
    return path == root or path.startswith(root.rstrip("\\/") + os.sep)


def _job_venv_root(cfg):
    py = cfg.get("job_python")
    if not py:
        return None
    d = os.path.dirname(py)
    return os.path.dirname(d) if os.path.basename(d).lower() in ("scripts", "bin") else d


def _protected_paths(cfg):
    """Never transferred or changed through file commands, even inside an open
    root: the job interpreter's environment, jobs/scripts, approved fingerprints
    and Studiohand's own settings and program files."""
    out = [_job_approvals_path(cfg), str(_jobs_dir(cfg)), _workers_path(cfg),
           str(Path(sys.executable).parent if getattr(sys, "frozen", False)
               else Path(__file__).resolve().parent.parent)]    # Studiohand itself
    if cfg.get("_config_dir"):
        out.append(cfg["_config_dir"])
    if cfg.get("_config_path"):
        out.append(cfg["_config_path"])
    venv = _job_venv_root(cfg)
    if venv:
        out.append(venv)
    return out


def _check_not_protected(cfg, path):
    for pr in _protected_paths(cfg):
        if _inside(path, pr):
            raise ValueError(f"{path} is protected (job environment, approvals or jobs/): "
                             "an agent can't transfer or change it")


def file_roots(cfg, write, blend_dir=None):
    """Folders a file command may touch: project_root and the open .blend's
    folder always; plus writable_roots (write) or readable_roots + writable_roots (read)."""
    roots = [str(Path(cfg["project_root"]).resolve())]
    if blend_dir:
        roots.append(blend_dir)
    extra = list(cfg.get("writable_roots") or [])
    if not write:
        extra += list(cfg.get("readable_roots") or [])
    roots += [str(Path(r)) for r in extra if r]
    if cfg.get("managed_root"):
        roots.append(str(Path(cfg["managed_root"])))
    return roots


def check_not_off(cfg, path):
    """A folder the person set to Off stays off, even inside an open folder; a more
    specific open folder inside it wins back."""
    def depth(roots):
        return max([len(_norm(r)) for r in roots if r and _inside(path, r)] or [-1])
    if depth(cfg.get("denied_roots") or []) > depth([*(cfg.get("readable_roots") or []),
                                                     *(cfg.get("writable_roots") or [])]):
        raise ValueError(f"{path} is in a folder the person switched off for agents")


def managed_dir(cfg, proj):
    """<managed_root>/<project> (not created here)."""
    root = cfg.get("managed_root")
    if not root:
        raise ValueError("no project folder is set: the person picks one in the Studiohand window")
    return os.path.join(str(Path(root)), safe_slug(proj))


def expand_managed(cfg, raw, proj):
    """'@/renders/x_' -> <managed_root>/<project>/renders/x_ ; other paths unchanged."""
    if isinstance(raw, str) and raw.strip().startswith("@/"):
        rest = raw.strip()[2:].replace("/", os.sep)
        if ".." in rest.replace("\\", "/").split("/"):
            raise ValueError(f"'..' not allowed in {raw!r}")
        return os.path.join(managed_dir(cfg, proj), rest)
    return raw


def resolve_file(cfg, raw, write, exts=None, blend_dir=None):
    """Agent path -> vetted absolute path. '//' means the open .blend's folder.
    Raises ValueError with an agent-readable reason."""
    if not isinstance(raw, str) or not raw.strip():
        raise ValueError("path required")
    raw = raw.strip()
    if raw.startswith("//"):
        blend_dir = blend_dir or _open_blend_dir(cfg)
        if not blend_dir:
            raise ValueError("'//' needs a saved .blend open in Blender")
        raw = os.path.join(blend_dir, raw[2:])
    if not os.path.isabs(raw):
        raise ValueError(f"path must be absolute or start with // : {raw!r}")
    name = os.path.basename(raw)
    if exts is None:
        # Transfers are byte copies, not file interpreters. Accept ordinary OS
        # filenames (including Unicode and extensionless assets), not device names
        # or Windows alternate data streams.
        if (not name or name in (".", "..") or name.startswith("..")
                or any(ord(c) < 32 or c in '<>:"/\\|?*' for c in name)
                or name.endswith((".", " "))
                or re.fullmatch(r"(?:CON|PRN|AUX|NUL|COM[1-9¹²³]|LPT[1-9¹²³])(?:\..*)?",
                                name, re.IGNORECASE)):
            raise ValueError(f"unsafe file name: {name!r}")
    elif not SAFE_FILE_NAME.match(name) or ".." in name:
        raise ValueError(f"unsafe file name: {name!r}")
    ext = os.path.splitext(name)[1].lower()
    allowed = exts if exts is not None else cfg.get("file_exts")
    if allowed is not None and ext not in allowed:
        raise ValueError(f"file type {ext or '(none)'} not allowed (allowed: {sorted(allowed)})")
    roots = file_roots(cfg, write, blend_dir)
    if not any(_inside(raw, r) for r in roots) and not blend_dir:
        blend_dir = _open_blend_dir(cfg)       # the open .blend's folder is always allowed
        roots = file_roots(cfg, write, blend_dir)
    if not any(_inside(raw, r) for r in roots):
        raise ValueError(f"path outside allowed roots: {raw} (allowed: {roots})")
    check_not_off(cfg, raw)
    if write or exts is None:
        _check_not_protected(cfg, raw)
    return os.path.realpath(raw)


_SEQ_RE = re.compile(r"^(.*?)(\d{2,})(\.[A-Za-z0-9]+)$")
_SEQ_EXTS = {".png", ".jpg", ".jpeg", ".exr", ".tif", ".tiff", ".tga", ".dpx", ".webp", ".bmp", ".vdb"}


def cmd_ls(cfg, payload):
    """List a folder: sub-folders, files, and numbered frames as one sequence."""
    raw = str(payload.get("path") or "@/").strip()
    blend_dir = None
    if raw.startswith("//"):
        blend_dir = _open_blend_dir(cfg)
        if not blend_dir:
            raise ValueError("'//' needs a saved .blend open in Blender; @/ is the project's folder")
        raw = os.path.join(blend_dir, raw[2:])
    if not os.path.isabs(raw):
        raise ValueError(f"path must be absolute or start with @/ or // : {raw!r}")
    path = os.path.realpath(raw)
    roots = file_roots(cfg, False, blend_dir)
    if not any(_inside(path, r) for r in roots):
        blend_dir = _open_blend_dir(cfg)
        if not blend_dir or not _inside(path, blend_dir):
            raise ValueError(f"path outside allowed roots: {path} (allowed: {roots})")
    check_not_off(cfg, path)
    if not os.path.isdir(path):
        raise ValueError(f"not a folder: {path}")
    pattern = payload.get("pattern")
    pattern = re.compile(pattern) if pattern else None
    dirs, files, seqs = [], {}, {}
    with os.scandir(path) as it:
        for e in it:
            if e.is_dir():
                dirs.append(e.name)
            elif not pattern or pattern.search(e.name):
                files[e.name] = e
                m = _SEQ_RE.match(e.name)
                if m and m[3].lower() in _SEQ_EXTS:
                    seqs.setdefault((m[1], m[3], len(m[2])), []).append((int(m[2]), e.name))
    sequences = []
    for (prefix, ext, width), items in sorted(seqs.items()):
        if len(items) < 3:
            continue
        items.sort()
        first, last = items[0][0], items[-1][0]
        sequences.append({"pattern": f"{prefix}{'#' * width}{ext}", "count": len(items), "first": first,
                          "last": last, "missing": last - first + 1 - len(items), "first_file": items[0][1]})
        for _, name in items:
            files.pop(name)
    limit = max(1, min(int(payload.get("limit") or 200), 2000))
    out = []
    for name in sorted(files)[:limit]:
        st = files[name].stat()
        out.append({"name": name, "bytes": st.st_size,
                    "modified": time.strftime("%Y-%m-%d %H:%M", time.localtime(st.st_mtime))})
    return {"path": path, "dirs": sorted(dirs)[:limit], "sequences": sequences, "files": out,
            "files_total": len(files)}


# render --out: a folder plus an optional file-name prefix ("D:\\R\\seq\\sigh_"),
# no extension (Blender adds frame number + extension)
SAFE_PREFIX = re.compile(r"^[A-Za-z0-9 _\-\.\(\)\[\],+&']{0,80}$")


def resolve_output_prefix(cfg, raw, blend_dir=None):
    """Render output 'folder/prefix' -> vetted absolute path inside the write roots."""
    if not isinstance(raw, str) or not raw.strip():
        raise ValueError("output path required (--out FOLDER\\ or FOLDER\\prefix_)")
    raw = raw.strip()
    if raw.startswith("//"):
        blend_dir = blend_dir or _open_blend_dir(cfg)
        if not blend_dir:
            raise ValueError("'//' needs a saved .blend open in Blender")
        raw = os.path.join(blend_dir, raw[2:])
    if not os.path.isabs(raw):
        raise ValueError(f"path must be absolute or start with // : {raw!r}")
    folder, prefix = (raw, "") if raw.endswith(("/", "\\")) else os.path.split(raw)
    if ".." in prefix or not SAFE_PREFIX.match(prefix):
        raise ValueError(f"unsafe output name prefix: {prefix!r}")
    folder = os.path.normpath(folder)      # drops a trailing separator, keeps "D:\\"
    roots = file_roots(cfg, True, blend_dir)
    if not any(_inside(folder, r) for r in roots) and not blend_dir:
        blend_dir = _open_blend_dir(cfg)       # the open .blend's folder is always allowed
        roots = file_roots(cfg, True, blend_dir)
    if not any(_inside(folder, r) for r in roots):
        raise ValueError(f"output folder outside allowed roots: {folder} (allowed: {roots})")
    check_not_off(cfg, folder)
    _check_not_protected(cfg, folder)
    return os.path.join(os.path.realpath(folder), prefix)


def prune_snapshots(cfg, proj):
    """Keep only the newest auto_snapshot_keep safety copies of a project
    (scenes/<p>/_auto/before-*.blend); older ones are deleted."""
    keep = int(cfg.get("auto_snapshot_keep", 8) or 0)
    if keep <= 0:
        return []
    d = Path(cfg["project_root"]) / safe_slug(proj) / "_auto"
    if not d.is_dir():
        return []
    files = sorted((f for f in d.glob("before-*.blend") if f.is_file()),
                   key=lambda f: f.stat().st_mtime, reverse=True)
    gone = []
    for f in files[keep:]:
        try:
            f.unlink()
            gone.append(f.name)
            b1 = f.with_suffix(".blend1")
            if b1.exists():
                b1.unlink()
        except OSError:
            pass
    return gone


def rm_roots(cfg):
    """Where rm may act: the gateway's own folder and the managed folder only."""
    roots = [str(Path(cfg["project_root"]).resolve())]
    if cfg.get("managed_root"):
        roots.append(os.path.realpath(str(Path(cfg["managed_root"]))))
    return roots


def _tree_bytes(path):
    if os.path.isfile(path):
        return os.path.getsize(path)
    total = 0
    for dp, _, fs in os.walk(path):
        for f in fs:
            try:
                total += os.path.getsize(os.path.join(dp, f))
            except OSError:
                pass
    return total


def cmd_rm(cfg, payload, proj):
    """Move files/folders into <root>/_trash/<stamp>/ (recoverable), or with
    purge empty the trash for good. Only inside rm_roots; never a root itself,
    a project folder or its layout folders."""
    roots = rm_roots(cfg)
    if payload.get("purge"):
        freed, emptied = 0, []
        for r in roots:
            t = os.path.join(r, "_trash")
            if os.path.isdir(t):
                freed += _tree_bytes(t)
                if not payload.get("dry_run"):
                    shutil.rmtree(t)
                emptied.append(t)
        return {"purged": emptied, "freed_mb": round(freed / 1e6, 1),
                "dry_run": bool(payload.get("dry_run"))}
    raws = payload.get("paths") or []
    if not raws:
        raise ValueError("rm needs at least one path")
    managed = os.path.realpath(str(Path(cfg["managed_root"]))) if cfg.get("managed_root") else None
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S")
    targets = []
    for raw in raws:
        p = expand_managed(cfg, raw, proj)
        if not isinstance(p, str) or not os.path.isabs(p):
            raise ValueError(f"absolute path or @/ needed: {raw!r}")
        folder, name = os.path.split(p.rstrip("/\\"))
        matches = [os.path.join(folder, n) for n in sorted(os.listdir(folder))
                   if fnmatch.fnmatch(n, name)] if any(c in name for c in "*?[") \
            and os.path.isdir(folder) else [p.rstrip("/\\")]
        if not matches:
            raise ValueError(f"nothing matches {raw!r}")
        targets += matches
    plan = []
    for t in targets:
        real = os.path.realpath(t)
        root = next((r for r in roots if _inside(real, r) and _norm(real) != _norm(r)), None)
        if root is None:
            raise ValueError(f"rm only works inside {roots}: {t}")
        _check_not_protected(cfg, real)
        rel = os.path.relpath(real, root)
        parts = rel.replace("\\", "/").split("/")
        if parts[0] == "_trash":
            raise ValueError(f"already in the trash: {t} (rm --purge empties it)")
        if managed and _norm(root) == _norm(managed) and (
                len(parts) == 1 or (len(parts) == 2 and parts[1] in MANAGED_LAYOUT)):
            raise ValueError(f"won't remove a project folder or its layout folder: {t} "
                             "(remove what's inside instead)")
        if not os.path.exists(real):
            raise ValueError(f"no such file or folder: {t}")
        if os.path.isdir(real) and not payload.get("recursive"):
            raise ValueError(f"{t} is a folder: pass recursive")
        plan.append((real, root, rel))
    moved, total = [], 0
    for real, root, rel in plan:
        size = _tree_bytes(real)
        total += size
        dest = os.path.join(root, "_trash", stamp, rel)
        if not payload.get("dry_run"):
            os.makedirs(os.path.dirname(dest), exist_ok=True)
            shutil.move(real, dest)
        moved.append({"path": real, "to": dest, "mb": round(size / 1e6, 1)})
    return {"moved": moved, "count": len(moved), "total_mb": round(total / 1e6, 1),
            "dry_run": bool(payload.get("dry_run")),
            "note": "recoverable from _trash until `rm --purge`"}


def _sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


UPLOAD_ID = re.compile(r"^[a-f0-9]{8,32}$")


def _max_file_bytes(cfg):
    mb = cfg.get("max_file_mb")
    return None if mb is None else int(mb) * 1024 * 1024


def cmd_put(cfg, payload):
    """Chunked upload. payload: path, data_b64, offset, total, upload (id),
    sha256 (whole file, checked on the last chunk), overwrite."""
    raw = payload.get("path")
    path = resolve_file(cfg, raw, write=True)
    upload = str(payload.get("upload") or "")
    if not UPLOAD_ID.match(upload):
        raise ValueError("upload id required (8-32 hex chars)")
    total = int(payload.get("total", -1))
    offset = int(payload.get("offset", 0))
    limit = _max_file_bytes(cfg)
    if total < 0 or offset < 0:
        raise ValueError("negative file size or offset")
    if limit is not None and total > limit:
        raise ValueError(f"file size {total} over {limit} bytes (max_file_mb)")
    data = base64.b64decode(payload.get("data_b64") or "")
    if len(data) > CHUNK_MAX:
        raise ValueError(f"chunk too large ({len(data)} > {CHUNK_MAX} bytes)")
    if offset + len(data) > total:
        raise ValueError("chunk runs past the declared total size")
    if offset == 0 and os.path.exists(path) and not payload.get("overwrite"):
        raise ValueError(f"{path} exists (pass overwrite to replace it)")
    part = os.path.join(os.path.dirname(path), f".{os.path.basename(path)}.{upload}.part")
    os.makedirs(os.path.dirname(path), exist_ok=True)
    if os.path.islink(part):
        raise ValueError("upload temporary file must not be a symlink")
    _check_not_protected(cfg, part)
    have = os.path.getsize(part) if os.path.exists(part) else 0
    if offset == 0 and have:
        os.remove(part)
        have = 0
    if offset != have:
        raise ValueError(f"out-of-order chunk: offset {offset}, have {have} bytes")
    with open(part, "ab") as f:
        f.write(data)
    done = offset + len(data) >= total
    out = {"path": path, "received": offset + len(data), "total": total, "complete": done}
    if done:
        digest = _sha256(part)
        want = payload.get("sha256")
        if want and want != digest:
            os.remove(part)
            raise ValueError(f"checksum mismatch (got {digest}, expected {want}); upload discarded")
        os.replace(part, path)
        out["sha256"] = digest
    return out


def cmd_get(cfg, payload):
    """Chunked download. payload: path, offset, length. First chunk carries sha256."""
    raw = payload.get("path")
    path = resolve_file(cfg, raw, write=False)
    if not os.path.isfile(path):
        raise ValueError(f"no such file: {path}")
    total = os.path.getsize(path)
    limit = _max_file_bytes(cfg)
    if limit is not None and total > limit:
        raise ValueError(f"file is {total} bytes, over max_file_mb")
    offset = max(0, int(payload.get("offset", 0)))
    length = max(1, min(int(payload.get("length") or 4 * 1024 * 1024), CHUNK_MAX))
    with open(path, "rb") as f:
        f.seek(offset)
        data = f.read(length)
    out = {"path": path, "total": total, "offset": offset, "length": len(data),
           "data_b64": base64.b64encode(data).decode(), "complete": offset + len(data) >= total}
    if offset == 0:
        out["sha256"] = _sha256_cached(path)
    return out


_SHA_CACHE = {}


def _sha256_cached(path):
    st = os.stat(path)
    key = (os.path.realpath(path), st.st_size, st.st_mtime_ns)
    if key not in _SHA_CACHE:
        if len(_SHA_CACHE) > 20000:
            _SHA_CACHE.clear()
        _SHA_CACHE[key] = _sha256(path)
    return _SHA_CACHE[key]


# ---- project memory: PROJECT.md, recorded scripts, session notes ----------

CHANGED = "another agent changed this in the meantime"


def text_digest(text):
    return None if text is None else hashlib.sha256(text.encode("utf-8")).hexdigest()


def cmd_project(cfg, ctype, payload, proj):
    """Text files of a project in the workspace (workspace.py decides which)."""
    ws = cfg.get("_workspace")
    if ws is None:
        raise ValueError("no workspace on this gateway")
    if ctype == "project_list":
        return {"projects": ws.projects()}
    if ctype == "project_write":
        files = payload.get("files")
        if not isinstance(files, dict) or not files:
            raise ValueError("files must be {path: text}")
        for path, digest in (payload.get("expect") or {}).items():     # what the writer read before
            if digest != text_digest(ws.read(proj, path)):
                raise ValueError(f"{CHANGED}: {path}")
        return {"project": proj, "changed": ws.write(proj, files)}
    out = {"project": proj}
    if payload.get("paths"):
        out["files"] = {p: ws.read(proj, p) for p in list(payload["paths"])[:200]}
    if payload.get("folders"):
        out["names"] = {d: ws.names(proj, d) for d in list(payload["folders"])[:8]}
    if payload.get("events"):
        out["events"] = ws.events(proj, min(int(payload["events"]), 200))
    return out


# ------------------------------------------------------------- dispatching

def _comfy():
    """The ComfyUI adapter: part of Studiohand, imported when first needed."""
    if "mod" not in _COMFY:
        here = str(Path(__file__).resolve().parent)
        if here not in sys.path:
            sys.path.insert(0, here)
        import comfy_adapter
        _COMFY["mod"] = comfy_adapter
    return _COMFY["mod"]


_COMFY = {}


# One command at a time touches Blender, files or ComfyUI. Waiting for the person's
# approval happens outside this lock, so the window and status stay responsive.
_RUN_LOCK = threading.RLock()
WORKER_READ = {"worker_list", "worker_history", "worker_status", "worker_result", "worker_tools", "worker_transcript"}
NO_LOCK = {*WORKER_READ, "web_search", "web_fetch", "web_image_search", "web_image", "worker_cancel", "worker_approve", "worker_reject", "job_status", "blenders", "project_read", "project_list"}


def worker_helpers():
    return SimpleNamespace(managed_dir=managed_dir, resolve_file=resolve_file, utcnow=utcnow,
                           _job_write=_job_write, handle=handle, tiers=TIERS, kill_owned_job=_job_kill)


def handle(cfg, cmd, cmd_id, guard=None):
    """Run one command: (response dict, tier). Never raises for command-level errors.
    cfg["_approve"](type, tier, project, payload) -> None to go on, or the reason for no."""
    ctype, payload = cmd.get("type", ""), cmd.get("payload") or {}
    tier = TIERS.get(ctype)

    def no(msg, layer="gateway"):
        return {"failure_layer": layer,"id": cmd_id, "ts": utcnow(), "type": ctype, "tier": tier, "status": "error",
                "pc": cfg.get("gateway_name", "main"), "error": msg}, tier
    if not isinstance(payload, dict):
        return no("payload must be an object")
    if guard and not guard():
        return no("worker cancelled, timed out or paused")
    if tier is not None and tier in cfg["allow_tiers"]:
        if ctype in ("exec", "run_and_verify"):     # don't ask about code that can't run
            reason = check_code(payload.get("code", ""))
            if reason:
                return no(f"code rejected: {reason}")
        ask = cfg.get("_approve")
        if ask:
            try:
                why_not = ask(ctype, tier, safe_slug(cmd.get("project")), payload)
            except ValueError as e:
                why_not = str(e)
            if why_not:
                return no(why_not, "studiohand_approval" if "approval request" in why_not or "person said no" in why_not else "gateway")
    if ctype in NO_LOCK:
        if guard and not guard():
            return no("worker cancelled, timed out or paused")
        return _handle(cfg, cmd, cmd_id)
    with _RUN_LOCK:
        if guard and not guard():
            return no("worker cancelled, timed out or paused")
        return _handle(cfg, cmd, cmd_id)


def _handle(cfg, cmd, cmd_id):
    ctype = cmd.get("type", "")
    payload = cmd.get("payload", {}) or {}
    tier = TIERS.get(ctype)
    started = time.time()
    base = {"id": cmd_id, "ts": utcnow(), "type": ctype, "tier": tier,
            "pc": cfg.get("gateway_name", "main")}
    # which Blender (the user's "main", or a headless worker)
    target = payload.get("_blender") if isinstance(payload, dict) else None
    if target is not None:
        payload = {k: v for k, v in payload.items() if k != "_blender"}
    try:
        blenders = _blenders(cfg)
        bname = str(target or "main").lower()
        if bname not in blenders:
            raise ValueError(f"no Blender {bname!r} on this PC (configured: "
                             f"{', '.join(blenders)}; add workers under \"blenders\" in "
                             "the gateway config)")
    except ValueError as e:
        return {**base, "status": "error", "error": str(e)}, tier
    if bname != "main":
        cfg = {**cfg, "addon_port": blenders[bname]["port"], "_blender": bname,
               "_main_port": blenders["main"]["port"]}
        base["blender"] = bname
    try:
        proj = safe_slug(cmd.get("project"))
    except ValueError as e:
        return {**base, "status": "error", "error": str(e)}, tier

    if tier is None:
        return {**base, "status": "error", "error": f"unknown command type: {ctype!r}"}, None

    if tier not in cfg["allow_tiers"]:
        return {**base, "status": "error",
                "error": f"tier {tier} command not allowed by gateway configuration "
                         f"(allowed: {cfg['allow_tiers']})"}, tier

    # "@/..." = this project's managed folder
    if any(isinstance(payload.get(k), str) and payload[k].strip().startswith("@/")
           for k in PATH_KEYS):
        try:
            payload = dict(payload)
            for k in PATH_KEYS:
                if k in payload:
                    payload[k] = expand_managed(cfg, payload[k], proj)
        except ValueError as e:
            return {**base, "status": "error", "error": str(e)}, tier

    # gateway-local commands (never reach Blender)
    if ctype == "web_image":
        try:
            import worker_image
            res, pixels = worker_image.run({k:v for k,v in payload.items() if k != "why"})
        except (ValueError,OSError,ImportError) as e:
            return {**base,"status":"error","error":str(e)},tier
        return {**base,"status":"ok","result":res,"_screenshot_b64":pixels},tier
    if ctype in ("web_search", "web_fetch", "web_image_search"):
        try:
            import worker_web
            # Worker actions include gateway audit metadata. Preserve it in
            # the receipt/log, but pass only tool arguments to the adapter.
            res = worker_web.run(ctype, {k: v for k, v in payload.items() if k != "why"})
        except (ValueError, OSError) as e:
            return {**base, "status": "error", "error": str(e)}, tier
        return {**base, "status": "ok", "result": res,
                "elapsed_ms": int((time.time() - started) * 1000)}, tier
    if ctype == "folder":
        try:
            d = managed_dir(cfg, proj)
            subs = payload.get("subfolders") or MANAGED_LAYOUT
            made = []
            if payload.get("create", True):
                for sub in [""] + list(subs):
                    if sub and not SAFE_NAME.match(sub):
                        raise ValueError(f"unsafe folder name: {sub!r}")
                    full = os.path.join(d, sub)
                    if not os.path.isdir(full):
                        os.makedirs(full, exist_ok=True)
                        made.append(sub or ".")
            tree = {}
            if os.path.isdir(d):
                for name in sorted(os.listdir(d)):
                    full = os.path.join(d, name)
                    if os.path.isdir(full):
                        tree[name] = len(os.listdir(full))
            return {**base, "status": "ok", "result": {
                "managed_root": str(Path(cfg["managed_root"])), "folder": d,
                "created": made, "subfolders": tree,
                "shorthand": "@/<sub>/<file> in open/save --dest/render --out/put --dest/get/ls"}}, tier
        except (ValueError, OSError) as e:
            return {**base, "status": "error", "error": str(e)}, tier
    if ctype in ("feature", "feature_save"):
        try:
            import features
            res = (features.look if ctype == "feature" else features.save)(cfg, payload)
        except (ValueError, OSError) as e:
            return {**base, "status": "error", "error": str(e)}, tier
        return {**base, "status": "ok", "result": res}, tier
    if ctype == "app":
        try:
            res = cmd_app(cfg, payload, proj)
        except (ValueError, OSError) as e:
            return {**base, "status": "error", "error": str(e)}, tier
        return {**base, "status": "ok", "result": res,
                "elapsed_ms": int((time.time() - started) * 1000)}, tier
    if ctype in ("kicad", "kicad_edit", "kicad_file"):
        try:
            import kicad_adapter
            res = kicad_adapter.run(cfg, SimpleNamespace(**globals()), ctype, payload)
            shot = res.pop("_screenshot_b64", None)
        except (ValueError, OSError, KeyError, TypeError) as e:
            return {**base, "status": "error", "error": str(e)}, tier
        out = {**base, "status": "ok", "result": res,
               "elapsed_ms": int((time.time() - started) * 1000)}
        if shot:
            out["_screenshot_b64"] = shot
        return out, tier
    if ctype in ("freecad", "freecad_edit", "freecad_file"):
        try:
            import freecad_bridge
            res = freecad_bridge.run(cfg, SimpleNamespace(**globals()), ctype, payload)
            shot = res.pop("_screenshot_b64", None)
        except (ValueError, OSError) as e:
            return {**base, "status": "error", "error": str(e)}, tier
        out = {**base, "status": "ok", "result": res,
               "elapsed_ms": int((time.time() - started) * 1000)}
        if shot:
            out["_screenshot_b64"] = shot
        return out, tier
    if ctype in ("omniverse", "omniverse_edit", "omniverse_file"):
        try:
            here = str(Path(__file__).resolve().parent)
            if here not in sys.path:
                sys.path.insert(0, here)
            import omniverse_adapter
            dest = None
            if ctype == "omniverse_file":
                # Existing file/path guard applies before Kit is contacted.
                dest = resolve_file(cfg, payload.get("dest"), write=True, exts={".usda"})
                if os.path.exists(dest):
                    raise ValueError("destination already exists; export a new version")
            res = omniverse_adapter.run(cfg, ctype, payload)
            extra = {}
            if payload.get("action") == "shot":
                b64 = res["image_b64"]
                data = base64.b64decode(b64, validate=True)
                if len(data) > 3_500_000 or not data.startswith(b"\x89PNG\r\n\x1a\n"):
                    raise ValueError("invalid or oversized Omniverse viewport PNG")
                extra["_screenshot_b64"] = b64
                res = {"bytes": len(data)}
            if dest:
                usda = res["usda"]
                if not isinstance(usda, str) or not usda.startswith("#usda") or len(usda) > 2_000_000:
                    raise ValueError("invalid or oversized USD layer")
                # Exclusive create: even a concurrent writer cannot be overwritten.
                os.makedirs(os.path.dirname(dest), exist_ok=True)
                data = usda.encode("utf-8")
                limit = _max_file_bytes(cfg)
                if limit is not None and len(data) > limit:
                    raise ValueError("USD layer exceeds file size limit")
                with open(dest, "xb") as f:
                    f.write(data)
                res = {"path": dest, "bytes": len(data), "sha256": hashlib.sha256(data).hexdigest()}
        except (ValueError, OSError, KeyError, TypeError) as e:
            return {**base, "status": "error", "error": str(e)}, tier
        return {**base, "status": "ok", "result": res, **extra,
                "elapsed_ms": int((time.time() - started) * 1000)}, tier
    if ctype in ("comfy", "comfy_edit", "comfy_run", "comfy_download"):
        try:
            res = _comfy().run(cfg, SimpleNamespace(**globals()), ctype, payload, proj)
        except (ValueError, OSError) as e:
            return {**base, "status": "error", "error": str(e)}, tier
        return {**base, "status": "ok", "result": res,
                "elapsed_ms": int((time.time() - started) * 1000)}, tier
    if ctype.startswith("worker_"):
        here = str(Path(__file__).resolve().parent)
        if here not in sys.path:
            sys.path.insert(0, here)
        import llm_worker
        helpers = worker_helpers()
        try:
            res = llm_worker.dispatch(helpers, cfg, ctype, proj, payload, request_id=cmd_id)
        except (OSError, ValueError, RuntimeError) as e:
            return {**base, "status": "error", "error": str(e)}, tier
        return {**base, "status": "ok", "result": res,
                "elapsed_ms": int((time.time() - started) * 1000)}, tier
    if ctype in ("job", "job_status"):
        try:
            res = (cmd_job if ctype == "job" else cmd_job_status)(cfg, payload, proj)
        except (ValueError, OSError) as e:
            return {**base, "status": "error", "error": str(e)}, tier
        return {**base, "status": "ok", "result": res,
                "elapsed_ms": int((time.time() - started) * 1000)}, tier
    if ctype == "blenders":
        return {**base, "status": "ok", "result": cmd_blenders(cfg)}, tier
    if ctype in ("project_read", "project_write", "project_list"):
        try:
            return {**base, "status": "ok", "result": cmd_project(cfg, ctype, payload, proj)}, tier
        except (ValueError, OSError) as e:
            return {**base, "status": "error", "error": str(e)}, tier
    if ctype == "restart_blender":
        try:
            payload = dict(payload)
            if payload.get("path"):
                payload["path"] = resolve_file(cfg, payload["path"], write=False,
                                               exts={".blend"})
            if bname != "main":
                res = cmd_worker(cfg, bname, payload)
            else:
                _check_file_free(cfg, payload.get("path") or cfg.get("blender_file"), "main")
                res = cmd_restart_blender(cfg, payload)
        except (ValueError, OSError) as e:
            return {**base, "status": "error", "error": str(e)}, tier
        return {**base, "status": "ok", "result": res,
                "elapsed_ms": int((time.time() - started) * 1000)}, tier
    if ctype == "rm":
        try:
            res = cmd_rm(cfg, payload, proj)
        except (ValueError, OSError) as e:
            return {**base, "status": "error", "error": str(e)}, tier
        return {**base, "status": "ok", "result": res}, tier
    if ctype in ("put", "get"):
        try:
            res = cmd_put(cfg, payload) if ctype == "put" else cmd_get(cfg, payload)
        except (ValueError, OSError) as e:
            return {**base, "status": "error", "error": str(e)}, tier
        return {**base, "status": "ok", "result": res,
                "elapsed_ms": int((time.time() - started) * 1000)}, tier

    # code safety gate for exec and run_and_verify (both execute python)
    if ctype in ("exec", "run_and_verify"):
        code = payload.get("code", "")
        reason = check_code(code)
        if reason:
            return {**base, "status": "error", "error": f"code rejected: {reason}"}, tier

    # filesystem commands: path chosen HERE, scoped to project_root
    if ctype == "save":
        try:
            payload = dict(payload)
            payload["project"] = proj
            if payload.get("dest"):
                # anywhere in the write roots, e.g. @/blend/edit_v16.blend (managed folder)
                target = resolve_file(cfg, payload["dest"], write=True, exts={".blend"})
                if os.path.exists(target) and not payload.get("overwrite"):
                    raise ValueError(f"{target} exists (pass overwrite to replace it)")
                payload["path"] = target
                payload["copy"] = bool(payload.get("copy", False))
            elif payload.get("beside"):
                # next to the open .blend, e.g. D:\\Proj\\Edit_v7.blend; by default
                # Blender switches to the new file (copy=False), like File > Save As
                bdir = _open_blend_dir(cfg)
                if not bdir:
                    raise ValueError("save --beside needs a saved .blend open in Blender")
                name = payload.get("name", "")
                if not SAFE_NAME.match(name or ""):
                    raise ValueError(f"unsafe name: {name!r}")
                target = resolve_file(cfg, os.path.join(bdir, name + ".blend"), write=True,
                                      exts={".blend"}, blend_dir=bdir)
                if os.path.exists(target) and not payload.get("overwrite"):
                    raise ValueError(f"{target} exists (pass overwrite to replace it)")
                payload["path"] = target
                payload["copy"] = bool(payload.get("copy", False))
            else:
                payload["path"] = str(safe_relpath(
                    cfg["project_root"], f"{proj}/blend", payload.get("name", "untitled"), ".blend"))
                payload["copy"] = True
        except ValueError as e:
            return {**base, "status": "error", "error": str(e)}, tier
    if ctype == "open":
        try:
            payload = dict(payload)
            raw = payload.get("path") or ""
            if raw and not raw.startswith("//") and not os.path.isabs(raw) \
                    and "/" not in raw and "\\" not in raw:
                raw = "//" + raw            # a bare name: next to the open .blend
            target = resolve_file(cfg, raw, write=False, exts={".blend"})
            if not os.path.isfile(target):
                raise ValueError(f"no such .blend: {target}")
            payload["path"] = target
            if payload.get("unsaved") == "discard":
                stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S")
                prune_snapshots(cfg, proj)
                payload["snapshot_path"] = str(safe_relpath(
                    cfg["project_root"], f"{proj}/_auto", f"before-open-{stamp}", ".blend"))
        except ValueError as e:
            return {**base, "status": "error", "error": str(e)}, tier
    if ctype == "render_cancel" and payload.get("reload"):
        # the reload fallback keeps unsaved changes in a copy first
        try:
            payload = dict(payload)
            stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S")
            prune_snapshots(cfg, proj)
            payload["snapshot_path"] = str(safe_relpath(
                cfg["project_root"], f"{proj}/_auto", f"before-cancel-{stamp}", ".blend"))
        except ValueError as e:
            return {**base, "status": "error", "error": str(e)}, tier
    if ctype == "render":
        try:
            payload = dict(payload)
            payload["output"] = resolve_output_prefix(cfg, payload.get("output"))
        except ValueError as e:
            return {**base, "status": "error", "error": str(e)}, tier
    if ctype == "mixdown":
        try:
            payload = dict(payload)
            if payload.get("dest"):
                target = resolve_file(cfg, payload["dest"], write=True, exts={".wav", ".flac"})
            else:
                target = str(safe_relpath(cfg["project_root"], f"{proj}/audio",
                                          payload.get("name", "mixdown"), ".wav"))
            if os.path.exists(target) and not payload.get("overwrite"):
                raise ValueError(f"{target} exists (pass overwrite to replace it)")
            payload["path"] = target
        except ValueError as e:
            return {**base, "status": "error", "error": str(e)}, tier
    if ctype == "audio":
        try:
            payload = dict(payload)
            if payload.get("path"):
                payload["path"] = resolve_file(cfg, payload["path"], write=False, exts=AUDIO_EXTS)
            if payload.get("against"):
                payload["against"] = resolve_file(cfg, payload["against"], write=False,
                                                  exts=AUDIO_EXTS)
            if payload.get("mix"):     # analyse a mixdown of the edit: temp file here
                stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S")
                payload["tmp_path"] = str(safe_relpath(
                    cfg["project_root"], f"{proj}/audio/_tmp", f"mix-{stamp}", ".wav"))
        except ValueError as e:
            return {**base, "status": "error", "error": str(e)}, tier
    if ctype == "export":
        try:
            fmt = (payload.get("format", "glb") or "glb").lower()
            suffix = {"glb": ".glb", "gltf": ".gltf", "fbx": ".fbx", "obj": ".obj"}.get(fmt)
            if suffix is None:
                return {**base, "status": "error", "error": f"unsupported format: {fmt}"}, tier
            payload = dict(payload)
            payload["path"] = str(safe_relpath(
                cfg["project_root"], f"{proj}/exports", payload.get("name", "untitled"), suffix))
        except ValueError as e:
            return {**base, "status": "error", "error": str(e)}, tier

    # v8: exec/verify get a gateway-chosen snapshot path (used only when the
    # open .blend has unsaved changes, once per file); ls gets its allowed roots
    if ctype in ("exec", "run_and_verify") and cfg.get("auto_snapshot", True):
        try:
            payload = dict(payload)
            stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S")
            prune_snapshots(cfg, proj)
            payload["snapshot_path"] = str(safe_relpath(
                cfg["project_root"], f"{proj}/_auto", f"before-agent-{stamp}", ".blend"))
        except ValueError:
            pass
    if ctype == "ls":
        try:
            return {**base, "status": "ok", "result": cmd_ls(cfg, payload)}, tier
        except (ValueError, OSError) as e:
            return {**base, "status": "error", "error": str(e)}, tier

    if ctype in ("open", "save") and payload.get("path"):
        try:                            # one .blend in one Blender at a time
            _check_file_free(cfg, payload["path"], bname)
        except ValueError as e:
            return {**base, "status": "error", "error": str(e)}, tier

    # send to the add-on (run_and_verify may walk many frames: allow more time)
    timeout = cfg["verify_timeout"] if ctype == "run_and_verify" else cfg["command_timeout"]
    try:
        resp = call_addon(cfg["addon_host"], cfg["addon_port"],
                          {"id": cmd_id, "cmd": ctype, "args": payload},
                          timeout)
        if not isinstance(resp, dict):
            raise ValueError(f"answer is not a JSON object: {str(resp)[:80]!r}")
    except (ConnectionRefusedError, socket.timeout, OSError) as e:
        err = "Blender offline (add-on not reachable on %s:%s)" % (cfg["addon_host"], cfg["addon_port"]) \
            if isinstance(e, ConnectionRefusedError) else f"add-on communication error: {e}"
        return {**base, "status": "error", "error": err}, tier
    except ValueError as e:
        # something answered on the port, but not the Studiohand add-on
        return {**base, "status": "error", "error":
                f"the program on {cfg['addon_host']}:{cfg['addon_port']} is not the "
                f"Studiohand add-on (its answer isn't ours: {e}). Another add-on on the same "
                "port ? Disable it or change its port, and enable "
                "Studiohand"}, tier

    out = {**base, "status": resp.get("status", "ok"),
           "result": resp.get("data", {}),
           "elapsed_ms": int((time.time() - started) * 1000)}
    f = ((resp.get("data") or {}).get("_session") or {}).get("file") \
        if isinstance(resp.get("data"), dict) else None
    if f:
        _LAST_FILE[bname] = f
    if ctype == "ping" and isinstance(out["result"], dict):
        out["result"]["gateway_version"] = GATEWAY_VERSION
        out["result"]["managed_root"] = cfg.get("managed_root")
    if resp.get("status") == "error":
        out["error"] = resp.get("error", "unknown add-on error")
    if resp.get("screenshot_b64"):
        out["screenshot"] = f"projects/{proj}/screenshots/{cmd_id}.png"
        out["_screenshot_b64"] = resp["screenshot_b64"]
    # v5: run_and_verify / batch can return several labelled screenshots
    if resp.get("screenshots_b64"):
        out["screenshots"] = []
        for item in resp["screenshots_b64"]:
            out["screenshots"].append(f"projects/{proj}/screenshots/{cmd_id}_{item.get('label', '?')}.png")
        out["_screenshots_b64"] = resp["screenshots_b64"]
    return out, tier


GATEWAY_VERSION = "0.8.0"

