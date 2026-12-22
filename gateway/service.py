# SPDX-License-Identifier: GPL-3.0-or-later
"""The running Studiohand: settings, approvals, connections and the status the window shows.

  agent -> local server (127.0.0.1) or cloud broker -> Service.on_envelope -> gateway.handle
"""

import collections
import json
import os
import re
import select
import shutil
import socket
import subprocess
import sys
import threading
import time
import urllib.request
from pathlib import Path

ROOT = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent.parent))
for _p in (str(ROOT), str(ROOT / "client"), str(ROOT / "gateway")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import gateway as gw  # noqa: E402
import features
import freecad_bridge
import worker_policy
import kicad_adapter
import probe  # noqa: E402
import relay_crypto as rc  # noqa: E402
import remote  # noqa: E402
from approvals import Approvals  # noqa: E402
from localserver import LocalServer  # noqa: E402
from pairing import MAX_AGENTS, Pairing  # noqa: E402
from store import Settings  # noqa: E402
from weblink import WebLink  # noqa: E402
from workspace import Workspace  # noqa: E402

VERSION = gw.GATEWAY_VERSION
WORKER_PORT = 9891
SEEN_MAX = 500
PART = 500_000          # characters in one message to the broker
# what the person reads in an approval request
WORDS = {
    "worker_submit": "generate a draft with a local model", "worker_cancel": "cancel local inference",
    "worker_approve": "approve the local worker action", "worker_reject": "reject the local worker action",
    "exec": "run a script in Blender", "run_and_verify": "run a script in Blender and check it",
    "undo": "undo changes in Blender", "save": "save a Blender file", "open": "open another Blender file",
    "export": "export from Blender", "render": "start a render", "render_cancel": "stop a render",
    "restart_blender": "start or restart Blender", "self_update": "update the Blender add-on",
    "put": "write a file", "rm": "move files to the trash folder", "mixdown": "write an audio file",
    "folder": "make the project's folders", "app": "open or close a program",
    "feature_save": "save a feature of a program", "job": "run a script on this PC",
    "kicad_edit": "edit the live KiCad PCB",
    "kicad_file": "create a KiCad board, save a version, run checks or export files",
    "freecad_edit": "change the live FreeCAD document",
    "freecad_file": "open, import, save or export a FreeCAD document",
    "omniverse_edit": "edit the isolated Omniverse scene layer, frame the viewport or control simulation",
    "omniverse_file": "export the managed Omniverse USD layer",
    "comfy_edit": "change ComfyUI", "comfy_run": "run a ComfyUI workflow",
    "comfy_download": "download a model file",
}
NEVER_ASK = {"project_write"}       # text notes inside the workspace


def _is_drive(path):
    p = Path(path)
    return bool(p.drive) and str(p) == p.anchor


def jobs_home(settings):
    """The jobs folder next to the settings, filled with the ones that ship with the app."""
    d = settings.home / "jobs"
    if not (d / "manifest.json").exists():
        shutil.copytree(ROOT / "jobs", d, dirs_exist_ok=True,
                        ignore=shutil.ignore_patterns("*.md", "__pycache__"))
    return d


class Outbox:
    """Answers from the working threads for the one thread that writes them; the bell wakes it up."""
    def __init__(self):
        self._q = collections.deque()
        self.bell, self._ring = socket.socketpair()
        self._ring.setblocking(False)

    def __enter__(self):
        return self

    def __exit__(self, *a):
        self.bell.close()
        self._ring.close()

    def empty(self):
        return not self._q

    def put(self, message):
        self._q.append(message)
        try:
            self._ring.send(b"x")
        except OSError:         # rung already, or the connection is over: the broker tells the agent
            pass

    def take(self):
        """One message at a time, so reading goes on between the parts of a long answer."""
        if select.select([self.bell], [], [], 0)[0]:
            self.bell.recv(4096)
        if self._q:
            yield self._q.popleft()


class Service:
    def __init__(self, home=None, addon_port=9890, worker_port=WORKER_PORT):
        self.settings = Settings(home)
        self.approvals = Approvals()
        self.paused = False
        self.worker_port = worker_port
        self.addon_port = addon_port
        self.local = None
        self.local_error = None
        self.broker = {"state": "off", "url": "", "latency_ms": None, "error": None, "old": False}
        self._pcs = []
        self._probe = {"programs": [], "blenders": [], "drives": []}
        self._seen, self._seen_lock = {}, threading.Lock()
        self._stop = threading.Event()
        self._since = time.time()
        self._ws_conn = None
        self._broker_gen = 0
        self._undo_project = None
        self.pairing = Pairing(self._new_agent)
        self._agent_seen = {}
        self.link = WebLink(self)
        self.reload()

    # ---- settings -> gateway config ----
    def reload(self):
        d = self.settings.data
        read, edit = self.settings.roots()
        self.workspace = Workspace(d["workspace"])
        Path(d["workspace"]).mkdir(parents=True, exist_ok=True)
        exe = d.get("blender_exe") or next((b["exe"] for b in probe.find_blenders()), None)
        self.key = rc.derive_key(d["e2e_key"])
        self._agents = {a["id"]: (a["name"], rc.derive_key(a["key"])) for a in d["agents"]}
        self.cfg = {
            **gw.DEFAULTS, "addon_port": self.addon_port,
            "allow_tiers": d["allow_tiers"], "project_root": d["workspace"],
            "managed_root": d["workspace"], "readable_roots": read, "writable_roots": edit,
            "denied_roots": [f["path"] for f in d["folders"] if f["access"] == "off"],
            "gateway_name": d["gateway_name"], "primary": d["primary"], "blender_exe": exe,
            "blenders": {"worker": {"port": self.worker_port}} if d["worker"] else {},
            "apps": dict(d["programs"]), "app_scripts": list(d.get("script_programs") or []),
            "app_console": [n for n, p in d["programs"].items() if probe.runs_anything(p)], "comfy_url": d["comfy_url"],
            "jobs_dir": str(jobs_home(self.settings)), "job_python": self._job_python(exe),
            "hf_token": d.get("hf_token"), "civitai_token": d.get("civitai_token"),
            "_config_dir": str(self.settings.home), "_config_path": str(self.settings.path),
            "_workspace": self.workspace, "_approve": self.ask, "_paused": lambda: self.paused or self._stop.is_set(),
            "_worker_call": self.run_worker_action, "_worker_cad_call": self.run_worker_cad,
            "_worker_latest": lambda: self.cfg,
            "_freecad_access": lambda: {"apps": self.settings.data["programs"],
                                        "app_scripts": self.settings.data.get("script_programs") or []},
        }

    @staticmethod
    def _job_python(exe):
        """Blender ships a full Python; jobs use it so nobody has to install one."""
        for p in sorted(Path(exe).parent.glob("*/python/bin/python*")) if exe else []:
            if p.name in ("python.exe", "python3", "python") or re.match(r"python3\.\d+$", p.name):
                return str(p)
        return None if getattr(sys, "frozen", False) else sys.executable

    # ---- approvals ----
    def ask(self, ctype, tier, project, payload):
        """None = go on; text = the reason the agent gets."""
        if ctype == "worker_submit" and payload.get("cad") is True:
            import llm_worker
            opts = llm_worker.settings(self.settings.home)
            model = payload.get("model", opts.get("model"))
            llm_worker.model_options(opts, model)
            if worker_policy.allowed(self.settings.home, self.cfg["managed_root"], project, model,
                                     payload.get("timeout",opts["timeout"]), payload.get("max_steps",8)):
                return None
        if ctype == "app" and payload.get("action", "list") == "list":
            return None
        if ctype == "put" and int(payload.get("offset") or 0) > 0:
            return None             # later parts of a file that was already allowed
        kind, detail, job = ctype, "", None
        program = payload.get("program") if ctype == "job" else None
        why = str(payload.get("why") or "").strip()[:300]
        if ctype == "job" and not payload.get("kill"):       # don't ask about what would be refused
            (gw._app_args if program else gw._job_args)(self.cfg, project, payload.get("args"))
            if program:
                gw._app_entry(self.cfg, program)
            files, stdin = gw._app_scripts(self.cfg, program, payload)
        if ctype == "job" and not program and not payload.get("kill"):
            job = gw._job_load(self.cfg, payload.get("script"), need_approval=False)
            kind = f"job:{job['name']}:{job['sha256'][:12]}"
            args = " ".join(map(str, payload.get("args") or []))
            detail = (f"{job['desc']}\n\nArguments: {args or '(none)'}\n\n"
                      + job["data"].decode("utf-8", "replace"))
            known = (gw._job_approvals(self.cfg).get(job["name"]) or {}).get("sha256")
            must = known != job["sha256"]
            if must and tier not in self.settings.data["ask_tiers"]:    # only the person can put a script in jobs/
                gw.approve_job(self.cfg, job["name"], job["sha256"])
                return None
        else:
            must = False
        if not must and (tier not in self.settings.data["ask_tiers"] or ctype in NEVER_ASK):
            return None
        if not detail:
            detail = payload.get("code") or json.dumps(
                {k: (v if len(str(v)) < 2000 else f"({len(str(v))} characters)")
                 for k, v in payload.items() if k not in ("why", "data_b64")}, indent=1, ensure_ascii=False)
        what = WORDS.get(ctype, ctype)
        if ctype == "app":
            what = f"{payload.get('action') or 'use'} {probe.label(str(payload.get('name') or 'a program'))}"
        if program:
            kind, what = f"run:{program}", f"run {probe.label(program)} from its command line"
            detail = f"{program} {' '.join(map(str, payload.get('args') or []))}"
            detail += "".join(f"\n\n--- {n}\n{t}" for n, t in files.items()) + (f"\n\n--- input\n{stdin}" if stdin else "")
        if job:
            what = f"run the script {job['name']} on this PC"
        what = what[:1].upper() + what[1:]
        answer = self.approvals.request(kind, tier, project, what + (f": {why}" if why else ""), detail)
        if answer == "allowed":
            if job and must:
                gw.approve_job(self.cfg, job["name"], job["sha256"])
            return None
        if answer == "timeout":
            return ("nobody answered the approval request in the Studiohand window in time; "
                    "tell the person what you want to do, then try again")
        return "the person said no in the Studiohand window; ask them before trying another way"

    # ---- commands ----
    def run_worker_action(self, cmd, job, guard, expected_root):
        if self.cfg["managed_root"] != expected_root:
            return {"status": "error", "error": "workspace changed; stop worker"}
        return self.run(cmd, channel="local-worker", agent="worker:" + job, guard=guard)

    def run_worker_cad(self, cmd, job, guard, expected_root):
        # Only called by the trusted compiler, never from a remote command.
        # Recheck the local grant for every attempt. If absent use normal approval.
        if self.cfg["managed_root"] != expected_root:
            return {"status":"error","error":"workspace changed; stop worker"}
        import llm_worker
        with llm_worker.LOCK:
            active = llm_worker.ACTIVE.get(self.settings.home.resolve())
            rec = active[1] if active and active[1]["id"] == job else None
            approved = (rec and rec.get("cad") and rec["project"] == cmd.get("project") and
                        worker_policy.allowed(self.settings.home, expected_root, rec["project"], rec["model"], rec["limits"]["timeout"],rec["max_steps"]))
        if not approved:
            return self.run_worker_action(cmd,job,guard,expected_root)
        # Exact compiler-generated action, not an arbitrary job; other program
        # script opt-ins, allowed tiers, pause and file restrictions stay in force.
        cfg = {**self.cfg, "_approve": None}
        response, tier = gw.handle(cfg,cmd,cmd["id"],guard=guard)
        self.workspace.log(rec["project"],{"ts":gw.utcnow(),"id":cmd["id"],"type":"worker_cad", "tier":tier,"status":response.get("status"),"error":response.get("error"),"channel":"local-worker","agent":"worker:"+job,"why":"owner-approved bounded CAD action"})
        return response

    def run(self, cmd, channel="local", agent=None, guard=None):
        cid = str(cmd.get("id") or "")
        project = cmd.get("project") or "default"
        if not gw.targets_me(self.cfg, cmd):
            return {"id": cid, "status": "error", "pc": self.cfg["gateway_name"], "type": cmd.get("type"),
                    "error": f"this is PC {self.cfg['gateway_name']!r}, not {cmd.get('pc')!r}"}
        if self.paused:
            return {"id": cid, "status": "error", "type": cmd.get("type"), "paused": True,
                    "error": "the person paused agents in the Studiohand window; wait until they resume"}
        resp, tier = (gw.handle(self.cfg, cmd, cid, guard=guard) if guard else
                      gw.handle(self.cfg, cmd, cid))
        for a, b in (("_screenshot_b64", "screenshot_b64"), ("_screenshots_b64", "screenshots_b64")):
            if a in resp:
                resp[b] = resp.pop(a)
                resp.pop(b.replace("_b64", ""), None)   # a path in the old layout
        if tier != "A" or resp.get("status") == "error":
            payload = cmd.get("payload") if isinstance(cmd.get("payload"), dict) else {}
            try:
                self.workspace.log(project, {
                    "ts": gw.utcnow(), "id": cid, "type": cmd.get("type"), "tier": tier,
                    "why": payload.get("why") or WORDS.get(cmd.get("type"), cmd.get("type")),
                    "status": resp.get("status"), "error": resp.get("error"),
                    "elapsed_ms": resp.get("elapsed_ms"), "channel": channel, "agent": agent})
            except (ValueError, OSError) as e:
                print(f"[studiohand] activity not written: {e}", file=sys.stderr)
        if resp.get("status") == "ok" and not (cmd.get("payload") or {}).get("_blender"):
            if cmd.get("type") in ("exec", "run_and_verify"):
                self._undo_project = project
            elif cmd.get("type") in ("undo", "open", "restart_blender"):
                self._undo_project = None
        return resp

    def on_envelope(self, body, gw_name=None, channel="local"):
        """Encrypted command in, encrypted answer out; a repeated id never runs twice."""
        env = json.loads(body)
        agent = env.get("agent")        # a paired agent names itself; only its own key opens the message
        who, key = self._agents[agent] if agent is not None else (None, self.key)
        cmd = rc.open_env(key, env)     # raises on a wrong key, tampering or an old message
        if not isinstance(cmd.get("ts"), (int, float)) or (channel == "cloud" and cmd["ts"] < self._since):
            # the list of ids already run starts empty with the app: an older message may be a replay
            raise ValueError("message without a valid time, or from before Studiohand started")
        cid = str(cmd.get("id") or env["id"])
        if cid != env["id"]:
            raise ValueError("command id does not match its envelope")
        if agent is not None:
            self._agent_seen[agent] = time.time()
        with self._seen_lock:
            slot = self._seen.get((agent, cid))
            first = slot is None
            if first:
                slot = self._seen[agent, cid] = {"done": threading.Event(), "resp": None}
                while len(self._seen) > SEEN_MAX:
                    self._seen.pop(next(iter(self._seen)))
        if first:
            try:
                slot["resp"] = self.run({**cmd, "id": cid}, channel, who)
            except Exception as e:      # noqa: BLE001 - the agent must always get an answer
                slot["resp"] = {"id": cid, "status": "error", "error": f"{type(e).__name__}: {e}"}
            finally:
                slot["done"].set()
        else:
            slot["done"].wait(600)
        resp = slot["resp"]
        if first and cmd.get("type") == "get":
            slot["resp"] = {"id": cid, "status": "error", "error": "this part was already sent; ask again"}
        return json.dumps(rc.seal(key, {"response": resp}, cid))

    # ---- connections ----
    def start(self):
        import llm_worker
        llm_worker.recover(gw.worker_helpers(), self.cfg)
        self.start_local()
        threading.Thread(target=self._probe_loop, daemon=True).start()
        self.start_broker()
        if self.settings.data["worker"]:
            threading.Thread(target=self._ensure_worker, daemon=True).start()

    def _ensure_worker(self):
        """Do not restart an already connected worker on service startup."""
        cfg = {**self.cfg, "addon_port": self.worker_port}
        if gw._addon_ping(cfg):
            return
        try:
            self.start_program("worker")
        except (ValueError, OSError) as exc:
            print(f"[studiohand] worker startup: {exc}", file=sys.stderr)

    def stop(self):
        self._stop.set()
        self.approvals.deny_all()
        self._broker_gen += 1
        if self._ws_conn:
            try:
                self._ws_conn.close()
            except Exception:       # noqa: BLE001
                pass
        if self.local:
            self.local.stop()

    def start_local(self):
        if self.local:
            self.local.stop()
        d = self.settings.data
        self.local = LocalServer(self.on_envelope, d["relay_auth"], d["local_port"],
                                 health=lambda: {"gateways": [{"name": d["gateway_name"], "primary": True}]})
        try:
            self.local.start()
            self.local_error = None
        except OSError as e:
            self.local, self.local_error = None, f"port {d['local_port']} is in use ({e.strerror or e})"

    def start_broker(self):
        self._broker_gen += 1
        url = self.settings.data["broker_url"]
        if self._ws_conn:
            try:
                self._ws_conn.close()
            except Exception:       # noqa: BLE001
                pass
        self.broker = {"state": "connecting" if url else "off", "url": url, "latency_ms": None, "error": None, "old": False}
        self._pcs = []
        if url:
            threading.Thread(target=self._broker_loop, args=(self._broker_gen, url), daemon=True).start()

    def _broker_loop(self, gen, url):
        import websocket
        d = self.settings.data
        ws_url = "wss://" + url.split("://", 1)[1] + f"/ws?gw={d['gateway_name']}&primary={int(d['primary'])}&web={int(self.link.on)}"
        backoff = 1
        while gen == self._broker_gen and not self._stop.is_set():
            try:
                ws = websocket.create_connection(ws_url, header=[f"x-relay-auth: {d['relay_auth']}"],
                                                 timeout=10, skip_utf8_validation=True)
                self._ws_conn = ws
                self.broker.update(state="online", error=None)
                backoff = 1
                with Outbox() as out:
                    self._broker_talk(gen, ws, out)
            except Exception as e:      # noqa: BLE001 - any failure: say so, wait, reconnect
                if gen != self._broker_gen:
                    return
                text = str(e)
                if "403" in text:
                    text = "the broker refused this PC's key: set AUTH_TOKEN there to the key in Settings"
                self.broker.update(state="error", error=text[:200], latency_ms=None)
                self._stop.wait(backoff)
                backoff = min(backoff * 2, 30)

    def _broker_talk(self, gen, ws, out):
        """Only this thread touches the socket: reading and writing one TLS connection at the same time breaks it."""
        import websocket
        quiet = time.monotonic()
        while gen == self._broker_gen:
            waiting = ws.sock.pending() if hasattr(ws.sock, "pending") else 0
            if not waiting and out.empty():
                waiting = ws.sock in select.select([ws.sock, out.bell], [], [], 25)[0]
            for message in out.take():
                ws.settimeout(60)
                ws.send(message)
                quiet = time.monotonic()
            if waiting:
                ws.settimeout(0.2)      # often only TLS housekeeping; a message that is not complete yet goes on next time
                try:
                    raw = ws.recv()
                except websocket.WebSocketTimeoutException:
                    continue
                if not raw:
                    raise ConnectionError("closed by the broker")
                threading.Thread(target=self._broker_one, args=(out, raw), daemon=True).start()
            elif time.monotonic() - quiet > 20:
                ws.settimeout(60)
                ws.ping()
                quiet = time.monotonic()

    def _broker_one(self, out, raw):
        mid = None
        try:
            m = json.loads(raw)
            mid = m["id"]
            reply = (json.dumps(self.link.handle(m["web"])) if "web" in m
                     else json.dumps(self.pairing.handle(m["pair"])) if "pair" in m
                     else self.on_envelope(m["body"], channel="cloud"))
        except Exception as e:      # noqa: BLE001
            print(f"[studiohand] refused a message: {type(e).__name__}", file=sys.stderr)
            reply = json.dumps({"status": "error", "error": "message refused: this agent was removed, or the clock of one "
                                                           "computer is wrong. Ask the person, then pair again"})
        while len(reply) > PART:        # only web answers get this long
            out.put(json.dumps({"id": mid, "part": reply[:PART]}))
            reply = reply[PART:]
        out.put(json.dumps({"id": mid, "body": reply}))

    # ---- what is there right now ----
    def _probe_loop(self):
        n = 0
        while not self._stop.is_set():
            try:
                if n % 10 == 0:
                    self._probe["blenders"] = probe.find_blenders()
                    self._probe["drives"] = probe.drives()
                self._probe["programs"] = self._programs()
                if n % 5 == 0 and self.broker["state"] == "online":
                    self._broker_health()
            except Exception as e:      # noqa: BLE001
                print(f"[studiohand] status check: {type(e).__name__}: {e}", file=sys.stderr)
            n += 1
            self._stop.wait(2)

    def _broker_health(self):
        t = time.time()
        try:
            req = urllib.request.Request(self.broker["url"] + "/health", headers={"User-Agent": "studiohand"})
            with urllib.request.urlopen(req, timeout=8) as r:
                h = json.loads(r.read(65536))
            self.broker["latency_ms"] = int((time.time() - t) * 1000)
            self.broker["old"] = int(h.get("version") or 0) < remote.VERSION
            self._pcs = [g for g in h.get("gateways") or [] if isinstance(g, dict)]
        except (OSError, ValueError):
            self.broker["latency_ms"] = None

    def _ping(self, port):
        """(answers, add-on data): a slow answer means Blender is working."""
        try:
            r = gw.call_addon("127.0.0.1", port, {"id": "status", "cmd": "ping", "args": {"_probe": True}}, 1.5)
            return "listening", (r.get("data") or {}) if isinstance(r, dict) else {}
        except TimeoutError:
            return "busy", {}
        except (OSError, ValueError):
            return "offline", {}

    def _programs(self):
        out, c = [], self.cfg
        state, d = self._ping(c["addon_port"])
        f = (d.get("_session") or {}).get("file") or ""
        blenders = self._probe["blenders"]
        detail = os.path.basename(f) if f and f != "<unsaved>" else ("Unsaved scene" if f else "")
        actions = []
        if state == "offline":
            if not c["blender_exe"]:
                state, detail = "setup", "Blender 4.2 or newer not found"
            elif not any(b["addon"] for b in blenders):
                state, detail, actions = "setup", "Add-on not installed", ["install"]
            else:
                detail, actions = "Connects by itself when you open it", ["start"]
                if gw._blender_running(c):
                    state, detail, actions = "restart", "Close Blender and open it again to connect", []
        elif state == "busy":
            detail = "Working"
        out.append({"id": "blender", "name": "Blender", "kind": "blender", "state": state,
                    "detail": detail, "actions": actions})
        if self.settings.data["worker"]:
            state, d = self._ping(self.worker_port)
            f = (d.get("_session") or {}).get("file") or ""
            out.append({"id": "worker", "name": "Blender in the background", "kind": "worker", "state": state,
                        "detail": os.path.basename(f) if f and f != "<unsaved>" else (
                            "Working" if state == "busy" else "Ready" if state == "listening" else "Not running"),
                        "actions": ["start"] if state == "offline" else ["stop"]})
        cs = probe.comfy_state(c["comfy_url"])
        if cs["online"]:
            free = f"{cs['vram_free_gb']:.1f} GB graphics memory free" if cs["vram_free_gb"] is not None else "Ready"
            out.append({"id": "comfy", "name": "ComfyUI", "kind": "comfy",
                        "state": "busy" if cs["running"] else "listening",
                        "detail": f"{cs['running'] + cs['pending']} in the queue" if cs["running"] else free,
                        "actions": ["install"]})
        else:
            out.append({"id": "comfy", "name": "ComfyUI", "kind": "comfy", "state": "offline",
                        "detail": "Connects by itself when you open it", "actions": ["install"]})
        freecad = freecad_bridge.program(c["apps"])
        kicad = kicad_adapter.program(c["apps"])
        for name, exe in c["apps"].items():
            if name == kicad:
                there = os.path.isfile(exe)
                info = kicad_adapter.status(c["apps"], timeout=500) if there else {}
                online = info.get("online", False)
                detail = (str(info.get("board")) + " · Live PCB IPC connected" if online else
                          info.get("detail", "Program file not found"))
                on = there and gw._image_running(gw._app_image(exe))
                out.append({"id": name, "name": "KiCad PCB Editor", "kind": "app", "bridge": "kicad",
                            "state": "listening" if online else "offline", "detail": detail,
                            "actions": ["start"] if there and not on else [],
                            "scripts": name in c["app_scripts"], "features": self._feature_count(name)})
                continue
            if name == freecad:
                state, info = freecad_bridge.state(self.settings.home)
                there = os.path.isfile(exe)
                on = there and gw._image_running(gw._app_image(exe))
                doc = info.get("document") or {}
                if state == "listening":
                    detail = doc.get("label", "No document open") + " · Live bridge connected"
                    actions = ["install"]
                elif state == "busy":
                    detail, actions = "FreeCAD is working", []
                else:
                    detail = "Install add-on to connect the live window" if there else "Program file not found"
                    actions = ["install"] + (["start"] if there and not on else [])
                out.append({"id": name, "name": "FreeCAD", "kind": "app", "bridge": "freecad",
                            "state": state, "detail": detail, "actions": actions,
                            "scripts": name in c["app_scripts"], "features": self._feature_count(name)})
                continue
            there, tool = os.path.isfile(exe), name in probe.NO_WINDOW or name in c["app_console"]
            on = there and not tool and gw._image_running(gw._app_image(exe))
            out.append({"id": name, "name": probe.label(name), "kind": "app",
                        "state": "ready" if there else "setup",
                        "detail": "Program file not found" if not there else "Runs in the background" if tool
                        else "Open" if on else "Closed",
                        "actions": [] if tool or not there else ["stop"] if on else ["start"],
                        "scripts": name in c["app_scripts"], "only_scripts": name in c["app_console"],
                        "features": self._feature_count(name)})
        return out

    def _feature_count(self, name):
        try:
            return len(features.of(self.cfg, name))
        except (ValueError, OSError):
            return 0

    def snapshot(self):
        import llm_worker
        d = self.settings.data
        me = d["gateway_name"]
        pcs = [{"name": me, "this": True, "primary": bool(d["primary"]), "online": True}]
        pcs += [{"name": g.get("name"), "this": False, "primary": bool(g.get("primary")), "online": True}
                for g in self._pcs if g.get("name") != me]
        folders = [{"path": d["workspace"], "access": "edit", "exists": os.path.isdir(d["workspace"]),
                    "fixed": True, "label": "Projects", "note": "Your projects are kept here"}]
        folders += [{"path": f["path"], "access": f["access"], "exists": os.path.isdir(f["path"]),
                     "fixed": False, "label": ""} for f in d["folders"] if not _is_drive(f["path"])]
        access = {os.path.normcase(f["path"]): f["access"] for f in d["folders"]}
        folders += [{"path": root, "access": access.get(os.path.normcase(root), "off"), "exists": True, "fixed": False,
                     "drive": True, "label": f"Drive {root[:2]}" + (f" {name}" if name else ""),
                     "note": f"{free / 1e9:,.0f} GB free"} for root, name, free in self._probe["drives"]]
        return {"ok": True, "version": VERSION, "paused": self.paused,
                "worker_live": llm_worker.worker_live(self.settings.home),
                "local": {"on": self.local is not None, "port": d["local_port"], "error": self.local_error},
                "broker": dict(self.broker), "pcs": pcs, "programs": list(self._probe["programs"]),
                "folders": folders, "approvals": self.approvals.pending(),
                "activity": self.workspace.recent(30), "undo_project": self._undo_project,
                "pairing": self.pairing.state(),
                "link": {"on": self.link.on, "url": self.link.resource if self.link.on else ""},
                "agents": [{"id": a["id"], "name": a["name"], "added": a["added"], "web": "web" in a,
                            "seen_s": int(time.time() - self._agent_seen[a["id"]]) if a["id"] in self._agent_seen else None}
                           for a in d["agents"]],
                "settings": {"gateway_name": me, "workspace": d["workspace"], "ask_tiers": d["ask_tiers"],
                             "worker": d["worker"], "broker_url": d["broker_url"], "comfy_url": d["comfy_url"]},
                "first_run": not d.get("setup_done")}

    def connected(self, pid):
        return any(p["id"] == pid and p["state"] in ("listening", "busy") for p in self._probe["programs"])

    # ---- actions from the window (the person, never an agent) ----
    def pause(self, on):
        self.paused = bool(on)
        if on:
            self.approvals.deny_all()
            self.approvals.forget()
        else:
            import llm_worker
            llm_worker.recover(gw.worker_helpers(),self.cfg)

    def change(self, fn, *args):
        """Run a Settings method, then apply the result."""
        fn(*args)
        self.reload()

    def set_setting(self, key, value):
        old = dict(self.settings.data)
        self.change(self.settings.set, key, value)
        if key in ("broker_url", "gateway_name", "web_link"):
            self.start_broker()
            if key == "gateway_name":
                self.start_local()
        if key == "ask_tiers":
            self.approvals.forget()
        if key == "worker" and bool(value) != bool(old["worker"]):
            threading.Thread(target=self.start_program if value else self._stop_worker,
                             args=("worker",) if value else (), daemon=True).start()

    # ---- agents on other computers ----
    def _new_agent(self, name):
        d = self.settings.data
        if len(d["agents"]) >= MAX_AGENTS:
            raise PermissionError("too many agents: the person has to remove one first")
        a = self.settings.add_agent(name)
        self.reload()
        return {"agent": a["id"], "e2e_key": a["key"], "relay_auth": rc.agent_token(d["relay_auth"], a["id"])}

    def new_web_agent(self, name, client):
        """An app that signed in through the link. Connecting the same one again replaces it."""
        for a in [a for a in self.settings.data["agents"] if (a.get("web") or {}).get("client") == client]:
            self.settings.remove_agent(a["id"])
        if len(self.settings.data["agents"]) >= MAX_AGENTS:
            raise PermissionError("too many agents: the person has to remove one first")
        a = self.settings.add_agent(name, web={"client": client, "n": 1, "at": int(time.time())})
        self.reload()
        return a

    def remove_agent(self, agent_id):
        """Cuts off this agent at once; the others keep working."""
        self.change(self.settings.remove_agent, agent_id)

    def new_keys(self):
        """Cuts off every agent on another computer."""
        self.pairing.close()
        self.change(self.settings.new_keys)
        self.start_local()
        self.start_broker()

    def _stop_worker(self):
        cfg = {**self.cfg, "blenders": {"worker": {"port": self.worker_port}}}
        gw.cmd_worker({**cfg, "addon_port": self.worker_port, "_main_port": self.addon_port, "_blender": "worker"},
                      "worker", {"stop": True, "force": True})

    def start_program(self, pid):
        if pid == "blender":
            if not self.cfg["blender_exe"]:
                raise ValueError("Blender was not found on this PC")
            if gw._blender_running(self.cfg):
                raise ValueError("Blender is already open: close it and open it again to connect")
            gw._launch_blender(self.cfg)
        elif pid == "worker":
            if not any(b["addon"] for b in probe.find_blenders()):
                raise ValueError("install the Blender add-on first")
            cfg = {**self.cfg, "addon_port": self.worker_port, "_main_port": self.addon_port, "_blender": "worker"}
            gw.cmd_worker(cfg, "worker", {})
        elif pid in self.cfg["apps"] and pid not in self.cfg["app_console"]:
            subprocess.Popen([self.cfg["apps"][pid]], cwd=os.path.dirname(self.cfg["apps"][pid]), close_fds=True,
                             stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, **gw.HIDDEN)
        else:
            raise ValueError("this program can't be started from here")

    def stop_program(self, pid):
        if pid == "worker":
            self._stop_worker()
        elif pid in self.cfg["apps"] and pid not in self.cfg["app_console"]:
            gw._image_close(gw._app_image(self.cfg["apps"][pid]), False)
        else:
            raise ValueError("close this program in its own window")

    def undo(self, project):
        """Undo the agent's last change in the open scene."""
        cfg = {**self.cfg, "_approve": None}
        resp, _ = gw.handle(cfg, {"type": "undo", "project": project, "payload": {"steps": 1}}, "window-undo")
        self.workspace.log(project, {"ts": gw.utcnow(), "type": "undo", "why": "Undone in the window",
                                     "status": resp["status"], "error": resp.get("error")})
        if resp["status"] != "ok":
            raise ValueError(resp.get("error") or "undo did not work")
        self._undo_project = None
