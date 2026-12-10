# SPDX-License-Identifier: GPL-3.0-or-later
"""Turn on remote access, with a stand-in for Cloudflare's tool: nothing leaves this PC."""

import json
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import sys
ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT), str(ROOT / "gateway")]
import remote  # noqa: E402

URL = "https://studiohand-broker.someone.workers" + ".dev"     # made up


class Turn(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.data = {"broker_url": "", "relay_auth": "SECRET-KEY"}
        self.s = SimpleNamespace(broker={"state": "off"}, opened=0,
                                 settings=SimpleNamespace(home=Path(d.name), data=self.data, save=lambda: None),
                                 pairing=SimpleNamespace(open=lambda: setattr(self.s, "opened", 1)))

        def set_setting(key, value):
            self.data[key] = value
            self.s.broker["state"] = "online"
        self.s.set_setting = set_setting
        self.calls, self.signed_in = [], True
        self.accounts = [{"id": "a1", "name": "Me"}]
        self.deploy = (0, f"Deployed\n  {URL}\n", "")
        self.health = {"auth_configured": False}
        self.r = remote.Remote(self.s)
        self.r._tools = lambda i: "Ready"
        self.r._wrangler = self.wrangler
        self.r._health = lambda: self.health
        for p in (mock.patch.object(remote.shutil, "copy2"), mock.patch.object(remote.shutil, "copytree")):
            p.start()
            self.addCleanup(p.stop)

    def wrangler(self, *args, stdin="", timeout=0, env=None):
        self.calls.append((args, stdin, env))
        if args[0] == "whoami":
            return (0, json.dumps({"loggedIn": True, "accounts": self.accounts}), "") if self.signed_in else (1, "", "")
        if args[0] == "login":
            self.signed_in = True
        return self.deploy if args[0] == "deploy" else (0, "", "")

    def go(self, answer=None):
        self.r.start()
        end = time.time() + 10
        while self.r.state()["running"] and time.time() < end:
            if self.r.question and answer:
                self.r.answer(answer)
            time.sleep(0.02)
        self.assertFalse(self.r.state()["running"])
        return [x["state"] for x in self.r.state()["steps"]]

    def test_first_time(self):
        self.signed_in = False
        self.assertEqual(self.go(), ["done"] * 4)
        self.assertEqual((self.data["broker_url"], self.s.opened), (URL, 1))
        self.assertEqual([c[0][0] for c in self.calls], ["whoami", "login", "whoami", "deploy", "secret"])
        self.assertEqual(self.calls[-1][1], "SECRET-KEY")                       # through stdin only
        self.assertNotIn("SECRET-KEY", json.dumps([c[0] for c in self.calls] + [self.r.state()]))

    def test_another_pc_uses_the_account(self):
        self.health = {"auth_configured": True}
        self.assertEqual(self.go("no")[3], "skipped")
        self.assertEqual(self.data["broker_url"], "")
        self.assertNotIn("secret", [c[0][0] for c in self.calls])
        self.assertEqual(self.go("yes"), ["done"] * 4)
        self.assertEqual(self.go(), ["done"] * 4)       # an update of the own broker asks nothing

    def test_choose_the_account(self):
        self.accounts.append({"id": "a2", "name": "Studio"})
        self.assertEqual(self.go("a2"), ["done"] * 4)
        self.assertEqual(self.calls[-1][2], {"CLOUDFLARE_ACCOUNT_ID": "a2"})

    def test_failures_say_what_to_do(self):
        self.deploy = (1, "", "X [ERROR] You need to register a workers.dev subdomain before publishing")
        self.assertEqual(self.go(), ["done", "done", "failed", "todo"])
        step = self.r.state()["steps"][2]
        self.assertIn("pick a name", step["note"])
        self.assertTrue(remote.PAGES[step["page"]].startswith("https://dash.cloudflare.com/"))
        self.deploy = (1, "", "X [ERROR] Please verify your email [code: 10034]")
        self.go()
        self.assertEqual(self.r.state()["steps"][2]["page"], "dashboard")
        self.deploy = (1, "", "\x1b[31mX [ERROR] No space left\x1b[0m\nLogs were written to x")
        self.go()
        self.assertIn("No space left", self.r.state()["steps"][2]["note"])
        self.assertEqual(self.data["broker_url"], "")

    def test_files_that_ship(self):
        self.assertGreater(remote.VERSION, 5)
        lock = json.loads((remote.BROKER / "tools/package-lock.json").read_text(encoding="utf-8"))
        for name, p in lock["packages"].items():
            if name:
                self.assertTrue(p["resolved"].startswith("https://registry.npmjs.org/") and p["integrity"], name)


if __name__ == "__main__":
    unittest.main()
