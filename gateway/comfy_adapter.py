# SPDX-License-Identifier: GPL-3.0-or-later
"""ComfyUI adapter (gateway 9.18): what agents can do in the ComfyUI on this PC.

Lives next to gateway.py, which calls run() for the four comfy commands:

  comfy       (tier A)  read: status, models, nodes, find, api, job, canvas get/api/shot
  comfy_edit  (tier B)  change: canvas edit/load/undo, cancel, free
  comfy_run   (tier C)  run any workflow graph; results land in the project folder
  comfy_download (C)    fetch a model file (Hugging Face, Civitai) into ComfyUI's folders

Workflows go to ComfyUI's own HTTP API on 127.0.0.1. The canvas (the graph open
in the user's ComfyUI window) is reached through the studiohand_bridge add-on
(comfy_addon/), which passes structured operations to the page.

Guard rails, checked here for every run: no paid cloud nodes, no file paths
outside the project folders, no run while Blender renders (unless forced), and
an agent cancels only runs Studiohand started.
"""
import hashlib
import http.client
import json
import os
import re
import secrets
import shutil
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid

EDIT_ACTIONS = {"canvas_edit", "canvas_load", "canvas_undo", "cancel", "free"}
READ_ACTIONS = {"status", "models", "nodes", "find", "api", "job", "jobs",
                "canvas_get", "canvas_api", "canvas_shot"}
# raw read-only API: nothing here returns credentials or files outside ComfyUI
API_READ = re.compile(
    r"^/(object_info|models|queue|history|system_stats|features|embeddings|extensions|"
    r"view_metadata|workflow_templates|global_subgraphs|api/jobs|templates)(/|$)")
IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".bmp", ".tif", ".tiff", ".exr", ".hdr",
              ".wav", ".mp3", ".flac", ".ogg", ".m4a",
              ".mp4", ".mov", ".mkv", ".webm", ".glb", ".json", ".txt"}
OUT_OF_PLACE = re.compile(r"^\s*(?:[A-Za-z]:[\\/]|[\\/]{2}|file:)|(?:^|[\\/])\.\.(?:[\\/]|$)")
RUN_ID = re.compile(r"^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$")
NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_\-]{0,47}$")
GRAPH_MAX_NODES = 2000
OPTIONS_SHOWN = 60
_INFO = {"at": 0.0, "base": None, "data": None}
_COLLECT = threading.Lock()


class ComfyError(ValueError):
    pass


# ------------------------------------------------------------------ HTTP

def _base(cfg):
    url = str(cfg.get("comfy_url") or "http://127.0.0.1:8188").rstrip("/")
    if urllib.parse.urlsplit(url).hostname not in ("127.0.0.1", "localhost", "::1"):
        raise ComfyError("comfy_url must be a ComfyUI on this PC (127.0.0.1)")
    return url


def _http(cfg, method, path, body=None, headers=None, timeout=20):
    data, headers = body, dict(headers or {})
    if body is not None and not isinstance(body, bytes):
        data = json.dumps(body).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(_base(cfg) + path, data=data, headers=headers, method=method)
    try:
        return urllib.request.urlopen(req, timeout=timeout)
    except urllib.error.HTTPError:
        raise
    except (urllib.error.URLError, OSError) as e:
        raise ComfyError(f"ComfyUI does not answer at {_base(cfg)} ({getattr(e, 'reason', e)}): "
                         "is it open on the PC?") from None


def _json(cfg, method, path, body=None, timeout=20):
    with _http(cfg, method, path, body, timeout=timeout) as r:
        raw = r.read()
    return json.loads(raw) if raw else {}


def _bridge(cfg, op, args=None, timeout=20):
    """One operation in the user's ComfyUI window, through the studiohand_bridge add-on."""
    try:
        r = _json(cfg, "POST", "/studiohand_bridge/call",
                  {"op": op, "args": args or {}, "timeout": timeout}, timeout + 5)
    except urllib.error.HTTPError as e:
        if e.code in (404, 405):
            raise ComfyError("the canvas needs the studiohand_bridge add-on in ComfyUI "
                             "(docs/comfy.md, \"Setup\"); `comfy run` works without it") from None
        raw = e.read()
        try:
            msg = json.loads(raw).get("error")
        except ValueError:
            msg = None
        raise ComfyError(msg or f"studiohand_bridge: HTTP {e.code}") from None
    if not r.get("ok"):
        raise ComfyError(r.get("error") or "the canvas operation failed")
    return r.get("result")


# ------------------------------------------------------------------ reading

