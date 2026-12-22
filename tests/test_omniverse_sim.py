# SPDX-License-Identifier: GPL-3.0-or-later
"""Buffer encoding and bounded runtime unit contracts; Kit-native smoke is separate."""
import asyncio
import importlib
import struct
import sys
import types
import unittest
import zlib
from unittest.mock import patch
from test_omniverse import EXT, adapter, client, mcpserver

pkg = types.ModuleType("test_kit_package")
pkg.__path__ = [str(EXT)]
sys.modules[pkg.__name__] = pkg
cap = importlib.import_module(pkg.__name__ + ".capture")
sim = importlib.import_module(pkg.__name__ + ".simulation")
twin = importlib.import_module(pkg.__name__ + ".twin")
SID = "a"*64


class Capture(unittest.IsolatedAsyncioTestCase):
    async def test_buffer_capture(self):
        class Fake:
            async def wait_for_result(self, completion_frames):
                self.callback(bytes([10,20,30,255, 40,50,60,255]), 8, 2, 1, "RGBA8")
                return ["color"]
        def capture(vp, callback):
            c = Fake()
            c.callback = callback
            return c
        raw = await cap.capture_png("vp", capture)
        self.assertTrue(raw.startswith(b"\x89PNG"))
        self.assertEqual(struct.unpack(">II", raw[16:24]), (2,1))
        self.assertEqual(zlib.decompress(raw[41:-16]), bytes([0,10,20,30,40,50,60]))

    def test_bgra_and_bounds(self):
        raw = cap.encode_png(bytes([30,20,10,255]),1,1,"BGRA8")
        self.assertEqual(zlib.decompress(raw[41:-16]), bytes([0,10,20,30]))
        with self.assertRaises(ValueError):
            cap.copy_buffer(bytes(12), 12, 1, 1)
        with self.assertRaises(ValueError):
            cap.encode_png(bytes(4), 1,1,"RGBA16_FLOAT")
        image = cap.encode_png(bytes([125,130,135,255])*1920*1080,1920,1080,"RGBA8")
        w,h = struct.unpack(">II", image[16:24])
        self.assertLessEqual(w,1024)
        self.assertLessEqual(h,768)
        self.assertLess(len(image),3_500_000)


