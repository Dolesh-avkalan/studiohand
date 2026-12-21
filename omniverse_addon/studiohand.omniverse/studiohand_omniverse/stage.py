# SPDX-License-Identifier: GPL-3.0-or-later
"""Small allowlisted USD API. No Python evaluation, external file I/O, or saving."""
import base64
import asyncio
import io
import tempfile
from pathlib import Path
import hashlib
import math
import re

PATH = re.compile(r"/(?:[A-Za-z_][A-Za-z0-9_]*)(?:/[A-Za-z_][A-Za-z0-9_]*)*\Z")
PREVIEW = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,39}\Z")


def stage_id(stage):
    identifiers = (stage.GetRootLayer().identifier, stage.GetSessionLayer().identifier)
    return hashlib.sha256("\0".join(identifiers).encode()).hexdigest()


def bounded_value(value, depth=0):
    if value is None or type(value) is bool:
        return value
    if type(value) in (int, float):
        return value if math.isfinite(value) else None
    if isinstance(value, str):
        return value[:300]
    if depth < 2:
        try:
            n = len(value)
            if n <= 16:
                return [bounded_value(value[i], depth+1) for i in range(n)]
        except (TypeError, IndexError, KeyError):
            pass
    return None


def attribute_info(a):
    info = {"name": a.GetName(), "type": str(a.GetTypeName())}
    try:
        v = bounded_value(a.Get())
        if v is not None:
            info["value"] = v
    except (AttributeError, RuntimeError, ValueError, TypeError):
        pass
    return info


def prim_info(prim):
    return {"path": str(prim.GetPath()), "type": prim.GetTypeName(), "active": prim.IsActive()}


