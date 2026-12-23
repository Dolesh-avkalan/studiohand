#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Studiohand command line: an agent (or a person) works in Blender, ComfyUI and
other programs through the Studiohand app running on the PC.

On the PC itself nothing has to be set up: the app's settings are found by
themselves. From another computer: save the connection from the app's "Connect an
agent" as studiohand.json in the working folder, or set STUDIOHAND_URL,
STUDIOHAND_AUTH and STUDIOHAND_KEY.

Start here:
  doctor                           is everything connected, and what to fix
  session start [--project P]      projects, the open scene, the last notes
  project start --name P --desc D  new project
  capabilities --search WORD       what already exists (look here before building a workaround)

Work:
  exec --project P --code @f.py --why "..."   run Blender Python (kept in the project's scripts)
  shot, inspect, status, gn, attrs, verify    look and check
  render, save, export, open, undo            files and changes
  omniverse ...                               Live USD stage inspection and previews
  comfy ...                                   ComfyUI: queue, models, workflows
  put / get / xfer / ls                       files on the PC (the folders the person opened)
  app, job                                    other programs and approved scripts

Finish:
  project note --name P --text T [--kind decision]
  session end --project P --summary S --next N

The person may have to allow some commands in the app's window: the command waits
for them. --pc NAME picks another PC, --blender worker the Blender in the background.
"""

import argparse
import base64
import hashlib
import json
import os
import random
import re
import secrets
import shlex
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent.parent))
sys.path[:0] = [str(ROOT / "client"), str(ROOT)]
import projectfiles as pf  # noqa: E402  (sibling module, stdlib only)
import capabilities as caps  # noqa: E402  (sibling module: the capability registry)
import mcpserver  # noqa: E402  (`mcp`: Studiohand as a connected tool)
import recipes  # noqa: E402  (`feature`: saved features of programs)
import comfycli  # noqa: E402  (`comfy`: ComfyUI on the PC)
import kicadcli  # noqa: E402  (live PCB editor and CLI)
import freecadcli  # noqa: E402  (live FreeCAD GUI)

DEFAULT_TIMEOUT = 180
VERIFY_TIMEOUT = 330


def settings_home():
    """Where the app keeps its settings on this PC."""
    if os.environ.get("STUDIOHAND_HOME"):
        return Path(os.environ["STUDIOHAND_HOME"])
    if os.name == "nt":
        return Path(os.environ.get("APPDATA") or Path.home() / "AppData" / "Roaming") / "Studiohand"
    return Path.home() / ".config" / "studiohand"


def load_config(path=None):
    """How to reach the gateway: {local_url, live_url, relay_auth, e2e_key, pc_name}.
    Order: --config / STUDIOHAND_CONFIG, STUDIOHAND_URL+AUTH+KEY, ./studiohand.json,
    then the app's own settings when it runs on this PC."""
    env = {k: os.environ.get(v) for k, v in (("live_url", "STUDIOHAND_URL"),
                                             ("relay_auth", "STUDIOHAND_AUTH"), ("e2e_key", "STUDIOHAND_KEY"))}
    path = path or os.environ.get("STUDIOHAND_CONFIG")
    if path and not Path(path).is_file():
        raise SystemExit(f"no connection file at {path}")
    cfg = None
    if not path and all(env.values()):
        cfg = {**env, "agent": os.environ.get("STUDIOHAND_AGENT") or None}
    else:
        try:
            os.listdir(settings_home())
        except FileNotFoundError:
            pass
        except PermissionError:
            raise SystemExit(SANDBOX.replace("blocks the network", "may not read Studiohand's settings")) from None
        # started by an app for an agent: a file the agent sent must not choose where this connects
        here = [] if os.environ.get("STUDIOHAND_FENCE") else ["studiohand.json"]
        for f in [path] if path else [*here, settings_home() / "config.json", settings_home() / "agent.json"]:
            if Path(f).is_file():
                try:
                    cfg = json.loads(Path(f).read_text(encoding="utf-8-sig"))
                except ValueError as e:
                    raise SystemExit(f"{f} is not valid JSON: {e}")
                break
    if cfg and "local_port" in cfg:             # the app's settings on this PC
        cfg = {"local_url": f"http://127.0.0.1:{cfg['local_port']}", "live_url": cfg.get("broker_url") or None,
               "relay_auth": cfg.get("relay_auth"), "e2e_key": cfg.get("e2e_key"),
               "pc_name": cfg.get("gateway_name")}
    if not cfg or not cfg.get("relay_auth") or not cfg.get("e2e_key") \
            or not (cfg.get("local_url") or cfg.get("live_url")):
        raise SystemExit("not connected to a Studiohand: open the Studiohand app on this PC, or for a PC "
                         "somewhere else run `pair ADDRESS` (the person sees the address under Connect an agent)")
    return cfg


def _parse_int_list(s):
    if not s:
        return []
    out = []
    for part in str(s).split(","):
        part = part.strip()
        if part:
            out.append(int(part))
    return out


def _routes(cfg, pc):
    """Addresses to try, in order: this PC directly, then the cloud broker."""
    local = cfg.get("local_url") if not pc or pc == cfg.get("pc_name") else None
    return [(n, u) for n, u in (("local", local), ("cloud", cfg.get("live_url"))) if u]


SANDBOX = ("your own sandbox blocks the network, so this command can't reach Studiohand. Studiohand itself may be fine: "
           "don't restart it. Tell the person: in the Studiohand window press Connect an agent > On this PC > Add to Codex "
           "(or their app), then restart the app. Or let this command run outside your sandbox")


class Blocked(RuntimeError):
    """The connection was stopped on this side."""


def _sandboxed(error, local=False):
    """Did a fence around this command stop the connection, rather than a closed app or a bad address?"""
    import getpass
    import socket
    error = getattr(error, "reason", error)
    if isinstance(error, PermissionError) or getattr(error, "winerror", None) == 10013:
        return True
    if local:       # this PC answers itself at once: silence means a firewall, "refused" means the app is closed
        return isinstance(error, OSError) and not isinstance(error, ConnectionRefusedError)
    try:
        user = getpass.getuser().lower()
    except Exception:       # noqa: BLE001
        user = ""
    return isinstance(error, (socket.gaierror, TimeoutError)) and bool(
        "sandbox" in user or os.environ.get("CODEX_SANDBOX_NETWORK_DISABLED"))


def _knock(url):
    """Is anyone at this PC's own address? Says so in seconds, where a blocked request would hang."""
    import socket
    from urllib.parse import urlsplit
    u = urlsplit(url)
    socket.create_connection((u.hostname, u.port or 80), 4).close()


def _post(cfg, url, cmd, timeout, pc):
    import urllib.request
    import relay_crypto
    key = relay_crypto.derive_key(cfg["e2e_key"])
    env = relay_crypto.seal(key, {**cmd, "ts": time.time()}, cmd["id"])
    if cfg.get("agent"):
        env["agent"] = cfg["agent"]
    req = urllib.request.Request(
        f"{url.rstrip('/')}/cmd?timeout={min(int(timeout), 580)}" + (f"&gw={pc}" if pc else ""),
        data=json.dumps(env).encode("utf-8"), method="POST",
        headers={"content-type": "application/json", "user-agent": "studiohand-client/1.0",
                 "x-relay-auth": cfg["relay_auth"]})
    with urllib.request.urlopen(req, timeout=int(timeout) + 20) as r:
        reply = json.loads(r.read().decode("utf-8"))
    if "ct" not in reply:       # the broker or the PC refused it before opening it
        raise RuntimeError(reply.get("error") or "no answer")
    return relay_crypto.open_env(key, reply).get("response") or {}


def live_request(cfg, ctype, payload, timeout, project="default", pc=None):
    """Send one encrypted command and return the answer. When a connection drops while
    the command runs, the same id is sent again: the gateway never runs an id twice,
    it hands back the answer."""
    import urllib.error
    cid = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S") + "-L" + secrets.token_hex(3)
    cmd = {"id": cid, "type": ctype, "payload": payload, "project": project, **({"pc": pc} if pc else {})}
    routes = _routes(cfg, pc)
    if not routes:
        raise RuntimeError(f"PC {pc!r} is only reachable through the cloud connection, which is off")
    t0, problem, reached, blocked = time.time(), None, False, False
    while True:
        for name, url in routes:
            try:
                if name == "local" and not reached:
                    try:
                        _knock(url)
                    except OSError as e:
                        problem, blocked = f"{name}: {e}", blocked or _sandboxed(e, local=True)
                        continue
                resp = _post(cfg, url, cmd, timeout, pc)
                resp.setdefault("id", cid)
                resp.setdefault("channel", name)
                if not resp.get("elapsed_ms"):
                    resp["elapsed_ms"] = int((time.time() - t0) * 1000)
                return resp
            except urllib.error.HTTPError as e:
                text = e.read(2000).decode("utf-8", "replace")
                if e.code in (401, 403):
                    raise RuntimeError("the key was refused: run `pair ADDRESS` again")
                problem = f"{name}: HTTP {e.code} {text[:200]}"
                if e.code in (408, 502, 504, 520, 522, 524):
                    reached, routes = True, [(name, url)]
                    break
            except urllib.error.URLError as e:
                problem, blocked = f"{name}: {e.reason}", blocked or _sandboxed(e)
            except (ConnectionError, TimeoutError) as e:     # dropped while it was running
                problem, reached, routes = f"{name}: {e or type(e).__name__}", True, [(name, url)]
                break
        if blocked and not reached:
            raise Blocked(SANDBOX)
        if not reached or time.time() - t0 > timeout:
            raise RuntimeError(problem or "no answer")
        time.sleep(1)


def _save_shots(resp, args=None):
    """Pictures in the answer -> files in ./shots (or --out / --out-prefix)."""
    cid = resp.get("id") or "shot"
    prefix, out = getattr(args, "out_prefix", None), getattr(args, "out", None)
    one, many = resp.pop("screenshot_b64", None), resp.pop("screenshots_b64", None) or []

    def put(path, b64):
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(base64.b64decode(b64))
        return str(path)
    if one:
        target = out if out and resp.get("type") in ("shot", "freecad", "kicad") else (f"{prefix}_{cid}.png" if prefix else f"shots/{cid}.png")
        resp["screenshot"] = resp["screenshot_local"] = put(target, one)
    if many:
        resp["screenshots"] = resp["screenshots_local"] = [
            put(f"{prefix}_{cid}_{m.get('label', i)}.png" if prefix else f"shots/{cid}_{m.get('label', i)}.png",
                m.get("b64", "")) for i, m in enumerate(many)]


def execute(cfg, ctype, payload, project, timeout, args=None, pc=None):
    """Send one command and return the response dict; never raises or exits for a
    connection problem. pc: which PC runs it (default --pc / the primary PC)."""
    pc = _pc(args, pc)
    blender = _blender(args)
    if blender and not ctype.startswith(("freecad", "omniverse", "kicad")) and isinstance(payload, dict) and "_blender" not in payload:
        payload = {**payload, "_blender": blender}
    try:
        resp = live_request(cfg, ctype, payload, timeout, project=project, pc=pc)
    except Blocked as e:
        return {"status": "error", "type": ctype, "error": str(e), "sandbox": True}
    except Exception as e:      # noqa: BLE001 - one clear error for every way to fail
        return {"status": "error", "type": ctype, "error":
                f"can't reach Studiohand ({e}). Is the app open on the PC? `doctor` checks every step"}
    _save_shots(resp, args)
    return resp


# ------------------------------------------------------------ project files
def _project(cfg, ctype, payload, project):
    r = execute(cfg, ctype, payload, project, 60)
    if r.get("status") != "ok":
        raise RuntimeError(r.get("error") or f"{ctype} failed")
    return r.get("result") or {}


def read_files(cfg, project, *paths):
    """{path: text or None} of a project on the PC."""
    return _project(cfg, "project_read", {"paths": list(paths)}, project).get("files") or {}


def write_files(cfg, project, files, why):
    return _project(cfg, "project_write", {"files": files, "why": why}, project).get("changed")


def edit_files(cfg, project, paths, edit, why):
    """Read, change and save project files. edit(files) gives the new texts. When another agent saved
    in between, start again from its version, so that nobody's note is lost."""
    for left in range(30, -1, -1):
        files = read_files(cfg, project, *paths)
        expect = {p: None if files.get(p) is None else hashlib.sha256(files[p].encode("utf-8")).hexdigest() for p in paths}
        try:
            return _project(cfg, "project_write", {"files": edit(files), "expect": expect, "why": why}, project).get("changed")
        except RuntimeError as e:
            if not left or "another agent changed" not in str(e):
                raise
            time.sleep(random.uniform(0.05, 0.5))


def _manifest(text, project):
    try:
        return json.loads(text) if text else pf.new_manifest(project)
    except ValueError:
        return pf.new_manifest(project)


def record_script(cfg, project, cmd_id, code, why, channel):
    """Keep a successful exec as scripts/<id>.py, so the scene can be rebuilt."""
    if not code.strip() or not cmd_id:
        return {"skipped": "nothing to record"}
    path = f"scripts/{pf.script_filename(cmd_id)}"
    try:
        write_files(cfg, project, {path: pf.script_body(code, cmd_id, why, channel)}, "record the script")
        return {"path": path}
    except RuntimeError as e:
        return {"path": path, "error": f"not recorded: {e}"}


def retire_scripts(cfg, project, ids, restore=False):
    """Move recorded scripts out of the replayable build (scripts/retired/) or back."""
    pairs = []
    for cid in ids:
        name = pf.script_filename(cid.strip().removesuffix(".py"))
        a, b = f"scripts/{name}", f"scripts/retired/{name}"
        pairs.append((b, a) if restore else (a, b))
    have = read_files(cfg, project, *[a for a, _ in pairs]) if pairs else {}
    moves = [(a, b) for a, b in pairs if have.get(a) is not None]
    if moves:
        write_files(cfg, project, {**{b: have[a] for a, b in moves}, **{a: None for a, _ in moves}},
                    "restore scripts" if restore else "retire scripts")
    return {"moved": [b for _, b in moves], "missing": [a for a, _ in pairs if have.get(a) is None]}


def _out(obj):
    print(json.dumps(obj, indent=1, ensure_ascii=False))


def run_project_command(args, cfg):
    action = getattr(args, "action", "")
    if action == "list":
        return _out(_project(cfg, "project_list", {}, "default"))
    p = _slug(args.name)
    if action == "start":
        if p == "default":
            raise SystemExit("cannot start the implicit 'default' project")
        if any(v is not None for v in read_files(cfg, p, "project.json", "PROJECT.md").values()):
            return _out({"project": p, "started": False, "exists": True,
                         "hint": f"resume it: session start --project {p}"})
        m = pf.new_manifest(p, (args.desc or "").strip(), title=args.title)
        return _out({"project": p, "started": True, "files": write_files(cfg, p, {
            "PROJECT.md": pf.render_project_md(m), "project.json": pf.dump_manifest(m)}, "start the project")})
    if action == "show":
        r = _project(cfg, "project_read", {"paths": ["PROJECT.md", "project.json"], "events": 20,
                                           "folders": ["scripts", "sessions"]}, p)
        files = r.get("files") or {}
        return _out({"project": p, "project_md": files.get("PROJECT.md"),
                     "manifest": _manifest(files.get("project.json"), p), **(r.get("names") or {}),
                     "recent_events": r.get("events")})
    if action == "retire":
        if not args.ids:
            raise SystemExit("project retire needs --ids")
        return _out({"project": p, **retire_scripts(cfg, p, _parse_str_list(args.ids), restore=args.restore)})
    if action == "rerun":
        return _rerun(args, cfg, p)
    both = ("PROJECT.md", "project.json")
    if action == "note":
        if not args.text:
            raise SystemExit("project note needs --text")

        def add(files):
            m = _manifest(files.get("project.json"), p)
            return {"PROJECT.md": pf.append_note(files.get("PROJECT.md") or pf.render_project_md(m), args.text, args.kind),
                    "project.json": pf.dump_manifest(pf.touch(m))}
        edit_files(cfg, p, both, add, "project note")
        return _out({"project": p, "noted": args.kind})
    if action == "status":
        if args.set not in pf.STATUSES:
            raise SystemExit(f"--set must be one of {pf.STATUSES}")
        edit_files(cfg, p, both[1:], lambda files: {"project.json": pf.dump_manifest(
            pf.touch(_manifest(files.get("project.json"), p), status=args.set))}, "project status")
        return _out({"project": p, "status": args.set})
    raise SystemExit("usage: project start|list|show|note|status|retire|rerun")


def _rerun(args, cfg, p):
    """Run the recorded scripts again, in order: rebuilds the scene."""
    names = (_project(cfg, "project_read", {"folders": ["scripts"]}, p).get("names") or {}).get("scripts") or []
    plan = []
    for n in pf.select_scripts(names, args.from_id, args.to_id):
        meta, code = pf.parse_script(read_files(cfg, p, f"scripts/{n}").get(f"scripts/{n}") or "")
        plan.append((n, meta, code))
    if args.dry_run or not plan:
        return _out({"project": p, "scripts": [
            {"file": n, "why": m.get("why"), "when": m.get("when")} for n, m, _ in plan]})
    results = []
    for n, meta, code in plan:
        r = execute(cfg, "exec", {"code": code, "why": f"rerun {n[:-3]}: {meta.get('why', '')}"[:200]},
                    p, DEFAULT_TIMEOUT, args)
        results.append({"file": n, "status": r.get("status"), "error": r.get("error")})
        print(f"-- {n}: {r.get('status')}", file=sys.stderr)
        if r.get("status") != "ok":
            break
    ok = len(results) == len(plan) and all(x["status"] == "ok" for x in results)
    _out({"project": p, "rerun": results, "complete": ok})
    sys.exit(0 if ok else 1)


def run_session_command(args, cfg):
    if args.action == "start":
        bundle = {}
        r = execute(cfg, "status", {}, args.project or "default", 30, args)
        d = r.get("result") or {}
        bundle["connection"] = {"ok": r.get("status") == "ok", "blender": d.get("blender_version") or d.get("version"),
                                "channel": r.get("channel"), "error": r.get("error")}
        if r.get("status") == "ok":
            bundle["blender_state"] = {k: d.get(k) for k in (
                "file", "dirty", "scene", "camera", "frame", "frame_range", "fps", "output_size", "engine",
                "samples", "material_override", "objects_without_material", "busy_rendering", "render_owner")}
        bundle["projects"] = _project(cfg, "project_list", {}, "default").get("projects") or []
        if args.project and args.project != "default":
            p = _slug(args.project)
            r = _project(cfg, "project_read", {"paths": ["PROJECT.md"], "events": 15,
                                               "folders": ["scripts", "sessions"]}, p)
            names = r.get("names") or {}
            cur = {"slug": p, "project_md": (r.get("files") or {}).get("PROJECT.md"),
                   "recent_events": r.get("events") or []}
            if names.get("sessions"):
                last = f"sessions/{names['sessions'][-1]}"
                cur["last_session"] = read_files(cfg, p, last).get(last)
            scripts = pf.select_scripts(names.get("scripts") or [])
            cur.update(scripts_total=len(scripts), scripts=scripts[-10:])
            bundle["project"] = cur
        caps.reset_state()      # hints show once per session again
        bundle["capabilities_card"] = caps.card_lines()
        if args.json:
            return _out(bundle)
        print(pf.format_context({k: v for k, v in bundle.items() if k != "capabilities_card"}))
        print("\n" + caps.format_card())
        return
    if not args.project or args.project == "default":
        raise SystemExit("session end needs --project <slug> (not default)")
    if not args.summary:
        raise SystemExit("session end needs --summary \"what was done\"")
    p, now = _slug(args.project), pf.utcnow()
    note = f"sessions/{pf.session_filename(now)[:-3]}-{secrets.token_hex(2)}.md"     # two agents may end in the same second
    first = args.summary.strip().splitlines()[0][:160]
    notes = "\n\n".join(x for x in (args.notes or "", caps.session_summary()) if x)

    def add(files):
        m = _manifest(files.get("project.json"), p)
        return {note: pf.render_session_md(p, args.summary, args.next or "", notes, args.author, now),
                "PROJECT.md": pf.append_note(files.get("PROJECT.md") or pf.render_project_md(m),
                                             f"Session: {first}", "milestone", now),
                "project.json": pf.dump_manifest(pf.touch(m, now, last_session=note))}
    edit_files(cfg, p, ("PROJECT.md", "project.json"), add, "session notes")
    _out({"project": p, "session_note": note})


def _health(url):
    import urllib.request
    req = urllib.request.Request(url.rstrip("/") + "/health", headers={"user-agent": "studiohand-client/1.0"})
    with urllib.request.urlopen(req, timeout=15) as r:
        return json.loads(r.read().decode("utf-8") or "{}")


def _private_file(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.unlink(missing_ok=True)
    with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w", encoding="utf-8") as f:
        json.dump(data, f)


def run_pair(args):
    """Connect to a PC somewhere else: ask, get the code from the person, receive an own key."""
    import urllib.error
    import urllib.request
    from urllib.parse import urlsplit
    import relay_crypto as rc
    waiting = settings_home() / "pairing.json"

    def send(url, msg):
        req = urllib.request.Request(url + "/pair", data=json.dumps(msg).encode(), method="POST",
                                     headers={"content-type": "application/json", "user-agent": "studiohand-client/1.0"})
        try:
            with urllib.request.urlopen(req, timeout=40) as r:
                reply = json.loads(r.read(65536))
        except urllib.error.HTTPError as e:
            raise SystemExit(f"pairing did not work: {e.read(500).decode('utf-8', 'replace') or e}") from None
        except (OSError, ValueError) as e:
            raise SystemExit(f"can't reach {url}: {getattr(e, 'reason', e)}") from None
        if reply.get("status") != "ok":
            raise SystemExit(f"pairing did not work: {reply.get('error') or 'no answer'}")
        return reply

    if not args.code:
        u = urlsplit(args.url or "")
        if not u.hostname or (u.scheme != "https" and u.hostname not in ("127.0.0.1", "localhost")):
            raise SystemExit("usage: pair https://ADDRESS --name \"Claude Code\"")
        url = f"{u.scheme}://{u.netloc}"
        private, public = rc.pair_keys()
        r = send(url, {"op": "start", "name": args.name, "pub": public})
        _private_file(waiting, {"url": url, "id": r["id"], "private": private, "public": public, "pc": r["pub"]})
        return _out({"status": "ok", "next": "The Studiohand window on the person's PC now shows a code. Ask them for it, "
                                             "then run: pair --code CODE (within 10 minutes)"})
    if not waiting.is_file():
        raise SystemExit("run `pair ADDRESS` first: the code belongs to that request")
    w = json.loads(waiting.read_text(encoding="utf-8"))
    key = rc.pair_key(w["private"], w["pc"], args.code, w["id"], w["public"], w["pc"])
    r = send(w["url"], {"op": "finish", "id": w["id"], "proof": rc.seal(key, {"pair": w["id"]}, f"{w['id']}:agent")})
    try:
        if r["sealed"]["id"] != f"{w['id']}:pc":
            raise ValueError("wrong answer")
        mine = rc.open_env(key, r["sealed"])
    except Exception:       # noqa: BLE001
        raise SystemExit("the answer did not come from that PC: nothing was saved. Start again") from None
    target = settings_home() / "agent.json"
    _private_file(target, {"live_url": w["url"], **mine})
    waiting.unlink(missing_ok=True)
    own = (settings_home() / "config.json").is_file()
    _out({"status": "ok", "connected": w["url"], "key_file": str(target),
          "next": (f"this computer has its own Studiohand: add --config \"{target}\" to reach the other PC. " if own else "")
          + "Run: doctor, then session start. Never print or commit the key file."})


def run_pcs(cfg, args):
    """Which PCs are connected right now."""
    pcs, errors = {}, []
    for name, url in _routes(cfg, None)[::-1]:
        try:
            for g in _health(url).get("gateways") or []:
                pcs[g.get("name")] = {**g, "via": name}
        except Exception as e:      # noqa: BLE001
            errors.append(f"{name}: {e}")
    _emit({"status": "ok" if pcs else "error", "type": "pcs", "pcs": list(pcs.values()),
           "error": None if pcs else "; ".join(errors) or "no PC connected: open the Studiohand app on the PC"})


def run_doctor(cfg, args):
    """Check every step from here to Blender and say what to fix."""
    checks = []

    def add(name, ok, detail, fix=None):
        checks.append({"check": name, "ok": ok, "detail": detail, **({"fix": fix} if fix and not ok else {})})
    try:
        __import__("relay_crypto")
        add("encryption", True, "ready")
    except BaseException as e:      # noqa: BLE001 - a broken wheel panics
        add("encryption", False, f"{type(e).__name__}: {str(e)[:120]}", "pip install cryptography")
    for name, url in _routes(cfg, _pc(args)):
        try:
            if name == "local":
                _knock(url)
            h = _health(url)
            names = [g.get("name") for g in h.get("gateways") or []]
            add(f"{name} connection", bool(names), f"PCs: {', '.join(map(str, names)) or 'none'}",
                "open the Studiohand app on the PC")
        except Exception as e:      # noqa: BLE001
            if _sandboxed(e, local=name == "local"):
                add(f"{name} connection", False, "blocked by your own sandbox",
                    "ask the person to let you run the Studiohand command outside your sandbox")
                continue
            add(f"{name} connection", False, str(getattr(e, "reason", e))[:160],
                "open the Studiohand app on this PC" if name == "local" else
                "check the address and that this computer may reach it")
    t0 = time.time()
    r = execute(cfg, "ping", {}, getattr(args, "project", None) or "default", 60, args)
    res = r.get("result") or {}
    if r.get("status") == "ok":
        add("blender", True, f"{res.get('version')} in {int((time.time() - t0) * 1000)} ms ({r.get('channel')})")
        want = _addon_version_in_repo()
        if want:                # the agent kit has no add-on to compare with
            add("blender add-on", res.get("addon_version") == want, f"runs {res.get('addon_version')}, this version has {want}",
                "update-addon (tell the person first)")
    else:
        add("blender", False, r.get("error") or "no answer",
            "open Blender with the Studiohand add-on on, or use --blender worker")
    # one working way to the PC is enough
    routes = [c["ok"] for c in checks if c["check"].endswith("connection")]
    ok = any(routes) and all(c["ok"] for c in checks if not c["check"].endswith("connection"))
    _out({"status": "ok" if ok else "problems", "checks": checks})
    for c in checks:
        print(f"{'ok ' if c['ok'] else '!! '}{c['check']}: {c['detail']}"
              + (f"\n   fix: {c['fix']}" if c.get("fix") else ""), file=sys.stderr)
    sys.exit(0 if ok else 1)


def _parse_str_list(s):
    if not s:
        return []
    return [p.strip() for p in str(s).split(",") if p.strip()]


SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,48}$")
PC_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,31}$")    # gateway_name of a PC


