# SPDX-License-Identifier: GPL-3.0-or-later
"""FreeCAD GUI bridge: offline fake document/Qt plus real local authenticated transport."""
import importlib.util
import json
import os
import sys
import tempfile
import threading
import time
import types
import unittest
from pathlib import Path
from unittest.mock import patch
import http.client

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT / "gateway"), str(ROOT / "client"), str(ROOT / "freecad_addon")]
import gateway as gw
import freecad_bridge as adapter
import studiohand_freecad as addon
import client
import freecadcli
import mcpserver


class FakeDoc:
    def __init__(self, name="Design"):
        self.Name = self.Label = name
        self.FileName = ""
        self.Objects = []
        self.UndoCount = 0
        self.RedoCount = 0
        self.events = []

    def openTransaction(self, name):
        self.events.append(("begin", name))

    def recompute(self):
        self.events.append("recompute")

    def commitTransaction(self):
        self.events.append("commit")
        self.UndoCount += 1

    def abortTransaction(self):
        self.events.append("abort")

    def undo(self):
        self.events.append("undo")
        self.UndoCount -= 1
        self.RedoCount += 1

    def redo(self):
        self.events.append("redo")
        self.RedoCount -= 1
        self.UndoCount += 1

    def getObject(self, name):
        return next((o for o in self.Objects if o.Name == name), None)

    def saveAs(self, path):
        Path(path).write_text("FAKE FREECAD FILE")
        self.FileName = path


class FakeApp:
    def __init__(self):
        self.ActiveDocument = FakeDoc()
        self.docs = {"Design": self.ActiveDocument}

    def Version(self):
        return ["1", "0", "0"]

    def listDocuments(self):
        return self.docs

    def getDocument(self, name):
        return self.docs[name]

    def newDocument(self, name):
        self.ActiveDocument = self.docs[name] = FakeDoc(name)
        return self.ActiveDocument

    def setActiveDocument(self, name):
        self.ActiveDocument = self.docs[name]

    def getImportType(self):
        return {"DXF": ["importDXF", "importDXF"], "py": "FreeCADGui",
                "FCMacro": "FreeCADGui", "stl": ["Mesh"]}

    def getExportType(self):
        return {"DXF": ["importDXF", "TechDrawGui"], "stl": ["Fem", "Mesh"]}

    def openDocument(self, path):
        doc = self.newDocument("Opened")
        doc.FileName = path
        return doc


class FakeView:
    def __init__(self):
        self.events = []

    def viewAxonometric(self):
        self.events.append("iso")

    def fitAll(self):
        self.events.append("fit")

    def saveImage(self, path, width, height, background):
        Path(path).write_bytes(b"\x89PNG\r\n\x1a\nFAKE")


