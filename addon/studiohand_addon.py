# SPDX-License-Identifier: GPL-3.0-or-later
"""Studiohand's Blender add-on (one file).

Listens on 127.0.0.1:9890 and runs what the Studiohand gateway sends: one JSON request
per connection, one JSON answer (docs/blender-addon.md). Work runs on Blender's main thread from a
timer, so it never races the person. A background Blender (`blender -b`) runs
headless_serve() on the port in STUDIOHAND_PORT.

Rule: this file executes, observes, measures and reports. Permission, paths and approval
are the gateway's job; judgement is the agent's.
"""

bl_info = {
    "name": "Studiohand",
    "author": "Dolesh Sao",
    "version": (0, 1, 0),
    "blender": (4, 2, 0),
    "location": "Preferences > Add-ons > Studiohand",
    "description": "Connects Blender to the Studiohand app on this PC. "
                   "Lets an AI agent work in the open scene, with your permission.",
    "category": "System",
}

import ast
import base64
import contextlib
import fnmatch
import io
import json
import math
import os
import re
import socket
import tempfile
import threading
import time
import traceback

import bpy
from bpy.app.handlers import persistent

try:
    import aud          # Blender's audio library (ships with Blender)
except ImportError:     # pragma: no cover - only outside Blender
    aud = None
from bpy.props import IntProperty
from bpy.types import AddonPreferences

_queue = []
_lock = threading.Lock()
_stop = threading.Event()
_server = None
_server_thread = None

TREE_TYPES = {
    "shader": "ShaderNodeTree",
    "geonodes": "GeometryNodeTree",
    "compositor": "CompositorNodeTree",
}

# commands batch() may run (read-only, no code execution)
BATCH_SAFE = {"ping", "scene", "inspect", "gn_inspect", "gn_attributes",
              "gn_screenshot", "shot", "inspect_and_shot", "status", "ls", "strips"}

# commands that may run while Blender is rendering (read-only, no render)
BUSY_OK = {"ping", "status", "ls", "strips", "render_cancel"}

MAX_HISTOGRAM_BINS = 40


# ------------------------------------------------------------- preferences

class BlenderAgentPreferences(AddonPreferences):
    bl_idname = __name__

    port: IntProperty(
        name="Port", default=9890, min=1024, max=65535,
        description="localhost port the gateway connects to")

    def draw(self, context):
        self.layout.prop(self, "port")
        self.layout.label(text="Gateway must be configured for the same port.")


def _pref_port():
    # a second, headless Blender (the worker) gets its own port from the gateway
    env = os.environ.get("STUDIOHAND_PORT", "").strip()
    if env.isdigit() and 1024 <= int(env) <= 65535:
        return int(env)
    try:
        return bpy.context.preferences.addons[__name__].preferences.port
    except (KeyError, AttributeError):
        return 9890


# ------------------------------------------------------------ socket layer

def _handle_conn(conn):
    try:
        buf = b""
        while b"\n" not in buf:
            chunk = conn.recv(65536)
            if not chunk:
                conn.close()
                return
            buf += chunk
        req = json.loads(buf.decode())
    except (OSError, json.JSONDecodeError) as e:
        try:
            conn.sendall((json.dumps(
                {"status": "error", "error": f"bad request: {e}"}) + "\n").encode())
        except OSError:
            pass
        conn.close()
        return
    with _lock:
        _queue.append((conn, req))  # executed on the main thread by the timer


def _serve(host, port):
    global _server
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):      # Windows: nobody else on this port
        srv.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
    else:
        srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    try:
        srv.bind((host, port))
    except OSError as e:
        print(f"[studiohand] cannot bind {host}:{port}: {e}")
        return
    srv.listen(2)
    srv.settimeout(0.5)
    _server = srv
    print(f"[studiohand] listening on {host}:{port}")
    while not _stop.is_set():
        try:
            conn, _ = srv.accept()
        except socket.timeout:
            continue
        except OSError:
            break
        threading.Thread(target=_handle_conn, args=(conn,), daemon=True).start()
    srv.close()


def _drain():
    """Timer callback: execute queued commands on Blender's main thread."""
    while True:
        with _lock:
            if not _queue:
                break
            conn, req = _queue.pop(0)
        try:
            resp = _execute(req)
        except Exception as e:
            resp = {"status": "error",
                    "error": f"{type(e).__name__}: {e}\n{traceback.format_exc(limit=3)}"}
        resp.setdefault("id", req.get("id"))
        try:
            conn.sendall((json.dumps(resp) + "\n").encode())
        except OSError:
            pass
        conn.close()
    return 0.05  # poll again in 50 ms


# ------------------------------------------------- awareness (v6)
# The user works in the same Blender. Between two agent commands they may open
# another file, scrub the timeline or edit the scene. Every response carries
# data._session = {file, dirty, notice?} so the agent never works on stale
# assumptions.

_state = {
    "in_cmd": False,        # True while an agent command executes
    "quiet_until": 0.0,     # ignore depsgraph echoes of our own changes
    "user_edits": 0,        # depsgraph updates not caused by agent commands
    "loads": 0,             # files opened since the last agent command
    "last": None,           # fingerprint at the end of the last command
    "snapshotted": set(),   # (file, load generation) already snapshotted
    "generation": 0,        # increments on every file load
    "last_content": None,   # _content_snapshot() after the last agent command
    "cmd_id": None,         # id of the command being executed
    "history": [],          # agent changes, oldest first: {id, why, ts, status, probe}
    "snapshots": [],        # auto snapshots written this session
    "agent_open": None,     # .blend the agent asked to open (load_post: not a user switch)
    "open_error": None,     # why the last agent open failed
    # unknown until a file is loaded after the add-on (re)starts: assume real
    # changes, so `open` never drops work it didn't see being made
    "user_since_load": 1,   # user edits since this file was loaded (not reset per command)
    "agent_real_since_load": True,   # a non-probe agent change since the load
}


@persistent
def _on_depsgraph(scene, depsgraph):
    if _render_job.get("active"):
        return                      # an agent render evaluates frames: not the user
    if not _state["in_cmd"] and time.time() > _state["quiet_until"]:
        _state["user_edits"] += 1
        _state["user_since_load"] += 1


@persistent
def _on_load(*_a):
    _state["generation"] += 1
    _state["history"] = []      # a new file has its own undo history
    _render_job["active"] = None    # its settings belong to the file that was closed
    _state["user_since_load"] = 0
    _state["agent_real_since_load"] = False
    _state["quiet_until"] = time.time() + 3.0   # the load's own evaluation is no user edit
    if _same_file(_state.get("agent_open"), bpy.data.filepath):
        # the agent asked for this file (open): no "user switched files" notice
        _state["agent_open"] = None
        _state["last"] = None
        _state["last_content"] = None
        _state["user_edits"] = 0
    else:
        _state["loads"] += 1


def _window_scene():
    try:
        win = _first_window()
        if win is not None and win.scene is not None:
            return win.scene
    except Exception:
        pass
    return bpy.context.scene


def _fingerprint():
    sc = _window_scene()
    return {"file": bpy.data.filepath or "<unsaved>", "scene": sc.name,
            "camera": sc.camera.name if sc.camera else None,
            "fps": sc.render.fps, "frame": sc.frame_current}


def _action_fcurve_pairs(idblock):
    """(collection, fcurve) for every fcurve of idblock's action. Blender 5
    keeps them in layers/strips/channelbags; 4.x on action.fcurves."""
    ad = getattr(idblock, "animation_data", None)
    act = ad.action if ad else None
    if act is None:
        return []
    out = []
    legacy = getattr(act, "fcurves", None)
    if legacy is not None:
        try:
            out += [(legacy, fc) for fc in legacy]
        except TypeError:
            pass
    for layer in getattr(act, "layers", []) or []:
        for st in getattr(layer, "strips", []) or []:
            for cb in getattr(st, "channelbags", []) or []:
                out += [(cb.fcurves, fc) for fc in cb.fcurves]
    return out


_STRIP_PATH = re.compile(r'(?:strips_all|sequences_all|strips|sequences)\["((?:[^"\\]|\\.)*)"\]')


def _strip_of_path(data_path):
    m = _STRIP_PATH.search(data_path or "")
    return m.group(1) if m else None


def _content_snapshot():
    """Cheap description of what the user could have changed between two agent
    commands: sequencer strips, strip/scene keyframes, objects, scenes."""
    try:
        sc = _window_scene()
        strips = {}
        for s in _strips_of(sc)[:3000]:
            strips[s.name] = (s.type, s.channel, s.frame_final_start, s.frame_final_end,
                              bool(s.mute))
        keys = {}
        for _, fc in _action_fcurve_pairs(sc)[:4000]:
            owner = _strip_of_path(fc.data_path) or fc.data_path
            pts = tuple((round(k.co[0], 2), round(k.co[1], 4)) for k in fc.keyframe_points)
            keys.setdefault(owner, []).append((fc.data_path, fc.array_index, pts))
        keys = {k: hash(tuple(sorted(v))) for k, v in keys.items()}
        objs = set(o.name for o in bpy.data.objects) if len(bpy.data.objects) <= 20000 else None
        return {"file": bpy.data.filepath or "<unsaved>", "scene": sc.name,
                "strips": strips, "keys": keys, "objects": objs,
                "scenes": set(x.name for x in bpy.data.scenes)}
    except Exception:
        return None


def _content_diff(a, b, cap=20):
    """What changed from snapshot a to b (None if nothing / not comparable)."""
    if not a or not b or a["file"] != b["file"] or a["scene"] != b["scene"]:
        return None
    out = {}
    sa, sb = a["strips"], b["strips"]
    added = [n for n in sb if n not in sa]
    removed = [n for n in sa if n not in sb]
    moved, muted, unmuted = [], [], []
    for n, cur in sb.items():
        old = sa.get(n)
        if old is None:
            continue
        if old[1:4] != cur[1:4]:
            moved.append({"strip": n, "from": list(old[1:4]), "to": list(cur[1:4])})
        if old[4] != cur[4]:
            (muted if cur[4] else unmuted).append(n)
    for key, val in (("strips_added", added), ("strips_removed", removed),
                     ("strips_moved", moved), ("strips_muted", muted),
                     ("strips_unmuted", unmuted)):
        if val:
            out[key] = val[:cap]
            if len(val) > cap:
                out[key + "_more"] = len(val) - cap
    ka, kb = a["keys"], b["keys"]
    kchanged = sorted(k for k in set(ka) | set(kb) if ka.get(k) != kb.get(k))
    if kchanged:
        out["keys_changed"] = kchanged[:cap]
    if a["objects"] is not None and b["objects"] is not None:
        oa, ob = a["objects"], b["objects"]
        if ob - oa:
            out["objects_added"] = sorted(ob - oa)[:cap]
        if oa - ob:
            out["objects_removed"] = sorted(oa - ob)[:cap]
    if b["scenes"] - a["scenes"]:
        out["scenes_added"] = sorted(b["scenes"] - a["scenes"])
    if a["scenes"] - b["scenes"]:
        out["scenes_removed"] = sorted(a["scenes"] - b["scenes"])
    return out or None


def _relay_context():
    """File + unsaved flag always; a notice when something changed since the
    previous agent command (file switched, scene/camera/fps changed, user edits)."""
    cur = _fingerprint()
    ctx = {"file": cur["file"], "dirty": bool(bpy.data.is_dirty)}
    last = _state["last"]
    notice = {}
    if last is not None:
        changed = {k: [last.get(k), cur[k]] for k in cur
                   if k != "frame" and last.get(k) != cur[k]}
        if changed:
            notice["changed"] = changed
        if last.get("frame") != cur["frame"]:
            notice["frame_moved"] = [last.get("frame"), cur["frame"]]
    if _state["loads"]:
        notice["files_opened"] = _state["loads"]
    if _state["user_edits"]:
        notice["user_edits"] = _state["user_edits"]
    edits = _content_diff(_state.get("last_content"), _content_snapshot())
    if edits:
        notice["edits"] = edits
    if notice:
        ctx["notice"] = notice
    return ctx


def _render_busy():
    if _headless.get("task") is not None:       # a headless render between two frames
        return True
    try:
        return bool(bpy.app.is_job_running("RENDER"))
    except Exception:
        return False


# ---- headless worker (v13) -------------------------------------------------
# `blender -b file --python-expr "...headless_serve()"`: a second Blender with
# no window, started by the gateway on its own port. There is no event loop to
# run timers, so headless_serve() is the loop: it runs queued commands, steps a
# render one frame at a time between them, and runs callbacks scheduled with
# _schedule() (opening a file after the reply has been sent, add-on reload).

_headless = {"task": None, "later": []}


def _schedule(fn, delay):
    """bpy.app.timers.register in a GUI Blender; the serve loop when headless."""
    if bpy.app.background:
        _headless["later"].append((time.time() + delay, fn))
    else:
        bpy.app.timers.register(fn, first_interval=delay)


def headless_serve():
    """Run forever in a headless Blender (the gateway's worker)."""
    if not bpy.app.background:
        raise RuntimeError("headless_serve() is for `blender -b` only")
    if _server_thread is None or not _server_thread.is_alive():
        register()
    print(f"[studiohand] headless worker on port {_pref_port()}", flush=True)
    while not _stop.is_set():
        _drain()
        now = time.time()
        due = [x for x in _headless["later"] if x[0] <= now]
        _headless["later"] = [x for x in _headless["later"] if x[0] > now]
        for _, fn in due:
            try:
                fn()
            except Exception as e:
                print(f"[studiohand] scheduled call failed: {e}", flush=True)
        task = _headless.get("task")
        if task is not None:
            try:
                next(task)
            except StopIteration:
                _headless["task"] = None
            except Exception as e:
                _headless["task"] = None
                print(f"[studiohand] headless render failed: {e}", flush=True)
                _render_restore(f"failed: {type(e).__name__}: {e}")
        else:
            time.sleep(0.05)


# ------------------------------------------------------------- execution

def _execute(req):
    cmd = req.get("cmd")
    args = req.get("args") or {}
    h = HANDLERS.get(cmd)
    if h is None:
        return {"status": "error", "error": f"unknown cmd: {cmd!r}"}
    if args.get("_probe") and cmd == "ping":
        # gateway path check: answer without consuming the user-edit notice
        return {"status": "ok", "data": {
            "addon_version": ".".join(str(v) for v in bl_info["version"]),
            "_session": {"file": bpy.data.filepath or "<unsaved>", "dirty": bool(bpy.data.is_dirty)}}}
    if cmd not in BUSY_OK and _render_busy():
        return {"status": "error", "busy": True,
                "error": "Blender is rendering — command not run (retry when the "
                         "render has finished; status/ping/ls still work)",
                "data": {"_session": _relay_context()}}
    ctx = _relay_context()
    _state["in_cmd"] = True
    _state["cmd_id"] = req.get("id")
    try:
        try:
            out = h(args)
        except BlackCapture as e:
            out = {"status": "error", "error": str(e), "black_capture": True}
    finally:
        _state["in_cmd"] = False
        _state["quiet_until"] = time.time() + 1.0
        _state["user_edits"] = 0
        _state["loads"] = 0
        try:
            _state["last"] = _fingerprint()
        except Exception:
            _state["last"] = None
        _state["last_content"] = _content_snapshot()
    out.setdefault("status", "ok")
    data = out.get("data")
    if data is None:
        out["data"] = data = {}
    if isinstance(data, dict):
        extra = data.pop("_session_extra", None) or {}
        ctx.update(extra)
        ctx["dirty_after"] = bool(bpy.data.is_dirty)
        data["_session"] = ctx
    return out


def _cmd_ping(args):
    return {"data": {"blender": True, "version": bpy.app.version_string,
                     "addon_version": ".".join(str(v) for v in bl_info["version"]),
                     "headless": bpy.app.background,
                     "build_date": bpy.app.build_date.decode(),
                     "commands": sorted(HANDLERS.keys())}}


# ---- scene dumps ----

def _scalar(v):
    """Convert bpy values to JSON-safe data without mangling strings/dicts
    (str -> str, dict -> dict, vectors/colors -> list, anything odd -> str)."""
    if v is None or isinstance(v, (str, int, float, bool)):
        return v
    if isinstance(v, dict):
        return {str(k): _scalar(x) for k, x in v.items()}
    if isinstance(v, (list, tuple)):
        return [_scalar(x) for x in v]
    try:
        return [_scalar(x) for x in list(v)]  # Vectors, Eulers, colors
    except TypeError:
        return str(v)


# node attributes that carry meaning but are not inputs (enum-ish knobs:
# Math.operation, Mix.blend_type, Noise.dimensions, ColorRamp handled separately)
_GENERIC_NODE_PROPS = (
    "operation", "blend_type", "data_type", "distribution", "dimensions",
    "wave_type", "texture_type", "projection", "feature", "interpolation",
    "similarity", "distance_metric", "component", "mode", "variant",
)


def _dump_socket_values(node):
    """Inputs with their default values and linked flags (linked = value is
    driven by an incoming link, so the source socket is where to look)."""
    out = {}
    for i in node.inputs:
        if not i.name:
            continue
        try:
            if hasattr(i, "default_value"):
                out[i.name] = {"value": _scalar(i.default_value),
                               "linked": bool(i.is_linked)}
            else:
                out[i.name] = {"linked": bool(i.is_linked)}
        except Exception:
            pass
    return out


def _dump_node_props(node):
    out = {}
    for attr in _GENERIC_NODE_PROPS:
        v = getattr(node, attr, None)
        if v is not None and not callable(v):
            try:
                out[attr] = _scalar(v)
            except Exception:
                pass
    ramp = getattr(node, "color_ramp", None)
    if ramp is not None:
        try:
            out["color_ramp"] = [[e.position, list(e.color)]
                                  for e in ramp.elements]
        except Exception:
            pass
    if node.type == "GROUP":
        nt = getattr(node, "node_tree", None)
        if nt is not None:
            out["group"] = nt.name
    return out


def _dump_tree(tree):
    if tree is None:
        return None
    return {
        "name": tree.name,
        "type": tree.type,
        "nodes": [{"name": n.name, "type": n.bl_idname, "label": n.label,
                   "params": _dump_node_props(n),
                   "inputs": _dump_socket_values(n)} for n in tree.nodes],
        "links": [{"from": f"{l.from_node.name}.{l.from_socket.name}",
                   "to": f"{l.to_node.name}.{l.to_socket.name}"} for l in tree.links],
    }


def _material_users(mat):
    users = []
    for o in bpy.data.objects:
        if any(s.material == mat for s in o.material_slots):
            users.append(o.name)
    return users


def _group_users(grp):
    users = []
    for o in bpy.data.objects:
        for m in o.modifiers:
            if getattr(m, "node_group", None) == grp:
                users.append(f"{o.name}.{m.name}")
    return users


def _cmd_scene(args):
    detail = args.get("detail", "objects")
    if detail == "node_tree":
        target = args.get("target")
        mat = bpy.data.materials.get(target)
        if mat and mat.use_nodes:
            return {"data": {"kind": "material", "tree": _dump_tree(mat.node_tree)}}
        grp = bpy.data.node_groups.get(target)
        if grp:
            return {"data": {"kind": "node_group", "tree": _dump_tree(grp)}}
        return {"status": "error", "error": f"no material or node group named {target!r}"}
    if detail == "materials":
        mats = {m.name: {"use_nodes": m.use_nodes,
                         "users": _material_users(m)}
                for m in bpy.data.materials}
        groups = {g.name: {"type": g.type, "users": _group_users(g)}
                  for g in bpy.data.node_groups}
        return {"data": {"materials": mats, "node_groups": groups}}
    objs = {}
    for o in bpy.data.objects:
        objs[o.name] = {
            "type": o.type,
            "location": list(o.location),
            "rotation": list(o.rotation_euler),
            "scale": list(o.scale),
            "modifiers": [{"name": m.name, "type": m.type,
                           "node_group": getattr(getattr(m, "node_group", None),
                                                 "name", None)}
                          for m in o.modifiers],
            "material_slots": [s.name for s in o.material_slots],
            "visible": not o.hide_get(),
        }
    return {"data": {"objects": objs, "object_count": len(objs),
                     "scene": bpy.context.scene.name}}


# ============================================================= v6: status / ls

def _strips_of(sc):
    ed = sc.sequence_editor
    if ed is None:
        return []
    coll = ed.strips_all if hasattr(ed, "strips_all") else ed.sequences_all
    return list(coll)


def _cmd_status(args):
    """Everything an agent needs to know before touching the scene, in one call."""
    sc = _window_scene()
    r = sc.render
    im = r.image_settings
    vl = bpy.context.view_layer
    lights_on, lights_off = [], 0
    for o in sc.objects:
        if o.type != "LIGHT":
            continue
        if o.hide_render or o.data.energy <= 0:
            lights_off += 1
        else:
            lights_on.append({"name": o.name, "type": o.data.type,
                              "energy": round(o.data.energy, 4)})
    no_mat = []
    for o in sc.objects:
        if o.type in ("MESH", "CURVE", "SURFACE", "META", "FONT") and not o.hide_render:
            slots = [s.material for s in o.material_slots]
            if not slots or all(m is None for m in slots):
                no_mat.append(o.name)
    engine = r.engine
    samples = None
    try:
        if engine == "CYCLES":
            samples = sc.cycles.samples
        elif engine.startswith("BLENDER_EEVEE"):
            samples = sc.eevee.taa_render_samples
    except Exception:
        pass
    strips = []
    for s in sorted(_strips_of(sc), key=lambda s: (s.channel, s.frame_final_start))[:40]:
        e = {"name": s.name, "type": s.type, "channel": s.channel,
             "frames": [s.frame_final_start, s.frame_final_end]}
        if s.type == "IMAGE":
            e["dir"] = s.directory
            e["images"] = len(s.elements)
        strips.append(e)
    win = _first_window()
    editors = [a.type for a in win.screen.areas] if win else []
    ov = getattr(vl, "material_override", None)
    active = getattr(bpy.context, "active_object", None)
    data = {
        "file": bpy.data.filepath or "<unsaved>",
        "dirty": bool(bpy.data.is_dirty),
        "blender": bpy.app.version_string,
        "busy_rendering": _render_busy(),
        "render_owner": _render_owner(),
        "scene": sc.name,
        "scenes": [s.name for s in bpy.data.scenes],
        "camera": sc.camera.name if sc.camera else None,
        "cameras": [o.name for o in sc.objects if o.type == "CAMERA"][:40],
        "frame": sc.frame_current,
        "frame_range": [sc.frame_start, sc.frame_end],
        "fps": round(r.fps / (r.fps_base or 1), 3),
        "resolution": [r.resolution_x, r.resolution_y, r.resolution_percentage],
        "output_size": [round(r.resolution_x * r.resolution_percentage / 100),
                        round(r.resolution_y * r.resolution_percentage / 100)],
        "engine": engine,
        "samples": samples,
        "color": {"view": sc.view_settings.view_transform,
                  "look": sc.view_settings.look,
                  "exposure": sc.view_settings.exposure},
        "output": {"media_type": getattr(im, "media_type", None),
                   "format": im.file_format, "path": r.filepath},
        "material_override": ov.name if ov else None,
        "lights_on": lights_on,
        "lights_off_or_hidden": lights_off,
        "objects_without_material": no_mat[:40],
        "sequencer": {"use": r.use_sequencer, "strips": strips} if strips else None,
        "active_object": getattr(active, "name", None),
        "selected": len(getattr(bpy.context, "selected_objects", None) or []),
        "editors_open": editors,
    }
    data["since_load"] = {"user_edits": _state.get("user_since_load"),
                          "agent_real_changes": _state.get("agent_real_since_load"),
                          "open_without_flags": (not bpy.data.is_dirty)
                          or _unsaved_is_only_probes()}
    rj = _render_job_report()
    if rj:
        data["agent_render"] = rj
    if _state.get("open_error"):
        data["open_error"] = _state["open_error"]
    return {"data": data}


_SEQ_RE = re.compile(r"^(.*?)(\d+)(\.[A-Za-z0-9]+)$")
# only frame-per-file formats are grouped; Edit_v3.blend ... Edit_v8.blend are
# versions, not a sequence, and must stay visible as files
_SEQ_EXTS = {".png", ".jpg", ".jpeg", ".exr", ".tif", ".tiff", ".tga", ".bmp", ".webp",
             ".dpx", ".hdr", ".cin", ".jp2", ".sgi", ".rgb", ".vdb", ".obj", ".ply", ".abc"}