def _object_info(cfg):
    base = _base(cfg)
    if _INFO["data"] is None or _INFO["base"] != base or time.time() - _INFO["at"] > 300:
        _INFO.update(data=_json(cfg, "GET", "/object_info", timeout=60), at=time.time(), base=base)
    return _INFO["data"]


def _spec_summary(spec):
    """One input: [type-or-options, {options}] -> a short dict."""
    if not isinstance(spec, (list, tuple)) or not spec:
        return {"type": str(spec)}
    kind = spec[0]
    opts = spec[1] if len(spec) > 1 and isinstance(spec[1], dict) else {}
    out = {}
    choices = kind if isinstance(kind, list) else opts.get("options")
    if isinstance(choices, list):
        out["type"], out["options"] = "COMBO", choices[:OPTIONS_SHOWN]
        if len(choices) > OPTIONS_SHOWN:
            out["options_total"] = len(choices)
    else:
        out["type"] = kind
    for k in ("default", "min", "max", "step", "multiline", "tooltip"):
        if k in opts:
            out[k] = opts[k]
    return out


def _node_detail(info):
    inputs = info.get("input") or {}
    return {"class_type": info.get("name"), "title": info.get("display_name"),
            "category": info.get("category"), "description": info.get("description") or None,
            "paid": bool(info.get("api_node")), "output_node": bool(info.get("output_node")),
            "required": {k: _spec_summary(v) for k, v in (inputs.get("required") or {}).items()},
            "optional": {k: _spec_summary(v) for k, v in (inputs.get("optional") or {}).items()},
            "outputs": [{"slot": i, "type": t, "name": n} for i, (t, n) in enumerate(
                zip(info.get("output") or [], info.get("output_name") or info.get("output") or []))]}


def cmd_nodes(cfg, p):
    if p.get("name"):
        info = _json(cfg, "GET", "/object_info/" + urllib.parse.quote(str(p["name"]), safe=""))
        if p["name"] not in info:
            raise ComfyError(f"no node type {p['name']!r} (`comfy nodes --search WORD`)")
        return _node_detail(info[p["name"]])
    words = str(p.get("search") or "").lower().split()
    hits = []
    for name, i in _object_info(cfg).items():
        text = f"{name} {i.get('display_name')} {i.get('category')} {i.get('description')}".lower()
        if all(w in text for w in words):
            label = f"{name} {i.get('display_name')}".lower()
            hits.append((0 if all(w in label for w in words) else 1, name, {
                "class_type": name, "title": i.get("display_name"), "category": i.get("category"),
                "outputs": i.get("output"), **({"paid": True} if i.get("api_node") else {})}))
    hits.sort(key=lambda h: h[:2])
    return {"total": len(hits), "nodes": [h[2] for h in hits[:40]],
            "note": "`comfy nodes NAME` shows a node's inputs and outputs"}


def cmd_models(cfg, p):
    folder = p.get("name")
    folders = _json(cfg, "GET", "/models")
    if folder:
        if folder not in folders:
            raise ComfyError(f"no model folder {folder!r} ({', '.join(folders)})")
        return {folder: _json(cfg, "GET", "/models/" + urllib.parse.quote(folder, safe=""))}
    out = {}
    for f in folders:
        if f not in ("configs", "custom_nodes"):
            files = _json(cfg, "GET", "/models/" + urllib.parse.quote(f, safe=""))
            if files:
                out[f] = files
    return out


def _queue(cfg):
    q = _json(cfg, "GET", "/queue")
    return ([i[1] for i in q.get("queue_running") or []],
            [i[1] for i in q.get("queue_pending") or []])


def cmd_status(cfg, gw, proj):
    s = _json(cfg, "GET", "/system_stats")
    running, pending = _queue(cfg)
    mine = {r["id"] for r in _records(cfg, gw, proj)}
    try:
        bridge = _bridge(cfg, "info", timeout=5)
    except ComfyError as e:
        bridge = {"connected": False, "reason": str(e)}
    return {"online": True, "url": _base(cfg),
            "version": (s.get("system") or {}).get("comfyui_version"),
            "devices": [{"name": d.get("name"),
                         "vram_free_gb": round((d.get("vram_free") or 0) / 2**30, 1),
                         "vram_total_gb": round((d.get("vram_total") or 0) / 2**30, 1)}
                        for d in s.get("devices") or []],
            "running": [{"id": i, "this_project": i in mine} for i in running],
            "pending": [{"id": i, "this_project": i in mine} for i in pending],
            "canvas": bridge}


