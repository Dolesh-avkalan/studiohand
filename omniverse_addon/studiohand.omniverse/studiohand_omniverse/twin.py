# SPDX-License-Identifier: GPL-3.0-or-later
"""Transactional, isolated OpenUSD authoring and deterministic digital-twin demo."""
import hashlib
import json
import math
import re

ROOT = "/StudiohandTwin"
REL = re.compile(r"[A-Za-z_][A-Za-z0-9_]*(?:/[A-Za-z_][A-Za-z0-9_]*){0,7}\Z")
MAX_OPS = 250
MAX_PRIMS = 600
HISTORY = 12
KINDS = {"group", "cube", "sphere", "cylinder", "cone", "light"}
DEFAULT = (0.45, 0.50, 0.56)
PALETTE = {
    "floor": [0.075, 0.095, 0.12], "frame": [0.18, 0.25, 0.32],
    "steel": [0.48, 0.56, 0.60], "belt": [0.045, 0.055, 0.06],
    "teal": [0.025, 0.52, 0.56], "orange": [0.9, 0.36, 0.045],
    "white": [0.72, 0.8, 0.83], "product": [0.74, 0.49, 0.23],
    "green": [0.04, 0.8, 0.23], "amber": [1.0, 0.44, 0.02], "red": [1.0, 0.045, 0.03],
    "navy": [0.045, 0.11, 0.17],
}
STATIONS = ("Intake", "Vision", "Pack")


def finite(value, low, high):
    return type(value) in (int, float) and low <= value <= high and math.isfinite(value)


def vec(value, low=-10000, high=10000):
    return isinstance(value, list) and len(value) == 3 and all(finite(v, low, high) for v in value)


def validate_ops(ops):
    if not isinstance(ops, list) or not 1 <= len(ops) <= MAX_OPS:
        raise ValueError(f"provide 1–{MAX_OPS} operations")
    for item in ops:
        if not isinstance(item, dict):
            raise ValueError("each operation must be an object")
        op, path = item.get("op"), item.get("path")
        if not isinstance(path, str) or len(path) > 160 or not REL.fullmatch(path) or path.split("/")[0] == "Materials":
            raise ValueError("use a relative identifier path under /StudiohandTwin (Materials is reserved)")
        if op == "create":
            if set(item) - {"op", "path", "kind", "position", "scale", "rotation", "color", "metallic", "roughness"}:
                raise ValueError("unknown create field")
            if not isinstance(item.get("kind"), str) or item["kind"] not in KINDS:
                raise ValueError("unknown primitive kind")
        elif op == "update":
            if not set(item) & {"position", "scale", "rotation", "color", "metallic", "roughness"} or set(item) - {
                "op", "path", "position", "scale", "rotation", "color", "metallic", "roughness"
            }:
                raise ValueError("update needs supported transform/material fields")
        else:
            raise ValueError("operation must be create or update")
        for key, lo, hi in (("position", -10000, 10000), ("scale", 0.0001, 10000), ("rotation", -36000, 36000), ("color", 0, 1)):
            if key in item and not vec(item[key], lo, hi):
                raise ValueError(f"{key} requires three finite values in range [{lo}, {hi}]")
        for key in ("metallic", "roughness"):
            if key in item and not finite(item[key], 0, 1):
                raise ValueError(f"{key} must be between 0 and 1")