# ------------------------------------------------------------ project commands
def _slug(name):
    if not name or not SLUG_RE.match(name):
        raise SystemExit(f"invalid project slug {name!r} (a-z, 0-9, hyphen)")
    return name


def run(args):
    fenced = os.environ.get("STUDIOHAND_FENCE")
    if fenced and (getattr(args, "config", None) or args.command in mcpserver.NEVER):
        raise SystemExit("not available here")
    if fenced and args.command == "capabilities":
        mcpserver.fence(fenced)
    if args.command == "capabilities":
        return run_capabilities(args)
    if args.command == "pair":
        return run_pair(args)
    if args.command == "mcp":
        sys.stdin.reconfigure(encoding="utf-8")
        return mcpserver.Server().serve(sys.stdin)
    cfg = load_config(getattr(args, "config", None))
    if fenced:
        mcpserver.fence(fenced)
    try:
        return _run(args, cfg)
    except RuntimeError as e:
        _emit({"status": "error", "type": args.command, "error": str(e)})


def _run(args, cfg):
    if args.command == "project":
        return run_project_command(args, cfg)
    if args.command == "session":
        args.project = getattr(args, "project", None)
        return run_session_command(args, cfg)
    if args.command == "doctor":
        return run_doctor(cfg, args)
    if args.command == "update-addon":
        return run_update_addon(cfg, args)
    if args.command == "pcs":
        return run_pcs(cfg, args)
    if args.command == "blenders":
        r = execute(cfg, "blenders", {}, getattr(args, "project", None) or "default", 60, args)
        _emit({"status": r.get("status"), "type": "blenders", "result": r.get("result"),
               "error": r.get("error"), "channel": r.get("channel")})
    project = getattr(args, "project", "default") or "default"
    if project != "default" and not SLUG_RE.match(project):
        raise SystemExit(f"invalid project slug {project!r} (a-z, 0-9, hyphen)")
    args.project = project
    if args.command in ("put", "get"):
        return run_transfer(cfg, args, project)
    if args.command == "xfer":
        return run_xfer(cfg, args, project)
    if args.command == "open":
        return run_open(cfg, args, project)
    if args.command == "render":
        return run_render(cfg, args, project)
    if args.command == "cancel-render":
        return run_cancel_render(cfg, args, project)
    if args.command == "restart-blender":
        return run_restart_blender(cfg, args, project)
    if args.command == "worker":
        payload = worker_payload(args)
        return _emit(execute(cfg, "worker_" + args.action, payload, project, DEFAULT_TIMEOUT, args))
    if args.command == "job":
        return run_job(cfg, args, project)
    if args.command == "app":
        return run_app(cfg, args, project)
    if args.command == "feature":
        def run_program(program, argv, files, stdin):
            args.command, args.name, args.args, args.args_json = "app", program, None, json.dumps(argv)
            return run_job(cfg, args, project, files, stdin)
        return recipes.run(args, lambda t, p: execute(cfg, t, {k: v for k, v in p.items() if v not in (None, False)},
                                                      project, DEFAULT_TIMEOUT, args), _emit, run_program)
    if args.command == "kicad":
        ctype, payload = kicadcli.build(args)
        resp = execute(cfg, ctype, payload, project, getattr(args, "timeout", None) or DEFAULT_TIMEOUT, args)
        _add_file_keys(resp)
        return _emit(resp)
    if args.command == "freecad":
        ctype, payload = freecadcli.build(args)
        resp = execute(cfg, ctype, payload, project, getattr(args, "timeout", None) or DEFAULT_TIMEOUT, args)
        _add_file_keys(resp)
        return _emit(resp)
    if args.command == "omniverse":
        payload = {"action": args.action}
        action = args.action
        if action == "scene":
            payload["limit"] = args.limit
        elif action == "inspect":
            payload["prim"] = args.prim
        elif action not in ("status", "shot", "sim_status"):
            if not (args.stage_id and args.why):
                raise SystemExit("change/export requires --stage-id and --why; run omniverse status first")
            payload.update(stage_id=args.stage_id, why=args.why)
            if action == "preview":
                if not args.name:
                    raise SystemExit("preview requires --name")
                payload.update(name=args.name, shape=args.shape, position=args.position, size=args.size)
            elif action == "edit":
                if not args.ops:
                    raise SystemExit("edit requires --ops @operations.json")
                raw = Path(args.ops[1:]).read_text(encoding="utf-8") if args.ops.startswith("@") else args.ops
                payload["ops"] = json.loads(raw)
            elif action == "tick":
                payload["step"] = args.step
            elif action == "export":
                payload["dest"] = args.dest
            elif action == "frame":
                payload["prim"] = args.prim
            elif action == "sim_start":
                payload.update(engine=args.engine, duration=args.duration)
            elif action == "sim_step":
                payload["count"] = args.count
        ctype = "omniverse" if action in ("status", "scene", "inspect", "shot", "sim_status") else (
            "omniverse_file" if action == "export" else "omniverse_edit")
        return _emit(execute(cfg, ctype, payload, project, DEFAULT_TIMEOUT, args))
    if args.command == "comfy":
        return run_comfy(cfg, args, project)

    ctype = args.command
    payload = {}
    if ctype == "scene":
        payload = {"detail": args.detail, "target": args.target}
    elif ctype == "exec":
        code = args.code
        if code.startswith("@"):
            code = Path(code[1:]).read_text(encoding="utf-8")
        payload = {"code": code, "why": args.why or ""}
        if args.no_record:
            payload["probe"] = True
    elif ctype == "motion":
        ctype = "inspect"          # routed through inspect: no gateway update needed
        rng = _parse_range(args.frames)
        payload = {"motion": {k: v for k, v in {
            "targets": args.targets, "relative_to": args.relative_to,
            "start": rng[0] if rng else None, "end": rng[1] if rng else None,
            "step": rng[2] if rng else None, "positions": args.positions,
            "keys": args.keys, "match": args.match}.items() if v not in (None, False, "")}}
        if not (args.targets or args.keys):
            raise SystemExit("motion needs --targets and/or --keys")
    elif ctype == "shot":
        if args.focus and args.mode == "viewport":
            args.mode = "render"
        payload = {"mode": args.mode, "views": args.views,
                   "editor": args.editor, "target": args.target,
                   "open": not args.no_open,
                   "max_width": 0 if args.full else args.max_width}
        frames = _parse_frames(args.frames)
        if frames and args.mode != "render":
            raise SystemExit("--frames needs --mode render (on-screen modes show one frame)")
        if args.onion and len(frames) < 2:
            raise SystemExit("--onion needs --frames with at least 2 frames")
        if args.focus:
            payload.update({"focus": args.focus, "view": args.view, "margin": args.margin,
                            "size": args.size, "lens": args.lens, "no_clip": args.no_clip})
        if args.onion:
            payload["onion"] = True
        for k, v in (("frame", args.frame), ("frames", frames), ("camera", args.camera),
                     ("scene", args.scene), ("scale", args.scale), ("samples", args.samples),
                     ("cols", args.cols), ("cell_width", args.cell_width)):
            if v not in (None, [], ""):
                payload[k] = v
        if args.each:
            payload["each"] = True
        if args.maximize and args.mode != "editor":
            raise SystemExit("--maximize needs --mode editor")
        if args.tiles or args.zoom:
            if args.mode != "editor" or args.editor not in ("geonodes", "shader", "compositor"):
                raise SystemExit("--tiles / --zoom need --mode editor --editor geonodes|shader|compositor")
            payload.update({"tiles": bool(args.tiles), "zoom": args.zoom})
            if args.readable:
                payload["readable"] = args.readable
            if getattr(args, "timeout", None) is None:
                args.timeout = 240
        if frames and getattr(args, "timeout", None) is None:
            args.timeout = min(580, 60 + 45 * len(frames))
    elif ctype == "status":
        payload = {}
    elif ctype == "ls":
        payload = {"path": args.path, "pattern": args.pattern, "limit": args.limit}
    elif ctype == "rm":
        if not args.paths and not args.purge:
            raise SystemExit("rm needs paths (or --purge)")
        payload = {"paths": args.paths, "recursive": bool(args.recursive),
                   "purge": bool(args.purge), "dry_run": bool(args.dry_run)}
    elif ctype == "folder":
        payload = {"create": not args.list_only}
        if args.sub:
            payload["subfolders"] = _parse_str_list(args.sub)
    elif ctype == "save":
        if not args.name and not args.dest:
            raise SystemExit("save needs --name (copy / --beside) or --dest PATH.blend")
        payload = {"name": args.name}
        if args.dest:
            payload = {"dest": args.dest, "copy": bool(args.copy),
                       "overwrite": bool(args.overwrite)}
        elif args.beside:
            payload.update({"beside": True, "copy": bool(args.copy),
                            "overwrite": bool(args.overwrite)})
    elif ctype == "strips":
        payload = {"scene": args.scene, "limit": args.limit}
    elif ctype == "audio":
        if sum(bool(x) for x in (args.path, args.strip, args.scene_mix)) != 1:
            raise SystemExit("audio needs exactly one of --path, --strip, --scene")
        payload = {"path": args.path, "strip": args.strip, "mix": args.scene_mix,
                   "scene": args.in_scene, "against": args.against,
                   "marks": _parse_frames(args.marks), "fps": args.fps,
                   "start_frame": args.start_frame}
        payload = {k: v for k, v in payload.items() if v not in (None, [], "", False)}
        payload["per_frame"] = not args.no_per_frame
    elif ctype == "mixdown":
        payload = {"name": args.name, "dest": args.dest, "overwrite": bool(args.overwrite),
                   "analyze": bool(args.analyze), "marks": _parse_frames(args.marks)}
        payload = {k: v for k, v in payload.items() if v not in (None, [], "", False)}
    elif ctype == "export":
        payload = {"name": args.name, "format": args.format}
    elif ctype == "undo":
        action = "list" if args.list else ("redo" if args.redo else "undo")
        payload = {"action": action, "steps": args.steps}
        if args.force:
            payload["force"] = True
        if args.raw:
            payload["raw"] = True
    # ---- v5 high-level ----
    elif ctype == "inspect":
        payload = {"max_objects": args.max_objects, "mesh_stats": not args.no_mesh_stats}
    elif ctype == "inspect_shot":
        ctype = "inspect_and_shot"
        payload = {"shot_mode": args.shot_mode, "max_objects": args.max_objects}
    elif ctype == "gn":
        ctype = "gn_inspect"
        payload = {"group": args.group, "links": not args.no_links}
    elif ctype == "attrs":
        ctype = "gn_attributes"
        payload = {"object": args.object, "attributes": _parse_str_list(args.attributes),
                   "frames": _parse_int_list(args.frames)}
    elif ctype == "verify":
        ctype = "run_and_verify"
        code = args.code
        if code.startswith("@"):
            code = Path(code[1:]).read_text(encoding="utf-8")
        payload = {"code": code, "why": args.why or "",
                   "frames": _parse_int_list(args.frames),
                   "attributes": _parse_str_list(args.attributes),
                   "screenshots": _parse_int_list(args.shots),
                   "shot_mode": args.shot_mode,
                   "object": args.object}
        if args.no_record:
            payload["probe"] = True
    elif ctype == "batch":
        reqs = json.loads(Path(args.file).read_text(encoding="utf-8"))
        payload = {"requests": reqs}

    timeout = VERIFY_TIMEOUT if ctype == "run_and_verify" else \
        (getattr(args, "timeout", None) or DEFAULT_TIMEOUT)

    if ctype == "shot" and getattr(args, "restore_layout", False):
        resp, steps = _layout_steps(cfg, "restore", {}, project, args)
        resp["steps"] = steps
    elif ctype == "shot" and payload.get("mode") == "editor":
        resp = _shot_editor(cfg, payload, project, timeout, args)
    else:
        resp = execute(cfg, ctype, payload, project, timeout, args)
    hints = caps.match(payload.get("code", ""), "code") if ctype in ("exec", "run_and_verify") else []
    if resp.get("status") != "ok":
        diag = resp.get("diagnostics") or (resp.get("result") or {}).get("diagnostics") or {}
        hints += caps.match(f"{resp.get('error', '')}\n{diag.get('message', '')}", "error")
    if hints:
        _attach_hints(resp, hints)
    if resp.get("status") == "ok" and ctype in ("exec", "run_and_verify") \
            and not getattr(args, "no_record", False):
        resp["recorded"] = record_script(cfg, project, resp.get("id") or "",
                                         payload.get("code", ""), payload.get("why", ""),
                                         resp.get("channel", ""))
        if getattr(args, "supersedes", None) and "error" not in resp["recorded"]:
            try:
                resp["retired"] = retire_scripts(cfg, project, _parse_str_list(args.supersedes))
            except Exception as e:
                resp["retired"] = {"error": f"scripts not moved: {e}"}
    if resp.get("status") == "ok" and ctype == "undo" and not getattr(args, "keep_scripts", False):
        res = resp.get("result") or {}
        ids = [c["id"] for c in res.get("changes", []) if not c.get("probe")]
        if ids:
            try:
                resp["scripts"] = retire_scripts(cfg, project, ids,
                                                 restore=res.get("action") == "redo")
            except Exception as e:
                resp["scripts"] = {"error": f"scripts not moved: {e}"}
    _add_file_keys(resp)
    print(json.dumps(resp, indent=1, ensure_ascii=False))
    sys.stdout.flush()
    rel = (resp.get("result") or {}).get("_session") if isinstance(resp.get("result"), dict) else None
    if rel and rel.get("notice"):
        print(f"-- NOTICE from Blender since the last command: {json.dumps(rel['notice'])} "
              f"(file: {rel.get('file')}, unsaved: {rel.get('dirty')})", file=sys.stderr)
    if resp.get("status") != "ok":
        print(f"-- {ctype} FAILED: {resp.get('error')}", file=sys.stderr)
    sys.exit(0 if resp.get("status") == "ok" else 1)


