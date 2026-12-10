# SPDX-License-Identifier: GPL-3.0-or-later
"""client.py behaviour that doesn't need a network — offline."""
import base64
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "client"))
import client  # noqa: E402


class Frames(unittest.TestCase):
    def test_parse(self):
        self.assertEqual(client._parse_frames("1,20,40"), [1, 20, 40])
        self.assertEqual(client._parse_frames("1-75:15"), [1, 16, 31, 46, 61, 75])
        self.assertEqual(client._parse_frames("5, 1-3"), [1, 2, 3, 5])
        self.assertEqual(client._parse_frames(None), [])

    def test_file_keys(self):
        d = Path(tempfile.mkdtemp())
        a, b = d / "x_sheet.png", d / "x_f0001.png"
        a.write_bytes(b"p"); b.write_bytes(b"p")
        r = {"screenshots_local": [str(b), str(a)]}
        client._add_file_keys(r)
        self.assertEqual(r["file"], str(a))
        self.assertEqual(len(r["files"]), 2)
        r2 = {"screenshot_local": str(b)}
        client._add_file_keys(r2)
        self.assertEqual(r2["file"], str(b))
        r3 = {"screenshot_local": str(d / "missing.png")}
        client._add_file_keys(r3)
        self.assertNotIn("file", r3, "never point at a file that was not written")


class Parser(unittest.TestCase):
    def test_new_commands_parse(self):
        import subprocess
        for argv in (["session", "-h"], ["project", "-h"], ["exec", "-h"]):
            r = subprocess.run([sys.executable, str(ROOT / "client" / "client.py"), *argv],
                               capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stderr)
        r = subprocess.run([sys.executable, str(ROOT / "client" / "client.py"), "project", "-h"],
                           capture_output=True, text=True)
        for word in ("rerun", "note", "status", "--dry-run"):
            self.assertIn(word, r.stdout)

    def test_v6_commands_parse(self):
        import subprocess
        cl = str(ROOT / "client" / "client.py")
        for argv in (["status", "-h"], ["ls", "-h"], ["shot", "-h"]):
            r = subprocess.run([sys.executable, cl, *argv], capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stderr)
        r = subprocess.run([sys.executable, cl, "shot", "-h"], capture_output=True, text=True)
        for word in ("--frames", "--frame", "--camera", "--scale", "--samples", "--each",
                     "sequencer", "graph"):
            self.assertIn(word, r.stdout)


class ProjectFlagPosition(unittest.TestCase):
    def parse(self, argv):
        import argparse
        seen = {}
        orig = client.run
        client.run = lambda a: seen.setdefault("args", a)
        old_argv = sys.argv
        sys.argv = ["client.py", *argv]
        try:
            client.main()
        finally:
            client.run, sys.argv = orig, old_argv
        return seen["args"]

    def test_project_before_or_after_command(self):
        self.assertEqual(self.parse(["--project", "desk", "ping"]).project, "desk")
        self.assertEqual(self.parse(["ping", "--project", "desk"]).project, "desk")
        self.assertFalse(hasattr(self.parse(["ping"]), "project"))


class Sandbox(unittest.TestCase):
    """An agent whose commands may not use the network hears that, quickly; a closed app stays a closed app."""
    cfg = {"local_url": "http://127.0.0.1:9", "live_url": None, "relay_auth": "a", "e2e_key": "b"}

    def run_with(self, error, **cfg):
        with mock.patch("socket.create_connection", side_effect=error):
            return client.execute({**self.cfg, **cfg}, "status", {}, "default", 5)

    def test_blocked_or_closed(self):
        for error in (TimeoutError("timed out"), PermissionError(13, "not permitted")):
            r = self.run_with(error)
            self.assertTrue(r.get("sandbox"), error)
            self.assertIn("Connect an agent", r["error"])
        r = self.run_with(ConnectionRefusedError("refused"))
        self.assertNotIn("sandbox", r)
        self.assertIn("Is the app open", r["error"])

    def test_settings_that_may_not_be_read(self):
        with mock.patch("os.listdir", side_effect=PermissionError(13, "denied")), mock.patch.dict(os.environ):
            for k in ("STUDIOHAND_URL", "STUDIOHAND_AUTH", "STUDIOHAND_KEY", "STUDIOHAND_CONFIG"):
                os.environ.pop(k, None)
            with self.assertRaisesRegex(SystemExit, "outside"):
                client.load_config()

    def test_the_cloud_still_gets_its_chance(self):
        with mock.patch.object(client, "_post", return_value={"status": "ok"}) as post:
            r = self.run_with(TimeoutError("timed out"), live_url="https://broker.example")
        self.assertEqual((r["status"], r["channel"], post.call_count), ("ok", "cloud", 1))