def cmd_api(cfg, p):
    path = str(p.get("path") or "")
    if not path.startswith("/"):
        path = "/" + path
    plain = urllib.parse.unquote(urllib.parse.urlsplit(path).path)
    if ".." in plain or not API_READ.match(plain):
        raise ComfyError(f"GET {path} is not on the read-only list: {API_READ.pattern}")
    out = _json(cfg, "GET", path, timeout=60)
    size = len(json.dumps(out))
    if size > 400_000:
        raise ComfyError(f"the answer is {size // 1000} KB: ask for something narrower "
                         "(e.g. /object_info/NODE, /history/ID)")
    return out


# ------------------------------------------------------------------ runs

def _runs_dir(cfg, gw, proj):
    return os.path.join(gw.managed_dir(cfg, proj), "ai", "comfy", "_runs")


def _record_path(cfg, gw, proj, rid):
    if not RUN_ID.match(str(rid or "")):
        raise ComfyError(f"bad run id: {rid!r}")
    return os.path.join(_runs_dir(cfg, gw, proj), rid + ".json")


def _write_record(path, rec):
    tmp = f"{path}.{secrets.token_hex(4)}.tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(rec, f, indent=1, ensure_ascii=False)
    os.replace(tmp, path)


def _read_record(cfg, gw, proj, rid):
    path = _record_path(cfg, gw, proj, rid)
    if not os.path.isfile(path):
        raise ComfyError(f"no run {rid} in project {proj} (`comfy jobs` lists them)")
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def _records(cfg, gw, proj):
    try:
        d = _runs_dir(cfg, gw, proj)
        names = [n for n in os.listdir(d) if n.endswith(".json")]
    except (OSError, ValueError):
        return []
    out = []
    for n in names:
        try:
            with open(os.path.join(d, n), encoding="utf-8") as f:
                out.append(json.load(f))
        except (OSError, ValueError):
            continue
    return sorted(out, key=lambda r: r.get("started") or 0, reverse=True)


def check_graph(cfg, gw, proj, graph):
    """Vet an API-format graph; returns it with @/ paths expanded."""
    if not isinstance(graph, dict) or not graph:
        raise ComfyError("the workflow is empty")
    if "nodes" in graph and "links" in graph:
        raise ComfyError("this is a workflow in the editor's format: open it on the canvas "
                         "(`comfy canvas load FILE`) and run `comfy run canvas`, or export it "
                         "with Export (API)")
    if len(graph) > GRAPH_MAX_NODES:
        raise ComfyError(f"more than {GRAPH_MAX_NODES} nodes")
    roots = gw._app_roots(cfg, proj)
    classes, out = {}, {}
    for nid, node in graph.items():
        if not isinstance(node, dict) or not isinstance(node.get("class_type"), str):
            raise ComfyError(f"node {nid} has no class_type: its node type isn't installed, or the "
                             "workflow isn't in API format")
        inputs = {}
        for key, val in (node.get("inputs") or {}).items():
            inputs[key] = _vet_value(cfg, gw, proj, roots, f"node {nid}.{key}", val)
        out[str(nid)] = {**node, "inputs": inputs}
        classes.setdefault(node["class_type"], []).append(str(nid))
    unknown, paid = [], []
    for c in classes:
        info = _json(cfg, "GET", "/object_info/" + urllib.parse.quote(c, safe="")).get(c)
        if info is None:
            unknown.append(c)
        elif info.get("api_node"):
            paid.append(c)
    if unknown:
        raise ComfyError(f"node types not installed: {', '.join(sorted(unknown))} "
                         "(`comfy nodes --search WORD`)")
    if paid:
        raise ComfyError(f"paid cloud nodes are never run by agents: {', '.join(sorted(paid))}. "
                         "Put the graph on the canvas and let the user press Run")
    return out


def _vet_value(cfg, gw, proj, roots, where, val):
    if isinstance(val, dict):
        return {k: _vet_value(cfg, gw, proj, roots, where, v) for k, v in val.items()}
    if isinstance(val, list):
        return [_vet_value(cfg, gw, proj, roots, where, v) for v in val]
    if not isinstance(val, str):
        return val
    full = gw.expand_managed(cfg, val, proj)
    if OUT_OF_PLACE.search(full) and "\n" not in full:
        if not (os.path.isabs(full) and ".." not in re.split(r"[\\/]", full)
                and any(gw._inside(full, r) for r in roots)):
            raise ComfyError(f"{where}: path outside the project folders: {val!r}")
        gw._check_not_protected(cfg, full)
    return full