def demo_ops():
    """A 13 x 8 m three-station manufacturing cell, modeled in Z-up meters."""
    out = []
    def add(path, kind="cube", pos=(0, 0, 0), size=(1, 1, 1), color="frame", rot=(0, 0, 0), metal=0, rough=0.45):
        out.append({"op": "create", "path": path, "kind": kind, "position": list(pos), "scale": list(size),
                    "rotation": list(rot), "color": PALETTE[color], "metallic": metal, "roughness": rough})
    for group in ("Floor", "Conveyor", "Machines", "Products", "Safety", "Lighting"):
        add(group, "group")
    add("Floor/Platform", pos=(0, 0, -0.16), size=(13, 8, 0.3), color="floor")
    # Walkway lane markings and perimeter strip.
    for y in (-3.5, 3.5):
        for x in range(-5, 6):
            add(f"Floor/Lane_{'N' if y>0 else 'S'}_{x+5}", pos=(x, y, 0.01), size=(0.55, 0.10, 0.02), color="orange")
    add("Conveyor/Bed", pos=(0, 0, 0.84), size=(10.4, 1.4, 0.22), color="frame", metal=.35)
    add("Conveyor/Belt", pos=(0, 0, 0.99), size=(10.05, 1.1, 0.08), color="belt")
    for suffix, y in (("L", -.72), ("R", .72)):
        add(f"Conveyor/Rail_{suffix}", pos=(0, y, 1.10), size=(10.5, .095, .15), color="steel", metal=.7)
        for i, x in enumerate((-4.65, -2.5, 0, 2.5, 4.65)):
            add(f"Conveyor/Leg_{suffix}{i}", pos=(x, y, .40), size=(.16, .16, .8), metal=.6)
            add(f"Conveyor/Foot_{suffix}{i}", pos=(x, y, .035), size=(.36, .36, .07), color="steel", metal=.6)
    for i, x in enumerate((-4.8, -4.4, 4.4, 4.8)):
        add(f"Conveyor/Roller{i}", "cylinder", pos=(x, 0, .99), size=(.24, .24, 1.28), rot=(90,0,0), color="steel", metal=.8)
    for idx, (station, x, theme) in enumerate(zip(STATIONS, (-3.6, 0, 3.6), ("teal", "navy", "orange"))):
        prefix = f"Machines/{station}"
        add(prefix, "group", pos=(x, 0, 0))
        # Machine has two vertical supports, a gantry and side control enclosure.
        for suffix, y in (("L", -.95), ("R", .95)):
            add(f"{prefix}/Base_{suffix}", pos=(0,y,.25), size=(1.15,.6,.5), color="frame", metal=.3)
            add(f"{prefix}/Column_{suffix}", pos=(0,y,1.43), size=(.23,.25,1.9), color=theme, metal=.15)
        add(f"{prefix}/Gantry", pos=(0,0,2.37), size=(1.16,2.18,.28), color=theme)
        add(f"{prefix}/Housing", pos=(0,0,1.98), size=(.7,.76,.42), color="white", metal=.25)
        add(f"{prefix}/ControlCabinet", pos=(.12,1.45,.82), size=(.78,.62,1.64), color="frame")
        add(f"{prefix}/Screen", pos=(.12,1.78,1.28), size=(.59,.035,.34), color="teal")
        add(f"{prefix}/StackPole", "cylinder", pos=(.29,1.45,1.79), size=(.09,.09,.3), color="steel", metal=.6)
        add(f"{prefix}/Indicator", "cylinder", pos=(.29,1.45,2.02), size=(.22,.22,.24), color="green")
        # safety barriers outside moving equipment
        for j, y in enumerate((-2.0, -2.8)):
            add(f"Safety/Post_{idx}_{j}", pos=(x-.7,y,.61), size=(.09,.09,1.22), color="orange")
        add(f"Safety/Rail_{idx}", pos=(x-.7,-2.4,.91), size=(.10,.88,.085), color="orange")
    for i in range(6):
        x = -4.7 + 1.7*i
        add(f"Products/Parcel{i}", pos=(x,0,1.24), size=(.65,.72,.43), color="product")
        add(f"Products/Label{i}", pos=(x,0,1.46), size=(.34,.45,.012), color="white")
    add("Lighting/Key", "light", rot=(28,-25,-35))
    add("Lighting/Fill", "light", rot=(55,20,145))
    validate_ops(out)
    return out


def simulated_readings(step):
    """Demo data, not connected to real machinery. Twenty-step anomaly cycle."""
    phase = step % 20
    result = {}
    for i, station in enumerate(STATIONS):
        temperature = round(42 + i*4 + 2.5*math.sin(step*.37+i), 1)
        vibration = round(.65 + i*.12 + .18*math.sin(step*.55+i), 2)
        rate = 48 + ((step+i*3) % 5) - 2
        if station == "Vision" and 12 <= phase <= 16:
            temperature = 78 + (phase-12)*4
            vibration = round(3.1 + .45*(phase-12), 2)
            rate = 26 - 3*(phase-12)
        status = "alarm" if temperature >= 88 else "warning" if temperature >= 74 else "normal"
        result[station] = {"temperature_c": temperature, "vibration_mm_s": vibration,
                           "throughput_per_min": rate, "state": status}
    return result


def _digest(layer):
    return hashlib.sha256(layer.ExportToString().encode()).hexdigest()


def _transform(prim, values):
    from pxr import Gf, UsdGeom
    api = UsdGeom.XformCommonAPI(prim)
    if "position" in values and not api.SetTranslate(Gf.Vec3d(*values["position"])):
        raise ValueError("could not set translation")
    if "rotation" in values and not api.SetRotate(Gf.Vec3f(*values["rotation"]), UsdGeom.XformCommonAPI.RotationOrderXYZ):
        raise ValueError("could not set rotation")
    if "scale" in values and not api.SetScale(Gf.Vec3f(*values["scale"])):
        raise ValueError("could not set scale")


