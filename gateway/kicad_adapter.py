# SPDX-License-Identifier: GPL-3.0-or-later
"""KiCad 10 live PCB IPC + file workflow. No custom socket, no SWIG dependency."""
import base64
import contextlib
import hashlib
import io
import json
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
import traceback
import uuid
from pathlib import Path

READ = {"status", "inspect", "shot"}
EDIT = {"outline", "move", "route", "via", "select", "refill", "exec"}
FILES = {"new", "save", "drc", "erc", "export", "render"}
# KiCad 9-format empty document opens in KiCad 10 and is upgraded on save.
EMPTY_BOARD = """(kicad_pcb
  (version 20240108)
  (generator "studiohand")
  (general (thickness 1.6))
  (paper "A4")
  (layers
    (0 "F.Cu" signal)
    (31 "B.Cu" signal)
    (34 "B.Paste" user)
    (35 "F.Paste" user)
    (36 "B.SilkS" user "B.Silkscreen")
    (37 "F.SilkS" user "F.Silkscreen")
    (38 "B.Mask" user)
    (39 "F.Mask" user)
    (44 "Edge.Cuts" user)
    (46 "B.CrtYd" user "B.Courtyard")
    (47 "F.CrtYd" user "F.Courtyard")
    (48 "B.Fab" user)
    (49 "F.Fab" user)
  )
  (setup (pad_to_mask_clearance 0))
)
"""
OUTPUTS = {
    "drc": (["pcb", "drc", "--format", "json", "--exit-code-violations"], ".json", ".kicad_pcb"),
    "erc": (["sch", "erc", "--format", "json", "--exit-code-violations"], ".json", ".kicad_sch"),
    "gerbers": (["pcb", "export", "gerbers"], None, ".kicad_pcb"),
    "drill": (["pcb", "export", "drill"], None, ".kicad_pcb"),
    "step": (["pcb", "export", "step", "--subst-models"], ".step", ".kicad_pcb"),
    "glb": (["pcb", "export", "glb"], ".glb", ".kicad_pcb"),
    "stl": (["pcb", "export", "stl"], ".stl", ".kicad_pcb"),
    "pos": (["pcb", "export", "pos", "--format", "csv", "--units", "mm", "--side", "both"], ".csv", ".kicad_pcb"),
    "pcb-pdf": (["pcb", "export", "pdf"], ".pdf", ".kicad_pcb"),
    "sch-pdf": (["sch", "export", "pdf"], ".pdf", ".kicad_sch"),
    "netlist": (["sch", "export", "netlist"], ".net", ".kicad_sch"),
    "bom": (["sch", "export", "bom"], ".csv", ".kicad_sch"),
    "render": (["pcb", "render", "--width", "1200", "--height", "900",
                "--rotate", "-45,0,35", "--background", "opaque"], ".png", ".kicad_pcb"),
}


def _stem(path):
    return Path(str(path).replace("\\", "/")).stem.lower()


def program(apps):
    """Prefer the PCB Editor. A registered KiCad Manager also locates its sibling CLI."""
    for stem in ("pcbnew", "kicad"):
        for name, path in apps.items():
            if _stem(path) == stem:
                return name
    return None


def cli_path(apps):
    for path in apps.values():
        if _stem(path) == "kicad-cli" and Path(path).is_file():
            return str(Path(path).resolve())
    name = program(apps)
    if name:
        exe = Path(apps[name])
        candidate = exe.with_name("kicad-cli.exe" if exe.suffix.lower() == ".exe" else "kicad-cli")
        if candidate.is_file():
            return str(candidate.resolve())
    return None


