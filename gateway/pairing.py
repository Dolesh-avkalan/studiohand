# SPDX-License-Identifier: GPL-3.0-or-later
"""Pairing: an agent asks to connect, the window shows a code, the person gives it to the agent.

  agent  start  {name, pub}  ->  {id, pub}         the window now shows a code for this request
  agent  finish {id, proof}  ->  {sealed}          proof and answer are encrypted with the code inside the key

Open only while the person asked for it (Connect an agent, 10 minutes). A code works once.
"""

import hmac
import json
import secrets
import threading
import time

import relay_crypto as rc

OPEN_S = 600
MAX_WAITING = 3
MAX_TRIES = 3
MAX_AGENTS = 50


class Pairing:
    def __init__(self, add_agent):
        self._add = add_agent       # (name) -> {"id", "relay_auth", "e2e_key"}
        self._lock = threading.Lock()
        self._until = 0.0
        self._waiting = {}

    def open(self):
        with self._lock:
            self._until = time.monotonic() + OPEN_S

    def close(self):
        with self._lock:
            self._until = 0.0
            self._waiting.clear()

    def refuse(self, rid):
        with self._lock:
            self._waiting.pop(rid, None)

    def state(self):
        with self._lock:
            self._clean()
            now = time.monotonic()
            return {"open_s": max(0, int(self._until - now)),
                    "requests": [{"id": r, "name": w["name"], "code": w["code"], "web": "ticket" in w, "expires_s": int(w["until"] - now)}
                                 for r, w in self._waiting.items()]}

    def _clean(self):
        now = time.monotonic()
        for r in [r for r, w in self._waiting.items() if w["until"] <= now]:
            del self._waiting[r]

    def handle(self, body):
        """One message from an agent nobody knows yet. Always answers with a dict."""
        try:
            m = json.loads(body)
            if not isinstance(m, dict) or m.get("op") not in ("start", "finish"):
                raise ValueError("not a pairing message")
            return {"status": "ok", **(self._start(m) if m["op"] == "start" else self._finish(m))}
        except PermissionError as e:
            return {"status": "error", "error": str(e)}
        except Exception:       # noqa: BLE001 - say nothing about why to a stranger
            return {"status": "error", "error": "not a valid pairing message"}

    # an app that signs in through a web page (weblink.py): same window, same codes, same limits
    def web_start(self, name, ticket, key):
        """A request with a code in the window; loading the page again replaces it."""
        with self._lock:
            self._clean()
            now = time.monotonic()
            for r in [r for r, w in self._waiting.items() if w.get("same") == key]:
                del self._waiting[r]
            if now >= self._until or len(self._waiting) >= MAX_WAITING:
                raise PermissionError("pairing is closed")
            rid = secrets.token_hex(16)
            self._waiting[rid] = {"name": name, "code": rc.new_code(), "ticket": ticket, "same": key, "until": now + OPEN_S, "tries": 0}
            return rid

    def web_finish(self, rid, code):
        """(True, ticket) for the right code, (False, ticket) to try again, (False, None) when it is over."""
        def plain(c):
            return "".join(x for x in c.upper() if x in rc.CODE_LETTERS).encode()
        with self._lock:
            self._clean()
            w = self._waiting.get(rid)
            if w is None or "ticket" not in w:
                return False, None
            w["tries"] += 1
            ok = hmac.compare_digest(plain(code), plain(w["code"]))
            if ok or w["tries"] >= MAX_TRIES:
                del self._waiting[rid]
            return ok, w["ticket"] if ok or w["tries"] < MAX_TRIES else None

    def _start(self, m):
        name = "".join(c for c in str(m.get("name") or "") if c.isascii() and c.isprintable()).strip()[:40] or "An agent"
        private, public = rc.pair_keys()
        rid, code = secrets.token_hex(8), rc.new_code()
        rc.pair_key(private, m["pub"], code, rid, m["pub"], public)     # refuses a bad key now
        with self._lock:
            self._clean()
            now = time.monotonic()
            if now >= self._until:
                raise PermissionError("pairing is closed: ask the person to press Connect an agent in Studiohand, "
                                      "then try again")
            if len(self._waiting) >= MAX_WAITING:
                raise PermissionError("other agents are waiting already: ask the person to look at Studiohand")
            self._waiting[rid] = {"name": name, "code": code, "private": private, "public": public,
                                  "agent": m["pub"], "until": now + OPEN_S, "tries": 0}
        return {"id": rid, "pub": public, "expires_s": OPEN_S}

    def _finish(self, m):
        rid = str(m.get("id"))
        with self._lock:
            self._clean()
            w = self._waiting.get(rid)
            if w is None or "ticket" in w:
                raise PermissionError("this request has ended: start again")
            w["tries"] += 1
            key = rc.pair_key(w["private"], w["agent"], w["code"], rid, w["agent"], w["public"])
            try:
                if rc.open_env(key, m["proof"]).get("pair") != rid or m["proof"]["id"] != f"{rid}:agent":
                    raise ValueError("wrong proof")
            except Exception:       # noqa: BLE001 - any failure is a wrong code
                if w["tries"] >= MAX_TRIES:
                    del self._waiting[rid]
                    raise PermissionError("wrong code three times: start again") from None
                raise PermissionError("wrong code: check it in the Studiohand window") from None
            del self._waiting[rid]      # once
        return {"sealed": rc.seal(key, self._add(w["name"]), f"{rid}:pc")}
