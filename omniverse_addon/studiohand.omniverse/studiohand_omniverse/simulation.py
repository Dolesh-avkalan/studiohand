# SPDX-License-Identifier: GPL-3.0-or-later
"""Bounded real-time physics; publishes only into the owned twin layer."""
import math
import time

from .twin import ROOT, STATIONS, HISTORY, author_ops, _digest, _transform, simulated_readings

PREFIX = ROOT + "/Physics"
CRATES = [f"Physics/Crate{i}" for i in range(3)]
DT = 1 / 60
MAX_SECONDS = 120


def physics_ops():
    ops = [{"op": "create", "path": "Physics", "kind": "group"}]
    ops.append({"op": "create", "path": "Physics/Tray", "kind": "cube", "position": [0, 2.45, .16],
                "scale": [4.1, 1.35, .32], "rotation": [0,0,0], "color": [.23, .29, .32], "metallic": .4})
    for i, p in enumerate(CRATES):
        ops.append({"op": "create", "path": p, "kind": "cube",
                    "position": [-1.1 + i*1.1, 2.45, 1.4+i*.48],
                    "scale": [.55, .55, .55], "rotation": [0,0,0], "color": [.87, .51, .15]})
    return ops


def author_physics(stage):
    from pxr import Gf, UsdGeom, UsdPhysics
    scene = UsdPhysics.Scene.Define(stage, PREFIX + "/Scene")
    up = str(UsdGeom.GetStageUpAxis(stage))
    scene.CreateGravityDirectionAttr(Gf.Vec3f(0, -1, 0) if up == "Y" else Gf.Vec3f(0, 0, -1))
    scene.CreateGravityMagnitudeAttr(9.81 / UsdGeom.GetStageMetersPerUnit(stage))
    for path in ["Physics/Tray", *CRATES]:
        prim = stage.GetPrimAtPath(ROOT + "/" + path)
        col = UsdPhysics.CollisionAPI.Apply(prim)
        col.CreateCollisionEnabledAttr(True)
        col.CreateSimulationOwnerRel().SetTargets([scene.GetPath()])
        if path in CRATES:
            body = UsdPhysics.RigidBodyAPI.Apply(prim)
            body.CreateRigidBodyEnabledAttr(True)
            body.CreateKinematicEnabledAttr(False)
            body.CreateSimulationOwnerRel().SetTargets([scene.GetPath()])
            UsdPhysics.MassAPI.Apply(prim).CreateMassAttr(2.0)


def engine_available():
    try:
        from omni.physx import get_physx_simulation_interface
        return callable(get_physx_simulation_interface)
    except (ImportError, RuntimeError):
        return False


def native_timeline_playing():
    try:
        import omni.timeline
        return omni.timeline.get_timeline_interface().is_playing()
    except ImportError:
        return False


class BasicPhysics:
    """Independent, deliberately limited gravity/plane collision solver (not PhysX)."""
    def __init__(self, poses, tray_top, sizes):
        self.poses = {k: [list(p), [0.,0.,0.], list(r)] for k,(p,r) in poses.items()}
        self.floor = tray_top
        self.sizes = sizes

    def step(self, dt, elapsed):
        for path, (p, v, r) in self.poses.items():
            v[2] -= 9.81*dt
            p[2] += v[2]*dt
            bound = self.floor + self.sizes[path][2]/2
            if p[2] < bound:
                p[2] = bound
                v[2] = -v[2] * .20 if v[2] < -.25 else 0.

    def positions(self):
        return {k: (list(p), list(r)) for k,(p,v,r) in self.poses.items()}

    def close(self):
        pass


