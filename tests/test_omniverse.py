# SPDX-License-Identifier: GPL-3.0-or-later
"""Live bridge transport using a stand-in Kit update loop; no NVIDIA software needed."""
import asyncio
import base64
import importlib.util
import json
import socket
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT / "client"), str(ROOT / "gateway")]
import client
import gateway
import mcpserver
import omniverse_adapter as adapter

# Load the standard-library-only modules without importing Kit's entry point.
EXT = ROOT / "omniverse_addon/studiohand.omniverse/studiohand_omniverse"


def load(name):
    spec = importlib.util.spec_from_file_location(name, EXT / (name + ".py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


bridge = load("bridge")
stage_api = load("stage")


class FakePrim:
    def __init__(self, path, name):
        self.path, self.name = path, name

    def GetPath(self): return self.path
    def GetTypeName(self): return self.name
    def IsActive(self): return True
    def GetAttributes(self): return [SimpleNamespace(GetName=lambda: "test", GetTypeName=lambda: "float")]


class FakeStage:
    prims = [FakePrim("/World", "Xform"), FakePrim("/World/Cube", "Cube")]

    def GetRootLayer(self): return SimpleNamespace(identifier="sample.usda", GetDisplayName=lambda: "sample.usda")
    def GetSessionLayer(self): return SimpleNamespace(identifier="anonymous:abc")
    def Traverse(self): return iter(self.prims)
    def GetPrimAtPath(self, path): return next((p for p in self.prims if p.path == path), None)


class Validation(unittest.TestCase):
    def test_actions_and_tiers(self):
        self.assertEqual(adapter.validate("omniverse", {"action": "status"}), ("status", {}))
        for ctype, payload in (
            ("omniverse", {"action": "preview"}),
            ("omniverse_edit", {"action": "status"}),
            ("omniverse", {"action": "status", "url": "http://example.org"}),
            ("omniverse", {"action": "scene", "limit": True}),
            ("omniverse", {"action": "scene", "limit": 201}),
            ("omniverse", {"action": "exec"}),
            ("omniverse", {"action": ["status"]}),
            ("omniverse_edit", {"action": "preview", "stage_id": "a" * 64,
                                "name": "New", "shape": "cube", "position": [0, 0, 0], "size": 1}),
        ):
            with self.subTest(payload=payload), self.assertRaises(ValueError):
                adapter.validate(ctype, payload)
        edit = {"action": "preview", "stage_id": "a" * 64, "name": "New", "shape": "cube",
                "position": [0, 0, 0], "size": 1, "why": "preview"}
        self.assertEqual(adapter.validate("omniverse_edit", edit)[0], "preview")
        for pos in ([1e100, 0, 0], [10**1000, 0, 0], [float("nan"), 0, 0], ["0", 0, 0]):
            with self.assertRaises(ValueError):
                adapter.validate("omniverse_edit", {**edit, "position": pos})

    def test_mcp_read_only(self):
        for action in ("status", "scene", "inspect"):
            self.assertIsNone(mcpserver.refuse(["omniverse", action], True))
        self.assertTrue(mcpserver.refuse(["omniverse", "preview"], True))
        p = client.build_parser().parse_args(["omniverse", "scene", "--limit", "2"])
        self.assertEqual((p.action, p.limit), ("scene", 2))

    def test_stage_reads(self):
        api = stage_api.StageAPI(FakeStage)
        status = api.dispatch("status", {})
        self.assertEqual(status["protocol"], 1)
        self.assertEqual(status["stage"]["name"], "sample.usda")
        self.assertEqual(api.dispatch("scene", {"limit": 1})["prims"][0]["path"], "/World")
        self.assertTrue(api.dispatch("scene", {"limit": 1})["truncated"])
        self.assertFalse(api.dispatch("scene", {"limit": 2})["truncated"])
        self.assertEqual(api.dispatch("inspect", {"prim": "/World/Cube"})["attributes"][0]["name"], "test")
        with self.assertRaises(ValueError):
            api.dispatch("inspect", {"prim": "../not-a-prim"})
        self.assertIsNone(stage_api.StageAPI(lambda: None).dispatch("status", {})["stage"])

    def test_preview_targets_session_layer_and_refuses_collision(self):
        from contextlib import contextmanager
        from unittest.mock import Mock
        stage = FakeStage()
        api = stage_api.StageAPI(lambda: stage)
        sid = stage_api.stage_id(stage)
        layer = stage.GetSessionLayer()
        stage.GetSessionLayer = lambda: layer
        seen = []
        @contextmanager
        def edit_context(s, l):
            self.assertIs(s, stage)
            self.assertIs(l, layer)
            seen.append("session")
            yield
        geom = Mock()
        cube = SimpleNamespace(Define=Mock(return_value=geom))
        xform = Mock()
        pxr = SimpleNamespace(Gf=SimpleNamespace(Vec3d=lambda *p: p),
                              Usd=SimpleNamespace(EditContext=edit_context),
                              UsdGeom=SimpleNamespace(Cube=cube, Sphere=Mock(), Xformable=Mock(return_value=xform)))
        p = {"stage_id": sid, "name": "Demo", "shape": "cube", "position": [1, 2, 3], "size": 2}
        with patch.dict(sys.modules, {"pxr": pxr}):
            result = api.dispatch("preview", p)
            self.assertEqual(result["path"], "/StudiohandPreview_Demo")
            self.assertTrue(result["session_layer_only"])
            cube.Define.assert_called_once_with(stage, "/StudiohandPreview_Demo")
            geom.CreateSizeAttr.assert_called_once_with(2)
            xform.AddTranslateOp.return_value.Set.assert_called_once_with((1, 2, 3))
            self.assertEqual(seen, ["session"])
            stage.GetPrimAtPath = lambda path: FakePrim(path, "Cube")
            with self.assertRaisesRegex(ValueError, "already exists"):
                api.dispatch("preview", p)
            with self.assertRaisesRegex(ValueError, "stage changed"):
                api.dispatch("preview", {**p, "stage_id": "wrong"})
            cube.Define.assert_called_once()

    def test_bridge_ports_are_distinct(self):
        import freecad_bridge
        spec = importlib.util.spec_from_file_location(
            "freecad_port_test", ROOT / "freecad_addon/studiohand_freecad.py")
        freecad = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(freecad)
        self.assertEqual(freecad_bridge.PORT, freecad.PORT)
        self.assertEqual(adapter.PORT, bridge.PORT)
        self.assertNotEqual(freecad_bridge.PORT, adapter.PORT)

    def test_usd_export_without_file_size_limit(self):
        with tempfile.TemporaryDirectory() as root:
            cfg = {**gateway.DEFAULTS, "managed_root": root, "project_root": root,
                   "allow_tiers": ["A", "B", "C"], "max_file_mb": None}
            with patch.object(adapter, "run", return_value={"usda": "#usda 1.0\n"}):
                result, tier = gateway.handle(cfg, {"type": "omniverse_file",
                    "project": "demo", "payload": {"action": "export", "dest": "@/final/test.usda"}}, "test")
            self.assertEqual(tier, "C")
            self.assertEqual(result["status"], "ok", result)
            self.assertEqual(Path(result["result"]["path"]).read_text(), "#usda 1.0\n")

    def test_gateway_tier(self):
        cfg = {**gateway.DEFAULTS, "allow_tiers": ["A"]}
        result, tier = gateway.handle(cfg, {"type": "omniverse_edit", "payload": {"action": "preview"}}, "test")
        self.assertEqual(tier, "B")
        self.assertEqual(result["status"], "error")
        self.assertIn("not allowed", result["error"])


class ViewportCapture(unittest.IsolatedAsyncioTestCase):
    async def test_capture_png_suffix_and_completion_frames(self):
        expected = b"\x89PNG\r\n\x1a\n" + b"image"
        seen = []
        class Capture:
            async def wait_for_result(self, completion_frames):
                seen.append(completion_frames)
                await asyncio.sleep(.01)
                self.path.with_name("view_LdrColor.png").write_bytes(expected)
                return ["LdrColor"]
        def capture(vp, file_path):
            seen.append(vp)
            c = Capture()
            c.path = Path(file_path)
            return c
        util = SimpleNamespace(get_active_viewport=lambda: "viewport", capture_viewport_to_file=capture)
        with patch.dict(sys.modules, {"omni.kit.viewport.utility": util}):
            result = await stage_api.StageAPI(FakeStage)._shot_file()
        self.assertEqual(base64.b64decode(result["image_b64"]), expected)
        self.assertEqual(seen, ["viewport", 5])

    async def test_legacy_capture_signature_and_not_png(self):
        class Capture:
            async def wait_for_result(self):
                self.path.write_bytes(b"not a PNG")
        def capture(vp, file_path):
            c = Capture()
            c.path = Path(file_path)
            return c
        util = SimpleNamespace(get_active_viewport=lambda: "viewport", capture_viewport_to_file=capture)
        with patch.dict(sys.modules, {"omni.kit.viewport.utility": util}):
            with self.assertRaisesRegex(ValueError, "did not return a PNG"):
                await stage_api.StageAPI(FakeStage)._shot_file()


class LiveTransport(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.api = stage_api.StageAPI(FakeStage)
        self.bridge = bridge.Bridge(self.api, self.folder.name, port=0)
        self.bridge.start()
        self.addCleanup(self.bridge.stop)
        self.port = self.bridge.server.server_address[1]
        self.stop = threading.Event()
        self.update = threading.Thread(target=self.pump, daemon=True)
        self.update.start()
        self.addCleanup(self.stop.set)
        self.cfg = {**gateway.DEFAULTS, "_config_dir": self.folder.name}
        self.patcher = patch.object(adapter, "PORT", self.port)
        self.patcher.start()
        self.addCleanup(self.patcher.stop)

    def pump(self):
        while not self.stop.wait(0.01):
            self.bridge.update()

    def test_gateway_status_scene_inspect(self):
        for action, p in (("status", {}), ("scene", {"limit": 2}), ("inspect", {"prim": "/World"})):
            r, tier = gateway.handle(self.cfg, {"type": "omniverse", "payload": {"action": action, **p}}, "test")
            self.assertEqual((r["status"], tier), ("ok", "A"), r)
            self.assertNotIn(self.bridge.token, json.dumps(r))
        self.assertEqual(r["result"]["path"], "/World")

    def test_unauthenticated_request(self):
        with socket.create_connection(("127.0.0.1", self.port), timeout=2) as s:
            s.sendall(b'{"token":"bad","protocol":1,"action":"status","params":{}}\n')
            result = json.loads(s.makefile("rb").readline())
        self.assertEqual(result, {"ok": False, "error": "unauthorized"})

    def test_invalid_descriptor_and_disconnected(self):
        path = Path(self.folder.name) / "omniverse_bridge.json"
        path.unlink()
        with self.assertRaisesRegex(ValueError, "offline"):
            adapter.run(self.cfg, "omniverse", {"action": "status"})
        path.write_text(json.dumps({"protocol": 1, "port": 22, "token": "a" * 64}))
        with self.assertRaisesRegex(ValueError, "invalid"):
            adapter.run(self.cfg, "omniverse", {"action": "status"})

    def test_invalid_edit_stage(self):
        p = {"action": "preview", "stage_id": "a" * 64, "name": "New", "shape": "cube",
             "position": [0, 0, 0], "size": 1, "why": "Test stale stage"}
        with patch.dict(sys.modules, {"pxr": SimpleNamespace(Gf=None, Usd=None, UsdGeom=None)}):
            with self.assertRaisesRegex(ValueError, "stage changed"):
                adapter.run(self.cfg, "omniverse_edit", p)


if __name__ == "__main__":
    unittest.main()
