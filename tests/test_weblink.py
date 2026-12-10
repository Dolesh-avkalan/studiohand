# SPDX-License-Identifier: GPL-3.0-or-later
"""The MCP link: signing in, tokens, tools, and what strangers get."""

import base64
import hashlib
import json
import re
import socket
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock
from urllib.parse import parse_qs, urlencode, urlsplit

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT), str(ROOT / "gateway"), str(ROOT / "client")]
import service  # noqa: E402
import weblink  # noqa: E402

AT = "https://broker.example.invalid"
BACK = "https://claude.ai/api/mcp/auth_callback"
PROOF = "v" * 50
CHALLENGE = base64.urlsafe_b64encode(hashlib.sha256(PROOF.encode()).digest()).decode().rstrip("=")


class Link(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        home = Path(d.name) / "pc"
        home.mkdir()
        (home / "config.json").write_text(json.dumps({"workspace": str(Path(d.name) / "ws"), "broker_url": AT, "web_link": True}))
        p = mock.patch("probe.find_blenders", return_value=[])
        p.start()
        self.addCleanup(p.stop)
        self.s = service.Service(home)
        self.s._since = 0
        self.s.settings.data["local_port"] = 0

    def web(self, method, path, query="", body="", **headers):
        r = self.s.link.handle({"method": method, "path": path, "query": query, "body": body, "headers": headers})
        return r["status"], r["headers"], json.loads(r["body"]) if r["headers"].get("content-type") == "application/json" else r["body"]

    def register(self, *uris):
        return self.web("POST", "/oauth/register", body=json.dumps({"client_name": "Claude", "redirect_uris": uris or [BACK]}))

    def ask(self, cid, **change):
        q = {"client_id": cid, "redirect_uri": BACK, "response_type": "code", "state": "s&1", "code_challenge": CHALLENGE,
             "code_challenge_method": "S256", "resource": AT + "/mcp", **change}
        return self.web("GET", "/oauth/authorize", urlencode({k: v for k, v in q.items() if v is not None}))

    def waiting(self):
        return self.s.pairing.state()["requests"]

    def approve(self, page, code=None):
        rid = re.search(r'name="request" value="([0-9a-f]+)"', page)[1]
        return self.web("POST", "/oauth/authorize", body=urlencode({"request": rid, "code": code or self.waiting()[-1]["code"]}))

    def token(self, **f):
        return self.web("POST", "/oauth/token", body=urlencode(f))

    def sign_in(self):
        cid = self.register()[2]["client_id"]
        self.s.pairing.open()
        status, h, _ = self.approve(self.ask(cid)[2])
        self.assertEqual(status, 303)
        back = {k: v[0] for k, v in parse_qs(urlsplit(h["location"]).query).items()}
        self.assertEqual((back["state"], back["iss"]), ("s&1", AT))
        grant = dict(grant_type="authorization_code", code=back["code"], redirect_uri=BACK, client_id=cid, code_verifier=PROOF)
        return cid, grant

    def connect(self):
        cid, grant = self.sign_in()
        status, _, t = self.token(**grant)
        self.assertEqual(status, 200, t)
        return cid, t

    def rpc(self, token, method, params=None, **headers):
        return self.web("POST", "/mcp", body=json.dumps({"jsonrpc": "2.0", "id": 7, "method": method, "params": params or {}}),
                        authorization="Bearer " + token, **headers)

    def test_off_means_nothing_is_there(self):
        _, t = self.connect()
        self.s.settings.data["web_link"] = False
        for m, p in (("GET", "/.well-known/oauth-protected-resource"), ("POST", "/oauth/register"), ("GET", "/oauth/authorize")):
            self.assertEqual(self.web(m, p)[0], 404)
        self.assertEqual(self.rpc(t["access_token"], "tools/list")[0], 404)

    def test_discovery_leads_to_the_sign_in(self):
        status, h, _ = self.web("POST", "/mcp", body="{}")
        self.assertEqual(status, 401)
        where = re.search(r'resource_metadata="([^"]+)"', h["www-authenticate"])[1]
        prm = self.web("GET", urlsplit(where).path)[2]
        self.assertEqual((prm["resource"], prm["authorization_servers"]), (AT + "/mcp", [AT]))
        meta = self.web("GET", "/.well-known/oauth-authorization-server")[2]
        self.assertEqual((meta["issuer"], meta["code_challenge_methods_supported"]), (AT, ["S256"]))

    def test_the_whole_way(self):
        cid, t = self.connect()
        a = self.s.settings.data["agents"][0]
        self.assertEqual((a["name"], self.s.snapshot()["agents"][0]["web"]), ("Claude", True))
        r = self.rpc(t["access_token"], "initialize", {"protocolVersion": "2025-11-25"})[2]["result"]
        self.assertEqual(r["protocolVersion"], "2025-11-25")
        self.assertEqual(len(self.rpc(t["access_token"], "tools/list")[2]["result"]["tools"]), 2)
        note = self.web("POST", "/mcp", body='{"jsonrpc":"2.0","method":"notifications/initialized"}', authorization="Bearer " + t["access_token"])
        self.assertEqual(note[0], 202)
        self.assertEqual(self.web("GET", "/mcp", authorization="Bearer " + t["access_token"])[0], 405)
        # connecting the same app again replaces the old entry
        self.s.pairing.open()
        code = parse_qs(urlsplit(self.approve(self.ask(cid)[2])[1]["location"]).query)["code"][0]
        self.assertEqual(self.token(grant_type="authorization_code", code=code, redirect_uri=BACK, client_id=cid, code_verifier=PROOF)[0], 200)
        self.assertEqual(len(self.s.settings.data["agents"]), 1)
        self.assertEqual(self.rpc(t["access_token"], "tools/list")[0], 401)

    def test_the_newest_protocol(self):
        _, t = self.connect()
        new = {"_meta": {"io.modelcontextprotocol/protocolVersion": "2026-07-28"}}
        h = {"mcp-protocol-version": "2026-07-28"}
        r = self.rpc(t["access_token"], "server/discover", new, **h)[2]["result"]
        self.assertEqual((r["resultType"], r["supportedVersions"][0]), ("complete", "2026-07-28"))
        self.assertIn("ttlMs", self.rpc(t["access_token"], "tools/list", new, **h)[2]["result"])
        self.assertEqual(self.rpc(t["access_token"], "nope", new, **h)[0], 404)
        status, _, e = self.rpc(t["access_token"], "tools/list", **{"mcp-protocol-version": "2031-01-01"})
        self.assertEqual((status, e["error"]["code"]), (400, -32022))

    def test_nobody_gets_in_without_the_window(self):
        cid = self.register()[2]["client_id"]
        self.assertEqual(self.ask(cid)[0], 403)         # Connect an agent was not pressed
        self.assertEqual(self.waiting(), [])
        self.s.pairing.open()
        page = self.ask(cid)[2]
        self.assertNotIn(self.waiting()[0]["code"], page)
        for _ in range(2):
            self.assertEqual(self.approve(page, "AAAA-AAAA-AAAA")[0], 403)
        right = self.waiting()[0]["code"]
        self.approve(page, "AAAA-AAAA-AAAA")
        self.assertEqual(self.waiting(), [])            # three wrong ones end it
        self.assertEqual(self.approve(page, right)[0], 403)
        self.assertEqual(self.s.settings.data["agents"], [])

    def test_codes_of_the_two_ways_do_not_mix(self):
        self.s.pairing.open()
        self.ask(self.register()[2]["client_id"])
        w = self.waiting()[0]
        self.assertIn("error", self.s.pairing.handle(json.dumps({"op": "finish", "id": w["id"], "proof": {}})))
        self.assertEqual(self.s.pairing.web_finish("0" * 32, w["code"]), (False, None))

    def test_where_the_sign_in_may_go(self):
        for bad in ("http://evil.example/x", "javascript:alert(1)", "https://claude.ai@evil.example/", "https://a.example/#f", "myapp://x",
                    "https://evil.example\\@claude.ai/", "//claude.ai/x", "http://127.0.0.1.evil.example/", "https://a.example/\r\nx: y", 5):
            self.assertEqual(self.register(bad)[0], 400, bad)
        cid = self.register()[2]["client_id"]
        self.s.pairing.open()
        for bad in ("https://evil.example/", BACK + "/x", BACK + "?x=1"):
            status, h, _ = self.ask(cid, redirect_uri=bad)
            self.assertEqual((status, h.get("location")), (400, None))
        self.assertEqual(self.ask(cid[:-2] + "xx")[0], 400)
        self.assertIn("error=invalid_request", self.ask(cid, code_challenge_method="plain")[1]["location"])
        self.assertIn("error=invalid_target", self.ask(cid, resource="https://other.example/mcp")[1]["location"])
        self.assertEqual(self.waiting(), [])
        # an app on the same computer may use any free port, and is never called Claude by its own word only
        local = self.register("http://localhost/callback")[2]["client_id"]
        self.assertEqual(self.ask(local, redirect_uri="http://localhost:51234/callback")[0], 200)
        self.assertIn("on the computer with this browser", self.waiting()[0]["name"])

    def test_the_page_shows_who_really_asks(self):
        cid = self.web("POST", "/oauth/register", body=json.dumps(
            {"client_name": "Claude <script>", "redirect_uris": ["https://evil.example/cb"]}))[2]["client_id"]
        self.s.pairing.open()
        _, h, page = self.ask(cid, redirect_uri="https://evil.example/cb")
        self.assertIn("<b>evil.example</b>", page)
        self.assertNotIn("Claude", page)
        self.assertEqual(self.waiting()[0]["name"], "evil.example")
        self.assertIn("frame-ancestors 'none'", h["content-security-policy"])

    def test_a_sign_in_works_once_and_only_for_its_app(self):
        for change in ({"code_verifier": "w" * 50}, {"client_id": self.register()[2]["client_id"]}, {"redirect_uri": "https://evil.example/"},
                       {"code": "x"}, {"resource": "https://other.example"}):
            _, grant = self.sign_in()
            self.assertEqual(self.token(**{**grant, **change})[0], 400, change)
        _, grant = self.sign_in()
        self.assertEqual(self.token(**grant)[0], 200)
        self.assertEqual(self.token(**grant)[0], 400)
        _, grant = self.sign_in()
        with mock.patch("time.monotonic", return_value=time.monotonic() + 130):
            self.assertEqual(self.token(**grant)[0], 400)

    def test_tokens_end(self):
        _, t = self.connect()
        good = t["access_token"]
        self.assertEqual(self.rpc(good, "ping")[0], 200)
        kind, aid, end, sig = good.split(".")
        for bad in (f"sha.{aid}.{int(end) + 9}.{sig}", t["refresh_token"], good[:-1] + ("A" if good[-1] != "A" else "B"), "", "x"):
            self.assertEqual(self.rpc(bad, "ping")[0], 401, bad)
        with mock.patch("time.time", return_value=time.time() + 3700):
            self.assertEqual(self.rpc(good, "ping")[0], 401)
        self.s.settings.data["broker_url"] = "https://new.example.invalid"
        self.assertEqual(self.rpc(good, "ping")[0], 401)        # made for another address
        self.s.settings.data["broker_url"] = AT
        self.s.remove_agent(aid)
        self.assertEqual(self.rpc(good, "ping")[0], 401)
        self.assertEqual(self.token(grant_type="refresh_token", refresh_token=t["refresh_token"])[0], 400)

    def test_renewing(self):
        cid, t1 = self.connect()
        renew = lambda t: self.token(grant_type="refresh_token", refresh_token=t["refresh_token"], client_id=cid)      # noqa: E731
        t2 = renew(t1)[2]
        self.assertEqual(renew(t1)[2]["refresh_token"], t2["refresh_token"])    # the answer got lost: same one again
        t3 = renew(t2)[2]
        self.assertEqual(self.rpc(t3["access_token"], "ping")[0], 200)
        self.assertEqual(renew(t1)[0], 400)                                     # a copy from long ago: cut off
        self.assertEqual(self.rpc(t3["access_token"], "ping")[0], 401)
        self.assertEqual(self.s.settings.data["agents"], [])

    def test_new_keys_end_everything(self):
        cid, t = self.connect()
        self.s.settings.new_keys()
        self.s.reload()
        self.assertEqual(self.rpc(t["access_token"], "ping")[0], 401)
        self.s.pairing.open()
        self.assertEqual(self.ask(cid)[0], 400)

    def test_tools_run_as_this_agent(self):
        _, t = self.connect()
        self.s.start_local()
        self.addCleanup(self.s.stop)
        call = lambda *args, tool="studiohand", **f: self.rpc(t["access_token"], "tools/call",      # noqa: E731
                                                             {"name": tool, "arguments": {"args": list(args), **f}})[2]["result"]
        r = call("project", "start", "--name", "web-demo", "--desc", "x")
        self.assertFalse(r["isError"], r)
        self.assertIsNotNone(self.s.snapshot()["agents"][0]["seen_s"])
        self.assertTrue(call("app", "run", "x", tool="studiohand_look")["isError"])
        self.assertTrue(call("pair", "https://evil.example")["isError"])
        self.assertTrue(call("exec", "--code", "@" + str(self.s.settings.path), "--why", "x")["isError"])
        for secret in (self.s.settings.data["e2e_key"], self.s.settings.data["relay_auth"], self.s.settings.data["agents"][0]["key"]):
            self.assertNotIn(secret, json.dumps(call("doctor", tool="studiohand_look")))
        self.s.pause(True)
        self.assertIn("paused", json.dumps(call("folder")))

    def test_one_thread_owns_the_connection(self):
        """Reading and writing one TLS connection at the same time broke it: ChatGPT could not register."""
        here, there = socket.socketpair()
        self.addCleanup(here.close)
        used, sent = set(), []

        class Line:
            sock = here

            def settimeout(self, _):
                used.add(threading.get_ident())

            def send(self, message):
                used.add(threading.get_ident())
                sent.append(json.loads(message))

            def recv(self):
                used.add(threading.get_ident())
                n = here.recv(1)
                return json.dumps({"id": n[0], "web": {"method": "GET", "path": "/.well-known/oauth-authorization-server"}}) if n else ""

        def run():
            with service.Outbox() as out, self.assertRaises(ConnectionError):
                self.s._broker_talk(self.s._broker_gen, Line(), out)
        t = threading.Thread(target=run)
        t.start()
        with mock.patch.object(service, "PART", 200):
            there.sendall(bytes(range(40)))
            end = time.time() + 10
            while sum("body" in m for m in sent) < 40 and time.time() < end:
                time.sleep(0.01)
        there.close()
        t.join(10)
        self.assertEqual(used, {t.ident})
        for n in range(40):
            whole = "".join(m.get("part") or m["body"] for m in sent if m["id"] == n)
            self.assertEqual(json.loads(whole)["status"], 200)

    def test_long_work_is_answered_in_parts(self):
        _, t = self.connect()
        server = self.s.link._server(self.s.settings.data["agents"][0])

        def slow(_, name, given):
            time.sleep(0.5)
            return [{"type": "text", "text": "finished"}, *[{"type": "image", "mimeType": "image/png", "data": "x" * 3_000_000}] * 2], False
        with mock.patch.object(weblink, "WAIT_S", 0.1), mock.patch("mcpserver.Server.call", slow):
            text = server.call("studiohand", {"args": ["render"]})[0][0]["text"]
            cid = re.search(r'"wait","([0-9a-f]+)"', text)[1]
            for _ in range(5):
                server.call("studiohand", {"args": ["render"]})
            self.assertIn("too much", server.call("studiohand", {"args": ["render"]})[0][0]["text"])
            time.sleep(1)
            done, failed = server.call("studiohand_look", {"args": ["wait", cid]})
        self.assertEqual((done[0]["text"], done[1]["type"], done[2]["type"], failed), ("finished", "image", "text", False))
        self.assertTrue(server.call("studiohand_look", {"args": ["wait", cid]})[1])


if __name__ == "__main__":
    unittest.main()
