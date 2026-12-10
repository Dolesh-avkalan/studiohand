# SPDX-License-Identifier: GPL-3.0-or-later
"""The MCP link: ADDRESS/mcp for apps that take a link (Claude, ChatGPT, ...). Off until the person turns it on.

The broker passes these web requests to this PC and the answers back. Everything that decides is here:

  app      /.well-known/..., /oauth/register     where and how to sign in; stores nothing
  browser  /oauth/authorize                      a page that asks for the code the Studiohand window shows
  app      /oauth/token                          swaps the sign-in for tokens (PKCE, once), later renews them
  app      /mcp                                  the tools, the same ones as `studiohand mcp`

Unlike paired agents, these messages are readable for the broker, so also for whoever controls that Cloudflare account.
"""

import base64
import hashlib
import hmac
import html
import json
import re
import secrets
import sys
import threading
import time
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlsplit

import mcpserver

TOKEN_S, CODE_S, RETRY_S = 3600, 120, 600
WAIT_S = 40                     # chat apps give up after a minute or so: longer work is asked for again
RUNNING_MAX, KEEP_S = 4, 1800
IMAGES_BYTES = 5_000_000        # base64, per answer
KNOWN = {"claude.ai": "Claude", "claude.com": "Claude", "chatgpt.com": "ChatGPT"}
LOCAL = ("127.0.0.1", "localhost", "::1")
PAGE = """<!doctype html><html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width">
<title>Studiohand</title><style>body{{background:#161d1c;color:#e8efec;font:16px/1.5 "Segoe UI",system-ui,sans-serif;margin:0;display:grid;
min-height:100vh;place-items:center}}main{{max-width:26rem;padding:24px}}h1{{font-size:1.3rem;color:#a3d5c5}}b{{overflow-wrap:anywhere}}
input{{font:600 1.3rem ui-monospace,monospace;letter-spacing:.08em;width:100%;box-sizing:border-box;padding:12px;background:#0f1514;
color:inherit;border:1px solid #4c5f5a;border-radius:6px;text-transform:uppercase}}button{{font:inherit;font-weight:600;margin-top:12px;
padding:10px 18px;border:0;border-radius:6px;background:#8fd6c2;color:#0f1514;cursor:pointer}}.bad{{color:#f0a58f}}
small{{color:#a9b8b3}}</style><main>{0}</main></html>"""


def b64(data):
    return base64.urlsafe_b64encode(data).decode().rstrip("=")


def mac(key, text):
    return b64(hmac.new(key.encode(), text.encode(), hashlib.sha256).digest())


def same(a, b):
    return hmac.compare_digest(str(a).encode(), str(b).encode())


def host_of(uri):
    """Who gets the sign-in: the host of a redirect address, or None when the address is not allowed."""
    try:
        p = urlsplit(uri)
        port = p.port
    except ValueError:
        return None
    if not p.hostname or p.fragment or "@" in p.netloc or "\\" in uri or re.search(r"[^\x21-\x7e]", uri):
        return None
    if p.scheme == "http" and p.hostname in LOCAL:
        return p.hostname
    return p.hostname + (f":{port}" if port else "") if p.scheme == "https" else None


def same_redirect(a, b):
    """Equal; for an app on this computer (loopback) the port may differ (RFC 8252)."""
    if a == b:
        return True
    x, y = urlsplit(a), urlsplit(b)
    return (x.scheme == y.scheme == "http" and x.hostname == y.hostname and x.hostname in LOCAL
            and (x.path, x.query) == (y.path, y.query))


class Refused(Exception):
    """OAuth error for the app."""
    def __init__(self, error, text="", status=400):
        super().__init__(text or error)
        self.error, self.status = error, status


