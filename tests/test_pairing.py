# SPDX-License-Identifier: GPL-3.0-or-later
"""Pairing through a fake broker: the real agent commands against the real service."""

import argparse
import contextlib
import http.server
import io
import json
import os
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT), str(ROOT / "gateway"), str(ROOT / "client")]
import client as cl  # noqa: E402
import relay_crypto as rc  # noqa: E402
import service  # noqa: E402


class Pairing(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        d = Path(self.dir.name)
        with mock.patch("probe.find_blenders", return_value=[]):
            (d / "pc").mkdir()
            (d / "pc/config.json").write_text(json.dumps({"workspace": str(d / "ws")}))
            self.s = service.Service(d / "pc")
        self.s._since = 0
        p = mock.patch("probe.find_blenders", return_value=[])
        p.start()
        self.addCleanup(p.stop)
        self.sent, test = [], self

        class Broker(http.server.BaseHTTPRequestHandler):
            def do_POST(self):
                body = self.rfile.read(int(self.headers["content-length"])).decode()
                if self.path.startswith("/pair"):
                    reply = json.dumps(test.s.pairing.handle(test.tamper(body)))
                else:
                    t = self.headers["x-relay-auth"]
                    ok = t == rc.agent_token(test.s.settings.data["relay_auth"], t.split(".")[1])
                    try:
                        reply = test.s.on_envelope(body, channel="cloud") if ok else None
                    except Exception as e:      # noqa: BLE001
                        reply = json.dumps({"status": "error", "error": type(e).__name__})
                test.sent += [body, reply or ""]
                self.send_response(200 if reply else 403)
                self.end_headers()
                self.wfile.write((reply or "").encode())

            def log_message(self, *a):
                pass
        srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Broker)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        self.url = f"http://127.0.0.1:{srv.server_port}"
        self.tamper = lambda body: body
        self.s.pairing.open()

    def agent(self, who, **kw):
        a = argparse.Namespace(url=None, name="An agent", code=None)
        vars(a).update(kw)
        out = io.StringIO()
        with mock.patch.dict(os.environ, {"STUDIOHAND_HOME": str(Path(self.dir.name) / who)}), \
                contextlib.redirect_stdout(out):
            cl.run_pair(a)
        return out.getvalue()

    def code(self):
        return self.s.pairing.state()["requests"][-1]["code"]

    def pair(self, who):
        self.agent(who, url=self.url, name=who)
        out = self.agent(who, code=self.code())
        return out, json.loads((Path(self.dir.name) / who / "agent.json").read_text())

    def ask(self, cfg):
        return cl.live_request(cfg, "project_list", {}, 10)

    def test_pair_then_work_and_remove_one(self):
        (out, a), (_, b) = self.pair("Claude"), self.pair("Codex")
        self.assertEqual([self.ask(a)["status"], self.ask(b)["status"]], ["ok", "ok"])
        self.assertNotEqual(a["e2e_key"], b["e2e_key"])
        with self.assertRaises(RuntimeError):       # one agent can't speak as another
            self.ask({**a, "agent": b["agent"]})
        self.s.remove_agent(a["agent"])
        with self.assertRaises(RuntimeError):
            self.ask(a)
        self.assertEqual(self.ask(b)["status"], "ok")
        d = self.s.settings.data
        for secret in (d["relay_auth"], d["e2e_key"]):
            self.assertNotIn(secret, json.dumps([a, b, self.sent, out]))
        for secret in (d["relay_auth"], d["e2e_key"], b["e2e_key"]):
            self.assertNotIn(secret, json.dumps(self.s.snapshot()))
        self.assertNotIn(a["e2e_key"], out + "".join(self.sent))
        with mock.patch.object(self.s, "start_local"), mock.patch.object(self.s, "start_broker"):
            self.s.new_keys()
        self.assertEqual(self.s.snapshot()["agents"], [])
        with self.assertRaises(RuntimeError):
            self.ask(b)

    def test_code_rules(self):
        self.agent("x", url=self.url)
        code = self.code()
        waiting = (Path(self.dir.name) / "x/pairing.json").read_text()
        self.assertIn("ok", self.agent("x", code=code.replace("-", "").lower()))
        (Path(self.dir.name) / "x/pairing.json").write_text(waiting)
        with self.assertRaisesRegex(SystemExit, "has ended"):       # once
            self.agent("x", code=code)
        self.agent("y", url=self.url)
        code = self.code()
        for _ in range(3):
            with self.assertRaisesRegex(SystemExit, "wrong code"):
                self.agent("y", code="AAAA-AAAA-AAAA")
        with self.assertRaisesRegex(SystemExit, "has ended"):
            self.agent("y", code=code)

    def test_broker_that_swaps_the_keys_cannot_finish(self):
        evil = rc.pair_keys()

        def swap(body):
            m = json.loads(body)
            return json.dumps({**m, "pub": evil[1]} if m["op"] == "start" else m)
        self.tamper = swap
        self.agent("x", url=self.url)
        with self.assertRaisesRegex(SystemExit, "wrong code"):
            self.agent("x", code=self.code())
        self.assertEqual(self.s.settings.data["agents"], [])

    def test_strangers(self):
        for body in ("", "[]", "{}", '{"op":"start"}', '{"op":"start","pub":"AAAA"}', '{"op":"finish","id":[]}',
                     json.dumps({"op": "start", "pub": "A" * 43 + "="})):       # the last one: an all-zero key
            self.assertEqual(self.s.pairing.handle(body)["status"], "error", body)
        start = json.dumps({"op": "start", "name": "‮evil\n" + "x" * 99, "pub": rc.pair_keys()[1]})
        self.assertEqual([self.s.pairing.handle(start)["status"] for _ in range(4)], ["ok"] * 3 + ["error"])
        self.assertEqual(self.s.pairing.state()["requests"][0]["name"], "evil" + "x" * 36)
        self.s.pairing.close()
        with self.assertRaisesRegex(SystemExit, "closed"):
            self.agent("x", url=self.url)


if __name__ == "__main__":
    unittest.main()