def _add_file_keys(resp):
    """Top-level 'file' (single image) / 'files' (several) with the exact local
    paths written by THIS command — never guess from a folder listing."""
    single = resp.get("screenshot_local")
    many = resp.get("screenshots_local") or []
    if single and os.path.exists(single):
        resp["file"] = single
    if many:
        resp["files"] = [p for p in many if os.path.exists(p)]
        sheet = [p for p in resp["files"] if p.endswith("_sheet.png")]
        if sheet and "file" not in resp:
            resp["file"] = sheet[0]


def _parse_range(s):
    """'70-95' or '70-95:2' -> (start, end, step); None when empty."""
    if not s:
        return None
    m = re.match(r"^\s*(-?\d+)\s*-\s*(-?\d+)\s*(?::\s*(\d+))?\s*$", str(s))
    if not m:
        raise SystemExit(f"--frames wants start-end[:step], got {s!r}")
    return int(m.group(1)), int(m.group(2)), int(m.group(3) or 1)


def _parse_frames(s):
    """'1,20,40' or '1-75:15' (range with step) or a mix -> sorted unique ints."""
    if not s:
        return []
    out = set()
    for part in str(s).split(","):
        part = part.strip()
        if not part:
            continue
        m = re.match(r"^(-?\d+)-(-?\d+)(?::(\d+))?$", part)
        if m:
            a, b, st = int(m.group(1)), int(m.group(2)), int(m.group(3) or 1)
            out.update(range(a, b + 1, max(1, st)))
            out.add(b)
        else:
            out.add(int(part))
    return sorted(out)