def native_api():
    """Resolve both old PhysX bindings and the newer physics-core umbrella API."""
    from omni.physx import get_physx_simulation_interface
    legacy = get_physx_simulation_interface()
    old = ("get_attached_stage", "attach_stage", "detach_stage", "simulate", "fetch_results")
    if all(callable(getattr(legacy, n, None)) for n in old):
        return ("legacy", legacy.get_attached_stage, legacy.attach_stage,
                legacy.detach_stage, legacy.simulate, legacy.fetch_results)
    # Some Kit builds expose the manual simulation interface without its
    # stage-ID getter. PhysX.is_running() explicitly covers both timeline
    # playback and manually attached stages, so it is a safe acquisition guard.
    try:
        from omni.physx import get_physx_interface
        physx = get_physx_interface()
        running = getattr(physx, "is_running", None)
    except (ImportError, RuntimeError):
        running = None
    if callable(running) and all(callable(getattr(legacy, n, None)) for n in old[1:]):
        owned = {"sid": None}

        def attached():
            if not running():
                owned["sid"] = None
                return 0
            return owned["sid"] if owned["sid"] is not None else -2

        def attach(sid):
            if running():
                raise ValueError("PhysX is already running; refusing to attach over another simulation")
            accepted = legacy.attach_stage(sid)
            if accepted is False:
                raise ValueError("PhysX refused to attach the private stage")
            if not running():
                # Clean up a successful acquisition that failed its postcondition.
                # We just verified idle and acquired on Kit's update thread.
                if accepted is True:
                    legacy.detach_stage()
                raise ValueError("PhysX did not report a running attached simulation")
            owned["sid"] = sid

        def detach():
            if owned["sid"] is not None and running():
                legacy.detach_stage()
            owned["sid"] = None

        return ("legacy-running-guard", attached, attach, detach,
                legacy.simulate, legacy.fetch_results)

    try:
        from omni.physics.core import get_physics_interface, get_physics_simulation_interface as get_core
        registry, core = get_physics_interface(), get_core()
        ids = [i for i in registry.get_simulation_ids()
               if "physx" in str(registry.get_simulation_name(i)).lower()]
        if len(ids) != 1:
            raise ValueError("cannot identify a unique registered PhysX simulation")
        sim_id = ids[0]
        getter = getattr(core, "get_attached_stage", None)
        if callable(getter):
            # Most umbrella methods use a registered simulation ID.
            try:
                getter(sim_id)
                get = lambda: getter(sim_id)
            except TypeError:
                getter()
                get = getter
        else:
            definition = registry.get_simulation(sim_id)
            getter = definition.simulation_fns.get_attached_stage
            if not callable(getter):
                raise ValueError("physics-core ownership probe unavailable")
            getter()
            get = getter
        if all(callable(getattr(core, name, None)) for name in ("initialize", "close", "simulate")):
            return ("physics-core", get, lambda sid: core.initialize(sim_id, sid),
                    lambda: core.close(sim_id), lambda dt,t: core.simulate(sim_id,dt,t), lambda: None)
        if all(callable(getattr(legacy, name, None)) for name in old[1:]):
            return ("legacy+physics-core ownership", get, legacy.attach_stage,
                    legacy.detach_stage, legacy.simulate, legacy.fetch_results)
        raise ValueError("no supported native physics stepping interface")
    except (ImportError, AttributeError, TypeError, RuntimeError) as exc:
        raise ValueError("PhysX API compatibility probe failed: " + str(exc)[:200]) from None


def native_diagnostic():
    diagnostic = {}
    try:
        mode, get, *_ = native_api()
        diagnostic.update(interface=mode, attached=get() not in (None, 0, -1, 2**64-1))
    except Exception as exc:
        diagnostic.update(interface=None, error=str(exc)[:300])
    try:
        from omni.physx import get_physx_interface, get_physx_simulation_interface
        legacy, physx = get_physx_simulation_interface(), get_physx_interface()
        diagnostic["legacy_methods"] = {n: callable(getattr(legacy,n,None)) for n in
            ("get_attached_stage","attach_stage","detach_stage","simulate","fetch_results")}
        diagnostic["physx_methods"] = {n: callable(getattr(physx,n,None)) for n in
            ("is_running","start_simulation","update_simulation","reset_simulation",
             "get_rigidbody_transformation","set_simulation_layer")}
    except Exception:
        pass
    return diagnostic


