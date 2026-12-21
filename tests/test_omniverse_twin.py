# SPDX-License-Identifier: GPL-3.0-or-later
"""Managed twin specification, gateway contract and optional real OpenUSD tests."""
import unittest
from test_omniverse import load, adapter, client, mcpserver

twin = load("twin")
SID = "a" * 64
try:
    from pxr import Sdf, Usd, UsdGeom
except ImportError:
    Usd = None


class TwinSpec(unittest.TestCase):
    def test_demo_geometry(self):
        ops = twin.demo_ops()
        twin.validate_ops(ops)
        seen = set()
        for op in ops:
            p = op["path"]
            self.assertNotIn(p, seen)
            if "/" in p:
                self.assertIn(p.rsplit("/", 1)[0], seen)
            seen.add(p)
        self.assertGreater(len(ops), 85)
        for station in twin.STATIONS:
            self.assertIn(f"Machines/{station}/Indicator", seen)
        self.assertIn("Products/Parcel5", seen)

    def test_simulated_telemetry(self):
        self.assertEqual(twin.simulated_readings(0)["Vision"]["state"], "normal")
        self.assertEqual(twin.simulated_readings(12)["Vision"]["state"], "warning")
        self.assertEqual(twin.simulated_readings(15)["Vision"]["state"], "alarm")
        self.assertEqual(twin.simulated_readings(20)["Vision"]["state"], "normal")
        self.assertEqual(twin.simulated_readings(15), twin.simulated_readings(15))

    def test_invalid_operations(self):
        good = {"op": "create", "kind": "cube", "path": "Bench"}
        for bad in (
            [{**good, "path": "../World"}], [{**good, "path": "/World"}],
            [{**good, "path": "Materials/Bad"}], [{**good, "kind": []}],
            [{**good, "scale": [0, 1, 1]}], [{**good, "position": [float("nan"), 0, 0]}],
            [{**good, "color": [1.1, 0, 0]}], [{**good, "script": "bad"}],
            [{"op": "delete", "path": "Bench"}], [good] * 251,
        ):
            with self.subTest(bad=bad[:1]), self.assertRaises(ValueError):
                twin.validate_ops(bad)
        twin.validate_ops([good, {"op": "update", "path": "Bench", "color": [.1, .2, .3]}])

    def test_gateway_contract(self):
        self.assertEqual(adapter.validate("omniverse", {"action": "shot"}), ("shot", {}))
        self.assertIsNone(mcpserver.refuse(["omniverse", "shot"], True))
        for action, params in (
            ("build", {}), ("tick", {"step": 15}), ("frame", {"prim": "/StudiohandTwin"}),
            ("edit", {"ops": [{"op": "create", "kind": "group", "path": "Test"}]}), ("undo", {}),
        ):
            p = {"action": action, "stage_id": SID, "why": "test", **params}
            self.assertEqual(adapter.validate("omniverse_edit", p)[0], action)
            with self.assertRaises(ValueError):
                adapter.validate("omniverse", p)
            self.assertTrue(mcpserver.refuse(["omniverse", action], True))
        export = {"action": "export", "stage_id": SID, "why": "test", "dest": "@/final/twin.usda"}
        self.assertEqual(adapter.validate("omniverse_file", export), ("export", {"stage_id": SID}))
        with self.assertRaises(ValueError):
            adapter.validate("omniverse_file", {**export, "dest": "test.exe"})
        with self.assertRaises(ValueError):
            adapter.validate("omniverse_edit", {"action": "tick", "step": -1, "why": "x", "stage_id": SID})
        args = client.build_parser().parse_args(["omniverse", "tick", "--step", "15", "--stage-id", SID, "--why", "test"])
        self.assertEqual(args.step, 15)


@unittest.skipUnless(Usd is not None, "OpenUSD bindings unavailable")
class RealUSD(unittest.TestCase):
    def test_transaction_export_undo_and_collision(self):
        stage = Usd.Stage.CreateInMemory()
        UsdGeom.SetStageUpAxis(stage, UsdGeom.Tokens.y)
        UsdGeom.SetStageMetersPerUnit(stage, .01)
        UsdGeom.Xform.Define(stage, "/Unrelated")
        api = twin.ManagedTwin()
        result = api.transact(stage, SID, twin.demo_ops(), demo=True)
        self.assertGreater(result["prim_count"], 85)
        self.assertFalse(stage.GetRootLayer().GetPrimAtPath(twin.ROOT))
        prim = stage.GetPrimAtPath(twin.ROOT + "/Machines/Vision")
        self.assertEqual(prim.GetAttribute("studiohand:state").Get(), "normal")
        api.transact(stage, SID, [], tick=15)
        self.assertEqual(prim.GetAttribute("studiohand:state").Get(), "alarm")
        export = Sdf.Layer.CreateAnonymous()
        self.assertTrue(export.ImportFromString(api.export(stage, SID)))
        copy = Usd.Stage.Open(export)
        self.assertEqual(copy.GetDefaultPrim().GetPath().pathString, twin.ROOT)
        before = api.export(stage, SID)
        with self.assertRaises(ValueError):
            api.transact(stage, SID, [{"op":"create","path":"NoParent/Child","kind":"cube"}])
        self.assertEqual(api.export(stage, SID), before)
        api.undo(stage, SID)
        self.assertEqual(prim.GetAttribute("studiohand:state").Get(), "normal")
        api.undo(stage, SID)
        self.assertFalse(stage.GetPrimAtPath(twin.ROOT))
        self.assertTrue(stage.GetPrimAtPath("/Unrelated"))
        UsdGeom.Xform.Define(stage, twin.ROOT)
        with self.assertRaises(ValueError):
            api.transact(stage, SID, twin.demo_ops(), demo=True)


if __name__ == "__main__":
    unittest.main()
