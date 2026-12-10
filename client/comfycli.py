# SPDX-License-Identifier: GPL-3.0-or-later
"""`client.py comfy ...`: ComfyUI on the PC, through Studiohand (docs/comfy.md)."""
import json
import random
import sys
import time
from pathlib import Path

LIBRARY = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent.parent)) / "workflows"
ACTIONS = ["status", "models", "nodes", "api", "workflows", "run", "job", "jobs",
           "find", "download", "cancel", "free", "canvas"]
CANVAS = ["get", "edit", "load", "undo", "shot", "api"]
GET_MAX = 8                      # result files downloaded by themselves after --wait


def add_parser(sub, common):
    p = sub.add_parser("comfy", parents=[common],
                       help="ComfyUI on the PC: run any workflow, edit the open graph")
    p.add_argument("action", choices=ACTIONS)
    p.add_argument("target", nargs="?", default=None,
                   help="run: workflow name, @file.json or `canvas`; nodes / models: a name; "
                        "job / cancel: run id; find: words or OWNER/REPO; "
                        "download: link to the file; api: path; canvas: " + "|".join(CANVAS))
    p.add_argument("file", nargs="?", default=None,
                   help="canvas edit: JSON list of operations (@file.json, or the JSON itself); "
                        "canvas load: workflow name or @file.json")
    p.add_argument("--search", default=None, help="nodes: words to look for")
    p.add_argument("--set", action="append", default=[], metavar="KEY=VALUE",
                   help="run: a workflow setting (prompt=...) or NODE.input=value; repeatable")
    p.add_argument("--input", action="append", default=[], metavar="KEY=PATH",
                   help="run: a file on the PC (@/renders/f_0001.png) for a setting or NODE.input")
    p.add_argument("--name", default=None, help="run: name of the result folder")
    p.add_argument("--wait", nargs="?", const=1800, default=None, type=float, metavar="S",
                   help="run / job / download: wait until it's finished, then download the results")
    p.add_argument("--folder", default=None,
                   help="download: model folder (loras, diffusion_models, vae, ...: `comfy models`)")
    p.add_argument("--sha256", default=None, help="download: the checksum the site shows")
    p.add_argument("--no-get", dest="no_get", action="store_true",
                   help="with --wait: leave the results on the PC")
    p.add_argument("--nodes", default=None, help="canvas shot: only these nodes (6,8,10)")
    p.add_argument("--full", action="store_true",
                   help="canvas get: the whole workflow file, as ComfyUI saves it")
    p.add_argument("--force", action="store_true",
                   help="run even though Blender is rendering (they share the GPU)")
    p.add_argument("-o", "--out", default=None, help="local folder for downloads (default: shots)")
    p.add_argument("--why", default=None)


def _load(ref):
    """Workflow name or @file -> (graph, params, name)."""
    if ref.startswith("@"):
        path = Path(ref[1:])
    else:
        path = LIBRARY / f"{ref}.json"
        if "/" in ref or "\\" in ref or not path.is_file():
            names = ", ".join(sorted(f.stem for f in LIBRARY.glob("*.json")))
            raise SystemExit(f"no workflow {ref!r} in workflows/ ({names}); a file: @path.json")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise SystemExit(f"{path}: {e}")
    if isinstance(data, dict) and isinstance(data.get("graph"), dict):
        return data["graph"], data.get("params") or {}, path.stem
    return data, {}, path.stem


def _value(text):
    try:
        v = json.loads(text)
    except ValueError:
        return text
    return v if isinstance(v, (int, float, bool, list, dict)) else text


def _targets(graph, params, key):
    """prompt -> [(node, input)]; also NODE.input with a node id, title or type."""
    if key in params:
        return [tuple(t.rsplit(".", 1)) for t in params[key]]
    node, dot, field = key.rpartition(".")
    if not dot:
        raise SystemExit(f"no setting {key!r} (this workflow has: {', '.join(params) or 'none'}); "
                         "any input: NODE.input=value")
    if node in graph:
        return [(node, field)]
    hits = [i for i, n in graph.items() if isinstance(n, dict) and node in (
        n.get("class_type"), (n.get("_meta") or {}).get("title"))]
    if len(hits) != 1:
        raise SystemExit(f"{key}: {len(hits)} nodes match {node!r}; use the node id")
    return [(hits[0], field)]


def _pair(text, flag):
    key, eq, val = text.partition("=")
    if not eq or not key:
        raise SystemExit(f"{flag} {text!r}: expected KEY=VALUE")
    return key.strip(), val


def build_run(args):
    """The comfy_run payload from the command line."""
    if not args.target:
        raise SystemExit("comfy run: a workflow name (`comfy workflows`), @file.json or canvas")
    if args.target == "canvas":
        if args.set or args.input:
            raise SystemExit("comfy run canvas runs the graph as it is; change it with "
                             "`comfy canvas edit` first")
        payload = {"canvas": True, "name": args.name or "canvas"}
    else:
        graph, params, stem = _load(args.target)
        given = set()
        for text in args.set:
            key, val = _pair(text, "--set")
            given.add(key)
            for node, field in _targets(graph, params, key):
                graph[node].setdefault("inputs", {})[field] = _value(val)
        if "seed" in params and "seed" not in given:       # a new picture every time
            for node, field in _targets(graph, params, "seed"):
                graph[node]["inputs"][field] = random.randrange(2**32)
        files = []
        for text in args.input:
            key, val = _pair(text, "--input")
            files += [{"node": n, "field": f, "path": val} for n, f in _targets(graph, params, key)]
        payload = {"graph": graph, "inputs": files, "name": args.name or stem[:48]}
    return {**payload, "force": bool(args.force), "why": args.why or f"comfy run {args.target}"}


