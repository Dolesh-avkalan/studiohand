# SPDX-License-Identifier: GPL-3.0-or-later
import json
import sys
import unittest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "gateway"))
import worker_tools as wt

class AutonomousBlender(unittest.TestCase):
    def test_explicit_auto_exec(self):
        grant = {"name":"edit_scene","command":"exec","description":"Edit model",
                 "mode":"auto","parameters":{"code":{"description":"Blender Python"}}}
        grants = wt.validate([grant], {"exec":"B"})
        selected, payload = wt.parse(json.dumps({"tool":"edit_scene","arguments":{"code":"print(1)"},
                                                 "summary":"Checking geometry."}),grants)
        self.assertEqual(selected["mode"], "auto")
        self.assertEqual(payload["code"], "print(1)")
        self.assertEqual(payload.pop("_public_summary"), "Checking geometry.")
        self.assertNotIn("_public_summary",payload)
        # Existing action format remains supported.
        _, payload = wt.parse('{"tool":"edit_scene","arguments":{"code":"print(1)"}}',grants)
        self.assertEqual(payload, {"code":"print(1)"})

    def test_other_dynamic_auto_grants_still_require_review(self):
        grant = {"name":"edit","command":"run_and_verify","description":"edit",
                 "mode":"auto","parameters":{"code":{"description":"script"}}}
        with self.assertRaises(ValueError):
            wt.validate([grant], {"run_and_verify":"B"})
        grant["command"] = "job"
        with self.assertRaises(ValueError):
            wt.validate([grant], {"job":"C"})

    def test_default_remains_review(self):
        grant = {"name":"edit","command":"exec","description":"edit",
                 "parameters":{"code":{"description":"script"}}}
        self.assertEqual(wt.validate([grant],{"exec":"B"})["edit"]["mode"],"review")
