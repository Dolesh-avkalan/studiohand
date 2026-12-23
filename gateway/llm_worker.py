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
import worker_telemetry
import worker_cad

DEFAULT_URL = "http://127.0.0.1:10100/inference/v1"
LIMITS = {"context_length": 8192, "max_tokens": 1024, "timeout": 180}
LOCK = threading.RLock()
ACTIVE = {}  # one job per gateway home, including during review or cancellation
ACTIVE_STATES = {"queued", "running", "waiting_review", "executing", "publishing"}
COMPAT = {}  # endpoint/model-specific, runtime observations
QUEUE = {}
MAX_QUEUE = 64
REASONING_EFFORTS = ("none", "minimal", "low", "medium", "high", "xhigh", "max")


def settings(home):
    path = home / "worker.json"
    try:
        cfg = json.loads(path.read_text("utf-8")) if path.exists() else {}
        if not isinstance(cfg, dict) or set(cfg) - {"endpoint", "model", "tool_json_mode", "reasoning_effort", "models", "structured_fallback", "retries", "retry_delay", "request_timeout", *LIMITS}:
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
        if cfg.setdefault("structured_fallback", "prompt") not in ("prompt", "strict"):
            raise ValueError()
        for k, default, maximum in (("retries", 2, 8), ("retry_delay", 2, 60)):
            n = cfg.setdefault(k, default)
            if type(n) is not int or not 0 <= n <= maximum:
                raise ValueError()
        req = cfg.setdefault("request_timeout", 600)
        if type(req) is not int or not 1 <= req <= 86400: raise ValueError()
        models = cfg.setdefault("models", {})
        if not isinstance(models, dict):
            raise ValueError()
        for model, profile in models.items():
            if not isinstance(profile, dict) or set(profile) - {"tool_json_mode", "reasoning_effort", "structured_fallback", *LIMITS}:
                raise ValueError()
            if "tool_json_mode" in profile and type(profile["tool_json_mode"]) is not bool:
                raise ValueError()
            if profile.get("structured_fallback", "prompt") not in ("prompt", "strict") or profile.get("reasoning_effort") not in (None, *REASONING_EFFORTS):
                raise ValueError()
            for k in LIMITS:
                if k in profile and (type(profile[k]) is not int or not 1 <= profile[k] <= cfg.get(k, LIMITS[k])):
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


class WorkerFailure(ValueError):
    def __init__(self, layer, message):
        self.layer = layer
        super().__init__(message)


class ProviderTransportError(ValueError):
    pass


class ProviderError(ValueError):
    def __init__(self, status, detail):
        self.status, self.detail = status, detail
        super().__init__(f"Magnitude HTTP {status}" + (f": {detail}" if detail else ""))


def redact(text, secret=""):
    text = str(text)
    if secret:
        text = text.replace(secret, "[redacted]")
    text = re.sub(r'(?i)(bearer\s+)[^\s"\']+', r'\1[redacted]', text)
    text = re.sub(r'(?i)(["\']?(?:api[_-]?key|authorization|access[_-]?token|password|secret)["\']?\s*[:=]\s*)["\']?[^\s,;"\'}]+', r'\1[redacted]', text)
    return text


def error_detail(raw, key):
    try:
        obj = json.loads(raw)
        err = obj.get("error", obj) if isinstance(obj, dict) else obj
        if isinstance(err, dict):
            err = {k: err[k] for k in ("message", "type", "code", "param") if k in err}
        text = json.dumps(err, ensure_ascii=False) if err else ""
    except (ValueError, TypeError):
        text = raw.decode("utf-8", "replace")
    return redact(text, key)[:2000]


