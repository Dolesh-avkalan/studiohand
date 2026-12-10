// SPDX-License-Identifier: GPL-3.0-or-later
// Studiohand's broker: Cloudflare Workers + one Durable Object. Optional: it lets an agent on
// another computer reach this PC without opening a port.
//
//   PC     a WebSocket to /ws?gw=NAME&primary=0|1&web=0|1  (header x-relay-auth)
//   agent  POST /cmd?timeout=N[&gw=NAME], body = encrypted message; the answer is the PC's
//          encrypted reply
//   anyone GET /health
//   app    /mcp, /oauth/*, /.well-known/oauth-*  the MCP link, only while the person has it on (web=1)
// On the socket: {"id": "...", "body": "<encrypted message>"}; long answers come as "part"s, then "body".
//
// Every request goes to ONE object, so both sides meet in the same memory: no database. The
// socket hibernates, so an idle PC costs nothing. Messages stay AES-GCM ciphertext: this server
// can't read or change them. The MCP link is the exception: those requests are ordinary HTTPS that
// ends here and goes on to the PC, which checks the sign-in. Nothing of it is stored or logged.
//
// Several PCs connect by name; /cmd without a name goes to the primary PC. Each PC checks the
// target again inside the encrypted message, so a wrong route can't run anything.

const VERSION = 8;
const WEB = new Set(["/mcp", "/oauth/register", "/oauth/authorize", "/oauth/token", "/.well-known/oauth-authorization-server",
  "/.well-known/oauth-protected-resource", "/.well-known/oauth-protected-resource/mcp"]);
const WEB_IN = ["authorization", "content-type", "origin", "mcp-protocol-version"];
const WEB_BODY = 2_000_000, WEB_WAITING = 100;
const NAME_RE = /^[a-z0-9][a-z0-9_-]{0,31}$/;

export default {
  async fetch(request, env) {
    const stub = env.RELAY.get(env.RELAY.idFromName("main"));
    return stub.fetch(request);
  },
};

function json(body, status = 200) {
  return new Response(JSON.stringify(body), {
    status, headers: { "content-type": "application/json" },
  });
}

// what an agent reads when a person gives it this address
const steps = (origin) => `Studiohand: lets an AI agent work in the production programs on a person's PC
(Blender, ComfyUI and others), with that person's permission.

If the person asked you to connect, run these (Python 3.10 or newer):

  curl -fLO ${origin}/kit.zip
  python -m zipfile -e kit.zip .
  cd studiohand
  pip install cryptography
  python client/client.py pair ${origin} --name "YOUR NAME"

The Studiohand window on their PC then shows a code. Ask the person for it and run:

  python client/client.py pair --code THE-CODE
  python client/client.py doctor
  python client/client.py session start

Then read AGENTS.md: it has the rules and the commands. The key is kept in a private file
in your home folder: never print it, copy it into a chat or commit it.
`;

export class RelayBroker {
  constructor(state, env) {
    this.state = state;
    this.env = env;
    this.pending = new Map();          // id -> {resolve, timer, ws}
    this.started = Date.now();
    this.pairs = [];                   // times of the last pairing messages
    this.web = { since: 0, all: 0, from: new Map() };   // link requests in this minute
  }

  // a paired agent: "agent.<id>.<HMAC of the id with this broker's key>". Only for /cmd, never for /ws.
  async agentAllowed(req) {
    const m = /^agent\.([0-9a-f]{16})\.([0-9a-f]{64})$/.exec(req.headers.get("x-relay-auth") || "");
    if (!m || !this.env.AUTH_TOKEN) return false;
    const enc = new TextEncoder();
    const key = await crypto.subtle.importKey("raw", enc.encode(this.env.AUTH_TOKEN),
      { name: "HMAC", hash: "SHA-256" }, false, ["verify"]);
    const mac = new Uint8Array(m[2].match(/../g).map((h) => parseInt(h, 16)));
    return crypto.subtle.verify("HMAC", key, mac, enc.encode("agent:" + m[1]));
  }