def _cmd_ls(args):
    """Read-only directory listing. Allowed: the open .blend's folder (and
    below) plus roots the gateway passes in args['roots']."""
    raw = args.get("path") or "//"
    if raw.startswith("//") and not bpy.data.filepath:
        return {"status": "error",
                "error": "the open file is unsaved, so '//' has no folder — open/save "
                         "the .blend, or pass an absolute path inside the gateway's "
                         "readable_roots"}
    path = os.path.realpath(bpy.path.abspath(raw))
    roots = []
    if bpy.data.filepath:
        roots.append(os.path.realpath(os.path.dirname(bpy.data.filepath)))
    for rt in args.get("roots") or []:
        if rt:
            roots.append(os.path.realpath(rt))
    ok = any(path == rt or path.startswith(rt.rstrip("\\/") + os.sep) for rt in roots)
    if not ok:
        return {"status": "error",
                "error": f"path outside allowed roots: {path} (allowed: {roots})"}
    if not os.path.isdir(path):
        return {"status": "error", "error": f"not a directory: {path}"}
    pattern = args.get("pattern")
    dirs, files = [], []
    try:
        names = sorted(os.listdir(path))
    except OSError as e:
        return {"status": "error", "error": f"cannot list {path}: {e}"}
    seqs = {}
    for n in names:
        full = os.path.join(path, n)
        if os.path.isdir(full):
            dirs.append(n)
            continue
        if pattern and not re.search(pattern, n):
            continue
        m = _SEQ_RE.match(n)
        if m and m.group(3).lower() in _SEQ_EXTS:
            key = (m.group(1), m.group(3).lower(), len(m.group(2)))
            seqs.setdefault(key, []).append((int(m.group(2)), n))
        files.append(n)
    sequences, singles = [], set(files)
    for (prefix, ext, width), items in seqs.items():
        if len(items) < 3:
            continue
        nums = sorted(i for i, _ in items)
        missing = (nums[-1] - nums[0] + 1) - len(nums)
        sequences.append({"pattern": f"{prefix}{'#' * width}{ext}", "count": len(nums),
                          "first": nums[0], "last": nums[-1], "missing": missing,
                          "first_file": min(items)[1]})
        for _, n in items:
            singles.discard(n)
    lim = int(args.get("limit") or 200)
    out_files = []
    for n in sorted(singles)[:lim]:
        try:
            st = os.stat(os.path.join(path, n))
            out_files.append({"name": n, "bytes": st.st_size,
                              "modified": time.strftime("%Y-%m-%d %H:%M",
                                                        time.localtime(st.st_mtime))})
        except OSError:
            out_files.append({"name": n})
    return {"data": {"path": path, "dirs": dirs[:lim], "sequences": sequences,
                     "files": out_files, "files_total": len(singles)}}


# ============================================================= v5: inspection

def _blender_state():
    sc = bpy.context.scene
    active = getattr(bpy.context, "active_object", None)
    if active is None:
        try:
            active = bpy.context.view_layer.objects.active
        except Exception:
            pass
    return {
        "blender_version": bpy.app.version_string,
        "headless": bpy.app.background,
        "scene": sc.name,
        "frame": sc.frame_current,
        "frame_start": sc.frame_start,
        "frame_end": sc.frame_end,
        "render_engine": sc.render.engine,
        "active_object": getattr(active, "name", None),
        "selected_objects": [o.name for o in (getattr(bpy.context, "selected_objects", None) or [])],
        "unit_system": sc.unit_settings.system,
    }


def _object_summary(o, with_mesh_stats=True):
    d = {
        "type": o.type,
        "location": [round(v, 4) for v in o.location],
        "rotation": [round(v, 4) for v in o.rotation_euler],
        "scale": [round(v, 4) for v in o.scale],
        "visible": not o.hide_get(),
        "modifiers": [{"name": m.name, "type": m.type,
                       "node_group": getattr(getattr(m, "node_group", None),
                                             "name", None)}
                      for m in o.modifiers],
        "material_slots": [getattr(s.material, "name", None)
                           for s in o.material_slots],
    }
    if o.type == "MESH" and o.data is not None and with_mesh_stats:
        try:
            d["verts"] = len(o.data.vertices)
            d["polys"] = len(o.data.polygons)
            d["mesh_attributes"] = [
                {"name": a.name, "domain": a.domain, "data_type": a.data_type}
                for a in o.data.attributes]
        except Exception:
            pass
    return d


def _modifier_input_values(mod):
    """Exposed inputs and their effective values. Blender <=4.x stores them as
    modifier id-properties; Blender 5.2 removed that (TypeError on write), so
    fall back to the node-group interface defaults."""
    ng = getattr(mod, "node_group", None)
    if ng is None:
        return {}
    out = {}
    try:
        items = ng.interface.items_tree
    except AttributeError:
        return {}
    for it in items:
        try:
            if getattr(it, "item_type", "SOCKET") != "SOCKET" or it.in_out != "INPUT":
                continue
        except AttributeError:
            continue
        val = None
        try:
            val = _scalar(mod[it.identifier])          # <= 4.x id-prop path
        except Exception:
            try:
                val = _scalar(it.default_value)        # 5.2 fallback
            except Exception:
                val = None
        out[it.name] = val
    return out


def _gn_named_attributes(ng):
    """Attributes read/written by the tree: name -> {mode, data_type, domain}"""
    out = {}
    for n in ng.nodes:
        bid = n.bl_idname
        try:
            if bid == "GeometryNodeStoreNamedAttribute":
                nm = None
                if "Name" in n.inputs:
                    nm = n.inputs["Name"].default_value
                out[nm or "?"] = {"mode": "write", "data_type": n.data_type,
                                  "domain": getattr(n, "domain", None),
                                  "value_linked": bool(n.inputs["Value"].is_linked)
                                  if "Value" in n.inputs else None}
            elif bid in ("GeometryNodeInputNamedAttribute", "GeometryNodeInputAttribute"):
                nm = getattr(n, "attribute_name", None)
                if not nm and "Name" in n.inputs:
                    nm = n.inputs["Name"].default_value
                if nm:
                    prev = out.get(nm, {})
                    prev.setdefault("mode", "read")
                    prev["data_type"] = getattr(n, "data_type", None)
                    out[nm] = prev
        except Exception:
            continue
    return out


def _gn_sim_zones(ng):
    zones = []
    for n in ng.nodes:
        if n.bl_idname == "GeometryNodeSimulationInput":
            out = getattr(n, "paired_output", None)
            z = {"input_node": n.name,
                 "output_node": getattr(out, "name", None),
                 "paired": out is not None,
                 "state_items": []}
            try:
                for it in out.state_items:
                    z["state_items"].append(
                        {"name": it.name,
                         "attribute_domain": getattr(it, "attribute_domain", None)})
            except Exception:
                pass
            zones.append(z)
    return zones


def _gn_type_histogram(ng, top=12):
    counts = {}
    for n in ng.nodes:
        if n.bl_idname == "NodeFrame":
            continue
        counts[n.bl_idname] = counts.get(n.bl_idname, 0) + 1
    items = sorted(counts.items(), key=lambda kv: -kv[1])[:top]
    return dict(items)


def _gn_diagnostics(ng, mod=None, extra=None):
    """Factual findings only — the agent interprets them."""
    diags = []
    notes = []
    # unpaired / dead zones
    for z in _gn_sim_zones(ng):
        if not z["paired"]:
            diags.append(f"simulation zone '{z['input_node']}' has no paired output")
        elif not z["state_items"]:
            notes.append(f"simulation zone '{z['input_node']}' carries no state items")
    # stores that write nothing
    for n in ng.nodes:
        if n.bl_idname == "GeometryNodeStoreNamedAttribute":
            try:
                v = n.inputs["Value"]
                if not v.is_linked and v.default_value is None:
                    diags.append(f"store '{n.name}' writes no value")
            except Exception:
                pass
    # modifier warnings (per Blender's own tree validation, best effort)
    if mod is not None:
        try:
            for w in mod.node_warnings:
                try:
                    diags.append(f"node warning: {w.node_name}: {w.warning_type}")
                except AttributeError:
                    diags.append(f"node warning: {w}")
        except Exception:
            pass
    if extra:
        diags.extend(extra)
    return {"problems": diags, "notes": notes}


def _gn_summary(mod, obj_name):
    ng = mod.node_group
    if ng is None:
        return None
    frames = [f.label or f.name for f in ng.nodes if f.bl_idname == "NodeFrame"]
    return {
        "object": obj_name,
        "modifier": mod.name,
        "group": ng.name,
        "node_count": len(ng.nodes),
        "link_count": len(ng.links),
        "interface_inputs": _modifier_input_values(mod),
        "sim_zones": _gn_sim_zones(ng),
        "named_attributes": _gn_named_attributes(ng),
        "node_types": _gn_type_histogram(ng),
        "frames": frames,
        "diagnostics": _gn_diagnostics(ng, mod),
    }


# ---- motion: how things move over frames, as numbers ---------------------