def _style(stage, prim, values):
    from pxr import Gf, Sdf, UsdGeom, UsdShade
    gprim = UsdGeom.Gprim(prim)
    if not gprim:
        return
    # Retain original material parameters on updates; all values are bounded.
    old = prim.GetCustomDataByKey("studiohandStyle") or {}
    color = values.get("color", old.get("color", list(DEFAULT)))
    metal = values.get("metallic", old.get("metallic", 0.0))
    rough = values.get("roughness", old.get("roughness", 0.45))
    color = [float(v) for v in color]
    meta = {"color": Gf.Vec3d(*color), "metallic": float(metal), "roughness": float(rough)}
    prim.SetCustomDataByKey("studiohandStyle", meta)
    rgb = Gf.Vec3f(*color)
    gprim.CreateDisplayColorAttr().Set([rgb])
    key = hashlib.sha256(json.dumps([color, metal, rough], separators=(",", ":")).encode()).hexdigest()[:12]
    path = ROOT + "/Materials/M_" + key
    material = UsdShade.Material.Get(stage, path)
    if not material:
        material = UsdShade.Material.Define(stage, path)
        shader = UsdShade.Shader.Define(stage, path + "/Shader")
        shader.CreateIdAttr("UsdPreviewSurface")
        shader.CreateInput("diffuseColor", Sdf.ValueTypeNames.Color3f).Set(rgb)
        shader.CreateInput("metallic", Sdf.ValueTypeNames.Float).Set(float(metal))
        shader.CreateInput("roughness", Sdf.ValueTypeNames.Float).Set(float(rough))
        shader.CreateOutput("surface", Sdf.ValueTypeNames.Token)
        material.CreateSurfaceOutput().ConnectToSource(shader.ConnectableAPI(), "surface")
    UsdShade.MaterialBindingAPI.Apply(prim).Bind(material)


def author_ops(stage, ops):
    from pxr import UsdGeom, UsdLux
    kinds = {"group": UsdGeom.Xform, "cube": UsdGeom.Cube, "sphere": UsdGeom.Sphere,
             "cylinder": UsdGeom.Cylinder, "cone": UsdGeom.Cone, "light": UsdLux.DistantLight}
    validate_ops(ops)
    for op in ops:
        path = ROOT + "/" + op["path"]
        prim = stage.GetPrimAtPath(path)
        if op["op"] == "create":
            if prim:
                raise ValueError(f"prim already exists: {path}")
            parent = path.rsplit("/", 1)[0]
            if not stage.GetPrimAtPath(parent):
                raise ValueError(f"create parent first: {parent}")
            kind = op["kind"]
            schema = kinds[kind].Define(stage, path)
            prim = schema.GetPrim()
            if kind == "cube":
                schema.CreateSizeAttr(1.0)
            elif kind in ("sphere", "cylinder", "cone"):
                schema.CreateRadiusAttr(.5)
                if kind in ("cylinder", "cone"):
                    schema.CreateHeightAttr(1.0)
                    schema.CreateAxisAttr("Z")
            elif kind == "light":
                schema.CreateIntensityAttr(1200.0 if path.endswith("Key") else 500.0)
                schema.CreateAngleAttr(4.0)
        elif not prim:
            raise ValueError(f"prim does not exist: {path}")
        _transform(prim, op)
        if op["op"] == "create" or set(op) & {"color", "metallic", "roughness"}:
            _style(stage, prim, op)