LAYOUT_MAX_STEPS = 5


def _layout_steps(cfg, action, payload, project, args):
    """Repeat one add-on layout step (maximize | restore) until it reports
    ready / done. Each step is its own command: Blender sets the changed
    layout up in between (changing and drawing it at once crashed Blender)."""
    steps = []
    for _ in range(LAYOUT_MAX_STEPS):
        r = execute(cfg, "shot", {"layout": action, "editor": payload.get("editor"),
                                        "target": payload.get("target")}, project, 60, args)
        res = r.get("result") or {}
        if r.get("status") != "ok":
            return r, steps
        steps.append(res.get("did"))
        if res.get("state") in ("ready", "done"):
            return r, steps
        time.sleep(0.3)
    return {"status": "error", "error": f"layout {action} did not settle in "
                                        f"{LAYOUT_MAX_STEPS} steps: {steps}"}, steps


def _shot_editor(cfg, payload, project, timeout, args):
    """Editor capture. With --maximize (and always for --tiles / --zoom, or
    when the editor is not on screen): bring the editor up maximised in safe
    steps, capture, and put the user's layout back."""
    want = getattr(args, "maximize", False) or payload.get("tiles") or payload.get("zoom")
    if not want:
        resp = execute(cfg, "shot", payload, project, timeout, args)
        if resp.get("status") == "ok" or "needs_layout" not in str(resp.get("error", "")) \
                or not payload.get("open", True):
            return resp
    r, up = _layout_steps(cfg, "maximize", payload, project, args)
    try:
        if r.get("status") != "ok":
            return r
        resp = execute(cfg, "shot", payload, project, timeout, args)
    finally:
        back_r, back = _layout_steps(cfg, "restore", payload, project, args)
    resp["layout"] = {"maximized": up, "restored": back,
                      "restore_status": back_r.get("status"),
                      **({"restore_error": back_r.get("error")} if back_r.get("status") != "ok" else {})}
    return resp


def _pc(args, pc=None):
    """Target PC: explicit, else --pc, else STUDIOHAND_PC; None = primary."""
    pc = pc or getattr(args, "pc", None) or os.environ.get("STUDIOHAND_PC") or None
    if pc:
        pc = pc.strip().lower()
        if not PC_RE.match(pc):
            raise SystemExit(f"invalid PC name {pc!r} (a-z, 0-9, '-' or '_')")
    return pc


BLENDER_RE = re.compile(r"^[a-z][a-z0-9_-]{0,23}$")


def _blender(args):
    """Which Blender on the PC: --blender, else STUDIOHAND_BLENDER; None = main."""
    b = getattr(args, "blender", None) or os.environ.get("STUDIOHAND_BLENDER") or None
    if b:
        b = b.strip().lower()
        if not BLENDER_RE.match(b):
            raise SystemExit(f"invalid Blender name {b!r} (a-z, 0-9, '-' or '_')")
    return None if b == "main" else b


CHUNK_BYTES = 3 * 1024 * 1024       # per put/get request (4 MB after base64)


def _remote_target(dest, name):
    """--dest ending in / (or \\) is a folder: append the file name."""
    if dest.endswith(("/", "\\")):
        return dest + name
    return dest


def _frame_path(pattern, frame):
    """'sigh_####.png' or 'sigh_%04d.png' + 720 -> 'sigh_0720.png'."""
    if "%" in pattern:
        return pattern % frame
    m = re.search(r"#+", pattern)
    if not m:
        raise SystemExit("get --frames needs a frame pattern in the path: #### or %04d")
    return pattern[:m.start()] + str(frame).zfill(len(m.group(0))) + pattern[m.end():]


def _get_one(cfg, remote, target, project, timeout, args):
    """Download one file (chunked, sha256-checked); returns a result dict."""
    import hashlib
    target = Path(target)
    target.parent.mkdir(parents=True, exist_ok=True)
    off, want, total, resp = 0, None, None, {}
    digest = hashlib.sha256()
    # Stream to a sibling temporary file, then publish only after verification.
    # Large renders must not require the whole file to fit into client RAM.
    with tempfile.NamedTemporaryFile(dir=target.parent, prefix=".studiohand-",
                                     suffix=".part", delete=False) as fh:
        part = Path(fh.name)
        try:
            while True:
                resp = execute(cfg, "get", {"path": remote, "offset": off,
                                             "length": CHUNK_BYTES}, project, timeout, args)
                if resp.get("status") != "ok":
                    break
                r = resp.get("result") or {}
                if off == 0:
                    want, total = r.get("sha256"), int(r.get("total", -1))
                data = base64.b64decode(r.get("data_b64") or "")
                if (int(r.get("offset", -1)) != off or int(r.get("length", -1)) != len(data)
                        or int(r.get("total", -1)) != total or off + len(data) > total):
                    resp = {**resp, "status": "error", "error": "invalid download chunk"}
                    break
                fh.write(data)
                digest.update(data)
                off += len(data)
                if r.get("complete") and off == total:
                    break
                if not data or r.get("complete"):
                    resp = {**resp, "status": "error", "error": "incomplete download"}
                    break
            out = {"status": resp.get("status"), "type": "get", "remote": remote,
                   "error": resp.get("error"), "channel": resp.get("channel")}
            if resp.get("status") == "ok":
                got = digest.hexdigest()
                if want and got != want:
                    out.update(status="error", error=f"checksum mismatch ({got} != {want})")
                else:
                    fh.close()
                    os.replace(part, target)
                    out.update(file=str(target), bytes=off, sha256=got)
            return out
        finally:
            fh.close()
            part.unlink(missing_ok=True)


def _win_path_key(p):
    return (p or "").replace("/", "\\").rstrip("\\").lower()


def _status_summary(res):
    seq = res.get("sequencer") or {}
    return {k: v for k, v in {
        "file": res.get("file"), "dirty": res.get("dirty"), "scene": res.get("scene"),
        "scenes": res.get("scenes"), "camera": res.get("camera"),
        "frame_range": res.get("frame_range"), "fps": res.get("fps"),
        "strips": len(seq.get("strips") or []) or None}.items() if v is not None}


def run_open(cfg, args, project):
    """Switch Blender to another .blend (tier C) and wait until it is open."""
    payload = {"path": args.path, "why": f"open {args.path}"}
    if args.save and args.discard:
        raise SystemExit("open: pass --save or --discard, not both")
    if args.save:
        payload["unsaved"] = "save"
    elif args.discard:
        payload["unsaved"] = "discard"
    timeout = getattr(args, "timeout", None) or DEFAULT_TIMEOUT
    resp = execute(cfg, "open", payload, project, timeout, args)
    res = resp.get("result") or {}
    out = {"status": resp.get("status"), "type": "open", "error": resp.get("error"),
           "channel": resp.get("channel")}
    if resp.get("status") == "ok" and res.get("already_open"):
        out.update(already_open=True, file=res.get("file"), dirty=res.get("dirty"))
    elif resp.get("status") == "ok":
        target = res.get("opening")
        out.update(previous=res.get("previous"), saved_previous=res.get("saved_previous"),
                   snapshot=res.get("snapshot"))
        deadline = time.time() + float(args.wait)
        now = None
        while time.time() < deadline:
            time.sleep(1.5)
            try:
                p = execute(cfg, "status", {}, project, 30, args)
            except Exception:
                continue
            r = p.get("result") or {}
            if p.get("status") != "ok":
                continue
            if r.get("open_error"):
                out.update(status="error", error=f"Blender could not open it: {r['open_error']}")
                break
            if _win_path_key(r.get("file")) == _win_path_key(target):
                now = _status_summary(r)
                break
        if now:
            out["now"] = now
        elif out.get("status") == "ok":
            out.update(status="error",
                       error=f"Blender did not report {target} within {args.wait:.0f}s "
                             "(a big file may still be loading: check `status`)")
    elif res.get("unsaved"):
        out["hint"] = "open again with --save (keep the changes) or --discard (a copy is kept)"
    _emit(out)


