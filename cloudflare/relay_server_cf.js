// SPDX-License-Identifier: GPL-3.0-or-later
// Studiohand's broker: Cloudflare Workers + one Durable Object. Optional: it lets an agent on
// another computer reach this PC without opening a port.
//
//   PC     a WebSocket to /ws?gw=NAME&primary=0|1          (header x-relay-auth)
//   agent  POST /cmd?timeout=N[&gw=NAME], body = encrypted message; the answer is the PC's
//          encrypted reply
//   anyone GET /health
// On the socket: {"id": "...", "body": "<encrypted message>"}
//
// Every request goes to ONE object, so both sides meet in the same memory: no database. The
// socket hibernates, so an idle PC costs nothing. Messages stay AES-GCM ciphertext: this server
// can't read or change them.
//
// Several PCs connect by name; /cmd without a name goes to the primary PC. Each PC checks the
// target again inside the encrypted message, so a wrong route can't run anything.

const VERSION = 4;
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

export class RelayBroker {
  constructor(state, env) {
    this.state = state;
    this.env = env;
    this.pending = new Map();          // id -> {resolve, timer, ws}
    this.started = Date.now();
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
    clearTimeout(p.timer);
    this.pending.delete(id);
    p.resolve(body);
  }

  failSocket(ws, reason) {             // only the requests sent to that PC
    for (const [id, p] of [...this.pending.entries()]) {
      if (p.ws === ws) this.settle(id, JSON.stringify({ status: "error", error: reason }));
    }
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
      this.state.acceptWebSocket(pair[1], ["gateway", "gw:" + name, ...(primary ? ["primary"] : [])]);
      return new Response(null, { status: 101, webSocket: pair[0] });
    }

    if (url.pathname === "/cmd" && req.method === "POST") {
      if (!this.authorized(req)) return new Response("forbidden", { status: 403 });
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
      const id = crypto.randomUUID();
      const reply = await new Promise((resolve) => {
        const timer = setTimeout(() => this.settle(id, JSON.stringify(
          { status: "error", error: `gateway did not respond in ${timeoutMs / 1000}s` })), timeoutMs);
        this.pending.set(id, { resolve, timer, ws: gw });
        try { gw.send(JSON.stringify({ id, body })); }
        catch (_) { this.settle(id, JSON.stringify({ status: "error", error: "gateway send failed" })); }
      });
      return new Response(reply, { status: 200, headers: { "content-type": "application/json" } });
    }

    return json({ ok: true, note: "Studiohand broker", version: VERSION });
  }

  // ---- hibernation API handlers ----
  webSocketMessage(ws, message) {
    try {
      const text = typeof message === "string" ? message : new TextDecoder().decode(message);
      const m = JSON.parse(text);
      this.settle(String(m.id), String(m.body));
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