class RuntimeContracts(unittest.TestCase):
    def test_solver_gravity_and_collision(self):
        poses = {p: ([0,0,1.9],[0,0,0]) for p in sim.CRATES}
        sizes = {p:[.55,.55,.55] for p in sim.CRATES}
        engine = sim.BasicPhysics(poses, .32, sizes)
        for i in range(10):
            engine.step(sim.DT, i*sim.DT)
        self.assertLess(engine.positions()[sim.CRATES[0]][0][2],1.9)
        for i in range(180):
            engine.step(sim.DT, i*sim.DT)
        self.assertAlmostEqual(engine.positions()[sim.CRATES[0]][0][2],.595)
        twin.validate_ops(sim.physics_ops())
        self.assertEqual(len(sim.physics_ops()),5)

    def test_legacy_running_guard(self):
        state = {"running": False, "steps": 0}
        def attach(sid):
            state["running"] = True
            return True
        def detach(): state["running"] = False
        def step(dt, elapsed): state["steps"] += 1
        legacy = types.SimpleNamespace(attach_stage=attach, detach_stage=detach,
                                        simulate=step, fetch_results=lambda: None)
        physx = types.SimpleNamespace(is_running=lambda: state["running"])
        module = types.SimpleNamespace(get_physx_simulation_interface=lambda: legacy,
                                       get_physx_interface=lambda: physx)
        with patch.dict(sys.modules, {"omni.physx": module}):
            mode, get, acquire, release, advance, fetch = sim.native_api()
            self.assertEqual(mode, "legacy-running-guard")
            self.assertEqual(get(), 0)
            state["running"] = True
            self.assertEqual(get(), -2)
            with self.assertRaises(ValueError):
                acquire(42)
            state["running"] = False
            acquire(42)
            self.assertEqual(get(), 42)
            advance(1/60, 1/60)
            fetch()
            self.assertEqual(state["steps"], 1)
            release()
            self.assertEqual(get(), 0)

    def test_host_scope_refuses_other_physics_and_external_layers(self):
        layer = object()
        class Prim:
            def __init__(self, path, kind="Xform", schemas=(), owner=layer):
                self.path, self.kind, self.schemas, self.owner = path, kind, schemas, owner
            def GetPath(self): return self.path
            def GetTypeName(self): return self.kind
            def GetAppliedSchemas(self): return self.schemas
            def GetPrimStack(self): return [types.SimpleNamespace(layer=self.owner)]
        owned = [Prim("/World"), Prim(sim.PREFIX+"/Scene", "PhysicsScene"),
                 Prim(sim.PREFIX+"/Crate0", "Cube", ["PhysicsRigidBodyAPI"])]
        stage = types.SimpleNamespace(TraverseAll=lambda: owned)
        sim.host_physics_scope(stage, layer)
        owned.append(Prim("/World/Foreign", "Cube", ["PhysicsCollisionAPI"]))
        with self.assertRaisesRegex(ValueError, "non-Studiohand physics"):
            sim.host_physics_scope(stage,layer)
        owned.pop()
        owned[-1].owner = object()
        with self.assertRaisesRegex(ValueError, "non-Studiohand physics"):
            sim.host_physics_scope(stage,layer)

    def test_host_stage_id_uses_context_and_never_inserts(self):
        source = object()
        ctx = types.SimpleNamespace(get_stage=lambda: source, get_stage_id=lambda: 5678)
        usd = types.SimpleNamespace(get_context=lambda: ctx)
        omni = types.ModuleType("omni")
        omni.usd = usd
        pxr = types.ModuleType("pxr")
        pxr.UsdUtils = object()
        with patch.dict(sys.modules, {"omni": omni, "omni.usd": usd, "pxr": pxr}):
            self.assertEqual(sim.host_stage_id(source),5678)
            with self.assertRaisesRegex(ValueError,"exact current"):
                sim.host_stage_id(object())
            ctx.get_stage_id = lambda: 0
            with self.assertRaisesRegex(ValueError,"usable native stage ID"):
                sim.host_stage_id(source)

    def test_native_usd_output_only_accepts_rigid_body_changes(self):
        class FakeLayer:
            def __init__(self):
                self.pose, self.other = 1.4, "keep"
            def TransferContent(self, other):
                self.pose, self.other = other.pose, other.other
        class Context:
            def __init__(self, stage, layer): pass
            def __enter__(self): return self
            def __exit__(self, *err): pass
        pxr = types.ModuleType("pxr")
        pxr.Sdf = types.SimpleNamespace(Layer=types.SimpleNamespace(CreateAnonymous=lambda n: FakeLayer()))
        pxr.Usd = types.SimpleNamespace(EditContext=Context)
        layer = FakeLayer()
        digest = lambda l: str((l.pose, l.other))
        engine = sim.NativePhysics.__new__(sim.NativePhysics)
        engine.host_layer, engine.stage = layer, object()
        engine.record = {"digest":digest(layer)}
        with patch.dict(sys.modules, {"pxr":pxr}), patch.object(sim,"host_physics_scope"), \
                patch.object(sim,"_digest",digest), patch.object(sim,"native_output_signature",lambda l:l.other):
            engine._host_write(lambda: setattr(layer,"pose",.595))
            self.assertEqual(layer.pose,.595)
            self.assertEqual(engine.record["digest"],digest(layer))
            with self.assertRaisesRegex(ValueError,"unexpected USD edit"):
                engine._host_write(lambda: setattr(layer,"other","changed"))
            self.assertEqual(layer.other,"keep")
            self.assertEqual(engine.record["digest"],digest(layer))
            layer.other = "external edit"
            with self.assertRaisesRegex(ValueError,"outside native simulation"):
                engine._host_write(lambda: setattr(layer,"pose",0))
            self.assertEqual(layer.other,"external edit")
            self.assertEqual(layer.pose,.595)

    def test_physics_core_compatibility(self):
        state = {"attached": 0, "steps": 0}
        legacy = types.SimpleNamespace()  # older ownership method absent
        registry = types.SimpleNamespace(get_simulation_ids=lambda: [42],
                                         get_simulation_name=lambda i: "PhysX")
        def init(i, sid): state["attached"] = sid
        def close(i): state["attached"] = 0
        def advance(i, dt, t): state["steps"] += 1
        core = types.SimpleNamespace(get_attached_stage=lambda i: state["attached"],
                                      initialize=init, close=close, simulate=advance)
        physx = types.SimpleNamespace(get_physx_simulation_interface=lambda: legacy)
        umbrella = types.SimpleNamespace(get_physics_interface=lambda: registry,
                                          get_physics_simulation_interface=lambda: core)
        with patch.dict(sys.modules, {"omni.physx": physx, "omni.physics.core": umbrella}):
            mode, get, attach, detach, step, fetch = sim.native_api()
            self.assertEqual(mode, "physics-core")
            self.assertEqual(get(), 0)
            attach(1234)
            self.assertEqual(get(), 1234)
            step(1/60, 1/60)
            fetch()
            self.assertEqual(state["steps"],1)
            detach()
            self.assertEqual(get(),0)

    def test_permissions(self):
        self.assertEqual(adapter.validate("omniverse", {"action":"sim_status"}), ("sim_status",{}))
        self.assertIsNone(mcpserver.refuse(["omniverse","sim_status"],True))
        for name, p in (("physics_setup",{}), ("sim_start",{"engine":"basic","duration":12}),
                        ("sim_pause",{}), ("sim_resume",{}), ("sim_step",{"count":10}),
                        ("sim_stop",{}), ("sim_reset",{})):
            payload = {"action":name,"stage_id":SID,"why":"test",**p}
            self.assertEqual(adapter.validate("omniverse_edit",payload)[0], name)
            self.assertTrue(mcpserver.refuse(["omniverse",name],True))
            with self.assertRaises(ValueError):
                adapter.validate("omniverse",payload)
        for engine,duration in (("fake",10),("basic",121),("physx",True)):
            with self.assertRaises(ValueError):
                adapter.validate("omniverse_edit",{"action":"sim_start","stage_id":SID,"why":"test",
                                                      "engine":engine,"duration":duration})
        args = client.build_parser().parse_args(["omniverse","sim_start","--engine","basic","--duration","20"])
        self.assertEqual((args.engine,args.duration), ("basic",20))


