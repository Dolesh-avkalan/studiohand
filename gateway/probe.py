# SPDX-License-Identifier: GPL-3.0-or-later
"""Discovery helpers: Blender installs, add-on folders, ComfyUI state.

Nothing here imports other gateway modules; every function is safe to call on a
machine that has none of these programs installed.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import tempfile
import urllib.request
from pathlib import Path

ADDON_NAME = "studiohand_addon.py"
COMFY_ADDON_NAME = "studiohand_bridge"
MIN_BLENDER = (4, 2)

_VERSION_RE = re.compile(r"^(?:blender[ -]?)?((\d+)\.(\d+))(?:\.(\d+))?$", re.I)

def _version_tuple(name):
    """'Blender 4.2' or '4.2' -> (4, 2, 0); anything that is not a version -> None."""
    match = _VERSION_RE.match(str(name).strip())
    if not match:
        return None
    return (int(match.group(2)), int(match.group(3)), int(match.group(4) or 0))

def _exe_in(folder):
    """The Blender executable inside a version folder, or None."""
    for name in ("blender.exe", "blender"):
        candidate = Path(folder) / name
        try:
            if candidate.is_file():
                return candidate
        except OSError:
            continue
    return None

def _blender_bases():
    bases = []
    if os.name == "nt":
        for env in ("PROGRAMFILES", "PROGRAMFILES(X86)", "PROGRAMW6432"):
            root = os.environ.get(env)
            if root:
                bases.append(Path(root) / "Blender Foundation")
    else:
        # Tests and unusual setups can point us at a fake Program Files tree.
        root = os.environ.get("PROGRAMFILES")
        if root:
            bases.append(Path(root) / "Blender Foundation")
    extra = os.environ.get("STUDIOHAND_BLENDER_DIRS", "")
    for part in extra.split(os.pathsep):
        part = part.strip()
        if part:
            bases.append(Path(part))
    return bases

def _addon_installed(version):
    try:
        return (addon_dir(version) / ADDON_NAME).is_file()
    except OSError:
        return False

def find_blenders():
    """Newest first: [{'version', 'exe', 'addon'}] for Blender 4.2 and newer."""
    found = {}
    for base in _blender_bases():
        try:
            if not base.is_dir():
                continue
        except OSError:
            continue

        candidates = []
        if _exe_in(base) is not None:
            # The environment variable may point straight at a version folder.
            candidates.append(base)
        else:
            try:
                candidates = [p for p in base.iterdir() if p.is_dir()]
            except OSError:
                continue

        for folder in candidates:
            version = _version_tuple(folder.name)
            if version is None or version[:2] < MIN_BLENDER:
                continue
            exe = _exe_in(folder)
            if exe is None:
                continue
            key = str(exe)
            if os.name == "nt":
                key = key.lower()
            if key in found:
                continue
            name = _VERSION_RE.match(folder.name.strip()).group(1)     # "5.2": also its settings folder
            found[key] = {
                "version": name,
                "exe": str(exe),
                "addon": _addon_installed(name),
            }

    return sorted(
        found.values(),
        key=lambda item: _version_tuple(item["version"]) or (0, 0, 0),
        reverse=True,
    )

def addon_dir(version):
    """Where Blender looks for user add-ons of this version."""
    scripts = os.environ.get("BLENDER_USER_SCRIPTS")
    if scripts:
        return Path(scripts) / "addons"
    if os.environ.get("BLENDER_USER_RESOURCES"):
        return Path(os.environ["BLENDER_USER_RESOURCES"]) / "scripts" / "addons"

    appdata = os.environ.get("APPDATA")
    if appdata:
        base = Path(appdata)
    elif os.name == "nt":
        base = Path.home() / "AppData" / "Roaming"
    else:
        base = Path.home() / ".config"

    return base / "Blender Foundation" / "Blender" / str(version) / "scripts" / "addons"

def _atomic_copy(source, target):
    """Copy a file so readers see either the old or the new version."""
    target = Path(target)
    target.parent.mkdir(parents=True, exist_ok=True)
    handle, temp_name = tempfile.mkstemp(prefix=".studiohand-", dir=str(target.parent))
    os.close(handle)
    try:
        shutil.copyfile(source, temp_name)
        os.replace(temp_name, target)
    except BaseException:
        try:
            os.unlink(temp_name)
        except OSError:
            pass
        raise

def install_blender_addon(version, source):
    """Copy `source` into this Blender version's add-on folder; return the path."""
    source = Path(source)
    if not source.is_file():
        raise ValueError(f"add-on file not found: {source}")

    target = addon_dir(version) / source.name
    _atomic_copy(source, target)
    start = source.with_name("studiohand_start.py")         # switches the add-on on when Blender starts
    _atomic_copy(start, target.parent.parent / "startup" / start.name)
    return target