class ClientV9(unittest.TestCase):
    """put/get, live-only rule, token-optional config, new command parsers."""

    def test_new_commands_parse(self):
        import subprocess
        cl = str(ROOT / "client" / "client.py")
        for argv in (["put", "-h"], ["get", "-h"], ["audio", "-h"], ["mixdown", "-h"],
                     ["strips", "-h"], ["doctor", "-h"], ["save", "-h"],
                     ["update-addon", "-h"]):
            r = subprocess.run([sys.executable, cl, *argv], capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, (argv, r.stderr))
        r = subprocess.run([sys.executable, cl, "save", "-h"], capture_output=True, text=True)
        self.assertIn("--beside", r.stdout)


    def test_remote_target(self):
        self.assertEqual(client._remote_target("//Audio/", "a.mp3"), "//Audio/a.mp3")
        self.assertEqual(client._remote_target("//Audio/x.mp3", "a.mp3"), "//Audio/x.mp3")


    def test_put_get_roundtrip_through_gateway(self):
        """Client chunking + gateway put/get, wired back to back (no network)."""
        import importlib.util
        spec = importlib.util.spec_from_file_location("gw_rt", str(ROOT / "gateway" / "gateway.py"))
        gw = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(gw)
        tmp = Path(tempfile.mkdtemp())
        blend = tmp / "proj"
        blend.mkdir()
        gcfg = {**gw.DEFAULTS, "project_root": str(tmp / "root"),
                "allow_tiers": ["A", "B", "C"]}
        gw.call_addon = lambda h, p, payload, t: {"status": "ok", "data": {"_session": {
            "file": str(blend / "Edit.blend")}}}

        def fake_live(cfg, ctype, payload, timeout, project="default", pc=None):
            resp, _ = gw.handle(gcfg, {"type": ctype, "project": project, "payload": payload}, "x")
            resp["channel"] = "live"
            return resp
        src = tmp / "local.mp3"
        data = os.urandom(10_000)
        src.write_bytes(data)
        orig = (client.live_request, client.CHUNK_BYTES)
        client.live_request, client.CHUNK_BYTES = fake_live, 3000
        cfg = {"branch": "main", "live_url": "https://r", "relay_auth": "A", "e2e_key": "K"}
        out = tmp / "back.mp3"
        try:
            import argparse
            a = argparse.Namespace(command="put", local=str(src), dest="//Audio/", name=None,
                                   overwrite=False, timeout=10)
            with self.assertRaises(SystemExit) as e:
                client.run_transfer(cfg, a, "p")
            self.assertEqual(e.exception.code, 0)
            self.assertEqual((blend / "Audio" / "local.mp3").read_bytes(), data)
            a = argparse.Namespace(command="get", remote="//Audio/local.mp3", out=str(out),
                                   timeout=10)
            with self.assertRaises(SystemExit) as e:
                client.run_transfer(cfg, a, "p")
            self.assertEqual(e.exception.code, 0)
            self.assertEqual(out.read_bytes(), data)
        finally:
            client.live_request, client.CHUNK_BYTES = orig


class ParseRange(unittest.TestCase):
    def test_range(self):
        self.assertEqual(client._parse_range("70-95"), (70, 95, 1))
        self.assertEqual(client._parse_range(" 1 - 90 : 3 "), (1, 90, 3))
        self.assertIsNone(client._parse_range(None))
        with self.assertRaises(SystemExit):
            client._parse_range("70,80")


class EditorLayoutFlow(unittest.TestCase):
    """shot --mode editor: maximise in steps, capture, always restore."""

    def setUp(self):
        self.sent = []
        self.screen = {"max": "PROPERTIES"}      # the user's own Ctrl+Space view

        def fake_execute(cfg, ctype, payload, project, timeout, args=None):
            self.sent.append(payload.get("layout") or "shot")
            lay = payload.get("layout")
            if lay == "maximize":
                if self.screen["max"] == "NODE":
                    return {"status": "ok", "result": {"state": "ready", "did": "ready"}}
                self.screen["max"] = None if self.screen["max"] else "NODE"
                return {"status": "ok", "result": {"state": "step", "did": "x"}}
            if lay == "restore":
                if self.screen["max"] == "NODE":
                    self.screen["max"] = None
                    return {"status": "ok", "result": {"state": "step", "did": "x"}}
                if self.screen["max"] is None:
                    self.screen["max"] = "PROPERTIES"
                    return {"status": "ok", "result": {"state": "step", "did": "x"}}
                return {"status": "ok", "result": {"state": "done", "did": "done"}}
            if self.screen["max"] != "NODE":
                return {"status": "error", "error": "needs_layout: no geonodes editor on screen"}
            if self.fail_shot:
                raise RuntimeError("capture failed")
            return {"status": "ok", "result": {}}
        self.fail_shot = False
        self._exec, client.execute = client.execute, fake_execute
        self._sleep, client.time.sleep = client.time.sleep, lambda s: None

    def tearDown(self):
        client.execute = self._exec
        client.time.sleep = self._sleep

    def args(self, **kw):
        import argparse
        return argparse.Namespace(maximize=kw.get("maximize", False))

    def test_needs_layout_triggers_the_steps_and_restores_the_users_view(self):
        resp = client._shot_editor({}, {"mode": "editor", "editor": "geonodes", "open": True},
                                   "p", 60, self.args())
        self.assertEqual(resp["status"], "ok")
        self.assertEqual(self.screen["max"], "PROPERTIES")     # user's view is back
        self.assertEqual(resp["layout"]["restore_status"], "ok")
        self.assertEqual(self.sent[0], "shot")                  # tried in place first

    def test_tiles_maximise_without_trying_in_place(self):
        client._shot_editor({}, {"mode": "editor", "editor": "geonodes", "tiles": True},
                            "p", 60, self.args())
        self.assertEqual(self.sent[0], "maximize")
        self.assertEqual(self.screen["max"], "PROPERTIES")

    def test_restore_runs_even_when_the_capture_fails(self):
        self.fail_shot = True
        with self.assertRaises(RuntimeError):
            client._shot_editor({}, {"mode": "editor", "editor": "geonodes"},
                                "p", 60, self.args(maximize=True))
        self.assertEqual(self.screen["max"], "PROPERTIES")

    def test_no_open_is_respected(self):
        resp = client._shot_editor({}, {"mode": "editor", "editor": "geonodes", "open": False},
                                   "p", 60, self.args())
        self.assertEqual(resp["status"], "error")
        self.assertEqual(self.sent, ["shot"])


if __name__ == "__main__":
    unittest.main()
