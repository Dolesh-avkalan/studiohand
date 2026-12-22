# SPDX-License-Identifier: GPL-3.0-or-later
"""Optional round-trip tests with FreeCAD's real Python modules.

Run with a Python matching FreeCAD and its module directory on PYTHONPATH.
No GUI/desktop needed. No external model or user documents touched.
"""
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "freecad_addon"))
import studiohand_freecad as addon

try:
    import FreeCAD as App
    import Part
except ImportError:
    App = None


@unittest.skipUnless(App is not None, "FreeCAD Python modules unavailable")
class NativeRoundTrip(unittest.TestCase):
    def test_geometry_and_native_document_roundtrips(self):
        with tempfile.TemporaryDirectory() as directory:
            original = set(App.listDocuments())
            try:
                source = App.newDocument("StudiohandRoundTrip")
                box = source.addObject("Part::Feature", "Box")
                box.Shape = Part.makeBox(20, 30, 40)
                source.recompute()
                bridge = addon.Commands(App, SimpleNamespace(
                    Selection=SimpleNamespace(getSelection=lambda: [])), directory)
                for ext in (".step", ".stp", ".iges", ".igs", ".brep", ".brp",
                            ".stl", ".obj", ".ply", ".off"):
                    with self.subTest(format=ext):
                        App.setActiveDocument(source.Name)
                        path = str(Path(directory) / ("box" + ext))
                        out = bridge.run({"action": "export", "path": path, "objects": ["Box"]})
                        self.assertGreater(out["files"][0]["bytes"], 0)
                        target = App.newDocument("RoundTrip" + ext[1:])
                        result = bridge.run({"action": "import", "path": path, "document": target.Name})
                        self.assertGreater(result["count"], 0)
                        geometry = result["added"][0].get("shape") or result["added"][0].get("mesh")
                        self.assertIsNotNone(geometry)
                        for actual, expected in zip(geometry["bounds_mm"], (20, 30, 40)):
                            self.assertAlmostEqual(actual, expected, places=4)
                        if "volume_mm3" in geometry and ext not in (".iges", ".igs"):
                            self.assertTrue(geometry["valid"])
                            self.assertAlmostEqual(geometry["volume_mm3"], 24000, places=2)
                        self.assertTrue(bridge.run({"action": "validate"})["valid"])
                App.setActiveDocument(source.Name)
                path = str(Path(directory) / "box.FCStd")
                bridge.run({"action": "save", "path": path})
                target = App.newDocument("RoundTripNative")
                result = bridge.run({"action": "import", "path": path, "document": target.Name})
                self.assertEqual(result["count"], 1)
                self.assertEqual(result["added"][0]["name"], "Box")
            finally:
                for name in set(App.listDocuments()) - original:
                    App.closeDocument(name)