def install_comfy_addon(custom_nodes, source_dir):
    """Copy `source_dir` to <custom_nodes>/studiohand_bridge; return the path."""
    nodes = Path(custom_nodes)
    if not nodes.is_dir() or nodes.name.lower() != "custom_nodes":
        raise ValueError("custom_nodes must be an existing folder named custom_nodes")

    source = Path(source_dir)
    if not source.is_dir():
        raise ValueError(f"bridge folder not found: {source}")

    target = nodes / COMFY_ADDON_NAME
    if target.exists() or target.is_symlink():
        if not (target.is_dir() and (target / "__init__.py").is_file()):
            raise ValueError(
                f"{target} already exists and is not the Studiohand bridge"
            )

    staging = Path(tempfile.mkdtemp(prefix=".studiohand-", dir=str(nodes)))
    try:
        build = staging / COMFY_ADDON_NAME
        shutil.copytree(source, build)
        if target.is_symlink() or target.is_file():
            target.unlink()
        elif target.is_dir():
            shutil.rmtree(target)
        os.replace(build, target)
    finally:
        shutil.rmtree(staging, ignore_errors=True)

    return target

# Production programs to look for: name -> places under Program Files (newest version wins).
# The ones marked * work from the command line and give their output back (`app run`).
PROGRAMS = {
    "ffmpeg": ["ffmpeg*/bin/ffmpeg.exe"],                                                   # *
    "aftereffects": ["Adobe/Adobe After Effects */Support Files/AfterFX.exe"],
    "aerender": ["Adobe/Adobe After Effects */Support Files/aerender.exe"],                 # *
    "premiere": ["Adobe/Adobe Premiere Pro */Adobe Premiere Pro.exe"],
    "photoshop": ["Adobe/Adobe Photoshop */Photoshop.exe"],
    "illustrator": ["Adobe/Adobe Illustrator */Support Files/Contents/Windows/Illustrator.exe"],
    "audition": ["Adobe/Adobe Audition */Adobe Audition.exe"],
    "resolve": ["Blackmagic Design/DaVinci Resolve/Resolve.exe"],
    "fusion": ["Blackmagic Design/Fusion */Fusion.exe"],
    "painter": ["Adobe/Adobe Substance 3D Painter*/Adobe Substance 3D Painter.exe",
                "Allegorithmic/*Painter*/*Painter.exe"],
    "designer": ["Adobe/Adobe Substance 3D Designer*/Adobe Substance 3D Designer.exe",
                 "Allegorithmic/*Designer*/*Designer.exe"],
    "cinema4d": ["Maxon*/Cinema 4D */Cinema 4D.exe", "Maxon Cinema 4D */Cinema 4D.exe"],
    "c4d-render": ["Maxon*/Cinema 4D */Commandline.exe", "Maxon Cinema 4D */Commandline.exe"],  # *
    "zbrush": ["Maxon ZBrush */ZBrush.exe", "Maxon/ZBrush */ZBrush.exe"],
    "maya": ["Autodesk/Maya*/bin/maya.exe"],
    "maya-render": ["Autodesk/Maya*/bin/Render.exe"],                                       # *
    "3dsmax": ["Autodesk/3ds Max */3dsmax.exe"],
    "houdini": ["Side Effects Software/Houdini */bin/houdini.exe"],
    "hython": ["Side Effects Software/Houdini */bin/hython.exe"],                           # *
    "nuke": ["Nuke*/Nuke*.exe"],                                                            # *
    "unreal": ["Epic Games/UE_*/Engine/Binaries/Win64/UnrealEditor.exe"],
    "unreal-cmd": ["Epic Games/UE_*/Engine/Binaries/Win64/UnrealEditor-Cmd.exe"],           # *
    "freecad": ["FreeCAD*/bin/FreeCAD.exe", "FreeCAD*/bin/freecad.exe"],
    "plasticity": ["Plasticity/Plasticity.exe"],
    "reaper": ["REAPER*/reaper.exe"],                                                       # *
    "krita": ["Krita*/bin/krita.exe"],                                                      # *
    "gimp": ["GIMP*/bin/gimp-?.*.exe"],
    "inkscape": ["Inkscape/bin/inkscape.exe"],                                              # *
    "touchdesigner": ["Derivative/TouchDesigner*/bin/TouchDesigner.exe"],
}
LABELS = {"freecad": "FreeCAD", "aftereffects": "After Effects", "aerender": "After Effects (render)", "premiere": "Premiere Pro",
          "resolve": "DaVinci Resolve", "painter": "Substance Painter", "designer": "Substance Designer",
          "cinema4d": "Cinema 4D", "c4d-render": "Cinema 4D (render)", "zbrush": "ZBrush",
          "maya-render": "Maya (render)", "3dsmax": "3ds Max", "hython": "Houdini (scripts)", "ffmpeg": "FFmpeg",
          "unreal": "Unreal Editor", "unreal-cmd": "Unreal (command line)", "gimp": "GIMP",
          "touchdesigner": "TouchDesigner"}