def host_physics_scope(stage, layer):
    """Refuse physics outside the exact set of managed collider/body prims."""
    allowed = {PREFIX + "/Scene", PREFIX + "/Tray", *[ROOT + "/" + p for p in CRATES]}
    for prim in stage.TraverseAll():
        path = str(prim.GetPath())
        schemas = [str(s).lower() for s in prim.GetAppliedSchemas()]
        typ = str(prim.GetTypeName()).lower()
        has_physics = typ.startswith(("physics", "physx")) or any(
            "physics" in schema or "physx" in schema for schema in schemas)
        if has_physics and (path not in allowed or any(spec.layer != layer for spec in prim.GetPrimStack())):
            raise ValueError("current host stage contains non-Studiohand physics: " + path)


def host_stage_id(source):
    import omni.usd
    from pxr import UsdUtils
    ctx = omni.usd.get_context()
    active = ctx.get_stage()
    if active is None or active != source:
        raise ValueError("native simulation requires the exact current Kit host stage")
    getter = getattr(ctx, "get_stage_id", None)
    sid = getter() if callable(getter) else UsdUtils.StageCache.Get().GetId(source).ToLongInt()
    if not isinstance(sid, int) or sid <= 0:
        raise ValueError("Kit host stage has no usable native stage ID")
    return sid


def native_output_signature(layer):
    """Hash all managed USD content except expected rigid-body output attributes."""
    from pxr import Sdf
    masked = Sdf.Layer.CreateAnonymous("StudiohandPhysicsGuard.usda")
    masked.TransferContent(layer)
    for path in CRATES:
        prim = masked.GetPrimAtPath(ROOT + "/" + path)
        if prim is None:
            raise ValueError("managed rigid-body prim disappeared")
        for prop in list(prim.properties):
            name = str(prop.name)
            if name.startswith("xformOp:") or name in ("xformOpOrder", "physics:velocity", "physics:angularVelocity"):
                prim.RemoveProperty(prop)
    return _digest(masked)


