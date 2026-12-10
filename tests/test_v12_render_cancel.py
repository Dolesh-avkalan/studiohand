# SPDX-License-Identifier: GPL-3.0-or-later
"""Gateway 9.7 / add-on 0.12: render_cancel (stop a running render, the agent's
or the user's) — offline, with a fake bpy."""
import contextlib
import importlib.util
import io
import json
import sys
import tempfile
import types
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location("gw97", str(ROOT / "gateway" / "gateway.py"))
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
        "addon_v12", str(ROOT / "addon" / "studiohand_addon.py"))
    mod = importlib.util.module_from_spec(s)
    s.loader.exec_module(mod)
    return mod, bpy


A, BPY = _load_addon()


class Area:
    def __init__(self, t):
        self.type = t


class Window:
    def __init__(self, temp, areas):
        self.screen = types.SimpleNamespace(is_temporary=temp, areas=[Area(a) for a in areas])


class FakeBlender:
    """A render job, the main window and (optionally) a render window."""

    def __init__(self, render_window=True):
        self.rendering = True
        self.main = Window(False, ["PROPERTIES", "VIEW_3D"])
        self.render_win = Window(True, ["IMAGE_EDITOR"]) if render_window else None
        self.windows = [self.main] + ([self.render_win] if render_window else [])
        self.closed = []
        self.override = None
        BPY.app.is_job_running = lambda kind: self.rendering and kind == "RENDER"
        BPY.data = types.SimpleNamespace(filepath="D:/S/shot.blend", is_dirty=False)

        @contextlib.contextmanager
        def temp_override(**kw):
            self.override = kw
            yield
            self.override = None

        def window_close():
            w = self.override["window"]
            self.closed.append(w)
            self.windows.remove(w)
            if w is self.render_win:      # Blender: the render's Esc handler goes with it
                self.rendering = False
                A._on_render_cancel()
            return {"FINISHED"}

        BPY.context = types.SimpleNamespace(
            window_manager=types.SimpleNamespace(windows=self.windows),
            temp_override=temp_override,
            preferences=types.SimpleNamespace(is_dirty=False))
        def save_as_mainfile(filepath, copy):
            self.saved.append((filepath, copy))
            return {"FINISHED"}

        self.saved = []
        BPY.ops = types.SimpleNamespace(wm=types.SimpleNamespace(
            window_close=window_close, save_as_mainfile=save_as_mainfile))