class WebLink:
    def __init__(self, service):
        self.s = service
        self._lock = threading.RLock()
        self._codes = {}        # finished sign-ins the app has not picked up yet
        self._mcp = {}          # agent id -> Server

    # ---- addresses and keys ----
    @property
    def on(self):
        d = self.s.settings.data
        return d.get("web_link") is True and bool(d["broker_url"])

    @property
    def issuer(self):
        return self.s.settings.data["broker_url"]

    @property
    def resource(self):
        return self.issuer + "/mcp"

    def _client_key(self):
        return mac(self.s.settings.data["e2e_key"], "studiohand-web-client")    # "New keys" ends all of them

    # ---- one web request from the broker ----
    def handle(self, r):
        """{method, path, query, headers, body} -> {status, headers, body}"""
        try:
            if not self.on:
                return self._json(404, {"error": "not_found"})
            return self._route(r["method"], r["path"], r.get("query") or "", r.get("headers") or {}, r.get("body") or "")
        except Refused as e:
            return self._json(e.status, {"error": e.error, "error_description": str(e)})
        except Exception as e:      # noqa: BLE001 - say nothing about why to a stranger
            print(f"[studiohand] link: {type(e).__name__}", file=sys.stderr)
            return self._json(400, {"error": "invalid_request"})

    def _route(self, method, path, query, headers, body):
        if path == "/mcp":
            return self._mcp_request(method, headers, body)
        if method == "GET" and path in ("/.well-known/oauth-protected-resource", "/.well-known/oauth-protected-resource/mcp"):
            return self._json(200, {"resource": self.resource, "authorization_servers": [self.issuer],
                                    "bearer_methods_supported": ["header"], "resource_name": "Studiohand"})
        if method == "GET" and path == "/.well-known/oauth-authorization-server":
            o = self.issuer + "/oauth/"
            return self._json(200, {
                "issuer": self.issuer, "authorization_endpoint": o + "authorize", "token_endpoint": o + "token",
                "registration_endpoint": o + "register", "response_types_supported": ["code"],
                "grant_types_supported": ["authorization_code", "refresh_token"],
                "code_challenge_methods_supported": ["S256"], "token_endpoint_auth_methods_supported": ["none"],
                "authorization_response_iss_parameter_supported": True})
        if path == "/oauth/register" and method == "POST":
            return self._register(json.loads(body))
        if path == "/oauth/authorize" and method == "GET":
            return self._authorize(self._form(query))
        if path == "/oauth/authorize" and method == "POST":
            return self._approve(self._form(body))
        if path == "/oauth/token" and method == "POST":
            return self._token(self._form(body))
        return self._json(404, {"error": "not_found"})

    @staticmethod
    def _form(text):
        out = parse_qs(text, keep_blank_values=True, max_num_fields=30)
        if any(len(v) > 1 for v in out.values()):
            raise Refused("invalid_request", "a field came twice")
        return {k: v[0] for k, v in out.items()}

    @staticmethod
    def _json(status, data, **headers):
        return {"status": status, "body": json.dumps(data),
                "headers": {"content-type": "application/json", "cache-control": "no-store", **headers}}

    def _page(self, status, inner, to="", bad=""):
        u = urlsplit(to)
        target = f" {u.scheme}://{u.netloc}" if to else ""      # browsers check the redirect after the form too
        return {"status": status, "body": PAGE.format((f'<p class="bad">{html.escape(bad)}</p>' if bad else "") + inner),
                "headers": {"content-type": "text/html; charset=utf-8", "cache-control": "no-store",
                            "referrer-policy": "same-origin", "x-content-type-options": "nosniff", "x-frame-options": "DENY",
                            "content-security-policy": "default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; "
                                                       f"frame-ancestors 'none'; form-action 'self'{target}"}}

    @staticmethod
    def _redirect(uri, **fields):
        fields = {k: v for k, v in fields.items() if v}
        return {"status": 303, "body": "", "headers": {
            "location": uri + ("&" if "?" in uri else "?") + urlencode(fields), "cache-control": "no-store",
            "referrer-policy": "no-referrer"}}

    # ---- sign-in ----
    def _register(self, m):
        uris = m.get("redirect_uris")
        if not isinstance(uris, list) or not 1 <= len(uris) <= 10 or \
                not all(isinstance(u, str) and len(u) <= 500 and host_of(u) for u in uris):
            raise Refused("invalid_redirect_uri", "redirect_uris must be https, or http on this computer")
        name = "".join(c for c in str(m.get("client_name") or "") if c.isascii() and c.isprintable())[:40].strip()
        data = b64(json.dumps([name, uris, secrets.token_hex(4)]).encode())
        return self._json(201, {"client_id": f"{data}.{mac(self._client_key(), data)}", "client_name": name, "redirect_uris": uris,
                                "client_id_issued_at": int(time.time()), "token_endpoint_auth_method": "none",
                                "grant_types": ["authorization_code", "refresh_token"], "response_types": ["code"]})

    def _client(self, client_id):
        """(name, redirect addresses); we signed it ourselves, so nothing is stored for strangers."""
        data, _, sig = str(client_id or "").partition(".")
        if not same(sig, mac(self._client_key(), data)):
            raise Refused("invalid_client", "unknown app: connect again", 401)
        name, uris, _ = json.loads(base64.urlsafe_b64decode(data + "=" * (-len(data) % 4)))
        return name, uris

    def _authorize(self, q):
        try:
            name, uris = self._client(q.get("client_id"))
        except Refused:
            return self._page(400, "<h1>This link is not valid any more</h1><p>Remove Studiohand from the app and add it again.</p>")
        to = q.get("redirect_uri") or (uris[0] if len(uris) == 1 else "")
        host = host_of(to)
        if not host or not any(same_redirect(to, u) for u in uris):
            return self._page(400, "<h1>This link is not valid</h1><p>The app asked to send you to an address it never named.</p>")
        fail = {"state": q.get("state"), "iss": self.issuer}
        if q.get("response_type") != "code":
            return self._redirect(to, error="unsupported_response_type", **fail)
        if q.get("code_challenge_method") != "S256" or not re.fullmatch(r"[A-Za-z0-9_-]{43}", q.get("code_challenge") or ""):
            return self._redirect(to, error="invalid_request", error_description="PKCE with S256 is needed", **fail)
        if q.get("resource") and q["resource"].rstrip("/") not in (self.resource, self.issuer):
            return self._redirect(to, error="invalid_target", **fail)
        # the host is what the sign-in really goes to; the app's own name proves nothing
        local = host in LOCAL
        shown = f"{name or 'An app'} (on the computer with this browser)" if local else \
            f"{KNOWN[host]} ({host})" if host in KNOWN else host
        ticket = {"client_id": q["client_id"], "redirect_uri": to, "given": "redirect_uri" in q, "state": q.get("state"),
                  "challenge": q["code_challenge"], "name": KNOWN.get(host) or (name if local else "") or host, "shown": shown}
        try:
            rid = self.s.pairing.web_start(shown, ticket, mac(self._client_key(), q["client_id"] + q["code_challenge"]))
        except PermissionError:
            return self._page(403, "<h1>Open Studiohand on your PC</h1><p>Press <b>Connect an agent</b> there, then reload this page.</p>")
        return self._ask(rid, ticket)

    def _ask(self, rid, ticket, bad=""):
        e = html.escape
        return self._page(403 if bad else 200, f"""<h1>Connect to your PC</h1>
<p><b>{e(ticket['shown'])}</b> wants to use the programs on your PC through Studiohand.</p>
<p>Only go on if you started this yourself just now.</p>
<form method="post" action="/oauth/authorize"><input type="hidden" name="request" value="{e(rid)}">
<label for="code">Code from the Studiohand window</label>
<input id="code" name="code" autocomplete="off" autofocus required maxlength="20" spellcheck="false">
<button>Connect</button></form>
<p><small>No code in the window? Press Connect an agent there, then reload this page.</small></p>""", ticket["redirect_uri"], bad)

    def _approve(self, f):
        rid = f.get("request") or ""
        ok, ticket = self.s.pairing.web_finish(rid, f.get("code") or "")
        if not ok:
            return self._ask(rid, ticket, "That code is not right. Check it in the Studiohand window.") if ticket else \
                self._page(403, "<h1>This request has ended</h1><p>Go back to the app and connect again.</p>")
        code = secrets.token_urlsafe(32)
        with self._lock:
            now = time.monotonic()
            self._codes = {c: t for c, t in self._codes.items() if t["until"] > now}
            self._codes[code] = {**ticket, "until": now + CODE_S}
        return self._redirect(ticket["redirect_uri"], code=code, state=ticket["state"], iss=self.issuer)

    # ---- tokens ----
    def _token(self, f):
        if f.get("resource") and f["resource"].rstrip("/") not in (self.resource, self.issuer):
            raise Refused("invalid_target")
        if f.get("grant_type") == "refresh_token":
            return self._renew(f)
        if f.get("grant_type") != "authorization_code":
            raise Refused("unsupported_grant_type")
        with self._lock:
            t = self._codes.pop(f.get("code") or "", None)      # once, right or wrong
        proof = b64(hashlib.sha256((f.get("code_verifier") or "").encode()).digest())
        if not t or t["until"] < time.monotonic() or not same(t["client_id"], f.get("client_id")) or not same(proof, t["challenge"]) \
                or (t["given"] or "redirect_uri" in f) and f.get("redirect_uri") != t["redirect_uri"]:
            raise Refused("invalid_grant", "this sign-in has ended: connect again")
        try:
            agent = self.s.new_web_agent(t["name"], hashlib.sha256(t["client_id"].encode()).hexdigest()[:16])
        except PermissionError as e:
            raise Refused("access_denied", str(e)) from None
        return self._tokens(agent)

    def _agent(self, agent_id):
        return next((a for a in self.s.settings.data["agents"] if a["id"] == agent_id and "web" in a), None)

    def _tokens(self, a):
        end = int(time.time()) + TOKEN_S
        n = a["web"]["n"]
        return self._json(200, {"access_token": f"sha.{a['id']}.{end}.{self._sign(a, 'access', end)}", "token_type": "Bearer",
                                "expires_in": TOKEN_S, "refresh_token": f"shr.{a['id']}.{n}.{self._sign(a, 'refresh', n)}"})

    def _sign(self, a, kind, value):
        return mac(a["key"], f"studiohand-web-{kind}|{self.resource}|{value}")

    def _check(self, token, prefix, kind):
        """The agent and number in a token we made for this address, else (None, 0)."""
        m = re.fullmatch(prefix + r"\.([0-9a-f]{16})\.([0-9]{1,12})\.([A-Za-z0-9_-]{43})", token or "")
        a = self._agent(m[1]) if m else None
        return (a, int(m[2])) if a and same(m[3], self._sign(a, kind, int(m[2]))) else (None, 0)

    def _renew(self, f):
        with self._lock:
            a, n = self._check(f.get("refresh_token"), "shr", "refresh")
            if not a or f.get("client_id") and \
                    not same(hashlib.sha256(f["client_id"].encode()).hexdigest()[:16], a["web"]["client"]):
                raise Refused("invalid_grant", "connect again")
            w = a["web"]
            if n == w["n"]:
                w.update(n=n + 1, at=int(time.time()))
                self.s.settings.save()
            elif n != w["n"] - 1 or time.time() - w["at"] > RETRY_S:
                # only the last answer may get lost on the way. An older token means someone has a copy: end it
                self.s.remove_agent(a["id"])
                raise Refused("invalid_grant", "an old token was used, so this app was removed: connect again")
            return self._tokens(a)

    # ---- the tools ----
    def _mcp_request(self, method, headers, body):
        origin = headers.get("origin")
        if origin and not host_of(origin):
            return self._json(403, {"error": "origin not allowed"})
        token = re.fullmatch(r"(?i:bearer) +(\S+)", headers.get("authorization") or "")
        a, end = self._check(token[1] if token else "", "sha", "access")
        if not a or end < time.time():
            why = ', error="invalid_token"' if token else ""
            return self._json(401, {"error": "sign in first"}, **{
                "www-authenticate": f'Bearer resource_metadata="{self.issuer}/.well-known/oauth-protected-resource/mcp"{why}'})
        if method != "POST":
            return self._json(405, {"error": "use POST"}, allow="POST")
        try:
            m = json.loads(body)
        except ValueError:
            return self._json(400, {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "not JSON"}})
        if not isinstance(m, dict) or not isinstance(m.get("params") or {}, dict):
            return self._json(400, {"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "one message per request"}})
        if m.get("id") is None or "method" not in m:
            return {"status": 202, "headers": {}, "body": ""}
        answer = lambda status, **k: self._json(status, {"jsonrpc": "2.0", "id": m["id"], **k})      # noqa: E731
        inside = ((m.get("params") or {}).get("_meta") or {}).get("io.modelcontextprotocol/protocolVersion")
        version = headers.get("mcp-protocol-version")
        if inside and version and inside != version:
            return answer(400, error={"code": -32020, "message": "the version in the header and the message differ"})
        version = inside or version
        if version and version not in (*mcpserver.VERSIONS, mcpserver.STATELESS):
            return answer(400, error={"code": -32022, "message": "Unsupported protocol version", "data": {
                "supported": [mcpserver.STATELESS, *mcpserver.VERSIONS], "requested": str(version)[:40]}})
        result, error = self._server(a).answer(m["method"], m.get("params") or {}, version == mcpserver.STATELESS)
        if error:
            return answer(404 if version == mcpserver.STATELESS and error["code"] == -32601 else 200, error=error)
        return answer(200, result=result)

    def _server(self, a):
        with self._lock:
            if a["id"] not in self._mcp:
                self._mcp = {k: v for k, v in self._mcp.items() if self._agent(k)}
                self._mcp[a["id"]] = Tools(self, a["id"])
            return self._mcp[a["id"]]


class Tools(mcpserver.Server):
    """The connected tool, as one web agent. Long work is answered in parts: see `wait`."""

    def __init__(self, link, agent_id):
        super().__init__()
        self.link, self.agent_id, self.calls = link, agent_id, {}

    def command(self):
        if getattr(sys, "frozen", False):
            return [str(Path(sys.executable).with_name("studiohand-cli.exe"))]
        return super().command()

    def environment(self):
        """The command line connects as this agent, so the log names it and Remove ends it at once."""
        s, a = self.link.s, self.link._agent(self.agent_id)
        if a is None or s.local is None:
            raise RuntimeError("Studiohand is not ready on this PC: ask the person to open its window")
        return {**super().environment(), "STUDIOHAND_URL": f"http://127.0.0.1:{s.local.port}", "STUDIOHAND_AGENT": a["id"],
                "STUDIOHAND_AUTH": s.settings.data["relay_auth"], "STUDIOHAND_KEY": a["key"]}

    def instructions(self):
        return super().instructions() + ('\nWork that takes longer than ' f'{WAIT_S} seconds answers with an id: call studiohand_look '
                                         'args ["wait",ID] until the result comes. Never start the same work twice.')

    def call(self, name, given):
        args = given.get("args")
        with self.link._lock:
            now = time.monotonic()
            self.calls = {k: c for k, c in self.calls.items() if not c["done"].is_set() or now - c["at"] < KEEP_S}
            if isinstance(args, list) and args[:1] == ["wait"]:
                cid = args[1] if len(args) > 1 and isinstance(args[1], str) else ""
                c = self.calls.get(cid)
                if not c:
                    return [{"type": "text", "text": "no such work: it ended, or Studiohand was restarted"}], True
            else:
                if sum(not c["done"].is_set() for c in self.calls.values()) >= RUNNING_MAX:
                    return [{"type": "text", "text": "too much at once: wait for the work you started"}], True
                cid, c = secrets.token_hex(4), {"done": threading.Event(), "at": now, "what": str(args)[:80]}
                self.calls[cid] = c
                threading.Thread(target=self._work, args=(c, name, given), daemon=True).start()
        if not c["done"].wait(WAIT_S):
            return [{"type": "text", "text": f'Still working on {c["what"]}. Get the result with studiohand_look args ["wait","{cid}"].'}], False
        with self.link._lock:
            self.calls.pop(cid, None)
        return c["result"]

    def _work(self, c, name, given):
        try:
            content, failed = super().call(name, given)
            room, kept = IMAGES_BYTES, []
            for x in content:
                if x["type"] == "image":
                    room -= len(x["data"])
                    if room < 0:
                        x = {"type": "text", "text": "One picture was left out, too large: ask for a smaller --scale or fewer frames."}
                kept.append(x)
            c["result"] = kept, failed
        except Exception as e:      # noqa: BLE001 - the app must always get an answer
            c["result"] = [{"type": "text", "text": f"{type(e).__name__}: {e}"}], True
        finally:
            c["at"] = time.monotonic()
            c["done"].set()
