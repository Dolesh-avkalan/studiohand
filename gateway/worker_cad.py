# SPDX-License-Identifier: GPL-3.0-or-later
"""Bounded declarative CAD for unattended workers. No model-generated Python.

The only code executed is this trusted compiler's fixed FreeCAD script. Each
attempt gets its own project directory; no active GUI document is touched.
"""
import hashlib
import json
import math
import re
import zipfile
from pathlib import Path

NAME = re.compile(r"[A-Za-z][A-Za-z0-9_]{0,39}\Z")
MAX_NODES = 48
CAD_GRANT = {"name": "build_cad", "command": "cad_design", "description": (
    "Build and independently validate a native FCStd from a declarative CSG plan in a new job-owned file. "
    "spec is an object: {nodes:[{id,op,...}],parts:[{id,label?}],checks:[{op,...}]}. "
    "Nodes in dependency order: box(size:[x,y,z]), cylinder(radius,height), cone(radius1,radius2,height), "
    "each optional at:[x,y,z] and axis:[x,y,z] (not box); fuse/cut/common(a,b) use earlier ids. "
    "Parts: id of final shape, optional label; each must be one valid solid, nonzero volume. "
    "Required checks for task: bounds(id,size:[x,y,z],tol), volume(id,min,max), "
    "empty(a,b) tests intersection volume, e.g. use a cylinder node as bore probe. "
    "All lengths mm. Max 48 nodes, 8 parts, 12 checks. No code or paths. "
    "Senior Check_ probes are independent verification only; do NOT include or reference Check_ IDs. "
    "Build your own hole-cutting primitives and actually cut them before designating the final part. "
    "A failed build returns precise error; repair and resubmit a spec while action budget remains. "
    "After successful build report actual results, or report failure if attempts exhausted."),
    "mode": "auto", "payload": {}, "parameters": {"spec": {"description": "Declarative CAD object as described above"}}}


def num(x, low=-10000, high=10000):
    if type(x) not in (float, int) or not math.isfinite(x) or not low <= x <= high:
        raise ValueError(f"expected finite number between {low} and {high}")
    return x


def vec(x, low=-10000, high=10000):
    if not isinstance(x, list) or len(x) != 3:
        raise ValueError("expected three-element vector")
    return [num(y, low, high) for y in x]


def fields(obj, required, optional=()):
    if not isinstance(obj, dict) or not set(required) <= obj.keys() or obj.keys() - set(required) - set(optional):
        raise ValueError(f"invalid fields: expected {', '.join(required)}; optional {', '.join(optional)}")


def validate(spec):
    fields(spec, ("nodes", "parts", "checks"))
    nodes, parts, checks = (spec[k] for k in ("nodes", "parts", "checks"))
    for lst, maximum in ((nodes, MAX_NODES), (parts, 8), (checks, 12)):
        if not isinstance(lst, list) or not 1 <= len(lst) <= maximum:
            raise ValueError(f"expected 1–{maximum} entries")
    ids = set()
    def ref(n):
        if not isinstance(n, str) or n not in ids:
            raise ValueError(f"unknown preceding node: {n!r}")
    for n in nodes:
        if not isinstance(n, dict) or not isinstance(n.get("id"), str) or not NAME.fullmatch(n["id"]) or n["id"] in ids:
            raise ValueError("node IDs must be unique identifiers")
        op = n.get("op")
        if op in ("box", "cylinder", "cone"):
            args = {"box": ("size",), "cylinder": ("radius", "height"), "cone": ("radius1", "radius2", "height")}[op]
            fields(n, ("id", "op", *args), ("at",) if op == "box" else ("at", "axis"))
            vec(n.get("at", [0,0,0]))
            if op == "box":
                vec(n["size"], 0.01)
            else:
                num(n["height"], .01)
                for k in args[:-1]:
                    num(n[k], 0 if op == "cone" else .01)
                if op == "cone" and n["radius1"] == n["radius2"] == 0:
                    raise ValueError("cone radii cannot both be zero")
                axis = vec(n.get("axis", [0,0,1]))
                if sum(x*x for x in axis) < 1e-12:
                    raise ValueError("axis cannot be zero")
        elif op in ("cut", "fuse", "common"):
            fields(n, ("id", "op", "a", "b"))
            ref(n["a"]); ref(n["b"])
        else:
            raise ValueError("unsupported CAD operation")
        ids.add(n["id"])
    names = set()
    for p in parts:
        fields(p, ("id",), ("label",))
        ref(p["id"])
        if p["id"] in names or not isinstance(p.get("label", ""), str) or len(p.get("label", "")) > 100:
            raise ValueError("invalid part or label")
        names.add(p["id"])
    for c in checks:
        if not isinstance(c, dict):
            raise ValueError("invalid check")
        op = c.get("op")
        if op == "bounds":
            fields(c, ("op", "id", "size", "tol")); ref(c["id"]); vec(c["size"], .01); num(c["tol"], .0001, 1)
        elif op == "volume":
            fields(c, ("op", "id", "min", "max")); ref(c["id"]); num(c["min"], 0, 1e15); num(c["max"], c["min"], 1e15)
        elif op == "empty":
            fields(c, ("op", "a", "b")); ref(c["a"]); ref(c["b"])
        else:
            raise ValueError("unsupported CAD acceptance check")
    if not any(c.get("id") in names and c["op"] in ("bounds", "volume") for c in checks):
        raise ValueError("provide a dimensional or volume acceptance check for a delivered part")
    return spec


