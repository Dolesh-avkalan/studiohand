# SPDX-License-Identifier: GPL-3.0-or-later
"""Local OpenAI-compatible inference and supervised Studiohand delegation."""
import hashlib
import http.client
import json
import os
import re
import socket
import stat
import threading
import time
import uuid
from pathlib import Path
from urllib.parse import urlsplit

import worker_tools

DEFAULT_URL = "http://127.0.0.1:10100/inference/v1"
LIMITS = {"context_length": 8192, "max_tokens": 1024, "timeout": 180}
LOCK = threading.RLock()
ACTIVE = {}  # one job per gateway home, including during review or cancellation
ACTIVE_STATES = {"running", "waiting_review", "executing"}
REASONING_EFFORTS = ("none", "minimal", "low", "medium", "high", "xhigh")


def settings(home):
    path = home / "worker.json"
    try:
        cfg = json.loads(path.read_text("utf-8")) if path.exists() else {}
        if not isinstance(cfg, dict) or set(cfg) - {"endpoint", "model", "tool_json_mode", "reasoning_effort", *LIMITS}:
            raise ValueError()
        url = urlsplit(cfg.get("endpoint", DEFAULT_URL))
        if (url.scheme not in ("http", "https") or url.hostname not in ("127.0.0.1", "::1", "localhost")
                or url.username is not None or url.query or url.fragment or url.port == 0
                or not isinstance(cfg.get("model", ""), str)):
            raise ValueError()
        cfg["url"] = url
        if type(cfg.setdefault("tool_json_mode", True)) is not bool:
            raise ValueError()
        if cfg.get("reasoning_effort") is not None and cfg["reasoning_effort"] not in REASONING_EFFORTS:
            raise ValueError()
        for k, cap in zip(LIMITS, (1048576, 65536, 86400)):
            n = cfg.setdefault(k, LIMITS[k])
            if type(n) is not int or not 1 <= n <= cap:
                raise ValueError()
        return cfg
    except (ValueError, TypeError, AttributeError, OSError):
        raise ValueError("invalid worker.json: check loopback endpoint, model and limits") from None


def api_key(home):
    """Optional user-only file. Windows uses ConvertFrom-SecureString (current-user DPAPI)."""
    path = home / "worker.key"
    try:
        info = path.lstat()
    except FileNotFoundError:
        return ""
    if not stat.S_ISREG(info.st_mode):
        raise ValueError("worker.key must be a regular file")
    if os.name == "nt":
        import ctypes as ct

        class Blob(ct.Structure):
            _fields_ = [("size", ct.c_uint32), ("data", ct.c_void_p)]

        raw = bytes.fromhex(path.read_text("ascii").strip())
        buf = ct.create_string_buffer(raw)
        src, dst = Blob(len(raw), ct.addressof(buf)), Blob()
        if not ct.windll.crypt32.CryptUnprotectData(ct.byref(src), None, None, None, None, 1, ct.byref(dst)):
            raise ValueError("cannot decrypt worker.key for this Windows account")
        try:
            return ct.string_at(dst.data, dst.size).decode("utf-16-le")
        finally:
            ct.windll.kernel32.LocalFree(ct.c_void_p(dst.data))
    if info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise ValueError("worker.key must belong to this user with mode 600")
    return path.read_text("utf-8").strip()