class NativePhysics:
    def __init__(self, source, record):
        layer = record["layer"]
        from pxr import Usd, UsdGeom, UsdUtils
        try:
            from omni.physx import get_physx_interface
        except ImportError:
            raise ValueError("PhysX is unavailable; enable omni.physx in Kit or explicitly choose basic")
        self.mode, self.attached, self.attach, self.detach, self.advance, self.fetch = native_api()
        self.physx = get_physx_interface()
        self.cache = UsdUtils.StageCache.Get()
        self.source_ids = (source.GetRootLayer().identifier, source.GetSessionLayer().identifier)
        self.stage = self.sid = None
        self.private_stage = False
        self.host_layer = None
        self.output_setting = None
        self.native_usd_output = False
        self.record = record
        self.simulation_layer_set = False
        if self.attached() not in (0, -1, 2**64-1, None):
            raise ValueError("PhysX already has an attached stage; stop native simulation before starting Studiohand physics")
        try:
            if self.mode == "legacy-running-guard":
                # Kit 111 EA2 restricts manual attachment to its exact host document.
                # Do not manufacture or substitute a stage ID. Refuse foreign bodies.
                host_physics_scope(source, layer)
                self.native_usd_output = not callable(getattr(self.physx, "get_rigidbody_transformation", None))
                if not self.native_usd_output:
                    try:
                        import carb.settings
                        from omni.physx.bindings._physx import SETTING_UPDATE_TO_USD
                        settings = carb.settings.get_settings()
                        if type(settings.get(SETTING_UPDATE_TO_USD)) is bool:
                            self.output_setting = (settings, SETTING_UPDATE_TO_USD)
                    except (ImportError, AttributeError, RuntimeError):
                        pass
                    if self.output_setting is None:
                        manual = getattr(self.physx, "update_simulation", None)
                        if callable(manual):
                            self.advance, self.fetch = manual, lambda: None
                        else:
                            self.native_usd_output = True
                self.stage = source
                self.host_layer = layer
                self.sid = host_stage_id(source)
                if self.native_usd_output:
                    # Minimal legacy bindings expose attach/simulate/fetch but no
                    # direct body pose getter. Let PhysX author its genuine USD
                    # output in the managed layer, with exact scope validation.
                    setter = getattr(self.physx, "set_simulation_layer", None)
                    if callable(setter):
                        setter(layer.identifier)
                        self.simulation_layer_set = True
                    self._host_write(lambda: self.attach(self.sid))
                else:
                    with Usd.EditContext(source, layer):
                        self.attach(self.sid)
            else:
                self.stage = Usd.Stage.CreateInMemory()
                self.private_stage = True
                UsdGeom.SetStageUpAxis(self.stage, UsdGeom.Tokens.z)
                UsdGeom.SetStageMetersPerUnit(self.stage, 1.)
                UsdGeom.Xform.Define(self.stage, ROOT)
                ops = physics_ops()
                for op in ops:
                    prim = source.GetPrimAtPath(ROOT + "/" + op["path"])
                    for field, attr in (("position","translate"),("rotation","rotateXYZ"),("scale","scale")):
                        attribute = prim.GetAttribute("xformOp:"+attr)
                        value = attribute.Get() if attribute else None
                        if value is not None:
                            op[field] = [float(x) for x in value]
                author_ops(self.stage, ops)
                author_physics(self.stage)
                self.cache.Insert(self.stage)
                self.sid = self.cache.GetId(self.stage).ToLongInt()
                self.attach(self.sid)
            if self.attached() != self.sid:
                raise ValueError("PhysX could not attach the selected simulation stage")
        except BaseException:
            self.close()
            raise

    def _source_unchanged(self):
        import omni.usd
        source = omni.usd.get_context().get_stage()
        return source is not None and (source.GetRootLayer().identifier,
                                      source.GetSessionLayer().identifier) == self.source_ids

    def _host_write(self, operation):
        from pxr import Sdf, Usd
        layer = self.host_layer
        if _digest(layer) != self.record["digest"]:
            raise ValueError("managed layer changed outside native simulation")
        before = Sdf.Layer.CreateAnonymous("StudiohandPhysicsBefore.usda")
        before.TransferContent(layer)
        # The edit context is temporary; no change to the user's selected layer.
        try:
            with Usd.EditContext(self.stage, layer):
                operation()
            host_physics_scope(self.stage, layer)
            if _digest(layer) != self.record["digest"] and native_output_signature(layer) != native_output_signature(before):
                raise ValueError("native simulation attempted an unexpected USD edit")
        except BaseException:
            if _digest(layer) != self.record["digest"]:
                layer.TransferContent(before)
            raise
        self.record["digest"] = _digest(layer)

    def step(self, dt, elapsed):
        if self.attached() != self.sid or not self._source_unchanged() or native_timeline_playing():
            raise ValueError("PhysX simulation ownership changed")
        if self.host_layer is not None:
            from pxr import Usd
            host_physics_scope(self.stage, self.host_layer)
            if self.native_usd_output:
                def native_step():
                    self.advance(dt, elapsed)
                    self.fetch()
                self._host_write(native_step)
                return
            # Restore the setting in the same update callback, even on failure.
            with Usd.EditContext(self.stage, self.host_layer):
                if self.output_setting is not None:
                    settings, key = self.output_setting
                    previous = settings.get(key)
                    settings.set(key, False)
                    try:
                        self.advance(dt, elapsed)
                        self.fetch()
                    finally:
                        settings.set(key, previous)
                else:
                    self.advance(dt, elapsed)
                    self.fetch()
        else:
            self.advance(dt, elapsed)
            self.fetch()

    def positions(self):
        from pxr import Gf, Usd, UsdGeom
        result = {}
        for path in CRATES:
            if self.native_usd_output:
                # Standard USD transform stack already expresses the pose in local
                # meters. This also avoids unnecessary matrix decomposition.
                prim = self.stage.GetPrimAtPath(ROOT + "/" + path)
                order = prim.GetAttribute("xformOpOrder").Get()
                if list(order or []) == ["xformOp:translate", "xformOp:rotateXYZ", "xformOp:scale"]:
                    local_p = prim.GetAttribute("xformOp:translate").Get()
                    local_r = prim.GetAttribute("xformOp:rotateXYZ").Get()
                    if local_p is not None and local_r is not None:
                        result[path] = ([float(x) for x in local_p], [float(x) for x in local_r])
                        continue
            if not self.native_usd_output and callable(getattr(self.physx, "get_rigidbody_transformation", None)):
                info = self.physx.get_rigidbody_transformation(ROOT + "/" + path)
            else:
                info = None
            if info and info.get("ret_val"):
                x,y,z,w = info["rotation"]
                rotation = Gf.Rotation(Gf.Quatd(w, Gf.Vec3d(x,y,z)))
                pos = info["position"]
            elif self.private_stage or self.native_usd_output:
                # Read genuine results from the stage populated by native fetch_results.
                prim = self.stage.GetPrimAtPath(ROOT + "/" + path)
                mat = UsdGeom.Xformable(prim).ComputeLocalToWorldTransform(Usd.TimeCode.Default())
                xf = Gf.Transform(mat)
                pos, rotation = xf.GetTranslation(), xf.GetRotation()
            else:
                raise ValueError("native PhysX did not return a live rigid-body pose: " + path)
            if self.host_layer is not None:
                # PhysX returns global stage coordinates. Convert them into the
                # owned twin's local meters/Z-up frame (host may be Y-up/cm).
                prim = self.stage.GetPrimAtPath(ROOT + "/" + path)
                parent = UsdGeom.Xformable(prim.GetParent()).ComputeLocalToWorldTransform(Usd.TimeCode.Default())
                inverse = parent.GetInverse()
                pos = inverse.Transform(Gf.Vec3d(*pos))
                local = Gf.Matrix4d(1.).SetRotate(rotation) * inverse
                rotation = Gf.Transform(local).GetRotation()
            xyz = rotation.Decompose(Gf.Vec3d(1,0,0), Gf.Vec3d(0,1,0), Gf.Vec3d(0,0,1))
            result[path] = ([float(v) for v in pos], [float(v) for v in xyz])
        return result

    def close(self):
        try:
            if self.sid is not None and self.attached() == self.sid:
                # Never detach after a context/timeline takeover.
                if self.mode != "legacy-running-guard" or (self._source_unchanged() and not native_timeline_playing()):
                    self.detach()
        finally:
            if self.simulation_layer_set and self._source_unchanged() and not native_timeline_playing():
                self.physx.set_simulation_layer("")
            if self.private_stage and self.stage is not None:
                self.cache.Erase(self.stage)
            self.sid = self.stage = None


