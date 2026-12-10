# SPDX-License-Identifier: GPL-3.0-or-later
"""Add-on 0.8: agent undo walk, motion numbers, onion overlay, focus framing — offline.

Loads the add-on with a stand-in `bpy` (see test_addon_v7) and checks the pure
logic: the undo walk against a simulated undo stack, and the numbers the
motion report and focus framing produce for known inputs.
"""
import importlib.util
import math
import sys
import types
import unittest
from pathlib import Path

try:
    import numpy as np
except ImportError:          # numpy ships with Blender; only the onion test needs it
    np = None

ROOT = Path(__file__).resolve().parent.parent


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
    spec = importlib.util.spec_from_file_location(
        "addon_v8", str(ROOT / "addon" / "studiohand_addon.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


A = _load_addon()


class UndoStack:
    """Blender's undo stack in miniature: states are marker values."""

    def __init__(self, states):
        self.states, self.pos = list(states), len(states) - 1

    def undo(self):
        if self.pos == 0:
            return False
        self.pos -= 1
        return True

    def redo(self):
        if self.pos == len(self.states) - 1:
            return False
        self.pos += 1
        return True

    def read(self):
        return self.states[self.pos]


def entry(cid, status="done", probe=False):
    return {"id": cid, "why": cid, "status": status, "probe": probe}


class AgentUndo(unittest.TestCase):
    def test_undo_one_change(self):
        st = UndoStack([None, "pre:a", "post:a", "pre:b", "post:b"])
        moved, user, ok = A._walk("pre:b", st.undo, st.read, 10)
        self.assertEqual((moved, user, ok), (1, 0, True))
        self.assertEqual(st.read(), "pre:b")

    def test_user_steps_in_between_are_counted(self):
        # the user made two edits after change a, then the agent made b
        st = UndoStack(["pre:a", "post:a", "post:a", "post:a", "pre:b", "post:b"])
        moved, user, ok = A._walk("pre:a", st.undo, st.read, 20)
        self.assertTrue(ok)
        self.assertEqual(user, 2)
        self.assertEqual(moved, 5)

    def test_unreachable_stops_at_limit(self):
        st = UndoStack(["pre:b", "post:b"])
        moved, _, ok = A._walk("pre:a", st.undo, st.read, 10)
        self.assertFalse(ok)
        self.assertEqual(moved, 1)          # stack ran out; caller redoes `moved` steps

    def test_redo_walks_forward(self):
        st = UndoStack(["pre:a", "post:a", "pre:b", "post:b"])
        st.pos = 0
        moved, user, ok = A._walk("post:b", st.redo, st.read, 10)
        self.assertEqual((moved, user, ok), (3, 0, True))

    def test_targets_skip_probes_but_take_them_along(self):
        hist = [entry("a"), entry("b"), entry("p1", probe=True), entry("p2", probe=True)]
        self.assertEqual([e["id"] for e in A._undo_targets(hist, "undo", 1)], ["b", "p1", "p2"])
        self.assertEqual([e["id"] for e in A._undo_targets(hist, "undo", 2)],
                         ["a", "b", "p1", "p2"])

    def test_redo_targets_oldest_undone_first(self):
        hist = [entry("a"), entry("b", "undone"), entry("p", "undone", True), entry("c", "undone")]
        self.assertEqual([e["id"] for e in A._undo_targets(hist, "redo", 1)], ["b", "p"])

    def test_sync_follows_users_own_undo(self):
        hist = [entry("a"), entry("b"), entry("c")]
        A._sync_history(hist, "pre:b")       # the user pressed Ctrl+Z past b
        self.assertEqual([e["status"] for e in hist], ["done", "undone", "undone"])
        A._sync_history(hist, "post:c")
        self.assertEqual([e["status"] for e in hist], ["done", "done", "done"])
        A._sync_history(hist, "post:unknown")   # not ours: left alone
        self.assertEqual([e["status"] for e in hist], ["done", "done", "done"])


class Motion(unittest.TestCase):
    def test_steady_move_then_stop(self):
        s = [(f, (0.002 * min(f, 10), 0.0, 0.0)) for f in range(1, 16)]
        m = A._motion_stats(s)
        self.assertAlmostEqual(m["max_speed"]["mm_per_frame"], 2.0)
        self.assertEqual(m["settle_frame"], 10)
        self.assertEqual(m["pops"], [])
        self.assertEqual(m["end_speed"], 0.0)

    def test_still_moving_at_the_end(self):
        s = [(f, (0.001 * f, 0.0, 0.0)) for f in range(1, 10)]
        self.assertIsNone(A._motion_stats(s)["settle_frame"])

    def test_pop_detected(self):
        xs = [0, 0.0005, 0.001, 0.0015, 0.0215, 0.022, 0.0225, 0.023]
        m = A._motion_stats([(i + 1, (x, 0, 0)) for i, x in enumerate(xs)])
        self.assertEqual(m["pops"], [5])

    def test_jitter_counts_reversals(self):
        xs = [0, 0.002, 0, 0.002, 0, 0.002]
        self.assertEqual(A._motion_stats([(i, (x, 0, 0)) for i, x in enumerate(xs)])["reversals"], 4)


@unittest.skipIf(np is None, "numpy not installed")
class Onion(unittest.TestCase):
    def test_static_pixels_unchanged_moving_ones_ghosted(self):
        frames = []
        for x in (0, 3, 6):
            a = np.full((8, 10, 4), 0.5, dtype=np.float32)
            a[..., 3] = 1.0
            a[2:4, x:x + 2, :3] = 1.0          # a white square moving right
            frames.append(a)
        out = A._onion_array(frames)
        self.assertTrue(np.allclose(out[6, 9, :3], 0.5))           # background untouched
        self.assertTrue((out[2, 6, :3] > out[2, 0, :3]).all())      # latest strongest
        self.assertFalse(np.allclose(out[2, 0, :3], 0.5))          # ghost of frame 1
        self.assertGreater(out[2, 0, 2], out[2, 0, 0])              # early ghost is blue


class Vec:
    """Enough of mathutils.Vector for the framing maths."""

    def __init__(self, v):
        self.v = [float(x) for x in v]

    def __getitem__(self, i):
        return self.v[i]

    def __sub__(self, o):
        return Vec([a - b for a, b in zip(self.v, o.v)])

    def __mul__(self, k):
        return Vec([a * k for a in self.v])

    @property
    def length(self):
        return math.sqrt(sum(a * a for a in self.v))

    def normalized(self):
        return self * (1.0 / self.length)


class Focus(unittest.TestCase):
    def test_camera_distance_fits_the_target(self):
        pts = [Vec((0, 0, 0)), Vec((0.2, 0, 0)), Vec((0, 0.1, 0.05))]
        fov = math.radians(40)
        loc, center, radius, dist = A._focus_camera_placement(pts, Vec((0, 1, 0)), fov, 1.25)
        self.assertAlmostEqual(dist, radius * 1.25 / math.sin(fov / 2))
        self.assertAlmostEqual(loc[1], center[1] - dist)          # behind, looking along +Y
        for p in pts:                                            # every point inside the cone
            self.assertLess((p - center).length, dist * math.sin(fov / 2))

    def test_targets_parse(self):
        self.assertEqual(A._parse_targets("Armature:J_Bip_L_*@tail, Laptop"),
                         [("Armature", "J_Bip_L_*", "tail"), ("Laptop", None, "head")])
        with self.assertRaises(ValueError):
            A._parse_targets("Armature:Hand@middle")


if __name__ == "__main__":
    unittest.main()