def _windows():
    """Return only top-level KiCad PCB Editor windows on the current Windows desktop.

    Do not enumerate other apps' titles into results. KiCad may host the PCB Editor
    in pcbnew.exe or in kicad.exe (project manager). The English title is the
    supported identification contract; unknown/localized titles fail closed.
    """
    import ctypes
    from ctypes import wintypes
    u = ctypes.WinDLL("user32", use_last_error=True)
    k = ctypes.WinDLL("kernel32", use_last_error=True)
    callback = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    u.EnumWindows.argtypes = [callback, wintypes.LPARAM]
    u.EnumWindows.restype = wintypes.BOOL
    u.GetForegroundWindow.restype = wintypes.HWND
    u.IsWindowVisible.argtypes = [wintypes.HWND]
    u.IsIconic.argtypes = [wintypes.HWND]
    u.GetWindowTextLengthW.argtypes = [wintypes.HWND]
    u.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    u.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    k.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    k.OpenProcess.restype = wintypes.HANDLE
    k.QueryFullProcessImageNameW.argtypes = [wintypes.HANDLE, wintypes.DWORD,
                                           wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD)]
    k.CloseHandle.argtypes = [wintypes.HANDLE]
    windows = []
    foreground = u.GetForegroundWindow()

    @callback
    def visit(hwnd, _):
        if not u.IsWindowVisible(hwnd):
            return True
        length = u.GetWindowTextLengthW(hwnd)
        if not length:
            return True
        title = ctypes.create_unicode_buffer(length + 1)
        u.GetWindowTextW(hwnd, title, len(title))
        if not re.search(r"(?:^|\s[—–-]\s)PCB Editor$", title.value, re.IGNORECASE):
            return True
        pid = wintypes.DWORD()
        u.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        proc = k.OpenProcess(0x1000, False, pid.value)
        if not proc:
            return True
        try:
            path = ctypes.create_unicode_buffer(32768)
            size = wintypes.DWORD(len(path))
            if not k.QueryFullProcessImageNameW(proc, 0, path, ctypes.byref(size)):
                return True
            if _stem(path.value) not in ("pcbnew", "kicad"):
                return True
            windows.append({"title": title.value, "pid": pid.value,
                            "foreground": hwnd == foreground,
                            "minimized": bool(u.IsIconic(hwnd))})
        finally:
            k.CloseHandle(proc)
        return True

    if not u.EnumWindows(visit, 0):
        raise ValueError("Unable to enumerate KiCad PCB Editor windows")
    return windows


def _window_board(window):
    title = window["title"].strip()
    if title.casefold() == "pcb editor":
        return None
    name = re.sub(r"\s[—–-]\sPCB Editor$", "", title, flags=re.IGNORECASE).lstrip("*").strip()
    # A dot in a board name is legal: only strip the actual KiCad extension.
    return name.casefold().removesuffix(".kicad_pcb") if name else None


def _target_window(windows):
    restored = [w for w in windows if not w["minimized"]]
    foreground = [w for w in restored if w["foreground"]]
    if len(foreground) == 1:
        target = foreground[0]
    elif len(restored) == 1:
        target = restored[0]
    elif not restored:
        raise ValueError("No visible, restored KiCad PCB Editor. Restore the intended editor and run kicad status.")
    else:
        raise ValueError("Several KiCad PCB Editors are restored. Minimize the others or focus the intended editor, then run kicad status.")
    if not _window_board(target):
        raise ValueError("The visible PCB Editor is untitled. Open or save a named .kicad_pcb in that editor first; no other board will be edited.")
    return target


def _board_matches(window, board):
    name = str(board.name).replace("\\", "/").rsplit("/", 1)[-1]
    return bool(name) and _window_board(window) == name.casefold().removesuffix(".kicad_pcb")


def _close(cad):
    # kicad-python 0.7.x has no public close(); release its NNG connection.
    close = getattr(cad, "close", None)
    if close:
        close()
    elif cad._client.connected:
        cad._client._conn.close()


def _windows_connection(KiCad, timeout, windows, errors):
    target = _target_window(windows)
    # KiCad documents api-PID.sock for additional processes. The default endpoint
    # can belong to a minimized editor, especially on Windows with shared pipes.
    endpoint = f"ipc://{tempfile.gettempdir()}\\kicad\\api-{target['pid']}.sock"
    duplicate = sum(_window_board(w) == _window_board(target) for w in windows) > 1
    failures = []
    probe_errors = errors + (ValueError,)
    for socket, kind in ((endpoint, "per-process"), (None, "default")):
        if kind == "default" and duplicate:
            failures.append("default socket is ambiguous (duplicate board titles)")
            continue
        cad = KiCad(socket_path=socket, kicad_token="", timeout_ms=timeout)
        try:
            board = _board(cad)
            if not _board_matches(target, board):
                failures.append(f"{kind} IPC reports {board.name!r}, not the selected editor")
                _close(cad)
                continue
            return cad, target, kind
        except probe_errors as exc:
            failures.append(str(exc))
            _close(cad)
    raise ValueError(f"Cannot verify IPC for {target['title']!r}: "
                     + "; ".join(failures)
                     + ". Enable IPC in this editor. If KiCad is sharing a Windows pipe, save and close other editors yourself, then restart this one.")


