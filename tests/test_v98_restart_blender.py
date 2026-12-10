# SPDX-License-Identifier: GPL-3.0-or-later
"""Gateway 9.8: restart_blender and the crash watchdog — offline, with fake
processes (nothing is ended or started)."""
import importlib.util
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location("gw98", str(ROOT / "gateway" / "gateway.py"))
gw = importlib.util.module_from_spec(spec)
spec.loader.exec_module(gw)
sys.path.insert(0, str(ROOT / "client"))
import client as cl  # noqa: E402


class Fake(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.exe = self.tmp / "blender.exe"
        self.exe.write_bytes(b"")
        self.scene_dir = self.tmp / "Scene1"
        self.scene_dir.mkdir()
        (self.scene_dir / "backup.blend").write_bytes(b"BLENDER")
        self.cfg = {**gw.DEFAULTS, "project_root": str(self.tmp / "local"), "allow_tiers": ["A", "B", "C"],
                    "blender_exe": str(self.exe), "restart_wait_seconds": 6,
                    "writable_roots": [str(self.scene_dir)]}
        self.running = True        # is the Blender process alive
        self.answers = True        # does its add-on answer
        self.events = []
        self._saved = (gw._blender_running, gw._terminate_blender, gw._launch_blender,
                       gw._addon_ping, gw.time.sleep)

        def terminate(cfg, wait=20):
            self.events.append("end")
            self.running = False
            self.answers = False
            return True

        def launch(cfg, blend=None):
            self.events.append(("start", blend))
            self.running = True
            self.answers = True

        gw._blender_running = lambda cfg: self.running
        gw._terminate_blender = terminate
        gw._launch_blender = launch
        gw._addon_ping = lambda cfg, timeout=5: "0.12.0" if self.answers else None
        gw.time.sleep = lambda s: None
        gw._watch.update(seen_alive=False, restarts=[])

    def tearDown(self):
        (gw._blender_running, gw._terminate_blender, gw._launch_blender,
         gw._addon_ping, gw.time.sleep) = self._saved

    def run_cmd(self, payload):
        return gw.handle(self.cfg, {"type": "restart_blender", "project": "demo",
                                    "payload": payload}, "c1")


class Restart(Fake):
    def test_tier_c(self):
        self.assertEqual(gw.TIERS["restart_blender"], "C")
        self.cfg["allow_tiers"] = ["A", "B"]
        out, _ = self.run_cmd({})
        self.assertEqual(out["status"], "error")
        self.assertFalse(self.events)

    def test_frozen_blender_is_ended_and_started(self):
        self.answers = False                      # alive but frozen
        out, _ = self.run_cmd({})
        self.assertEqual(out["status"], "ok", out)
        self.assertEqual(self.events, ["end", ("start", None)])
        self.assertTrue(out["result"]["back"])
        self.assertTrue(out["result"]["was_running"])
        self.assertFalse(out["result"]["was_answering"])

    def test_crashed_blender_is_only_started(self):
        self.running = self.answers = False
        out, _ = self.run_cmd({})
        self.assertEqual(out["status"], "ok", out)
        self.assertEqual(self.events, [("start", None)])

    def test_healthy_blender_is_refused_without_force(self):
        out, _ = self.run_cmd({})
        self.assertEqual(out["status"], "error")
        self.assertIn("not frozen", out["error"])
        self.assertIn("cancel-render", out["error"])
        self.assertFalse(self.events)
        out, _ = self.run_cmd({"force": True})
        self.assertEqual(out["status"], "ok", out)
        self.assertEqual(self.events, ["end", ("start", None)])

    def test_opens_the_asked_file_inside_write_roots(self):
        self.running = self.answers = False
        out, _ = self.run_cmd({"path": str(self.scene_dir / "backup.blend")})
        self.assertEqual(out["status"], "ok", out)
        self.assertEqual(Path(self.events[-1][1]), (self.scene_dir / "backup.blend").resolve())

    def test_refuses_files_outside_or_wrong_type(self):
        self.running = self.answers = False
        for p in (str(self.tmp / "elsewhere" / "x.blend"), str(self.scene_dir / "x.txt")):
            out, _ = self.run_cmd({"path": p})
            self.assertEqual(out["status"], "error", p)
        self.assertFalse(self.events)

    def test_default_file_from_config(self):
        self.running = self.answers = False
        self.cfg["blender_file"] = "D:/S/backup.blend"
        out, _ = self.run_cmd({})
        self.assertEqual(self.events[-1], ("start", "D:/S/backup.blend"))

    def test_needs_blender_exe(self):
        for exe in (None, str(self.tmp / "missing.exe")):
            self.cfg["blender_exe"] = exe
            out, _ = self.run_cmd({})
            self.assertEqual(out["status"], "error")
        self.assertFalse(self.events)

    def test_reports_when_the_addon_does_not_come_back(self):
        self.answers = False
        gw._launch_blender = lambda cfg, blend=None: self.events.append("start")
        gw._addon_ping = lambda cfg, timeout=5: None
        out, _ = self.run_cmd({})
        self.assertEqual(out["status"], "ok", out)
        self.assertFalse(out["result"]["back"])
        self.assertIn("did not answer", out["result"]["note"])

    def test_wont_start_when_blender_cannot_be_ended(self):
        self.answers = False
        gw._terminate_blender = lambda cfg, wait=20: False
        out, _ = self.run_cmd({})
        self.assertEqual(out["status"], "error")
        self.assertFalse([e for e in self.events if isinstance(e, tuple)])


class Image(unittest.TestCase):
    def test_launcher_watches_blender_exe(self):
        for exe, want in (("C:\\B\\blender-launcher.exe", "blender.exe"),
                          ("C:\\B\\blender.exe", "blender.exe"),
                          ("/opt/blender/blender", "blender")):
            self.assertEqual(gw._blender_image({"blender_exe": exe}).lower()
                             if "\\" not in exe else
                             gw._blender_image({"blender_exe": exe.replace("\\", "/")}), want)


class Watchdog(Fake):
    def test_never_restarts_before_blender_was_seen(self):
        self.running = False
        self.assertEqual(gw.watchdog_tick(self.cfg, now=1000), "not started yet")
        self.assertFalse(self.events)

    def test_restarts_after_a_crash_only(self):
        self.assertEqual(gw.watchdog_tick(self.cfg, now=1000), "alive")
        self.running = False                      # crash
        self.assertEqual(gw.watchdog_tick(self.cfg, now=1030), "restarted")
        self.assertEqual(self.events, [("start", None)])
        self.assertEqual(gw.watchdog_tick(self.cfg, now=1060), "alive")

    def test_never_ends_a_running_blender(self):
        self.answers = False                      # frozen, process alive
        for t in (1000, 1030, 1060):
            self.assertEqual(gw.watchdog_tick(self.cfg, now=t), "alive")
        self.assertFalse(self.events)

    def test_gives_up_on_a_crash_loop(self):
        gw._launch_blender = lambda cfg, blend=None: self.events.append("start")
        results = []
        for i in range(5):
            self.running = True
            gw.watchdog_tick(self.cfg, now=1000 + i * 60)
            self.running = False
            results.append(gw.watchdog_tick(self.cfg, now=1010 + i * 60))
        self.assertEqual(results[:3], ["restarted"] * 3)
        self.assertEqual(results[3:], ["gave up"] * 2)
        self.assertEqual(self.events.count("start"), 3)


class Client(unittest.TestCase):
    def test_parser(self):
        a = cl.build_parser().parse_args(["restart-blender", "x.blend", "--force"])
        self.assertEqual((a.command, a.path, a.force), ("restart-blender", "x.blend", True))
        a = cl.build_parser().parse_args(["restart-blender"])
        self.assertEqual((a.path, a.force), (None, False))

    def test_hint_when_exe_missing(self):
        hints = cl.caps.match("Blender was not found on this PC", "error")
        self.assertTrue(any("installs it" in h["hint"] for h in hints), hints)


if __name__ == "__main__":
    unittest.main()