class StageAPI:
    def __init__(self, get_stage):
        self.get_stage = get_stage
        self._twin = None
        self._sim = None

    def dispatch(self, action, p):
        if not isinstance(p, dict):
            raise ValueError("parameters must be an object")
        stage = self.get_stage()
        if action == "status" and not p:
            return {"online": True, "protocol": 1, "adapter_version": "0.3.4", "stage": None if stage is None else {
                "id": stage_id(stage), "name": stage.GetRootLayer().GetDisplayName(),
                "session_only_previews": True}}
        if action == "sim_status" and not p:
            return self.simulation().status()
        if stage is None:
            raise ValueError("open or create a USD stage in Kit first")
        if action == "scene" and set(p) <= {"limit"}:
            limit = p.get("limit", 100)
            if type(limit) is not int or not 1 <= limit <= 200:
                raise ValueError("limit must be between 1 and 200")
            rows = []
            for prim in stage.Traverse():
                if len(rows) == limit:
                    return {"stage_id": stage_id(stage), "prims": rows, "truncated": True}
                rows.append(prim_info(prim))
            return {"stage_id": stage_id(stage), "prims": rows, "truncated": False}
        if action == "inspect" and set(p) == {"prim"}:
            path = p["prim"]
            if not isinstance(path, str) or len(path) > 512 or not PATH.fullmatch(path):
                raise ValueError("provide an absolute USD prim path")
            prim = stage.GetPrimAtPath(path)
            if not prim:
                raise ValueError("prim does not exist")
            return {**prim_info(prim), "stage_id": stage_id(stage),
                    "attributes": [attribute_info(a) for a in prim.GetAttributes()[:100]]}
        if action == "preview" and set(p) == {"stage_id", "name", "shape", "position", "size"}:
            return self.preview(stage, p)
        if action == "shot" and not p:
            return self.shot()
        if action in ("physics_setup", "sim_start", "sim_pause", "sim_resume", "sim_step", "sim_stop", "sim_reset"):
            return self.sim_command(stage, action, p)
        if action in ("build", "edit", "tick", "undo", "export", "frame"):
            if self._sim and self._sim.state in ("running", "paused") and action not in ("frame", "export"):
                raise ValueError("stop or reset the running simulation before editing the managed layer")
            if self._sim and self._sim.state == "running" and action == "export":
                raise ValueError("pause or stop the simulation before exporting")
            return self.managed(stage, action, p)
        raise ValueError("unsupported action or parameters")

    def simulation(self):
        if self._sim is None:
            from .simulation import Runtime
            self._sim = Runtime()
        return self._sim

    def update(self):
        if self._sim is not None and self._sim.state in ("running", "paused"):
            stage = self.get_stage()
            self._sim.update(stage, stage_id(stage) if stage is not None else None, self._twin)

    def shutdown(self):
        if self._sim is not None:
            self._sim.shutdown()

    def sim_command(self, stage, action, p):
        from .simulation import physics_ops, native_timeline_playing
        sid = stage_id(stage)
        expected = {"stage_id"} | ({"engine", "duration"} if action == "sim_start" else
                                  {"count"} if action == "sim_step" else set())
        if set(p) != expected or p["stage_id"] != sid:
            raise ValueError("invalid simulation parameters or stage changed")
        sim = self.simulation()
        if self._twin is None:
            raise ValueError("build the managed digital twin first")
        if action not in ("sim_pause", "sim_stop"):
            self._twin._current(stage, sid)
        if action == "physics_setup":
            if sim.state in ("running", "paused") or native_timeline_playing():
                raise ValueError("stop simulation before authoring physics")
            return self._twin.transact(stage, sid, physics_ops(), physics=True)
        if action == "sim_start":
            return sim.start(stage, sid, self._twin, p["engine"], p["duration"])
        if sim.sid != sid:
            raise ValueError("simulation belongs to a different stage")
        if action == "sim_pause":
            return sim.pause()
        if action == "sim_resume":
            return sim.resume()
        if action == "sim_step":
            return sim.step_once(stage, sid, self._twin, p["count"])
        if action == "sim_stop":
            return sim.finish(stage, sid, self._twin)
        return sim.reset(stage, sid, self._twin)

    def managed(self, stage, action, p):
        from .twin import ManagedTwin, ROOT, demo_ops, validate_ops
        exact = {"build": {"stage_id"}, "edit": {"stage_id", "ops"},
                 "tick": {"stage_id", "step"}, "undo": {"stage_id"},
                 "export": {"stage_id"}, "frame": {"stage_id", "prim"}}
        sid = stage_id(stage)
        if set(p) != exact[action] or p["stage_id"] != sid:
            raise ValueError("invalid parameters or stage changed; retrieve the stage ID again")
        if action == "frame":
            path = p["prim"]
            if not isinstance(path, str) or not PATH.fullmatch(path) or not stage.GetPrimAtPath(path):
                raise ValueError("frame requires an existing USD prim")
            try:
                from omni.kit.viewport.utility import frame_viewport_prims, get_active_viewport
                vp = get_active_viewport()
                if not vp or frame_viewport_prims(vp, [path]) is False:
                    raise ValueError("could not frame the viewport; use Kit's Frame Selection")
            except ImportError:
                raise ValueError("viewport utility unavailable in this Kit build")
            return {"framed": path}
        if self._twin is None:
            self._twin = ManagedTwin()
        if action == "build":
            return self._twin.transact(stage, sid, demo_ops(), demo=True)
        if action == "edit":
            validate_ops(p["ops"])
            return self._twin.transact(stage, sid, p["ops"])
        if action == "tick":
            if type(p["step"]) is not int or not 0 <= p["step"] <= 100000:
                raise ValueError("step must be 0–100000")
            return self._twin.transact(stage, sid, [], tick=p["step"])
        if action == "undo":
            return self._twin.undo(stage, sid)
        return {"usda": self._twin.export(stage, sid)}

    async def shot(self):
        from .capture import capture_png
        try:
            from omni.kit.viewport.utility import capture_viewport_to_buffer, get_active_viewport
        except ImportError:
            return await self._shot_file()
        vp = get_active_viewport()
        if not vp:
            raise ValueError("no active viewport")
        try:
            png = await asyncio.wait_for(capture_png(vp, capture_viewport_to_buffer), timeout=19)
        except (ValueError, RuntimeError, asyncio.TimeoutError) as exc:
            # Avoid a second lengthy capture after an engine-level timeout.
            raise ValueError(f"viewport buffer capture failed: {exc}") from None
        return {"image_b64": base64.b64encode(png).decode("ascii")}

    async def _shot_file(self):
        try:
            from omni.kit.viewport.utility import capture_viewport_to_file, get_active_viewport
        except ImportError:
            raise ValueError("viewport capture not available in this Kit build")
        vp = get_active_viewport()
        if not vp:
            raise ValueError("no active viewport")
        with tempfile.TemporaryDirectory(prefix="studiohand-viewport-") as d:
            path = Path(d) / "view.png"
            # Kit's file capture can finish before the writer has flushed. Use a
            # forward-slash path on Windows and wait a few render completion frames.
            capture = capture_viewport_to_file(vp, file_path=path.as_posix())
            try:
                waiter = capture.wait_for_result(completion_frames=5)
            except TypeError:  # older viewport utility
                waiter = capture.wait_for_result()
            aovs = await asyncio.wait_for(waiter, timeout=20)
            # Some capture delegates append an AOV suffix to the requested name.
            for _ in range(20):
                candidates = [p for p in Path(d).glob("*.png") if p.is_file() and p.stat().st_size]
                if path in candidates or len(candidates) == 1:
                    path = path if path in candidates else candidates[0]
                    break
                await asyncio.sleep(.1)
            else:
                raise ValueError("viewport capture produced no PNG (" +
                                 ("AOV reported" if aovs else "no color AOV reported") +
                                 "); keep the viewport visible and try again")
            size = path.stat().st_size
            if size > 40_000_000:
                raise ValueError(f"viewport PNG is {size} bytes; reduce viewport resolution")
            image = path.read_bytes()
            if not image.startswith(b"\x89PNG\r\n\x1a\n"):
                raise ValueError("viewport capture did not return a PNG")
            if len(image) > 3_500_000:
                # Optional Pillow is shipped with some Kit applications. No user
                # filesystem access or new dependencies are needed for this resize.
                try:
                    from PIL import Image
                except ImportError:
                    raise ValueError(f"viewport PNG is {len(image)} bytes; reduce viewport resolution")
                with Image.open(io.BytesIO(image)) as source:
                    source.thumbnail((1280, 1280))
                    out = io.BytesIO()
                    source.convert("RGB").save(out, format="PNG", optimize=True)
                    image = out.getvalue()
                if len(image) > 3_500_000:
                    raise ValueError("resized viewport PNG is still too large")
        return {"image_b64": base64.b64encode(image).decode("ascii")}

    def preview(self, stage, p):
        from pxr import Gf, Usd, UsdGeom
        if p["stage_id"] != stage_id(stage):
            raise ValueError("stage changed; run omniverse status again")
        name, shape, position, size = p["name"], p["shape"], p["position"], p["size"]
        if not isinstance(name, str) or not PREVIEW.fullmatch(name) or shape not in ("cube", "sphere"):
            raise ValueError("preview requires an identifier and cube or sphere")
        if (not isinstance(position, list) or len(position) != 3
                or any(type(v) not in (int, float) or abs(v) > 1e6 or not math.isfinite(v) for v in position)
                or type(size) not in (int, float) or not 0 < size <= 1e5 or not math.isfinite(size)):
            raise ValueError("invalid position or size")
        path = "/StudiohandPreview_" + name
        if stage.GetPrimAtPath(path):
            raise ValueError("preview path already exists; choose a new name")
        with Usd.EditContext(stage, stage.GetSessionLayer()):
            geom = (UsdGeom.Cube if shape == "cube" else UsdGeom.Sphere).Define(stage, path)
            if shape == "cube":
                geom.CreateSizeAttr(size)
            else:
                geom.CreateRadiusAttr(size / 2)
            UsdGeom.Xformable(geom.GetPrim()).AddTranslateOp().Set(Gf.Vec3d(*position))
        return {"path": path, "stage_id": stage_id(stage), "shape": shape, "session_layer_only": True}
