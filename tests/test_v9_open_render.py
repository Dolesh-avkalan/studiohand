# SPDX-License-Identifier: GPL-3.0-or-later
"""Gateway 9.3 / add-on 0.9: open (switch .blend), render (vetted output,
settings restored), agent.retime, agent.speed_strip, get --frames — offline."""
import importlib.util
import sys
import tempfile
import types
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location("gw93", str(ROOT / "gateway" / "gateway.py"))
gw = importlib.util.module_from_spec(spec)
spec.loader.exec_module(gw)
sys.path.insert(0, str(ROOT / "client"))
import client as cl  # noqa: E402


def _load_addon():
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
    s = importlib.util.spec_from_file_location(
        "addon_v9", str(ROOT / "addon" / "studiohand_addon.py"))
    mod = importlib.util.module_from_spec(s)
    s.loader.exec_module(mod)
    return mod, bpy


A, BPY = _load_addon()


class Gateway(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.scene_dir = self.tmp / "Scene1"
        self.scene_dir.mkdir()
        (self.scene_dir / "16_storyboard.blend").write_bytes(b"BLENDER")
        (self.scene_dir / "edit_v15.blend").write_bytes(b"BLENDER")
        self.renders = self.tmp / "Renders"
        self.cfg = {**gw.DEFAULTS, "project_root": str(self.tmp / "local"), "allow_tiers": ["A", "B", "C"],
                    "writable_roots": [str(self.renders)]}
        self.sent = []

        def fake_call(host, port, payload, timeout):
            self.sent.append(payload)
            if payload["cmd"] == "ping":
                return {"status": "ok", "data": {"_session": {
                    "file": str(self.scene_dir / "16_storyboard.blend")}}}
            return {"status": "ok", "data": {"echo": True}}
        self._call, gw.call_addon = gw.call_addon, fake_call

    def tearDown(self):
        gw.call_addon = self._call

    def run_cmd(self, ctype, payload):
        return gw.handle(self.cfg, {"type": ctype, "project": "demo", "payload": payload}, "c1")

    def sent_args(self, cmd):
        return [p["args"] for p in self.sent if p["cmd"] == cmd][-1]

    def test_tiers(self):
        self.assertEqual(gw.TIERS["open"], "C")
        self.assertEqual(gw.TIERS["render"], "C")

    def test_open_bare_name_resolves_next_to_open_file(self):
        out, _ = self.run_cmd("open", {"path": "edit_v15.blend"})
        self.assertEqual(out["status"], "ok", out)
        self.assertEqual(Path(self.sent_args("open")["path"]),
                         (self.scene_dir / "edit_v15.blend").resolve())

    def test_open_refuses_missing_wrong_type_or_outside(self):
        for p in ("nope.blend", "edit_v15.txt", str(self.tmp / "elsewhere" / "x.blend")):
            out, _ = self.run_cmd("open", {"path": p})
            self.assertEqual(out["status"], "error", p)
        self.assertFalse([s for s in self.sent if s["cmd"] == "open"])

    def test_open_discard_gets_a_snapshot_path(self):
        out, _ = self.run_cmd("open", {"path": "edit_v15.blend", "unsaved": "discard"})
        self.assertEqual(out["status"], "ok", out)
        snap = self.sent_args("open")["snapshot_path"]
        self.assertTrue(snap.endswith(".blend") and "before-open-" in snap)

    def test_render_output_in_write_roots(self):
        out, _ = self.run_cmd("render", {"start": 1, "end": 5,
                                         "output": str(self.renders / "seq") + "/sigh_"})
        self.assertEqual(out["status"], "ok", out)
        got = self.sent_args("render")["output"]
        self.assertTrue(got.endswith("sigh_"))
        self.assertEqual(Path(got).parent, (self.renders / "seq").resolve())
        out, _ = self.run_cmd("render", {"start": 1, "end": 5,
                                         "output": str(self.renders) + "/"})
        self.assertEqual(out["status"], "ok", out)
        out, _ = self.run_cmd("render", {"start": 1, "end": 5, "output": "//Out/f_"})
        self.assertEqual(out["status"], "ok", out)    # next to the open .blend

    def test_render_output_rejected_outside_or_unsafe(self):
        n = len(self.sent)
        for o in (str(self.tmp / "other") + "/x_", str(self.renders) + "/../x_",
                  str(self.renders) + "/a|b", "relative/x_", ""):
            out, _ = self.run_cmd("render", {"start": 1, "end": 2, "output": o})
            self.assertEqual(out["status"], "error", o)
        self.assertFalse([s for s in self.sent[n:] if s["cmd"] == "render"])


class FakeKey:
    def __init__(self, x, hl, hr):
        self.co = [x, 0.0]
        self.handle_left = [hl, 0.0]
        self.handle_right = [hr, 0.0]


class FakeCurve:
    def __init__(self, xs):
        self.keyframe_points = [FakeKey(x, x - 2, x + 2) for x in xs]

    def update(self):
        pass


def _layered_action(curves):
    cb = types.SimpleNamespace(fcurves=curves)
    strip = types.SimpleNamespace(channelbags=[cb])
    return types.SimpleNamespace(fcurves=None, layers=[types.SimpleNamespace(strips=[strip])])


class Retime(unittest.TestCase):
    def setUp(self):
        self.c1 = FakeCurve([100, 200, 300, 500])
        self.c2 = FakeCurve([150, 400])
        BPY.data = types.SimpleNamespace(actions=[_layered_action([self.c1]),
                                                  _layered_action([self.c2])])

    def xs(self, c):
        return [k.co[0] for k in c.keyframe_points]

    def test_piecewise_map_and_shift_outside(self):
        r = A.AGENT_HELPERS.retime([(200, 200), (300, 350)])
        self.assertEqual(r["keys"], 6)
        self.assertEqual(self.xs(self.c1), [100, 200, 350, 550])   # after: shifted +50
        self.assertEqual(self.xs(self.c2), [150, 450])             # past the last knot: +50

    def test_handles_follow(self):
        A.AGENT_HELPERS.retime([(0, 0), (1000, 2000)])
        k = self.c1.keyframe_points[1]
        self.assertEqual((k.handle_left[0], k.co[0], k.handle_right[0]), (396, 400, 404))

    def test_dry_run_and_bad_knots(self):
        A.AGENT_HELPERS.retime([(0, 0), (10, 20)], dry_run=True)
        self.assertEqual(self.xs(self.c1), [100, 200, 300, 500])
        with self.assertRaises(ValueError):
            A.AGENT_HELPERS.retime([(0, 0), (10, 20), (20, 15)])
        with self.assertRaises(ValueError):
            A.AGENT_HELPERS.retime([(0, 0)])


class SpeedStrip(unittest.TestCase):
    def setUp(self):
        made = []

        class Elements(list):
            def append(self, name):
                super().append(name)

        class Coll:
            def new_image(self, name, path, channel, start):
                st = types.SimpleNamespace(name=name, path=path, elements=Elements([path]))
                made.append(st)
                return st

            def remove(self, s):
                pass

        sc = types.SimpleNamespace(sequence_editor=types.SimpleNamespace(strips=Coll(),
                                                                         strips_all=[]),
                                   render=types.SimpleNamespace(fps=30, fps_base=1))
        self.made = made
        A.AGENT_HELPERS.scene = lambda name=None: sc

    def test_realtime_then_faster_then_hold(self):
        r = A.AGENT_HELPERS.speed_strip("C2", "/r/", "s_%04d.png", (1, 20),
                                        speed=[(1, 1), (10, 1), (11, 2), (20, 2)],
                                        start=401, hold=5)
        src = r["source_frames"]
        self.assertEqual(src[:10], list(range(1, 11)))
        self.assertTrue(all(b - a >= 1 for a, b in zip(src[:-6], src[1:-5])))
        self.assertEqual(src[-6:], [20] * 6)       # last frame + 5 held
        self.assertEqual(r["edit_range"], [401, 401 + len(src) - 1])
        self.assertEqual(len(self.made[0].elements), len(src))


class ClientFramePaths(unittest.TestCase):
    def test_patterns(self):
        self.assertEqual(cl._frame_path(r"D:\R\sigh_####.png", 7), r"D:\R\sigh_0007.png")
        self.assertEqual(cl._frame_path("x_%04d.png", 720), "x_0720.png")
        with self.assertRaises(SystemExit):
            cl._frame_path("x.png", 1)

    def test_path_keys(self):
        self.assertEqual(cl._win_path_key(r"D:\A\B.blend"), cl._win_path_key("d:/a/b.blend"))


class OpenOnlyProbes(unittest.TestCase):
    def setUp(self):
        BPY.data = types.SimpleNamespace(filepath="D:/S/a.blend", is_dirty=True)
        A._state.update(user_since_load=0, agent_real_since_load=False)

    def test_probes_only(self):
        self.assertTrue(A._unsaved_is_only_probes())

    def test_user_edit_or_real_change_blocks(self):
        A._state["user_since_load"] = 1
        self.assertFalse(A._unsaved_is_only_probes())
        A._state.update(user_since_load=0, agent_real_since_load=True)
        self.assertFalse(A._unsaved_is_only_probes())

    def test_real_change_recorded_by_end_agent_change(self):
        A._set_marker = lambda v: None
        A._undo_push = lambda m: True
        A._end_agent_change("c1", "probe", probe=True)
        self.assertFalse(A._state["agent_real_since_load"])
        A._end_agent_change("c2", "real", probe=False)
        self.assertTrue(A._state["agent_real_since_load"])

    def test_fresh_addon_assumes_real_changes(self):
        fresh, fresh_bpy = _load_addon()
        fresh_bpy.data = types.SimpleNamespace(filepath="D:/S/a.blend", is_dirty=True)
        self.assertFalse(fresh._unsaved_is_only_probes())

    def test_unsaved_new_file_never_counts(self):
        BPY.data.filepath = ""
        self.assertFalse(A._unsaved_is_only_probes())


class Managed(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.root = self.tmp / "Projects"
        self.cfg = {**gw.DEFAULTS, "project_root": str(self.tmp / "local"), "allow_tiers": ["A", "B", "C"],
                    "managed_root": str(self.root)}
        self.sent = []

        def fake_call(host, port, payload, timeout):
            self.sent.append(payload)
            if payload["cmd"] == "ping":
                return {"status": "ok", "data": {"_session": {"file": "<unsaved>"}}}
            return {"status": "ok", "data": {}}
        self._call, gw.call_addon = gw.call_addon, fake_call

    def tearDown(self):
        gw.call_addon = self._call

    def run_cmd(self, ctype, payload, project="demo"):
        return gw.handle(self.cfg, {"type": ctype, "project": project, "payload": payload}, "c1")

    def last(self, cmd):
        return [p["args"] for p in self.sent if p["cmd"] == cmd][-1]

    def test_folder_creates_layout_once(self):
        out, tier = self.run_cmd("folder", {})
        self.assertEqual((out["status"], tier), ("ok", "C"), out)
        for sub in gw.MANAGED_LAYOUT:
            self.assertTrue((self.root / "demo" / sub).is_dir())
        out2, _ = self.run_cmd("folder", {})
        self.assertEqual(out2["result"]["created"], [])
        self.assertEqual(set(out2["result"]["subfolders"]), set(gw.MANAGED_LAYOUT))

    def test_shorthand_in_save_render_put_open_ls(self):
        self.run_cmd("folder", {})
        out, _ = self.run_cmd("save", {"dest": "@/blend/edit_v16.blend"})
        self.assertEqual(out["status"], "ok", out)
        self.assertEqual(Path(self.last("save")["path"]),
                         (self.root / "demo" / "blend" / "edit_v16.blend").resolve())
        self.assertFalse(self.last("save")["copy"])
        out, _ = self.run_cmd("render", {"start": 1, "end": 2, "output": "@/renders/clip2/f_"})
        self.assertEqual(out["status"], "ok", out)
        self.assertEqual(Path(self.last("render")["output"]).parent,
                         (self.root / "demo" / "renders" / "clip2").resolve())
        out = None
        import base64, hashlib
        data = b"hello"
        out, _ = self.run_cmd("put", {"path": "@/ai/x.png", "data_b64": base64.b64encode(data).decode(),
                                      "offset": 0, "total": 5, "upload": "abcdef12",
                                      "sha256": hashlib.sha256(data).hexdigest()})
        self.assertEqual(out["status"], "ok", out)
        self.assertTrue((self.root / "demo" / "ai" / "x.png").is_file())
        (self.root / "demo" / "blend" / "a.blend").write_bytes(b"B")
        out, _ = self.run_cmd("open", {"path": "@/blend/a.blend"})
        self.assertEqual(out["status"], "ok", out)
        out, _ = self.run_cmd("ls", {"path": "@/"})
        self.assertIn("blend", out["result"]["dirs"])

    def test_dotdot_and_unset_root_rejected(self):
        out, _ = self.run_cmd("render", {"start": 1, "end": 2, "output": "@/../other/f_"})
        self.assertEqual(out["status"], "error")
        self.cfg["managed_root"] = None
        out, _ = self.run_cmd("folder", {})
        self.assertIn("Studiohand window", out["error"])
        out, _ = self.run_cmd("save", {"dest": "@/blend/x.blend"})
        self.assertIn("Studiohand window", out["error"])

    def test_save_dest_refuses_overwrite(self):
        (self.root / "demo" / "blend").mkdir(parents=True)
        (self.root / "demo" / "blend" / "x.blend").write_bytes(b"B")
        out, _ = self.run_cmd("save", {"dest": "@/blend/x.blend"})
        self.assertEqual(out["status"], "error")
        out, _ = self.run_cmd("save", {"dest": "@/blend/x.blend", "overwrite": True})
        self.assertEqual(out["status"], "ok", out)

    def test_ping_reports_managed_root(self):
        out, _ = self.run_cmd("ping", {})
        self.assertEqual(out["result"]["managed_root"], str(self.root))


class RenderRestoreAlwaysClears(unittest.TestCase):
    def test_failing_restore_still_ends_the_job(self):
        BPY.data = types.SimpleNamespace(scenes={}, objects={}, collections={})
        A._render_job["active"] = {"restore": {"scene": "S"},   # no "hidden": restore raises
                                   "started": 0}
        A._render_restore("complete")
        self.assertIsNone(A._render_job["active"])
        self.assertTrue(A._render_job["last"]["restore_errors"])


class Remove(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.root = self.tmp / "Projects"
        self.gwroot = self.tmp / "gw"
        self.user = self.tmp / "UserWork"
        self.user.mkdir()
        (self.user / "keep.blend").write_bytes(b"B")
        self.cfg = {**gw.DEFAULTS, "project_root": str(self.gwroot), "allow_tiers": ["A", "B", "C"],
                    "managed_root": str(self.root), "writable_roots": [str(self.user)]}
        gw.handle(self.cfg, {"type": "folder", "project": "p", "payload": {}}, "c0")
        t = self.root / "p" / "renders" / "_test"
        t.mkdir()
        for i in range(3):
            (t / f"f_{i:04d}.png").write_bytes(b"x" * 10)
        self.auto = self.gwroot / "p" / "_auto"
        self.auto.mkdir(parents=True)

    def rm(self, payload):
        return gw.handle(self.cfg, {"type": "rm", "project": "p", "payload": payload}, "c1")[0]

    def test_folder_to_trash_then_purge(self):
        out = self.rm({"paths": ["@/renders/_test"], "dry_run": True, "recursive": True})
        self.assertEqual(out["status"], "ok", out)
        self.assertTrue((self.root / "p" / "renders" / "_test").exists())
        out = self.rm({"paths": ["@/renders/_test"]})
        self.assertIn("folder", out["error"])
        out = self.rm({"paths": ["@/renders/_test"], "recursive": True})
        self.assertEqual(out["status"], "ok", out)
        self.assertFalse((self.root / "p" / "renders" / "_test").exists())
        self.assertTrue(list((self.root / "_trash").rglob("f_0001.png")))
        out = self.rm({"purge": True})
        self.assertEqual(out["status"], "ok", out)
        self.assertFalse((self.root / "_trash").exists())

    def test_glob_in_gateway_folder(self):
        for n in ("before-agent-1.blend", "before-agent-2.blend", "other.blend"):
            (self.auto / n).write_bytes(b"B")
        out = self.rm({"paths": [str(self.auto / "before-agent-*")]})
        self.assertEqual(out["result"]["count"], 2, out)
        self.assertEqual([f.name for f in self.auto.iterdir()], ["other.blend"])

    def test_refuses_user_folders_roots_and_layout(self):
        for p in (str(self.user / "keep.blend"), str(self.root), "@/", "@/renders",
                  str(self.gwroot)):
            out = self.rm({"paths": [p], "recursive": True})
            self.assertEqual(out["status"], "error", p)
        self.assertTrue((self.user / "keep.blend").exists())
        self.assertTrue((self.root / "p" / "renders").is_dir())

    def test_snapshot_pruning_keeps_newest(self):
        import os as _os
        for i in range(12):
            f = self.auto / f"before-agent-{i:02d}.blend"
            f.write_bytes(b"B")
            _os.utime(f, (1000 + i, 1000 + i))
        self.cfg["auto_snapshot_keep"] = 8
        gone = gw.prune_snapshots(self.cfg, "p")
        self.assertEqual(len(gone), 4)
        left = sorted(f.name for f in self.auto.iterdir())
        self.assertEqual(left[0], "before-agent-04.blend")


if __name__ == "__main__":
    unittest.main()