def run_render(cfg, args, project):
    """Background render of a frame range; settings restore themselves after."""
    rng = _parse_range(args.frames)
    if not rng or rng[2] != 1:
        raise SystemExit("render --frames wants start-end (no step)")
    fmt = "mp4" if args.mp4 else args.format
    payload = {"start": rng[0], "end": rng[1], "output": args.out, "format": fmt,
               "hide": _parse_str_list(args.hide), "camera": args.camera,
               "scene": args.scene, "scale": args.scale, "quality": args.quality,
               "audio": bool(args.audio), "project": project,
               "why": args.why or f"render {args.frames} -> {args.out}"}
    payload = {k: v for k, v in payload.items() if v not in (None, [], "", False)}
    timeout = getattr(args, "timeout", None) or DEFAULT_TIMEOUT
    resp = execute(cfg, "render", payload, project, timeout, args)
    out = {"status": resp.get("status"), "type": "render", "result": resp.get("result"),
           "error": resp.get("error"), "channel": resp.get("channel")}
    if resp.get("status") == "ok" and args.wait:
        deadline = time.time() + float(args.wait)
        last, job = None, None
        while time.time() < deadline:
            time.sleep(5)
            try:
                p = execute(cfg, "status", {}, project, 30, args)
            except Exception:
                continue
            job = (p.get("result") or {}).get("agent_render")
            if not job:
                continue
            msg = f"-- render {job.get('done', 0)}/{job.get('total', '?')} frames"
            if msg != last:
                print(msg, file=sys.stderr)
                last = msg
            if not job.get("running"):
                break
        out["render"] = job
        if not job or job.get("running"):
            out.update(status="error", error=f"render still running after {args.wait:.0f}s; "
                                             "check `status` (agent_render) later")
        elif job.get("end_reason") not in ("complete", "finished (restored on check)"):
            out.update(status="error", error=f"render ended: {job.get('end_reason')}")
    _emit(out)


def run_cancel_render(cfg, args, project):
    """Stop the running render (the agent's or the user's) and wait until
    Blender is free again."""
    payload = {"project": project, "force": bool(args.force), "reload": bool(args.reload),
               "why": args.why or "cancel the running render"}
    payload = {k: v for k, v in payload.items() if v not in (None, False)}
    timeout = getattr(args, "timeout", None) or DEFAULT_TIMEOUT
    resp = execute(cfg, "render_cancel", payload, project, timeout, args)
    res = resp.get("result") or {}
    out = {"status": resp.get("status"), "type": "cancel-render", "result": res,
           "error": resp.get("error"), "channel": resp.get("channel")}
    if resp.get("status") == "ok" and res.get("cancelled") and args.wait:
        deadline = time.time() + float(args.wait)
        free = None
        while time.time() < deadline:
            time.sleep(2)
            try:
                p = execute(cfg, "status", {}, project, 30, args)
            except Exception:
                continue
            st = p.get("result") or {}
            if p.get("status") == "ok" and not st.get("busy_rendering"):
                free = st
                break
        if free is None:
            out.update(status="error", error=f"render still running after {args.wait:.0f}s: "
                                             "check `status` (busy_rendering)")
        else:
            out["now"] = _status_summary(free)
            if free.get("agent_render"):
                out["agent_render"] = free["agent_render"]
    elif resp.get("status") == "ok" and not res.get("cancelled"):
        out["note"] = "no render was running"
    if out.get("status") != "ok":
        hints = caps.match(out.get("error") or "", "error")
        if hints:
            _attach_hints(out, hints)
    _emit(out)


def run_restart_blender(cfg, args, project):
    """End a frozen / crashed Blender and start it again (the gateway does it;
    gateway 9.8 with blender_exe in its config)."""
    payload = {"force": bool(args.force), "path": args.path, "stop": bool(args.stop),
               "why": args.why or ("stop the worker" if args.stop else "restart Blender")}
    payload = {k: v for k, v in payload.items() if v not in (None, False)}
    timeout = getattr(args, "timeout", None) or max(DEFAULT_TIMEOUT, 240)
    resp = execute(cfg, "restart_blender", payload, project, timeout, args)
    out = {"status": resp.get("status"), "type": "restart-blender",
           "result": resp.get("result"), "error": resp.get("error"),
           "channel": resp.get("channel")}
    if out.get("status") != "ok":
        hints = caps.match(out.get("error") or "", "error")
        if hints:
            _attach_hints(out, hints)
    _emit(out)


def _job_arg_list(args):
    """--args "..." (repeatable, quoted like a shell line) and --args-json '[...]'."""
    out = []
    for chunk in args.args or []:
        for tok in shlex.split(chunk, posix=False):     # keeps backslashes in Windows paths
            if len(tok) >= 2 and tok[0] == tok[-1] and tok[0] in "\"'":
                tok = tok[1:-1]
            out.append(tok)
    if args.args_json:
        try:
            extra = json.loads(args.args_json)
        except ValueError as e:
            raise SystemExit(f"job --args-json: not JSON ({e})")
        if not isinstance(extra, list):
            raise SystemExit("job --args-json: must be a JSON list of strings")
        out += [str(a) for a in extra]
    return out


def worker_payload(args):
    def inline(value):
        return Path(value[1:]).read_text("utf-8") if value.startswith("@") else value

    p = {"id": args.id, "why": args.why, "offset": args.offset, "action_id": args.action_id}
    if args.action == "submit":
        if not args.prompt:
            raise SystemExit("worker submit requires --prompt")
        p.update(prompt=inline(args.prompt), model=args.model, inputs=args.inputs, output=args.output,
                 context_length=args.context_length, max_tokens=args.max_tokens, timeout=args.job_timeout,
                 format=args.format, reasoning_effort=args.reasoning_effort, cad=args.cad or None)
        if args.schema:
            p.update(schema=json.loads(inline(args.schema)), format="schema")
        if args.tools:
            p.update(tools=json.loads(inline(args.tools)))
        if args.accept:
            p["acceptance"] = json.loads(inline(args.accept))
        if getattr(args, "web", False):
            p["web"] = True
        if args.tools or args.cad or getattr(args, "web", False):
            p.update(max_steps=args.max_steps)
    return {k: v for k, v in p.items() if v is not None}


def run_job(cfg, args, project, files=None, stdin=None):
    """Run an approved script on the PC (outside Blender), or look at jobs."""
    def call(ctype, payload, timeout=None):
        return execute(cfg, ctype, payload, project, timeout or DEFAULT_TIMEOUT, args)

    def finish(resp, extra=None):
        out = {"status": resp.get("status"), "type": args.command, "result": resp.get("result"),
               "error": resp.get("error"), "channel": resp.get("channel"), **(extra or {})}
        if out.get("status") != "ok":
            hints = caps.match(out.get("error") or "", "error")
            if hints:
                _attach_hints(out, hints)
        _emit(out)

    if args.command == "app":
        pass
    elif args.list:
        return finish(call("job_status", {"list": True}))
    elif args.status or args.log:
        return finish(call("job_status", {"id": args.status or args.log,
                                          "tail": 200000 if args.log else 4000}))
    elif args.kill:
        return finish(call("job", {"kill": args.kill, "why": f"stop job {args.kill}"}))
    if args.command == "app":
        payload = {"program": args.name, "files": files or None, "stdin": stdin}
    elif args.name:
        payload = {"script": args.name}
    else:
        raise SystemExit("job: give a job name (`job --list` shows them) "
                         "or --status/--log/--kill ID")
    payload.update({"args": _job_arg_list(args), "timeout": args.job_timeout,
                    "detach": bool(args.detach or args.wait),
                    "why": args.why or f"{'run' if args.command == 'app' else 'job'} {args.name}"})
    payload = {k: v for k, v in payload.items() if v not in (None, False)}
    payload.setdefault("args", [])
    resp = call("job", payload)
    if resp.get("status") != "ok" or not args.wait:
        state = (resp.get("result") or {}).get("state")
        if resp.get("status") == "ok" and state not in ("running", "done", None):
            resp.update(status="error", error=f"{args.name} ended: {state}: see stderr_tail")
        return finish(resp)
    jid = (resp.get("result") or {}).get("id")
    deadline = time.time() + float(args.wait)
    last, rec = None, None
    while time.time() < deadline:
        time.sleep(5)
        try:
            p = call("job_status", {"id": jid, "tail": 4000}, 30)
        except Exception:
            continue
        rec = p.get("result") if p.get("status") == "ok" else rec
        if not rec:
            continue
        line = f"-- job {jid}: {rec.get('state')} {rec.get('elapsed_s', '')} s"
        tail = (rec.get("stdout_tail") or "").strip().splitlines()
        if tail:
            line += f" | {tail[-1][:100]}"
        if line != last:
            print(line, file=sys.stderr)
            last = line
        if rec.get("state") != "running":
            break
    out = {"status": "ok", "type": args.command, "result": rec, "channel": resp.get("channel")}
    if not rec or rec.get("state") == "running":
        out.update(status="error", error=f"job {jid} still running after {args.wait:.0f}s: "
                                         f"`job --status {jid}` later (it keeps running)")
    elif rec.get("state") != "done":
        out.update(status="error", error=f"job {jid} ended: {rec.get('state')} "
                                         f"(exit code {rec.get('exit_code')}): see stderr_tail")
    _emit(out)


def run_app(cfg, args, project):
    """Open / close / list the programs the user added in the app."""
    if args.action != "list" and not args.name:
        raise SystemExit(f"app {args.action}: give the app's name (`app list` shows them)")
    if args.action == "run":
        def text(f):
            return Path(f.removeprefix("@")).read_text(encoding="utf-8")
        return run_job(cfg, args, project, {Path(f.removeprefix("@")).name: text(f) for f in args.script or []},
                       text(args.stdin) if args.stdin else None)
    payload = {"action": args.action, "name": args.name, "args": _job_arg_list(args) or None,
               "cwd": args.cwd, "force": bool(args.force),
               "why": args.why or f"app {args.action} {args.name or ''}".strip()}
    payload = {k: v for k, v in payload.items() if v not in (None, False)}
    resp = execute(cfg, "app", payload, project, DEFAULT_TIMEOUT, args)
    out = {"status": resp.get("status"), "type": "app", "result": resp.get("result"),
           "error": resp.get("error"), "channel": resp.get("channel")}
    if out.get("status") != "ok":
        hints = caps.match(out.get("error") or "", "error")
        if hints:
            _attach_hints(out, hints)
    _emit(out)


def run_comfy(cfg, args, project):
    """ComfyUI on the PC (comfycli.py; gateway/comfy_adapter.py on the other end)."""
    def fetch(remote, folder):
        name = remote.replace("\\", "/").split("/")
        # run folder + file: two runs can both hold a 10_ComfyUI_00001_.png
        return _get_one(cfg, remote, Path(folder) / "_".join(name[-2:]).lstrip("_"),
                        project, DEFAULT_TIMEOUT, args)

    def attach(out):
        hints = caps.match(out.get("error") or "", "error")
        if hints:
            _attach_hints(out, hints)

    comfycli.run(args, lambda ctype, payload: execute(
        cfg, ctype, payload, project, DEFAULT_TIMEOUT, args), fetch, _emit, attach)


def _emit(out):
    out = {k: v for k, v in out.items() if v is not None}
    print(json.dumps(out, indent=1, ensure_ascii=False))
    if out.get("status") != "ok":
        print(f"-- {out.get('type')} FAILED: {out.get('error')}", file=sys.stderr)
    sys.exit(0 if out.get("status") == "ok" else 1)