  // send one message to a PC and wait for its answer
  ask(gw, message, timeoutMs) {
    const id = crypto.randomUUID();
    return new Promise((resolve) => {
      const timer = setTimeout(() => this.settle(id, JSON.stringify(
        { status: "error", error: `gateway did not respond in ${timeoutMs / 1000}s` })), timeoutMs);
      this.pending.set(id, { resolve, timer, ws: gw });
      try { gw.send(JSON.stringify({ id, ...message })); }
      catch (_) { this.settle(id, JSON.stringify({ status: "error", error: "gateway send failed" })); }
    });
  }

  authorized(req) {
    const tok = this.env.AUTH_TOKEN || "";
    return !!tok && req.headers.get("x-relay-auth") === tok;
  }

  open(tag) {
    return this.state.getWebSockets(tag).filter((s) => s.readyState === 1);
  }

  // gw named -> that PC only; none -> the primary PC, else the newest socket
  gateway(name) {
    const socks = name ? this.open("gw:" + name)
      : (this.open("primary").length ? this.open("primary") : this.open("gateway"));
    return socks.length ? socks[socks.length - 1] : null;   // newest open socket wins
  }

  gateways() {
    return this.open("gateway").map((s) => {
      const tags = this.state.getTags(s);
      const t = tags.find((x) => x.startsWith("gw:"));
      return { name: t ? t.slice(3) : "main", primary: tags.includes("primary") };
    });
  }

  settle(id, body) {
    const p = this.pending.get(id);
    if (!p) return;
    if (p.parts) body = p.parts.join("") + body;
    clearTimeout(p.timer);
    this.pending.delete(id);
    p.resolve(body);
  }

  failSocket(ws, reason) {             // only the requests sent to that PC
    for (const [id, p] of [...this.pending.entries()]) {
      if (p.ws === ws) this.settle(id, JSON.stringify({ status: "error", error: reason }));
    }
  }

  // strangers get few tries, also all together; a request with a token is checked by the PC
  tooMany(req) {
    const now = Date.now();
    if (now - this.web.since > 60000) this.web = { since: now, all: 0, from: new Map() };
    const known = req.headers.has("authorization");
    const from = (known ? "t " : "s ") + (req.headers.get("cf-connecting-ip") || "");
    const n = (this.web.from.get(from) || 0) + 1;
    this.web.from.set(from, n);
    if (!known) this.web.all += 1;
    return n > (known ? 600 : 60) || (!known && this.web.all > 600);
  }

  // one request of an app or a browser: to the PC and back
  async link(req, url) {
    if (url.protocol !== "https:" && !["127.0.0.1", "localhost"].includes(url.hostname)) return json({ error: "https only" }, 403);
    const socks = this.open("web");
    if (!socks.length) {
      return this.open("gateway").length ? json({ error: "not_found" }, 404)
        : json({ error: "temporarily_unavailable", error_description: "the PC is not connected: open Studiohand there" }, 503);
    }
    if (this.tooMany(req) || this.pending.size > WEB_WAITING) return json({ error: "slow_down" }, 429);
    const body = req.method === "POST" ? await req.text() : "";
    if (body.length > WEB_BODY) return json({ error: "too large" }, 413);
    const headers = {};
    for (const h of WEB_IN) if (req.headers.has(h)) headers[h] = req.headers.get(h);
    const reply = JSON.parse(await this.ask(socks[socks.length - 1], { web: {
      method: req.method, path: url.pathname, query: url.search.slice(1, 8000), headers, body } }, 90000));
    if (!Number.isInteger(reply.status)) return json({ error: "temporarily_unavailable" }, 503);
    return new Response([202, 204].includes(reply.status) ? null : reply.body, { status: reply.status, headers: reply.headers });
  }