def _upload(cfg, gw, proj, raw):
    """A file on this PC -> ComfyUI's input folder; returns the value for LoadImage & co."""
    path = gw.resolve_file(cfg, gw.expand_managed(cfg, raw, proj), write=False, exts=IMAGE_EXTS)
    if os.path.getsize(path) > int(cfg.get("max_file_mb") or 200) * 1024 * 1024:
        raise ComfyError(f"{raw}: larger than max_file_mb")
    with open(path, "rb") as f:
        data = f.read()
    stem, ext = os.path.splitext(os.path.basename(path))
    name = f"{re.sub(r'[^A-Za-z0-9_-]+', '_', stem)[:40]}_{hashlib.sha256(data).hexdigest()[:8]}{ext}"
    sub, edge = f"studiohand/{proj}", "studiohand" + secrets.token_hex(12)
    parts = [f'--{edge}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode()
             for k, v in (("subfolder", sub), ("type", "input"), ("overwrite", "true"))]
    parts.append(f'--{edge}\r\nContent-Disposition: form-data; name="image"; filename="{name}"\r\n'
                 "Content-Type: application/octet-stream\r\n\r\n".encode() + data + b"\r\n")
    parts.append(f"--{edge}--\r\n".encode())
    with _http(cfg, "POST", "/upload/image", b"".join(parts),
               {"Content-Type": f"multipart/form-data; boundary={edge}"}, 120) as r:
        got = json.loads(r.read())
    return "/".join(x for x in (got.get("subfolder"), got.get("name")) if x)


def _blender_rendering(cfg, gw):
    try:
        r = gw.call_addon(cfg["addon_host"], cfg["addon_port"],
                          {"id": "gw-comfy", "cmd": "status", "args": {"_probe": True}}, 5)
        return bool((r.get("data") or {}).get("busy_rendering"))
    except (OSError, ValueError, ConnectionError):
        return False        # Blender closed: nothing to protect


def _prompt_error(raw):
    try:
        e = json.loads(raw)
    except ValueError:
        return raw.decode("utf-8", "replace")[:500]
    err = e.get("error")
    out = [(f"{err.get('message')} {err.get('details') or ''}".strip()
            if isinstance(err, dict) else str(err))]
    for nid, ne in (e.get("node_errors") or {}).items():
        for x in ne.get("errors") or []:
            out.append(f"node {nid} ({ne.get('class_type')}): {x.get('message')}: {x.get('details')}")
    return "; ".join(out)[:3000]


def cmd_run(cfg, gw, p, proj):
    name = str(p.get("name") or "run")
    if not NAME.match(name):
        raise ComfyError(f"bad run name {name!r} (letters, digits, - and _)")
    managed = gw.managed_dir(cfg, proj)
    sid = None
    if p.get("canvas"):
        got = _bridge(cfg, "to_api", timeout=30)
        graph, sid = got["graph"], got.get("sid")      # progress shows in the user's window
    else:
        graph = p.get("graph")
    graph = check_graph(cfg, gw, proj, graph)
    if not p.get("force") and _blender_rendering(cfg, gw):
        raise ComfyError("Blender is rendering and shares the GPU: wait for it, or run again "
                         "with --force if the user agrees")
    for item in p.get("inputs") or []:
        node = graph.get(str(item.get("node")))
        if node is None:
            raise ComfyError(f"--input: no node {item.get('node')!r} in the workflow")
        node["inputs"][str(item["field"])] = _upload(cfg, gw, proj, item.get("path"))
    rid = str(uuid.uuid4())
    out_dir = os.path.join(managed, "ai", "comfy", f"{name}_{rid[:8]}")
    rec_path = _record_path(cfg, gw, proj, rid)
    os.makedirs(os.path.dirname(rec_path), exist_ok=True)
    body = {"prompt": graph, "prompt_id": rid,
            "extra_data": {"comfy_usage_source": "studiohand-broker"}}
    if sid:
        body["client_id"] = sid
    try:
        sent = _json(cfg, "POST", "/prompt", body, 60)
    except urllib.error.HTTPError as e:
        raise ComfyError("ComfyUI refused the workflow: " + _prompt_error(e.read())) from None
    if sent.get("prompt_id") != rid:
        raise ComfyError(f"ComfyUI started another run id: {sent.get('prompt_id')}")
    os.makedirs(out_dir, exist_ok=True)
    with open(os.path.join(out_dir, "workflow_api.json"), "w", encoding="utf-8") as f:
        json.dump(graph, f, indent=1, ensure_ascii=False)
    rec = {"id": rid, "name": name, "project": proj, "state": "queued", "started": time.time(),
           "nodes": len(graph), "why": p.get("why"), "out": out_dir, "files": []}
    _write_record(rec_path, rec)
    threading.Thread(target=_watch, args=(dict(cfg), gw, proj, rid), daemon=True).start()
    warn = sent.get("node_errors")
    return {**rec, **({"node_warnings": warn} if warn else {})}