@contextlib.contextmanager
def connection(timeout=3000, windows=None):
    try:
        from kipy import KiCad
        from kipy.errors import ApiError, ConnectionError as IPCError
    except ImportError as exc:
        raise ValueError("Install kicad-python in Studiohand's Python environment: pip install -r requirements.txt") from exc
    errors = (IPCError, ApiError)
    if sys.platform == "win32":
        cad, target, kind = _windows_connection(KiCad, timeout, _windows() if windows is None else windows, errors)
        cad._studiohand_window = target
        cad._studiohand_endpoint = kind
    else:
        cad = KiCad(timeout_ms=timeout)
    try:
        yield cad
    except errors as exc:
        raise ValueError("KiCad IPC: " + str(exc) +
                         ". Open the PCB Editor and enable Preferences > Plugins > Enable IPC API; inspect before retrying edits.") from exc
    finally:
        _close(cad)


def _board(cad):
    from kipy.proto.common.types import DocumentType
    docs = cad.get_open_documents(DocumentType.DOCTYPE_PCB)
    if len(docs) != 1:
        raise ValueError("Open exactly one PCB Editor board for the live adapter (found %d)" % len(docs))
    board = cad.get_board()
    target = getattr(cad, "_studiohand_window", None)
    if target is not None and not _board_matches(target, board):
        raise ValueError("Selected PCB Editor changed its board; run kicad status again")
    return board


def identity(board):
    # Never transmit the API session token. Hash it with the document descriptor
    # so a restarted editor cannot accidentally receive a stale mutation.
    token = str(getattr(board.client, "_kicad_token", "")).encode()
    digest = hashlib.sha256(board.document.SerializeToString(deterministic=True) + token).hexdigest()
    return {"board": board.name, "project": board.document.project.name,
            "board_id": digest}


def _guard(board, payload):
    info = identity(board)
    if not isinstance(payload.get("board_id"), str) or payload["board_id"] != info["board_id"]:
        raise ValueError("PCB changed or --board-id missing; run kicad status and use its board_id")
    return info


def status(apps, timeout=3000):
    result = {"online": False, "cli": bool(cli_path(apps)), "board": None}
    if not program(apps):
        result["detail"] = "Add pcbnew.exe (PCB Editor) to Studiohand Programs"
        return result
    try:
        windows = _windows() if sys.platform == "win32" else None
        if windows is not None:
            result["windows"] = windows
        with connection(timeout, windows=windows) as cad:
            version = cad.get_version()
            result["version"] = version.full_version
            result.update(identity(_board(cad)), online=True)
            if windows is not None:
                result["window"] = cad._studiohand_window
                result["endpoint"] = cad._studiohand_endpoint
    except ValueError as exc:
        result["detail"] = str(exc)
    return result


def _mm(n):
    return round(n / 1_000_000, 6)


def _point(v):
    return [_mm(v.x), _mm(v.y)]


def _num(v, name, lo=-1000, hi=1000):
    if isinstance(v, bool) or not isinstance(v, (float, int)) or not math.isfinite(v) or not lo <= v <= hi:
        raise ValueError("Invalid " + name)
    return float(v)


def _vec(v):
    from kipy.geometry import Vector2
    if not isinstance(v, list) or len(v) != 2:
        raise ValueError("Expected [x,y] in millimetres")
    return Vector2.from_xy_mm(_num(v[0], "x"), _num(v[1], "y"))


def _layer_name(layer):
    from kipy.board_types import BoardLayer
    try:
        return BoardLayer.Name(layer).removeprefix("BL_").replace("_", ".")
    except ValueError:
        return str(layer)


def _layer(value):
    from kipy.board_types import BoardLayer
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9_.]+", value):
        raise ValueError("Invalid PCB layer")
    try:
        return BoardLayer.Value("BL_" + value.replace(".", "_"))
    except ValueError:
        raise ValueError("Unknown layer: " + value) from None