class Commands(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.app = FakeApp()
        self.view = FakeView()
        gui = types.SimpleNamespace(
            activeDocument=lambda: types.SimpleNamespace(activeView=lambda: self.view),
            Selection=types.SimpleNamespace(getSelection=lambda: []))
        self.cmd = addon.Commands(self.app, gui, self.tmp.name)
        imports = patch.dict(sys.modules, {"Part": types.ModuleType("Part"), "Sketcher": types.ModuleType("Sketcher")})
        imports.start()
        self.addCleanup(imports.stop)

    def test_status_and_new_do_not_close_original(self):
        self.assertEqual(self.cmd.run({"action": "status"})["document"]["name"], "Design")
        self.cmd.run({"action": "new", "name": "Bracket"})
        self.assertEqual(set(self.app.docs), {"Design", "Bracket"})

    def test_live_code_recomputes_and_commits(self):
        out = self.cmd.run({"action": "exec", "code": "doc.Label = 'Changed'; result = 42; print('Hello')",
                            "why": "test"})
        self.assertEqual(out["result"], 42)
        self.assertEqual(out["stdout"], "Hello\n")
        self.assertEqual(self.app.ActiveDocument.Label, "Changed")
        self.assertEqual(self.app.ActiveDocument.events, [("begin", "Studiohand: test"), "recompute", "commit"])
        self.cmd.run({"action": "undo"})
        self.assertIn("undo", self.app.ActiveDocument.events)
        self.cmd.run({"action": "redo"})
        self.assertIn("redo", self.app.ActiveDocument.events)

    def test_failed_script_aborts_transaction(self):
        with self.assertRaises(RuntimeError):
            self.cmd.run({"action": "exec", "code": "raise RuntimeError('broken')"})
        self.assertEqual(self.app.ActiveDocument.events[-1], "abort")

    def test_document_guard(self):
        self.app.newDocument("Other")
        with self.assertRaisesRegex(ValueError, "active document changed"):
            self.cmd.run({"action": "exec", "document": "Design", "code": "result=1"})

    def test_view_and_shot(self):
        self.cmd.run({"action": "view", "view": "iso", "fit": True})
        self.assertEqual(self.view.events, ["iso", "fit"])
        import base64
        self.assertTrue(base64.b64decode(self.cmd.run({"action": "shot"})["_screenshot_b64"]).startswith(b"\x89PNG"))

    def test_save_and_export_explicit_objects(self):
        dest = Path(self.tmp.name) / "version.FCStd"
        self.cmd.run({"action": "save", "path": str(dest)})
        with self.assertRaisesRegex(ValueError, "exists"):
            self.cmd.run({"action": "save", "path": str(dest)})
        obj = types.SimpleNamespace(Name="Body")
        self.app.ActiveDocument.Objects = [obj]
        export = Path(self.tmp.name) / "model.step"
        importer = types.SimpleNamespace(export=lambda objects, path: Path(path).write_bytes(b"STEP"))
        with patch.dict(sys.modules, {"Import": importer}):
            out = self.cmd.run({"action": "export", "path": str(export), "objects": ["Body"]})
        self.assertEqual(out["objects"], ["Body"])
        self.assertTrue(export.is_file())


    def test_formats_and_activate(self):
        result = self.cmd.run({"action": "formats"})
        self.assertEqual(result["import"][".dxf"], ["importDXF"])
        self.assertEqual(result["export"][".stl"], ["Mesh", "Fem"])
        self.assertNotIn(".py", result["import"])
        self.assertNotIn(".fcmacro", result["import"])
        self.assertEqual(result["import"][".fcstd"], ["native merge"])
        self.app.newDocument("Other")
        self.cmd.run({"action": "activate", "name": "Design"})
        self.assertEqual(self.app.ActiveDocument.Name, "Design")

    def test_import_is_an_undoable_transaction(self):
        doc = self.app.ActiveDocument
        path = Path(self.tmp.name) / "object.dxf"
        path.write_bytes(b"DXF")
        def insert(path, target):
            self.assertEqual(target, doc.Name)
            doc.Objects.append(types.SimpleNamespace(Name="Imported", Label="Imported",
                               TypeId="Part::Feature"))
        with patch.dict(sys.modules, {"importDXF": types.SimpleNamespace(insert=insert)}):
            out = self.cmd.run({"action": "import", "path": str(path), "handler": "importDXF"})
            self.assertEqual(out["count"], 1)
            self.assertEqual(out["added"][0]["name"], "Imported")
            self.assertEqual(doc.events[-1], "commit")
            with self.assertRaisesRegex(ValueError, "not registered"):
                self.cmd.run({"action": "import", "path": str(path), "handler": "os"})
        with patch.dict(sys.modules, {"importDXF": types.SimpleNamespace(insert=lambda *a: None)}):
            with self.assertRaisesRegex(ValueError, "did not add"):
                self.cmd.run({"action": "import", "path": str(path)})
            self.assertEqual(doc.events[-1], "abort")

    def test_multi_file_export_no_overwrite_of_sidecar(self):
        obj = types.SimpleNamespace(Name="Body", Visibility=True)
        self.app.ActiveDocument.Objects = [obj]
        dest = Path(self.tmp.name) / "model.obj"
        sidecar = dest.with_suffix(".mtl")
        def export(objects, path):
            self.assertEqual(objects, [obj])
            p = Path(path)
            p.write_bytes(b"OBJ")
            p.with_suffix(".mtl").write_bytes(b"MTL")
        with patch.dict(sys.modules, {"Mesh": types.SimpleNamespace(export=export)}):
            result = self.cmd.run({"action": "export", "path": str(dest), "all": True})
            self.assertEqual(len(result["files"]), 2)
            self.assertEqual(sidecar.read_bytes(), b"MTL")
            dest.write_bytes(b"existing")
            with self.assertRaisesRegex(ValueError, "sidecar already exists"):
                self.cmd.run({"action": "export", "path": str(dest), "all": True, "overwrite": True})
            self.assertEqual(dest.read_bytes(), b"existing")


class Gateway(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.cfg = {**gw.DEFAULTS, "_config_dir": str(root / "home"), "project_root": str(root / "project"),
                    "managed_root": str(root / "project"), "apps": {"cad": r"C:\Program Files\FreeCAD 26.3\bin\FreeCAD.exe"},
                    "app_scripts": ["cad"]}
        (root / "project").mkdir()
        (root / "home").mkdir()

    def run_cmd(self, ctype, **payload):
        return gw.handle(self.cfg, {"type": ctype, "project": "demo", "payload": payload}, "cad-test")[0]

    def test_read_cannot_execute_or_save(self):
        with patch.object(adapter, "call") as call:
            for action in ("exec", "undo", "new", "save", "export"):
                self.assertEqual(self.run_cmd("freecad", action=action)["status"], "error")
            call.assert_not_called()

    def test_exec_permission_and_pause(self):
        self.cfg["app_scripts"] = []
        with patch.object(adapter, "call") as call:
            self.assertIn("disabled", self.run_cmd("freecad_edit", action="exec", code="result=1")["error"])
            self.cfg["app_scripts"] = ["cad"]
            self.cfg["_paused"] = lambda: True
            self.assertIn("paused", self.run_cmd("freecad_edit", action="exec", code="result=1")["error"])
            call.assert_not_called()

    def test_approval_refusal(self):
        self.cfg["_approve"] = lambda *args: "The person said no"
        with patch.object(adapter, "call") as call:
            self.assertIn("said no", self.run_cmd("freecad_edit", action="exec", code="result=1")["error"])
            call.assert_not_called()

    def test_file_paths_vetted(self):
        requests = []
        def call(home, payload):
            requests.append(payload)
            if payload["action"] == "status":
                return {"document": {"name": "Design", "file": None}}
            if payload["action"] == "formats":
                return {"import": {".dxf": ["importDXF"]}, "export": {".dxf": ["importDXF"]}}
            return {"path": payload["path"]}
        with patch.object(adapter, "call", side_effect=call):
            result = self.run_cmd("freecad_file", action="save", path="@/final/model.FCStd")
            self.assertEqual(result["status"], "ok", result)
            self.assertEqual(requests[-1]["document"], "Design")
            self.assertTrue(requests[-1]["path"].endswith("model.FCStd"))
            bad = self.run_cmd("freecad_file", action="save",
                               path=str(Path(self.cfg["_config_dir"]) / "bad.FCStd"))
            self.assertEqual(bad["status"], "error")
            self.assertEqual(requests[-1]["action"], "status")
            bad = self.run_cmd("freecad_file", action="export", path="@/final/bad.exe")
            self.assertEqual(bad["status"], "error")

    def test_dynamic_import_dispatch_and_permissions(self):
        src = Path(self.cfg["project_root"]) / "input.dxf"
        src.write_bytes(b"DXF")
        def call(home, payload):
            if payload["action"] == "status":
                return {"document": {"name": "Design", "file": None}}
            if payload["action"] == "formats":
                return {"import": {".dxf": ["importDXF"]}, "export": {}}
            return payload
        with patch.object(adapter, "call", side_effect=call) as fn:
            result = self.run_cmd("freecad_file", action="import", path=str(src))
            self.assertEqual(result["status"], "ok", result)
            self.assertEqual(fn.call_args.args[1]["handler"], "importDXF")
            self.assertEqual(fn.call_args.args[1]["document"], "Design")
            self.assertEqual(self.run_cmd("freecad_file", action="import", path=str(src), handler="os")["status"], "error")
            self.assertEqual(self.run_cmd("freecad_file", action="import", path=str(src.with_suffix(".FCMacro")))["status"], "error")
            self.cfg["app_scripts"] = []
            self.assertIn("Allow scripts", self.run_cmd("freecad_file", action="import", path=str(src))["error"])
            self.assertEqual(self.run_cmd("freecad_file", action="import", path=str(src.with_suffix(".stl")))["status"], "error")

    def test_cli_formats_import_and_export(self):
        parser = client.build_parser()
        for action in ("formats", "validate"):
            kind, _ = freecadcli.build(parser.parse_args(["freecad", action]))
            self.assertEqual(kind, "freecad")
            self.assertIsNone(mcpserver.refuse(["freecad", action], True))
        kind, payload = freecadcli.build(parser.parse_args(["freecad", "import", "@/input/model.dxf", "--handler", "importDXF"]))
        self.assertEqual(kind, "freecad_file")
        self.assertEqual(payload["handler"], "importDXF")
        self.assertIsNotNone(mcpserver.refuse(["freecad", "import", "model.dxf"], True))
        kind, payload = freecadcli.build(parser.parse_args(["freecad", "export", "@/final/model.stl", "--all"]))
        self.assertTrue(payload["all"])

    def test_screenshot_routed_to_existing_picture_channel(self):
        with patch.object(adapter, "call", return_value={"_screenshot_b64": "eA==", "document": {}}):
            r = self.run_cmd("freecad", action="shot")
        self.assertEqual(r["_screenshot_b64"], "eA==")
        self.assertNotIn("_screenshot_b64", r["result"])

    def test_cli_and_mcp_routing(self):
        parser = client.build_parser()
        kind, payload = freecadcli.build(parser.parse_args(["freecad", "exec", "--code", "result=42", "--document", "Design"]))
        self.assertEqual(kind, "freecad_edit")
        self.assertEqual(payload["document"], "Design")
        self.assertIsNone(mcpserver.refuse(["freecad", "inspect"], True))
        self.assertIsNotNone(mcpserver.refuse(["freecad", "exec", "--code", "result=42"], True))

    def test_installer_chooses_freecads_data_directory(self):
        home = Path(self.cfg["_config_dir"])
        result = adapter.prepare(home, ROOT)
        self.assertIn("runpy.run_path", result["command"])
        source = adapter.folder(home)
        self.assertTrue((source / "bridge.py").is_file())
        self.assertIn("App.getUserAppDataDir()", (source / "install.py").read_text())
        self.assertFalse((source / "endpoint.json").exists())  # only the live FreeCAD process makes a token


class FakeTimer:
    def __init__(self):
        self.timeout = types.SimpleNamespace(connect=lambda fn: None)

    def start(self, ms):
        pass

    def stop(self):
        pass


class Transport(unittest.TestCase):
    def test_auth_and_main_thread_queue(self):
        with tempfile.TemporaryDirectory() as root:
            called = []
            commands = types.SimpleNamespace(run=lambda payload: called.append(threading.get_ident()) or {"ok": True})
            bridge = addon.Bridge(commands, types.SimpleNamespace(QTimer=FakeTimer), root, port=0)
            try:
                port = bridge.server.server_port
                def post(token, origin=None):
                    c = http.client.HTTPConnection("127.0.0.1", port, timeout=4)
                    try:
                        headers = {"X-Studiohand-Token": token}
                        if origin:
                            headers["Origin"] = origin
                        c.request("POST", "/command", json.dumps({"action": "status"}), headers)
                        r = c.getresponse()
                        return r.status, json.loads(r.read())
                    finally:
                        c.close()
                self.assertEqual(post("wrong")[0], 403)
                self.assertEqual(post(bridge.token, "https://example.com")[0], 403)
                self.assertEqual(called, [])
                result = []
                worker = threading.Thread(target=lambda: result.append(post(bridge.token)))
                worker.start()
                for _ in range(100):
                    bridge.poll()  # in production this is FreeCAD's Qt GUI timer
                    if not worker.is_alive():
                        break
                    time.sleep(.02)
                worker.join(4)
                self.assertEqual(called, [threading.get_ident()])
                self.assertEqual(result[0][0], 200)
                self.assertEqual(result[0][1]["result"], {"ok": True})
            finally:
                bridge.close()
            self.assertFalse((Path(root) / "endpoint.json").exists())


if __name__ == "__main__":
    unittest.main(verbosity=1)