class Runtime:
    def __init__(self):
        self.state = "idle"
        self.engine_name = None
        self.engine = None
        self.sid = None
        self.frame = self.telemetry_step = 0
        self.duration = 0
        self.before = None
        self.run_digest = None
        self.initial = {}
        self.initial_step = 0
        self.poses = {}
        self.last = self.accumulator = 0.
        self.error = None
        self.readings = None

    def status(self):
        return {"state": self.state, "engine": self.engine_name, "physx_available": engine_available(),
                "native_api": native_diagnostic() if engine_available() else None,
                "stage_id": self.sid, "elapsed_sim_seconds": round(self.frame*DT, 3),
                "duration_seconds": self.duration, "physics_steps": self.frame,
                "telemetry_step": self.telemetry_step, "simulated_telemetry": self.readings,
                "crate_poses_m": self.poses, "initial_crate_poses_m": self.initial, "error": self.error}

    def _release(self):
        if self.engine is not None:
            engine, self.engine = self.engine, None
            engine.close()

    def start(self, stage, sid, twin, engine, duration):
        if self.state in ("running", "paused"):
            raise ValueError("pause/resume, stop or reset the existing simulation first")
        if native_timeline_playing():
            raise ValueError("pause Kit's native timeline before using Studiohand simulation")
        r = twin._current(stage, sid)
        if not stage.GetPrimAtPath(PREFIX + "/Scene"):
            raise ValueError("run omniverse physics_setup first")
        if engine not in ("physx", "basic") or type(duration) is not int or not 1 <= duration <= MAX_SECONDS:
            raise ValueError("engine must be physx or basic; duration 1–120 seconds")
        required = [f"{ROOT}/Machines/{s}{suffix}" for s in STATIONS for suffix in ("", "/Indicator")]
        required += [PREFIX + "/Tray", *[ROOT + "/" + p for p in CRATES]]
        for path in required:
            prim = stage.GetPrimAtPath(path)
            if not prim or any(spec.layer != r["layer"] for spec in prim.GetPrimStack()):
                raise ValueError("simulation requires the complete unmodified managed factory prims")
        poses, sizes = {}, {}
        for path in CRATES:
            prim = stage.GetPrimAtPath(ROOT + "/" + path)
            poses[path] = ([float(v) for v in prim.GetAttribute("xformOp:translate").Get()],
                           [float(v) for v in prim.GetAttribute("xformOp:rotateXYZ").Get()])
            sizes[path] = [float(v) for v in prim.GetAttribute("xformOp:scale").Get()]
        tray = stage.GetPrimAtPath(PREFIX + "/Tray")
        top = float(tray.GetAttribute("xformOp:translate").Get()[2]) + float(tray.GetAttribute("xformOp:scale").Get()[2])/2
        before = r["layer"].ExportToString()
        self.engine = NativePhysics(stage, r) if engine == "physx" else BasicPhysics(poses, top, sizes)
        self.sid, self.engine_name, self.duration = sid, engine, duration
        self.before = before
        self.run_digest = r["digest"]
        r["undo"] = (r["undo"] + [self.before])[-HISTORY:]
        self.frame = 0
        self.initial_step = stage.GetPrimAtPath(ROOT).GetAttribute("studiohand:simulationStep").Get() or 0
        self.telemetry_step = self.initial_step
        self.poses, self.initial = poses, poses
        self.readings = simulated_readings(self.initial_step)
        self.error = None
        self.last, self.accumulator = time.monotonic(), 0.
        self.state = "running"
        return self.status()

    def update(self, stage, sid, twin):
        if self.state not in ("running", "paused"):
            return
        try:
            if sid != self.sid or stage is None:
                raise ValueError("active stage changed; stopped simulation")
            if native_timeline_playing():
                raise ValueError("native Kit timeline started; stopped Studiohand simulation")
            if self.state != "running":
                return
            now = time.monotonic()
            self.accumulator = min(.10, self.accumulator + max(0., now-self.last))
            self.last = now
            for _ in range(min(6, int(self.accumulator / DT))):
                self.accumulator -= DT
                self.frame += 1
                self.engine.step(DT, self.frame*DT)
                if getattr(self.engine, "native_usd_output", False):
                    self.run_digest = self.engine.record["digest"]
                if self.frame % 6 == 0:
                    self.publish(stage, sid, twin)
                if self.frame >= self.duration*60:
                    self.finish(stage, sid, twin)
                    break
        except Exception as exc:
            self.error = str(exc)[:300]
            self.state = "error"
            try:
                self._release()
            except Exception:
                pass

    def publish(self, stage, sid, twin):
        from pxr import Sdf, Usd
        r = twin._current(stage, sid)
        poses = self.engine.positions()
        # The prim stack check prevents overriding user-authored opinions in
        # stronger layers, including ones added while the simulation is running.
        paths = [ROOT + "/" + p for p in CRATES]
        paths += [f"{ROOT}/Machines/{n}{suffix}" for n in STATIONS for suffix in ("", "/Indicator")]
        paths += [f"{ROOT}/Products/{name}{i}" for name in ("Parcel","Label") for i in range(6)]
        for path in paths:
            prim = stage.GetPrimAtPath(path)
            if not prim or any(spec.layer != r["layer"] for spec in prim.GetPrimStack()):
                raise ValueError("a simulated crate has an external USD opinion")
        for p, rot in poses.values():
            if not all(math.isfinite(x) and abs(x) < 10000 for x in [*p,*rot]):
                raise ValueError("invalid physics transform")
        backup = Sdf.Layer.CreateAnonymous("StudiohandSimPublish.usda")
        backup.TransferContent(r["layer"])
        try:
            with Usd.EditContext(stage, r["layer"]):
                if not getattr(self.engine, "native_usd_output", False):
                    for path, (p, rot) in poses.items():
                        _transform(stage.GetPrimAtPath(ROOT+"/"+path), {"position": p, "rotation": rot})
                step = self.initial_step + self.frame // 15
                if step != self.telemetry_step:
                    self.readings = twin._telemetry(stage, step)
                    self.telemetry_step = step
        except Exception:
            r["layer"].TransferContent(backup)
            r["digest"] = _digest(r["layer"])
            self.run_digest = r["digest"]
            raise
        r["digest"] = _digest(r["layer"])
        self.run_digest = r["digest"]
        self.poses = poses

    def pause(self):
        if self.state != "running":
            raise ValueError("simulation is not running")
        self.state = "paused"
        return self.status()

    def resume(self):
        if self.state != "paused":
            raise ValueError("simulation is not paused")
        self.last, self.accumulator = time.monotonic(), 0.
        self.state = "running"
        return self.status()

    def step_once(self, stage, sid, twin, count):
        if self.state != "paused" or native_timeline_playing():
            raise ValueError("pause the Studiohand simulation and native Kit timeline first")
        if type(count) is not int or not 1 <= count <= 60:
            raise ValueError("step count must be 1–60")
        try:
            for _ in range(min(count, self.duration*60-self.frame)):
                self.frame += 1
                self.engine.step(DT, self.frame*DT)
                if getattr(self.engine, "native_usd_output", False):
                    self.run_digest = self.engine.record["digest"]
            if self.frame >= self.duration*60:
                return self.finish(stage, sid, twin)
            self.publish(stage, sid, twin)
            return self.status()
        except Exception as exc:
            self.state, self.error = "error", str(exc)[:300]
            self._release()
            raise

    def finish(self, stage, sid, twin):
        if self.state not in ("running", "paused"):
            raise ValueError("simulation is not running or paused")
        try:
            if self.frame:
                self.publish(stage, sid, twin)
            self.state = "stopped"
            return self.status()
        except Exception as exc:
            self.state, self.error = "error", str(exc)[:300]
            raise
        finally:
            self._release()

    def reset(self, stage, sid, twin):
        from pxr import Sdf
        if self.sid != sid or self.before is None:
            raise ValueError("no simulation snapshot for this stage")
        r = twin._current(stage, sid)
        work = Sdf.Layer.CreateAnonymous("StudiohandSimReset.usda")
        if not work.ImportFromString(self.before):
            raise ValueError("could not restore initial simulation state")
        # Refuse resetting a stopped run if a later edit has changed the layer.
        if r["digest"] != self.run_digest or not r["undo"] or r["undo"][-1] != self.before:
            raise ValueError("later transactions exist; use managed undo instead")
        self._release()
        r["undo"].pop()
        r["layer"].TransferContent(work)
        r["digest"] = _digest(r["layer"])
        self.state = "idle"
        self.poses = self.initial
        self.frame = 0
        self.telemetry_step = self.initial_step
        self.before = None
        self.error = None
        self.readings = simulated_readings(self.initial_step)
        return self.status()

    def shutdown(self):
        self._release()
        self.state = "idle"