def _describe(item, pads=False):
    out = {"id": item.id.value, "type": type(item).__name__}
    if hasattr(item, "layer"):
        out["layer"] = _layer_name(item.layer)
    if hasattr(item, "position"):
        out["position_mm"] = _point(item.position)
    if hasattr(item, "start"):
        out["start_mm"], out["end_mm"] = _point(item.start), _point(item.end)
    if type(item).__name__ == "Via":
        out.update(diameter_mm=_mm(item.diameter), drill_mm=_mm(item.drill_diameter))
    if getattr(item, "width", None) is not None:
        out["width_mm"] = _mm(item.width)
    if getattr(item, "net", None) is not None:
        out["net"] = item.net.name
    if hasattr(item, "reference_field"):
        out.update(reference=item.reference_field.text.value,
                   value=item.value_field.text.value,
                   rotation_deg=item.orientation.degrees, locked=item.locked)
        if pads:
            from kipy.board_types import Pad
            found = [p for p in item.definition.items if isinstance(p, Pad)]
            out["pads"] = [{"number": p.number, "position_mm": _point(p.position),
                            "net": p.net.name} for p in found[:500]]
            out["pads_truncated"] = len(found) > 500
    if hasattr(item, "top_left"):
        out["top_left_mm"], out["bottom_right_mm"] = _point(item.top_left), _point(item.bottom_right)
    return out


def inspect(board, payload):
    getters = {"footprints": board.get_footprints, "tracks": board.get_tracks,
               "vias": board.get_vias, "zones": board.get_zones, "shapes": board.get_shapes,
               "nets": board.get_nets, "selection": board.get_selection}
    kind = payload.get("kind") or "all"
    if kind != "all" and kind not in getters:
        raise ValueError("Unknown inspection kind")
    limit = int(_num(payload.get("limit", 50), "limit", 1, 500))
    offset = int(_num(payload.get("offset", 0), "offset", 0, 1_000_000))
    ref = payload.get("reference")
    if ref is not None and (not isinstance(ref, str) or len(ref) > 100):
        raise ValueError("Invalid reference")
    result = {**identity(board), "enabled_layers": [_layer_name(x) for x in board.get_enabled_layers()],
              "items": {}, "counts": {}, "offset": offset, "limit": limit}
    for name in ([kind] if kind != "all" else getters):
        items = list(getters[name]())
        if name == "footprints" and ref:
            items = [i for i in items if i.reference_field.text.value == ref]
        result["counts"][name] = len(items)
        page = items[offset:offset + limit]
        result["items"][name] = ([{"name": i.name} for i in page] if name == "nets"
                                 else [_describe(i, pads=bool(ref)) for i in page])
    return result


@contextlib.contextmanager
def transaction(board, message):
    commit = board.begin_commit()
    try:
        yield
    except BaseException:
        board.drop_commit(commit)
        raise
    else:
        board.push_commit(commit, "Studiohand: " + message[:120])


def _checked_items(items, expected):
    items = list(items)
    if len(items) != expected or any(not obj.id.value for obj in items):
        raise ValueError("KiCad did not accept every item; commit cancelled")
    return items



def _persisted(board, items):
    ids = [obj.id for obj in items]
    found = list(board.get_items_by_id(ids))
    if {o.id.value for o in found} != {i.value for i in ids}:
        raise ValueError("KiCad commit returned but not all items could be found. Inspect before retrying.")
    return found


def _footprints(board, refs):
    if not isinstance(refs, list) or not refs or len(refs) > 200 or not all(isinstance(r, str) and 0 < len(r) <= 100 for r in refs):
        raise ValueError("Give footprint reference designators")
    all_items = list(board.get_footprints())
    chosen = []
    for ref in dict.fromkeys(refs):
        matches = [fp for fp in all_items if fp.reference_field.text.value == ref]
        if len(matches) != 1:
            raise ValueError("Footprint reference missing or ambiguous: " + ref)
        chosen.append(matches[0])
    return chosen


