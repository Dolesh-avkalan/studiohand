# SPDX-License-Identifier: GPL-3.0-or-later
"""Install and talk to the FreeCAD GUI bridge from Studiohand's gateway."""
import http.client
import json
import os
import shutil
import time
from pathlib import Path

VERSION = 2
PORT = 9893
MAX_REPLY = 12 * 1024 * 1024
READ = {"status", "inspect", "shot", "formats", "validate"}
EDIT = {"exec", "view", "undo", "redo", "new", "activate", "select", "recompute"}
FILES = {"open", "save", "import", "export"}
CORE_FORMATS = {".step": "Import", ".stp": "Import", ".iges": "Part", ".igs": "Part",
                ".brep": "Part", ".brp": "Part", ".stl": "Mesh", ".obj": "Mesh",
                ".ply": "Mesh", ".off": "Mesh"}
SCRIPT_EXTS = {".py", ".pyw", ".pyc", ".pyo", ".fcmacro", ".fcscript", ".meshpy"}
VIEWS = {"iso", "front", "rear", "top", "bottom", "left", "right"}


def program(apps):
    """The configured GUI executable, not FreeCADCmd."""
    return next((name for name, path in apps.items()
                 if Path(str(path).replace("\\", "/")).stem.lower() == "freecad"), None)


def folder(home):
    return Path(home).resolve() / "freecad-bridge"


def prepare(home, root):
    """Write a local installer. FreeCAD itself chooses its actual user module path."""
    target = folder(home)
    target.mkdir(parents=True, exist_ok=True)
    source = Path(root) / "freecad_addon" / "studiohand_freecad.py"
    temp = target / "bridge.new"
    shutil.copyfile(source, temp)
    os.replace(temp, target / "bridge.py")
    bridge = str(target / "bridge.py")
    loader = f"import runpy\nrunpy.run_path({bridge!r}, run_name='__main__')\n"
    installer = ("from pathlib import Path\nimport FreeCAD as App\nimport runpy\n"
                 "p = Path(App.getUserAppDataDir()) / 'Mod' / 'StudiohandBridge'\n"
                 "p.mkdir(parents=True, exist_ok=True)\n"
                 f"loader = {loader!r}\n"
                 "entry = p / 'InitGui.py'\n"
                 "if entry.exists() and entry.read_text(encoding='utf-8') != loader:\n"
                 "    raise RuntimeError('Existing StudiohandBridge module differs; review it before replacing')\n"
                 "entry.write_text(loader, encoding='utf-8')\n"
                 f"runpy.run_path({bridge!r}, run_name='__main__')\n")
    path = target / "install.py"
    path.write_text(installer, encoding="utf-8")
    return {"command": f"import runpy; runpy.run_path({str(path)!r}, run_name='__main__')"}


def refresh(home, root):
    if (folder(home) / "install.py").is_file():
        prepare(home, root)


def call(home, payload, timeout=110):
    try:
        data = json.loads((folder(home) / "endpoint.json").read_text(encoding="utf-8"))
        if data.get("version") != VERSION or data.get("port") != PORT or not isinstance(data.get("token"), str):
            raise ValueError("FreeCAD bridge version mismatch; reinstall and restart FreeCAD")
    except FileNotFoundError:
        raise ValueError("FreeCAD bridge is not connected. Use Install bridge in Studiohand, then run the copied command in FreeCAD's Python console.") from None
    # A 409 guarantees the command was NOT queued. Only retry that response;
    # never retry an ambiguous timeout or a failed operation.
    attempts = 3 if timeout > 2 else 1
    for attempt in range(attempts):
        conn = http.client.HTTPConnection("127.0.0.1", PORT, timeout=timeout)
        try:
            conn.request("POST", "/command", body=json.dumps(payload).encode("utf-8"),
                         headers={"Content-Type": "application/json", "X-Studiohand-Token": data["token"]})
            reply = conn.getresponse()
            raw = reply.read(MAX_REPLY + 1)
            if len(raw) > MAX_REPLY:
                raise ValueError("FreeCAD reply too large")
            response = json.loads(raw)
            if reply.status == 409 and attempt + 1 < attempts:
                time.sleep(0.15 * (attempt + 1))
                continue
            if response.get("status") != "ok":
                raise ValueError(response.get("error") or "FreeCAD command failed")
            return response["result"]
        except TimeoutError as exc:
            raise ValueError("FreeCAD is busy or timed out. A started action may still finish; inspect before retrying.") from exc
        except (OSError, http.client.HTTPException) as exc:
            raise ValueError("FreeCAD bridge did not respond. Check the live window; a started action may still finish.") from exc
        finally:
            conn.close()


def state(home):
    if not (folder(home) / "endpoint.json").is_file():
        return "offline", {}
    try:
        result = call(home, {"action": "status"}, timeout=0.8)
        return "listening", result
    except ValueError as exc:
        if "busy" in str(exc).lower():
            return "busy", {}
        return "offline", {}


