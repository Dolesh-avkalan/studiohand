# SPDX-License-Identifier: GPL-3.0-or-later
import json, shutil, subprocess, sys, tempfile, unittest
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"gateway"))
import worker_cad as cad

FREECAD = shutil.which("freecadcmd") or (r"C:\Program Files\FreeCAD 26.3\bin\freecadcmd.exe" if Path(r"C:\Program Files\FreeCAD 26.3\bin\freecadcmd.exe").is_file() else None)

RING = {"nodes":[{"id":"outer","op":"cylinder","radius":10,"height":5},
                 {"id":"bore","op":"cylinder","radius":3,"height":7,"at":[0,0,-1]},
                 {"id":"ring","op":"cut","a":"outer","b":"bore"}],
        "parts":[{"id":"ring"}], "checks":[{"op":"bounds","id":"ring","size":[20,20,5],"tol":0.1},
                                                {"op":"empty","a":"ring","b":"bore"}]}

class CAD(unittest.TestCase):
    def test_validation(self):
        cad.validate(RING)
        for n in ({"id":"a","op":"python","code":"bad"}, {"id":"a","op":"box","size":[1,2,-3]}, {"id":"a","op":"cylinder","radius":1,"height":2,"axis":[0,0,0]}, {"id":"a","op":"cut","a":"a","b":"a"}):
            with self.assertRaises(ValueError): cad.validate({**RING,"nodes":[n]+RING["nodes"]})
    def test_trusted_acceptance(self):
        trusted={"parts":["ring"],"probes":[{"id":"Check_Bore","op":"cylinder","radius":3,"height":7,"at":[0,0,-1]}],"checks":[{"op":"empty","a":"ring","b":"Check_Bore"}]}
        merged=cad.acceptance(RING,trusted)
        self.assertEqual(merged["checks"][-1],trusted["checks"][0])
        with self.assertRaises(ValueError): cad.acceptance(RING,{**trusted,"parts":["other"]})
        with self.assertRaises(ValueError): cad.acceptance({**RING,"nodes":RING["nodes"]+trusted["probes"]},trusted)

    @unittest.skipUnless(FREECAD,"requires FreeCADCmd")
    def test_native_geometry(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp); script=root/"studiohand_native_acceptance.py"; script.write_text(cad.script(RING,root))
            p=subprocess.run([FREECAD,str(script)],cwd=root,stdin=subprocess.DEVNULL,capture_output=True,timeout=30)
            self.assertEqual(p.returncode,0,p.stderr)
            result=cad.verify(root)
            self.assertTrue(result["valid"] and result["reopened"])
            self.assertAlmostEqual(result["parts"]["ring"]["volume_mm3"], 455*3.141592653589793,places=5)
            self.assertEqual(result["parts"]["ring"]["solid_count"],1)
    @unittest.skipUnless(FREECAD,"requires FreeCADCmd")
    def test_invalid_geometry_not_published(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp); script=root/"studiohand_native_acceptance.py"
            spec=json.loads(json.dumps(RING)); spec["checks"][0]["size"][0]=999
            script.write_text(cad.script(spec,root)); subprocess.run([FREECAD,str(script)],cwd=root,stdin=subprocess.DEVNULL,capture_output=True,timeout=30)
            with self.assertRaisesRegex(ValueError,"Geometry acceptance failed"): cad.verify(root)
            self.assertFalse((root/"model.FCStd").exists())

if __name__=="__main__":unittest.main()
