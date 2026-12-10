# SPDX-License-Identifier: GPL-3.0-or-later
"""Gateway 9.10 `app`: open / close / list programs from the config — offline,
with a stand-in program (a tiny script), so nothing real is opened."""
import importlib.util
import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location("gw910", str(ROOT / "gateway" / "gateway.py"))
gw = importlib.util.module_from_spec(spec)
spec.loader.exec_module(gw)
sys.path.insert(0, str(ROOT / "client"))
import client as cl  # noqa: E402


class Apps(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.managed = self.tmp / "managed"
        self.record = self.tmp / "record.json"
        exe = self.tmp / "fakeapp"
        exe.write_text(f"#!{sys.executable}\nimport json, os, sys, time\n"
                       f"json.dump({{'argv': sys.argv[1:], 'cwd': os.getcwd()}}, open({str(self.record)!r}, 'w'))\n"
                       "time.sleep(30)\n")
        exe.chmod(0o755)
        self.exe = exe
        self.cfg = {**gw.DEFAULTS, "project_root": str(self.tmp / "local"), "allow_tiers": ["A", "B", "C"],
                    "managed_root": str(self.managed), "apps": {"fake": str(exe)}}
        self._sleep = gw.time.sleep
        self.running, self.closed = False, []
        self._saved = (gw._image_running, gw._image_close)
        gw._image_running = lambda img: self.running
        gw._image_close = lambda img, force: (self.closed.append(force),
                                              setattr(self, "running", False) if force else None)
        self.procs = []
        self._popen = gw.subprocess.Popen

        def popen(argv, **kw):
            # Windows can't start a script by its #! line
            p = self._popen([sys.executable, *argv] if os.name == "nt" else argv, **kw)
            self.procs.append(p)
            return p
        gw.subprocess.Popen = popen

    def tearDown(self):
        gw._image_running, gw._image_close = self._saved
        gw.subprocess.Popen = self._popen
        for p in self.procs:
            p.kill()
            p.wait()

    def run_cmd(self, payload, project="demo"):
        return gw.handle(self.cfg, {"type": "app", "project": project, "payload": payload}, "c1")

    def wait_record(self):
        for _ in range(50):
            if self.record.exists() and self.record.stat().st_size:
                return json.loads(self.record.read_text())
            time.sleep(0.1)
        self.fail("the program did not start")

    def test_tier_c(self):
        self.assertEqual(gw.TIERS["app"], "C")
        self.cfg["allow_tiers"] = ["A", "B"]
        out, _ = self.run_cmd({"action": "list"})
        self.assertEqual(out["status"], "error")

    def test_list(self):
        self.cfg["apps"]["missing"] = str(self.tmp / "nope.exe")
        out, _ = self.run_cmd({"action": "list"})
        a = out["result"]["apps"]
        self.assertEqual((a["fake"]["installed"], a["fake"]["running"]), (True, False))
        self.assertFalse(a["missing"]["installed"])
        self.cfg["apps"] = {}
        out, _ = self.run_cmd({"action": "list"})
        self.assertIn("Studiohand window", out["result"]["note"])

    def test_open_with_a_project_file(self):
        out, _ = self.run_cmd({"action": "open", "name": "fake", "args": ["@/edit/mix.rpp", "-x"]})
        self.assertEqual(out["status"], "ok", out)
        got = self.wait_record()
        self.assertEqual(os.path.realpath(got["argv"][0]),
                         os.path.realpath(self.managed / "demo" / "edit" / "mix.rpp"))
        self.assertEqual(got["argv"][1], "-x")
        self.assertEqual(os.path.realpath(got["cwd"]), os.path.realpath(self.tmp))

    def test_only_listed_programs(self):
        for name in ("notepad", "../fake", "cmd", "", None):
            out, _ = self.run_cmd({"action": "open", "name": name})
            self.assertEqual(out["status"], "error", name)
        self.assertFalse(self.procs)

    def test_names_are_case_insensitive(self):
        out, _ = self.run_cmd({"action": "open", "name": "FAKE"})
        self.assertEqual(out["status"], "ok", out)

    def test_paths_outside_the_allowed_folders_are_refused(self):
        for a in ("/etc/passwd", "@/../other/x", "--file=/etc/x", "C:\\Windows\\x.ini", "..\\x"):
            out, _ = self.run_cmd({"action": "open", "name": "fake", "args": [a]})
            self.assertEqual(out["status"], "error", a)
        out, _ = self.run_cmd({"action": "open", "name": "fake", "cwd": "/etc"})
        self.assertEqual(out["status"], "error")
        self.assertFalse(self.procs)

    def test_cwd_in_the_project(self):
        out, _ = self.run_cmd({"action": "open", "name": "fake", "cwd": "@/work"})
        self.assertEqual(out["status"], "ok", out)
        self.assertEqual(os.path.realpath(self.wait_record()["cwd"]),
                         os.path.realpath(self.managed / "demo" / "work"))

    def test_close_asks_first_and_force_ends_it(self):
        out, _ = self.run_cmd({"action": "close", "name": "fake"})
        self.assertFalse(out["result"]["was_running"])
        self.running = True
        gw.time.sleep = lambda s: None
        try:
            out, _ = self.run_cmd({"action": "close", "name": "fake"})     # it asks to save
            self.assertTrue(out["result"]["still_running"])
            self.assertIn("force", out["result"]["note"])
            out, _ = self.run_cmd({"action": "close", "name": "fake", "force": True})
            self.assertTrue(out["result"]["forced"])
        finally:
            gw.time.sleep = self._sleep
        self.assertEqual(self.closed, [False, True])

    def test_bad_action(self):
        out, _ = self.run_cmd({"action": "delete", "name": "fake"})
        self.assertEqual(out["status"], "error")

    def test_launcher_maps_to_blender(self):
        self.assertEqual(gw._app_image("C:/B/blender-launcher.exe"), "blender.exe")


class Client(unittest.TestCase):
    def test_parser_and_payload(self):
        a = cl.build_parser().parse_args(["app", "open", "reaper", "--args", "@/edit/mix.rpp -nosplash"])
        self.assertEqual((a.action, a.name), ("open", "reaper"))
        self.assertEqual(cl._job_arg_list(a), ["@/edit/mix.rpp", "-nosplash"])
        self.assertEqual(cl.build_parser().parse_args(["app", "list"]).action, "list")

    def test_open_needs_a_name(self):
        with self.assertRaises(SystemExit):
            cl.run_app({}, cl.build_parser().parse_args(["app", "open"]), "p")

    def test_hint_when_not_listed(self):
        hints = cl.caps.match("'reaper' is not one of this PC's programs (none)", "error")
        self.assertTrue(any("Studiohand window" in h["hint"] for h in hints), hints)


if __name__ == "__main__":
    unittest.main()