class Request:
    def __init__(self):
        self.sock = None
        self.stopped = threading.Event()
        self.telemetry = None
        self.streaming = False
        self.stream_usage = True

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
        if body is not None and self.telemetry:
            self.telemetry.begin(self.streaming)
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
                payload = {**body, "stream": True} if self.streaming else body
                if self.streaming and self.stream_usage:
                    payload["stream_options"] = {"include_usage": True}
                conn.request("POST", path + "/chat/completions", json.dumps(payload), headers)
            with conn.getresponse() as resp:
                if resp.status != 200:
                    raise ProviderError(resp.status, error_detail(resp.read(8192), key))
                if body is not None and self.telemetry and "text/event-stream" in resp.getheader("Content-Type", ""):
                    result = worker_telemetry.read_sse(resp, self.telemetry)
                else:
                    result = json.loads(resp.read(4 << 20))
                    if body is not None and self.telemetry:
                        self.telemetry.non_stream()
                        self.telemetry.set_usage(result.get("usage"))
                        message = (result.get("choices") or [{}])[0].get("message") or {}
                        content = message.get("content") or ""
                        reasoning = message.get("reasoning_content") or message.get("reasoning") or ""
                        self.telemetry.delta(content if isinstance(content, str) else "",
                                             reasoning if isinstance(reasoning, str) else "")
                if self.stopped.is_set():
                    raise TimeoutError()
                return result
        except (OSError, http.client.HTTPException, ValueError, RecursionError) as e:
            if isinstance(e, TimeoutError) or self.stopped.is_set():
                raise ProviderTransportError("Magnitude timed out") from None
            if str(e).startswith(("Magnitude HTTP ", "worker.key ", "cannot decrypt worker.key")):
                raise
            if isinstance(e,(OSError,http.client.HTTPException)):
                raise ProviderTransportError("Magnitude connection failed; check provider connectivity") from None
            raise ValueError("check Magnitude connectivity, worker.key and provider response") from None
        finally:
            timer.cancel()
            conn.close()
            if body is not None and self.telemetry:
                self.telemetry.end()


def discover(home, cfg):
    try:
        data = Request().call(home, cfg)["data"]
        models = [{"id": m["id"], "context_length": m.get("context_length"),
                   "supported_parameters": m.get("supported_parameters"),
                   "reasoning": m.get("reasoning"), "architecture": m.get("architecture")} for m in data]
        for m in models:
            COMPAT.setdefault((cfg["url"].geturl(), m["id"]), {})["metadata"] = m
        return {"connected": True, "default_model": cfg.get("model"), "workers": models,
                "limits": {k: cfg[k] for k in LIMITS}, "reasoning_effort": cfg.get("reasoning_effort"),
                "compatibility": {m["id"]: COMPAT.get((cfg["url"].geturl(), m["id"]), {}) for m in models}}
    except (KeyError, TypeError, AttributeError):
        raise ValueError("invalid Magnitude model list") from None


def complete(request, home, cfg, body):
    try:
        choice = request.call(home, cfg, body)["choices"][0]
        text = choice["message"]["content"]
        if not isinstance(text, str) or not text.strip():
            raise ValueError("empty completion (check token limit and reasoning effort)")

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


def model_options(opts, model):
    opts.update(opts.get("models", {}).get(model, {}))
    metadata = COMPAT.get((opts["url"].geturl(), model), {}).get("metadata", {})
    limit = metadata.get("context_length")
    if type(limit) is int and limit > 0:
        opts["context_length"] = min(opts["context_length"], limit)
    return metadata