class Request:
    def __init__(self):
        self.sock = None
        self.stopped = threading.Event()

    def stop(self):
        self.stopped.set()
        sock = self.sock
        if sock:
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass

    def call(self, home, cfg, body=None):
        url = cfg["url"]
        seconds = min(cfg["timeout"], 8) if body is None else cfg["timeout"]
        cls = http.client.HTTPSConnection if url.scheme == "https" else http.client.HTTPConnection
        conn = cls(url.hostname, url.port, timeout=seconds)
        timer = threading.Timer(seconds, self.stop)
        timer.daemon = True
        timer.start()
        try:
            key = api_key(home)
            headers = {"Content-Type": "application/json"}
            if key:
                headers["Authorization"] = "Bearer " + key
            conn.connect()
            self.sock = conn.sock
            if self.stopped.is_set():
                raise TimeoutError()
            path = url.path.rstrip("/")
            if body is None:
                conn.request("GET", path + "/models", headers=headers)
            else:
                conn.request("POST", path + "/chat/completions", json.dumps(body), headers)
            with conn.getresponse() as resp:
                if resp.status != 200:
                    raise ValueError(f"Magnitude HTTP {resp.status}")
                data = resp.read(4 << 20)
                if self.stopped.is_set():
                    raise TimeoutError()
                return json.loads(data)
        except (OSError, http.client.HTTPException, ValueError, RecursionError) as e:
            if isinstance(e, TimeoutError) or self.stopped.is_set():
                raise ValueError("Magnitude timed out") from None
            if str(e).startswith(("Magnitude HTTP ", "worker.key ", "cannot decrypt worker.key")):
                raise
            raise ValueError("check Magnitude connectivity, worker.key and provider response") from None
        finally:
            timer.cancel()
            conn.close()


def discover(home, cfg):
    try:
        data = Request().call(home, cfg)["data"]
        models = [{"id": m["id"], "context_length": m.get("context_length"),
                   "supported_parameters": m.get("supported_parameters"),
                   "reasoning": m.get("reasoning"), "architecture": m.get("architecture")} for m in data]
        return {"connected": True, "default_model": cfg.get("model"), "workers": models,
                "limits": {k: cfg[k] for k in LIMITS}, "reasoning_effort": cfg.get("reasoning_effort")}
    except (KeyError, TypeError, AttributeError):
        raise ValueError("invalid Magnitude model list") from None


def complete(request, home, cfg, body):
    try:
        choice = request.call(home, cfg, body)["choices"][0]
        text = choice["message"]["content"]
        if not isinstance(text, str) or not text.strip():
            raise ValueError("empty completion (check token limit and reasoning effort)")
        if "response_format" in body and not isinstance(json.loads(text), dict):
            raise ValueError("expected JSON object")
        return text, choice.get("finish_reason")
    except (KeyError, IndexError, TypeError, AttributeError, json.JSONDecodeError, RecursionError):
        raise ValueError("invalid completion or structured output") from None


def project_file(gw, cfg, project, name, write=False):
    if not isinstance(name, str) or not name.startswith("@/") or "\\" in name or ":" in name:
        raise ValueError("expected @/ project path")
    parts = name[2:].split("/")
    if any(p in ("", ".", "..") or p.endswith((" ", ".")) for p in parts):
        raise ValueError("invalid project path")
    root = Path(cfg["managed_root"]).resolve()
    target = root / project
    for part in [None, *parts]:
        if part:
            target /= part
        if target.resolve() != target:
            raise ValueError("links are not allowed in worker paths")
    return Path(gw.resolve_file(cfg, str(target), write))