def run_transfer(cfg, args, project):
    """put: local file -> Blender PC; get: Blender PC -> local file. Chunked,
    sha256-checked. Prints one JSON result like other commands."""
    import hashlib
    timeout = getattr(args, "timeout", None) or DEFAULT_TIMEOUT
    if args.command == "put":
        src = Path(args.local)
        if os.environ.get("STUDIOHAND_FENCE") and src.is_absolute():
            raise SystemExit("only files passed in `files` can be sent from here")
        if not src.is_file():
            raise SystemExit(f"no such file: {src}")
        remote = _remote_target(args.dest, args.name or src.name)
        upload = secrets.token_hex(8)
        resp, off = None, 0
        with src.open("rb") as fh:
            total = os.fstat(fh.fileno()).st_size
            digest = hashlib.sha256()
            for block in iter(lambda: fh.read(CHUNK_BYTES), b""):
                digest.update(block)
            fh.seek(0)
            checksum = digest.hexdigest()
            while True:
                part = fh.read(min(CHUNK_BYTES, total - off))
                if not part and off < total:
                    resp = {"status": "error", "error": "source file shrank during upload"}
                    break
                payload = {"path": remote, "data_b64": base64.b64encode(part).decode(),
                           "offset": off, "total": total, "upload": upload,
                           "sha256": checksum, "overwrite": bool(args.overwrite),
                           "why": f"put {src.name}"}
                resp = execute(cfg, "put", payload, project, timeout, args)
                if resp.get("status") != "ok":
                    break
                off += len(part)
                if total > CHUNK_BYTES:
                    print(f"-- put {src.name}: {off}/{total} bytes", file=sys.stderr)
                if off >= total:
                    if not (resp.get("result") or {}).get("complete"):
                        resp = {**resp, "status": "error", "error": "upload incomplete"}
                    break
        out = {"status": resp.get("status"), "type": "put", "local": str(src),
               "result": resp.get("result"), "error": resp.get("error"),
               "channel": resp.get("channel")}
    elif getattr(args, "frames", None):
        frames = _parse_frames(args.frames)
        folder = Path(args.out) if args.out else Path("downloads")
        files, failed = [], []
        for f in frames:
            remote = _frame_path(args.remote, f)
            one = _get_one(cfg, remote, folder / Path(remote.replace("\\", "/")).name,
                           project, timeout, args)
            (files if one.get("status") == "ok" else failed).append(
                one.get("file") if one.get("status") == "ok" else
                {"remote": remote, "error": one.get("error")})
            if len(frames) > 5:
                print(f"-- get {len(files) + len(failed)}/{len(frames)}", file=sys.stderr)
        out = {"status": "ok" if files and not failed else "error", "type": "get",
               "frames": len(frames), "files": files, "failed": failed or None,
               "error": f"{len(failed)} of {len(frames)} files failed" if failed else None}
    else:
        remote = args.remote
        target = Path(args.out) if args.out else Path("downloads") / Path(remote.replace("\\", "/")).name
        out = _get_one(cfg, remote, target, project, timeout, args)
    out = {k: v for k, v in out.items() if v is not None}
    print(json.dumps(out, indent=1, ensure_ascii=False))
    if out.get("status") != "ok":
        print(f"-- {out['type']} FAILED: {out.get('error')}", file=sys.stderr)
    sys.exit(0 if out.get("status") == "ok" else 1)


def run_xfer(cfg, args, project):
    """Copy a file from one PC to another: each chunk is a `get` on the source
    PC and a `put` on the target PC, through this client (both legs
    encrypted, nothing is kept here). sha256-checked at the end."""
    timeout = getattr(args, "timeout", None) or DEFAULT_TIMEOUT
    src_pc, dst_pc = _pc(None, args.from_pc), _pc(None, args.to_pc)
    if not src_pc or not dst_pc:
        raise SystemExit("xfer needs --from PC and --to PC (see `pcs`)")
    name = args.name or Path(args.remote.replace("\\", "/")).name
    dest = _remote_target(args.dest, name)
    upload = secrets.token_hex(8)
    off, total, digest, resp, put = 0, None, None, {}, {}
    while True:
        resp = execute(cfg, "get", {"path": args.remote, "offset": off,
                                          "length": CHUNK_BYTES}, project, timeout, args,
                       pc=src_pc)
        if resp.get("status") != "ok":
            resp = {**resp, "error": f"{src_pc}: {resp.get('error')}"}
            break
        r = resp.get("result") or {}
        if off == 0:
            total, digest = int(r.get("total") or 0), r.get("sha256")
        data = base64.b64decode(r.get("data_b64") or "")
        put = execute(cfg, "put", {
            "path": dest, "data_b64": base64.b64encode(data).decode(), "offset": off,
            "total": total, "upload": upload, "sha256": digest,
            "overwrite": bool(args.overwrite), "why": f"xfer {name} from {src_pc}"},
            project, timeout, args, pc=dst_pc)
        if put.get("status") != "ok":
            resp = {**put, "error": f"{dst_pc}: {put.get('error')}"}
            break
        off += len(data)
        if total > CHUNK_BYTES:
            print(f"-- xfer {name}: {off}/{total} bytes", file=sys.stderr)
        if r.get("complete") or not data or off >= total:
            break
    ok = resp.get("status") == "ok" and (put.get("result") or {}).get("complete")
    _emit({"status": "ok" if ok else "error", "type": "xfer",
           "from": f"{src_pc}:{args.remote}", "to": f"{dst_pc}:{(put.get('result') or {}).get('path', dest)}",
           "bytes": off if ok else None, "sha256": digest if ok else None,
           "error": None if ok else (resp.get("error") or "transfer incomplete")})


def run_update_addon(cfg, args):
    """Deliver this version's add-on to Blender (self_update, tier C) and wait
    until Blender actually runs it: the reload takes a while, and commands in
    between still run the old code."""
    want = _addon_version_in_repo()
    src = (ROOT / "addon" / "studiohand_addon.py") \
        .read_text(encoding="utf-8")
    project = getattr(args, "project", None) or "default"
    resp = execute(cfg, "self_update", {"source": src, "why": f"add-on {want}"},
                   project, 60, args)
    out = {"status": resp.get("status"), "type": "update-addon", "wanted": want,
           "error": resp.get("error")}
    if resp.get("status") == "ok":
        deadline = time.time() + float(getattr(args, "wait", None) or 120)
        seen = None
        while time.time() < deadline:
            time.sleep(3)
            try:
                p = execute(cfg, "ping", {}, project, 30, args)
            except Exception:
                continue
            seen = (p.get("result") or {}).get("addon_version")
            if p.get("status") == "ok" and seen == want:
                break
        out["running"] = seen
        if seen != want:
            out.update(status="error", error=f"Blender still runs add-on {seen} after the wait; "
                                              "check Blender's console, or restart Blender")
    out = {k: v for k, v in out.items() if v is not None}
    print(json.dumps(out, indent=1))
    if out.get("status") != "ok":
        print(f"-- update-addon FAILED: {out.get('error')}", file=sys.stderr)
    sys.exit(0 if out.get("status") == "ok" else 1)


def _addon_version_in_repo():
    f = ROOT / "addon" / "studiohand_addon.py"
    try:
        m = re.search(r'"version":\s*\(([^)]*)\)', f.read_text(encoding="utf-8"))
        return ".".join(x.strip() for x in m.group(1).split(",")) if m else None
    except OSError:
        return None


def main():
    # Windows pipes default to cp1252: prompts and names in other scripts would crash print()
    for out in (sys.stdout, sys.stderr):
        if hasattr(out, "reconfigure"):
            out.reconfigure(encoding="utf-8", errors="replace")
    run(build_parser().parse_args(_unmangle(sys.argv[1:])))


def _unmangle(argv):
    """Git Bash rewrites "@/renders" to "@C:/Program Files/Git/renders" before we see it."""
    if not os.environ.get("MSYSTEM"):
        return argv
    root = os.environ.get("EXEPATH", "").replace("\\", "/").rstrip("/")
    root = re.escape(root[:-4] if root.lower().endswith("/bin") else root) if root else r"[A-Za-z]:/[^\"]*?/Git"
    return [re.sub(r"@(?:%s|[A-Za-z]:/Program Files/Git)/" % root, "@/", a, flags=re.I) for a in argv]


