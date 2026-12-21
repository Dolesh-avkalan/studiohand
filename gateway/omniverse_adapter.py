# SPDX-License-Identifier: GPL-3.0-or-later
"""Studiohand -> local Kit bridge. Requests use the existing gateway permission tiers."""
import json
import math
import re
import socket
from pathlib import Path

PROTOCOL = 1
PORT = 9892
MAX_REPLY = 5_500_000
MAX_REQUEST = 250_000
TOKEN = re.compile(r"[a-f0-9]{64}\Z")
READ = {"status": set(), "scene": {"limit"}, "inspect": {"prim"}, "shot": set(), "sim_status": set()}
EDIT = {"preview": {"stage_id", "name", "shape", "position", "size"},
        "build": {"stage_id"}, "edit": {"stage_id", "ops"},
        "tick": {"stage_id", "step"}, "undo": {"stage_id"}, "frame": {"stage_id", "prim"},
        "physics_setup": {"stage_id"}, "sim_start": {"stage_id", "engine", "duration"},
        "sim_pause": {"stage_id"}, "sim_resume": {"stage_id"}, "sim_step": {"stage_id", "count"},
        "sim_stop": {"stage_id"}, "sim_reset": {"stage_id"}}
FILE = {"export": {"stage_id", "dest"}}


def validate(ctype, payload):
    action = payload.get("action")
    if not isinstance(action, str):
        raise ValueError("provide an Omniverse action")
    methods = {"omniverse": READ, "omniverse_edit": EDIT, "omniverse_file": FILE}.get(ctype, {})
    if action not in methods:
        raise ValueError("Omniverse action is not permitted for this command tier")
    params = {k: v for k, v in payload.items() if k not in {"action", "why"}}
    expected = methods[action]
    if set(params) != expected:
        raise ValueError("unexpected or missing Omniverse parameters")
    if action == "scene" and (type(params["limit"]) is not int or not 1 <= params["limit"] <= 200):
        raise ValueError("limit must be 1–200")
    if action == "inspect" and (not isinstance(params["prim"], str) or len(params["prim"]) > 512):
        raise ValueError("invalid prim path")
    if ctype != "omniverse":
        why = payload.get("why")
        if not isinstance(why, str) or not why.strip() or len(why) > 300:
            raise ValueError("change/export requires a reason (1–300 characters)")
        if not isinstance(params["stage_id"], str) or not TOKEN.fullmatch(params["stage_id"]):
            raise ValueError("provide the stage ID from omniverse status")
    if action == "preview":
        pos, size = params["position"], params["size"]
        if not isinstance(params["name"], str) or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,39}", params["name"]):
            raise ValueError("invalid preview name")
        if params["shape"] not in ("cube", "sphere"):
            raise ValueError("preview shape must be cube or sphere")
        if (not isinstance(pos, list) or len(pos) != 3 or any(type(v) not in (int, float)
                or abs(v) > 1e6 or not math.isfinite(v) for v in pos)
                or type(size) not in (int, float) or not 0 < size <= 1e5 or not math.isfinite(size)):
            raise ValueError("invalid position or size")
    if action == "edit" and (not isinstance(params["ops"], list) or not 1 <= len(params["ops"]) <= 250):
        raise ValueError("edit requires 1–250 operations")
    if action == "tick" and (type(params["step"]) is not int or not 0 <= params["step"] <= 100000):
        raise ValueError("step must be 0–100000")
    if action == "frame" and (not isinstance(params["prim"], str) or len(params["prim"]) > 512):
        raise ValueError("invalid prim path")
    if action == "sim_start":
        if params["engine"] not in ("physx", "basic") or type(params["duration"]) is not int or not 1 <= params["duration"] <= 120:
            raise ValueError("engine must be physx or basic; duration 1–120 seconds")
    if action == "sim_step" and (type(params["count"]) is not int or not 1 <= params["count"] <= 60):
        raise ValueError("step count must be 1–60")
    if action == "export":
        if not isinstance(params["dest"], str) or not params["dest"].endswith(".usda"):
            raise ValueError("export requires a .usda destination")
        params.pop("dest")   # the SDK never receives a filesystem path
    return action, params


def run(cfg, ctype, payload):
    action, params = validate(ctype, payload)
    home = cfg.get("_config_dir")
    if not home:
        raise ValueError("Omniverse bridge requires the Studiohand app")
    try:
        data = json.loads((Path(home) / "omniverse_bridge.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise ValueError("Omniverse bridge offline: enable the Studiohand extension in Kit") from None
    if (not isinstance(data, dict) or data.get("protocol") != PROTOCOL
            or data.get("port") != PORT or not isinstance(data.get("token"), str)
            or not TOKEN.fullmatch(data["token"])):
        raise ValueError("invalid or incompatible local Omniverse bridge descriptor")
    message = {"protocol": PROTOCOL, "token": data["token"], "action": action, "params": params}
    raw_request = json.dumps(message, allow_nan=False).encode() + b"\n"
    if len(raw_request) > MAX_REQUEST:
        raise ValueError("Omniverse request too large")
    try:
        with socket.create_connection(("127.0.0.1", PORT), timeout=32 if action == "shot" else 20) as sock:
            sock.sendall(raw_request)
            with sock.makefile("rb") as stream:
                raw = stream.readline(MAX_REPLY + 1)
        if len(raw) > MAX_REPLY or not raw.endswith(b"\n"):
            raise ValueError("invalid or oversized Omniverse bridge response")
        result = json.loads(raw)
    except (OSError, UnicodeError, json.JSONDecodeError):
        raise ValueError("Omniverse bridge did not answer; check Kit and inspect before retrying") from None
    if not isinstance(result, dict) or result.get("ok") is not True:
        raise ValueError(str(result.get("error", "Omniverse request failed"))[:500]
                         if isinstance(result, dict) else "invalid Omniverse response")
    return result.get("result")