def build(args):
    """-> (command type, payload) for everything except run and workflows."""
    a, t = args.action, args.target
    if a in ("status", "jobs"):
        return "comfy", {"action": a}
    if a == "models":
        return "comfy", {"action": a, "name": t}
    if a == "nodes":
        return "comfy", {"action": a, "name": t, "search": args.search}
    if a == "find":
        return "comfy", {"action": a, "search": t or args.search}
    if a == "download":
        if not t or not args.folder:
            raise SystemExit("comfy download LINK --folder loras|diffusion_models|vae|text_encoders|...")
        return "comfy_download", {"url": t, "folder": args.folder, "name": args.name,
                                  "sha256": args.sha256, "why": args.why or f"download {t.split('?')[0]}"}
    if a == "free":
        return "comfy_edit", {"action": a, "why": args.why or "free ComfyUI's VRAM"}
    if a in ("job", "cancel", "api"):
        if not t:
            raise SystemExit(f"comfy {a}: give the {'path' if a == 'api' else 'run id'}")
        if a == "api":
            return "comfy", {"action": a, "path": t}
        return ("comfy", {"action": a, "id": t}) if a == "job" else \
            ("comfy_edit", {"action": a, "id": t, "why": args.why or f"cancel {t}"})
    t = t or "get"
    if t not in CANVAS:
        raise SystemExit(f"comfy canvas: one of {', '.join(CANVAS)}")
    why = args.why or f"canvas {t}"
    if t in ("get", "api"):
        return "comfy", {"action": f"canvas_{t}", "full": bool(args.full)}
    if t == "shot":
        return "comfy", {"action": "canvas_shot",
                         "nodes": [n.strip() for n in args.nodes.split(",")] if args.nodes else None}
    if t == "undo":
        return "comfy_edit", {"action": "canvas_undo", "why": why}
    if not args.file:
        raise SystemExit(f"comfy canvas {t}: give @file.json")
    if t == "load":
        graph, _, stem = _load(args.file)
        return "comfy_edit", {"action": "canvas_load", "graph": graph,
                              "name": args.name or stem, "why": why}
    text = Path(args.file[1:]).read_text(encoding="utf-8") if args.file.startswith("@") else args.file
    try:
        ops = json.loads(text)
    except ValueError as e:
        raise SystemExit(f"comfy canvas edit: not JSON: {e}")
    return "comfy_edit", {"action": "canvas_edit",
                          "ops": ops if isinstance(ops, list) else [ops], "why": why}


def list_workflows():
    out = {}
    for f in sorted(LIBRARY.glob("*.json")):
        data = json.loads(f.read_text(encoding="utf-8"))
        out[f.stem] = {"desc": data.get("desc"), "settings": list(data.get("params") or {})}
    return out


def run(args, call, fetch, emit, attach_hints):
    """call(ctype, payload) -> response; fetch(remote, folder) -> result dict."""
    if args.action == "workflows":
        return emit({"status": "ok", "type": "comfy", "result": list_workflows()})
    folder = args.out or "shots"

    def finish(resp, files=None):
        out = {"status": resp.get("status"), "type": "comfy", "result": resp.get("result"),
               "files": files or None, "error": resp.get("error"), "channel": resp.get("channel")}
        if out["status"] != "ok":
            attach_hints(out)
        emit(out)

    ctype, payload = ("comfy_run", build_run(args)) if args.action == "run" else build(args)
    resp = call(ctype, {k: v for k, v in payload.items() if v not in (None, False)})
    rec = resp.get("result") or {}
    if resp.get("status") != "ok":
        return finish(resp)
    if args.action == "canvas" and rec.get("path"):
        return finish(resp, [fetch(rec["path"], folder)])
    if args.action not in ("run", "job", "download") or args.wait is None:
        return finish(resp)
    deadline, pause = time.time() + args.wait, 2
    while rec.get("state") in ("queued", "running") and time.time() < deadline:
        time.sleep(pause)
        pause = min(pause * 1.5, 15)
        r = call("comfy", {"action": "job", "id": rec["id"]})
        if r.get("status") == "ok":
            new = r["result"]
            if (new["state"], new.get("done_pct")) != (rec.get("state"), rec.get("done_pct")):
                pct = f" {new['done_pct']}%" if "done_pct" in new else ""
                print(f"-- {rec['id'][:8]}: {new['state']}{pct}", file=sys.stderr)
            resp, rec = r, r["result"]
    if rec.get("state") in ("queued", "running"):
        return finish({**resp, "status": "error",
                       "error": f"still {rec['state']} after {args.wait:.0f}s; it keeps running: "
                                f"`comfy job {rec['id']} --wait`"})
    if rec.get("state") != "done":
        return finish({**resp, "status": "error",
                       "error": f"run {rec.get('state')}: {rec.get('error') or 'no details'}"})
    got = []
    if not args.no_get:
        ready = [f for f in rec.get("files") or [] if f.get("path")]
        got = [fetch(f["path"], folder) for f in ready[:GET_MAX]]
        if len(ready) > GET_MAX:
            print(f"-- {len(ready) - GET_MAX} more files on the PC: `get PATH`", file=sys.stderr)
    return finish(resp, got)