def run(cfg, gw, ctype, payload):
    actions = {"freecad": READ, "freecad_edit": EDIT, "freecad_file": FILES}
    action = payload.get("action")
    if action not in actions.get(ctype, set()):
        raise ValueError("FreeCAD action is not allowed at this command's tier")
    access = cfg["_freecad_access"]() if cfg.get("_freecad_access") else cfg
    name = program(access.get("apps") or {})
    if not name:
        raise ValueError("Add FreeCAD.exe to Studiohand's Programs first")
    home = cfg.get("_config_dir")
    if not home:
        raise ValueError("FreeCAD bridge needs the Studiohand app running")
    if cfg.get("_paused") and cfg["_paused"]():
        raise ValueError("Agents are paused")
    out = {"action": action}
    if payload.get("document") and action not in ("status", "formats", "new", "open", "activate"):
        if not isinstance(payload["document"], str) or len(payload["document"]) > 200:
            raise ValueError("Invalid document name")
        out["document"] = payload["document"]
    if action == "exec":
        if name not in (access.get("app_scripts") or []):
            raise ValueError("FreeCAD scripts are disabled. The owner can enable Allow scripts for FreeCAD in Studiohand.")
        code = payload.get("code")
        if not isinstance(code, str) or not code.strip() or len(code.encode("utf-8")) > 250_000:
            raise ValueError("FreeCAD exec needs a nonempty script (max 250 KB)")
        try:
            compile(code, "<FreeCAD code>", "exec")
        except SyntaxError as exc:
            raise ValueError(f"FreeCAD script syntax error: {exc}") from exc
        out.update(code=code, why=str(payload.get("why") or "")[:120])
    if action in ("new", "activate"):
        label = payload.get("name") or ("Studiohand" if action == "new" else "")
        if not isinstance(label, str) or not label.strip() or len(label) > 100:
            raise ValueError("Document name must be 1–100 characters")
        out["name"] = label
    if action == "select":
        names = payload.get("objects")
        if not isinstance(names, list) or len(names) > 500 or not all(isinstance(n, str) and 0 < len(n) <= 200 for n in names):
            raise ValueError("objects must be a list of internal FreeCAD object names")
        out["objects"] = list(dict.fromkeys(names))
    if action in EDIT | FILES:
        out["why"] = str(payload.get("why") or "")[:120]
    if action == "inspect" and payload.get("object"):
        out["object"] = str(payload["object"])[:200]
    if action == "view":
        view = payload.get("view")
        if view not in VIEWS | {None}:
            raise ValueError("Invalid FreeCAD view")
        out.update(view=view, fit=bool(payload.get("fit")))
    if action in FILES:
        status = call(home, {"action": "status"})
        doc = status.get("document") or {}
        if action != "open" and not doc:
            raise ValueError("No FreeCAD document open")
        if doc:
            if out.get("document") and out["document"] != doc["name"]:
                raise ValueError("The active FreeCAD document changed; inspect it first")
            if action != "open":
                out["document"] = doc["name"]
        raw = payload.get("path")
        if not isinstance(raw, str) or not raw.strip():
            raise ValueError("An explicit destination or document path is required")
        current = doc.get("file")
        if raw.startswith("//") and not current:
            raise ValueError("'//' needs a saved FreeCAD document; use @/ instead")
        # Reuse Studiohand's owner-controlled path checks, but never probe Blender.
        base = os.path.dirname(current) if current else cfg["project_root"]
        ext = Path(raw).suffix.lower()
        reading = action in ("open", "import")
        if action in ("open", "save"):
            exts = {".fcstd"}
        else:
            if not ext or ext in SCRIPT_EXTS or (action == "export" and ext == ".fcstd"):
                raise ValueError("Unsupported geometry format; run freecad formats (use save for FCStd)")
            # Core formats use known native APIs. Other file handlers are
            # discovered from FreeCAD itself and require the owner's script opt-in.
            handler = payload.get("handler")
            if handler is not None and (not isinstance(handler, str) or not handler or len(handler) > 200):
                raise ValueError("Invalid format handler")
            core = CORE_FORMATS.get(ext) or ("native merge" if action == "import" and ext == ".fcstd" else None)
            if not core or (handler and handler != core):
                if name not in (access.get("app_scripts") or []):
                    raise ValueError("Optional FreeCAD format handlers require the owner's Allow scripts permission")
                table = call(home, {"action": "formats"}).get(action, {})
                actual_ext = next((e for e in sorted(table, key=len, reverse=True)
                                   if Path(raw).name.lower().endswith(e)), None)
                if not actual_ext or not table[actual_ext]:
                    raise ValueError("Unsupported FreeCAD format; run freecad formats")
                choices = table[actual_ext]
                if handler and handler not in choices:
                    raise ValueError("Handler is not registered for this extension; run freecad formats")
                handler = handler or choices[0]
            out["handler"] = handler or core
            exts = {ext}
        path = gw.resolve_file(cfg, raw, write=not reading, exts=exts, blend_dir=base)
        gw._check_not_protected(cfg, path)
        if reading and not os.path.isfile(path):
            raise ValueError("FreeCAD input file not found")
        if not reading:
            if os.path.exists(path) and payload.get("overwrite") is not True:
                raise ValueError("File exists; use --overwrite to replace it")
            if action == "export":
                names = payload.get("objects") or []
                if not isinstance(names, list) or len(names) > 500 or not all(isinstance(n, str) and 0 < len(n) <= 200 for n in names):
                    raise ValueError("objects must be a list of internal FreeCAD object names")
                use_all = payload.get("all") is True
                if names and use_all:
                    raise ValueError("Choose --objects or --all, not both")
                out.update(objects=list(dict.fromkeys(names)), all=use_all)
        out.update(path=path, overwrite=payload.get("overwrite") is True)
    if cfg.get("_paused") and cfg["_paused"]():
        raise ValueError("Agents are paused")
    if action in ("save", "export"):
        Path(out["path"]).parent.mkdir(parents=True, exist_ok=True)
    result = call(home, out)
    if action == "formats":
        result["optional_handlers_enabled"] = name in (access.get("app_scripts") or [])
    return result