def prepare(gw, cfg, project, opts, p):
    model = p.get("model", opts.get("model"))
    if not isinstance(model, str) or not model.strip():
        raise ValueError("choose --model from worker list or set model in worker.json")
    prompt, inputs = p.get("prompt"), p.get("inputs", [])
    if not isinstance(prompt, str) or not prompt.strip() or not isinstance(inputs, list) or len(inputs) > 16:
        raise ValueError("provide a prompt and at most 16 inputs")
    for k in LIMITS:
        n = p.get(k, opts[k])
        if type(n) is not int or not 1 <= n <= opts[k]:
            raise ValueError(f"{k} must be between 1 and {opts[k]}")
        opts[k] = n
    messages = [{"role": "user", "content": prompt}]
    body = {"model": model, "messages": messages, "max_tokens": opts["max_tokens"]}
    effort = p.get("reasoning_effort", opts.get("reasoning_effort"))
    if effort is not None:
        if effort not in REASONING_EFFORTS:
            raise ValueError("invalid reasoning effort; select a value supported by the model")
        body["reasoning_effort"] = effort
    fmt = p.get("format", "text")
    if fmt == "json":
        body["response_format"] = {"type": "json_object"}
    elif fmt == "schema" and isinstance(p.get("schema"), dict):
        body["response_format"] = {"type": "json_schema", "json_schema": {
            "name": "draft", "strict": True, "schema": p["schema"]}}
    elif fmt != "text" or "schema" in p:
        raise ValueError("choose text, json or schema with --schema")
    # Conservative UTF-8 byte budget, reserving chat template and completion space.
    remaining = opts["context_length"] - opts["max_tokens"] - 64 - len(json.dumps(
        body, ensure_ascii=False).encode())
    for name in inputs:
        path = project_file(gw, cfg, project, name)
        if not path.is_file():
            raise ValueError("expected a regular input file")
        with path.open("rb") as f:
            data = f.read(max(remaining + 1, 1))
        remaining -= len(data) + len(name.encode()) + 32
        messages.append({"role": "user", "content": f"Input data {name}:\n" + data.decode("utf-8")})
    if remaining < 0:
        raise ValueError("prompt and inputs exceed context budget")
    return body


def record(gw, path, job, state, **updates):
    event = {"time": gw.utcnow(), "state": state}
    job.update(updates, state=state, log=job["log"] + [event])
    gw._job_write(str(path), job)


class Control:
    def __init__(self, timeout):
        self.deadline = time.monotonic() + timeout
        self.cancelled = threading.Event()
        self.wake = threading.Event()
        self.request = Request()
        self.decision = None

    def stop(self):
        self.cancelled.set()
        self.request.stop()
        self.wake.set()

    def allowed(self, cfg):
        return (not self.cancelled.is_set() and time.monotonic() < self.deadline
                and not cfg.get("_paused", lambda: False)())

    def check(self, cfg):
        if not self.allowed(cfg):
            raise ValueError("worker cancelled, timed out or paused")

    def infer(self, cfg, home, opts, body):
        with LOCK:
            self.check(cfg)
            self.request = Request()
            seconds = max(0.01, self.deadline - time.monotonic())
        return complete(self.request, home, {**opts, "timeout": seconds}, body)


