# SPDX-License-Identifier: GPL-3.0-or-later
"""Saved features of programs, and scripts an agent wrote: what works, and what stays closed."""

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT), str(ROOT / "gateway"), str(ROOT / "client")]
import features  # noqa: E402
import gateway as gw  # noqa: E402
import probe  # noqa: E402
import recipes  # noqa: E402
from store import Settings  # noqa: E402

GOOD = {"about": "say hello", "args": ["-c", "{word}", ["--loud", "{level}"]],
        "inputs": {"word": {"about": "what", "default": "hi"}, "level": {"about": "how", "optional": True}}}


class Features(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.d = Path(d.name)
        self.cfg = {**gw.DEFAULTS, "_config_dir": str(self.d / "home"), "project_root": str(self.d / "ws"),
                    "managed_root": str(self.d / "ws"), "allow_tiers": ["A", "B", "C"],
                    "apps": {"py": sys.executable}, "app_scripts": []}
        (self.d / "home").mkdir()

    def send(self, ctype, **payload):
        return gw.handle(self.cfg, {"type": ctype, "project": "demo", "payload": payload}, "c1")[0]

    def test_save_look_replace_remove(self):
        r = self.send("feature_save", program="py", features={"hello": GOOD})
        self.assertEqual(r["result"]["saved"], ["hello"], r)
        self.assertIn("already has", self.send("feature_save", program="py", features={"hello": GOOD})["error"])
        self.assertEqual(self.send("feature_save", program="py", features={"hello": GOOD}, replace=True)["status"], "ok")
        self.assertTrue((self.d / "home/features/py.json.before").is_file())
        listed = self.send("feature")["result"]["programs"]
        self.assertEqual(listed["py"], {"on_this_pc": True, "features": {"hello": "say hello"}})
        self.assertFalse(listed["ffmpeg"]["on_this_pc"])
        self.send("feature_save", program="py", remove="hello")
        self.assertIn("none yet", self.send("feature", program="py", name="hello")["error"])
        self.send("feature_save", program="ffmpeg", remove="gif")       # one that came with Studiohand
        self.assertNotIn("gif", self.send("feature", program="ffmpeg")["result"]["features"])

    def test_bad_features_are_refused(self):
        for f in ({}, {"about": "x", "args": "no"}, {"about": "x", "run": "y"}, {"about": "x", "args": [1]},
                  {"about": "x", "args": ["a"], "inputs": {"unused": {"about": "z"}}},
                  {"about": "x", "args": ["a"], "files": {"s.py": "1"}},
                  {"about": "x", "args": ["{file:../s.py}"], "files": {"../s.py": "1"}}):
            self.assertEqual(self.send("feature_save", program="py", features={"f": f})["status"], "error", f)
        for p in ("../x", "a/b", "", None, "PY"):
            self.assertEqual(self.send("feature_save", program=p, features={"f": GOOD})["status"], "error", p)

    def test_shipped_features_are_valid(self):
        for f in features.SHIPPED.glob("*.json"):
            for name, one in json.loads(f.read_text(encoding="utf-8"))["features"].items():
                features.check(name, one)

    def test_fill(self):
        self.assertEqual(recipes.fill(GOOD, {})[0], ["-c", "hi"])
        self.assertEqual(recipes.fill(GOOD, {"level": "9"})[0], ["-c", "hi", "--loud", "9"])
        self.assertEqual(recipes.fill({"args": ["{x} {y}"], "inputs": {"x": {"about": "a", "default": "{y}"}}}, {})[0], ["{y} {y}"])
        for feature, given in ((GOOD, {"nope": "1"}), ({"inputs": {"a": {"about": "b"}}}, {}),
                               ({"inputs": {"a": {"about": "b", "choices": ["x"]}}}, {"a": "y"})):
            with self.assertRaises(ValueError):
                recipes.fill(feature, given)

    def test_own_scripts_only_where_allowed(self):
        run = {"program": "py", "args": ["{file:s.py}", "a"], "files": {"s.py": "import sys; print('ran', sys.argv[1], input())"},
               "stdin": "typed"}
        self.assertIn("switched off", self.send("job", **run)["error"])
        self.cfg["app_scripts"] = ["py"]
        r = self.send("job", **run)
        self.assertEqual(r["result"]["stdout_tail"].strip(), "ran a typed", r)
        self.assertEqual(self.send("job", **{**run, "files": {"../s.py": "1"}})["status"], "error")
        self.assertEqual(self.send("job", script="x", files={"a.py": "1"})["status"], "error")

    def test_a_shell_is_never_opened_or_closed(self):
        self.cfg["app_console"] = ["py"]
        for action in ("open", "close"):
            self.assertIn("no window", self.send("app", action=action, name="py")["error"])


class Adding(unittest.TestCase):
    def test_what_runs_anything(self):
        for n in ("cmd.exe", "PowerShell.exe", "pwsh.exe", "python3.12.exe", "node.exe", "x.bat", "x.cmd", "bash.exe"):
            self.assertTrue(probe.runs_anything(n), n)
        for n in ("ffmpeg.exe", "Nuke15.1.exe", "hython.exe", "nodepad.exe", "commander.exe"):
            self.assertFalse(probe.runs_anything(n), n)

    def test_only_with_a_clear_yes(self):
        with tempfile.TemporaryDirectory() as d:
            s = Settings(Path(d) / "home")
            shell, tool = Path(d) / "powershell.exe", Path(d) / "tool.exe"
            shell.write_text("x")
            tool.write_text("x")
            for yes in (False, None, "true", 1):
                with self.assertRaises(ValueError):
                    s.add_program("shell", str(shell), yes)
            s.add_program("shell", str(shell), True)
            s.add_program("tool", str(tool))
            self.assertEqual(s.data["script_programs"], ["shell"])
            with self.assertRaises(ValueError):
                s.set_program_scripts("shell", False)
            s.set_program_scripts("tool", True)
            s.add_program("tool", str(tool))        # added again without the box: off again
            s.remove_program("shell")
            self.assertEqual(s.data["script_programs"], [])
            os.remove(tool)


if __name__ == "__main__":
    unittest.main()