class Addon(unittest.TestCase):
    def setUp(self):
        A._render_job["active"] = None
        A._render_job["last"] = None
        self._open = A._cmd_open
        self.opened = []

        def fake_open(args):
            self.opened.append(args)
            return {"data": {"opening": args["path"], "snapshot": args.get("snapshot_path")}}
        A._cmd_open = fake_open
        A._apply_render_snapshot = lambda snap, errs: None

    def tearDown(self):
        A._cmd_open = self._open

    def agent_job(self, project):
        A._render_job["active"] = {"restore": {"scene": "S"}, "started": 0, "frames": [1, 9],
                                   "done": 2, "total": 9, "project": project}

    def test_runs_while_blender_renders(self):
        self.assertIn("render_cancel", A.BUSY_OK)
        self.assertIs(A.HANDLERS["render_cancel"], A._cmd_render_cancel)

    def test_nothing_running(self):
        fb = FakeBlender()
        fb.rendering = False
        out = A._cmd_render_cancel({"project": "p"})
        self.assertEqual(out["data"]["cancelled"], False)
        self.assertFalse(fb.closed)

    def test_user_render_stopped_by_closing_its_window(self):
        fb = FakeBlender()
        self.assertEqual(A._render_owner(), "user")
        out = A._cmd_render_cancel({"project": "p"})
        self.assertNotEqual(out.get("status"), "error", out)
        self.assertEqual(out["data"]["owner"], "user")
        self.assertEqual(out["data"]["method"], "closed render window")
        self.assertEqual(fb.closed, [fb.render_win])
        self.assertIn(fb.main, fb.windows)          # never the main window
        self.assertFalse(self.opened)

    def test_agent_render_restored_after_cancel(self):
        FakeBlender()
        self.agent_job("p")
        self.assertEqual(A._render_owner(), "agent")
        out = A._cmd_render_cancel({"project": "p"})
        self.assertTrue(out["data"]["cancelled"], out)
        self.assertIsNone(A._render_job["active"])
        self.assertEqual(A._render_job["last"]["end_reason"], "cancelled")
        self.assertEqual(out["data"]["agent_render"]["end_reason"], "cancelled")

    def test_other_projects_render_needs_force(self):
        fb = FakeBlender()
        self.agent_job("other")
        out = A._cmd_render_cancel({"project": "p"})
        self.assertEqual(out["status"], "error")
        self.assertIn("other", out["error"])
        self.assertTrue(fb.rendering)
        self.assertFalse(fb.closed)
        out = A._cmd_render_cancel({"project": "p", "force": True})
        self.assertTrue(out["data"]["cancelled"], out)

    def test_render_in_main_window_needs_reload(self):
        fb = FakeBlender(render_window=False)
        out = A._cmd_render_cancel({"project": "p"})
        self.assertEqual(out["status"], "error")
        self.assertTrue(out["still_running"])
        self.assertIn("reload", out["error"])
        self.assertFalse(fb.closed)
        self.assertFalse(self.opened)

    def test_reload_always_keeps_a_copy_first(self):
        snap = str(Path(tempfile.mkdtemp()) / "_auto" / "before-cancel.blend")
        fb = FakeBlender(render_window=False)     # is_dirty False: copied anyway
        out = A._cmd_render_cancel({"project": "p", "reload": True, "snapshot_path": snap})
        self.assertTrue(out["data"]["cancelled"], out)
        self.assertEqual(out["data"]["method"], "reloading the file")
        self.assertEqual(fb.saved, [(snap, True)])
        self.assertEqual(self.opened, [{"path": "D:/S/shot.blend", "revert": True,
                                        "unsaved": "discard"}])
        self.assertEqual(out["data"]["copy"], snap)

    def test_reload_refused_without_a_copy(self):
        fb = FakeBlender(render_window=False)
        out = A._cmd_render_cancel({"project": "p", "reload": True})
        self.assertEqual(out["status"], "error")
        self.assertFalse(self.opened)

        def broken(filepath, copy):
            raise RuntimeError("disk full")
        BPY.ops.wm.save_as_mainfile = broken
        out = A._cmd_render_cancel({"project": "p", "reload": True,
                                    "snapshot_path": str(Path(tempfile.mkdtemp()) / "c.blend")})
        self.assertEqual(out["status"], "error")
        self.assertIn("disk full", out["error"])
        self.assertFalse(self.opened)
        self.assertFalse(fb.closed)

    def test_reload_refused_for_a_never_saved_file(self):
        FakeBlender(render_window=False)
        BPY.data.filepath = ""
        out = A._cmd_render_cancel({"project": "p", "reload": True, "snapshot_path": "x.blend"})
        self.assertEqual(out["status"], "error")
        self.assertFalse(self.opened)

    def test_only_window_is_never_closed(self):
        fb = FakeBlender(render_window=False)
        fb.main.screen.is_temporary = True          # odd layout: still never closed
        fb.main.screen.areas = [Area("IMAGE_EDITOR")]
        self.assertEqual(A._render_windows(), [])

    def test_own_render_window_restores_preference(self):
        view = types.SimpleNamespace(render_display_type="NONE")
        BPY.context = types.SimpleNamespace(
            preferences=types.SimpleNamespace(view=view, is_dirty=False))
        with A._own_render_window():
            self.assertEqual(view.render_display_type, "WINDOW")
            BPY.context.preferences.is_dirty = True   # Blender flags the change
        self.assertEqual(view.render_display_type, "NONE")
        self.assertFalse(BPY.context.preferences.is_dirty)