def _watch(cfg, gw, proj, rid):
    """Bring the results home even when the agent never asks again."""
    deadline = time.time() + float(cfg.get("comfy_max_hours") or 12) * 3600
    while time.time() < deadline:
        time.sleep(2)
        try:
            if refresh(cfg, gw, proj, rid)["state"] not in ("queued", "running"):
                return
        except (ValueError, OSError):
            continue        # ComfyUI restarting; keep trying


def refresh(cfg, gw, proj, rid):
    """The run's record, brought up to date; collects the files once it's finished."""
    with _COLLECT:
        rec = _read_record(cfg, gw, proj, rid)
        if rec.get("kind") == "download":
            if rid in _DOWNLOADS:
                return dict(_DOWNLOADS[rid])
            if rec["state"] == "running":
                rec.update(state="failed", error="the gateway restarted: start the same download again")
            return rec
        if rec["state"] not in ("queued", "running"):
            return rec
        hist = _json(cfg, "GET", "/history/" + rid).get(rid)
        if hist is None:
            running, pending = _queue(cfg)
            if rid in running:
                state = "running"
            elif rid in pending:
                state = "queued"
            else:
                # finished between the two requests, or ComfyUI restarted and forgot it
                hist = _json(cfg, "GET", "/history/" + rid).get(rid)
                state = "lost"
            if hist is None:
                if state != rec["state"]:
                    rec["state"] = state
                    if state == "lost":
                        rec["error"] = "ComfyUI no longer knows this run (restarted or removed)"
                    _write_record(_record_path(cfg, gw, proj, rid), rec)
                return rec
        status = hist.get("status") or {}
        for kind, data in status.get("messages") or []:
            if kind == "execution_error":
                rec["error"] = (f"node {data.get('node_id')} ({data.get('node_type')}): "
                                f"{data.get('exception_type')}: {data.get('exception_message')}").strip()
            elif kind == "execution_interrupted":
                rec["state"] = "cancelled"
        if rec["state"] != "cancelled":
            rec["state"] = "done" if status.get("status_str") == "success" else "failed"
        rec["files"], rec["text"] = _collect(cfg, rec["out"], hist.get("outputs") or {})
        rec["elapsed_s"] = round(time.time() - rec["started"], 1)
        _write_record(_record_path(cfg, gw, proj, rid), rec)
        return rec


def _collect(cfg, out_dir, outputs):
    files, text, seen = [], [], set()
    for nid, kinds in outputs.items():
        for items in kinds.values():
            for it in items if isinstance(items, list) else []:
                if isinstance(it, str):
                    text.append({"node": nid, "text": it[:20000]})
                if not (isinstance(it, dict) and it.get("filename")):
                    continue
                key = (it.get("type"), it.get("subfolder"), it["filename"])
                if key in seen:
                    continue
                seen.add(key)
                safe = re.sub(r"[^A-Za-z0-9_.\-]+", "_", os.path.basename(it["filename"])).lstrip(".")
                name = f"{re.sub(r'[^0-9A-Za-z]+', '-', str(nid))}_{safe}"
                query = urllib.parse.urlencode({"filename": it["filename"],
                                                "subfolder": it.get("subfolder") or "",
                                                "type": it.get("type") or "output"})
                try:
                    with _http(cfg, "GET", "/view?" + query, timeout=300) as r, \
                            open(os.path.join(out_dir, name), "wb") as f:
                        while chunk := r.read(1 << 20):
                            f.write(chunk)
                except urllib.error.HTTPError as e:
                    files.append({"node": nid, "name": name, "error": f"HTTP {e.code}"})
                    continue
                full = os.path.join(out_dir, name)
                files.append({"node": nid, "name": name, "path": full,
                              "bytes": os.path.getsize(full)})
    return files, text


def cmd_cancel(cfg, gw, p, proj):
    rid = p.get("id")
    _read_record(cfg, gw, proj, rid)        # only runs this project started
    if rid in _DOWNLOADS:
        running = _DOWNLOADS[rid]["state"] == "running"
        _DOWNLOADS[rid]["stop"] = True
        return {"id": rid, "cancelled": running}
    got = _json(cfg, "POST", f"/api/jobs/{rid}/cancel", {})
    return {"id": rid, "cancelled": bool(got.get("cancelled")),
            "note": None if got.get("cancelled") else "it had already finished"}


# ------------------------------------------------------------------ models