def live_edit(board, payload):
    from kipy.board_types import BoardRectangle, Track, Via
    from kipy.geometry import Angle
    info = _guard(board, payload)
    action = payload["action"]
    why = payload["why"]
    if action == "select":
        items = _footprints(board, payload["references"])
        board.clear_selection()
        board.add_to_selection(items)
        return {**info, "selected": payload["references"]}
    if action == "refill":
        board.refill_zones(block=True, max_poll_seconds=30)
        return {**info, "refilled": True}
    if action == "outline":
        edge = _layer("Edge.Cuts")
        if any(s.layer == edge for s in board.get_shapes()):
            raise ValueError("Board already has an Edge.Cuts shape; inspect or use a deliberate script")
        start, end = _vec(payload.get("start")), _vec(payload.get("end"))
        if end.x <= start.x or end.y <= start.y:
            raise ValueError("Outline end must be below and right of start; dimensions must be positive")
        rect = BoardRectangle()
        rect.layer = edge
        rect.top_left, rect.bottom_right = start, end
        rect.attributes.stroke.width = 50_000
        with transaction(board, why):
            created = _checked_items(board.create_items(rect), 1)
        return {**info, "created_ids": [i.id.value for i in _persisted(board, created)]}
    if action == "move":
        item = _footprints(board, [payload.get("reference")])[0]
        if item.locked:
            raise ValueError("Footprint is locked; unlock it deliberately in the PCB Editor first")
        item.position = _vec(payload.get("position"))
        if payload.get("rotation") is not None:
            item.orientation = Angle.from_degrees(_num(payload["rotation"], "rotation", -360, 360))
        with transaction(board, why):
            updated = _checked_items(board.update_items(item), 1)
        return {**info, "updated": _describe(_persisted(board, updated)[0], pads=True)}
    if action == "via":
        net = payload.get("net")
        matches = [n for n in board.get_nets() if n.name == net and net]
        if len(matches) != 1:
            raise ValueError("Use an existing named net from kicad inspect --kind nets")
        diameter = _num(payload.get("diameter"), "via diameter", 0.1, 20)
        drill = _num(payload.get("drill"), "via drill", 0.05, 20)
        if drill >= diameter:
            raise ValueError("Via drill must be smaller than its copper diameter")
        via = Via()
        via.position, via.net = _vec(payload.get("position")), matches[0]
        via.diameter, via.drill_diameter = round(diameter * 1e6), round(drill * 1e6)
        with transaction(board, why):
            made = _checked_items(board.create_items(via), 1)
        return {**info, "created": _describe(_persisted(board, made)[0])}
    if action == "route":
        layer = _layer(payload.get("layer") or "F.Cu")
        if layer not in board.get_enabled_layers() or not _layer_name(layer).endswith(".Cu"):
            raise ValueError("Routing needs an enabled copper layer")
        net_name = payload.get("net")
        nets = [n for n in board.get_nets() if n.name == net_name and net_name]
        if len(nets) != 1:
            raise ValueError("Use an existing named net from kicad inspect --kind nets")
        points = payload.get("points")
        if not isinstance(points, list) or not 2 <= len(points) <= 201:
            raise ValueError("Route needs 2–201 points in millimetres")
        points = [_vec(p) for p in points]
        width = round(_num(payload.get("width"), "width", 0.01, 20) * 1_000_000)
        tracks = []
        for a, b in zip(points, points[1:]):
            if a == b:
                raise ValueError("Zero-length trace segment")
            t = Track()
            t.start, t.end, t.width, t.layer, t.net = a, b, width, layer, nets[0]
            tracks.append(t)
        with transaction(board, why):
            made = _checked_items(board.create_items(tracks), len(tracks))
        return {**info, "created_ids": [i.id.value for i in _persisted(board, made)], "net": net_name}
    raise ValueError("Unknown live edit action")


def script_worker(request_path, reply_path):
    """Run trusted modelling code outside the Studiohand service process."""
    try:
        req = json.loads(Path(request_path).read_text(encoding="utf-8"))
        with connection(5000) as cad:
            from kipy import board_types
            from kipy.geometry import Vector2, Angle
            board = _board(cad)
            info = _guard(board, req)
            namespace = {"kicad": cad, "board": board, "Vector2": Vector2, "Angle": Angle,
                         "board_types": board_types, "result": None}
            stdout, stderr = io.StringIO(), io.StringIO()
            code = compile(req["code"], "<Studiohand KiCad>", "exec")
            with transaction(board, req["why"]):
                with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
                    exec(code, namespace, namespace)
            result = {**info, "result": json.loads(json.dumps(namespace["result"], default=str)),
                      "stdout": stdout.getvalue()[-16000:], "stderr": stderr.getvalue()[-16000:]}
        out = {"ok": True, "result": result}
    except BaseException as exc:
        out = {"ok": False, "error": str(exc) + "\n" + traceback.format_exc()[-4000:]}
    Path(reply_path).write_text(json.dumps(out, default=str), encoding="utf-8")