class ManagedTwin:
    def __init__(self):
        self.record = None

    def _current(self, stage, sid, required=True):
        r = self.record
        if r and r["sid"] != sid:
            self.record = r = None
        if not r:
            if required:
                raise ValueError("no managed twin in this stage; build a new twin first")
            if stage.GetPrimAtPath(ROOT):
                raise ValueError("a /StudiohandTwin already exists; refusing to take over an unowned scene")
            return None
        layer = r["layer"]
        if layer.identifier not in stage.GetSessionLayer().subLayerPaths or _digest(layer) != r["digest"]:
            raise ValueError("managed layer was changed outside Studiohand; refusing to overwrite")
        prim = stage.GetPrimAtPath(ROOT)
        if not prim or any(spec.layer != layer for spec in prim.GetPrimStack()):
            raise ValueError("another USD layer also authors the managed root; refusing to overwrite")
        return r

    def transact(self, stage, sid, operations, *, demo=False, tick=None, physics=False):
        from pxr import Gf, Sdf, Usd, UsdGeom
        r = self._current(stage, sid, required=False)
        if demo and r:
            raise ValueError("a managed twin already exists; use edit, tick or undo")
        if tick is not None and not r:
            raise ValueError("build the digital twin first")
        # Author a separate temporary stage. The live stage is untouched until commit.
        working = Sdf.Layer.CreateAnonymous("StudiohandWorking.usda")
        before = r["layer"].ExportToString() if r else None
        if r:
            working.TransferContent(r["layer"])
        draft = Usd.Stage.Open(working)
        if not r:
            axis = UsdGeom.GetStageUpAxis(stage)
            meters = UsdGeom.GetStageMetersPerUnit(stage)
            if not finite(meters, 0.000001, 1000):
                raise ValueError("unsupported stage units")
            UsdGeom.SetStageUpAxis(draft, axis)
            UsdGeom.SetStageMetersPerUnit(draft, meters)
            root = UsdGeom.Xform.Define(draft, ROOT).GetPrim()
            draft.SetDefaultPrim(root)
            _transform(root, {"scale": [1.0/meters]*3, "rotation": [-90,0,0] if str(axis) == "Y" else [0,0,0]})
            root.SetCustomDataByKey("studiohandTwin", "simulated manufacturing cell")
        if operations:
            author_ops(draft, operations)
        if physics:
            from .simulation import author_physics
            author_physics(draft)
        readings = self._telemetry(draft, 0 if demo else tick) if demo or tick is not None else None
        count = sum(1 for _ in draft.Traverse())
        if count > MAX_PRIMS:
            raise ValueError(f"managed stage exceeds {MAX_PRIMS} prims; no changes were applied")
        # Verify the user's current layer still matches what we inspected.
        self._current(stage, sid, required=bool(r))
        if not r:
            layer = Sdf.Layer.CreateAnonymous("StudiohandTwin.usda")
            layer.TransferContent(working)
            session = stage.GetSessionLayer()
            session.subLayerPaths = [layer.identifier, *session.subLayerPaths]
            r = self.record = {"sid": sid, "layer": layer, "undo": [], "digest": _digest(layer)}
        else:
            r["layer"].TransferContent(working)
            r["digest"] = _digest(r["layer"])
        r["undo"] = (r["undo"] + [before])[-HISTORY:]
        return {"root": ROOT, "prim_count": count, "undo_depth": len(r["undo"]),
                "simulated_telemetry": readings, "session_layer_only": True}

    def _telemetry(self, stage, step):
        from pxr import Sdf
        readings = simulated_readings(step)
        for station, values in readings.items():
            prim = stage.GetPrimAtPath(f"{ROOT}/Machines/{station}")
            if not prim:
                raise ValueError("managed scene does not contain the demo stations")
            for key, value in values.items():
                typ = Sdf.ValueTypeNames.String if isinstance(value, str) else Sdf.ValueTypeNames.Double
                prim.CreateAttribute("studiohand:" + key, typ, custom=True).Set(value)
            indicator = stage.GetPrimAtPath(f"{ROOT}/Machines/{station}/Indicator")
            if not indicator:
                raise ValueError("demo indicator missing")
            color = {"normal": "green", "warning": "amber", "alarm": "red"}[values["state"]]
            _style(stage, indicator, {"color": PALETTE[color]})
        for i in range(6):
            x = -4.7 + ((1.7*i + .40*step) % 9.4)
            for name, z in (("Parcel", 1.24), ("Label", 1.46)):
                prim = stage.GetPrimAtPath(f"{ROOT}/Products/{name}{i}")
                if prim:
                    _transform(prim, {"position": [x, 0, z]})
        root = stage.GetPrimAtPath(ROOT)
        root.CreateAttribute("studiohand:simulationStep", Sdf.ValueTypeNames.Int, custom=True).Set(step)
        root.CreateAttribute("studiohand:source", Sdf.ValueTypeNames.String, custom=True).Set("simulated")
        return readings

    def undo(self, stage, sid):
        from pxr import Sdf
        r = self._current(stage, sid)
        if not r["undo"]:
            raise ValueError("no earlier managed transaction")
        before = r["undo"][-1]
        if before is None:
            session = stage.GetSessionLayer()
            session.subLayerPaths = [p for p in session.subLayerPaths if p != r["layer"].identifier]
            self.record = None
            return {"root": ROOT, "removed_managed_layer": True, "undo_depth": 0}
        work = Sdf.Layer.CreateAnonymous("StudiohandUndo.usda")
        if not work.ImportFromString(before):
            raise ValueError("could not restore the managed transaction")
        r["layer"].TransferContent(work)
        r["digest"] = _digest(r["layer"])
        r["undo"].pop()
        return {"root": ROOT, "undo_depth": len(r["undo"]), "restored": True}

    def export(self, stage, sid):
        r = self._current(stage, sid)
        return r["layer"].ExportToString()