# A separate process performs modeling AND reopens saved native geometry. The
# JSON string is data, never interpolated as executable model-supplied source.
SCRIPT = r'''
import FreeCAD as App, Part, json, traceback, sys, os
from pathlib import Path
V = App.Vector
spec = json.loads(SPEC_JSON)
root = Path(OUTPUT_DIR)
report = root / "cad-report.json"
output = root / "model.FCStd"
candidate = root / "candidate.FCStd"
result = {"valid": False}
try:
    shapes = {}
    for n in spec["nodes"]:
        op = n["op"]
        at = V(*n.get("at", [0,0,0])); axis = V(*n.get("axis", [0,0,1]))
        if op == "box": s = Part.makeBox(*n["size"], at)
        elif op == "cylinder": s = Part.makeCylinder(n["radius"], n["height"], at, axis)
        elif op == "cone": s = Part.makeCone(n["radius1"], n["radius2"], n["height"], at, axis)
        elif op == "fuse": s = shapes[n["a"]].fuse(shapes[n["b"]]).removeSplitter()
        elif op == "cut": s = shapes[n["a"]].cut(shapes[n["b"]]).removeSplitter()
        else: s = shapes[n["a"]].common(shapes[n["b"]])
        shapes[n["id"]] = s
    def measured(s):
        if s.isNull() or not s.isValid() or len(s.Solids) != 1 or s.Volume <= 0:
            raise ValueError("expected one valid positive-volume solid")
        # Optimal bounds avoid deviations from display tessellation.
        b = s.optimalBoundingBox() if hasattr(s, "optimalBoundingBox") else s.BoundBox
        return {"solid_count": len(s.Solids), "volume_mm3": s.Volume, "bounds_mm": [b.XLength,b.YLength,b.ZLength]}
    def checks_for(shapes):
        details = []
        for c in spec["checks"]:
            op = c["op"]
            if op == "bounds":
                actual = measured(shapes[c["id"]])["bounds_mm"]
                ok = all(abs(a-b) <= c["tol"] for a,b in zip(actual,c["size"]))
            elif op == "volume":
                actual = shapes[c["id"]].Volume; ok = c["min"] <= actual <= c["max"]
            else:
                actual = shapes[c["a"]].common(shapes[c["b"]]).Volume; ok = abs(actual) < 1e-6
            details.append({"check":c,"actual":actual,"pass":ok})
        return details
    parts = {p["id"]:measured(shapes[p["id"]]) for p in spec["parts"]}
    checks = checks_for(shapes)
    if not all(c["pass"] for c in checks):
        raise ValueError("Geometry acceptance failed: " + json.dumps(checks))
    for i,p in enumerate(spec["parts"]):
        for q in spec["parts"][:i]:
            v = shapes[p["id"]].common(shapes[q["id"]]).Volume
            if abs(v) > 1e-6: raise ValueError("Delivered parts interfere: %s, %s (%g mm3)" % (p["id"],q["id"],v))
    if output.exists(): raise ValueError("Output already exists")
    doc = App.newDocument("WorkerCAD")
    for p in spec["parts"]:
        obj = doc.addObject("Part::Feature",p["id"]); obj.Label = p.get("label",p["id"]); obj.Shape = shapes[p["id"]]
    doc.recompute(); doc.saveAs(str(candidate)); App.closeDocument(doc.Name)
    doc = App.openDocument(str(candidate)); doc.recompute()
    reopened = dict(shapes)
    for name, prior in parts.items():
        shape = doc.getObject(name).Shape; reopened[name] = shape; actual = measured(shape)
        if abs(actual["volume_mm3"]-prior["volume_mm3"]) > 1e-6 * max(1,prior["volume_mm3"]):
            raise ValueError("Reopened volume differs: " + name)
    if len(doc.Objects) != len(parts): raise ValueError("Unexpected reopened object count")
    checks = checks_for(reopened)
    if not all(c["pass"] for c in checks): raise ValueError("Reopened file failed checks")
    App.closeDocument(doc.Name)
    if output.exists(): raise ValueError("Output already exists")
    candidate.rename(output)
    result = {"valid":True,"reopened":True,"parts":parts,"checks":checks,"file":"model.FCStd"}
except Exception as exc:
    result["error"] = str(exc)[:3000]
    print(traceback.format_exc(), flush=True)
finally:
    report.write_text(json.dumps(result, indent=2), encoding="utf-8")
    print("STUDIOHAND_CAD_REPORT " + json.dumps(result), flush=True)
'''