def _motion_stats(samples, still=0.3):
    """samples: [(frame, (x, y, z)) metres]. Speeds in mm per frame.
    pops: frames with a speed spike (well above the median and both neighbours);
    reversals: direction flips while moving (jitter if many); settle_frame:
    from here on the speed stays under `still` mm/frame (None: still moving)."""
    if len(samples) < 2:
        return {"samples": len(samples)}
    frames = [f for f, _ in samples]
    pos = [p for _, p in samples]
    vel, speed = [], []
    for (f0, a), (f1, b) in zip(samples, samples[1:]):
        gap = max(1, f1 - f0)
        v = tuple((b[i] - a[i]) * 1000.0 / gap for i in range(3))
        vel.append(v)
        speed.append(math.sqrt(sum(c * c for c in v)))
    med = sorted(speed)[len(speed) // 2]
    pops = []
    for i, sp in enumerate(speed):
        nb = [speed[j] for j in (i - 1, i + 1) if 0 <= j < len(speed)]
        if sp > max(3 * med, 2.0) and all(sp > 1.8 * x for x in nb):
            pops.append(frames[i + 1])
    rev = 0
    for v0, v1, s0, s1 in zip(vel, vel[1:], speed, speed[1:]):
        if s0 > still and s1 > still and sum(a * b for a, b in zip(v0, v1)) < 0:
            rev += 1
    moving = [i for i, sp in enumerate(speed) if sp >= still]
    if not moving:
        settle = frames[0]
    elif moving[-1] == len(speed) - 1:
        settle = None
    else:
        settle = frames[moving[-1] + 1]
    top = max(range(len(speed)), key=lambda i: speed[i])
    ext = [round((max(p[i] for p in pos) - min(p[i] for p in pos)) * 1000, 1) for i in range(3)]
    return {"frames": [frames[0], frames[-1]], "path_mm": round(sum(speed), 1),
            "extent_mm": ext,
            "max_speed": {"mm_per_frame": round(speed[top], 2), "frame": frames[top + 1]},
            "median_speed": round(med, 2), "end_speed": round(sum(speed[-3:]) / len(speed[-3:]), 2),
            "settle_frame": settle, "pops": pops, "reversals": rev,
            "speed_per_frame": [round(x, 1) for x in speed]}


def _keys_dump(obj_name, match=None, limit=60):
    ob = bpy.data.objects.get(obj_name)
    if ob is None:
        raise ValueError(f"no object named {obj_name!r}")
    rx = re.compile(match) if match else None
    out = []
    for _, fc in _action_fcurve_pairs(ob):
        if rx and not rx.search(fc.data_path):
            continue
        out.append({"path": fc.data_path, "index": fc.array_index,
                    "keys": [[round(k.co[0], 2), round(k.co[1], 4), k.interpolation]
                             for k in fc.keyframe_points]})
        if len(out) >= limit:
            break
    return out


def _cmd_motion(args):
    """args: targets ('Obj', 'Armature:Bone*@tail'), start, end, step,
    relative_to (object: positions in its space, scale ignored), positions,
    keys (object) + match (regex on data paths)."""
    sc = _window_scene()
    out = {}
    spec = args.get("targets")
    if spec:
        f0 = int(args.get("start") or sc.frame_start)
        f1 = int(args.get("end") or sc.frame_end)
        step = max(1, int(args.get("step") or 1))
        if (f1 - f0) // step > 2000:
            raise ValueError("too many frames (max 2000 samples)")
        rel = bpy.data.objects.get(args["relative_to"]) if args.get("relative_to") else None
        if args.get("relative_to") and rel is None:
            raise ValueError(f"no object named {args['relative_to']!r}")
        keep = sc.frame_current
        samples = {}
        try:
            for f in range(f0, f1 + 1, step):
                sc.frame_set(f)
                inv = None
                if rel is not None:
                    from mathutils import Matrix
                    t, r, _s = rel.matrix_world.decompose()
                    inv = (Matrix.Translation(t) @ r.to_matrix().to_4x4()).inverted()
                for lab, p in _target_points(spec).items():
                    q = inv @ p if inv is not None else p
                    samples.setdefault(lab, []).append((f, (q.x, q.y, q.z)))
        finally:
            sc.frame_set(keep)
        out["frames"] = {"start": f0, "end": f1, "step": step, "fps": _fps(sc),
                         "scene_end": sc.frame_end}
        out["space"] = f"{rel.name} (position + rotation)" if rel else "world"
        out["targets"] = {}
        for lab, sm in samples.items():
            st = _motion_stats(sm)
            if args.get("positions"):
                st["positions_mm"] = [[f] + [round(v * 1000, 1) for v in p] for f, p in sm]
            out["targets"][lab] = st
    if args.get("keys"):
        out["keys"] = _keys_dump(args["keys"], args.get("match"), int(args.get("key_limit") or 60))
    if not out:
        raise ValueError("motion needs targets and/or keys")
    return {"data": out}


def _cmd_inspect(args):
    if args.get("motion"):      # routed through inspect: works with older gateways
        return _cmd_motion(args["motion"])
    max_objects = int(args.get("max_objects", 60))
    with_mesh_stats = bool(args.get("mesh_stats", True))
    sc = bpy.context.scene
    objects = {}
    gn = []
    n_seen = 0
    for o in bpy.data.objects:
        n_seen += 1
        if len(objects) < max_objects:
            objects[o.name] = _object_summary(o, with_mesh_stats)
        for m in o.modifiers:
            if m.type == "NODES" and getattr(m, "node_group", None):
                gn.append(_gn_summary(m, o.name))
    data = {
        "blender": _blender_state(),
        "object_count": n_seen,
        "objects": objects,
        "gn_modifiers": [g for g in gn if g],
        "node_groups": [{"name": g.name, "type": g.type,
                         "users": _group_users(g)} for g in bpy.data.node_groups],
        "materials": [{"name": m.name, "users": _material_users(m)}
                      for m in bpy.data.materials],
        "truncated_objects": n_seen > max_objects,
    }
    return {"data": data}


def _cmd_inspect_and_shot(args):
    out = _cmd_inspect(args)
    if out.get("status") == "error":
        return out
    shot = _cmd_shot({**args, "mode": args.get("shot_mode", "viewport")})
    if shot.get("status") == "error":
        out["data"]["shot_error"] = shot.get("error")
        return out
    out["data"]["shot"] = shot.get("data", {})
    out["screenshot_b64"] = shot.get("screenshot_b64")
    return out


# ---- deep GN inspection ----

def _cmd_gn_inspect(args):
    target = args.get("group")
    ng = None
    mod = None
    obj = None
    if target:
        ng = bpy.data.node_groups.get(target)
        if ng is None or ng.type != "GEOMETRY":
            return {"status": "error",
                    "error": f"no geometry node group named {target!r}"}
    # find a modifier that uses it (for input values + warnings)
    for o in bpy.data.objects:
        for m in o.modifiers:
            if m.type == "NODES" and getattr(m, "node_group", None) == ng:
                mod, obj = m, o
                break
        if mod:
            break
    if ng is None:
        # default: active object's first GN modifier, else any
        cand = getattr(bpy.context, "active_object", None)
        if cand is None:
            try:
                cand = bpy.context.view_layer.objects.active
            except Exception:
                cand = None
        for o in ([cand] if cand else []) + list(bpy.data.objects):
            for m in o.modifiers:
                if m.type == "NODES" and getattr(m, "node_group", None) is not None:
                    mod, obj = m, o
                    break
            if mod:
                break
        if mod is None:
            return {"status": "error",
                    "error": "no geometry node group found in the scene"}
        ng = mod.node_group
    want_links = bool(args.get("links", True))
    link_cap = int(args.get("link_cap", 400))
    links = [{"from": f"{l.from_node.name}.{l.from_socket.name}",
              "to": f"{l.to_node.name}.{l.to_socket.name}"}
             for l in ng.links]
    nodes = []
    for n in ng.nodes:
        if n.bl_idname == "NodeFrame":
            continue
        parent = getattr(n.parent, "label", None) or getattr(n.parent, "name", None)
        nodes.append({
            "name": n.name,
            "type": n.bl_idname,
            "label": n.label or "",
            "location": [round(n.location.x), round(n.location.y)],
            "muted": bool(getattr(n, "mute", False)),
            "frame": parent,
            "inputs": [i.name for i in n.inputs],
            "outputs": [o.name for o in n.outputs],
        })
    data = {
        "group": ng.name,
        "used_by": f"{obj.name}.{mod.name}" if mod else None,
        "node_count": len(ng.nodes),
        "link_count": len(ng.links),
        "interface_inputs": _modifier_input_values(mod) if mod else {},
        "sim_zones": _gn_sim_zones(ng),
        "named_attributes": _gn_named_attributes(ng),
        "node_types": _gn_type_histogram(ng, top=30),
        "frames": [f.label or f.name for f in ng.nodes if f.bl_idname == "NodeFrame"],
        "nodes": nodes,
        "links": links[:link_cap] if want_links else [],
        "links_truncated": want_links and len(links) > link_cap,
        "diagnostics": _gn_diagnostics(ng, mod),
    }
    return {"data": data}


# ---- attribute statistics on evaluated geometry ----

def _attr_stats(attr):
    """Numeric facts about a mesh attribute. Works on original or evaluated meshes."""
    out = {"domain": attr.domain, "data_type": attr.data_type,
           "count": len(attr.data)}
    dt = attr.data_type
    try:
        if dt in ("INT", "BOOLEAN"):
            vals = [int(d.value) for d in attr.data]
            hist = {}
            for v in vals:
                hist[v] = hist.get(v, 0) + 1
            if len(hist) <= MAX_HISTOGRAM_BINS:
                out["histogram"] = {str(k): v for k, v in sorted(hist.items())}
            out["unique"] = len(hist)
            if vals:
                out["min"] = min(vals)
                out["max"] = max(vals)
        elif dt == "FLOAT":
            vals = [float(d.value) for d in attr.data]
            if vals:
                out["min"] = round(min(vals), 5)
                out["max"] = round(max(vals), 5)
                out["mean"] = round(sum(vals) / len(vals), 5)
                uniq = set(round(v, 3) for v in vals)
                out["unique_rounded"] = min(len(uniq), 9999)
        elif dt == "FLOAT_COLOR":
            cols = [list(d.color) for d in attr.data]
            if cols:
                out["min"] = [round(min(c[i] for c in cols), 4) for i in range(4)]
                out["max"] = [round(max(c[i] for c in cols), 4) for i in range(4)]
                out["mean"] = [round(sum(c[i] for c in cols) / len(cols), 4)
                               for i in range(4)]
        elif dt == "FLOAT_VECTOR":
            vs = [list(d.vector) for d in attr.data]
            if vs:
                out["min"] = [round(min(v[i] for v in vs), 4) for i in range(3)]
                out["max"] = [round(max(v[i] for v in vs), 4) for i in range(3)]
    except Exception as e:
        out["error"] = f"{type(e).__name__}: {e}"
    return out


def _mesh_summary(me):
    out = {"verts": len(me.vertices), "polys": len(me.polygons),
           "edges": len(me.edges)}
    try:
        zs = [v.co.z for v in me.vertices]
        out["z_min"] = round(min(zs), 3)
        out["z_max"] = round(max(zs), 3)
    except Exception:
        pass
    return out


def _pick_target_object(name=None):
    if name:
        ob = bpy.data.objects.get(name)
        if ob is None:
            return None, f"no object named {name!r}"
        return ob, None
    cand = getattr(bpy.context, "active_object", None)
    if cand is None:
        try:
            cand = bpy.context.view_layer.objects.active
        except Exception:
            cand = None
    if cand is not None:
        return cand, None
    for o in bpy.data.objects:
        for m in o.modifiers:
            if m.type == "NODES":
                return o, None
    for o in bpy.data.objects:
        if o.type == "MESH":
            return o, None
    return None, "no objects in the scene"


def _evaluated(ob):
    dg = bpy.context.evaluated_depsgraph_get()
    return ob.evaluated_get(dg)


def _read_frame_stats(ob, attr_names):
    """Evaluate ob at the CURRENT frame; return {attr: stats} + mesh summary."""
    ob_eval = _evaluated(ob)
    me = ob_eval.to_mesh()
    try:
        out = {"mesh": _mesh_summary(me), "attributes": {}, "missing": []}
        for nm in attr_names:
            a = me.attributes.get(nm)
            if a is None:
                out["missing"].append(nm)
            else:
                out["attributes"][nm] = _attr_stats(a)
        return out
    finally:
        ob_eval.to_mesh_clear()


def _cmd_gn_attributes(args):
    ob, err = _pick_target_object(args.get("object"))
    if ob is None:
        return {"status": "error", "error": err}
    attr_names = args.get("attributes") or None
    frames = args.get("frames")
    result = {}
    if frames:
        sc = bpy.context.scene
        stops = sorted(set(int(f) for f in frames))
        start = sc.frame_start
        for f in range(start, max(stops) + 1):
            sc.frame_set(f)
            if f in stops:
                # sequential walking keeps simulation-zone caches correct
                result[str(f)] = _read_frame_stats(ob, attr_names or _all_attr_names(ob))
    else:
        result["current"] = _read_frame_stats(ob, attr_names or _all_attr_names(ob))
    return {"data": {"object": ob.name, "frames": result}}


def _all_attr_names(ob):
    """Attribute names on the ORIGINAL mesh + those the GN tree writes."""
    names = []
    if ob.type == "MESH" and ob.data is not None:
        names = [a.name for a in ob.data.attributes]
    for m in ob.modifiers:
        ng = getattr(m, "node_group", None)
        if ng is not None:
            for nm, info in _gn_named_attributes(ng).items():
                if nm not in names and nm != "?":
                    names.append(nm)
    return names


# ---- GN editor capture (thin wrapper with GN-friendly defaults) ----

def _cmd_gn_screenshot(args):
    group = args.get("group")
    frame = args.get("frame")
    if frame is not None:
        bpy.context.scene.frame_set(int(frame))
    shot_args = {"mode": "editor", "editor": "geonodes", "target": group}
    return _cmd_shot(shot_args)


# ---- batch (read-only) ----

def _cmd_batch(args):
    requests = args.get("requests") or []
    if len(requests) > 20:
        return {"status": "error",
                "error": f"too many batched requests: {len(requests)} (max 20)"}
    results = []
    shots_b64 = []
    for i, r in enumerate(requests):
        cmd = (r or {}).get("cmd")
        rargs = (r or {}).get("args") or {}
        if cmd not in BATCH_SAFE:
            results.append({"index": i, "cmd": cmd, "status": "error",
                            "error": f"cmd {cmd!r} not allowed in batch "
                                     f"(allowed: {sorted(BATCH_SAFE)})"})
            continue
        try:
            resp = HANDLERS[cmd](rargs)
            entry = {"index": i, "cmd": cmd,
                     "status": resp.get("status", "ok"),
                     "result": resp.get("data", resp.get("error"))}
            if resp.get("screenshot_b64"):
                shots_b64.append({"label": f"{i}_{cmd}",
                                  "b64": resp["screenshot_b64"]})
        except Exception as e:
            entry = {"index": i, "cmd": cmd, "status": "error",
                     "error": f"{type(e).__name__}: {e}"}
        results.append(entry)
    resp = {"data": {"results": results}}
    if shots_b64:
        resp["screenshots_b64"] = shots_b64
    return resp


# ===================================================== exec with diagnostics

_TOKEN_RE = re.compile(r"[\"']([^\"']+)[\"']")


def _find_node_context(message):
    """If the exception message mentions a node (by name), attach that node's
    factual socket inventory so the agent can fix the call without a re-inspect."""
    tokens = _TOKEN_RE.findall(message) + re.findall(r"\b([A-Z][A-Za-z_0-9]*\.[0-9]{3})\b", message)
    for ng in bpy.data.node_groups:
        for tok in set(tokens):
            n = ng.nodes.get(tok)
            if n is not None:
                return {
                    "group": ng.name,
                    "node": n.name,
                    "node_type": n.bl_idname,
                    "available_inputs": [i.name for i in n.inputs],
                    "available_outputs": [o.name for o in n.outputs],
                }
            # prefix match: 'Switch' matching 'Switch.003'
            prefix = [x for x in ng.nodes if x.name.startswith(tok)]
            if len(prefix) == 1:
                n = prefix[0]
                return {
                    "group": ng.name,
                    "node": n.name,
                    "node_type": n.bl_idname,
                    "available_inputs": [i.name for i in n.inputs],
                    "available_outputs": [o.name for o in n.outputs],
                }
    return None


def _run_code(code):
    """Execute agent python with stdout capture. Returns (out_dict, None) on
    success or (None, error_dict) on failure — the error dict carries enough
    context to debug without another inspection round trip."""
    ns = {"__builtins__": __builtins__, "bpy": bpy, "agent": AGENT_HELPERS}
    buf = io.StringIO()
    try:
        with contextlib.redirect_stdout(buf):
            exec(code, ns)
    except Exception as e:
        tb = traceback.extract_tb(e.__traceback__)
        line_no, line_text = None, None
        for fr in reversed(tb):
            if fr.filename in ("<string>", "<module>"):
                line_no, line_text = fr.lineno, fr.line
                break
        if line_no is None and tb:
            line_no, line_text = tb[-1].lineno, tb[-1].line
        diag = {
            "error_type": type(e).__name__,
            "message": str(e),
            "line": line_no,
            "line_text": line_text,
            "traceback_tail": traceback.format_exception_only(type(e), e)[-1].strip(),
        }
        ctx = _find_node_context(str(e))
        if ctx:
            diag["node_context"] = ctx
        return None, diag
    out = {"executed": True, "stdout": buf.getvalue()[-20000:]}
    if "result" in ns:
        try:
            out["result"] = _scalar(ns["result"])
        except Exception:
            out["result"] = str(ns["result"])
    return out, None


def _undo_push(message):
    """Add an undo step so the user can Ctrl+Z an agent change in one go."""
    try:
        win = _first_window()
        if win is not None:
            with bpy.context.temp_override(window=win):
                bpy.ops.ed.undo_push(message=message[:60])
        else:
            bpy.ops.ed.undo_push(message=message[:60])
        return True
    except Exception:
        return False


def _maybe_snapshot(args):
    """Before the first agent change to a file with unsaved changes, save a
    copy (path chosen by the gateway). Once per opened file."""
    path = args.get("snapshot_path")
    if not path or not bpy.data.is_dirty:
        return None
    key = (bpy.data.filepath or "<unsaved>", _state["generation"])
    if key in _state["snapshotted"]:
        return None
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        bpy.ops.wm.save_as_mainfile(filepath=path, copy=True)
        _state["snapshotted"].add(key)
        _state["snapshots"].append({"path": path, "of": bpy.data.filepath or "<unsaved>",
                                    "ts": time.strftime("%Y-%m-%dT%H:%M:%S")})
        return path
    except Exception as e:
        return f"snapshot failed: {e}"


# ---- agent undo history --------------------------------------------------
# Blender has no API to read its undo stack, so every agent change leaves a
# marker in the data itself: scene["_agent_undo"] = "pre:<id>" in the undo step
# pushed before the code runs, "post:<id>" in the step after. Undo steps then
# carry the marker along, and `undo` walks Blender's undo (ed.undo) until the
# marker reads "pre:<id>" of the oldest change to take back. A step that leaves
# the marker unchanged is not the agent's: the user's own edit. The leading
# underscore hides the property from Blender's Custom Properties panel.

AGENT_UNDO_MAX = 32      # agent changes kept in the history
UNDO_STEPS_MIN = 80      # Blender undo steps needed for that (2 per agent change)
_MARK = "_agent_undo"


def _set_marker(value):
    for sc in bpy.data.scenes:
        try:
            sc[_MARK] = value
        except Exception:
            pass


def _get_marker():
    try:
        v = _window_scene().get(_MARK)
        return v if isinstance(v, str) else None
    except Exception:
        return None


def _ensure_undo_steps():
    """Preferences > System > Undo Steps: at least UNDO_STEPS_MIN (never lowered)."""
    try:
        ed = bpy.context.preferences.edit
        if ed.undo_steps < UNDO_STEPS_MIN:
            ed.undo_steps = UNDO_STEPS_MIN
        return ed.undo_steps
    except Exception:
        return None


def _begin_agent_change(why):
    cid = _state.get("cmd_id") or f"local-{int(time.time() * 1000)}"
    _ensure_undo_steps()
    hist = _state["history"]
    hist[:] = [e for e in hist if e["status"] == "done"]   # new change: redo branch is gone
    _set_marker(f"pre:{cid}")
    _undo_push(f"before agent: {why}")
    return cid


def _end_agent_change(cid, why, probe=False):
    _set_marker(f"post:{cid}")
    ok = _undo_push(f"agent: {why}")
    hist = _state["history"]
    hist.append({"id": cid, "why": why[:120], "ts": time.strftime("%Y-%m-%dT%H:%M:%S"),
                 "status": "done", "probe": bool(probe)})
    if not probe:
        _state["agent_real_since_load"] = True
    del hist[:-AGENT_UNDO_MAX]
    return ok


def _sync_history(hist, marker):
    """Match statuses to where Blender's undo actually is (the user may have
    pressed Ctrl+Z / Ctrl+Shift+Z themselves)."""
    if not marker or ":" not in marker:
        return
    kind, mid = marker.split(":", 1)
    ids = [e["id"] for e in hist]
    if mid not in ids:
        return
    i = ids.index(mid)
    for j, e in enumerate(hist):
        if j < i:
            e["status"] = "done"
        elif j == i:
            e["status"] = "done" if kind == "post" else "undone"
        else:
            e["status"] = "undone"


def _walk(goal, step, read, limit):
    """Step (undo or redo) until read() == goal. Returns (moved, user_steps, ok).
    user_steps counts steps that did not change the marker: the user's edits."""
    moved = user = 0
    cur = read()
    while cur != goal:
        if moved >= limit or not step():
            return moved, user, False
        moved += 1
        nxt = read()
        if nxt == cur:
            user += 1
        cur = nxt
    return moved, user, True


def _undo_targets(hist, action, n):
    """Entries to undo (newest n real changes, plus probes after them) or redo."""
    if action == "undo":
        done = [e for e in hist if e["status"] == "done"]
        picked, real = [], 0
        for e in reversed(done):
            if real >= n:
                break
            picked.insert(0, e)
            real += 0 if e.get("probe") else 1
        return picked
    undone = [e for e in hist if e["status"] == "undone"]
    picked, real = [], 0
    for e in undone:
        if real >= n:
            break
        picked.append(e)
        real += 0 if e.get("probe") else 1
    while len(picked) < len(undone) and undone[len(picked)].get("probe"):
        picked.append(undone[len(picked)])      # redo trailing probes with it
    return picked


def _undo_op(kind):
    op = bpy.ops.ed.undo if kind == "undo" else bpy.ops.ed.redo
    try:
        win = _first_window()
        if win is not None:
            with bpy.context.temp_override(window=win):
                if not op.poll():
                    return False
                return "FINISHED" in op()
        return "FINISHED" in op()
    except RuntimeError:
        return False


def _cmd_exec(args):
    code = args.get("code", "")
    why = (args.get("why") or "change").strip()
    snap = _maybe_snapshot(args)
    cid = _begin_agent_change(why)
    out, err = _run_code(code)
    if err is not None:
        resp = {"status": "error", "error": f"{err['error_type']}: {err['message']}",
                "diagnostics": err}
        if snap:
            resp["data"] = {"_session_extra": {"snapshot": snap}}
        return resp
    out["undo_step"] = _end_agent_change(cid, why, probe=args.get("probe"))
    if snap:
        out["_session_extra"] = {"snapshot": snap}
    return {"data": out}


# ================================================ run_and_verify (the core)

def _cmd_run_and_verify(args):
    code = args.get("code", "")
    frames = sorted(set(int(f) for f in (args.get("frames") or [])))
    attr_names = args.get("attributes") or []
    shot_frames = sorted(set(int(f) for f in (args.get("screenshots") or [])))
    shot_mode = args.get("shot_mode", "viewport")
    obj_name = args.get("object")

    out = {"action": {}, "frames": {}, "screenshots": {}, "checks": {}}

    # 1) before-state
    pre_objs = {o.name for o in bpy.data.objects}
    pre_groups = {g.name for g in bpy.data.node_groups}

    # 2) execute
    snap = _maybe_snapshot(args)
    if snap:
        out["_session_extra"] = {"snapshot": snap}
    why = (args.get("why") or "verify").strip()
    cid = _begin_agent_change(why)
    action, err = _run_code(code)
    if err is None:
        _end_agent_change(cid, why, probe=args.get("probe"))
    if err is not None:
        return {"status": "error",
                "error": f"{err['error_type']}: {err['message']}",
                "diagnostics": err}
    out["action"] = action

    # 3) scene diff — what the code created/removed
    post_objs = {o.name for o in bpy.data.objects}
    post_groups = {g.name for g in bpy.data.node_groups}
    out["action"]["created_objects"] = sorted(post_objs - pre_objs)
    out["action"]["removed_objects"] = sorted(pre_objs - post_objs)
    out["action"]["created_node_groups"] = sorted(post_groups - pre_groups)

    ob, err = _pick_target_object(obj_name)
    if ob is None:
        out["checks"]["attributes"] = "skipped: no target object"
        return {"data": out}

    # 4) sequential frame walk + attribute stats
    #    (sim zones need frame-by-frame evaluation; jumps give stale caches)
    if not attr_names:
        attr_names = _all_attr_names(ob)
    if frames:
        sc = bpy.context.scene
        stops = set(frames)
        start = sc.frame_start
        first_sig = last_sig = None
        for f in range(start, max(stops) + 1):
            sc.frame_set(f)
            if f in stops:
                stats = _read_frame_stats(ob, attr_names)
                out["frames"][str(f)] = stats
                sig = json.dumps(stats.get("attributes", {}), sort_keys=True)
                if first_sig is None:
                    first_sig = sig
                last_sig = sig
        out["checks"]["attributes_found"] = not any(
            out["frames"][str(f)].get("missing") for f in stops)
        out["checks"]["attributes_change_over_frames"] = (first_sig != last_sig)
    else:
        out["frames"]["current"] = _read_frame_stats(ob, attr_names)
        out["checks"]["attributes_found"] = not out["frames"]["current"].get("missing")

    # 5) screenshots (after the walk, revisit each requested frame)
    sc = bpy.context.scene
    shots_b64 = []
    for f in shot_frames:
        sc.frame_set(f)
        shot = {}
        for attempt in range(2):  # first capture after a heavy build can hiccup
            shot = _cmd_shot({"mode": shot_mode})
            if shot.get("status") == "ok" and shot.get("screenshot_b64"):
                break
            time.sleep(0.7)
        if shot.get("status") == "ok" and shot.get("screenshot_b64"):
            shots_b64.append({"label": f"f{f}", "b64": shot["screenshot_b64"]})
        else:
            out["screenshots"][f"f{f}"] = {"error": shot.get("error", "capture failed")}
    out["checks"]["screenshots_captured"] = len(shots_b64)

    resp = {"data": out}
    if shots_b64:
        resp["screenshots_b64"] = shots_b64
    return resp


# ---- undo ----

def _undo_listing():
    hist = _state["history"]
    try:
        steps = bpy.context.preferences.edit.undo_steps
    except Exception:
        steps = None
    return {"history": [dict(e) for e in reversed(hist)],       # newest first
            "can_undo": len([e for e in hist if e["status"] == "done" and not e.get("probe")]),
            "can_redo": len([e for e in hist if e["status"] == "undone" and not e.get("probe")]),
            "marker": _get_marker(), "blender_undo_steps": steps,
            "agent_undo_max": AGENT_UNDO_MAX, "snapshots": list(_state["snapshots"]),
            "note": "history covers agent changes since this file was opened or the "
                    "add-on (re)loaded; each one uses 2 of Blender's undo steps"}


def _cmd_undo(args):
    """Agent undo/redo by change. args: action undo|redo|list, steps (agent
    changes, 1-32), force (also take back the user's own steps in between),
    raw (old behaviour: N plain Blender undo steps)."""
    if (args.get("action") or "undo") != "list":
        _state["agent_real_since_load"] = True     # undoing may drop a saved state
    if args.get("raw"):
        steps = max(1, min(int(args.get("steps", 1)), 32))
        done = sum(1 for _ in range(steps) if _undo_op("undo"))
        return {"data": {"undone_blender_steps": done}}
    action = args.get("action") or "undo"
    hist = _state["history"]
    _sync_history(hist, _get_marker())
    if action == "list":
        return {"data": _undo_listing()}
    if action not in ("undo", "redo"):
        return {"status": "error", "error": f"unknown undo action {action!r}"}
    mode = getattr(bpy.context, "mode", "OBJECT")
    if mode not in ("OBJECT", "POSE"):
        return {"status": "error",
                "error": f"Blender is in {mode} mode, which has its own undo; ask the user "
                         "to switch to Object or Pose mode first"}
    n = max(1, min(int(args.get("steps", 1)), AGENT_UNDO_MAX))
    targets = _undo_targets(hist, action, n)
    if not targets:
        return {"status": "error", "error": f"nothing to {action}",
                "data": _undo_listing()}
    goal = f"pre:{targets[0]['id']}" if action == "undo" else f"post:{targets[-1]['id']}"
    back = "redo" if action == "undo" else "undo"
    limit = (_ensure_undo_steps() or 32) + 4
    moved, user, ok = _walk(goal, lambda: _undo_op(action), _get_marker, limit)
    if not ok or (user and not args.get("force")):
        restored = all(_undo_op(back) for _ in range(moved))
        if not ok:
            if action == "redo":        # the user changed something: redo branch gone
                hist[:] = [e for e in hist if e["status"] == "done"]
            reason = (f"{targets[0]['id']} is no longer in Blender's undo history "
                      f"(file reopened, add-on reloaded, or more than {limit} steps back)"
                      if action == "undo" else
                      "redo is no longer possible (something changed after the undo)")
        else:
            reason = (f"this would also {action} {user} step(s) of the user's own edits "
                      "made in between; nothing changed. Pass force to do it anyway")
        return {"status": "error", "error": reason,
                "data": {"blender_steps_tried": moved, "restored": restored,
                         "user_steps": user}}
    for e in targets:
        e["status"] = "undone" if action == "undo" else "done"
    listing = _undo_listing()
    return {"data": {"action": action,
                     "changes": [{"id": e["id"], "why": e["why"], "probe": e.get("probe", False)}
                                 for e in targets],
                     "user_steps": user, "blender_steps": moved,
                     "can_undo": listing["can_undo"], "can_redo": listing["can_redo"]}}


# ---- captures ----

def _first_window():
    wins = bpy.context.window_manager.windows
    return wins[0] if wins else None


# Screenshots are downscaled before sending: full-res window grabs are
# ~1 MB and dominate remote latency. 0 = send full resolution.
SHOT_MAX_WIDTH_DEFAULT = 1280
_shot_max_width = [SHOT_MAX_WIDTH_DEFAULT]


def _downscale_png(path, max_w):
    """Shrink the PNG at path in place to max_w wide (aspect kept).
    Best effort: any failure leaves the original file untouched."""
    img = None
    try:
        img = bpy.data.images.load(path, check_existing=False)
        w, h = img.size
        if w <= max_w or w == 0:
            return
        img.scale(max_w, max(1, round(h * max_w / w)))
        img.filepath_raw = path
        img.file_format = "PNG"
        img.save()
    except Exception as e:
        print(f"[agent-bridge] downscale skipped: {e}")
    finally:
        if img is not None:
            try:
                bpy.data.images.remove(img)
            except Exception:
                pass


def _png_b64(path):
    max_w = _shot_max_width[0]
    if max_w and max_w > 0:
        _downscale_png(path, max_w)
    with open(path, "rb") as f:
        data = f.read()
    os.remove(path)
    return base64.b64encode(data).decode()


_shot_counter = [0]


def _screen_shot_filepath():
    _shot_counter[0] += 1
    path = os.path.join(tempfile.gettempdir(),
                       f"agent_shot_{os.getpid()}_{_shot_counter[0]}.png")
    win = _first_window()
    if win:
        with bpy.context.temp_override(window=win):
            bpy.ops.screen.screenshot(filepath=path)
    else:
        bpy.ops.screen.screenshot(filepath=path)
    return path


def _capture_is_black(path):
    """True if a screen capture is (almost) entirely black: Blender returns that
    when the window is minimised or the screen is locked."""
    img = None
    try:
        import numpy as np
        img = bpy.data.images.load(path, check_existing=False)
        w, h = img.size
        px = np.empty(w * h * 4, dtype=np.float32)
        img.pixels.foreach_get(px)
        return float(px.reshape(-1, 4)[:, :3].max()) < 0.02
    except Exception:
        return False
    finally:
        if img is not None:
            try:
                bpy.data.images.remove(img)
            except Exception:
                pass


BLACK_CAPTURE_ERROR = ("the screen capture came back black: Blender's window is probably "
                       "minimised or the screen is locked. Use `strips` for the sequencer "
                       "layout, `audio` for sound, or `shot --mode render` for pictures.")


class BlackCapture(RuntimeError):
    pass


def _checked_capture():
    path = _screen_shot_filepath()
    if _capture_is_black(path):
        try:
            os.remove(path)
        except OSError:
            pass
        raise BlackCapture(BLACK_CAPTURE_ERROR)
    return path


def _is_maximized(win):
    """The window already shows one maximised area (Ctrl+Space): toggling
    would un-maximise it, so captures use it as it is."""
    scr = win.screen
    return bool(getattr(scr, "show_fullscreen", False)) or scr.name.endswith("-nonnormal")


def _full_area_toggle(win, area):
    """Toggle maximize for `area`; returns the (possibly new) fullscreen area."""
    region = next((r for r in area.regions if r.type == "WINDOW"), None)
    with bpy.context.temp_override(window=win, screen=win.screen,
                                   area=area, region=region):
        bpy.ops.screen.screen_full_area(use_hide_panels=False)
    for a in win.screen.areas:
        if a.width == win.screen.areas[0].width and a.height == win.screen.areas[0].height:
            return a  # rough heuristic; toggling back just needs window context


# non-node editors the agent can capture: name -> (area.type, view-all operator)
OTHER_EDITORS = {
    "sequencer": ("SEQUENCE_EDITOR", "sequencer.view_all"),
    "graph": ("GRAPH_EDITOR", "graph.view_all"),
    "dopesheet": ("DOPESHEET_EDITOR", "action.view_all"),
    "timeline": ("DOPESHEET_EDITOR", "action.view_all"),
    "image": ("IMAGE_EDITOR", None),
    "outliner": ("OUTLINER", None),
    "properties": ("PROPERTIES", None),
    "view3d": ("VIEW_3D", None),
    "text": ("TEXT_EDITOR", None),
}


def _find_editor(editor):
    win = _first_window()
    if win is None:
        return None
    if editor in OTHER_EDITORS:
        atype = OTHER_EDITORS[editor][0]
        cands = [a for a in win.screen.areas if a.type == atype]
        if editor == "timeline":
            tl = [a for a in cands if getattr(a.spaces.active, "mode", "") == "TIMELINE"
                  or getattr(a, "ui_type", "") == "TIMELINE"]
            cands = tl or cands
        if editor == "sequencer":   # prefer the timeline view over the preview
            seq = [a for a in cands if getattr(a.spaces.active, "view_type", "") != "PREVIEW"]
            cands = seq or cands
        if not cands:
            return None
        area = max(cands, key=lambda a: a.width * a.height)
        return win, area, area.spaces.active
    want = TREE_TYPES.get(editor)
    for area in win.screen.areas:
        if area.type != "NODE_EDITOR":
            continue
        sp = area.spaces.active
        if want is None or sp.tree_type == want:
            return win, area, sp
    return None


# area.ui_type that turns any area into the editor the agent asked for
EDITOR_UI_TYPES = {
    "shader": "ShaderNodeTree",
    "geonodes": "GeometryNodeTree",
    "compositor": "CompositorNodeTree",
    "sequencer": "SEQUENCE_EDITOR",
    "graph": "FCURVES",
    "dopesheet": "DOPESHEET",
    "timeline": "TIMELINE",
    "image": "IMAGE_EDITOR",
    "outliner": "OUTLINER",
    "properties": "PROPERTIES",
    "view3d": "VIEW_3D",
    "text": "TEXT_EDITOR",
}


def _open_editor(editor):
    """No such editor in the layout: temporarily turn the largest area into it.
    Returns (win, area, space, old_ui_type); the caller restores old_ui_type.
    Blender keeps the area's previous space data, so switching back restores
    the user's view exactly (3D view angle, zoom, etc.)."""
    ui_type = EDITOR_UI_TYPES.get(editor)
    win = _first_window()
    if ui_type is None or win is None or not win.screen.areas:
        return None
    area = max(win.screen.areas, key=lambda a: a.width * a.height)
    old = area.ui_type
    area.ui_type = ui_type
    # no redraw here: the switched area is set up only by the event loop or by
    # the maximise that follows; drawing it before that can crash Blender
    return win, area, area.spaces.active, old


def _restore_editor(area, old_ui_type):
    try:
        area.ui_type = old_ui_type
    except Exception:
        pass


def _view_all_other(win, area, op_path):
    if not op_path:
        return
    region = next((r for r in area.regions if r.type == "WINDOW"), None)
    mod, name = op_path.split(".")
    try:
        with bpy.context.temp_override(window=win, screen=win.screen,
                                       area=area, region=region):
            getattr(getattr(bpy.ops, mod), name)()
    except Exception:
        pass


def _safe_set(obj, attr, value):
    try:
        setattr(obj, attr, value)
        return True
    except (AttributeError, TypeError, RuntimeError):
        return False


def _activate_object(obj):
    for o in (getattr(bpy.context, "selected_objects", None) or []):
        o.select_set(False)
    obj.select_set(True)
    bpy.context.view_layer.objects.active = obj


def _pin_target(sp, editor, target):
    """Show a specific material / node group in the editor space.
    Blender renamed/removed pin attributes across versions (5.2 has no
    SpaceNodeEditor.use_pin), so every space attribute is best-effort and the
    fallback drives the editor through the active object, which unpinned
    node editors follow."""
    if editor == "shader":
        mat = bpy.data.materials.get(target)
        if mat is None:
            raise ValueError(f"no material named {target!r}")
        _safe_set(sp, "shader_type", "OBJECT")
        # direct pin (works on Blender <= 4.x)
        if _safe_set(sp, "use_pin", True) and _safe_set(sp, "id", mat):
            return
        # fallback: unpinned shader editor follows the active object's material
        for o in bpy.data.objects:
            if any(s.material == mat for s in o.material_slots):
                _activate_object(o)
                _safe_set(o, "active_material", mat)
                return
        raise ValueError(f"material {target!r} is not used by any object")
    elif editor == "geonodes":
        grp = bpy.data.node_groups.get(target)
        if grp is None or grp.type != "GEOMETRY":
            raise ValueError(f"no geometry node group named {target!r}")
        _safe_set(sp, "geometry_nodes_type", "MODIFIER")
        # direct pin (works on some versions)
        if _safe_set(sp, "pin", True) and _safe_set(sp, "node_tree", grp):
            return
        # fallback: modifier-context editor follows the active object
        for o in bpy.data.objects:
            for m in o.modifiers:
                if getattr(m, "node_group", None) == grp:
                    _activate_object(o)
                    _safe_set(o.modifiers, "active", m)   # the editor shows the active modifier
                    return
        raise ValueError(f"node group {target!r} is not used by any modifier")
    else:
        raise ValueError("target pinning is supported for shader and geonodes")


def _unpin(sp):
    try:
        sp.use_pin = False
    except Exception:
        pass
    try:
        sp.pin = False
    except Exception:
        pass


def _maximized_area(win, atype):
    """After screen_full_area the window shows a temporary screen whose one big
    area is the maximised editor; redraw so its region has its new size."""
    try:
        with bpy.context.temp_override(window=win, screen=win.screen):
            bpy.ops.wm.redraw_timer(type="DRAW_WIN_SWAP", iterations=1)
    except Exception:
        pass
    cands = [a for a in win.screen.areas if a.type == atype]
    return max(cands, key=lambda a: a.width * a.height) if cands else None


def _ensure_edit_tree(sp, tree):
    """A maximised node editor has no edit tree until Blender's event loop
    refreshes it, so zoom operators (view all / selected) fail in it. Setting
    the tree starts editing it at once. True when the space was pinned here
    (the caller unpins it)."""
    if tree is None or getattr(sp, "edit_tree", None) is not None:
        return False
    try:
        sp.pin = True
        sp.node_tree = tree
        return True
    except Exception:
        return False


def _view_all(win, area):
    region = next((r for r in area.regions if r.type == "WINDOW"), None)
    with bpy.context.temp_override(window=win, screen=win.screen,
                                   area=area, region=region):
        bpy.ops.node.view_all()


# modal operators that keep pointers into editors / screens while the user
# drags, pans, box-selects ...: changing an editor or screen under one of them
# crashes Blender (seen: view2d.pan after an area changed type)
_INTERACTIVE_OPS = ("view2d", "view3d", "transform", "node", "screen", "ui", "outliner",
                    "graph", "action", "sequencer", "image", "anim", "marker", "clip",
                    "text", "object", "mesh", "curve", "armature", "pose", "sculpt",
                    "paint", "gpencil", "grease_pencil", "uv")
NODE_EDITORS = ("shader", "geonodes", "compositor")


def _user_interacting(win=None):
    """The idname of a modal operator the user is running (in any window), or None."""
    try:
        ops = [op for w in bpy.context.window_manager.windows for op in w.modal_operators]
    except Exception:
        return None
    for op in ops:
        idn = str(getattr(op, "bl_idname", "") or "")
        low = idn.lower()
        if "blenderkit" in low:          # add-on widgets that stay modal
            continue
        mod = low.split("_ot_")[0] if "_ot_" in low else low.split(".")[0]
        if mod in _INTERACTIVE_OPS:
            return idn
    return None


def _interacting_error(busy):
    return {"status": "error",
            "error": (f"the user is in the middle of an interaction in Blender ({busy}); "
                      "changing editors under it can crash Blender. Try again in a few "
                      "seconds.")}


def _cmd_shot_editor(args):
    if bpy.app.background:
        return {"status": "error",
                "error": "no editors in background mode — use mode 'render'"}
    editor = args.get("editor", "shader")
    target = args.get("target")
    win = _first_window()
    busy = _user_interacting(win) if win is not None else None
    if busy:
        return _interacting_error(busy)
    found = _find_editor(editor)
    if found is not None and editor in NODE_EDITORS:
        return _shot_node_in_place(args, editor, target, *found)
    if found is None:
        # bringing the editor on screen changes the user's layout: that is
        # done in separate layout steps (one screen change each, Blender sets
        # the layout up in between), never here in the same moment as a draw
        kind = win.screen.areas[0].ui_type if win is not None and _is_maximized(win) else None
        return {"status": "error",
                "error": (f"needs_layout: no {editor} editor on screen"
                          + (f" (the user maximised {kind}, Ctrl+Space)" if kind else "")
                          + ". The client brings it up safely: shot ... --maximize "
                            "(done automatically by client.py 0.10+)")}
    return _shot_editor_in_layout(args, editor, target)


# ---- layout steps: bring an editor up maximised, put the user's layout back --
# One screen change per call and no drawing: Blender's event loop sets the new
# layout up before the next command draws or captures it (drawing a layout in
# the same moment it changed crashed Blender). The client repeats a step until
# it reports "ready" (maximize) or "done" (restore).

_LAYOUT = {"user_max": None, "we_max": False, "switched": None}


def _layout_step(args):
    if bpy.app.background:
        return {"status": "error", "error": "no editors in background mode"}
    win = _first_window()
    if win is None:
        return {"status": "error", "error": "no Blender window"}
    busy = _user_interacting()
    if busy:
        return _interacting_error(busy)
    action = args.get("layout")
    scr = win.screen

    def out(state, did):
        return {"data": {"layout": action, "state": state, "did": did,
                         "saved": {k: v for k, v in _LAYOUT.items() if v}}}

    if action == "maximize":
        editor = args.get("editor") or "geonodes"
        want = EDITOR_UI_TYPES.get(editor)
        if want is None:
            return {"status": "error", "error": f"unknown editor {editor!r}"}
        if _is_maximized(win):
            area = scr.areas[0]
            if area.ui_type == want:
                return out("ready", f"{editor} is maximised")
            if not _LAYOUT["we_max"] and _LAYOUT["user_max"] is None:
                _LAYOUT["user_max"] = area.ui_type      # the user's own Ctrl+Space
            _LAYOUT["we_max"] = False
            kind = area.ui_type          # read before the toggle swaps the area's data
            _full_area_toggle(win, area)
            return out("step", f"left the maximised {kind} view")
        found = _find_editor(editor)
        if found is None:
            area = max(scr.areas, key=lambda a: a.width * a.height)
            idx = next(i for i, a in enumerate(scr.areas) if a == area)
            _LAYOUT["switched"] = {"screen": scr.name, "index": idx,
                                   "old": area.ui_type, "new": want}
            old = area.ui_type
            area.ui_type = want
            return out("step", f"switched the largest area ({old}) to {editor}")
        _full_area_toggle(win, found[1])
        _LAYOUT["we_max"] = True
        return out("step", f"maximised the {editor} editor")

    if action == "restore":
        if _is_maximized(win) and _LAYOUT["we_max"]:
            _LAYOUT["we_max"] = False
            _full_area_toggle(win, scr.areas[0])
            return out("step", "left the maximised view")
        sw = _LAYOUT["switched"]
        if sw:
            _LAYOUT["switched"] = None
            if (not _is_maximized(win) and scr.name == sw["screen"]
                    and sw["index"] < len(scr.areas)
                    and scr.areas[sw["index"]].ui_type == sw["new"]):
                scr.areas[sw["index"]].ui_type = sw["old"]
                return out("step", f"switched the area back to {sw['old']}")
        um = _LAYOUT["user_max"]
        if um:
            _LAYOUT["user_max"] = None
            if not _is_maximized(win):
                cands = [a for a in scr.areas if a.ui_type == um]
                if cands:
                    _full_area_toggle(win, max(cands, key=lambda a: a.width * a.height))
                    return out("step", f"maximised the user's {um} again")
        return out("done", "the user's layout is back")

    return {"status": "error", "error": f"unknown layout step {action!r} (maximize | restore)"}


def _capture_area(win, area):
    """(PNG of one area as it is on screen, (x, y) of its bottom-left corner
    in the window). Redraw first."""
    _shot_counter[0] += 1
    path = os.path.join(tempfile.gettempdir(),
                        f"agent_shot_{os.getpid()}_{_shot_counter[0]}.png")
    try:
        with bpy.context.temp_override(window=win, screen=win.screen, area=area):
            bpy.ops.screen.screenshot_area(filepath=path)
    except Exception:
        return _checked_capture(), (0, 0)        # whole window instead
    if _capture_is_black(path):
        try:
            os.remove(path)
        except OSError:
            pass
        raise BlackCapture(BLACK_CAPTURE_ERROR)
    return path, (area.x, area.y)


def _shot_node_in_place(args, editor, target, win, area, sp):
    """A node editor captured where it is in the user's layout: no
    maximising, no switching editors. The tree is pinned for the capture
    when --target names another one, then the editor follows what it
    followed before. Only this area is captured."""
    tree = None
    if target:
        tree = bpy.data.node_groups.get(target) or getattr(
            bpy.data.materials.get(target), "node_tree", None)
        if tree is None:
            return {"status": "error", "error": f"no node group or material named {target!r}"}
    old_tree = getattr(sp, "node_tree", None)
    was_pinned = bool(getattr(sp, "pin", False))
    pinned = False
    try:
        if tree is not None and getattr(sp, "edit_tree", None) != tree:
            sp.pin = True
            sp.node_tree = tree
            pinned = True
        tree = getattr(sp, "edit_tree", None) or tree
        if tree is None:
            return {"status": "error",
                    "error": "the node editor shows no node tree: pass --target NAME"}
        detail, tiles = [], None
        with _NoSmoothView():
            try:
                _view_all(win, area)
                fit = True
            except Exception as e:
                fit = f"zoom to fit failed: {e}"
            _redraw_window(win)
            path, _ = _capture_area(win, area)
            if args.get("tiles") or args.get("zoom"):
                detail, tiles = _node_detail_shots(
                    win, area, args, target, tree, capture=lambda: _capture_area(win, area))
        data = {"mode": "editor", "editor": editor, "target": target, "fit": fit,
                "captured": "the node editor area in the user's layout"}
        if tiles is not None:
            data["tiles"] = tiles
        res = {"data": data, "screenshot_b64": _png_b64(path)}
        if detail:
            res["screenshots_b64"] = detail
        return res
    finally:
        if pinned:
            try:
                if was_pinned and old_tree is not None:
                    sp.node_tree = old_tree
                else:
                    sp.pin = False       # follows the active object / material again
            except Exception:
                pass


def _shot_editor_in_layout(args, editor, target):
    found = _find_editor(editor)
    opened = None  # (area, old ui_type) when we switched an area ourselves
    if found is None and args.get("open", True):
        o = _open_editor(editor)
        if o is not None:
            found = o[:3]
            opened = (o[1], o[3])
    if found is None:
        return {"status": "error",
                "error": (f"no {editor} editor open — open a {'Shader' if editor == 'shader' else editor} "
                          "editor once in this layout (or use mode 'window' to capture "
                          "the whole Blender window as-is)")}
    try:
        res = _shot_found_editor(args, editor, target, *found)
    finally:
        if opened:
            _restore_editor(*opened)
    if opened and isinstance(res.get("data"), dict):
        res["data"]["opened"] = f"{opened[1]} -> {editor}, restored"
    return res


def _shot_found_editor(args, editor, target, win, area, sp):
    if editor in OTHER_EDITORS:
        with _NoSmoothView():
            if args.get("fit", True):
                _view_all_other(win, area, OTHER_EDITORS[editor][1])
            already = _is_maximized(win)
            fs_area = None if already else _full_area_toggle(win, area)
            try:
                big = _maximized_area(win, area.type)
                if big is not None and args.get("fit", True):
                    _view_all_other(win, big, OTHER_EDITORS[editor][1])
                _redraw_window(win)
                path = _checked_capture()
            finally:
                if not already:
                    try:
                        _full_area_toggle(win, fs_area or area)
                    except Exception:
                        pass
        return {"data": {"mode": "editor", "editor": editor},
                "screenshot_b64": _png_b64(path)}
    old_tree = getattr(sp, "node_tree", None)
    was_pinned = bool(getattr(sp, "use_pin", False) or getattr(sp, "pin", False))
    try:
        if target:
            _pin_target(sp, editor, target)
        tree = getattr(sp, "edit_tree", None)
        if tree is None and target:
            tree = bpy.data.node_groups.get(target) or getattr(
                bpy.data.materials.get(target), "node_tree", None)
        detail, tiles, fit = [], None, None
        # smooth view animates zoom-to-fit over a timer: without this the
        # capture is taken before the view has moved (a tiny, unreadable graph)
        with _NoSmoothView():
            try:
                _view_all(win, area)
            except Exception:
                pass
            already = _is_maximized(win)
            fs_area = None if already else _full_area_toggle(win, area)
            big = None
            pinned_big = False
            try:
                big = _maximized_area(win, area.type) or area
                pinned_big = _ensure_edit_tree(big.spaces.active, tree)
                try:  # fit at the maximised size so the graph fills the shot
                    _view_all(win, big)
                    fit = True
                except Exception as e:
                    fit = f"zoom to fit failed: {e}"
                _redraw_window(win)
                path = _checked_capture()
                if args.get("tiles") or args.get("zoom"):
                    detail, tiles = _node_detail_shots(win, big, args, target, tree)
            finally:
                if pinned_big:
                    _unpin(big.spaces.active)
                if not already:
                    try:
                        _full_area_toggle(win, fs_area or area)  # restore layout
                    except Exception:
                        pass
        data = {"mode": "editor", "editor": editor, "target": target, "fit": fit}
        if tiles is not None:
            data["tiles"] = tiles
        res = {"data": data, "screenshot_b64": _png_b64(path)}
        if detail:
            res["screenshots_b64"] = detail
        return res
    finally:
        try:
            if not was_pinned:
                _unpin(sp)
            elif old_tree is not None and editor == "geonodes":
                sp.node_tree = old_tree
        except Exception:
            pass


def _cmd_shot_window(args):
    if bpy.app.background:
        return {"status": "error",
                "error": "no window in background mode — use mode 'render'"}
    path = _checked_capture()
    return {"data": {"mode": "window"},
            "screenshot_b64": _png_b64(path)}


def _shot_viewport_single():
    path = _screen_shot_filepath()
    return path


def _shot_viewport_4pack():
    """Capture Top/Front/Right/Perspective, stitch 2x2 with numpy."""
    import numpy as np
    win = _first_window()
    area = next((a for a in win.screen.areas if a.type == "VIEW_3D"), None)
    if area is None:
        raise ValueError("no 3D viewport open")
    sp = area.spaces.active
    rv3d = sp.region_3d
    saved_rot = rv3d.view_rotation.copy()
    saved_dist = rv3d.view_distance
    from mathutils import Quaternion
    views = {
        "TOP": Quaternion((0.7071, 0.7071, 0.0, 0.0)),
        "FRONT": Quaternion((1.0, 0.0, 0.0, 0.0)),
        "RIGHT": Quaternion((0.7071, 0.0, 0.7071, 0.0)),
        "PERSP": saved_rot,
    }
    paths = []
    try:
        for name, q in views.items():
            rv3d.view_rotation = q
            paths.append(_shot_viewport_single())
        arrays = []
        for p in paths:
            img = bpy.data.images.load(p)
            w, h = img.size
            if w > 1920:  # downscale so the stitched 2x2 stays a sane size
                img.scale(w // 2, h // 2)
                w, h = img.size
            arr = np.asarray(img.pixels[:], dtype=np.float32).reshape(h, w, 4)
            arrays.append(arr)
            bpy.data.images.remove(img)
            os.remove(p)
        top = np.hstack([arrays[0], arrays[1]])
        bot = np.hstack([arrays[2], arrays[3]])
        full = np.vstack([top, bot])
        H, W = full.shape[:2]
        out_img = bpy.data.images.new("agent_4pack", W, H, alpha=True)
        try:
            out_img.pixels[:] = full.ravel()  # numpy fast path
        except Exception:
            out_img.pixels[:] = full.ravel().tolist()
        out_path = os.path.join(tempfile.gettempdir(), f"agent_4pack_{os.getpid()}.png")
        out_img.filepath_raw = out_path
        out_img.file_format = "PNG"
        out_img.save()
        bpy.data.images.remove(out_img)
        return out_path
    finally:
        try:
            rv3d.view_rotation = saved_rot
            rv3d.view_distance = saved_dist
        except Exception:
            pass


def _cmd_shot_viewport(args):
    if bpy.app.background:
        return {"status": "error",
                "error": "no viewport in background mode — use mode 'render'"}
    if args.get("views") == "4pack":
        try:
            path = _shot_viewport_4pack()
            data = {"mode": "viewport", "views": "4pack"}
        except Exception as e:  # stitch failed — fall back to a single view
            path = _shot_viewport_single()
            data = {"mode": "viewport", "views": "single",
                    "note": f"4pack unavailable ({e}); captured single view"}
    else:
        path = _shot_viewport_single()
        data = {"mode": "viewport", "views": "single"}
    return {"data": data, "screenshot_b64": _png_b64(path)}


def _cmd_shot_opengl(args):
    if bpy.app.background:
        return {"status": "error",
                "error": "no viewport render in background mode — use mode 'render'"}
    path = os.path.join(tempfile.gettempdir(), f"agent_ogl_{os.getpid()}.png")
    if os.path.exists(path):
        os.remove(path)
    scene = bpy.context.scene
    cam = args.get("camera")
    over = {k: args[k] for k in ("camera", "resolution") if args.get(k)}
    with _ShotOverrides(scene, over) as ov:
        ov.to_png(path)                      # also works when output is a video
        if args.get("frame") is not None:
            scene.frame_set(int(args["frame"]))
        # view_context=True renders the user's viewport angle; with a camera
        # asked for, render from that camera instead (same viewport shading)
        bpy.ops.render.opengl(write_still=True, view_context=not cam)
    if not os.path.exists(path):
        return {"status": "error", "error": "viewport render produced no image"}
    return {"data": {"mode": "opengl", "camera": cam or "viewport view"},
            "screenshot_b64": _png_b64(path)}


def _shot_scene(args):
    name = args.get("scene")
    if name:
        sc = bpy.data.scenes.get(name)
        if sc is None:
            raise ValueError(f"no scene named {name!r} (have: {[s.name for s in bpy.data.scenes]})")
        return sc
    return _window_scene()


class _ShotOverrides:
    """Temporarily apply frame/camera/scale/samples for a capture and put the
    user's settings back afterwards — including output format, so scenes whose
    output is a video (Blender 5 media_type VIDEO) can still be previewed."""

    def __init__(self, sc, args):
        self.sc, self.args, self.saved = sc, args, {}

    def __enter__(self):
        sc, a, s = self.sc, self.args, self.saved
        r, im = sc.render, sc.render.image_settings
        s["frame"] = sc.frame_current
        s["camera"] = sc.camera
        s["pct"] = r.resolution_percentage
        s["filepath"] = r.filepath
        s["media"] = getattr(im, "media_type", None)
        s["fmt"] = im.file_format
        s["depth"] = getattr(im, "color_depth", None)
        s["samples"] = None
        s["res"] = (r.resolution_x, r.resolution_y)
        if a.get("resolution"):
            r.resolution_x, r.resolution_y = (int(v) for v in a["resolution"])
        cam = a.get("camera")
        if cam:
            ob = bpy.data.objects.get(cam)
            if ob is None or ob.type != "CAMERA":
                raise ValueError(f"no camera object named {cam!r}")
            sc.camera = ob
        if a.get("scale"):
            r.resolution_percentage = max(1, min(int(a["scale"]), 400))
        if a.get("samples"):
            try:
                if r.engine == "CYCLES":
                    s["samples"] = ("cycles", sc.cycles.samples)
                    sc.cycles.samples = int(a["samples"])
                elif r.engine.startswith("BLENDER_EEVEE"):
                    s["samples"] = ("eevee", sc.eevee.taa_render_samples)
                    sc.eevee.taa_render_samples = int(a["samples"])
            except Exception:
                pass
        return self

    def to_png(self, path):
        r, im = self.sc.render, self.sc.render.image_settings
        if hasattr(im, "media_type"):
            im.media_type = "IMAGE"
        im.file_format = "PNG"
        try:
            im.color_depth = "8"
        except Exception:
            pass
        r.filepath = path

    def __exit__(self, *exc):
        sc, s = self.sc, self.saved
        r, im = sc.render, sc.render.image_settings
        for fn in (
            lambda: setattr(r, "filepath", s["filepath"]),
            lambda: s["media"] is not None and setattr(im, "media_type", s["media"]),
            lambda: setattr(im, "file_format", s["fmt"]),
            lambda: s["depth"] is not None and setattr(im, "color_depth", s["depth"]),
            lambda: setattr(r, "resolution_percentage", s["pct"]),
            lambda: (setattr(r, "resolution_x", s["res"][0]),
                     setattr(r, "resolution_y", s["res"][1])),
            lambda: setattr(sc, "camera", s["camera"]),
            lambda: s["samples"] and (setattr(sc.cycles, "samples", s["samples"][1])
                                      if s["samples"][0] == "cycles"
                                      else setattr(sc.eevee, "taa_render_samples", s["samples"][1])),
            lambda: sc.frame_set(s["frame"]),
        ):
            try:
                fn()
            except Exception:
                pass
        return False


def _uses_sequencer(sc):
    return bool(sc.render.use_sequencer and _strips_of(sc))


def _render_frame(ov, sc, path):
    ov.to_png(path)
    if sc == bpy.context.scene:
        bpy.ops.render.render(write_still=True)
    else:
        bpy.ops.render.render(write_still=True, scene=sc.name)
    if not os.path.exists(path):
        raise RuntimeError("render produced no image")


def _contact_sheet(paths, cell_w=360, cols=None, gap=8):
    """Stitch frames into one grid PNG (numpy, first frame top-left)."""
    import numpy as np
    arrays = []
    for p in paths:
        img = bpy.data.images.load(p, check_existing=False)
        try:
            w, h = img.size
            if w > cell_w:
                img.scale(cell_w, max(1, round(h * cell_w / w)))
                w, h = img.size
            arrays.append(np.asarray(img.pixels[:], dtype=np.float32).reshape(h, w, 4))
        finally:
            bpy.data.images.remove(img)
    n = len(arrays)
    cols = cols or min(n, 6)
    rows = (n + cols - 1) // cols
    ch = max(a.shape[0] for a in arrays)
    cw = max(a.shape[1] for a in arrays)
    H, W = rows * ch + (rows + 1) * gap, cols * cw + (cols + 1) * gap
    sheet = np.zeros((H, W, 4), dtype=np.float32)
    sheet[..., :3] = 0.07
    sheet[..., 3] = 1.0
    for i, a in enumerate(arrays):
        r_, c_ = divmod(i, cols)
        x0 = gap + c_ * (cw + gap)
        y_top = H - gap - r_ * (ch + gap)            # pixel rows run bottom-up
        y0 = y_top - a.shape[0]
        sheet[y0:y_top, x0:x0 + a.shape[1]] = a
    return _save_rgba(sheet, "agent_sheet")


def _save_rgba(arr, name):
    """float RGBA array (rows bottom-up, like Blender pixels) -> temp PNG path."""
    h, w = arr.shape[:2]
    out = bpy.data.images.new(name, w, h, alpha=True)
    try:
        try:
            out.pixels[:] = arr.ravel()
        except Exception:
            out.pixels[:] = arr.ravel().tolist()
        path = os.path.join(tempfile.gettempdir(), f"{name}_{os.getpid()}.png")
        out.filepath_raw = path
        out.file_format = "PNG"
        out.save()
    finally:
        bpy.data.images.remove(out)
    return path


def _load_rgba(path):
    import numpy as np
    img = bpy.data.images.load(path, check_existing=False)
    try:
        w, h = img.size
        return np.asarray(img.pixels[:], dtype=np.float32).reshape(h, w, 4)
    finally:
        bpy.data.images.remove(img)


ONION_OLD = (0.15, 0.45, 1.0)    # earliest ghost tint (blue)
ONION_NEW = (1.0, 0.35, 0.1)     # latest ghost tint (orange)


def _onion_array(arrays, last_weight=0.45, tint=0.4, threshold=0.05):
    """Overlay frames: the last one strongest, earlier ones as ghosts tinted
    blue (early) -> orange (late) where they differ from the last frame.
    Parts that don't move stay exactly as they are."""
    import numpy as np
    ref = arrays[-1][..., :3]
    n = len(arrays)
    acc = ref * last_weight
    share = (1.0 - last_weight) / max(1, n - 1)
    for i, a in enumerate(arrays[:-1]):
        t = i / max(1, n - 2)
        col = np.array(ONION_OLD) * (1 - t) + np.array(ONION_NEW) * t
        rgb = a[..., :3].copy()
        moved = np.abs(rgb - ref).max(-1) > threshold
        rgb[moved] = rgb[moved] * (1 - tint) + col * tint
        acc = acc + rgb * share
    out = np.ones(arrays[-1].shape, dtype=np.float32)
    out[..., :3] = np.clip(acc, 0.0, 1.0)
    return out


def _cmd_shot_render(args):
    """Render one frame, or several (frames=[...]) returned as a contact sheet
    (label 'sheet') plus, with each=True, every frame on its own."""
    sc = _shot_scene(args)
    if sc.camera is None and not args.get("camera") and not _uses_sequencer(sc):
        return {"status": "error",
                "error": "no camera in the scene — pass camera=<name>, add a camera, "
                         "or use mode 'viewport'/'opengl'"}
    frames = [int(f) for f in (args.get("frames") or [])]
    if args.get("frame") is not None and not frames:
        frames = [int(args["frame"])]
    single = not frames
    tmp = tempfile.gettempdir()
    paths, labels = [], []
    with _ShotOverrides(sc, args) as ov:
        for f in (frames or [sc.frame_current]):
            if not single:
                sc.frame_set(f)
            path = os.path.join(tmp, f"agent_render_{os.getpid()}_{f}.png")
            if os.path.exists(path):
                os.remove(path)                          # never return a stale file
            _render_frame(ov, sc, path)
            paths.append(path)
            labels.append(f"f{f:04d}")
    data = {"mode": "render", "scene": sc.name,
            "camera": args.get("camera") or (sc.camera.name if sc.camera else None),
            "frames": frames or [sc.frame_current],
            "scale": args.get("scale"), "samples": args.get("samples")}
    if len(paths) == 1:
        return {"data": data, "screenshot_b64": _png_b64(paths[0])}
    shots = []
    if args.get("onion"):
        shots.append({"label": "onion",
                      "b64": _png_b64(_save_rgba(_onion_array([_load_rgba(p) for p in paths]),
                                                 "agent_onion"))})
        data["onion"] = {"frames": labels, "tint": "blue = earliest ... orange = latest; "
                                                   "untinted = last frame"}
    if args.get("sheet", True):
        sheet = _contact_sheet(paths, cell_w=int(args.get("cell_width") or 360),
                               cols=args.get("cols"))
        shots.append({"label": "sheet", "b64": _png_b64(sheet)})
        data["sheet_order"] = labels
    for p, lab in zip(paths, labels):
        if args.get("each"):
            shots.append({"label": lab, "b64": _png_b64(p)})
        else:
            try:
                os.remove(p)
            except OSError:
                pass
    return {"data": data, "screenshots_b64": shots}


def _cmd_shot(args):
    if args.get("layout"):
        return _layout_step(args)
    mw = args.get("max_width")
    _shot_max_width[0] = SHOT_MAX_WIDTH_DEFAULT if mw is None else int(mw)
    try:
        return _cmd_shot_modes(args)
    finally:
        _shot_max_width[0] = SHOT_MAX_WIDTH_DEFAULT


def _cmd_shot_modes(args):
    mode = args.get("mode", "viewport")
    if args.get("focus"):
        return _cmd_shot_focus(args)
    if mode == "render":
        return _cmd_shot_render(args)
    # other modes capture what is on screen: frame/camera apply to the window
    # scene and are restored afterwards
    frame = args.get("frame")
    if frame is None and not args.get("camera"):
        return _shot_mode_plain(mode, args)
    sc = _window_scene()
    with _ShotOverrides(sc, {"camera": args.get("camera")}):
        if frame is not None:
            sc.frame_set(int(frame))
        return _shot_mode_plain(mode, args)


# ---- focus: close-up through a temporary camera -------------------------

FOCUS_VIEWS = {  # direction the temporary camera looks along (Blender's numpad views)
    "front": (0, 1, 0), "back": (0, -1, 0), "left": (1, 0, 0), "right": (-1, 0, 0),
    "top": (0, 0, -1), "bottom": (0, 0, 1),
}


def _parse_targets(spec):
    """'Armature:J_Bip_L_*@tail, Laptop' -> [(object, bone glob or None, end)].
    A bone glob ending in + also takes every bone below it (J_Bip_L_Hand+ =
    hand and fingers). end: head | tail | both (bones only)."""
    parts = spec if isinstance(spec, (list, tuple)) else str(spec or "").split(",")
    out = []
    for part in parts:
        part = str(part).strip()
        if not part:
            continue
        end = "head"
        if "@" in part:
            part, end = part.rsplit("@", 1)
            end = end.strip().lower() or "head"
            if end not in ("head", "tail", "both"):
                raise ValueError(f"unknown bone end {end!r} (head, tail or both)")
        obj, _, bone = part.partition(":")
        out.append((obj.strip(), bone.strip() or None, end))
    return out


def _target_points(spec, bounds=False):
    """{label: world Vector}. Bones give head/tail; with bounds=True objects
    give their bounding-box corners (armatures: every bone) instead of origin."""
    from mathutils import Vector
    pts = {}
    for obj_name, glob, end in _parse_targets(spec):
        ob = bpy.data.objects.get(obj_name)
        if ob is None:
            raise ValueError(f"no object named {obj_name!r}")
        mw = ob.matrix_world
        if glob or (bounds and ob.type == "ARMATURE"):
            if ob.type != "ARMATURE":
                raise ValueError(f"{obj_name!r} is not an armature (bone {glob!r})")
            pattern = glob or "*"
            with_children = pattern.endswith("+")        # Bone+ = the bone and all below it
            pattern = pattern.rstrip("+")
            hits = [pb for pb in ob.pose.bones if fnmatch.fnmatchcase(pb.name, pattern)]
            if with_children:
                seen = {pb.name for pb in hits}
                for pb in list(hits):
                    for ch in pb.children_recursive:
                        if ch.name not in seen:
                            seen.add(ch.name)
                            hits.append(ch)
            if not hits:
                raise ValueError(f"no bone matching {glob!r} in {obj_name!r}")
            ends = ("head", "tail") if (end == "both" or bounds) else (end,)
            for pb in hits:
                for e in ends:
                    pts[f"{ob.name}:{pb.name}@{e}"] = mw @ (pb.tail if e == "tail" else pb.head)
        elif bounds:
            try:
                ev = ob.evaluated_get(bpy.context.evaluated_depsgraph_get())
            except Exception:
                ev = ob
            for i, c in enumerate(ev.bound_box):
                pts[f"{ob.name}#{i}"] = mw @ Vector(c)
        else:
            pts[ob.name] = mw.translation.copy()
    return pts


def _focus_camera_placement(points, direction, fov, margin=1.25):
    """Where a camera looking along `direction` must sit so every point fits.
    Returns (location, center, radius, distance)."""
    lo = [min(p[i] for p in points) for i in range(3)]
    hi = [max(p[i] for p in points) for i in range(3)]
    center = type(points[0])([(a + b) / 2 for a, b in zip(lo, hi)])
    radius = max(max((p - center).length for p in points), 0.02)
    d = direction.normalized()
    dist = radius * margin / math.sin(fov / 2)
    return center - d * dist, center, radius, dist


def _cmd_shot_focus(args):
    from mathutils import Vector
    mode = args.get("mode") or "render"
    if mode not in ("render", "opengl"):
        mode = "render"
    sc = _shot_scene(args) if mode == "render" else _window_scene()
    keep_frame = sc.frame_current
    frame = args.get("frame")
    if frame is None and args.get("frames"):
        frame = args["frames"][len(args["frames"]) // 2]
    if frame is not None:
        sc.frame_set(int(frame))            # frame the target where it is mid-shot
    try:
        pts = list(_target_points(args["focus"], bounds=True).values())
    finally:
        sc.frame_set(keep_frame)
    if not pts:
        return {"status": "error", "error": f"nothing to focus on in {args['focus']!r}"}
    view = (args.get("view") or "camera").lower()
    if view == "camera":
        cam = bpy.data.objects.get(args["camera"]) if args.get("camera") else sc.camera
        if cam is None:
            direction = Vector(FOCUS_VIEWS["front"])
        else:
            c = sum(pts, Vector()) / len(pts)
            direction = c - cam.matrix_world.translation
            if direction.length < 1e-6:
                direction = cam.matrix_world.to_quaternion() @ Vector((0, 0, -1))
    elif view in FOCUS_VIEWS:
        direction = Vector(FOCUS_VIEWS[view])
    else:
        return {"status": "error",
                "error": f"unknown view {view!r} (camera, {', '.join(FOCUS_VIEWS)})"}
    cam_data = bpy.data.cameras.new("_agent_focus")
    cam_data.lens = float(args.get("lens") or 50)
    cam_data.sensor_fit = "AUTO"
    ob = bpy.data.objects.new("_agent_focus", cam_data)
    sc.collection.objects.link(ob)
    try:
        loc, center, radius, dist = _focus_camera_placement(
            pts, direction, cam_data.angle, float(args.get("margin") or 1.25))
        ob.location = loc
        ob.rotation_mode = "QUATERNION"
        ob.rotation_quaternion = direction.normalized().to_track_quat("-Z", "Y")
        # clip everything between the camera and the target (sleeves, heads)
        cam_data.clip_start = 0.001 if args.get("no_clip") else max(0.001, dist - radius * 1.5)
        cam_data.clip_end = dist + max(radius * 60, 5.0)
        size = int(args.get("size") or 800)
        shot = dict(args, camera=ob.name, resolution=(size, size), scale=100, focus=None)
        res = _cmd_shot_render(shot) if mode == "render" else _cmd_shot_opengl(shot)
    finally:
        bpy.data.objects.remove(ob, do_unlink=True)
        bpy.data.cameras.remove(cam_data)
    if isinstance(res.get("data"), dict):
        res["data"]["focus"] = {
            "targets": args["focus"], "view": view, "points": len(pts),
            "center": [round(v, 4) for v in center], "radius_m": round(radius, 4),
            "distance_m": round(dist, 3), "size_px": size, "mode": mode,
            "clipped_in_front": not args.get("no_clip")}
    return res


def _shot_mode_plain(mode, args):
    if mode == "editor":
        return _cmd_shot_editor(args)
    if mode == "window":
        return _cmd_shot_window(args)
    if mode == "opengl":
        return _cmd_shot_opengl(args)
    return _cmd_shot_viewport(args)


# ======================================================== v7: sound + strips
# Everything here observes and measures; the agent does the listening-by-numbers.

_KEY_NAMES = ["C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B"]
# Krumhansl-Schmuckler key profiles (major, minor)
_KS_MAJOR = [6.35, 2.23, 3.48, 2.33, 4.38, 4.09, 2.52, 5.19, 2.39, 3.66, 2.29, 2.88]
_KS_MINOR = [6.33, 2.68, 3.52, 5.38, 2.60, 3.53, 2.54, 4.75, 3.98, 2.69, 3.34, 3.17]


def _read_sound(path, start_s=0.0, length_s=None):
    """Mono float32 samples + rate for a sound file (via aud, any format Blender
    can play). start_s/length_s cut a window (a trimmed strip)."""
    import numpy as np
    if aud is None:
        raise RuntimeError("Blender's aud module is not available")
    snd = aud.Sound(path)
    rate, _ch = snd.specs
    rate = int(rate)
    data = np.asarray(snd.data(), dtype=np.float32)
    if data.ndim == 2:
        data = data.mean(axis=1)
    a = max(0, int(round(start_s * rate)))
    b = len(data) if length_s is None else min(len(data), a + int(round(length_s * rate)))
    return data[a:b], rate


def _db(x, floor=-90.0):
    import numpy as np
    return np.maximum(20.0 * np.log10(np.maximum(x, 1e-12)), floor)


def _spectral(mono, rate):
    """Band balance, brightness, noisiness and pitch-class profile."""
    import numpy as np
    n = 4096
    if len(mono) < n:
        mono = np.pad(mono, (0, n - len(mono)))
    hops = max(1, (len(mono) - n) // n + 1)
    step = max(1, hops // 400)                       # at most ~400 analysis windows
    win = np.hanning(n).astype(np.float32)
    freqs = np.fft.rfftfreq(n, 1.0 / rate)
    power = np.zeros(len(freqs))
    flat, tonal = [], []
    for i in range(0, hops, step):
        seg = mono[i * n:(i + 1) * n]
        if len(seg) < n:
            break
        p = np.abs(np.fft.rfft(seg * win)) ** 2
        if p.sum() < 1e-9:
            continue
        power += p
        band = p[(freqs > 60) & (freqs < 8000)] + 1e-12
        flat.append(float(np.exp(np.mean(np.log(band))) / np.mean(band)))
        # tonal energy: bins > 10 dB above the local (~1/6 octave) spectral
        # average are notes; soft filtered noise has an uneven but smooth
        # spectrum and no such peaks (flatness alone calls it "pitched")
        lp = np.log10(band)
        k = 31
        smooth = np.convolve(lp, np.ones(k) / k, mode="same")
        peaks = lp - smooth > 1.0
        tonal.append(float(band[peaks].sum() / band.sum()))
    total = power.sum() + 1e-12
    bands = {}
    for name, lo, hi in (("low_lt250", 0, 250), ("mid_250_2k", 250, 2000),
                         ("presence_2k_5k", 2000, 5000), ("high_5k_12k", 5000, 12000),
                         ("air_gt12k", 12000, rate / 2 + 1)):
        bands[name] = round(100.0 * power[(freqs >= lo) & (freqs < hi)].sum() / total, 1)
    centroid = float((freqs * power).sum() / total)
    # pitch classes from 55 Hz to 4.2 kHz
    sel = (freqs >= 55) & (freqs <= 4200)
    midi = 69 + 12 * np.log2(freqs[sel] / 440.0)
    pcs = np.mod(np.round(midi).astype(int), 12)
    chroma = np.bincount(pcs, weights=power[sel], minlength=12)
    chroma = chroma / (chroma.max() + 1e-12)
    flatness = float(np.median(flat)) if flat else 1.0
    tonality = float(np.median(tonal)) if tonal else 0.0
    return {"bands_pct": bands, "centroid_hz": round(centroid),
            "flatness": round(flatness, 3), "tonality": round(tonality, 3),
            "chroma": chroma}


PITCHED_TONALITY = 0.35   # share of energy in spectral peaks above which a sound has notes


def _key_estimate(chroma):
    import numpy as np
    best = []
    for tonic in range(12):
        for mode, prof in (("major", _KS_MAJOR), ("minor", _KS_MINOR)):
            r = float(np.corrcoef(chroma, np.roll(prof, tonic))[0, 1])
            best.append((r, f"{_KEY_NAMES[tonic]} {mode}"))
    best.sort(reverse=True)
    return best[0][1], round(best[0][0], 3), round(best[0][0] - best[1][0], 3)


def _key_distance(k1, k2):
    """Steps on the circle of fifths between two key names ("C major", "A minor");
    a minor key counts as its relative major. 0 = same/relative, 1 = neighbour."""
    def pos(k):
        name, mode = k.split()
        pc = _KEY_NAMES.index(name)
        if mode == "minor":
            pc = (pc + 3) % 12
        return (pc * 7) % 12
    d = abs(pos(k1) - pos(k2))
    return min(d, 12 - d)


def _analyze(mono, rate, fps, start_frame=1, marks=None, against=None):
    """Numbers + a waveform picture for one mono signal on the edit's frame grid."""
    import numpy as np
    out = {}
    n = len(mono)
    dur = n / float(rate) if rate else 0.0
    out["duration_s"] = round(dur, 3)
    out["frames"] = int(round(dur * fps))
    out["rate"] = rate
    peak = float(np.abs(mono).max()) if n else 0.0
    rms = float(np.sqrt(np.mean(mono ** 2))) if n else 0.0
    out["peak_dbfs"] = round(float(_db(peak)), 1)
    out["rms_dbfs"] = round(float(_db(rms)), 1)
    if peak >= 0.999:
        out["clipping"] = True
    hop = rate / float(fps)
    nf = max(1, int(np.ceil(n / hop)))
    idx = (np.arange(nf + 1) * hop).astype(int)
    fr = np.array([np.sqrt(np.mean(mono[idx[i]:max(idx[i] + 1, idx[i + 1])] ** 2))
                   if idx[i] < n else 0.0 for i in range(nf)])
    db = _db(fr)
    out["loudness_db_per_frame"] = [round(float(v), 1) for v in db]
    out["loudness_first_frame"] = start_frame
    # hits: a rise of >= 9 dB over the previous 3 frames, near the top of the range
    hits = []
    floor = float(db.max()) - 30.0
    for i in range(1, nf):
        prev = db[max(0, i - 3):i].min()
        if db[i] - prev >= 9.0 and db[i] >= floor \
                and (i + 1 >= nf or db[i] >= db[i + 1]):
            if hits and i - hits[-1][0] < 4:
                if db[i] > hits[-1][1]:
                    hits[-1] = (i, float(db[i]), float(db[i] - prev))
                continue
            hits.append((i, float(db[i]), float(db[i] - prev)))
    hits.sort(key=lambda h: -h[2])
    out["hits"] = sorted([{"frame": start_frame + i, "time_s": round(i / fps, 2),
                           "db": round(d, 1), "rise_db": round(r, 1)}
                          for i, d, r in hits[:12]], key=lambda h: h["frame"])
    # silences (below -50 dBFS for >= 6 frames)
    sil, run = [], None
    for i, v in enumerate(db):
        if v < -50:
            run = i if run is None else run
        elif run is not None:
            if i - run >= 6:
                sil.append([start_frame + run, start_frame + i - 1])
            run = None
    if run is not None and nf - run >= 6:
        sil.append([start_frame + run, start_frame + nf - 1])
    out["silences"] = sil[:20]
    if n:
        sp = _spectral(mono, rate)
        out["bands_pct"] = sp["bands_pct"]
        out["centroid_hz"] = sp["centroid_hz"]
        out["flatness"] = sp["flatness"]
        out["tonality"] = sp["tonality"]
        out["pitched"] = sp["tonality"] >= PITCHED_TONALITY
        harsh = sp["bands_pct"]["presence_2k_5k"] + sp["bands_pct"]["high_5k_12k"]
        out["harshness"] = ("high" if harsh > 45 else "medium" if harsh > 25 else "low")
        key, r, margin = _key_estimate(sp["chroma"])
        out["key"] = {"estimate": key, "fit": r, "margin": margin,
                      "reliable": bool(out["pitched"] and r > 0.6 and margin > 0.05)}
        out["pitch_classes"] = {_KEY_NAMES[i]: round(float(v), 2)
                                for i, v in enumerate(sp["chroma"]) if v > 0.35}
        if against is not None:
            sp2 = _spectral(against[0], against[1])
            c1, c2 = sp["chroma"], sp2["chroma"]
            cos = float(np.dot(c1, c2) / (np.linalg.norm(c1) * np.linalg.norm(c2) + 1e-12))
            k2 = _key_estimate(c2)[0]
            kd = _key_distance(key, k2)
            other_pitched = sp2["tonality"] >= PITCHED_TONALITY
            both_pitched = out["pitched"] and other_pitched
            # same notes, or keys next to each other on the circle of fifths, sit
            # well together; far-apart keys with different notes clash
            out["against"] = {"key": k2, "pitched": other_pitched,
                              "chroma_match": round(cos, 3), "key_distance": kd,
                              "clash_risk": ("none (pitchless)" if not both_pitched else
                                             "low" if cos > 0.8 or kd <= 1 else
                                             "medium" if cos > 0.6 or kd == 2 else "high")}
    if marks:
        out["marks"] = [{"frame": int(m), "db": out["loudness_db_per_frame"][int(m) - start_frame]}
                        for m in marks if 0 <= int(m) - start_frame < nf]
    return out, _waveform_png(mono, rate, fps, start_frame, marks, out.get("hits", []))


def _waveform_png(mono, rate, fps, start_frame, marks, hits, w=1200, h=240):
    """Min/max waveform. Grey lines = seconds, orange = marks, red ticks = hits."""
    import numpy as np
    img = np.zeros((h, w, 4), dtype=np.float32)
    img[..., :3] = 0.07
    img[..., 3] = 1.0
    n = len(mono)
    frames = max(1, n / float(rate) * fps)
    mid = h // 2
    if n:
        edges = np.linspace(0, n, w + 1).astype(int)
        for x in range(w):
            seg = mono[edges[x]:max(edges[x] + 1, edges[x + 1])]
            lo = int(mid - max(0.0, float(seg.max())) * (mid - 4))
            hi = int(mid - min(0.0, float(seg.min())) * (mid - 4))
            img[max(0, lo):min(h, hi + 1), x, :3] = (0.55, 0.75, 0.95)
    for sec in range(int(n / float(rate)) + 1 if rate else 0):
        x = int(sec * fps / frames * w)
        if 0 <= x < w:
            img[:, x, :3] = np.maximum(img[:, x, :3], 0.28)
    for m in marks or []:
        x = int((int(m) - start_frame) / frames * w)
        if 0 <= x < w:
            img[:, max(0, x - 1):x + 2, :3] = (1.0, 0.6, 0.1)
    for hit in hits or []:
        x = int((hit["frame"] - start_frame) / frames * w)
        if 0 <= x < w:
            img[:14, max(0, x - 2):x + 3, :3] = (0.95, 0.2, 0.2)
    out = bpy.data.images.new("agent_wave", w, h, alpha=True)
    try:
        out.pixels.foreach_set(img[::-1].ravel())          # rows run bottom-up
        path = os.path.join(tempfile.gettempdir(), f"agent_wave_{os.getpid()}.png")
        out.filepath_raw = path
        out.file_format = "PNG"
        out.save()
    finally:
        bpy.data.images.remove(out)
    return path


def _scene_arg(args):
    name = args.get("scene")
    if isinstance(name, str) and name:
        sc = bpy.data.scenes.get(name)
        if sc is None:
            raise ValueError(f"no scene named {name!r}")
        return sc
    return _window_scene()


def _fps(sc):
    return sc.render.fps / (sc.render.fps_base or 1.0)


def _sound_seconds(path):
    try:
        snd = aud.Sound(path)
        rate = float(snd.specs[0])
        return snd.length / rate if rate else None
    except Exception:
        return None


def _wait_for_sound(path, expected, timeout=90.0):
    """Blender 5.2 (with a UI) writes a mixdown in a background job: the
    operator returns at once and the file grows for a while. Wait until it is
    full length and has stopped growing (the writer thread keeps going while
    this main-thread loop sleeps)."""
    if aud is None:
        return None
    t_end = time.time() + timeout
    last, stable, got = -1, 0, None
    while time.time() < t_end:
        size = os.path.getsize(path) if os.path.exists(path) else -1
        stable = stable + 1 if size == last and size > 0 else 0
        last = size
        if stable >= 2:
            got = _sound_seconds(path)
            if got is not None and got >= expected * 0.97:
                return got
        time.sleep(0.15)
    return _sound_seconds(path) if os.path.exists(path) else None


def _do_mixdown(sc, path):
    """Write one mixdown of sc to path and check it is full length."""
    ext = os.path.splitext(path)[1].lower()
    container, codec = ("FLAC", "FLAC") if ext == ".flac" else ("WAV", "PCM")
    os.makedirs(os.path.dirname(path), exist_ok=True)
    win = _first_window()
    old_scene = win.scene if win is not None else None
    try:
        if win is not None and win.scene != sc:
            win.scene = sc
        kw = dict(filepath=path, check_existing=False, container=container, codec=codec,
                  format="S16", mixrate=48000)
        if win is not None:
            with bpy.context.temp_override(window=win):
                bpy.ops.sound.mixdown(**kw)
        else:
            bpy.ops.sound.mixdown(**kw)
    finally:
        if win is not None and old_scene is not None and win.scene != old_scene:
            win.scene = old_scene
    expected = (sc.frame_end - sc.frame_start + 1) / _fps(sc)
    got = _wait_for_sound(path, expected, 8.0 if bpy.app.background and not os.path.exists(path) else 90.0)
    info = {"path": path, "bytes": os.path.getsize(path) if os.path.exists(path) else 0,
            "expected_s": round(expected, 3), "duration_s": round(got, 3) if got else None}
    if got is None and bpy.app.background:
        raise RuntimeError("no sound file was written: Blender 5.2 without a window exports sound only "
                           "once per start. Use the open Blender, or `restart-blender --blender worker`")
    if got is None or got < expected * 0.97:
        raise RuntimeError(f"mixdown incomplete: {info['duration_s']} s of {info['expected_s']} s "
                           f"({path})")
    return info


def _cmd_mixdown(args):
    sc = _scene_arg(args)
    info = _do_mixdown(sc, args["path"])
    info["scene"] = sc.name
    info["playing"] = sorted(s.name for s in _strips_of(sc) if s.type == "SOUND" and not s.mute)
    if args.get("analyze"):
        mono, rate = _read_sound(args["path"])
        res, png = _analyze(mono, rate, _fps(sc), sc.frame_start, args.get("marks"))
        info["analysis"] = res
        return {"data": info, "screenshot_b64": _png_b64(png)}
    return {"data": info}


def _cmd_audio(args):
    """Analyse a file (path), a sound strip (strip) or a mixdown of the edit (mix).
    scene picks the scene (default: the one open in the window)."""
    sc = _scene_arg(args)
    fps = float(args.get("fps") or _fps(sc))
    marks = args.get("marks") or []
    tmp = None
    if args.get("strip"):
        st = next((s for s in _strips_of(sc) if s.name == args["strip"]), None)
        if st is None or st.type != "SOUND":
            return {"status": "error", "error": f"no sound strip named {args['strip']!r}"}
        src = bpy.path.abspath(st.sound.filepath)
        mono, rate = _read_sound(src, st.frame_offset_start / fps,
                                 (st.frame_final_end - st.frame_final_start) / fps)
        start = st.frame_final_start
        label = {"strip": st.name, "file": src}
    elif args.get("path"):
        mono, rate = _read_sound(args["path"])
        start = int(args.get("start_frame") or 1)
        label = {"file": args["path"]}
    elif args.get("mix"):
        tmp = args.get("tmp_path")
        if not tmp:
            return {"status": "error", "error": "scene analysis needs the gateway's tmp_path"}
        _do_mixdown(sc, tmp)
        mono, rate = _read_sound(tmp)
        start = sc.frame_start
        label = {"scene": sc.name, "playing": sorted(
            s.name for s in _strips_of(sc) if s.type == "SOUND" and not s.mute)}
    else:
        return {"status": "error", "error": "audio needs path, strip or mix"}
    against = None
    if args.get("against"):
        against = _read_sound(args["against"])
    try:
        res, png = _analyze(mono, rate, fps, start, marks, against)
    finally:
        if tmp and os.path.exists(tmp):
            try:
                os.remove(tmp)
            except OSError:
                pass
    res.update(label)
    res["fps"] = fps
    res["png_legend"] = ("waveform over the analysed span; grey lines = seconds, "
                         "orange = marks, red ticks at top = detected hits")
    if not args.get("per_frame", True):
        res.pop("loudness_db_per_frame", None)
    return {"data": res, "screenshot_b64": _png_b64(png)}


def _strip_info(s, keys):
    e = {"name": s.name, "type": s.type, "channel": s.channel,
         "frames": [s.frame_final_start, s.frame_final_end],
         "frame_start": s.frame_start, "offsets": [s.frame_offset_start, s.frame_offset_end],
         "mute": bool(s.mute)}
    if s.type != "SOUND":
        e["blend"] = [s.blend_type, round(s.blend_alpha, 3)]
        t = getattr(s, "transform", None)
        if t is not None and (t.scale_x != 1 or t.scale_y != 1 or t.offset_x or t.offset_y
                              or getattr(t, "rotation", 0)):
            e["transform"] = {"scale": [round(t.scale_x, 4), round(t.scale_y, 4)],
                              "offset": [round(t.offset_x, 1), round(t.offset_y, 1)],
                              "rotation": round(getattr(t, "rotation", 0.0), 4)}
    if s.type == "SOUND":
        e["file"] = s.sound.filepath if s.sound else None
        e["volume"] = round(s.volume, 4)
    elif s.type == "IMAGE":
        e["dir"] = s.directory
        e["images"] = len(s.elements)
    elif s.type == "MOVIE":
        e["file"] = s.filepath
    elif s.type == "SCENE":
        e["scene"] = s.scene.name if s.scene else None
    elif s.type == "COLOR":
        e["color"] = [round(c, 4) for c in s.color]
        if hasattr(s, "width"):
            e["size"] = [s.width, s.height]
    elif s.type == "TEXT":
        e["text"] = s.text
    if keys.get(s.name):
        e["keys"] = keys[s.name]
    return e


def _strip_keys(sc):
    keys = {}
    for _, fc in _action_fcurve_pairs(sc):
        owner = _strip_of_path(fc.data_path)
        if owner is None:
            continue
        prop = fc.data_path.rsplit("].", 1)[-1] + (f"[{fc.array_index}]" if fc.array_index else "")
        keys.setdefault(owner, {})[prop] = [[round(k.co[0], 2), round(k.co[1], 4)]
                                            for k in fc.keyframe_points][:200]
    return keys


def _cmd_strips(args):
    """The sequencer as data (works with the screen locked, unlike a capture)."""
    sc = _scene_arg(args)
    keys = _strip_keys(sc)
    strips = [_strip_info(s, keys) for s in sorted(
        _strips_of(sc), key=lambda s: (s.frame_final_start, s.channel))]
    lim = int(args.get("limit") or 500)
    return {"data": {"scene": sc.name, "fps": round(_fps(sc), 3),
                     "frame_range": [sc.frame_start, sc.frame_end],
                     "strips": strips[:lim], "total": len(strips)}}


# ---- node graphs: readable close-ups and a tidy layout (0.10) ----------------
# Units: node locations are "location units"; the editor draws them scaled by
# the UI scale, and Node.dimensions are in drawn units (0 until the tree has
# been drawn once). fac = dimensions.x / width, measured on the tree itself.

NODE_GAP_X, NODE_GAP_Y, BLOCK_GAP = 80, 30, 160
ZONE_NODES = {"GeometryNodeSimulationInput", "GeometryNodeSimulationOutput",
              "GeometryNodeRepeatInput", "GeometryNodeRepeatOutput",
              "GeometryNodeForeachGeometryElementInput",
              "GeometryNodeForeachGeometryElementOutput",
              "NodeClosureInput", "NodeClosureOutput"}
# nodes that only say what they compute, not why: they need a label
GENERIC_NODES = {"ShaderNodeMath", "ShaderNodeVectorMath", "FunctionNodeCompare",
                 "FunctionNodeBooleanMath", "FunctionNodeIntegerMath", "ShaderNodeMapRange",
                 "ShaderNodeMix", "GeometryNodeSwitch", "ShaderNodeClamp"}
NODE_TILES_MAX = 16


class _NoSmoothView:
    """Preferences > Navigation > Smooth View off for the duration: view
    operators (view all / view selected) then land at once instead of
    animating over a timer after the operator has returned."""

    def __enter__(self):
        self.old = None
        try:
            pv = bpy.context.preferences.view
            self.old = pv.smooth_view
            pv.smooth_view = 0
        except Exception:
            pass
        return self

    def __exit__(self, *exc):
        if self.old is not None:
            try:
                bpy.context.preferences.view.smooth_view = self.old
            except Exception:
                pass
        return False


def _redraw_window(win):
    # DRAW_WIN_SWAP, not DRAW_WIN: DRAW_WIN only redraws each region into its
    # own buffer, and the screenshot reads the window (front buffer), which
    # then still shows the previous picture
    try:
        with bpy.context.temp_override(window=win, screen=win.screen):
            bpy.ops.wm.redraw_timer(type="DRAW_WIN_SWAP", iterations=1)
    except Exception:
        pass


def _node_tree_of(tree):
    """A node tree from a tree, a node-group / material name, a material, a
    world or a Geometry Nodes modifier."""
    if isinstance(tree, str):
        t = bpy.data.node_groups.get(tree)
        if t is None:
            mat = bpy.data.materials.get(tree)
            t = getattr(mat, "node_tree", None)
        if t is None:
            raise ValueError(f"no node group or material named {tree!r}")
        return t
    if hasattr(tree, "nodes") and hasattr(tree, "links"):
        return tree
    for attr in ("node_group", "node_tree"):
        t = getattr(tree, attr, None)
        if t is not None and hasattr(t, "nodes"):
            return t
    raise ValueError(f"{tree!r} has no node tree")


def _node_abs(n):
    """Top-left corner of a node in tree space (location units)."""
    la = getattr(n, "location_absolute", None)
    if la is not None:
        return float(la[0]), float(la[1])
    x, y = float(n.location[0]), float(n.location[1])
    p = n.parent
    while p is not None:
        x, y, p = x + p.location[0], y + p.location[1], p.parent
    return x, y


def _node_set_abs(n, x, y):
    if hasattr(n, "location_absolute"):
        n.location_absolute = (x, y)
        return
    px = py = 0.0
    p = n.parent
    while p is not None:
        px, py, p = px + p.location[0], py + p.location[1], p.parent
    n.location = (x - px, y - py)


def _node_fac(tree):
    """Drawn units per location unit, or None while the tree was never drawn."""
    rs = sorted(n.dimensions[0] / n.width for n in tree.nodes
                if n.type not in ("FRAME", "REROUTE") and not n.hide
                and n.width > 1 and n.dimensions[0] > 1)
    return rs[len(rs) // 2] if rs else None


def _node_size(n, fac):
    """(width, height) in location units: measured when the tree has been
    drawn, estimated from the visible sockets otherwise."""
    if fac and n.dimensions[0] > 1:
        return n.dimensions[0] / fac, n.dimensions[1] / fac
    if n.type == "REROUTE":
        return 16.0, 16.0
    vis = sum(1 for s in list(n.inputs) + list(n.outputs) if s.enabled and not s.hide)
    extra = 40 if n.bl_idname in GENERIC_NODES else 0
    return float(n.width or 140), 60.0 + 24.0 * vis + extra


def _top_frame(n):
    top, p = None, n.parent
    while p is not None:
        top, p = p, p.parent
    return top


def _frame_members(frame, tree):
    """Every node inside a frame, nested frames included."""
    out = []
    for n in tree.nodes:
        p = n.parent
        while p is not None and p != frame:
            p = p.parent
        if p is not None:
            out.append(n)
    return out


def _block_order(nodes, edges):
    """Blocks (a frame, or a node outside every frame) left -> right in
    data-flow order; ties keep their current left-to-right order, so moving a
    frame by hand and re-running keeps it. "first" (Group Input) leads when the
    data allows, "last" (Group Output) waits until nothing else can go."""
    blocks = {}
    for i in sorted(nodes):
        blocks.setdefault(nodes[i]["block"], []).append(i)

    def rank(ids):
        if any(nodes[i].get("first") for i in ids):
            return 0
        return 2 if all(nodes[i].get("last") for i in ids) else 1
    bx = {b: (rank(ids), min(nodes[i]["x"] for i in ids), b) for b, ids in blocks.items()}
    succ = {b: set() for b in blocks}
    indeg = {b: 0 for b in blocks}
    for e in edges:
        bs, bd = nodes[e[0]]["block"], nodes[e[1]]["block"]
        if bs != bd and bd not in succ[bs]:
            succ[bs].add(bd)
            indeg[bd] += 1
    order = []
    ready = sorted((b for b in blocks if indeg[b] == 0), key=bx.get)
    while ready:
        b = ready.pop(0)
        order.append(b)
        for c in succ[b]:
            indeg[c] -= 1
            if indeg[c] == 0:
                ready.append(c)
        ready.sort(key=bx.get)
    order += sorted((b for b in blocks if b not in order), key=bx.get)
    return blocks, order


def _layout_layered(nodes, edges, gap_x=NODE_GAP_X, gap_y=NODE_GAP_Y, block_gap=BLOCK_GAP,
                    sweeps=6, uniform=True):
    """Pure layout and wire routing, like an electrician's: every wire runs
    column to column in its own lane, never behind a node.
    nodes: {id: {"w", "h", "x", "y", "block", "first"?, "last"?}} (x, y = current
    top-left, y up; block = "frame:<name>" or "node:<name>").
    edges: [(src, dst, key, fixed)]: key groups wires leaving one output socket
    (they share one trunk), fixed = never routed through reroutes (a
    multi-input socket: re-plugging it would change the join order).
    The graph becomes columns: blocks left to right, inside a block columns by
    data-flow depth. A wire that skips columns gets a reroute ("dummy") in every
    column it crosses: inside its own frame it is ordered with the nodes;
    through other blocks it runs on a straight bus lane below everything.
    Columns are ordered to minimise crossings (barycentre sweeps, the best
    kept), then nodes slide toward what they connect to without overlapping.
    uniform: the nodes of a column share its width, so every wire leaves and
    enters at the column's edges and slopes only in the empty gap between
    columns; a lane is drawn as two reroutes, at the column's left and right
    edge (dummies[id]["x2"]), so it runs straight through the column.
    Returns {"pos": {id: (x, y)}, "widths": {id: w}, "order": [block ids],
    "dummies": {id: {"parent": frame block or None, "col", "x2", "bus"}},
    "chains": [[src, dummy..., dst] per edge], "crossings": count between columns}."""
    E = []
    for e in edges:
        s, d = e[0], e[1]
        if s in nodes and d in nodes and s != d:
            E.append((s, d, e[2] if len(e) > 2 else s, bool(e[3]) if len(e) > 3 else False))
    blocks, order = _block_order(nodes, E)
    gcol, col_block, offset = {}, {}, 0
    for b in order:
        ids = blocks[b]
        idset = set(ids)
        indeg_i = {i: 0 for i in ids}
        succ_i = {i: [] for i in ids}
        for s, d, _, _ in E:
            if s in idset and d in idset:
                succ_i[s].append(d)
                indeg_i[d] += 1
        queue = sorted((i for i in ids if indeg_i[i] == 0), key=lambda i: (nodes[i]["x"], i))
        depth = {i: 0 for i in queue}
        k = 0
        while k < len(queue):
            i = queue[k]
            k += 1
            for d in succ_i[i]:
                depth[d] = max(depth.get(d, 0), depth[i] + 1)
                indeg_i[d] -= 1
                if indeg_i[d] == 0:
                    queue.append(d)
        ncols = max(depth.get(i, 0) for i in ids) + 1
        for i in ids:
            gcol[i] = offset + depth.get(i, 0)
        for c in range(offset, offset + ncols):
            col_block[c] = b
        offset += ncols
    ncol = offset

    N = {i: dict(nodes[i]) for i in nodes}
    dummies, chains = {}, []
    for s, d, key, fixed in E:
        chain = [s]
        if not fixed and gcol[d] - gcol[s] > 1:
            ends = (nodes[s]["block"], nodes[d]["block"])
            for c in range(gcol[s] + 1, gcol[d]):
                did = f"~{key}@{c}"
                if did not in dummies:
                    own = col_block[c] in ends      # a lane inside its own source / target
                    parent = col_block[c] if own and col_block[c].startswith("frame:") else None
                    dummies[did] = {"parent": parent, "col": c, "bus": not own, "key": key}
                    gcol[did] = c
                    N[did] = {"w": 16.0, "h": 16.0, "x": 0.0, "y": N[s]["y"],
                              "block": col_block[c], "dummy": True, "bus": not own}
                chain.append(did)
        chain.append(d)
        chains.append(chain)
    preds = {i: [] for i in N}
    succs = {i: [] for i in N}
    seen = set()
    for ch in chains:
        for a, b in zip(ch, ch[1:]):
            if (a, b) not in seen:
                seen.add((a, b))
                preds[b].append(a)
                succs[a].append(b)

    cols = {c: [] for c in range(ncol)}
    for i in N:
        cols[gcol[i]].append(i)
    for c in cols:
        cols[c].sort(key=lambda i: (N[i].get("bus", False), -N[i]["y"], i))

    def index():
        return {i: k for c in cols for k, i in enumerate(cols[c])}

    def crossings():
        idx = index()
        total = 0
        for c in range(ncol - 1):
            segs = sorted((idx[a], idx[b]) for a in cols[c] for b in succs[a] if gcol[b] == c + 1)
            for k in range(len(segs)):
                for m in range(k + 1, len(segs)):
                    if segs[k][0] < segs[m][0] and segs[k][1] > segs[m][1]:
                        total += 1
        return total

    def sort_col(c, nb):
        idx = index()

        def key(i):
            if N[i].get("bus"):
                return (1, 0.0, i)
            near = [idx[j] for j in nb[i] if not N[j].get("bus")]
            return (0, sum(near) / len(near) if near else float(idx[i]), "")
        cols[c].sort(key=key)

    best = (crossings(), {c: list(v) for c, v in cols.items()})
    for _ in range(sweeps):
        for c in range(1, ncol):
            sort_col(c, preds)
        for c in range(ncol - 2, -1, -1):
            sort_col(c, succs)
        n = crossings()
        if n < best[0]:
            best = (n, {c: list(v) for c, v in cols.items()})
    cols = best[1]

    def gap(a, b):
        return 10.0 if N[a].get("dummy") and N[b].get("dummy") else gap_y
    top = {}
    for c in range(ncol):
        y = 0.0
        for i in cols[c]:
            if N[i].get("bus"):
                continue
            top[i] = y
            y -= N[i]["h"] + gap_y

    def center(i):
        return top[i] - N[i]["h"] / 2
    for it in range(6):
        fwd = it % 2 == 0
        for c in (range(ncol) if fwd else range(ncol - 1, -1, -1)):
            nb = preds if fwd else succs
            prev = None
            for i in cols[c]:
                if N[i].get("bus"):
                    continue
                near = [j for j in nb[i] if j in top]
                t = (sum(center(j) for j in near) / len(near) + N[i]["h"] / 2) if near else top[i]
                if prev is not None:
                    t = min(t, top[prev] - N[prev]["h"] - gap(prev, i))
                top[i] = t
                prev = i
    if top:
        shift = max(top.values())
        for i in top:
            top[i] -= shift
    # bus lanes: one straight line per wire bundle, below everything
    bottom = min((top[i] - N[i]["h"] for i in top), default=0.0)
    lanes = {}
    for did in sorted(dummies, key=lambda d: (dummies[d]["col"], d)):
        lanes.setdefault(dummies[did]["key"], len(lanes))
    for did, info in dummies.items():
        if info["bus"]:
            top[did] = bottom - 80.0 - 40.0 * lanes[info["key"]]

    colw = {c: max((N[i]["w"] for i in cols[c]), default=0.0) for c in range(ncol)}
    xs, x = {}, 0.0
    for c in range(ncol):
        if c > 0:
            if col_block[c] == col_block[c - 1]:
                x += gap_x
            elif col_block[c].startswith("frame:") and col_block[c - 1].startswith("frame:"):
                x += block_gap
            else:
                x += gap_x * 1.5
        xs[c] = x
        x += colw[c]
    pos, widths = {}, {}
    for i in N:
        c = gcol[i]
        pos[i] = (xs[c], top[i])
        if N[i].get("dummy"):
            dummies[i]["x2"] = max(xs[c], xs[c] + colw[c] - N[i]["w"])
        else:
            widths[i] = colw[c] if uniform else N[i]["w"]
    return {"pos": pos, "widths": widths, "order": order, "dummies": dummies,
            "chains": chains, "crossings": best[0]}


def _wire_metrics(rects, links):
    """(crossings, wires behind nodes) for straight wires between node sides:
    rects {id: (x, y_top, w, h)}, links [(src, dst)]. Wires sharing a node
    don't count as crossing; reroutes (w < 20) are not obstacles."""
    segs = []
    for s, d in links:
        if s in rects and d in rects:
            a, b = rects[s], rects[d]
            segs.append((s, d, (a[0] + a[2], a[1] - a[3] / 2), (b[0], b[1] - b[3] / 2)))

    def orient(p, q, r):
        return (q[0] - p[0]) * (r[1] - p[1]) - (q[1] - p[1]) * (r[0] - p[0])
    crossings = 0
    for k in range(len(segs)):
        s1, d1, p1, q1 = segs[k]
        for m in range(k + 1, len(segs)):
            s2, d2, p2, q2 = segs[m]
            if {s1, d1} & {s2, d2}:
                continue
            if (orient(p1, q1, p2) * orient(p1, q1, q2) < 0
                    and orient(p2, q2, p1) * orient(p2, q2, q1) < 0):
                crossings += 1
    behind = []
    for s, d, p, q in segs:
        for i, (x, y, w, h) in rects.items():
            if i in (s, d) or w < 20:
                continue
            for t in (j / 24.0 for j in range(1, 24)):
                px, py = p[0] + (q[0] - p[0]) * t, p[1] + (q[1] - p[1]) * t
                if x + 2 < px < x + w - 2 and y - h + 2 < py < y - 2:
                    behind.append([s, d, i])
                    break
    return crossings, behind


def _rect_overlaps(rects, pad=0.0):
    """Pairs of overlapping rects {id: (x, y_top, w, h)} (y up)."""
    ids = sorted(rects)
    out = []
    for k, a in enumerate(ids):
        ax, ay, aw, ah = rects[a]
        for b in ids[k + 1:]:
            bx_, by, bw, bh = rects[b]
            if (ax < bx_ + bw + pad and bx_ < ax + aw + pad
                    and ay - ah < by + pad and by - bh < ay + pad):
                out.append([a, b])
    return out


def _plan_tiles(rects, view_w, view_h):
    """Split node rects {id: (x, y_top, w, h)} into groups that each fit a
    view_w x view_h window: a grid over their joint bounds, each node in the
    cell of its centre. Groups come top row first, left to right."""
    if not rects:
        return []
    x0 = min(r[0] for r in rects.values())
    x1 = max(r[0] + r[2] for r in rects.values())
    y1 = max(r[1] for r in rects.values())
    y0 = min(r[1] - r[3] for r in rects.values())
    cols = max(1, math.ceil((x1 - x0) / max(view_w, 1.0) - 1e-9))
    rows = max(1, math.ceil((y1 - y0) / max(view_h, 1.0) - 1e-9))
    cw, ch = (x1 - x0) / cols, (y1 - y0) / rows
    cells = {}
    for i, (x, y, w, h) in rects.items():
        c = min(cols - 1, int((x + w / 2 - x0) / cw)) if cw > 0 else 0
        r = min(rows - 1, int((y1 - (y - h / 2)) / ch)) if ch > 0 else 0
        cells.setdefault((r, c), []).append(i)
    return [sorted(cells[k]) for k in sorted(cells)]


def _split_group_inputs(tree, hide_unused=True):
    """One Group Input inside each frame that uses the group's inputs, wired
    to the same sockets (so no wire crosses the graph); unused sockets hidden;
    a Group Input outside the frames that ends up unused is removed."""
    gis = [n for n in tree.nodes if n.bl_idname == "NodeGroupInput"]
    if not gis:
        return []
    own, made = {}, []
    for g in gis:
        top = _top_frame(g)
        if top is not None:
            own.setdefault(top.name, g)
    outer = [g for g in gis if _top_frame(g) is None]
    for g in outer:
        todo = [(lk.from_socket.identifier, _ref(lk.to_socket), lk.to_node.name)
                for lk in tree.links if lk.from_node == g and not lk.to_socket.is_multi_input]
        for ident, to_ref, to_name in todo:   # (re-plugging a multi-input changes join order)
            top = _top_frame(tree.nodes[to_name])
            if top is None:
                continue
            gi = own.get(top.name)
            if gi is None:
                gi = tree.nodes.new("NodeGroupInput")
                gi.parent = top
                tx, ty = _node_abs(tree.nodes[to_name])
                _node_set_abs(gi, tx - 220, ty)
                own[top.name] = gi
                made.append(gi.name)
            if _get(tree, (gi.name, ident, True)) is None:
                continue
            _link(tree, (gi.name, ident, True), to_ref)   # replaces the old link into this input
    if hide_unused:
        for g in tree.nodes:
            if g.bl_idname == "NodeGroupInput":
                for s in g.outputs:
                    s.hide = not s.is_linked
    for g in outer:
        if not any(s.is_linked for s in g.outputs):
            tree.nodes.remove(g)
    return made


def _node_rects(tree, fac):
    rects = {}
    for n in tree.nodes:
        if n.type == "FRAME":
            continue
        x, y = _node_abs(n)
        w, h = _node_size(n, fac)
        rects[n.name] = (x, y, w, h)
    return rects


# input nodes that cost nothing to have twice: a frame gets its own copy
# instead of a wire from across the graph (a chain of them is copied whole,
# e.g. Self Object -> Object Info)
SOURCE_NODES = {
    "GeometryNodeSelfObject", "GeometryNodeInputSceneTime", "GeometryNodeInputPosition",
    "GeometryNodeInputIndex", "GeometryNodeInputNormal", "GeometryNodeInputID",
    "GeometryNodeInputNamedAttribute", "GeometryNodeObjectInfo", "GeometryNodeCollectionInfo",
    "GeometryNodeInputRadius", "GeometryNodeSplineParameter", "GeometryNodeIsViewport",
    "GeometryNodeInputActiveCamera", "GeometryNodeInputMaterial", "GeometryNodeInputObject",
    "FunctionNodeInputVector", "FunctionNodeInputInt", "FunctionNodeInputBool",
    "FunctionNodeInputColor", "FunctionNodeInputString", "ShaderNodeValue",
    "ShaderNodeTexCoord", "ShaderNodeNewGeometry", "ShaderNodeUVMap", "ShaderNodeAttribute",
    "ShaderNodeObjectInfo", "CompositorNodeTime",
}
_NODE_NO_COPY = {"rna_type", "name", "location", "location_absolute", "parent", "select",
                 "dimensions", "type", "bl_idname", "bl_label", "bl_description", "bl_icon",
                 "bl_static_type", "bl_width_default", "bl_width_min", "bl_width_max",
                 "bl_height_default", "bl_height_min", "bl_height_max", "internal_links",
                 "inputs", "outputs"}


def _is_source(n, depth=0):
    if n.bl_idname not in SOURCE_NODES or depth > 3:
        return False
    return all(_is_source(lk.from_node, depth + 1) for s in n.inputs for lk in s.links)


def _clone_node(tree, n):
    """A copy of a node: its settings, socket values and hidden sockets."""
    c = tree.nodes.new(n.bl_idname)
    for p in n.bl_rna.properties:
        k = p.identifier
        if p.is_readonly or k in _NODE_NO_COPY or p.type == "COLLECTION":
            continue
        try:
            setattr(c, k, getattr(n, k))
        except Exception:
            pass
    for socks, csocks in ((n.inputs, c.inputs), (n.outputs, c.outputs)):
        for i, sk in enumerate(socks):
            if i >= len(csocks):
                break
            if hasattr(sk, "default_value"):
                try:
                    csocks[i].default_value = sk.default_value
                except Exception:
                    pass
            csocks[i].hide = sk.hide
    return c


def _ref(sk):
    """A socket by name: (node name, identifier, is_output). Blender rebuilds
    sockets (reroutes change type, nodes update) when links change, so a
    socket handle held across a link change can point at freed memory; refs
    are looked up fresh right before each link."""
    return (sk.node.name, sk.identifier, sk.is_output)


def _get(tree, ref):
    n = tree.nodes.get(ref[0])
    if n is None:
        return None
    return next((s for s in (n.outputs if ref[2] else n.inputs) if s.identifier == ref[1]), None)


def _link(tree, a, b):
    """Link two refs (a link into a one-link input replaces the old one)."""
    sa, sb = _get(tree, a), _get(tree, b)
    if sa is None or sb is None:
        raise RuntimeError(f"socket gone while rewiring: {a} -> {b}")
    return tree.links.new(sa, sb)


def _socket_like(sockets, ref):
    return next((s for s in sockets if s.identifier == ref.identifier), None)


def _localize_sources(tree):
    """Local supply: a cheap input node (or chain, SOURCE_NODES) used in
    another frame gets a copy inside that frame, so no wire crosses the graph
    to reach it. Originals left without a consumer are removed, and frames
    left empty by that too. Multi-input sockets are never re-plugged."""
    clones, made, involved = {}, [], set()

    def clone_into(n, frame):
        key = (n.name, frame.name)
        if key in clones:
            return clones[key]
        c = _clone_node(tree, n)
        c.parent = frame
        clones[key] = c
        made.append(c.name)
        involved.add(n.name)
        ups = [(i, lk.from_node.name, lk.from_socket.identifier)
               for i, sk in enumerate(n.inputs) for lk in sk.links]
        cname = c.name
        for i, up_name, ident in ups:
            up = clone_into(tree.nodes[up_name], frame)
            cin = tree.nodes[cname].inputs
            if i < len(cin):
                _link(tree, (up.name, ident, True), _ref(cin[i]))
        return tree.nodes[cname]
    todo = [(lk.from_node.name, lk.from_socket.identifier, _ref(lk.to_socket), lk.to_node.name)
            for lk in tree.links
            if _is_source(lk.from_node) and not lk.to_socket.is_multi_input]
    for src_name, ident, to_ref, to_name in todo:
        src, dst = tree.nodes.get(src_name), tree.nodes.get(to_name)
        if src is None or dst is None:
            continue
        fs, fd = _top_frame(src), _top_frame(dst)
        if fd is None or fs == fd:
            continue
        c = clone_into(src, fd)
        if _get(tree, (c.name, ident, True)) is None:
            continue
        _link(tree, (c.name, ident, True), to_ref)    # replaces the old link into this input
    removed, frames_hit = [], set()
    changed = True
    while changed:
        changed = False
        for name in list(involved):
            n = tree.nodes.get(name)
            if n is not None and not any(o.is_linked for o in n.outputs):
                top = _top_frame(n)
                if top is not None:
                    frames_hit.add(top.name)
                tree.nodes.remove(n)
                involved.discard(name)
                removed.append(name)
                changed = True
    frames_removed = []
    for fname in frames_hit:
        f = tree.nodes.get(fname)
        if f is not None and not any(m.type != "FRAME" for m in _frame_members(f, tree)):
            frames_removed.append(f.label or f.name)
            tree.nodes.remove(f)
    return {"copies": made, "removed": removed, "frames_removed": frames_removed}


def _collapse_reroutes(tree):
    """Unlabeled reroutes are wiring, not meaning: remove them and wire each
    one's source straight to its targets (the routing is redone). A multi-input
    socket it feeds (Join ...) is re-plugged whole, so the join order stays."""
    n = 0
    while True:
        r = next((x for x in tree.nodes if x.type == "REROUTE" and not x.label), None)
        if r is None:
            return n
        me = _ref(r.outputs[0])
        outs = [(_ref(lk.to_socket), lk.to_socket.is_multi_input) for lk in r.outputs[0].links]
        src = _ref(r.inputs[0].links[0].from_socket) if r.inputs[0].is_linked else None
        # link first (replaces the link from the reroute), remove after
        for to, multi in outs:
            if multi:
                _replug_multi(tree, to, {me: src})
            elif src is not None:
                _link(tree, src, to)
        tree.nodes.remove(r)
        n += 1


def _replug_multi(tree, to, subst):
    """Re-plug a multi-input socket with some sources swapped ({old ref: new ref
    or None to drop}), keeping the join order (highest multi_input_sort_id
    first; the last link made comes first)."""
    sock = _get(tree, to)
    order = [_ref(lk.from_socket) for lk in sorted(
        (lk for lk in tree.links if lk.to_socket == sock),
        key=lambda lk: -getattr(lk, "multi_input_sort_id", 0))]
    while True:                        # unplug all, looked up fresh each time
        sock = _get(tree, to)
        if sock is None or not sock.is_linked:
            break
        tree.links.remove(sock.links[0])
    for s in reversed(order):
        s = subst.get(s, s)
        if s is not None:
            _link(tree, s, to)


def _arrange_nodes(tree, split_inputs=True, hide_unused=True, local_sources=True, route=True):
    """Transactional: the whole cleanup runs on a hidden copy of the tree
    first; only when that succeeds does it run on the real tree, so a failure
    never leaves the user's graph half-changed."""
    tree = _node_tree_of(tree)
    busy = _user_interacting()
    if busy:
        raise RuntimeError(f"the user is in the middle of an interaction in Blender ({busy}); "
                           "moving or removing nodes under it can crash Blender. Try again "
                           "in a few seconds.")
    kw = dict(split_inputs=split_inputs, hide_unused=hide_unused,
              local_sources=local_sources, route=route)
    try:
        trial = tree.copy()        # a material's own tree can't be copied: no trial run
    except Exception:
        trial = None
    if trial is not None:
        try:
            _arrange_steps(trial, **kw)
        except Exception as e:
            raise RuntimeError(f"arrange_nodes stopped on a copy, the graph is unchanged: {e}")
        finally:
            try:
                bpy.data.node_groups.remove(trial)
            except Exception:
                pass
    return _arrange_steps(tree, **kw)


class _Step:
    """Names the step that failed in an arrange error."""

    def __init__(self):
        self.name = "start"

    def __call__(self, name):
        self.name = name


def _arrange_steps(tree, split_inputs=True, hide_unused=True, local_sources=True, route=True):
    step = _Step()
    try:
        return _arrange_body(tree, step, split_inputs, hide_unused, local_sources, route)
    except Exception as e:
        raise RuntimeError(f"{type(e).__name__} at '{step.name}': {e}".strip())


def _arrange_body(tree, step, split_inputs, hide_unused, local_sources, route):
    before = _node_report(tree)
    step("collapse old reroutes")
    collapsed = _collapse_reroutes(tree) if route else 0
    step("one Group Input per frame")
    made = _split_group_inputs(tree, hide_unused) if split_inputs else []
    step("local copies of input nodes")
    local = _localize_sources(tree) if local_sources else {}
    step("layout")
    fac = _node_fac(tree)
    nodes = {}
    for n in tree.nodes:
        if n.type == "FRAME":
            continue
        top = _top_frame(n)
        x, y = _node_abs(n)
        w, h = _node_size(n, fac)
        nodes[n.name] = {"w": w, "h": h, "x": x, "y": y,
                         "block": f"frame:{top.name}" if top is not None else f"node:{n.name}",
                         "first": n.bl_idname == "NodeGroupInput",
                         "last": n.bl_idname == "NodeGroupOutput"}
    links = [lk for lk in tree.links if lk.from_node.name in nodes and lk.to_node.name in nodes]
    edges = [(lk.from_node.name, lk.to_node.name,
              f"{lk.from_node.name}\x1f{lk.from_socket.identifier}", not route) for lk in links]
    link_refs = [(_ref(lk.from_socket), _ref(lk.to_socket)) for lk in links]
    # multi-input sockets (Join ...): their link order is the join order, highest
    # multi_input_sort_id first; routed wires are re-plugged in that same order
    multi_order = {}
    for lk in links:
        if lk.to_socket.is_multi_input:
            multi_order.setdefault(_ref(lk.to_socket), []).append(
                (getattr(lk, "multi_input_sort_id", 0), _ref(lk.from_socket)))
    L = _layout_layered(nodes, edges)
    step("create lane reroutes")
    rr, n_rr = {}, 0      # lane -> (entry reroute, exit reroute or None)
    for did, info in L["dummies"].items():
        pair = []
        for _ in range(2 if info["x2"] > L["pos"][did][0] + 1 else 1):
            r = tree.nodes.new("NodeReroute")
            if info["parent"]:
                r.parent = tree.nodes[info["parent"].split(":", 1)[1]]
            pair.append(r.name)
            n_rr += 1
        if len(pair) == 2:
            _link(tree, (pair[0], "Output", True), (pair[1], "Input", False))
        rr[did] = pair
    fed = set()          # lane entries already fed (one trunk per output)
    multi_new = {}       # multi-input socket -> {original source: new source}
    for (src, to), chain in zip(link_refs, L["chains"]):
        if len(chain) <= 2:
            continue
        step(f"route {src[0]}.{src[1]} -> {to[0]}.{to[1]}")
        prev = src
        for did in chain[1:-1]:
            first, last = rr[did][0], rr[did][-1]
            if first not in fed:
                _link(tree, prev, (first, "Input", False))
                fed.add(first)
            prev = (last, "Output", True)
        if to in multi_order:
            multi_new.setdefault(to, {})[src] = prev
        else:
            _link(tree, prev, to)      # replaces the direct link (routed inputs take one link)
    for to, repl in multi_new.items():
        step(f"re-plug {to[0]}.{to[1]} in join order")
        _replug_multi(tree, to, repl)
    step("hide unused outputs of copies")
    for name in local.get("copies", []):      # copies show only what they feed
        c = tree.nodes.get(name)
        if c is not None:
            for o in c.outputs:
                o.hide = not o.is_linked
    for f in tree.nodes:
        if f.type == "FRAME":
            _safe_set(f, "shrink", True)   # the frame fits its nodes again
    step("positions and widths")
    for i, (x, y) in L["pos"].items():
        if i in rr:
            _node_set_abs(tree.nodes[rr[i][0]], x, y)
            if len(rr[i]) == 2:
                _node_set_abs(tree.nodes[rr[i][1]], L["dummies"][i]["x2"], y)
        else:
            _node_set_abs(tree.nodes[i], x, y)
    for i, w in L["widths"].items():
        n = tree.nodes[i]
        if n.type != "REROUTE" and abs(n.width - w) > 1:
            _safe_set(n, "width", w)

    def label(b):
        kind, name = b.split(":", 1)
        nd = tree.nodes.get(name)
        return (nd.label or nd.name) if nd is not None else name
    after = _node_report(tree)
    out = {"tree": tree.name, "order": [label(b) for b in L["order"]],
           "reroutes_added": n_rr, "old_reroutes_collapsed": collapsed,
           "group_inputs_added": made, "local_copies": local.get("copies", []),
           "removed_unused_sources": local.get("removed", []),
           "frames_removed_empty": local.get("frames_removed", []),
           "before": {k: before[k] for k in ("crossings", "behind_nodes", "overlaps_n")},
           "after": {k: after[k] for k in ("crossings", "behind_nodes", "overlaps_n")},
           "issues_left": after["issues"], "measured": bool(fac)}
    if not fac:
        out["note"] = ("node sizes were estimated (this tree has not been drawn yet): "
                       "show it once (shot --mode editor --target ...) and run again "
                       "for exact spacing")
    return out


def _node_report(tree):
    """What makes a node graph hard to follow, as data."""
    tree = _node_tree_of(tree)
    fac = _node_fac(tree)
    rects = _node_rects(tree, fac)
    frames = [n for n in tree.nodes if n.type == "FRAME"]
    free = [n.name for n in tree.nodes
            if n.parent is None and n.type not in ("FRAME", "REROUTE")
            and n.bl_idname not in ZONE_NODES
            and n.bl_idname not in ("NodeGroupInput", "NodeGroupOutput")]
    unlabeled = [n.name for n in tree.nodes if n.bl_idname in GENERIC_NODES and not n.label]
    backward, long_links, pairs = [], 0, []
    for lk in tree.links:
        a, b = rects.get(lk.from_node.name), rects.get(lk.to_node.name)
        if not a or not b:
            continue
        pairs.append((lk.from_node.name, lk.to_node.name))
        if b[0] < a[0] - 1:
            backward.append([lk.from_node.name, lk.to_node.name])
        if abs(b[0] - (a[0] + a[2])) > 2000:
            long_links += 1
    overlaps = _rect_overlaps({k: v for k, v in rects.items() if v[2] >= 20})
    crossings, behind = _wire_metrics(rects, pairs)
    issues = []
    if overlaps:
        issues.append(f"{len(overlaps)} overlapping node pairs")
    if behind:
        issues.append(f"{len(behind)} wires pass behind nodes")
    if crossings:
        issues.append(f"{crossings} wire crossings")
    if backward:
        issues.append(f"{len(backward)} links run right-to-left")
    if free:
        issues.append(f"{len(free)} nodes outside every frame")
    if unlabeled:
        issues.append(f"{len(unlabeled)} math/compare/switch nodes without a label")
    if any(not f.label for f in frames):
        issues.append("frames without a label")
    if long_links:
        issues.append(f"{long_links} links longer than 2000 units")
    return {"tree": tree.name, "nodes": len(rects), "links": len(tree.links),
            "frames": [{"label": f.label, "name": f.name,
                        "nodes": sum(1 for m in _frame_members(f, tree) if m.type != "FRAME")}
                       for f in sorted(frames, key=lambda f: _node_abs(f)[0])],
            "crossings": crossings, "behind_nodes": len(behind),
            "behind_examples": behind[:8], "overlaps_n": len(overlaps),
            "outside_frames": free, "unlabeled": unlabeled, "overlaps": overlaps,
            "backward_links": backward, "long_links": long_links,
            "measured": bool(fac), "issues": issues, "readable": not issues}


def _slug(s, n=40):
    return re.sub(r"[^A-Za-z0-9]+", "_", str(s)).strip("_")[:n] or "x"


def _node_targets(tree, args):
    """[(label, [nodes])] to show close up: every top-level frame (left to
    right) for --tiles, or the frames / nodes named by --zoom (labels, names
    or globs, case-insensitive)."""
    tops = [f for f in tree.nodes if f.type == "FRAME" and f.parent is None]

    def fx(f):
        mem = [m for m in _frame_members(f, tree) if m.type != "FRAME"]
        return min((_node_abs(m)[0] for m in mem), default=_node_abs(f)[0])
    tops.sort(key=fx)
    zoom = args.get("zoom")
    if not zoom:
        if not tops:
            return [("graph", [n for n in tree.nodes if n.type != "FRAME"])]
        return [(f.label or f.name, _frame_members(f, tree) + [f]) for f in tops]
    items = zoom if isinstance(zoom, (list, tuple)) else str(zoom).split(",")
    out = []
    for item in (i.strip() for i in items):
        if not item:
            continue
        pat = item.lower()

        def hit(n):
            for s in (n.label, n.name):
                s = (s or "").lower()
                if s and (fnmatch.fnmatchcase(s, pat) or s.startswith(pat)):
                    return True
            return False
        frames = [f for f in tree.nodes if f.type == "FRAME" and hit(f)]
        for f in frames:
            out.append((f.label or f.name, _frame_members(f, tree) + [f]))
        nodes = [n for n in tree.nodes if n.type != "FRAME" and hit(n)]
        if nodes:
            out.append((item, nodes))
        if not frames and not nodes:
            raise ValueError(f"--zoom {item!r}: no frame or node with that label or name in "
                             f"{tree.name!r}")
    return out


def _view_px_per_unit(region, fac):
    try:
        v2d = region.view2d
        a = v2d.view_to_region(0.0, 0.0, clip=False)
        b = v2d.view_to_region(1000.0, 0.0, clip=False)
        return (b[0] - a[0]) / 1000.0 * (fac or 1.0)
    except Exception:
        return None


def _crop_png(path, x0, y0, x1, y1):
    """Crop a PNG to a pixel rect (x from the left, y from the bottom, as
    Blender stores pixels). Returns the new path (the old file is removed)."""
    import numpy as np
    img = bpy.data.images.load(path, check_existing=False)
    try:
        w, h = img.size
        px = np.empty(w * h * 4, dtype=np.float32)
        img.pixels.foreach_get(px)
    finally:
        bpy.data.images.remove(img)
    x0, y0 = max(0, int(x0)), max(0, int(y0))
    x1, y1 = min(w, int(x1)), min(h, int(y1))
    if x1 - x0 < 64 or y1 - y0 < 64:
        return path
    sub = np.ascontiguousarray(px.reshape(h, w, 4)[y0:y1, x0:x1])
    out = bpy.data.images.new("agent_crop", x1 - x0, y1 - y0, alpha=True)
    try:
        out.pixels.foreach_set(sub.ravel())
        _shot_counter[0] += 1
        new = os.path.join(tempfile.gettempdir(),
                           f"agent_crop_{os.getpid()}_{_shot_counter[0]}.png")
        out.filepath_raw = new
        out.file_format = "PNG"
        out.save()
    finally:
        bpy.data.images.remove(out)
    try:
        os.remove(path)
    except OSError:
        pass
    return new


def _node_detail_shots(win, area, args, target=None, tree=None, capture=None):
    """Close-ups in the node editor: zoom on each target's nodes in turn and
    crop the capture to them; a target too big for one readable picture is
    split into tiles. Selection and view are restored. capture() returns
    (png path, (x, y) of the image's bottom-left corner in the window).
    Returns (shots_b64, info)."""
    sp = area.spaces.active
    tree = getattr(sp, "edit_tree", None) or tree or getattr(sp, "node_tree", None)
    if tree is None:
        raise ValueError("the node editor shows no node tree")
    if target and tree.name != target and getattr(tree, "type", "") == "GEOMETRY":
        raise ValueError(f"the editor shows {tree.name!r}, not {target!r}")
    region = next((r for r in area.regions if r.type == "WINDOW"), None)
    _redraw_window(win)   # node sizes are measured from the last draw
    measured = _node_fac(tree)
    fac = measured
    if not fac:
        try:
            s = bpy.context.preferences.system
            fac = float(s.ui_scale) * float(getattr(s, "pixel_size", 1.0) or 1.0)
        except Exception:
            fac = 1.0
    capture = capture or (lambda: (_checked_capture(), (0, 0)))
    # text_scale = pixels per location unit in the PNG the agent gets (after
    # the crop and the downscale to max_width): 1.0 reads like Blender's UI at
    # 100 %. A tile is at most max_width / readable units wide (so the downscale
    # keeps the text size) and at most what the region shows at that zoom.
    max_w = _shot_max_width[0]
    readable = float(args.get("readable") or 1.0)
    out_w = min(region.width, max_w) if max_w else region.width
    view_w = out_w / readable * 0.9
    view_h = region.height / readable * 0.85
    targets = _node_targets(tree, args)
    cap = int(args.get("max_tiles") or NODE_TILES_MAX)
    sel = {n.name: n.select for n in tree.nodes}
    active = tree.nodes.active
    shots, info = [], []
    pad = 24
    try:
        for label, members in targets:
            frames_in = [n for n in members if n.type == "FRAME"]
            rects = {}
            for n in members:
                if n.type == "FRAME":
                    continue
                x, y = _node_abs(n)
                rects[n.name] = (x, y, *_node_size(n, measured))
            parts = _plan_tiles(rects, view_w, view_h)
            for k, names in enumerate(parts):
                if len(shots) >= cap:
                    info.append({"truncated": f"stopped at {cap} images; use --zoom for the rest"})
                    raise StopIteration
                for n in tree.nodes:
                    n.select = False
                shown_nodes = [tree.nodes[nm] for nm in names]
                if len(parts) == 1:          # whole frame: its label is in the picture
                    shown_nodes += frames_in
                for n in shown_nodes:
                    n.select = True
                with bpy.context.temp_override(window=win, screen=win.screen,
                                               area=area, region=region):
                    bpy.ops.node.view_selected()
                _redraw_window(win)
                zoom = _view_px_per_unit(region, fac)
                path, (ox, oy) = capture()
                # crop to the shown nodes (region px -> image px)
                xs, ys = [], []
                for n in shown_nodes:
                    x, y = _node_abs(n)
                    w, h = (n.dimensions[0] / fac, n.dimensions[1] / fac) \
                        if n.dimensions[0] > 1 else _node_size(n, measured)
                    for vx, vy in ((x, y), (x + w, y - h)):
                        px, py = region.view2d.view_to_region(vx * fac, vy * fac, clip=False)
                        xs.append(px)
                        ys.append(py)
                dx, dy = region.x - ox, region.y - oy
                cx0 = max(min(xs) - pad, 0) + dx
                cx1 = min(max(xs) + pad, region.width) + dx
                cy0 = max(min(ys) - pad, 0) + dy
                cy1 = min(max(ys) + pad, region.height) + dy
                path = _crop_png(path, cx0, cy0, cx1, cy1)
                crop_w = max(1.0, cx1 - cx0)
                down = min(1.0, max_w / crop_w) if max_w else 1.0
                shown = label if len(parts) == 1 else f"{label} ({k + 1}/{len(parts)})"
                img = f"{len(shots) + 1:02d}_{_slug(shown)}"
                shots.append({"label": img, "b64": _png_b64(path)})
                info.append({"image": img, "shows": shown, "nodes": len(names),
                             "text_scale": round(zoom * down, 2) if zoom else None})
    except StopIteration:
        pass
    finally:
        for n in tree.nodes:
            if n.name in sel:
                n.select = sel[n.name]
        try:
            tree.nodes.active = active
        except Exception:
            pass
        try:
            with bpy.context.temp_override(window=win, screen=win.screen,
                                           area=area, region=region):
                bpy.ops.node.view_all()
        except Exception:
            pass
    return shots, info


# ---- exec helpers: `agent` in the exec namespace -----------------------------

class _AgentHelpers:
    """Blender 5 API traps, solved once. In exec code: agent.<name>(...)."""

    def scene(self, name=None):
        return bpy.data.scenes[name] if name else _window_scene()

    def fcurves(self, idblock=None):
        """All fcurves of an ID's action (layered actions in Blender 5)."""
        return [fc for _, fc in _action_fcurve_pairs(idblock or self.scene())]

    def keys(self, idblock, match=None):
        """{"data_path[index]": [[frame, value], ...]} for an ID's keyframes;
        match: regex on the data path."""
        rx = re.compile(match) if match else None
        out = {}
        for _, fc in _action_fcurve_pairs(idblock):
            if rx is None or rx.search(fc.data_path):
                out[f"{fc.data_path}[{fc.array_index}]"] = [
                    [round(k.co[0], 3), k.co[1]] for k in fc.keyframe_points]
        return out

    def clear_keys(self, idblock, match=None, start=None, end=None):
        """Remove keyframes of an ID (match: regex on the data path). With
        start/end only keys in that frame range go; otherwise whole fcurves.
        Returns how many keys (range) or fcurves were removed."""
        rx = re.compile(match) if match else None
        n = 0
        for coll, fc in _action_fcurve_pairs(idblock):
            if rx is not None and not rx.search(fc.data_path):
                continue
            if start is None and end is None:
                coll.remove(fc)
                n += 1
                continue
            lo = float("-inf") if start is None else start
            hi = float("inf") if end is None else end
            for k in reversed(list(fc.keyframe_points)):
                if lo <= k.co[0] <= hi:
                    fc.keyframe_points.remove(k)
                    n += 1
            fc.update()
        return n

    def strip_keys(self, name, scene=None):
        """{property: [[frame, value], ...]} for one strip."""
        return _strip_keys(self.scene(scene)).get(name, {})

    def clear_strip_keys(self, name, scene=None, prop=None):
        """Remove a strip's keyframes (optionally only one property). Returns count."""
        n = 0
        for coll, fc in _action_fcurve_pairs(self.scene(scene)):
            if _strip_of_path(fc.data_path) == name and (prop is None or fc.data_path.endswith(prop)):
                coll.remove(fc)
                n += 1
        return n

    def shift_strips(self, frames, names=None, scene=None):
        """Move strips by `frames`. Blender moves a strip's keyframes with it;
        this checks that and only shifts keys that did not follow."""
        sc = self.scene(scene)
        frames = int(frames)
        chosen = [s for s in _strips_of(sc) if names is None or s.name in names]
        before = {s.name: {p: [k[0] for k in v] for p, v in _strip_keys(sc).get(s.name, {}).items()}
                  for s in chosen}
        for s in sorted(chosen, key=lambda s: s.frame_final_start, reverse=frames > 0):
            s.frame_start += frames
        fixed = []
        after = _strip_keys(sc)
        for coll, fc in _action_fcurve_pairs(sc):
            owner = _strip_of_path(fc.data_path)
            if owner not in before:
                continue
            prop = fc.data_path.rsplit("].", 1)[-1] + (f"[{fc.array_index}]" if fc.array_index else "")
            old = before[owner].get(prop)
            new = [k[0] for k in after.get(owner, {}).get(prop, [])]
            if old and new and abs(new[0] - old[0]) < 0.5:     # keys stayed: move them
                for k in fc.keyframe_points:
                    k.co[0] += frames
                    k.handle_left[0] += frames
                    k.handle_right[0] += frames
                fc.update()
                fixed.append(f"{owner}.{prop}")
        return {"moved": [s.name for s in chosen], "keys_shifted_by_helper": fixed}

    def retime(self, knots, ids=None, dry_run=False):
        """Warp animation time: knots = [(old_frame, new_frame), ...], increasing
        in both; frames between knots are mapped linearly, frames outside are
        shifted by the nearest end's offset. Moves every keyframe and its handles
        in every action (layered actions included) or only those of `ids`
        (objects / ID blocks). Returns counts plus the warped frame range."""
        kn = sorted((float(a), float(b)) for a, b in knots)
        if len(kn) < 2:
            raise ValueError("retime needs at least two knots")
        for (a0, b0), (a1, b1) in zip(kn, kn[1:]):
            if a1 <= a0 or b1 <= b0:
                raise ValueError(f"knots must increase in both columns: {(a0, b0)} -> {(a1, b1)}")

        def F(t):
            if t <= kn[0][0]:
                return t + kn[0][1] - kn[0][0]
            if t >= kn[-1][0]:
                return t + kn[-1][1] - kn[-1][0]
            for (a0, b0), (a1, b1) in zip(kn, kn[1:]):
                if a0 <= t <= a1:
                    return b0 + (b1 - b0) * (t - a0) / (a1 - a0)
            return t

        if ids is None:
            actions = list(bpy.data.actions)
        else:
            actions = []
            for idb in ids:
                ad = getattr(idb, "animation_data", None)
                if ad and ad.action and ad.action not in actions:
                    actions.append(ad.action)
        n_keys, n_curves = 0, 0
        for act in actions:
            curves = []
            legacy = getattr(act, "fcurves", None)
            if legacy is not None:
                try:
                    curves += list(legacy)
                except TypeError:
                    pass
            for layer in getattr(act, "layers", []) or []:
                for st in getattr(layer, "strips", []) or []:
                    for cb in getattr(st, "channelbags", []) or []:
                        curves += list(cb.fcurves)
            for fc in curves:
                n_curves += 1
                for k in fc.keyframe_points:
                    n_keys += 1
                    if dry_run:
                        continue
                    # handles go through the same warp, so curve shapes follow it
                    k.handle_left[0] = F(k.handle_left[0])
                    k.handle_right[0] = F(k.handle_right[0])
                    k.co[0] = F(k.co[0])
                if not dry_run:
                    fc.update()
        return {"actions": len(actions), "fcurves": n_curves, "keys": n_keys,
                "dry_run": bool(dry_run), "map": [[a, b] for a, b in kn]}

    def speed_strip(self, name, directory, pattern, source, speed=None, start=1,
                    channel=1, hold=0, scene=None):
        """Image strip that plays a rendered sequence at a varying speed.
        directory + pattern ('sigh_%04d.png'), source=(first, last) frame,
        speed=[(source_frame, speed), ...] (1 = real time, 2 = twice as fast;
        linear between points), hold = extra frames of the last image.
        Replaces a strip of the same name. Returns the source frame of each
        edit frame plus the edit range."""
        sc = self.scene(scene)
        ed = sc.sequence_editor or sc.sequence_editor_create()
        pts = sorted((float(a), float(b)) for a, b in (speed or [(source[0], 1.0)]))
        if any(v <= 0 for _, v in pts):
            raise ValueError("speeds must be > 0")

        def sp(t):
            if t <= pts[0][0]:
                return pts[0][1]
            for (a, va), (b, vb) in zip(pts, pts[1:]):
                if a <= t <= b:
                    return va + (vb - va) * (t - a) / (b - a) if b > a else vb
            return pts[-1][1]

        first, last = int(source[0]), int(source[1])
        src, t = [], float(first)
        while t <= last + 1e-6:
            src.append(int(round(t)))
            t += sp(t)
        if src[-1] != last:
            src.append(last)
        src += [last] * int(hold)
        for s in [x for x in _strips_of(sc) if x.name == name]:
            ed.strips.remove(s) if hasattr(ed, "strips") else ed.sequences.remove(s)
        coll = ed.strips if hasattr(ed, "strips") else ed.sequences
        st = coll.new_image(name, os.path.join(directory, pattern % src[0]),
                            int(channel), int(start))
        for f in src[1:]:
            st.elements.append(pattern % f)
        fps = sc.render.fps / (sc.render.fps_base or 1)
        return {"strip": st.name, "frames": len(src), "seconds": round(len(src) / fps, 2),
                "edit_range": [int(start), int(start) + len(src) - 1], "source_frames": src}

    def arrange_nodes(self, tree, split_inputs=True, hide_unused=True, local_sources=True,
                      route=True):
        """Lay a node graph out so a person can follow it: frames left to right
        in data-flow order (ties keep their current order), nodes in columns
        by data flow inside each frame, nothing overlapping, frames shrunk to
        fit. split_inputs: one Group Input inside each frame that reads the
        group's inputs (no wires across the graph); hide_unused: hide their
        unused sockets. tree: node tree, node-group / material name, material
        or GN modifier. local_sources: a cheap input node (Self Object -> Object
        Info, Scene Time, Position, Named Attribute ...) used in another frame
        gets a copy there instead of a wire across the graph. route: wires run
        column to column through reroutes in their own lanes (never behind a
        node; bundled per output; through other frames on a bus below), old
        unlabeled reroutes are redone; multi-input sockets are never re-plugged.
        Returns before / after crossings, wires behind nodes, overlaps, what was
        added or removed, and whether node sizes were measured (tree drawn)."""
        return _arrange_nodes(tree, split_inputs=split_inputs, hide_unused=hide_unused,
                              local_sources=local_sources, route=route)

    def node_report(self, tree):
        """Read-only: what makes a graph hard to follow — overlaps, links
        running right-to-left, nodes outside frames, math/compare/switch nodes
        without a label, unlabeled frames, very long links. 'readable': True
        when there is nothing to fix."""
        return _node_report(tree)

    def color_strip(self, name, color, channel, start, end, scene=None):
        """Colour strip covering the whole frame (Python-created ones are 1x1 in 5.2)."""
        sc = self.scene(scene)
        ed = sc.sequence_editor or sc.sequence_editor_create()
        s = next((x for x in _strips_of(sc) if x.name == name), None)
        if s is None:
            coll = ed.strips if hasattr(ed, "strips") else ed.sequences
            s = coll.new_effect(name=name, type="COLOR", channel=int(channel),
                                frame_start=int(start), length=int(end) - int(start) + 1)
        s.color = tuple(color)[:3]
        if hasattr(s, "width"):
            s.width = sc.render.resolution_x
            s.height = sc.render.resolution_y
        s.frame_final_end = int(end) + 1
        return s


AGENT_HELPERS = _AgentHelpers()


# ---- filesystem (paths chosen by the gateway, always inside project root) ----

def _cmd_save(args):
    path = args["path"]
    if not args.get("copy", True):
        _state["user_since_load"] = 0           # the new file starts clean
        _state["agent_real_since_load"] = False
    os.makedirs(os.path.dirname(path), exist_ok=True)
    copy = bool(args.get("copy", True))    # False: switch to the new file (save --beside)
    bpy.ops.wm.save_as_mainfile(filepath=path, copy=copy)
    return {"data": {"path": path, "bytes": os.path.getsize(path), "copy": copy,
                     "open_file": bpy.data.filepath}}


def _cmd_export(args):
    path = args["path"]
    fmt = args.get("format", "glb")
    os.makedirs(os.path.dirname(path), exist_ok=True)
    if fmt in ("glb", "gltf"):
        bpy.ops.export_scene.gltf(
            filepath=path, export_format="GLB" if fmt == "glb" else "GLTF")
    elif fmt == "fbx":
        bpy.ops.export_scene.fbx(filepath=path)
    elif fmt == "obj":
        try:
            bpy.ops.wm.obj_export(filepath=path)
        except AttributeError:
            bpy.ops.export_scene.obj(filepath=path)
    else:
        return {"status": "error", "error": f"unsupported format: {fmt}"}
    return {"data": {"path": path, "bytes": os.path.getsize(path)}}


# ---- open another .blend (v9, tier C) --------------------------------------
# The load is deferred to a timer so the response goes out first: loading a
# file replaces bpy.data under the running command. The client then waits
# until the new file reports itself (ping) and shows its status.

def _same_file(a, b):
    return bool(a and b) and os.path.normcase(os.path.abspath(a)) == \
        os.path.normcase(os.path.abspath(b))


def _cmd_open(args):
    path = args.get("path") or ""
    if not os.path.isfile(path):
        return {"status": "error", "error": f"no such .blend: {path}"}
    cur = bpy.data.filepath
    if _same_file(cur, path) and not args.get("revert"):
        return {"data": {"opened": False, "already_open": True, "file": cur,
                         "dirty": bool(bpy.data.is_dirty)}}
    unsaved = args.get("unsaved")          # None | "save" | "discard"
    saved, snapshot = False, None
    # read-only probes leave an undo marker that flags the file as changed;
    # with no user edit and no real agent change since the load, nothing is lost
    only_probes = bool(bpy.data.is_dirty) and _unsaved_is_only_probes()
    if bpy.data.is_dirty and not only_probes:
        if unsaved == "save":
            if not cur:
                return {"status": "error",
                        "error": "the open file was never saved; save it first "
                                 "(save --name X --beside) or open with --discard"}
            bpy.ops.wm.save_mainfile()
            saved = True
        elif unsaved == "discard":
            snap = args.get("snapshot_path")   # chosen by the gateway: keep a copy anyway
            if snap:
                try:
                    os.makedirs(os.path.dirname(snap), exist_ok=True)
                    bpy.ops.wm.save_as_mainfile(filepath=snap, copy=True)
                    snapshot = snap
                except Exception as e:
                    print(f"[studiohand] open: snapshot failed: {e}")
        else:
            return {"status": "error", "unsaved": True,
                    "error": f"{cur or 'the open file'} has unsaved changes: open with "
                             "--save (save it first) or --discard (a copy is kept)"}
    _state["agent_open"] = path

    def _load():
        try:
            win = _first_window()
            if win is not None:
                with bpy.context.temp_override(window=win):
                    bpy.ops.wm.open_mainfile(filepath=path)
            else:
                bpy.ops.wm.open_mainfile(filepath=path)
        except Exception as e:
            _state["agent_open"] = None
            _state["open_error"] = f"{type(e).__name__}: {e}"
            print(f"[studiohand] open failed: {e}")
        return None

    _state["open_error"] = None
    _schedule(_load, 0.2)
    return {"data": {"opening": path, "previous": cur or "<unsaved>",
                     "saved_previous": saved, "snapshot": snapshot,
                     "unsaved_was_only_probes": only_probes or None}}


def _unsaved_is_only_probes():
    return bool(bpy.data.filepath) and _state.get("user_since_load", 1) == 0 \
        and not _state.get("agent_real_since_load", True)


# ---- background render with automatic restore (v9) -------------------------
# Starts an animation render without blocking Blender; the scene settings it
# changes (range, output, format, camera, scale, hidden objects) are put back
# when the job ends (render_complete / render_cancel, or lazily by the next
# command if a handler was missed).

_render_job = {"active": None, "last": None}


def _render_settings_snapshot(sc, hide_names):
    r, im = sc.render, sc.render.image_settings
    snap = {"scene": sc.name, "frame_start": sc.frame_start, "frame_end": sc.frame_end,
            "filepath": r.filepath, "file_format": im.file_format,
            "resolution_percentage": r.resolution_percentage,
            "camera": sc.camera.name if sc.camera else None,
            "use_overwrite": r.use_overwrite,
            "ffmpeg": {k: getattr(r.ffmpeg, k) for k in
                       ("format", "codec", "constant_rate_factor", "audio_codec")
                       if hasattr(r.ffmpeg, k)},
            "media_type": getattr(im, "media_type", None),
            "hidden": {}}
    for n in hide_names:
        o = bpy.data.objects.get(n)
        if o is not None:
            snap["hidden"]["o:" + n] = o.hide_render
            continue
        c = bpy.data.collections.get(n)
        if c is not None:
            snap["hidden"]["c:" + n] = c.hide_render
    return snap


def _render_restore(reason):
    job = _render_job.get("active")
    if not job:
        return
    _state["quiet_until"] = time.time() + 2.0      # restoring settings is no user edit
    errs = []
    try:
        _apply_render_snapshot(job["restore"], errs)
    except Exception as e:
        errs.append(f"{type(e).__name__}: {e}")
    finally:
        # always: a job left "active" would hide the user's edits from `open`
        _render_job["active"] = None
        job.update(ended=time.time(), end_reason=reason, restored=not errs,
                   restore_errors=errs or None)
        _render_job["last"] = job


def _apply_render_snapshot(snap, errs):
    sc = bpy.data.scenes.get(snap["scene"])
    if sc is not None:
        r, im = sc.render, sc.render.image_settings
        for attr, val in (("frame_start", snap["frame_start"]), ("frame_end", snap["frame_end"])):
            try:
                setattr(sc, attr, val)
            except Exception as e:
                errs.append(f"{attr}: {e}")
        try:
            if snap.get("media_type") and hasattr(im, "media_type"):
                im.media_type = snap["media_type"]
            im.file_format = snap["file_format"]
        except Exception as e:
            errs.append(f"file_format: {e}")
        for k, v in snap["ffmpeg"].items():
            try:
                setattr(r.ffmpeg, k, v)
            except Exception as e:
                errs.append(f"ffmpeg.{k}: {e}")
        r.filepath = snap["filepath"]
        r.resolution_percentage = snap["resolution_percentage"]
        r.use_overwrite = snap["use_overwrite"]
        cam = bpy.data.objects.get(snap["camera"]) if snap["camera"] else None
        if snap["camera"] is None or cam is not None:
            sc.camera = cam
    for key, val in snap["hidden"].items():
        kind, name = key.split(":", 1)
        blk = (bpy.data.objects if kind == "o" else bpy.data.collections).get(name)
        if blk is not None:
            blk.hide_render = val


@persistent
def _on_render_post(*_a):
    job = _render_job.get("active")
    if job and not job.get("headless"):
        job["done"] += 1
        try:
            job["current"] = bpy.data.scenes[job["restore"]["scene"]].frame_current
        except Exception:
            pass


@persistent
def _on_render_complete(*_a):
    if not (_render_job.get("active") or {}).get("headless"):
        _render_restore("complete")


@persistent
def _on_render_cancel(*_a):
    if not (_render_job.get("active") or {}).get("headless"):
        _render_restore("cancelled")


def _render_job_report():
    """Status of the current (or last) agent render; restores lazily when the
    job is over but no handler ran."""
    job = _render_job.get("active")
    if job and not _render_busy() and time.time() - job["started"] > 3:
        _render_restore("finished (restored on check)")
        job = None
    j = job or _render_job.get("last")
    if not j:
        return None
    out = {k: j.get(k) for k in ("frames", "output", "format", "hidden", "done", "total",
                                 "current", "end_reason", "restore_errors")}
    out["running"] = job is not None
    out["elapsed_s"] = round((j.get("ended") or time.time()) - j["started"], 1)
    return {k: v for k, v in out.items() if v is not None}


def _cmd_render(args):
    if _render_job.get("active") and _render_busy():
        return {"status": "error", "error": "an agent render is already running"}
    sc = bpy.data.scenes.get(args["scene"]) if args.get("scene") else _window_scene()
    if sc is None:
        return {"status": "error", "error": f"no scene {args.get('scene')!r}"}
    start, end = int(args["start"]), int(args["end"])
    if end < start:
        return {"status": "error", "error": "end frame before start frame"}
    out = args["output"]                    # vetted by the gateway: folder + name prefix
    fmt = (args.get("format") or "png").lower()
    hide = [n for n in (args.get("hide") or []) if n]
    missing = [n for n in hide if bpy.data.objects.get(n) is None
               and bpy.data.collections.get(n) is None]
    if missing:
        return {"status": "error", "error": f"--hide: no object or collection {missing}"}
    cam = None
    if args.get("camera"):
        cam = bpy.data.objects.get(args["camera"])
        if cam is None or cam.type != "CAMERA":
            return {"status": "error", "error": f"no camera {args['camera']!r}"}
    snap = _render_settings_snapshot(sc, hide)
    r, im = sc.render, sc.render.image_settings
    try:
        os.makedirs(os.path.dirname(out) or ".", exist_ok=True)
        sc.frame_start, sc.frame_end = start, end
        if fmt == "mp4":
            if hasattr(im, "media_type"):
                try:
                    im.media_type = "VIDEO"
                except Exception:
                    pass
            im.file_format = "FFMPEG"
            r.ffmpeg.format = "MPEG4"
            r.ffmpeg.codec = "H264"
            r.ffmpeg.constant_rate_factor = args.get("quality") or "HIGH"
            r.ffmpeg.audio_codec = "AAC" if args.get("audio") else "NONE"
        else:
            if hasattr(im, "media_type"):
                try:
                    im.media_type = "IMAGE"
                except Exception:
                    pass
            im.file_format = {"png": "PNG", "jpg": "JPEG", "exr": "OPEN_EXR"}.get(fmt, "PNG")
        r.filepath = out
        r.use_overwrite = True
        if args.get("scale"):
            r.resolution_percentage = int(args["scale"])
        if cam is not None:
            sc.camera = cam
        for n in hide:
            blk = bpy.data.objects.get(n) or bpy.data.collections.get(n)
            blk.hide_render = True
    except Exception as e:
        _render_job["active"] = {"restore": snap, "started": time.time()}
        _render_restore("setup failed")
        return {"status": "error", "error": f"render setup failed: {type(e).__name__}: {e}"}
    job = {"restore": snap, "started": time.time(), "frames": [start, end],
           "output": out, "format": fmt, "hidden": hide or None,
           "done": 0, "total": end - start + 1, "current": None,
           "project": args.get("project")}
    _render_job["active"] = job
    if bpy.app.background:
        job["headless"] = True
        _headless["task"] = _headless_render(sc, job, start, end, fmt)
        return {"data": {"started": True, "scene": sc.name, "frames": [start, end],
                         "total": end - start + 1, "output": out, "format": fmt,
                         "hidden": hide, "restores_after": True, "headless": True}}
    try:
        win = _first_window()
        if win is None:
            raise RuntimeError("no window: cannot start a background render")
        # in its own window, whatever the user's Render In preference: closing
        # that window is the one clean way to stop a render (render_cancel)
        with _own_render_window():
            with bpy.context.temp_override(window=win, scene=sc):
                res = bpy.ops.render.render("INVOKE_DEFAULT", animation=True, scene=sc.name)
        if "CANCELLED" in res:
            raise RuntimeError("Blender refused to start the render")
    except Exception as e:
        _render_restore("start failed")
        return {"status": "error", "error": f"render did not start: {e}"}
    return {"data": {"started": True, "scene": sc.name, "frames": [start, end],
                     "total": end - start + 1, "output": out, "format": fmt,
                     "hidden": hide, "restores_after": True}}


def _headless_render(sc, job, start, end, fmt):
    """Generator: one frame per step, so commands (status, render_cancel) run
    between frames. An mp4 is one blocking step (a movie can't be cut up)."""
    if fmt == "mp4":
        yield
        bpy.ops.render.render(animation=True, scene=sc.name)
        job["done"], job["current"] = job["total"], end
        _render_restore("complete")
        return
    for f in range(start, end + 1):
        yield                                       # commands get their turn here
        if job.get("cancel"):
            _render_restore("cancelled")
            return
        sc.frame_set(f)
        path = sc.render.frame_path(frame=f)        # prefix + frame number + extension
        bpy.ops.render.render(scene=sc.name)
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        bpy.data.images["Render Result"].save_render(filepath=path, scene=sc)
        job["done"] += 1
        job["current"] = f
    _render_restore("complete")


@contextlib.contextmanager
def _own_render_window():
    """Render > Display Mode = New Window for one render start; the user's
    preference (and its unsaved flag) is put back right after the invoke."""
    prefs = bpy.context.preferences
    view = prefs.view
    prev, was_dirty = view.render_display_type, prefs.is_dirty
    changed = False
    try:
        if prev != "WINDOW":
            view.render_display_type = "WINDOW"
            changed = True
    except Exception:
        pass
    try:
        yield
    finally:
        if changed:
            try:
                view.render_display_type = prev
                prefs.is_dirty = was_dirty
            except Exception:
                pass


def _render_owner():
    """Whose render is running: 'agent' (render command), 'user' (F12 /
    Ctrl+F12 / anything else), or None."""
    if not _render_busy():
        return None
    return "agent" if _render_job.get("active") else "user"


def _render_windows():
    """Windows Blender opened to show a render (temporary screen with an image
    editor). Never the main window: closing that one quits Blender."""
    wins = list(bpy.context.window_manager.windows)
    main = _first_window()
    out = []
    for w in wins:
        scr = w.screen
        if w == main or scr is None or not scr.is_temporary:
            continue
        if any(a.type == "IMAGE_EDITOR" for a in scr.areas):
            out.append(w)
    return out if len(wins) > len(out) else []


# ---- cancel a render (v12) -------------------------------------------------
# Blender has no Python call that stops a render job. What does (tested on
# Blender 5.2): closing the window that shows the render (its Esc handler lives
# there; closing it kills the job) or loading a file. A render shown inside the
# main window (Preferences > Interface > Render In: Keep User Interface / Image
# Editor / Maximized Area) has no such window, so only the reload stops it.

def _cmd_render_cancel(args):
    rj = _render_job_report()           # restores lazily if a handler was missed
    if not _render_busy():
        return {"data": {"cancelled": False, "was_running": False, "agent_render": rj}}
    job = _render_job.get("active")
    owner = "agent" if job else "user"
    mine, theirs = args.get("project"), (job or {}).get("project")
    if job and mine and theirs and mine != theirs and not args.get("force"):
        return {"status": "error", "owner": owner, "render_project": theirs,
                "error": f"this render was started by an agent for project {theirs!r}, "
                         f"not {mine!r}: pass force to stop it anyway"}
    if job:
        job["cancelled_by"] = mine or "agent"
    if job and job.get("headless"):
        if job.get("format") == "mp4":
            return {"status": "error", "owner": owner, "still_running": True,
                    "error": "a headless mp4 render can't be stopped half way: it ends on "
                             "its own (or restart-blender stops the worker)"}
        job["cancel"] = True
        return {"data": {"cancelled": True, "owner": owner,
                         "method": "headless: stops before the next frame"}}
    closed = 0
    prefs = bpy.context.preferences
    prefs_dirty = prefs.is_dirty
    for w in _render_windows():
        try:
            with bpy.context.temp_override(window=w):
                if "FINISHED" in bpy.ops.wm.window_close():
                    closed += 1
        except Exception as e:
            print(f"[studiohand] render_cancel: closing the render window failed: {e}")
    if closed and not prefs_dirty:
        try:
            prefs.is_dirty = False      # closing a window flags the preferences: none changed
        except Exception:
            pass
    if closed and not _render_busy():
        return {"data": {"cancelled": True, "owner": owner, "method": "closed render window",
                         "agent_render": _render_job_report()}}
    if not args.get("reload"):
        return {"status": "error", "owner": owner, "still_running": True,
                "error": "the render is shown inside the main window (Preferences > "
                         "Interface > Render In), so it can only be stopped by reloading "
                         "the file: run again with reload (unsaved changes are kept in a "
                         "copy first)" if not closed else
                         "closed the render window but the render is still running: run "
                         "again with reload to stop it by reloading the file"}
    path = bpy.data.filepath
    if not path:
        return {"status": "error", "owner": owner, "still_running": True,
                "error": "the open file was never saved, so it cannot be reloaded: the "
                         "render can only be stopped in Blender (Esc)"}
    # always keep a copy first: the unsaved flag misses changes made by scripts
    snap = args.get("snapshot_path")
    if not snap:
        return {"status": "error", "owner": owner, "still_running": True,
                "error": "no path for a copy of the open file (gateway older than "
                         "9.7?): not reloading"}
    try:
        os.makedirs(os.path.dirname(snap), exist_ok=True)
        bpy.ops.wm.save_as_mainfile(filepath=snap, copy=True)
    except Exception as e:
        return {"status": "error", "owner": owner, "still_running": True,
                "error": f"could not keep a copy of the open file ({type(e).__name__}: "
                         f"{e}): not reloading"}
    res = _cmd_open({"path": path, "revert": True, "unsaved": "discard"})
    if res.get("status") == "error":
        return {**res, "owner": owner, "still_running": True, "copy": snap}
    return {"data": {"cancelled": True, "owner": owner, "method": "reloading the file",
                     "file": path, "copy": snap,
                     "note": "the render stops when the file has reloaded (~1 s); the "
                             "file as it was in Blender, unsaved changes included, is "
                             "in copy"}}


# ---- self update (tier C) ------------------------------------------------
# Future add-on versions can be delivered through the gateway: the new
# source arrives as an argument, is written to this file (backup kept), and the
# add-on reloads itself after the response has been sent (timer, 1s delay).

def _parse_bl_info_version(source):
    try:
        tree = ast.parse(source)
        for node in tree.body:
            if isinstance(node, ast.Assign) and any(
                    isinstance(t, ast.Name) and t.id == "bl_info" for t in node.targets):
                for k, v in zip(node.value.keys, node.value.values):
                    if isinstance(k, ast.Constant) and k.value == "version":
                        return [getattr(e, "value", None) for e in v.elts]
    except Exception:
        pass
    return None


def _cmd_self_update(args):
    source = args.get("source", "")
    if not source.strip():
        return {"status": "error", "error": "self_update requires 'source'"}
    new_version = _parse_bl_info_version(source)
    try:
        path = os.path.abspath(__file__)
        with open(path, "r", encoding="utf-8") as f:
            old = f.read()
        with open(path + ".bak", "w", encoding="utf-8") as f:
            f.write(old)
        with open(path, "w", encoding="utf-8") as f:
            f.write(source)
    except OSError as e:
        return {"status": "error", "error": f"cannot write add-on file: {e}"}

    module_name = __name__

    def _reload():
        try:
            bpy.ops.preferences.addon_disable(module=module_name)
        except Exception as e:
            print(f"[studiohand] self_update disable failed: {e}")
        try:
            bpy.ops.preferences.addon_enable(module=module_name)
        except Exception as e:
            print(f"[studiohand] self_update enable failed: {e}")
        return None  # one-shot

    _schedule(_reload, 1.0)
    return {"data": {"updated": True, "new_version": new_version,
                    "file": path, "backup": path + ".bak",
                    "reload": "scheduled in 1s (connection may drop briefly)"}}


HANDLERS = {
    "ping": _cmd_ping,
    "scene": _cmd_scene,
    "exec": _cmd_exec,
    "undo": _cmd_undo,
    "shot": _cmd_shot,
    "save": _cmd_save,
    "export": _cmd_export,
    # --- v5 high-level agent layer ---
    "inspect": _cmd_inspect,
    "inspect_and_shot": _cmd_inspect_and_shot,
    "gn_inspect": _cmd_gn_inspect,
    "gn_attributes": _cmd_gn_attributes,
    "gn_screenshot": _cmd_gn_screenshot,
    "batch": _cmd_batch,
    "run_and_verify": _cmd_run_and_verify,
    "self_update": _cmd_self_update,
    # --- v6 ---
    "status": _cmd_status,
    "ls": _cmd_ls,
    # --- v7 ---
    "audio": _cmd_audio,
    "mixdown": _cmd_mixdown,
    "strips": _cmd_strips,
    # --- v9 ---
    "open": _cmd_open,
    "render": _cmd_render,
    # --- v12 ---
    "render_cancel": _cmd_render_cancel,
    # --- v14: distributed render ---
}


# ------------------------------------------------------------- registration

def _handler_lists():
    h = bpy.app.handlers
    return ((h.depsgraph_update_post, _on_depsgraph),
            (h.load_post, _on_load),
            (h.render_post, _on_render_post),
            (h.render_complete, _on_render_complete),
            (h.render_cancel, _on_render_cancel))


def register():
    global _server_thread
    if not bpy.app.timers.is_registered(_drain):
        bpy.app.timers.register(_drain, first_interval=0.1, persistent=True)
    for lst, fn in _handler_lists():
        # drop stale copies left by a previous version of this module (self_update)
        for h in [h for h in lst if getattr(h, "__name__", "") == fn.__name__]:
            lst.remove(h)
        lst.append(fn)
    _stop.clear()
    _server_thread = threading.Thread(
        target=_serve, args=("127.0.0.1", _pref_port()), daemon=True)
    _server_thread.start()


def unregister():
    _stop.set()
    if bpy.app.timers.is_registered(_drain):
        bpy.app.timers.unregister(_drain)
    for lst, fn in _handler_lists():
        for h in [h for h in lst if getattr(h, "__name__", "") == fn.__name__]:
            lst.remove(h)


if __name__ == "__main__":
    register()