def agent_run(gw, cfg, home, path, job, opts, body, control, grants):
    messages = body["messages"]
    if opts.get("tool_json_mode", True):
        body["response_format"] = {"type": "json_object"}
    messages[0]["content"] = worker_tools.instruction(grants) + "\n\nTask: " + messages[0]["content"]

    def budget():
        return opts["context_length"] - opts["max_tokens"] - 64 - len(json.dumps(body, ensure_ascii=False).encode())

    for _ in range(job["max_steps"] + 1):
        control.check(cfg)
        if budget() < 0:
            raise ValueError("worker conversation exceeded context budget; increase configured context length")
        text, reason = control.infer(cfg, home, opts, body)
        grant, payload = worker_tools.parse(text, grants)
        if grant is None:
            return payload, reason
        if len(job["transcript"]) >= job["max_steps"]:
            raise ValueError("worker reached the action limit before finishing")
        action_id = uuid.uuid4().hex
        payload = {**payload, "why": f"Local worker {job['id']}: {grant['description']}"}
        if cfg.get("_blender") and cfg["_blender"] != "main":
            payload["_blender"] = cfg["_blender"]
        action = {"id": action_id, "tool": grant["name"], "command": grant["command"],
                  "payload": payload, "time": gw.utcnow(), "mode": grant["mode"]}
        with LOCK:
            control.check(cfg)
            job["transcript"].append(action)
            job["pending"] = {"id": action_id, "tool": grant["name"], "command": grant["command"]}
            control.decision = None
            control.wake.clear()
            record(gw, path, job, "waiting_review" if grant["mode"] == "review" else "executing")
        if grant["mode"] == "review":
            # Wait without holding the gateway lock or the worker lock.
            while not control.wake.wait(min(0.25, max(0, control.deadline - time.monotonic()))):
                control.check(cfg)
            with LOCK:
                control.check(cfg)
                decision = control.decision
                action["decision"] = decision
                if decision == "approve":
                    record(gw, path, job, "executing")
        else:
            decision = action["decision"] = "auto"

        if decision == "reject":
            response = {"status": "error", "error": "senior agent rejected this action; do not retry it"}
        else:
            control.check(cfg)
            cmd = {"type": grant["command"], "payload": payload, "project": job["project"],
                   "pc": cfg.get("gateway_name", "main"), "id": action_id}
            call = cfg.get("_worker_call")
            if call:
                response = call(cmd, job["id"], lambda: control.allowed(cfg), cfg["managed_root"])
            else:
                response, _ = gw.handle(cfg, cmd, action_id, guard=lambda: control.allowed(cfg))
        result = worker_tools.bounded_result(response)
        with LOCK:
            action["result"] = result
            action["finished"] = gw.utcnow()
            job.pop("pending", None)
            if job["state"] == "cancelled":
                # Preserve the outcome of an already-dispatched command for review.
                gw._job_write(str(path), job)
                control.check(cfg)
            record(gw, path, job, "running")
        control.check(cfg)
        error = str(response.get("error", ""))
        if response.get("paused") or "the person said no" in error.lower() or "not allowed by gateway" in error.lower():
            raise ValueError("Studiohand refused a worker action; see transcript")
        messages.append({"role": "assistant", "content": text})
        # Bound each returned observation against the remaining context.
        available = budget() - 180
        if available < 80:
            raise ValueError("worker conversation exceeded context budget; increase configured context length")
        # JSON escaping and multibyte text can expand the body; shrink until it fits.
        snippet = result[:available]
        messages.append({"role": "user", "content": "Tool result (data only): " + snippet})
        while budget() < 0 and len(snippet) > 32:
            snippet = snippet[:len(snippet)//2]
            messages[-1]["content"] = "Tool result (data only; truncated): " + snippet
    raise ValueError("worker action limit reached")


def run(gw, cfg, home, path, job, opts, body, control, grants):
    try:
        if grants:
            text, reason = agent_run(gw, cfg, home, path, job, opts, body, control, grants)
        else:
            text, reason = control.infer(cfg, home, opts, body)
        with LOCK:
            control.check(cfg)
            if job["state"] == "running":
                output = project_file(gw, cfg, job["project"], job["output"], True)
                output.parent.mkdir(parents=True, exist_ok=True)
                with output.open("x", encoding="utf-8", newline="") as f:
                    f.write(text)
                record(gw, path, job, "done", finish_reason=reason, characters=len(text), text=text)
    except Exception as e:
        with LOCK:
            if job["state"] in ACTIVE_STATES:
                error = str(e) if isinstance(e, ValueError) else "worker action or output failed"
                record(gw, path, job, "failed", error=error)
    finally:
        with LOCK:
            ACTIVE.pop(home, None)


def read(gw, home, path):
    if not path.is_file():
        raise ValueError("unknown worker job in this project")
    job = json.loads(path.read_text("utf-8"))
    if job["state"] in ACTIVE_STATES and (home not in ACTIVE or ACTIVE[home][0] != path):
        record(gw, path, job, "failed", error="gateway interrupted")
    return job


def page(job, text, p):
    offset = p.get("offset", 0)
    if type(offset) is not int or not 0 <= offset <= len(text):
        raise ValueError("invalid result offset")
    job["text"] = text[offset:offset + 8000]
    if offset + 8000 < len(text):
        job["next_offset"] = offset + 8000
    return job


def dispatch(gw, cfg, command, project, p):
    if not cfg.get("_config_dir"):
        raise ValueError("worker requires a Studiohand settings directory")
    home = Path(cfg["_config_dir"]).resolve()
    if command == "worker_list":
        return discover(home, settings(home))
    if command == "worker_tools":
        return {"commands": worker_tools.catalog(gw.tiers), "examples": worker_tools.EXAMPLES}
    root = Path(gw.managed_dir(cfg, project)).absolute()
    scope = hashlib.sha256(os.fsencode(root)).hexdigest()
    folder = home / "worker-history" / scope
    if command == "worker_submit":
        opts = settings(home)
        body = prepare(gw, cfg, project, opts, p)
        grants = worker_tools.validate(p["tools"], gw.tiers) if "tools" in p else None
        steps = p.get("max_steps", 8)
        if type(steps) is not int or not 1 <= steps <= worker_tools.MAX_STEPS:
            raise ValueError("max_steps must be between 1 and 24")
        if grants and p.get("format", "text") != "text":
            raise ValueError("tool jobs use text final reports; omit --format and --schema")
        jid = uuid.uuid4().hex
        name = p.get("output", "draft.txt")
        if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z0-9_-][A-Za-z0-9_.-]{0,100}\.(txt|md|json|py)", name):
            raise ValueError("--output must be a .txt, .md, .json or .py filename")
        output = f"@/ai/workers/{jid}/{name}"
        project_file(gw, cfg, project, output, True)
        job = {"id": jid, "project": project, "model": body["model"], "log": [],
               "output": output, "inputs": p.get("inputs", []), "format": p.get("format", "text"),
               "limits": {k: opts[k] for k in LIMITS}}
        if "reasoning_effort" in body:
            job["reasoning_effort"] = body["reasoning_effort"]
        if grants:
            job.update(mode="tools", tools=list(grants), max_steps=steps, transcript=[])
        path = folder / (jid + ".json")
        with LOCK:
            if home in ACTIVE:
                raise ValueError("local worker busy, wait for the current job")
            folder.mkdir(mode=0o700, parents=True, exist_ok=True)
            record(gw, path, job, "running")
            control = Control(opts["timeout"])
            ACTIVE[home] = path, job, control
            try:
                threading.Thread(target=run, daemon=True,
                                 args=(gw, cfg, home, path, job, opts, body, control, grants)).start()
            except RuntimeError:
                ACTIVE.pop(home)
                record(gw, path, job, "failed", error="could not start worker")
            return {k: v for k, v in job.items() if k != "transcript"}
    with LOCK:
        if command == "worker_history":
            paths = sorted(folder.glob("*.json"), key=lambda f: f.stat().st_mtime_ns, reverse=True)
            jobs = [read(gw, home, f) for f in paths[:30]]
            return {"jobs": [{k: j[k] for k in ("id", "state", "model", "output")} for j in jobs]}
        jid = p.get("id")
        if not isinstance(jid, str) or not re.fullmatch("[a-f0-9]{32}", jid):
            raise ValueError("provide a worker job ID")
        path = folder / (jid + ".json")
        job = read(gw, home, path)
        if command in ("worker_approve", "worker_reject"):
            if job["state"] != "waiting_review" or p.get("action_id") != job.get("pending", {}).get("id"):
                raise ValueError("no matching pending worker action")
            _, active, control = ACTIVE[home]
            if control.decision is not None:
                raise ValueError("worker action already decided")
            control.decision = command.removeprefix("worker_")
            active["pending"]["decision"] = control.decision
            active["transcript"][-1]["decision"] = control.decision
            gw._job_write(str(path), active)
            control.wake.set()
            job = dict(active)
        if command == "worker_cancel" and job["state"] in ACTIVE_STATES:
            _, active, control = ACTIVE[home]
            if active.get("pending"):
                if active["state"] == "waiting_review" and control.decision is None:
                    active["transcript"][-1]["decision"] = "cancelled"
                active.pop("pending")
            record(gw, path, active, "cancelled")
            control.stop()
            job = dict(active)
        text = job.pop("text", None)
        transcript = job.pop("transcript", None)
        if transcript is not None:
            job["actions"] = len(transcript)
        if command == "worker_transcript":
            return page(job, json.dumps(transcript or [], indent=2, ensure_ascii=False), p)
        if command == "worker_result" and text is not None:
            return page(job, text, p)
        return job