# Weights only, in formats that can't carry code (.ckpt / .pt / .pth are pickles).
MODEL_EXTS = {".safetensors", ".sft", ".gguf"}
MODEL_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 ._+()\-]{0,150}$")
NOT_MODELS = {"custom_nodes", "configs", "datasets"}
SOURCES = ("huggingface.co", "civitai.com")
# where those two send the actual bytes from
CDNS = ("hf.co", "huggingface.co", "civitai.com", "r2.cloudflarestorage.com")
UA = {"User-Agent": "python-urllib"}
_DOWNLOADS = {}                  # id -> live record (the file is written at the start and the end)
DOWNLOADS_MAX = 2


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):
        return None


def _host_in(url, hosts):
    u = urllib.parse.urlsplit(url)
    h = (u.hostname or "").lower()
    return u.scheme == "https" and any(h == x or h.endswith("." + x) for x in hosts)


def _open_model(cfg, url, start=0):
    """GET a model, following redirects by hand: only to known hosts, and the user's
    token goes to the site itself, never to the server it redirects to."""
    sha = None
    opener = urllib.request.build_opener(_NoRedirect)
    for _ in range(8):
        if not _host_in(url, CDNS):
            raise ComfyError(f"refused: it leads to {urllib.parse.urlsplit(url).hostname}")
        headers = dict(UA)
        if start:
            headers["Range"] = f"bytes={start}-"
        for host, key in (("huggingface.co", "hf_token"), ("civitai.com", "civitai_token")):
            if cfg.get(key) and urllib.parse.urlsplit(url).hostname == host:
                headers["Authorization"] = f"Bearer {cfg[key]}"
        try:
            r = opener.open(urllib.request.Request(url, headers=headers), timeout=60)
        except urllib.error.HTTPError as e:
            etag = (e.headers.get("X-Linked-Etag") or "").strip('"').lower()
            if re.fullmatch(r"[0-9a-f]{64}", etag):
                sha = etag                       # Hugging Face names the file's sha256
            if e.code in (301, 302, 303, 307, 308) and e.headers.get("Location"):
                url = urllib.parse.urljoin(url, e.headers["Location"])
                continue
            if e.code in (401, 403):
                raise ComfyError("the site wants a login or an accepted licence for this file: the "
                                 "user accepts it there and puts hf_token / civitai_token into the "
                                 "Studiohand settings file (%APPDATA%\\Studiohand\\config.json; never ask for a token in chat)") from None
            raise ComfyError(f"download: HTTP {e.code} {e.reason}") from None
        return r, sha
    raise ComfyError("download: too many redirects")


def _model_folder(cfg, folder):
    known = {f["name"]: f.get("folders") or []
             for f in _json(cfg, "GET", "/api/experiment/models") if f["name"] not in NOT_MODELS}
    if folder not in known:
        raise ComfyError(f"--folder: one of {', '.join(sorted(known))}")
    dirs = [d for d in known[folder] if os.path.isabs(d)
            and os.path.basename(os.path.dirname(d)).lower() != "output"]
    if not dirs:
        raise ComfyError(f"ComfyUI has no place for {folder}")
    return next((d for d in dirs if os.path.basename(d) == folder), dirs[0])


def cmd_find(cfg, p):
    """Hugging Face: words -> repos; OWNER/REPO -> its model files with sizes and links."""
    q = str(p.get("search") or "").strip()
    if not q:
        raise ComfyError("comfy find WORDS, or OWNER/REPO for its files")

    def get(path):
        req = urllib.request.Request("https://huggingface.co/api/" + path, headers=UA)
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                return json.loads(r.read())
        except urllib.error.HTTPError as e:
            raise ComfyError(f"Hugging Face: HTTP {e.code} for {q}") from None
        except (urllib.error.URLError, OSError) as e:
            raise ComfyError(f"Hugging Face does not answer: {getattr(e, 'reason', e)}") from None

    if re.fullmatch(r"[\w.\-]+/[\w.\-]+", q):
        files = [f for f in get(f"models/{q}/tree/main?recursive=true")
                 if os.path.splitext(f.get("path", ""))[1].lower() in MODEL_EXTS]
        return {"repo": q, "files": [{
            "path": f["path"], "gb": round((f.get("size") or 0) / 2**30, 2),
            "url": f"https://huggingface.co/{q}/resolve/main/" + urllib.parse.quote(f["path"])}
            for f in files[:100]]}
    hits = get("models?" + urllib.parse.urlencode({"search": q, "limit": 20, "sort": "downloads"}))
    return {"repos": [{
        "repo": h["id"], "downloads": h.get("downloads"), "likes": h.get("likes"),
        "kind": h.get("pipeline_tag"),
        "tags": [t for t in h.get("tags") or [] if t.startswith(("license:", "base_model:"))][:4]}
        for h in hits], "note": "`comfy find OWNER/REPO` lists a repo's files"}


