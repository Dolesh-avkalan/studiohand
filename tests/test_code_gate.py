# SPDX-License-Identifier: GPL-3.0-or-later
"""The gateway's exec allowlist (gateway.check_code) — offline."""
import importlib.util
import unittest
from pathlib import Path

spec = importlib.util.spec_from_file_location(
    "gw", str(Path(__file__).resolve().parent.parent / "gateway" / "gateway.py"))
gw = importlib.util.module_from_spec(spec)
spec.loader.exec_module(gw)


class CodeGate(unittest.TestCase):
    def test_allows_normal_bpy(self):
        for code in ("import bpy\nbpy.ops.mesh.primitive_cube_add()",
                     "import bmesh, math\nfrom mathutils import Vector\nx = math.pi",
                     "import random, json, re, time\nresult = random.random()"):
            self.assertIsNone(gw.check_code(code), code)

    def test_allows_pure_stdlib(self):
        for code in ("import itertools\nresult = list(itertools.product(range(2), repeat=2))",
                     "from functools import reduce\nfrom collections import defaultdict",
                     "import statistics\nresult = statistics.median([1, 2, 3])"):
            self.assertIsNone(gw.check_code(code), code)

    def test_blocks_dangerous(self):
        for code in ("import os", "import subprocess", "from os import path",
                     "import colorsys", "eval('1')", "exec('x=1')", "open('f')",
                     "__import__('os')", "x.system('ls')"):
            self.assertIsNotNone(gw.check_code(code), code)

    def test_literal_getattr_setattr_allowed(self):
        for code in ("import bpy\ned = bpy.context.scene.sequence_editor\n"
                     "coll = getattr(ed, 'strips', None)",
                     "import bpy\nsetattr(bpy.context.scene.render, 'fps', 30)",
                     "import bpy\nx = hasattr(bpy.app, 'is_job_running')"):
            self.assertIsNone(gw.check_code(code), code)

    def test_computed_or_dunder_attribute_access_blocked(self):
        for code in ("import bpy\nn = 'x'\ngetattr(bpy, n)",
                     "getattr(bpy, '__globals__')",
                     "setattr(bpy, '__class__', 1)",
                     "g = getattr\ng(bpy, 'x')",
                     "f = [getattr]",
                     "b = __builtins__",
                     "x = (1).__class__.__bases__",
                     "getattr(x, 'system')",
                     "delattr(x, 'y')"):
            self.assertIsNotNone(gw.check_code(code), code)

    def test_syntax_error_reported(self):
        self.assertIn("syntax error", gw.check_code("def ("))


class KnownTricks(unittest.TestCase):
    """Ways around the check that were found once: they must stay closed."""

    def test_refused(self):
        for code in ("from random import _os as q\nq.system('x')",
                     "from json import codecs as c\nc.open('x')",
                     "from bpy.utils import _sys as s", "from bpy.utils import execfile as e",
                     "from mathutils import *", "import bpy.utils._os",
                     "g = (x for x in ())\ng.gi_frame.f_back.f_globals['__builtins__']",
                     "def f(): pass\nmatch f:\n    case object(__globals__=g): pass",
                     "import bpy\nbpy.ops.wm.path_open(filepath='x.exe')",
                     "import bpy\nbpy.ops.preferences.addon_enable(module='x')",
                     "import bpy\nbpy.ops.wm.save_as_mainfile(filepath='C:/x.blend')",
                     "import bpy\nbpy.ops.wm.quit_blender()"):
            self.assertIsNotNone(gw.check_code(code), code)

    def test_still_fine(self):
        for code in ("from bpy import data, ops", "from math import sin, cos",
                     "from collections import defaultdict",
                     "import bpy\nmatch bpy.context.object:\n    case object(name=n): print(n)"):
            self.assertIsNone(gw.check_code(code), code)


if __name__ == "__main__":
    unittest.main(verbosity=1)
