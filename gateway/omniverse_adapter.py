# SPDX-License-Identifier: GPL-3.0-or-later
"""Studiohand -> local Kit bridge. Requests use the existing gateway permission tiers."""
import json
import math
import re
import socket
from pathlib import Path

PROTOCOL = 1
PORT = 9892
MAX_REPLY = 512_000
TOKEN = re.compile(r"[a-f0-9]{64}\Z")
READ = {"status": set(), "scene": {"limit"}, "inspect": {"prim"}}
EDIT = {"preview": {"stage_id", "name", "shape", "position", "size"}}


def validate(ctype, payload):
    action = payload.get("action")
    if not isinstance(action, str):
        raise ValueError("provide an Omniverse action")
    methods = READ if ctype == "omniverse" else EDIT if ctype == "omniverse_edit" else {}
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
    if action == "preview":
        why = payload.get("why")
        if not isinstance(why, str) or not why.strip() or len(why) > 300:
            raise ValueError("preview requires a reason (1–300 characters)")
        pos, size = params["position"], params["size"]
        if not isinstance(params["stage_id"], str) or not TOKEN.fullmatch(params["stage_id"]):
            raise ValueError("provide the stage ID from omniverse status")
        if not isinstance(params["name"], str) or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,39}", params["name"]):
            raise ValueError("invalid preview name")
        if params["shape"] not in ("cube", "sphere"):
            raise ValueError("preview shape must be cube or sphere")
        if (not isinstance(pos, list) or len(pos) != 3 or any(type(v) not in (int, float)
                or abs(v) > 1e6 or not math.isfinite(v) for v in pos)
                or type(size) not in (int, float) or not 0 < size <= 1e5 or not math.isfinite(size)):
            raise ValueError("invalid position or size")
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
    try:
        with socket.create_connection(("127.0.0.1", PORT), timeout=8) as sock:
            sock.sendall(json.dumps(message, allow_nan=False).encode() + b"\n")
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