def cmd_download(cfg, gw, p, proj):
    url = str(p.get("url") or "").strip()
    if not _host_in(url, SOURCES):
        raise ComfyError(f"models come from {' or '.join(SOURCES)} (an https link to the file)")
    url = re.sub(r"(huggingface\.co/[^/]+/[^/]+)/blob/", r"\1/resolve/", url)
    folder = _model_folder(cfg, p.get("folder"))
    live = [d for d in _DOWNLOADS.values() if d["state"] == "running"]
    if len(live) >= DOWNLOADS_MAX:
        raise ComfyError(f"{DOWNLOADS_MAX} downloads are running already: wait for one")
    r, sha = _open_model(cfg, url)
    try:
        name = p.get("name")
        if not name:
            name = r.headers.get_filename() or urllib.parse.unquote(
                urllib.parse.urlsplit(url).path.rsplit("/", 1)[-1])
        name = os.path.basename(str(name).replace("\\", "/"))
        if not MODEL_NAME.match(name) or os.path.splitext(name)[1].lower() not in MODEL_EXTS:
            raise ComfyError(f"{name!r}: only {', '.join(sorted(MODEL_EXTS))} files (others can carry "
                             "code); give the link to the file itself, not to its page")
        dest = os.path.join(folder, name)
        if os.path.exists(dest):
            raise ComfyError(f"already there: {p['folder']}/{name} "
                             f"({os.path.getsize(dest) / 2**30:.2f} GB)")
        if any(d["path"] == dest for d in live):
            raise ComfyError(f"{name} is being downloaded already")
        size = int(r.headers.get("Content-Length") or 0)
        if not size:
            raise ComfyError("the site does not say how big the file is: refused")
        os.makedirs(folder, exist_ok=True)
        free, limit = shutil.disk_usage(folder).free, float(cfg.get("comfy_max_model_gb") or 40)
        keep = float(cfg.get("comfy_keep_free_gb") or 20)
        if size > limit * 2**30:
            raise ComfyError(f"{size / 2**30:.1f} GB is over comfy_max_model_gb ({limit:g})")
        if free - size < keep * 2**30:
            raise ComfyError(f"not enough room: {size / 2**30:.1f} GB needed, {free / 2**30:.1f} GB free, "
                             f"{keep:g} GB stay free (comfy_keep_free_gb)")
    finally:
        r.close()
    want = str(p.get("sha256") or "").lower() or sha
    if want and not re.fullmatch(r"[0-9a-f]{64}", want):
        raise ComfyError("--sha256: 64 hex digits")
    rid = str(uuid.uuid4())
    rec = {"id": rid, "kind": "download", "name": name, "folder": p["folder"], "project": proj,
           "state": "running", "started": time.time(), "url": url.split("?")[0], "path": dest,
           "gb": round(size / 2**30, 2), "done_pct": 0, "why": p.get("why")}
    path = _record_path(cfg, gw, proj, rid)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    _write_record(path, rec)
    _DOWNLOADS[rid] = rec
    threading.Thread(target=_download, args=(dict(cfg), rec, url, size, want, path),
                     daemon=True).start()
    return dict(rec)


def _check_weights(path, ext):
    """Is it what its name says? (an error page saved as .safetensors is common)"""
    with open(path, "rb") as f:
        head = f.read(8)
        if ext == ".gguf":
            good = head[:4] == b"GGUF"
        else:
            n = int.from_bytes(head, "little")
            try:
                good = 0 < n < 200 * 2**20 and isinstance(json.loads(f.read(n)), dict)
            except ValueError:
                good = False
    if not good:
        raise ComfyError(f"the file is not a real {ext} file")