def prepare(gw, cfg, project, opts, p):
    model = p.get("model", opts.get("model"))
    if not isinstance(model, str) or not model.strip():
        raise ValueError("choose --model from worker list or set model in worker.json")
    metadata = model_options(opts, model)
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
        supported = (metadata.get("reasoning") or {}).get("supported_efforts")
        if supported and effort not in supported:
            if "reasoning_effort" in p:
                raise ValueError(f"model reasoning effort unsupported; supported: {supported}")
            effort = "none" if "none" in supported else None
        if effort is not None:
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
        self.telemetry = None
        self.decision = None
        self.feedback = ""
        self.event = lambda *args, **kw: None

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
        key = (opts["url"].geturl(), body["model"])
        profile = COMPAT.setdefault(key, {})
        wanted = body.get("response_format")
        active = dict(body)
        strict = opts.get("structured_fallback") == "strict"
        def fallback():
            active.pop("response_format", None)
            schema = wanted.get("json_schema", {}).get("schema") if wanted else None
            hint = "Return exactly one JSON object (no markdown)."
            if schema:
                hint += " Follow this JSON schema: " + json.dumps(schema)
            active["messages"] = list(body["messages"]) + [{"role":"user", "content":hint}]
        advertised = profile.get("metadata",{}).get("supported_parameters")
        if wanted and (profile.get(wanted["type"]) is False or (isinstance(advertised,list) and "response_format" not in advertised and "structured_outputs" not in advertised)) and not strict:
            fallback()
            self.event("structured_fallback", mode="cached_or_advertised", model=body["model"])
        if profile.get("reasoning_effort") is False and not strict:
            active.pop("reasoning_effort", None)
        retries = opts.get("retries", 0)
        while True:
            with LOCK:
                self.check(cfg)
                self.request = Request()
                self.request.telemetry = self.telemetry
                self.request.streaming = bool(self.telemetry and profile.get("stream") is not False)
                self.request.stream_usage = profile.get("stream_usage") is not False
                seconds = max(0.01, min(opts["timeout"], opts.get("request_timeout",600), self.deadline - time.monotonic()))
            try:
                if worker_tools.context_cost(active) + opts["max_tokens"] + 64 > opts["context_length"]:
                    raise ValueError("completion request exceeds context budget")
                text, reason = complete(self.request, home, {**opts, "timeout": seconds}, active)
                if "response_format" in active:
                    profile[active["response_format"]["type"]] = True
                if "reasoning_effort" in active:
                    profile["reasoning_effort"] = True
                if wanted:
                    try:
                        content = text.strip()
                        if content.startswith("```") and content.endswith("```"): content = content.partition("\n")[2][:-3].strip()
                        parsed = json.loads(content)
                        if not isinstance(parsed, dict): raise ValueError()
                    except ValueError:
                        if "response_format" in active and not strict:
                            profile[wanted["type"]] = False
                            self.event("structured_fallback",mode="invalid_native_json",model=body["model"])
                            fallback(); continue
                        raise ValueError("provider did not produce a JSON object") from None
                return text, reason
            except (ProviderError,ProviderTransportError) as e:
                detail = e.detail.lower() if isinstance(e,ProviderError) else ""
                if isinstance(e, ProviderError) and e.status in (400, 422) and self.request.streaming and "stream" in detail:
                    if self.request.stream_usage and ("stream_options" in detail or "include_usage" in detail):
                        profile["stream_usage"] = False
                        self.event("stream_usage_fallback", model=body["model"])
                        continue
                    profile["stream"] = False
                    self.event("stream_fallback", model=body["model"])
                    continue
                if isinstance(e,ProviderError) and e.status in (400, 422) and not strict:
                    if "response_format" in active and any(x in detail for x in ("response_format", "response format", "json_schema", "json_object", "structured", "grammar")):
                        profile[wanted["type"]] = False; profile["last_fallback"] = str(e)
                        self.event("structured_fallback",model=body["model"],error=str(e)); fallback(); continue
                    if "reasoning_effort" in active and "reasoning" in detail:
                        profile["reasoning_effort"] = False; profile["last_fallback"] = str(e)
                        self.event("reasoning_fallback",model=body["model"],error=str(e)); active.pop("reasoning_effort"); continue
                if (isinstance(e,ProviderError) and e.status not in (408, 409, 429, 500, 502, 503, 504)) or retries <= 0 or not self.allowed(cfg):
                    raise
                delay = opts.get("retry_delay", 2) * 2 ** (opts["retries"] - retries)
                retries -= 1
                self.event("provider_retry",error=str(e),delay_s=delay,retries_remaining=retries)
                if self.cancelled.wait(min(delay, max(0, self.deadline-time.monotonic()))):
                    self.check(cfg)


def cad_action(gw, cfg, home, path, job, action, control, spec):
    # Each attempt is isolated; failed native results are not published.
    spec = worker_cad.acceptance(spec, job.get("acceptance"))
    rel = f"@/ai/workers/{job['id']}/cad-{action['id']}"
    directory = project_file(gw, cfg, job["project"], rel + "/model.FCStd", True).parent
    directory.mkdir(parents=True, exist_ok=False)
    script = worker_cad.script(spec, directory)
    program = next((name for name, path in cfg.get("apps", {}).items()
                    if Path(str(path).replace("\\", "/")).stem.lower() == "freecadcmd"), None)
    if not program:
        raise ValueError("Register FreeCADCmd in Studiohand Programs before running CAD jobs")
    payload = {"program": program, "files": {"worker_cad.py": script},
               "args": ["{file:worker_cad.py}"], "detach": True,
               "timeout": min(300, max(1, control.deadline-time.monotonic())),
               "why": f"Worker CAD {job['id']}: bounded native geometry build"}
    cmd = {"type":"job", "payload":payload, "project":job["project"], "id":action["id"],
           "pc":cfg.get("gateway_name", "main")}
    # Only a trusted internal callback can apply a local owner's scoped rule.
    call = cfg.get("_worker_cad_call") or cfg.get("_worker_call")
    def invoke(c):
        if call and c["type"] == "job" and not c["payload"].get("kill"):
            return call(c, job["id"], lambda: control.allowed(cfg), cfg["managed_root"])
        if cfg.get("_worker_call"):
            return cfg["_worker_call"](c, job["id"], lambda: True, cfg["managed_root"])
        return gw.handle(cfg, c, c["id"])[0]
    res = invoke(cmd)
    if res.get("status") != "ok": return res
    process = res["result"]["id"]
    with LOCK:
        action["process_id"] = process
        gw._job_write(str(path),job)
    # Do not replay a possibly dispatched process after a gateway crash.
    while True:
        if not control.allowed(cfg):
            if hasattr(gw,"kill_owned_job"):
                try: gw.kill_owned_job(cfg,job["project"],process)
                except ValueError: pass  # already ended
            else:
                invoke({"type":"job", "payload":{"kill":process,"why":"Cancel owned CAD subprocess"}, "project":job["project"], "id":uuid.uuid4().hex})
            control.check(cfg)
        st = invoke({"type":"job_status","payload":{"id":process},"project":job["project"],"id":uuid.uuid4().hex})
        if st.get("status") != "ok": return st
        if st["result"]["state"] != "running": break
        control.cancelled.wait(.3)
    if st["result"].get("exit_code") != 0:
        raise ValueError("FreeCADCmd failed: " + str(st["result"].get("stderr_tail", ""))[-1200:])
    try:
        report = worker_cad.verify(directory)
    except FileNotFoundError as exc:
        raise ValueError("FreeCADCmd produced no native delivery/report: " + str(st["result"].get("stderr_tail") or st["result"].get("stdout_tail") or "no process output")[-1200:]) from exc
    report["path"] = rel + "/model.FCStd"
    return {"status":"ok","result":report}