# These have no window: the agent runs them, the person doesn't open them
NO_WINDOW = {"ffmpeg", "aerender", "c4d-render", "maya-render", "hython", "unreal-cmd"}


def drives():
    """[(root, name, free bytes)] of the disks in this PC."""
    if os.name != "nt":
        return []
    import ctypes
    k, out = ctypes.windll.kernel32, []
    for i in range(26):
        root = f"{chr(65 + i)}:\\"
        if k.GetLogicalDrives() >> i & 1 and k.GetDriveTypeW(root) in (2, 3, 4):     # USB, disk, network
            try:
                free = shutil.disk_usage(root).free
            except OSError:
                continue
            name = ctypes.create_unicode_buffer(261)
            k.GetVolumeInformationW(root, name, 261, None, None, None, None, 0)
            out.append((root, name.value, free))
    return out


_ANYTHING = re.compile(r"(cmd|command|powershell.*|pwsh.*|wscript|cscript|mshta|rundll32|regsvr32|reg|msbuild|bash|git-bash"
                       r"|git-cmd|sh|zsh|wsl|ssh|pythonw?[\d.]*|pyw?|node|deno|bun|perl|ruby|php|lua|javaw?|uvx?|npx)", re.I)


def runs_anything(exe):
    """A shell, an interpreter or a batch file: whoever may run it can do whatever the person can."""
    p = Path(exe)
    return p.suffix.lower() in (".bat", ".cmd") or bool(_ANYTHING.fullmatch(p.stem))


def label(name):
    return LABELS.get(name) or name.replace("-", " ").replace("_", " ").capitalize()


def _natural(path):
    return [int(x) if x.isdigit() else x.lower() for x in re.split(r"(\d+)", str(path))]


def find_programs():
    """{name: exe} of the production programs installed on this PC."""
    bases = [Path(os.environ[e]) for e in ("PROGRAMFILES", "PROGRAMFILES(X86)") if os.environ.get(e)]
    found = {}
    for name, patterns in PROGRAMS.items():
        hits = []
        for base in bases:
            for pattern in patterns:
                try:
                    hits += [p for p in base.glob(pattern) if p.is_file()]
                except OSError:
                    continue
        if hits:
            found[name] = str(max(hits, key=_natural))
    if "ffmpeg" not in found:
        exe = shutil.which("ffmpeg")
        if exe:
            found["ffmpeg"] = os.path.realpath(exe)
    return found


def _get_json(url, timeout):
    request = urllib.request.Request(url, method="GET")
    with urllib.request.urlopen(request, timeout=timeout) as response:
        if getattr(response, "status", 200) != 200:
            return None
        payload = response.read(8 * 1024 * 1024)
    return json.loads(payload.decode("utf-8"))

def comfy_state(url, timeout=1.5):
    """Best-effort snapshot of a ComfyUI instance; never raises."""
    state = {
        "online": False,
        "version": None,
        "vram_free_gb": None,
        "vram_total_gb": None,
        "running": 0,
        "pending": 0,
    }
    try:
        base = str(url).rstrip("/")
        stats = _get_json(base + "/system_stats", timeout)
        if not isinstance(stats, dict):
            return state

        state["online"] = True
        system = stats.get("system")
        if isinstance(system, dict):
            version = system.get("comfyui_version")
        else:
            version = stats.get("comfyui_version")
        if isinstance(version, str) and version:
            state["version"] = version

        devices = stats.get("devices")
        if isinstance(devices, list) and devices and isinstance(devices[0], dict):
            device = devices[0]
            free = device.get("vram_free")
            total = device.get("vram_total")
            if isinstance(free, (int, float)) and not isinstance(free, bool):
                state["vram_free_gb"] = round(free / (1024 ** 3), 2)
            if isinstance(total, (int, float)) and not isinstance(total, bool):
                state["vram_total_gb"] = round(total / (1024 ** 3), 2)

        try:
            queue = _get_json(base + "/queue", timeout)
        except Exception:
            queue = None
        if isinstance(queue, dict):
            running = queue.get("queue_running")
            pending = queue.get("queue_pending")
            if isinstance(running, list):
                state["running"] = len(running)
            if isinstance(pending, list):
                state["pending"] = len(pending)
    except Exception:
        return state

    return state