def _execute_script(payload, gw):
    with tempfile.TemporaryDirectory(prefix="studiohand-kicad-script-") as directory:
        req, reply = Path(directory) / "request.json", Path(directory) / "reply.json"
        req.write_text(json.dumps(payload), encoding="utf-8")
        command = ([sys.executable, "--kicad-script-worker"] if getattr(sys, "frozen", False)
                   else [sys.executable, str(Path(__file__).resolve()), "--kicad-script-worker"])
        try:
            subprocess.run(command + [str(req), str(reply)], stdin=subprocess.DEVNULL,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                           timeout=90, **gw.HIDDEN)
        except subprocess.TimeoutExpired as exc:
            raise ValueError("KiCad script timed out; inspect the editor before retrying. A commit may still be pending.") from exc
        if not reply.is_file():
            raise ValueError("KiCad script worker failed; inspect before retrying")
        result = json.loads(reply.read_text(encoding="utf-8"))
        if not result.get("ok"):
            raise ValueError(result.get("error", "KiCad script failed"))
        return result["result"]


def _path(cfg, gw, raw, write, ext):
    if not isinstance(raw, str) or raw.startswith("//") or not raw.strip():
        raise ValueError("Use an explicit absolute path or @/project path (not Blender's //)")
    path = Path(gw.resolve_file(cfg, raw, write=write, exts={ext if ext is not None else Path(raw).suffix.lower()},
                                blend_dir=cfg["project_root"]))
    gw._check_not_protected(cfg, str(path))
    return path


def _publish_file(source, dest):
    if not source.is_file() or source.is_symlink() or not source.stat().st_size:
        raise ValueError("KiCad did not produce a nonempty output")
    created = False
    try:
        with dest.open("xb") as out:
            created = True
            with source.open("rb") as src:
                shutil.copyfileobj(src, out)
    except BaseException:
        if created:
            dest.unlink(missing_ok=True)
        raise
    return {"path": str(dest), "bytes": dest.stat().st_size}


def _copy_live(cad, payload, target, include_project):
    board = _board(cad)
    info = _guard(board, payload)
    board.save_as(str(target), overwrite=False, include_project=include_project)
    if not target.is_file():
        raise ValueError("KiCad did not save the live board snapshot")
    return info


def _summary_report(path):
    data = json.loads(path.read_text(encoding="utf-8"))
    # DRC has top-level lists; ERC groups violations by schematic sheet.
    result = {key: len(data[key]) for key in ("violations", "unconnected_items", "schematic_parity")
              if isinstance(data.get(key), list)}
    if isinstance(data.get("sheets"), list):
        result["violations"] = sum(len(s.get("violations", [])) for s in data["sheets"])
    return result


