# SPDX-License-Identifier: GPL-3.0-or-later
"""Gateway 8-status: status/ls tiers and payload injection (snapshot path, ls roots) — offline."""
import importlib.util
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location("gw8", str(ROOT / "gateway" / "gateway.py"))
gw = importlib.util.module_from_spec(spec)
spec.loader.exec_module(gw)


class Injection(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.cfg = {**gw.DEFAULTS, "project_root": str(self.tmp / "local"), "allow_tiers": ["A", "B", "C"],
                    "readable_roots": [str(self.tmp / "renders")]}
        self.sent = []

        def fake_call(host, port, payload, timeout):
            self.sent.append(payload)
            return {"status": "ok", "data": {"echo": True}}
        self._call, gw.call_addon = gw.call_addon, fake_call

    def tearDown(self):
        gw.call_addon = self._call

    def test_new_commands_are_tier_a(self):
        self.assertEqual(gw.TIERS["status"], "A")
        self.assertEqual(gw.TIERS["ls"], "A")

    def test_exec_gets_snapshot_path_inside_project_root(self):
        resp, tier = gw.handle(self.cfg, {"type": "exec", "project": "demo",
                                          "payload": {"code": "x = 1", "why": "t"}}, "id1")
        self.assertEqual(resp["status"], "ok")
        snap = self.sent[-1]["args"]["snapshot_path"]
        root = str(Path(self.cfg["project_root"]).resolve())
        self.assertTrue(snap.startswith(root), snap)
        self.assertIn("_auto", snap)
        self.assertTrue(snap.endswith(".blend"))

    def test_snapshot_can_be_disabled(self):
        cfg = {**self.cfg, "auto_snapshot": False}
        gw.handle(cfg, {"type": "exec", "project": "demo", "payload": {"code": "x = 1"}}, "id2")
        self.assertNotIn("snapshot_path", self.sent[-1]["args"])

    def test_rejected_code_never_reaches_blender(self):
        resp, _ = gw.handle(self.cfg, {"type": "exec", "project": "demo",
                                       "payload": {"code": "getattr(bpy, '__dict__')"}}, "id4")
        self.assertEqual(resp["status"], "error")
        self.assertEqual(self.sent, [])


if __name__ == "__main__":
    unittest.main(verbosity=1)