def _download(cfg, rec, url, size, want, rec_path):
    part, tries = rec["path"] + ".part", 0
    try:
        digest, have = hashlib.sha256(), 0
        if want and os.path.isfile(part) and os.path.getsize(part) < size:
            with open(part, "rb") as f:          # an interrupted download goes on
                while chunk := f.read(1 << 20):
                    digest.update(chunk)
                    have += len(chunk)
        while have < size:
            try:
                r, _ = _open_model(cfg, url, have)
                with r, open(part, "ab" if have and r.status == 206 else "wb") as f:
                    if have and r.status != 206:
                        digest, have = hashlib.sha256(), 0
                    while chunk := r.read(1 << 20):
                        if rec.get("stop"):
                            raise InterruptedError
                        f.write(chunk)
                        digest.update(chunk)
                        have += len(chunk)
                        rec["done_pct"] = round(have * 100 / size, 1)
                        if have > size:
                            raise ComfyError("the site sent more than it announced")
                if have < size:
                    raise ConnectionError("the connection dropped")
            except InterruptedError:
                raise
            except (OSError, http.client.HTTPException) as e:
                tries += 1
                if tries > 5 or getattr(e, "errno", None) == 28:      # 28: disk full
                    raise
                time.sleep(RETRY_SECONDS * tries)
        if want and digest.hexdigest() != want:
            os.remove(part)
            raise ComfyError("checksum mismatch: the file was thrown away")
        _check_weights(part, os.path.splitext(rec["path"])[1].lower())
        os.rename(part, rec["path"])             # never replaces an existing file
        done = {"state": "done", "done_pct": 100, "sha256": digest.hexdigest(),
                "checked": "sha256" if want else "format only (the site gave no checksum)"}
    except InterruptedError:
        done = {"state": "cancelled"}
        _remove(part)
    except Exception as e:
        done = {"state": "failed", "error": f"{e}" or type(e).__name__}
        if isinstance(e, ComfyError):
            _remove(part)
    done["elapsed_s"] = round(time.time() - rec["started"], 1)
    if done["state"] == "done":
        _INFO["data"] = None
        try:
            _bridge(cfg, "refresh", timeout=20)  # the new file shows up in the open window's lists
        except (ValueError, OSError):
            pass
    _write_record(rec_path, {**rec, **done})
    rec.update(done)                             # last: whoever polls finds the file written


RETRY_SECONDS = 3


def _remove(path):
    try:
        os.remove(path)
    except OSError:
        pass


# ------------------------------------------------------------------ canvas

def cmd_canvas(cfg, gw, action, p, proj):
    if action == "canvas_get":
        return _bridge(cfg, "get", {"full": bool(p.get("full"))})
    if action == "canvas_api":
        return _bridge(cfg, "to_api", timeout=30)
    if action == "canvas_undo":
        return _bridge(cfg, "undo")
    if action == "canvas_edit":
        ops = p.get("ops")
        if not isinstance(ops, list) or not ops or not all(isinstance(o, dict) for o in ops):
            raise ComfyError("ops must be a list like [{\"op\": \"set\", \"node\": 6, ...}]")
        return _bridge(cfg, "edit", {"ops": ops}, 30)
    if action == "canvas_load":
        if not isinstance(p.get("graph"), dict):
            raise ComfyError("no workflow given")
        return _bridge(cfg, "load", {"graph": p["graph"], "name": p.get("name")}, 40)
    import base64
    shot = _bridge(cfg, "shot", {"nodes": p.get("nodes")}, 30)
    d = os.path.join(gw.managed_dir(cfg, proj), "ai", "comfy", "_canvas")
    os.makedirs(d, exist_ok=True)
    path = os.path.join(d, time.strftime("%Y%m%d_%H%M%S_") + secrets.token_hex(2) + ".png")
    with open(path, "wb") as f:
        f.write(base64.b64decode(shot.pop("png_b64")))
    return {**shot, "path": path}


# ------------------------------------------------------------------ entry

def run(cfg, gw, ctype, payload, proj):
    """gw: the gateway's own helpers (managed_dir, resolve_file, call_addon, ...)."""
    action = payload.get("action")
    try:
        if ctype == "comfy_run":
            return cmd_run(cfg, gw, payload, proj)
        if ctype == "comfy_download":
            return cmd_download(cfg, gw, payload, proj)
        allowed = EDIT_ACTIONS if ctype == "comfy_edit" else READ_ACTIONS
        if action not in allowed:
            raise ComfyError(f"{ctype}: unknown action {action!r} ({', '.join(sorted(allowed))})")
        if action == "status":
            return cmd_status(cfg, gw, proj)
        if action == "models":
            return cmd_models(cfg, payload)
        if action == "nodes":
            return cmd_nodes(cfg, payload)
        if action == "find":
            return cmd_find(cfg, payload)
        if action == "api":
            return cmd_api(cfg, payload)
        if action == "job":
            return refresh(cfg, gw, proj, payload.get("id"))
        if action == "jobs":
            return {"runs": [{k: r.get(k) for k in ("id", "kind", "name", "state", "elapsed_s", "error", "why")}
                             for r in _records(cfg, gw, proj)[:30]]}
        if action == "cancel":
            return cmd_cancel(cfg, gw, payload, proj)
        if action == "free":
            _json(cfg, "POST", "/free", {"unload_models": True, "free_memory": True})
            return {"freed": True, "note": "models unload once the current run ends"}
        return cmd_canvas(cfg, gw, action, payload, proj)
    except urllib.error.HTTPError as e:
        raise ComfyError(f"ComfyUI: HTTP {e.code} {e.reason}") from None
