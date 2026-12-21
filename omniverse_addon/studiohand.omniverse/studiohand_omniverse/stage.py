# SPDX-License-Identifier: GPL-3.0-or-later
"""Small allowlisted USD API. No Python evaluation, external file I/O, or saving."""
import hashlib
import math
import re

PATH = re.compile(r"/(?:[A-Za-z_][A-Za-z0-9_]*)(?:/[A-Za-z_][A-Za-z0-9_]*)*\Z")
PREVIEW = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,39}\Z")


def stage_id(stage):
    identifiers = (stage.GetRootLayer().identifier, stage.GetSessionLayer().identifier)
    return hashlib.sha256("\0".join(identifiers).encode()).hexdigest()


def prim_info(prim):
    return {"path": str(prim.GetPath()), "type": prim.GetTypeName(), "active": prim.IsActive()}


class StageAPI:
    def __init__(self, get_stage):
        self.get_stage = get_stage

    def dispatch(self, action, p):
        if not isinstance(p, dict):
            raise ValueError("parameters must be an object")
        stage = self.get_stage()
        if action == "status" and not p:
            return {"online": True, "protocol": 1, "stage": None if stage is None else {
                "id": stage_id(stage), "name": stage.GetRootLayer().GetDisplayName(),
                "session_only_previews": True}}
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
                    "attributes": [{"name": a.GetName(), "type": str(a.GetTypeName())}
                                   for a in prim.GetAttributes()[:100]]}
        if action == "preview" and set(p) == {"stage_id", "name", "shape", "position", "size"}:
            return self.preview(stage, p)
        raise ValueError("unsupported action or parameters")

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