def acceptance(spec, trusted):
    """Merge senior-supplied checks and independent probes, never model overrides."""
    validate(spec)
    if trusted is None: return spec
    fields(trusted, ("parts", "checks"), ("probes",))
    if not isinstance(trusted["parts"], list) or not all(isinstance(n,str) for n in trusted["parts"]):
        raise ValueError("acceptance parts must be exact names")
    if set(trusted["parts"]) != {p["id"] for p in spec["parts"]}:
        raise ValueError("Required delivered part IDs: " + str(trusted["parts"]))
    probes = trusted.get("probes", [])
    if not isinstance(probes,list) or any(not isinstance(p,dict) or not str(p.get("id", "")).startswith("Check_") or p.get("op") not in ("box","cylinder","cone") for p in probes):
        raise ValueError("Accept probes must be primitive nodes with Check_ prefix")
    if any(str(n["id"]).startswith("Check_") for n in spec["nodes"]): raise ValueError("Check_ IDs reserved for senior acceptance probes")
    if not isinstance(trusted["checks"], list) or not trusted["checks"]: raise ValueError("exact acceptance checks required")
    return validate({**spec,"nodes":spec["nodes"] + probes,"checks":spec["checks"] + trusted["checks"]})


def script(spec, directory):
    return "SPEC_JSON = " + repr(json.dumps(validate(spec), allow_nan=False)) + "\nOUTPUT_DIR = " + repr(str(directory)) + "\n" + SCRIPT


def verify(directory):
    directory = Path(directory)
    report = json.loads((directory / "cad-report.json").read_text("utf-8"))
    if not report.get("valid") or report.get("reopened") is not True:
        raise ValueError(report.get("error", "CAD geometry validation failed"))
    output = directory / "model.FCStd"
    try:
        with zipfile.ZipFile(output) as archive:
            if "Document.xml" not in archive.namelist() or not any(x.lower().endswith(".brp") for x in archive.namelist()):
                raise ValueError("Invalid native FCStd archive: missing document or BREP")
            if archive.testzip() is not None:
                raise ValueError("Corrupt FCStd archive")
    except zipfile.BadZipFile as exc:
        raise ValueError("Invalid native FCStd ZIP archive") from exc
    report.update(bytes=output.stat().st_size, sha256=hashlib.sha256(output.read_bytes()).hexdigest())
    return report