class Gateway(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.cfg = {**gw.DEFAULTS, "project_root": str(self.tmp / "local"), "allow_tiers": ["A", "B", "C"]}
        self.sent = []

        def fake_call(host, port, payload, timeout):
            self.sent.append(payload)
            return {"status": "ok", "data": {"cancelled": True}}
        self._call, gw.call_addon = gw.call_addon, fake_call

    def tearDown(self):
        gw.call_addon = self._call

    def run_cmd(self, payload):
        return gw.handle(self.cfg, {"type": "render_cancel", "project": "demo",
                                    "payload": payload}, "c1")

    def test_tier_c(self):
        out, tier = self.run_cmd({"project": "demo"})
        self.assertEqual((out["status"], tier), ("ok", "C"), out)
        self.assertNotIn("snapshot_path", self.sent[-1]["args"])

    def test_reload_gets_a_snapshot_path(self):
        out, _ = self.run_cmd({"project": "demo", "reload": True})
        self.assertEqual(out["status"], "ok", out)
        snap = self.sent[-1]["args"]["snapshot_path"]
        self.assertTrue(snap.endswith(".blend") and "before-cancel-" in snap, snap)

    def test_refused_when_tier_c_not_allowed(self):
        self.cfg["allow_tiers"] = ["A", "B"]
        out, _ = self.run_cmd({"project": "demo"})
        self.assertEqual(out["status"], "error")
        self.assertFalse(self.sent)


class Client(unittest.TestCase):
    def test_parser(self):
        a = cl.build_parser().parse_args(["cancel-render", "--project", "p", "--reload",
                                          "--force", "--wait", "5"])
        self.assertEqual((a.command, a.reload, a.force, a.wait), ("cancel-render", True, True, 5))
        a = cl.build_parser().parse_args(["cancel-render"])
        self.assertEqual((a.reload, a.force, a.wait), (False, False, 60))

    def run_client(self, replies, argv):
        calls = []

        def fake_execute(cfg, ctype, payload, project, timeout, args):
            calls.append((ctype, payload))
            return replies[ctype].pop(0) if isinstance(replies[ctype], list) else replies[ctype]
        args = cl.build_parser().parse_args(["cancel-render", "--project", "p"] + argv)
        saved = cl.execute, cl.time.sleep
        cl.execute, cl.time.sleep = fake_execute, lambda s: None
        out = io.StringIO()
        try:
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
                with self.assertRaises(SystemExit) as ex:
                    cl.run_cancel_render({}, args, "p")
        finally:
            cl.execute, cl.time.sleep = saved
        return ex.exception.code, json.loads(out.getvalue()), calls

    def test_waits_until_blender_is_free(self):
        code, out, calls = self.run_client({
            "render_cancel": {"status": "ok", "result": {"cancelled": True, "owner": "user"}},
            "status": [{"status": "ok", "result": {"busy_rendering": True}},
                       {"status": "ok", "result": {"busy_rendering": False, "file": "a.blend"}}],
        }, ["--reload"])
        self.assertEqual(code, 0, out)
        self.assertEqual(out["now"]["file"], "a.blend")
        self.assertEqual(calls[0], ("render_cancel", {"project": "p", "reload": True,
                                                      "why": "cancel the running render"}))

    def test_error_carries_reason(self):
        code, out, _ = self.run_client({"render_cancel": {
            "status": "error", "error": "the render is shown inside the main window ..."}}, [])
        self.assertEqual(code, 1)
        self.assertIn("main window", out["error"])

    def test_busy_error_hints_cancel(self):
        hints = cl.caps.match("Blender is rendering — command not run", "error")
        self.assertTrue(any("cancel-render" in h["hint"] for h in hints), hints)


if __name__ == "__main__":
    unittest.main()