def cli_job(cfg, gw, apps, payload):
    kind = payload["action"] if payload["action"] != "export" else payload.get("format")
    if kind not in OUTPUTS:
        raise ValueError("Unsupported KiCad output format")
    sub, ext, input_ext = OUTPUTS[kind]
    exe = cli_path(apps)
    if not exe:
        raise ValueError("Add pcbnew.exe or kicad-cli.exe from the KiCad bin folder")
    dest = _path(cfg, gw, payload.get("output"), True, ext)
    if dest.exists():
        raise ValueError("Output already exists; choose a new version")
    raw, live = payload.get("path"), payload.get("live") is True
    if bool(raw) == live:
        raise ValueError("Choose exactly one of --input PATH or --live")
    if live and input_ext != ".kicad_pcb":
        raise ValueError("KiCad 10 schematic jobs require a saved .kicad_sch input")
    src = _path(cfg, gw, raw, False, input_ext) if raw else None
    if src and not src.is_file():
        raise ValueError("KiCad input not found")
    opts = []
    if kind in ("gerbers", "pcb-pdf"):
        layers = payload.get("layers")
        if not isinstance(layers, str) or not re.fullmatch(r"[A-Za-z0-9_.]+(?:,[A-Za-z0-9_.]+)*", layers):
            raise ValueError("Supply explicit --layers F.Cu,B.Cu,Edge.Cuts etc.; include every required fabrication layer")
        opts += ["--layers", layers]
    if kind in ("step", "glb", "stl") and payload.get("board_only") is True:
        opts += ["--board-only"]
    dest.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".studiohand-kicad-", dir=dest.parent) as td:
        root = Path(td)
        info = {}
        if live:
            source_dir = root / "source"
            source_dir.mkdir()
            src = source_dir / "Live.kicad_pcb"
            with connection() as cad:
                info = _copy_live(cad, payload, src, include_project=True)
        outputs = root / "outputs"
        outputs.mkdir()
        staged = outputs if ext is None else outputs / dest.name
        try:
            proc = subprocess.run([exe, *sub, *opts, "--output", str(staged), str(src)],
                                  capture_output=True, text=True, errors="replace",
                                  timeout=90, **gw.HIDDEN)
        except subprocess.TimeoutExpired as exc:
            raise ValueError("KiCad CLI job timed out; no outputs published") from exc
        if proc.returncode != 0 and not (kind in ("drc", "erc") and proc.returncode == 5):
            raise ValueError("KiCad CLI failed: " + (proc.stderr + "\n" + proc.stdout)[-3000:])
        report = _summary_report(staged) if kind in ("drc", "erc") else {}
        if ext is not None:
            files = [_publish_file(staged, dest)]
        else:
            produced = sorted(outputs.iterdir())
            if not produced or any(not p.is_file() or p.is_symlink() or not p.stat().st_size for p in produced):
                raise ValueError("KiCad did not produce a flat, nonempty output folder")
            dest.mkdir(exist_ok=False)
            files = []
            try:
                for p in produced:
                    files.append(_publish_file(p, dest / p.name))
            except BaseException:
                for f in files:
                    Path(f["path"]).unlink(missing_ok=True)
                try:
                    dest.rmdir()
                except OSError:
                    pass
                raise
        result = {"source": "live snapshot" if live else str(src), **info,
                  "files": files, "exit_code": proc.returncode, "stdout": proc.stdout[-4000:],
                  "stderr": proc.stderr[-4000:]}
        if kind in ("drc", "erc"):
            result.update(check_passed=proc.returncode == 0, report=report)
        return result



def preview(gw, apps, payload):
    """Ephemeral render of a saved copy of the live board, not a desktop capture."""
    exe = cli_path(apps)
    if not exe:
        raise ValueError("KiCad CLI not found beside the configured PCB Editor")
    with tempfile.TemporaryDirectory(prefix="studiohand-kicad-preview-") as directory:
        source, image = Path(directory) / "Live.kicad_pcb", Path(directory) / "preview.png"
        with connection() as cad:
            info = _copy_live(cad, payload, source, include_project=True)
        try:
            proc = subprocess.run([exe, "pcb", "render", "--width", "1000", "--height", "750",
                                   "--rotate", "-45,0,35", "--background", "opaque",
                                   "--output", str(image), str(source)], capture_output=True,
                                  text=True, errors="replace", timeout=60, **gw.HIDDEN)
        except subprocess.TimeoutExpired as exc:
            raise ValueError("KiCad preview timed out") from exc
        if proc.returncode != 0 or not image.is_file():
            raise ValueError("KiCad preview failed: " + (proc.stderr + proc.stdout)[-3000:])
        data = image.read_bytes()
        if not data.startswith(b"\x89PNG\r\n\x1a\n") or len(data) > 3_500_000:
            raise ValueError("Invalid or oversized KiCad preview PNG")
        return {**info, "mode": "rendered live-board snapshot",
                "_screenshot_b64": base64.b64encode(data).decode("ascii")}