  async fetch(req) {
    const url = new URL(req.url);

    if (url.pathname === "/health") {
      return json({
        ok: true, provider: "cloudflare", version: VERSION,
        gateway_connected: this.open("gateway").length > 0,
        gateways: this.gateways(),
        pending: this.pending.size,
        uptime_s: Math.floor((Date.now() - this.started) / 1000),
        auth_configured: !!this.env.AUTH_TOKEN,
      });
    }

    if (url.pathname === "/ws") {
      if (!this.authorized(req)) return new Response("forbidden", { status: 403 });
      if (req.headers.get("upgrade") !== "websocket") {
        return new Response("expected websocket upgrade", { status: 426 });
      }
      const name = (url.searchParams.get("gw") || "main").toLowerCase();
      if (!NAME_RE.test(name)) return new Response("bad gateway name", { status: 400 });
      const primary = (url.searchParams.get("primary") ?? "1") !== "0";
      for (const old of this.state.getWebSockets("gw:" + name)) {   // same PC reconnecting
        try { old.close(4001, "replaced by new gateway connection"); } catch (_) { /* */ }
      }
      const pair = new WebSocketPair();
      this.state.acceptWebSocket(pair[1], ["gateway", "gw:" + name, ...(primary ? ["primary"] : []),
        ...(url.searchParams.get("web") === "1" ? ["web"] : [])]);
      return new Response(null, { status: 101, webSocket: pair[0] });
    }

    // an agent nobody knows yet: the PC answers only while the person has pairing open
    if (url.pathname === "/pair" && req.method === "POST") {
      const now = Date.now();
      this.pairs = this.pairs.filter((t) => now - t < 60000);
      if (this.pairs.length >= 20) return json({ status: "error", error: "too many tries: wait a minute" }, 429);
      this.pairs.push(now);
      const size = parseInt(req.headers.get("content-length") || "0", 10);
      if (!size || size > 4096) return json({ status: "error", error: "not a valid pairing message" }, 413);
      const pair = await req.text();
      const gw = this.gateway("");
      if (!gw) return json({ status: "error", error: "the PC is not connected: ask the person to open Studiohand" }, 503);
      return new Response(await this.ask(gw, { pair }, 20000), { headers: { "content-type": "application/json" } });
    }

    if (url.pathname === "/cmd" && req.method === "POST") {
      if (!this.authorized(req) && !(await this.agentAllowed(req))) return new Response("forbidden", { status: 403 });
      const body = await req.text();
      const want = (url.searchParams.get("gw") || "").toLowerCase();
      const gw = this.gateway(want);
      if (!gw) {
        const online = this.gateways().map((g) => g.name).join(", ") || "none";
        return json({ status: "error",
          error: `gateway ${want ? `'${want}' ` : ""}offline (PCs online: ${online})` }, 503);
      }
      const t = parseInt(url.searchParams.get("timeout") || "240", 10) || 240;
      const timeoutMs = Math.min(Math.max(t, 5), 600) * 1000;
      const reply = await this.ask(gw, { body }, timeoutMs);
      return new Response(reply, { status: 200, headers: { "content-type": "application/json" } });
    }

    if (WEB.has(url.pathname)) return this.link(req, url);

    if (url.pathname === "/" && req.method === "GET") return new Response(steps(url.origin));
    return json({ ok: false, error: "not found" }, 404);
  }

  // ---- hibernation API handlers ----
  webSocketMessage(ws, message) {
    try {
      const text = typeof message === "string" ? message : new TextDecoder().decode(message);
      const m = JSON.parse(text);
      const p = this.pending.get(String(m.id));
      if (p && p.ws === ws && typeof m.part === "string") (p.parts ||= []).push(m.part);
      else this.settle(String(m.id), String(m.body));
    } catch (_) { /* ignore malformed frames */ }
  }

  webSocketClose(ws, code, reason) {
    try { ws.close(code, reason); } catch (_) { /* already closed */ }
    this.failSocket(ws, "gateway disconnected before responding");
  }

  webSocketError(ws) {
    this.failSocket(ws, "gateway connection error");
  }
}
