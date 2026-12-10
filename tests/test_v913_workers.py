# SPDX-License-Identifier: GPL-3.0-or-later
"""Gateway 9.13 / add-on 0.13: headless worker Blenders — offline, with fake
Blenders (sockets answered in-process) and fake processes."""
import importlib.util
import json
import os
import sys
import tempfile
import types
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location("gw913", str(ROOT / "gateway" / "gateway.py"))
gw = importlib.util.module_from_spec(spec)
spec.loader.exec_module(gw)
sys.path.insert(0, str(ROOT / "client"))
import client as cl  # noqa: E402


class Fake(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.proj = self.tmp / "proj"
        self.proj.mkdir()
        for n in ("shot.blend", "shot_worker.blend", "other.blend"):
            (self.proj / n).write_bytes(b"BLENDER")
        self.exe = self.tmp / "blender-launcher.exe"
        self.exe.write_bytes(b"")
        (self.tmp / "blender.exe").write_bytes(b"")
        (self.tmp / "cfg").mkdir()
        self.cfg = {**gw.DEFAULTS, "project_root": str(self.tmp / "local"), "allow_tiers": ["A", "B", "C"],
                    "writable_roots": [str(self.proj)], "blender_exe": str(self.exe),
                    "blenders": {"worker": {"port": 9891}}, "_config_dir": str(self.tmp / "cfg"),
                    "restart_wait_seconds": 4}
        # two fake Blenders: port -> open file (None = offline)
        self.files = {9890: str(self.proj / "shot.blend"), 9891: None}
        self.sent = []

        def fake_call(host, port, payload, timeout):
            if self.files.get(port) is None:
                raise ConnectionRefusedError()
            self.sent.append((port, payload))
            data = {"_session": {"file": self.files[port]}, "addon_version": "0.13.0"}
            if payload["cmd"] == "open":
                self.files[port] = payload["args"]["path"]
            return {"status": "ok", "data": data}
        self.saved = (gw.call_addon, gw._image_pids, gw._kill_pid, gw._pid_alive,
                      gw.subprocess.Popen, gw.time.sleep)
        gw.call_addon = fake_call
        gw._LAST_FILE.clear()
        self.pids = {100: "user"}                    # pid -> who
        self.killed, self.launched = [], []
        gw._image_pids = lambda img: sorted(self.pids)
        gw._kill_pid = lambda pid, force=True: (self.killed.append(pid), self.pids.pop(pid, None))
        gw._pid_alive = lambda pid: pid in self.pids
        gw.time.sleep = lambda s: None
        test = self

        class FakePopen:
            def __init__(self, argv, **kw):
                test.launched.append((argv, kw))
                self.pid = 200 + len(test.launched)
                test.pids[self.pid] = "worker"
                port = int(kw.get("env", {}).get("STUDIOHAND_PORT", 0))
                if port:
                    blend = next((a for a in argv if a.endswith(".blend")), "<unsaved>")
                    test.files[port] = blend
        gw.subprocess.Popen = FakePopen

    def tearDown(self):
        (gw.call_addon, gw._image_pids, gw._kill_pid, gw._pid_alive,
         gw.subprocess.Popen, gw.time.sleep) = self.saved

    def run_cmd(self, ctype, payload, blender=None):
        p = dict(payload)
        if blender:
            p["_blender"] = blender
        return gw.handle(self.cfg, {"type": ctype, "project": "demo", "payload": p}, "c1")[0]

    def start_worker(self, path="shot_worker.blend"):
        return self.run_cmd("restart_blender", {"path": str(self.proj / path)}, "worker")


class Routing(Fake):
    def test_default_goes_to_main(self):
        self.run_cmd("status", {})
        self.assertEqual(self.sent[-1][0], 9890)

    def test_worker_commands_go_to_the_worker_port(self):
        self.start_worker()
        out = self.run_cmd("status", {}, "worker")
        self.assertEqual(out["status"], "ok", out)
        self.assertEqual(self.sent[-1][0], 9891)
        self.assertEqual(out["blender"], "worker")
        self.assertNotIn("_blender", self.sent[-1][1]["args"])

    def test_unknown_blender(self):
        out = self.run_cmd("status", {}, "nope")
        self.assertEqual(out["status"], "error")
        self.assertIn("no Blender 'nope'", out["error"])

    def test_bad_config(self):
        for bad in ({"main": {"port": 9891}}, {"w": {"port": 9890}}, {"w": {"port": 80}},
                    {"Bad Name": {"port": 9891}}):
            self.cfg["blenders"] = bad
            self.assertEqual(self.run_cmd("status", {})["status"], "error", bad)

    def test_blenders_list(self):
        self.start_worker()
        r = self.run_cmd("blenders", {})["result"]["blenders"]
        self.assertTrue(r["main"]["online"] and r["worker"]["online"])
        self.assertEqual((r["main"]["headless"], r["worker"]["headless"]), (False, True))
        self.assertEqual(r["worker"]["file"], str((self.proj / "shot_worker.blend").resolve()))


class ForeignListener(Fake):
    def test_another_program_on_the_port_is_reported_not_crashed(self):
        def foreign(host, port, payload, timeout):
            import json as _j
            return _j.loads('{"status": "success", "result": {}}{"more": 1}')   # raises
        gw.call_addon = foreign
        out = self.run_cmd("ping", {})
        self.assertEqual(out["status"], "error")
        self.assertIn("not the Studiohand add-on", out["error"])
        gw.call_addon = lambda h, p, payload, t: ["not", "a", "dict"]
        out = self.run_cmd("status", {})
        self.assertIn("not the Studiohand add-on", out["error"])


class OneFileOneBlender(Fake):
    def test_worker_cant_start_on_mains_file(self):
        out = self.start_worker("shot.blend")
        self.assertEqual(out["status"], "error")
        self.assertIn("open in the other Blender ('main')", out["error"])
        self.assertFalse(self.launched)

    def test_main_cant_open_or_save_over_the_workers_file(self):
        self.start_worker()
        out = self.run_cmd("open", {"path": str((self.proj / "shot_worker.blend").resolve())})
        self.assertIn("open in the other Blender ('worker')", out["error"])
        out = self.run_cmd("save", {"dest": str((self.proj / "shot_worker.blend").resolve()), "overwrite": True})
        self.assertIn("open in the other Blender ('worker')", out["error"])
        self.assertEqual(self.run_cmd("open", {"path": str(self.proj / "other.blend")})["status"], "ok")

    def test_worker_cant_open_or_save_over_mains_file(self):
        self.start_worker()
        out = self.run_cmd("open", {"path": str(self.proj / "shot.blend")}, "worker")
        self.assertEqual(out["status"], "error")
        out = self.run_cmd("save", {"dest": str(self.proj / "shot.blend"), "overwrite": True}, "worker")
        self.assertEqual(out["status"], "error")

    def test_a_frozen_blender_still_counts_by_its_last_known_file(self):
        self.start_worker()
        self.run_cmd("status", {}, "worker")               # the gateway notes its file
        self.files[9891] = None                            # the worker froze
        out = self.run_cmd("open", {"path": str((self.proj / "shot_worker.blend").resolve())})
        self.assertIn("open in the other Blender", out["error"])

    def test_main_restart_onto_the_workers_file_is_refused(self):
        self.start_worker()
        self.files[9890] = None
        out = self.run_cmd("restart_blender", {"path": str((self.proj / "shot_worker.blend").resolve())})
        self.assertIn("open in the other Blender", out["error"])


class Processes(Fake):
    def test_worker_is_started_headless_on_its_port_with_blender_exe(self):
        out = self.start_worker()
        self.assertEqual(out["status"], "ok", out)
        argv, kw = self.launched[0]
        self.assertTrue(argv[0].endswith("blender.exe"))      # not the launcher
        self.assertEqual(argv[1], "-b")
        self.assertEqual(argv[2], str((self.proj / "shot_worker.blend").resolve()))
        self.assertEqual(argv[3], "--python-expr")
        self.assertIn("headless_serve()", argv[4])
        self.assertEqual(kw["env"]["STUDIOHAND_PORT"], "9891")
        st = json.loads((self.tmp / "cfg" / "blender_workers.json").read_text())
        self.assertEqual(st["worker"]["pid"], out["result"]["pid"])

    def test_restarting_main_never_touches_the_worker(self):
        wpid = self.start_worker()["result"]["pid"]
        self.assertTrue(gw._blender_running(self.cfg))
        self.assertEqual(gw._user_pids(self.cfg, "blender.exe"), [100])
        gw._terminate_blender(self.cfg)
        self.assertEqual(self.killed, [100])
        self.assertIn(wpid, self.pids)
        self.assertFalse(gw._blender_running(self.cfg))    # only the worker is left

    def test_stopping_the_worker_never_touches_main(self):
        wpid = self.start_worker()["result"]["pid"]
        out = self.run_cmd("restart_blender", {"stop": True}, "worker")
        self.assertEqual((out["result"]["stopped"], out["result"]["was_running"]), (True, True))
        self.assertEqual(self.killed, [wpid])
        self.assertIn(100, self.pids)

    def test_watchdog_sees_a_main_crash_even_with_a_worker_running(self):
        self.start_worker()
        gw._watch.update(seen_alive=False, restarts=[])
        self.assertEqual(gw.watchdog_tick(self.cfg, now=1000), "alive")
        self.pids.pop(100)                                  # main crashed, worker runs
        self.assertEqual(gw.watchdog_tick(self.cfg, now=1030), "restarted")

    def test_app_close_blender_spares_the_worker(self):
        wpid = self.start_worker()["result"]["pid"]
        self.cfg["apps"] = {"blender": str(self.exe)}
        self.run_cmd("app", {"action": "close", "name": "blender", "force": True})
        self.assertNotIn(wpid, self.killed)
        self.assertIn(100, self.killed)

    def test_a_running_worker_is_not_restarted_without_force(self):
        self.start_worker()
        out = self.start_worker()
        self.assertEqual(out["status"], "error")
        self.assertIn("not frozen", out["error"])
        out = self.run_cmd("restart_blender", {"path": str((self.proj / "shot_worker.blend").resolve()),
                                               "force": True}, "worker")
        self.assertEqual(out["status"], "ok", out)
        self.assertEqual(len(self.launched), 2)

    def test_worker_state_file_is_protected(self):
        with self.assertRaises(ValueError):
            gw._check_not_protected(self.cfg, str(self.tmp / "cfg" / "blender_workers.json"))


class AddonPort(unittest.TestCase):
    def test_env_port_wins(self):
        bpy = types.ModuleType("bpy")
        app = types.ModuleType("bpy.app")
        handlers = types.ModuleType("bpy.app.handlers")
        handlers.persistent = lambda f: f
        app.handlers = handlers
        props = types.ModuleType("bpy.props")
        props.IntProperty = lambda **k: None
        btypes = types.ModuleType("bpy.types")
        btypes.AddonPreferences = object
        bpy.app, bpy.props, bpy.types = app, props, btypes
        for name, mod in (("bpy", bpy), ("bpy.app", app), ("bpy.app.handlers", handlers),
                          ("bpy.props", props), ("bpy.types", btypes)):
            sys.modules[name] = mod
        s = importlib.util.spec_from_file_location("addon913", str(ROOT / "addon" / "studiohand_addon.py"))
        a = importlib.util.module_from_spec(s)
        s.loader.exec_module(a)
        bpy.context = types.SimpleNamespace(preferences=types.SimpleNamespace(addons={}))
        os.environ["STUDIOHAND_PORT"] = "9891"
        try:
            self.assertEqual(a._pref_port(), 9891)
            os.environ["STUDIOHAND_PORT"] = "nonsense"
            self.assertEqual(a._pref_port(), 9890)
        finally:
            os.environ.pop("STUDIOHAND_PORT", None)
        self.assertTrue(callable(a.headless_serve))


class Client(unittest.TestCase):
    def capture(self, argv, env=None):
        calls = []

        def fake_live(cfg, ctype, payload, timeout, project=None, pc=None):
            calls.append(payload)
            return {"status": "ok"}
        saved = cl.live_request
        cl.live_request = fake_live
        old = os.environ.get("STUDIOHAND_BLENDER")
        if env:
            os.environ["STUDIOHAND_BLENDER"] = env
        try:
            args = cl.build_parser().parse_args(argv)
            cl.execute({"live_url": "x", "relay_auth": "y", "e2e_key": "z"},
                       "status", {"a": 1}, "p", 10, args)
        finally:
            cl.live_request = saved
            if env:
                if old is None:
                    os.environ.pop("STUDIOHAND_BLENDER")
                else:
                    os.environ["STUDIOHAND_BLENDER"] = old
        return calls[0]

    def test_flag_and_env(self):
        self.assertEqual(self.capture(["status", "--blender", "worker"])["_blender"], "worker")
        self.assertEqual(self.capture(["status"], env="worker")["_blender"], "worker")
        self.assertNotIn("_blender", self.capture(["status", "--blender", "main"]))
        self.assertNotIn("_blender", self.capture(["status"]))
        with self.assertRaises(SystemExit):
            self.capture(["status", "--blender", "../x"])


if __name__ == "__main__":
    unittest.main()