def run(cfg, gw, ctype, payload):
    action = payload.get("action")
    if not isinstance(action, str) or action not in {"kicad": READ, "kicad_edit": EDIT, "kicad_file": FILES}.get(ctype, set()):
        raise ValueError("KiCad action is not allowed at this tier")
    access = cfg["_freecad_access"]() if cfg.get("_freecad_access") else cfg
    apps = access.get("apps") or {}
    name = program(apps)
    if cfg.get("_paused") and cfg["_paused"]():
        raise ValueError("Agents are paused")
    if action == "status":
        return status(apps)
    if action in EDIT | FILES:
        why = payload.get("why")
        if not isinstance(why, str) or not why.strip():
            raise ValueError("Every KiCad change needs --why")
    if action in EDIT | {"save", "shot"} or payload.get("live") is True:
        if not isinstance(payload.get("board_id"), str) or not re.fullmatch(r"[0-9a-f]{64}", payload["board_id"]):
            raise ValueError("Live changes/snapshots require --board-id from kicad status")
    if action == "new":
        if not name and not cli_path(apps):
            raise ValueError("Add KiCad to Studiohand Programs first")
        raw = payload.get("path")
        ext = Path(raw).suffix.lower() if isinstance(raw, str) else None
        if ext not in (".kicad_pcb", ".kicad_sch"):
            raise ValueError("New documents need a .kicad_pcb or .kicad_sch filename")
        dest = _path(cfg, gw, raw, True, ext)
        dest.parent.mkdir(parents=True, exist_ok=True)
        contents = EMPTY_BOARD if ext == ".kicad_pcb" else (
            '(kicad_sch (version 20231120) (generator "studiohand") '
            f'(uuid "{uuid.uuid4()}") (paper "A4") (lib_symbols) '
            '(sheet_instances (path "/" (page "1"))))\n')
        with dest.open("x", encoding="utf-8") as handle:
            handle.write(contents)
        return {"path": str(dest), "note": ("Open this native board in the PCB Editor, then kicad status"
                if ext == ".kicad_pcb" else "Open the schematic in KiCad; KiCad 10 has no live schematic IPC") }
    if action in ("drc", "erc", "export", "render"):
        if payload.get("live") and not name:
            raise ValueError("Add PCB Editor to Programs first")
        return cli_job(cfg, gw, apps, payload)
    if not name:
        raise ValueError("Add pcbnew.exe to Programs first")
    if action == "shot":
        return preview(gw, apps, payload)
    if action == "exec":
        if name not in (access.get("app_scripts") or []):
            raise ValueError("KiCad scripts disabled. Enable Allow scripts for PCB Editor in Studiohand.")
        code = payload.get("code")
        if not isinstance(code, str) or not code.strip() or len(code.encode("utf-8")) > 250_000:
            raise ValueError("Provide a nonempty Python script (max 250 KB)")
        try:
            compile(code, "<KiCad code>", "exec")
        except SyntaxError as exc:
            raise ValueError("Invalid KiCad Python: " + str(exc)) from exc
        return _execute_script(payload, gw)
    with connection() as cad:
        board = _board(cad)
        if action == "inspect":
            return inspect(board, payload)
        if action == "save":
            dest = _path(cfg, gw, payload.get("path"), True, ".kicad_pcb")
            if dest.exists():
                raise ValueError("File already exists; choose a new version")
            dest.parent.mkdir(parents=True, exist_ok=True)
            with tempfile.TemporaryDirectory(prefix=".studiohand-kicad-save-", dir=dest.parent) as td:
                source = Path(td) / dest.name
                info = _copy_live(cad, payload, source, include_project=payload.get("include_project") is True)
                produced = [source]
                pro = source.with_suffix(".kicad_pro")
                if payload.get("include_project") is True and pro.is_file():
                    produced.append(pro)
                for f in produced:
                    if (dest.parent / f.name).exists():
                        raise ValueError("Output already exists: " + f.name)
                files = []
                try:
                    for f in reversed(produced):
                        files.append(_publish_file(f, dest.parent / f.name))
                except BaseException:
                    for f in files:
                        Path(f["path"]).unlink(missing_ok=True)
                    raise
                return {**info, "files": files, "project_saved": pro in produced}
        return live_edit(board, payload)


if __name__ == "__main__" and len(sys.argv) == 4 and sys.argv[1] == "--kicad-script-worker":
    script_worker(sys.argv[2], sys.argv[3])