def build_parser():
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--config", default=argparse.SUPPRESS)
    # SUPPRESS: with a default here, the subcommand's copy of this option would
    # overwrite a --project given before the command name with "default"
    common.add_argument("--project", default=argparse.SUPPRESS,
                        help="project namespace for this command (slug: a-z0-9-)")
    common.add_argument("--timeout", type=int, default=argparse.SUPPRESS)
    common.add_argument("--pc", default=argparse.SUPPRESS,
                        help="which PC runs the command (its gateway_name; see `pcs`). "
                             "Default: STUDIOHAND_PC, else the primary PC")
    common.add_argument("--blender", default=argparse.SUPPRESS,
                        help="which Blender on the PC: 'main' (the user's, default) or a "
                             "headless worker such as 'worker' (see `blenders`). "
                             "Default: STUDIOHAND_BLENDER, else main")
    ap = argparse.ArgumentParser(
        description=__doc__, parents=[common],
        formatter_class=argparse.RawDescriptionHelpFormatter,
        conflict_handler="resolve")
    sub = ap.add_subparsers(dest="command", required=True, metavar="COMMAND",
                            title="commands (run `client.py COMMAND -h` for details)")

    sub.add_parser("ping", parents=[common], help="is Blender reachable? (version, channel)")

    p = sub.add_parser("project", parents=[common],
                       help="create, inspect, annotate and replay projects")
    p.add_argument("action",
                   choices=["start", "show", "list", "note", "status", "rerun",
                            "retire"])
    p.add_argument("--name", default=None, help="project slug")
    p.add_argument("--desc", default=None, help="one-line description (start)")
    p.add_argument("--title", default=None, help="display title (start; default from slug)")
    p.add_argument("--text", default=None, help="note text (note)")
    p.add_argument("--kind", default="note", choices=list(pf.NOTE_KINDS),
                   help="note kind (note)")
    p.add_argument("--set", default=None, help=f"new status (status): {', '.join(pf.STATUSES)}")
    p.add_argument("--from", dest="from_id", default=None,
                   help="rerun: first script id to include")
    p.add_argument("--to", dest="to_id", default=None, help="rerun: last script id to include")
    p.add_argument("--dry-run", dest="dry_run", action="store_true",
                   help="rerun: list the scripts without running them")
    p.add_argument("--ids", default=None,
                   help="retire: script ids to move to scripts/retired/ (comma list)")
    p.add_argument("--restore", action="store_true",
                   help="retire: move them back into the build instead")

    p = sub.add_parser("session", parents=[common],
                       help="session start: context briefing; session end: handoff note")
    p.add_argument("action", choices=["start", "end"])
    p.add_argument("--summary", default=None, help="end: what was done this session")
    p.add_argument("--next", default=None, help="end: what should happen next")
    p.add_argument("--notes", default=None, help="end: anything else worth knowing")
    p.add_argument("--author", default="agent", help="end: who is writing the note")
    p.add_argument("--json", action="store_true", help="start: machine-readable output")

    p = sub.add_parser("_record")   # internal: background script upload
    p.add_argument("--job", required=True)

    p = sub.add_parser("scene", parents=[common])
    p.add_argument("--detail", default="objects",
                   choices=["objects", "materials", "node_tree"])
    p.add_argument("--target", default=None)

    p = sub.add_parser("exec", parents=[common], help="run bpy Python in Blender")
    p.add_argument("--code", required=True, help="bpy code, or @file.py")
    p.add_argument("--why", default=None, help="one-line intent (logged)")
    p.add_argument("--no-record", dest="no_record", action="store_true",
                   help="don't save this script into the project's scripts/ (a probe; "
                        "`undo` takes probes back together with the change before them)")
    p.add_argument("--supersedes", default=None,
                   help="script id(s) this one replaces, comma list: moved to "
                        "scripts/retired/ so the build stays clean")

    p = sub.add_parser("shot", parents=[common])
    p.add_argument("--mode", default="viewport",
                   choices=["viewport", "opengl", "render", "editor", "window"])
    p.add_argument("--max-width", dest="max_width", type=int, default=1280,
                   help="downscale to this width before sending (default 1280)")
    p.add_argument("--full", action="store_true",
                   help="send full resolution (slow on a far connection)")
    p.add_argument("--views", default="single", choices=["single", "4pack"],
                   help="viewport only: capture 4 angles stitched into one image")
    p.add_argument("--editor", default="shader",
                   choices=["shader", "geonodes", "compositor", "sequencer", "graph",
                            "dopesheet", "timeline", "image", "outliner", "properties",
                            "view3d", "text"],
                   help="editor mode: which editor to capture")
    p.add_argument("--frame", type=int, default=None,
                   help="show/render this frame (the user's frame is restored after)")
    p.add_argument("--frames", default=None,
                   help="render mode: several frames -> one contact sheet, "
                        "e.g. 1,20,40 or 1-75:15")
    p.add_argument("--camera", default=None, help="use this camera for the capture")
    p.add_argument("--scene", default=None, help="render mode: render this scene")
    p.add_argument("--scale", type=int, default=None,
                   help="render mode: resolution %% for the preview (e.g. 25)")
    p.add_argument("--samples", type=int, default=None,
                   help="render mode: samples for the preview (e.g. 32)")
    p.add_argument("--each", action="store_true",
                   help="with --frames: also return every frame as its own image")
    p.add_argument("--cols", type=int, default=None, help="contact sheet columns")
    p.add_argument("--cell-width", dest="cell_width", type=int, default=None,
                   help="contact sheet cell width in px (default 360)")
    p.add_argument("--target", default=None,
                   help="editor mode: material or node-group name to pin and show")
    p.add_argument("--no-open", dest="no_open", action="store_true",
                   help="editor mode: fail if the editor isn't in the layout, instead of "
                        "temporarily switching the largest area to it (restored after)")
    p.add_argument("--maximize", action="store_true",
                   help="editor mode: bring the editor up maximised for the capture and put "
                        "the user's layout back after (automatic for --tiles / --zoom and when "
                        "the editor is not on screen)")
    p.add_argument("--restore-layout", dest="restore_layout", action="store_true",
                   help="put the user's layout back after an interrupted --maximize "
                        "(nothing is captured)")
    p.add_argument("--tiles", action="store_true",
                   help="node editors: besides the overview, one readable close-up per "
                        "frame, left to right (big frames split into tiles)")
    p.add_argument("--zoom", default=None,
                   help='node editors: close-up of these frames / nodes, comma list of '
                        'labels, names or globs, e.g. "Record,Curve*"')
    p.add_argument("--readable", type=float, default=None,
                   help="--tiles/--zoom: text size in the PNG, 1.0 = like Blender at 100%% "
                        "(default 1.0; larger = more, smaller tiles)")
    p.add_argument("--focus", default=None,
                   help="close-up through a temporary camera framed on these, comma list: "
                        "Object, Armature:Bone, Armature:J_Bip_L_* (glob), "
                        "Armature:J_Bip_L_Hand+ (bone and all below it). Default mode render")
    p.add_argument("--view", default="camera",
                   help="focus: look from the scene camera's side (camera) or "
                        "front/back/left/right/top/bottom")
    p.add_argument("--margin", type=float, default=None, help="focus: framing margin (1.25)")
    p.add_argument("--size", type=int, default=None, help="focus: image size in px (800)")
    p.add_argument("--lens", type=float, default=None, help="focus: lens mm (50)")
    p.add_argument("--no-clip", dest="no_clip", action="store_true",
                   help="focus: keep things in front of the target (default: clipped away)")
    p.add_argument("--onion", action="store_true",
                   help="render --frames: also one image with all frames overlaid "
                        "(motion trail: blue = early, orange = late)")
    p.add_argument("-o", "--out", default=None, help="output png path")

    p = sub.add_parser("motion", parents=[common],
                       help="how things move, as numbers: speed per frame, pops, where "
                            "it settles, keyframes (read-only)")
    p.add_argument("--targets", default=None,
                   help="comma list: Object, Armature:Bone, Armature:J_Bip_L_*@tail (glob; "
                        "Bone+ = bone and all below it; @head/@tail/@both)")
    p.add_argument("--frames", default=None, help="start-end[:step] (default: scene range)")
    p.add_argument("--relative-to", dest="relative_to", default=None,
                   help="measure in this object's space (e.g. the laptop)")
    p.add_argument("--positions", action="store_true", help="also list positions (mm)")
    p.add_argument("--keys", default=None, help="also dump this object's keyframes")
    p.add_argument("--match", default=None, help="--keys: regex on the data path, e.g. Press")

    sub.add_parser("status", parents=[common],
                   help="what is open in Blender: file, unsaved changes, scene, camera, "
                        "frame/fps, render settings, override, lights, missing materials")

    p = sub.add_parser("ls", parents=[common],
                       help="list a folder (read-only; the open .blend's folder or "
                            "gateway-approved roots), image sequences grouped")
    p.add_argument("--path", default="//", help="folder; // = the open .blend's folder")
    p.add_argument("--pattern", default=None, help="regex filter on file names")
    p.add_argument("--limit", type=int, default=200)

    p = sub.add_parser("save", parents=[common],
                       help="save the open .blend (default: a copy in the gateway's "
                            "project folder; --beside: next to the open file)")
    p.add_argument("--name", default=None)
    p.add_argument("--dest", default=None,
                   help="save as this .blend and switch to it, e.g. @/blend/edit_v16.blend "
                        "(@/ = the project's managed folder) or an absolute path in the "
                        "write roots")
    p.add_argument("--beside", action="store_true",
                   help="save as <name>.blend next to the open file and switch to it")
    p.add_argument("--copy", action="store_true",
                   help="with --beside/--dest: write a copy, keep working in the current file")
    p.add_argument("--overwrite", action="store_true",
                   help="with --beside/--dest: replace an existing file")

    p = sub.add_parser("rm", parents=[common],
                       help="move files to _trash (recoverable) in the managed folder or the "
                            "gateway's folder; --purge empties the trash (tier C)")
    p.add_argument("paths", nargs="*",
                   help="absolute paths or @/..., globs allowed in the last part "
                        "(e.g. '...\\_auto\\before-agent-202610*')")
    p.add_argument("--recursive", action="store_true", help="allow folders")
    p.add_argument("--purge", action="store_true", help="empty the trash for good")
    p.add_argument("--dry-run", dest="dry_run", action="store_true",
                   help="show what would happen, change nothing")

    p = sub.add_parser("folder", parents=[common],
                       help="the project's managed folder on the PC (<managed_root>/<project>): "
                            "create its layout and list it (tier C)")
    p.add_argument("--sub", default=None,
                   help="subfolders to create (default: blend,renders,edit,ai,reference,"
                        "audio,final)")
    p.add_argument("--list", dest="list_only", action="store_true",
                   help="only list, create nothing")

    p = sub.add_parser("open", parents=[common],
                       help="switch Blender to another .blend and wait until it is open "
                            "(tier C)")
    p.add_argument("path", help="a .blend: a bare name = next to the open file, "
                                "//sub/x.blend, or an absolute path in the allowed roots")
    p.add_argument("--save", action="store_true",
                   help="the open file has unsaved changes: save it first")
    p.add_argument("--discard", action="store_true",
                   help="the open file has unsaved changes: drop them (a copy is kept "
                        "in the gateway folder)")
    p.add_argument("--wait", type=float, default=90,
                   help="seconds to wait for the new file to load")

    p = sub.add_parser("render", parents=[common],
                       help="background render of a frame range; scene settings restore "
                            "themselves afterwards (tier C)")
    p.add_argument("--frames", required=True, help="start-end, e.g. 540-720")
    p.add_argument("--out", required=True,
                   help="folder ending in \\ or / (frames named by number) or "
                        "folder\\prefix_ ; // = the open .blend's folder")
    p.add_argument("--format", default="png", choices=["png", "jpg", "exr", "mp4"])
    p.add_argument("--mp4", action="store_true", help="same as --format mp4 (H.264)")
    p.add_argument("--quality", default=None,
                   help="mp4 constant_rate_factor (default HIGH)")
    p.add_argument("--audio", action="store_true", help="mp4: include sound (AAC)")
    p.add_argument("--hide", default=None,
                   help="objects/collections to hide from this render only (comma list)")
    p.add_argument("--camera", default=None, help="render through this camera")
    p.add_argument("--scene", default=None, help="scene (default: the window's)")
    p.add_argument("--scale", type=int, default=None, help="resolution %%")
    p.add_argument("--why", default=None)
    p.add_argument("--wait", type=float, nargs="?", const=3600, default=None,
                   help="block until the render is done (optional max seconds, default "
                        "3600), printing progress")

    p = sub.add_parser("cancel-render", parents=[common],
                       help="stop the running render (the agent's or one the user started) "
                            "and wait until Blender is free (tier C)")
    p.add_argument("--force", action="store_true",
                   help="also stop a render another agent started for a different project")
    p.add_argument("--reload", action="store_true",
                   help="if the render shows inside the main window, stop it by reloading "
                        "the file (the open file is saved to a copy first)")
    p.add_argument("--wait", type=float, nargs="?", const=60, default=60,
                   help="seconds to wait until Blender is free (default 60; 0 = don't wait)")
    p.add_argument("--why", default=None)

    p = sub.add_parser("restart-blender", parents=[common],
                       help="end a frozen or crashed Blender and start it again; the "
                            "gateway does it (tier C)")
    p.add_argument("--stop", action="store_true",
                   help="with --blender WORKER: stop that headless Blender (no restart)")
    p.add_argument("path", nargs="?", default=None,
                   help=".blend to open (default: the last one)")
    p.add_argument("--force", action="store_true",
                   help="restart even though Blender still answers (unsaved changes are lost)")
    p.add_argument("--why", default=None)

    p = sub.add_parser("job", parents=[common],
                       help="run an approved script from jobs/ on the Blender PC, outside "
                            "Blender (GPU, ffmpeg); tier C")
    p.add_argument("name", nargs="?", default=None, help="job name (jobs/NAME.py)")
    p.add_argument("--args", action="append", default=None, metavar="STRING",
                   help="the job's arguments as one quoted line, e.g. --args \"--ref @/a.wav "
                        "--out @/s.json\" (repeatable; @/ = the project's folder on the PC; "
                        "a single dash-led word needs --args=--word)")
    p.add_argument("--args-json", default=None, metavar="JSON",
                   help="the arguments as a JSON list of strings")
    p.add_argument("--job-timeout", type=float, default=None, dest="job_timeout",
                   help="seconds the job may run (default: its manifest value; capped by the "
                        "gateway's job_max_timeout)")
    p.add_argument("--detach", action="store_true",
                   help="start it and return a job id at once (needed beyond ~100 s)")
    p.add_argument("--wait", type=float, nargs="?", const=3600, default=None,
                   help="detach, then wait until it ends, printing progress "
                        "(optional max seconds, default 3600)")
    p.add_argument("--status", default=None, metavar="ID", help="state of a job + output tail")
    p.add_argument("--log", default=None, metavar="ID", help="the last 200 KB of a job's output")
    p.add_argument("--kill", default=None, metavar="ID", help="stop a running job")
    p.add_argument("--list", action="store_true",
                   help="the PC's scripts, whether each is approved, "
                        "and the recent runs")
    p.add_argument("--why", default=None)

    p = sub.add_parser("worker", parents=[common], help="delegate a draft or software task to a local LLM")
    p.add_argument("action", choices=("list", "submit", "status", "result", "cancel", "history", "tools",
                                      "transcript", "approve", "reject"))
    p.add_argument("id", nargs="?")
    p.add_argument("--prompt")
    p.add_argument("--model")
    p.add_argument("--input", action="append", dest="inputs")
    p.add_argument("--output")
    p.add_argument("--context-length", type=int)
    p.add_argument("--max-tokens", type=int)
    p.add_argument("--job-timeout", type=int)
    p.add_argument("--format", choices=("text", "json"))
    p.add_argument("--schema")
    p.add_argument("--reasoning-effort", choices=("none", "minimal", "low", "medium", "high", "xhigh", "max"))
    p.add_argument("--tools", help="JSON grants or @FILE")
    p.add_argument("--web", action="store_true", help="grant public web search and page fetch to this worker")
    p.add_argument("--cad", action="store_true", help="bounded unattended CAD modeling with native file acceptance")
    p.add_argument("--accept", help="senior-specified CAD acceptance checks JSON or @FILE")
    p.add_argument("--max-steps", type=int)
    p.add_argument("--action-id", help="exact pending action ID to approve or reject")
    p.add_argument("--offset", type=int)
    p.add_argument("--why")

    p = sub.add_parser("app", parents=[common],
                       help="the PC's other programs: list, open a window, close, or run one "
                            "from its command line and get its output (tier C)")
    p.add_argument("action", choices=["list", "open", "close", "run"])
    p.add_argument("name", nargs="?", default=None, help="app name from `app list`")
    p.add_argument("--args", action="append", default=None, metavar="STRING",
                   help="the program's arguments as one quoted line (files: @/ = the "
                        "project's folder; paths must be inside the allowed folders)")
    p.add_argument("--args-json", default=None, metavar="JSON",
                   help="the arguments as a JSON list of strings")
    p.add_argument("--script", action="append", default=None, metavar="@FILE",
                   help="run: a script you wrote; put {file:NAME} into the arguments where its path belongs "
                        "(repeatable; only for programs where the person allowed scripts)")
    p.add_argument("--stdin", default=None, metavar="@FILE", help="run: text the program gets as its input (same rule)")
    p.add_argument("--cwd", default=None, help="working folder (default: the program's folder)")
    p.add_argument("--force", action="store_true",
                   help="close: end it even if it asks to save (unsaved work is lost)")
    p.add_argument("--detach", action="store_true", help="run: return an id at once (`job --status ID`)")
    p.add_argument("--wait", type=float, nargs="?", const=3600, default=None,
                   help="run: wait until it ends, printing progress (default up to 3600 s)")
    p.add_argument("--job-timeout", type=float, default=None, dest="job_timeout",
                   help="run: seconds it may take")
    p.add_argument("--why", default=None)

    recipes.add_parser(sub, common)
    comfycli.add_parser(sub, common)
    freecadcli.add_parser(sub, common)
    kicadcli.add_parser(sub, common)
    p = sub.add_parser("omniverse", parents=[common],
                       help="inspect and edit the live Omniverse stage, capture viewport and control simulation")
    p.add_argument("action", choices=["status", "scene", "inspect", "preview", "build", "edit", "tick", "undo", "frame", "shot", "export", "physics_setup", "sim_status", "sim_start", "sim_pause", "sim_resume", "sim_step", "sim_stop", "sim_reset"])
    p.add_argument("--limit", type=int, default=100, help="scene: maximum prims (1–200)")
    p.add_argument("--prim", default=None, help="inspect: absolute USD prim path")
    p.add_argument("--stage-id", default=None, help="preview: current stage ID from status")
    p.add_argument("--name", default=None, help="preview: unique USD identifier")
    p.add_argument("--shape", choices=["cube", "sphere"], default="cube")
    p.add_argument("--position", type=float, nargs=3, default=[0.0, 0.0, 0.0])
    p.add_argument("--size", type=float, default=1.0, help="cube side / sphere diameter, in stage units")
    p.add_argument("--ops", default=None, help="edit: JSON operation list or @operations.json")
    p.add_argument("--step", type=int, default=0, help="tick: deterministic simulated telemetry step")
    p.add_argument("--engine", choices=["physx", "basic"], default="physx", help="sim_start: native PhysX or limited basic gravity solver")
    p.add_argument("--duration", type=int, default=30, help="sim_start: simulation seconds, 1–120")
    p.add_argument("--count", type=int, default=1, help="sim_step: fixed 1/60 s steps while paused, 1–60")
    p.add_argument("--dest", default=None, help="export: new .usda file in a permitted project folder")
    p.add_argument("--why", default=None, help="reason for the scene change or export")

    p = sub.add_parser("put", parents=[common],
                       help="upload a local file to the Blender PC (tier C)")
    p.add_argument("local", help="local file")
    p.add_argument("--dest", required=True,
                   help="remote folder ending in / (e.g. //Audio/) or full path; "
                        "// = the open .blend's folder")
    p.add_argument("--name", default=None, help="remote file name (default: local name)")
    p.add_argument("--overwrite", action="store_true")

    p = sub.add_parser("get", parents=[common],
                       help="download a file from the Blender PC")
    p.add_argument("remote", help="remote path, e.g. //Audio/CF_mix.wav; with --frames a "
                                  "pattern: D:\\R\\seq\\sigh_####.png (or %%04d)")
    p.add_argument("-o", "--out", default=None,
                   help="local path (default downloads/<name>); with --frames a folder")
    p.add_argument("--frames", default=None,
                   help="fetch a range of a numbered sequence in one call: 700-740, "
                        "700-740:5, 1,20,40")

    p = sub.add_parser("xfer", parents=[common],
                       help="copy a file from one PC to another (tier C on --to)")
    p.add_argument("remote", help="path on the source PC, e.g. @/renders/x.mp4 or D:\\R\\x.mp4")
    p.add_argument("--from", dest="from_pc", required=True, help="source PC (gateway_name)")
    p.add_argument("--to", dest="to_pc", required=True, help="target PC (gateway_name)")
    p.add_argument("--dest", required=True,
                   help="folder ending in / (e.g. @/ai/) or full path on the target PC")
    p.add_argument("--name", default=None, help="file name on the target (default: same)")
    p.add_argument("--overwrite", action="store_true")

    sub.add_parser("blenders", parents=[common],
                   help="the Blenders on the PC: the user's (main) and headless workers, "
                        "with their open file and whether each is online")
    p = sub.add_parser("pair", parents=[common],
                       help="connect to a Studiohand on another computer: ask, then finish with the code the person gives you")
    p.add_argument("url", nargs="?", default=None, help="the address the person gave you")
    p.add_argument("--name", default="An agent", help="your name, shown to the person, e.g. \"Claude Code\"")
    p.add_argument("--code", default=None, help="the code from the Studiohand window")
    sub.add_parser("mcp", parents=[common], help="run as a connected tool (MCP) for Codex, Claude, Cursor: they start it")
    sub.add_parser("pcs", parents=[common],
                   help="list the PCs (gateways) connected")

    p = sub.add_parser("audio", parents=[common],
                       help="analyse sound: loudness per frame, hits, harshness, "
                            "pitched/pitchless, key, clash check, waveform PNG")
    p.add_argument("--path", default=None, help="sound file on the PC (// = .blend folder)")
    p.add_argument("--strip", default=None, help="a sound strip in the edit")
    p.add_argument("--scene", dest="scene_mix", action="store_true",
                   help="a mixdown of the whole edit as it plays now")
    p.add_argument("--in-scene", dest="in_scene", default=None,
                   help="scene to use (default: the one open in the window)")
    p.add_argument("--against", default=None,
                   help="second sound file: key + chroma comparison (clash risk)")
    p.add_argument("--marks", default=None, help="frames to mark, e.g. 363,381")
    p.add_argument("--fps", type=float, default=None)
    p.add_argument("--start-frame", dest="start_frame", type=int, default=None,
                   help="--path: the edit frame the file starts on (default 1)")
    p.add_argument("--no-per-frame", dest="no_per_frame", action="store_true",
                   help="drop the per-frame loudness list from the output")

    p = sub.add_parser("mixdown", parents=[common],
                       help="render the edit's sound to a WAV (verified full length; tier C)")
    p.add_argument("--dest", default=None, help="e.g. //Audio/CF_mix_A.wav (default: "
                                                "gateway project folder)")
    p.add_argument("--name", default=None, help="file name when --dest is not given")
    p.add_argument("--overwrite", action="store_true")
    p.add_argument("--analyze", action="store_true", help="also run the audio analysis")
    p.add_argument("--marks", default=None, help="frames to mark in the analysis")

    p = sub.add_parser("strips", parents=[common],
                       help="the sequencer as data: strips, sources, volumes, keys")
    p.add_argument("--scene", default=None)
    p.add_argument("--limit", type=int, default=500)

    sub.add_parser("doctor", parents=[common],
                   help="check every step from here to Blender and say what to fix")

    p = sub.add_parser("update-addon", parents=[common],
                       help="send this version's add-on to Blender and wait until it runs (tier C)")
    p.add_argument("--wait", type=float, default=120, help="seconds to wait for the reload")

    p = sub.add_parser("export", parents=[common])
    p.add_argument("--name", required=True)
    p.add_argument("--format", default="glb", choices=["glb", "gltf", "fbx", "obj"])

    p = sub.add_parser("undo", parents=[common],
                       help="take back the agent's last change(s), by change (up to 32); "
                            "their scripts move to scripts/retired/")
    p.add_argument("--steps", type=int, default=1, help="how many agent changes (1-32)")
    p.add_argument("--redo", action="store_true", help="put undone changes back")
    p.add_argument("--list", action="store_true", help="show the agent's change history")
    p.add_argument("--force", action="store_true",
                   help="also take back the user's own edits made in between")
    p.add_argument("--raw", action="store_true",
                   help="old behaviour: N plain Blender undo steps")
    p.add_argument("--keep-scripts", dest="keep_scripts", action="store_true",
                   help="don't move the undone changes' scripts")

    # ---- v5 high-level commands ----
    p = sub.add_parser("inspect", parents=[common],
                       help="dense one-shot snapshot: blender+scene+GN+diagnostics")
    p.add_argument("--max-objects", dest="max_objects", type=int, default=60)
    p.add_argument("--no-mesh-stats", dest="no_mesh_stats", action="store_true")

    p = sub.add_parser("inspect_shot", parents=[common], help="inspect + screenshot")
    p.add_argument("--shot-mode", dest="shot_mode", default="viewport",
                   choices=["viewport", "opengl", "window"])
    p.add_argument("--max-objects", dest="max_objects", type=int, default=60)
    p.add_argument("--out-prefix", dest="out_prefix", default="shots/inspect")

    p = sub.add_parser("gn", parents=[common], help="deep Geometry Nodes report")
    p.add_argument("--group", default=None, help="node group name (default: auto)")
    p.add_argument("--no-links", dest="no_links", action="store_true")

    p = sub.add_parser("attrs", parents=[common],
                       help="attribute statistics (evaluated mesh)")
    p.add_argument("--object", default=None)
    p.add_argument("--attributes", default=None, help="comma list (default: all)")
    p.add_argument("--frames", default=None, help="comma list, e.g. 1,30,60")

    p = sub.add_parser("verify", parents=[common],
                       help="run code + walk frames + measure attributes + shots")
    p.add_argument("--code", required=True, help="bpy code, or @file.py")
    p.add_argument("--why", default=None)
    p.add_argument("--frames", default=None, help="comma list of stop frames")
    p.add_argument("--attributes", default=None, help="comma list of attributes")
    p.add_argument("--shots", default=None, help="comma list of frames to shoot")
    p.add_argument("--shot-mode", dest="shot_mode", default="viewport")
    p.add_argument("--object", default=None, help="object to measure (default: auto)")
    p.add_argument("--out-prefix", dest="out_prefix", default="shots/verify")
    p.add_argument("--no-record", dest="no_record", action="store_true",
                   help="don't save this script into the project's scripts/")
    p.add_argument("--supersedes", default=None,
                   help="script id(s) this one replaces (moved to scripts/retired/)")

    p = sub.add_parser("batch", parents=[common],
                       help="several read-only commands, one round trip")
    p.add_argument("--file", required=True,
                   help="json file: [{cmd, args}, ...] (max 20, read-only cmds)")
    p.add_argument("--out-prefix", dest="out_prefix", default="shots/batch")

    p = sub.add_parser("capabilities",
                       help="what Studiohand can do: search before building a workaround "
                            "(offline, from client/capabilities.py)")
    p.add_argument("--search", default=None, help="words, e.g. 'undo' or 'small detail'")
    p.add_argument("--card", action="store_true", help="only the short problem -> command card")
    p.add_argument("--markdown", action="store_true", help="print docs/capabilities.md")
    p.add_argument("--write", action="store_true",
                   help="regenerate docs/capabilities.md and the cheat sheet in CLAUDE.md / AGENTS.md")
    p.add_argument("--sheet", action="store_true",
                   help="print the cheat sheet (every capability, one line each, by job)")
    return ap


def run_capabilities(args):
    if args.write:
        caps.DOCS_PATH.write_text(caps.render_markdown(), encoding="utf-8")
        print(f"wrote {caps.DOCS_PATH}")
        for name in caps.write_sheet_blocks():
            print(f"updated the cheat sheet in {name}")
    elif getattr(args, "sheet", False):
        print(caps.format_sheet(), end="")
    elif args.markdown:
        print(caps.render_markdown(), end="")
    elif args.card:
        print(caps.format_card())
    else:
        hits = caps.search(args.search)
        if not hits:
            print(f"nothing matches {args.search!r}; `capabilities` lists everything")
        print("\n\n".join(caps.format_entry(c) for c in hits))


def _attach_hints(resp, hints):
    """Show each hint once per session: in the JSON (`hints`) and on stderr."""
    new, seen_caps = [], set()
    for h in caps.fresh_hints(hints):
        if h["capability"] not in seen_caps:      # one hint per capability per response
            seen_caps.add(h["capability"])
            new.append(h)
    if new:
        resp.setdefault("hints", []).extend(h["hint"] for h in new)
        for h in new:
            print(f"-- HINT ({h['capability']}): {h['hint']}", file=sys.stderr)


if __name__ == "__main__":
    main()