try:
    from pxr import Usd, UsdPhysics
except ImportError:
    Usd = None


@unittest.skipUnless(Usd is not None,"OpenUSD unavailable")
class LiveUSD(unittest.TestCase):
    def test_native_scope_signature(self):
        from pxr import Gf
        stage = Usd.Stage.CreateInMemory()
        t = twin.ManagedTwin()
        t.transact(stage,SID,twin.demo_ops(),demo=True)
        t.transact(stage,SID,sim.physics_ops(),physics=True)
        layer = t.record["layer"]
        before = sim.native_output_signature(layer)
        with Usd.EditContext(stage,layer):
            crate = stage.GetPrimAtPath(twin.ROOT+"/Physics/Crate0")
            crate.GetAttribute("xformOp:translate").Set(Gf.Vec3d(0,0,1))
        self.assertEqual(before,sim.native_output_signature(layer))
        with Usd.EditContext(stage,layer):
            crate.GetAttribute("physics:mass").Set(3.)
        self.assertNotEqual(before,sim.native_output_signature(layer))

    def test_authored_schema_basic_runtime(self):
        stage = Usd.Stage.CreateInMemory()
        t = twin.ManagedTwin()
        t.transact(stage,SID,twin.demo_ops(),demo=True)
        t.transact(stage,SID,sim.physics_ops(),physics=True)
        prim = stage.GetPrimAtPath(twin.ROOT+"/Physics/Crate0")
        self.assertTrue(prim.HasAPI(UsdPhysics.RigidBodyAPI))
        rt = sim.Runtime()
        rt.start(stage,SID,t,"basic",30)
        rt.pause()
        rt.step_once(stage,SID,t,60)
        self.assertLess(rt.poses[sim.CRATES[0]][0][2],1.4)
        rt.resume()
        rt.finish(stage,SID,t)
        rt.reset(stage,SID,t)
        self.assertAlmostEqual(prim.GetAttribute("xformOp:translate").Get()[2],1.4)
        self.assertEqual(rt.state,"idle")


if __name__ == "__main__":
    unittest.main()