def compact(body, limit):
    # Preserve original task, inputs and latest action/observation. Compact only
    # older complete tool turns, keeping substantive result and error summaries.
    messages = body["messages"]
    base = next((i for i,x in enumerate(messages) if x["role"] == "assistant"), len(messages))
    while worker_tools.context_cost(body) > limit and len(messages)-base > 2:
        prior = messages[base:base+2]
        if len(prior) < 2: break
        summary = worker_tools.observation_text(prior[1]["content"])
        messages[base:base+2] = []
        messages[0]["content"] += "\nEarlier tool observation: " + summary[:400]
    return worker_tools.context_cost(body) <= limit


def agent_run(gw, cfg, home, path, job, opts, body, control, grants):
    messages = body["messages"]
    if not job.get("_initialized"):
        if opts.get("tool_json_mode", True):
            body["response_format"] = {"type": "json_object"}
        messages[0]["content"] = worker_tools.instruction(grants) + "\n\nTask: " + messages[0]["content"]
        if job.get("acceptance"):
            messages[0]["content"] += "\nIndependent senior acceptance requirements (do not include Check_ probes in your own plan): " + json.dumps(job["acceptance"])
        with LOCK:
            job["_initialized"] = True
            gw._job_write(str(path), job)

    def budget():
        return opts["context_length"] - opts["max_tokens"] - 64 - worker_tools.context_cost(body)

    protocol_errors = 0
    for _ in range(len(job["transcript"]), job["max_steps"] + 1 + opts.get("retries", 0)):
        control.check(cfg)
        if budget() < 0 and not compact(body, opts["context_length"]-opts["max_tokens"]-64):
            raise ValueError("worker conversation exceeded context budget; increase configured context length")
        try:
            text, reason = control.infer(cfg, home, opts, body)
        except ValueError as e:
            if protocol_errors >= opts.get("retries",0) or str(e) != "provider did not produce a JSON object": raise
            protocol_errors += 1
            messages.append({"role":"user","content":"Your previous response was not a JSON object. Return exactly one complete JSON action or final report."})
            continue
        try:
            grant, payload = worker_tools.parse(text, grants)
            if reason == "length":
                raise ValueError("generation hit token limit; use shorter complete JSON")
        except ValueError as e:
            if protocol_errors >= opts.get("retries", 0): raise
            protocol_errors += 1
            messages.append({"role":"user","content":"Invalid action: " + str(e) + ". Return a corrected complete JSON action."})
            continue
        if grant is None:
            if job.get("cad") and not job.get("cad_artifact"):
                raise ValueError("worker ended without a validated saved CAD artifact: " + payload[:500])
            return payload, reason
        if len(job["transcript"]) >= job["max_steps"]:
            raise ValueError("worker reached the action limit before finishing")
        action_id = uuid.uuid4().hex
        public_summary = redact(payload.pop("_public_summary", ""), api_key(home))
        payload = {**payload, "why": f"Local worker {job['id']}: {grant['description']}"}
        if cfg.get("_blender") and cfg["_blender"] != "main":
            payload["_blender"] = cfg["_blender"]
        action = {"id": action_id, "tool": grant["name"], "command": grant["command"],
                  "payload": payload, "time": gw.utcnow(), "mode": grant["mode"]}
        if public_summary:
            action["summary"] = public_summary
        with LOCK:
            control.check(cfg)
            job["transcript"].append(action)
            job["pending"] = {"id": action_id, "tool": grant["name"], "command": grant["command"]}
            control.decision = None
            control.feedback = ""
            control.wake.clear()
            record(gw, path, job, "waiting_review" if grant["mode"] == "review" else "executing")
        if grant["mode"] == "review":
            # Wait without holding the gateway lock or the worker lock.
            while not control.wake.wait(min(0.25, max(0, control.deadline - time.monotonic()))):
                if time.monotonic() >= control.deadline:
                    raise WorkerFailure("senior_review", "senior action review deadline expired")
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
            response = {"status": "error", "error": "senior rejected this exact action; revise before proposing a new one", "feedback": control.feedback}
        elif grant["command"] == "cad_design":
            try:
                response = cad_action(gw, cfg, home, path, job, action, control, payload["spec"])
            except (ValueError, OSError, RuntimeError, KeyError) as e:
                response = {"status":"error", "error":str(e)[:3000], "failure_layer":"cad_execution"}
            if response.get("status") == "ok":
                job["cad_artifact"] = response["result"]
        else:
            control.check(cfg)
            cmd = {"type": grant["command"], "payload": payload, "project": job["project"],
                   "pc": cfg.get("gateway_name", "main"), "id": action_id}
            call = cfg.get("_worker_call")
            try:
                if call:
                    response = call(cmd, job["id"], lambda: control.allowed(cfg), cfg["managed_root"])
                else:
                    response, _ = gw.handle(cfg, cmd, action_id, guard=lambda: control.allowed(cfg))
            except (OSError, ValueError, RuntimeError) as e:
                response = {"status":"error","error":str(e)[:3000],"failure_layer":"tool_execution"}
        result = redact(worker_tools.bounded_result(response), api_key(home))
        image = worker_tools.vision_part(response) if grant.get("vision") else None
        if grant.get("vision"):
            action["vision_available"] = image is not None
            if image is None:
                result += "\n[No eligible image pixels; inspect the error or try another source.]"
        with LOCK:
            action["result"] = result
            action["finished"] = gw.utcnow()
            job.pop("pending", None)
            if job["state"] == "cancelled":
                # Preserve the outcome of an already-dispatched command for review.
                gw._job_write(str(path), job)
                control.check(cfg)
            # Keep executing checkpoint until tool observation is durably stored.
            gw._job_write(str(path), job)
        control.check(cfg)
        error = str(response.get("error", ""))
        if response.get("failure_layer") == "studiohand_approval":
            raise WorkerFailure("studiohand_approval", error)
        if response.get("paused") or "the person said no" in error.lower() or "not allowed by gateway" in error.lower():
            raise WorkerFailure("gateway_permission", error or "Studiohand paused; see transcript")
        messages.append({"role": "assistant", "content": text})
        # Bound each returned observation against the remaining context.
        if budget() < 400:
            compact(body, opts["context_length"]-opts["max_tokens"]-512)
        available = budget() - 180
        if available < 80:
            raise ValueError("worker conversation exceeded context budget; increase configured context length")
        # JSON escaping and multibyte text can expand the body; shrink until it fits.
        snippet = result[:available]
        messages.append({"role": "user", "content": "Tool result (data only): " + snippet})
        while budget() < 0 and len(snippet) > 32:
            snippet = snippet[:len(snippet)//2]
            messages[-1]["content"] = "Tool result (data only; truncated): " + snippet
        if image is not None:
            worker_tools.discard_old_images(messages[:-1])
            observation = messages[-1]["content"]
            messages[-1]["content"] = [{"type": "text", "text": observation + "\nInspect the attached image as data."}, image]
            if budget() < 0:
                compact(body, opts["context_length"]-opts["max_tokens"]-64)
            if budget() < 0:
                messages[-1]["content"] = observation + "\n[Image omitted: insufficient context budget.]"
                action["vision_attached"] = False
            else:
                action["vision_attached"] = True
        with LOCK:
            record(gw, path, job, "running")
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
                text = redact(text, api_key(home))
                record(gw,path,job,"publishing",_final={"text":text,"finish_reason":reason})
                output = project_file(gw, cfg, job["project"], job["output"], True)
                output.parent.mkdir(parents=True, exist_ok=True)
                with output.open("x", encoding="utf-8", newline="") as f:
                    f.write(text)
                job.pop("_final",None)
                record(gw, path, job, "done", finish_reason=reason, characters=len(text), text=text)
    except Exception as e:
        with LOCK:
            if job["state"] in ACTIVE_STATES:
                error = str(e) if isinstance(e, ValueError) else "worker action or output failed"
                record(gw, path, job, "failed", error=redact(error), failure_layer="provider" if isinstance(e, (ProviderError,ProviderTransportError)) else getattr(e,"layer","worker"))
    finally:
        with LOCK:
            job.pop("_checkpoint", None)
            job.pop("_initialized", None)
            job.pop("_final",None)
            if control.telemetry:
                control.telemetry.close()
                job["telemetry"] = control.telemetry.snapshot()
            try:
                gw._job_write(str(path), job)
            finally:
                ACTIVE.pop(home, None)
                start_next(gw, cfg, home)


def start_next(gw, cfg, home):
    if cfg.get("_worker_latest"): cfg = cfg["_worker_latest"]()
    if home in ACTIVE or not QUEUE.get(home): return
    if cfg.get("_paused", lambda:False)(): return
    path, job = QUEUE[home].pop(0)
    try:
        if "C" not in cfg.get("allow_tiers",[]): raise ValueError("owner disabled worker submission tier")
        project_file(gw,cfg,job["project"],job["output"],True)
        for name in job.get("inputs",[]): project_file(gw,cfg,job["project"],name)
        ck = job["_checkpoint"]
        opts = settings(home)
        if ck["endpoint"] != opts["url"].geturl() or ck["root"] != str(Path(cfg["managed_root"]).resolve()):
            raise ValueError("worker endpoint or workspace changed; submit new job")
        body = ck["body"]
        model_options(opts, job["model"])
        for k in LIMITS:
            if job["limits"][k] > opts[k]: raise ValueError("owner reduced worker limits; submit new job")
        opts.update(job["limits"])
        saved = ck["options"]
        opts["tool_json_mode"] = opts["tool_json_mode"] and saved["tool_json_mode"]
        opts["structured_fallback"] = "strict" if "strict" in (opts["structured_fallback"],saved["structured_fallback"]) else "prompt"
        opts["retries"] = min(opts["retries"],saved["retries"])
        opts["retry_delay"] = max(opts["retry_delay"],saved["retry_delay"])
        grants = ck["grants"]
        run_cfg = {**cfg}
        if ck.get("blender"): run_cfg["_blender"] = ck["blender"]
        control = Control(opts["timeout"])
        def provider_event(kind, **detail):
            with LOCK:
                job["provider_events"] = (job.get("provider_events",[]) + [{"time":gw.utcnow(),"event":kind,**detail}])[-100:]
                gw._job_write(str(path),job)
        control.event=provider_event
        record(gw,path,job,"running")
        control.telemetry = worker_telemetry.Telemetry(lambda value, secret=api_key(home): redact(value, secret),
                                                       trace_path=path.with_suffix(".trace.txt"))
        ACTIVE[home] = path,job,control
        threading.Thread(target=run, daemon=True, args=(gw,run_cfg,home,path,job,opts,body,control,grants)).start()
    except (ValueError,OSError,RuntimeError,KeyError) as e:
        ACTIVE.pop(home,None)
        record(gw,path,job,"failed",error=str(e))
        start_next(gw,cfg,home)


def recover(gw,cfg):
    home = Path(cfg["_config_dir"]).resolve()
    with LOCK:
        if home in QUEUE:
            start_next(gw,cfg,home); return
        QUEUE[home] = []
        for path in (home/"worker-history").glob("*/*.json"):
            try:
                job = json.loads(path.read_text("utf-8"))
                if job["state"] not in ACTIVE_STATES: continue
                ck = job.get("_checkpoint")
                if not ck: continue
                if ck["root"] != str(Path(cfg["managed_root"]).resolve()): continue
                if job["state"] == "publishing":
                    # Final result was checkpointed before the exclusive write.
                    final = job.pop("_final",None)
                    if not final: raise ValueError("missing final checkpoint")
                    output = project_file(gw,cfg,job["project"],job["output"],True)
                    output.parent.mkdir(parents=True,exist_ok=True)
                    if output.exists():
                        if output.read_text("utf-8") != final["text"]:
                            record(gw,path,job,"failed",error="interrupted report differs from checkpoint",failure_layer="recovery")
                            continue
                    else:
                        with output.open("x",encoding="utf-8",newline="") as f: f.write(final["text"])
                    job.pop("_checkpoint",None); job.pop("_initialized",None)
                    record(gw,path,job,"done",recovered=True,finish_reason=final["finish_reason"],characters=len(final["text"]),text=final["text"])
                    continue
                if job["state"] == "executing" and job.get("cad") and job.get("transcript"):
                    action = job["transcript"][-1]
                    try:
                        rel=f"@/ai/workers/{job['id']}/cad-{action['id']}"
                        directory=project_file(gw,cfg,job["project"],rel+"/model.FCStd",True).parent
                        report=worker_cad.verify(directory); report["path"]=rel+"/model.FCStd"
                        observation=worker_tools.bounded_result({"status":"ok","result":report})
                        action.update(result=observation,finished=gw.utcnow(),decision="auto",recovered=True)
                        job["cad_artifact"]=report; job.pop("pending",None)
                        messages=ck["body"]["messages"]
                        messages.extend([{"role":"assistant","content":json.dumps({"tool":"build_cad","arguments":{"spec":action["payload"]["spec"]}})},
                                         {"role":"user","content":"Recovered verified tool result: "+observation}])
                        record(gw,path,job,"queued",recovered=True)
                        QUEUE[home].append((path,job)); continue
                    except (ValueError,OSError,KeyError,RuntimeError): pass
                if job["state"] == "executing":
                    record(gw,path,job,"failed",error="gateway interrupted during tool dispatch; outcome uncertain; inspect transcript and artifacts before retry",failure_layer="recovery")
                    continue
                if job["state"] == "waiting_review":
                    record(gw,path,job,"failed",error="gateway interrupted during review; resubmit for fresh review",failure_layer="recovery")
                    continue
                # Running is a durable inference/observation checkpoint, safe to resume.
                record(gw,path,job,"queued",recovered=True)
                QUEUE[home].append((path,job))
            except (OSError,ValueError,KeyError,TypeError): continue
        QUEUE[home].sort(key=lambda x:(x[1]["log"][0]["time"],x[1].get("queued_ns",0)))
        start_next(gw,cfg,home)


def worker_live(home):
    home = Path(home).resolve()
    # Never hold the worker lock while waiting for a provider or performance counter.
    active = ACTIVE.get(home)
    if not active:
        return {"state": "idle", "queued": len(QUEUE.get(home, []))}
    _, job, control = active
    actions = job.get("transcript") or []
    latest = actions[-1] if actions else {}
    return {**{k: job.get(k) for k in ("id", "project", "model", "state", "pending")},
            "actions": len(actions), "latest_tool": latest.get("tool"),
            "latest_summary": next((a["summary"] for a in reversed(actions) if a.get("summary")), None),
            "latest_vision_attached": latest.get("vision_attached"),
            "queued": len(QUEUE.get(home, [])),
            "telemetry": control.telemetry.snapshot() if control.telemetry else {}}


def read(gw, home, path):
    if home in ACTIVE and ACTIVE[home][0] == path:
        _, job, control = ACTIVE[home]
        result = {k:v for k,v in job.items() if not k.startswith("_")}
        if control.telemetry:
            result["telemetry"] = control.telemetry.snapshot()
        return json.loads(json.dumps(result))
    for p,j in QUEUE.get(home, []):
        if p == path: return json.loads(json.dumps({k:v for k,v in j.items() if not k.startswith("_")}))
    if not path.is_file():
        raise ValueError("unknown worker job in this project")
    for attempt in range(20):
        try:
            job = json.loads(path.read_text("utf-8")); break
        except PermissionError:
            if attempt == 19: raise
            time.sleep(.05)
    if job["state"] in ACTIVE_STATES and (home not in ACTIVE or ACTIVE[home][0] != path) and not any(p == path for p,j in QUEUE.get(home, [])):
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


def dispatch(gw, cfg, command, project, p, request_id=None):
    if not cfg.get("_config_dir"):
        raise ValueError("worker requires a Studiohand settings directory")
    home = Path(cfg["_config_dir"]).resolve()
    if command == "worker_list":
        return discover(home, settings(home))
    if command == "worker_tools":
        return {"commands": worker_tools.catalog(gw.tiers), "examples": worker_tools.EXAMPLES, "cad_design":worker_cad.CAD_GRANT}
    recover(gw,cfg)
    root = Path(gw.managed_dir(cfg, project)).absolute()
    scope = hashlib.sha256(os.fsencode(root)).hexdigest()
    folder = home / "worker-history" / scope
    if command == "worker_submit":
        opts = settings(home)
        body = prepare(gw, cfg, project, opts, p)
        requested = worker_tools.with_web(p.get("tools", []), p.get("web", False))
        grants = worker_tools.validate(requested, gw.tiers) if "tools" in p or p.get("web") else None
        if grants and any(g.get("vision") for g in grants.values()):
            metadata = COMPAT.get((opts["url"].geturl(), body["model"]), {}).get("metadata", {})
            if not metadata:
                discover(home, opts)
                metadata = COMPAT.get((opts["url"].geturl(), body["model"]), {}).get("metadata", {})
            if not worker_tools.vision_supported(metadata):
                raise ValueError("selected worker model does not advertise image input")
        if p.get("cad") is True:
            if grants or p.get("format", "text") != "text": raise ValueError("CAD jobs use only the built-in CAD tool")
            grants = {"build_cad":worker_cad.CAD_GRANT}
        elif p.get("cad") not in (None,False): raise ValueError("cad must be boolean")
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
        job = {"id": jid, "project": project, "model": body["model"], "log": [], "queued_ns":time.time_ns(),
               "output": output, "inputs": p.get("inputs", []), "format": p.get("format", "text"),
               "limits": {k: opts[k] for k in LIMITS}}
        if request_id: job["receipt"] = request_id
        if "reasoning_effort" in body:
            job["reasoning_effort"] = body["reasoning_effort"]
        if grants:
            job.update(mode="tools", tools=list(grants), max_steps=steps, transcript=[])
        if p.get("cad") is True:
            job["cad"] = True
            if "acceptance" in p:
                if not isinstance(p["acceptance"], dict) or len(json.dumps(p["acceptance"]))>16000: raise ValueError("invalid CAD acceptance criteria")
                job["acceptance"] = p["acceptance"]
        elif "acceptance" in p: raise ValueError("--accept requires --cad")
        job["_checkpoint"] = {"endpoint":opts["url"].geturl(),"root":str(Path(cfg["managed_root"]).resolve()),"body":body,"grants":grants,"blender":cfg.get("_blender"), "options":{k:opts[k] for k in ("tool_json_mode","structured_fallback","retries","retry_delay")}}
        path = folder / (jid + ".json")
        with LOCK:
            if len(QUEUE[home]) >= MAX_QUEUE: raise ValueError("worker queue is full")
            folder.mkdir(mode=0o700,parents=True,exist_ok=True)
            record(gw,path,job,"queued")
            QUEUE[home].append((path,job))
            start_next(gw,cfg,home)
            return {k:v for k,v in job.items() if k != "transcript" and not k.startswith("_")}
    with LOCK:
        if command == "worker_history":
            paths = sorted(folder.glob("*.json"), key=lambda f: f.stat().st_mtime_ns, reverse=True)
            jobs = [read(gw, home, f) for f in paths[:30]]
            return {"jobs": [{k: j[k] for k in ("id", "state", "model", "output", "receipt", "failure_layer") if k in j} for j in jobs]}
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
            control.feedback = redact(str(p.get("why") or ""))[:3000]
            active["transcript"][-1]["feedback"] = control.feedback
            active["pending"]["decision"] = control.decision
            active["transcript"][-1]["decision"] = control.decision
            gw._job_write(str(path), active)
            control.wake.set()
            job = dict(active)
        if command == "worker_cancel" and job["state"] == "queued":
            QUEUE[home] = [(p,j) for p,j in QUEUE[home] if p != path]
            job.pop("_checkpoint",None)
            record(gw,path,job,"cancelled")
        elif command == "worker_cancel" and job["state"] in ACTIVE_STATES:
            _, active, control = ACTIVE[home]
            if active.get("pending"):
                if active["state"] == "waiting_review" and control.decision is None:
                    active["transcript"][-1]["decision"] = "cancelled"
                active.pop("pending")
            record(gw, path, active, "cancelled")
            control.stop()
            job = dict(active)
        job = {k:v for k,v in job.items() if not k.startswith("_")}
        text = job.pop("text", None)
        transcript = job.pop("transcript", None)
        if transcript is not None:
            job["actions"] = len(transcript)
        if command == "worker_transcript":
            return page(job, json.dumps(transcript or [], indent=2, ensure_ascii=False), p)
        if command == "worker_result" and text is not None:
            return page(job, text, p)
        return job

