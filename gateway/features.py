# SPDX-License-Identifier: GPL-3.0-or-later
"""Saved features: what an agent worked out once about a program, as a recipe for next time.

A feature is data (arguments with {inputs}, maybe a script). Saving one runs nothing. The client fills in
the inputs and sends the ordinary `app run`, so a feature can never do more than that command may.
"""

import json
import os
import re
import shutil
import sys
from pathlib import Path

SHIPPED = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent.parent)) / "features"
PROGRAM = re.compile(r"[a-z][a-z0-9_-]{0,23}")
NAME = re.compile(r"[a-z][a-z0-9-]{0,39}")
INPUT = re.compile(r"[a-z][a-z0-9_]{0,29}")
FILE = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,79}")
SIZE_MAX, COUNT_MAX = 200_000, 100


def _text(v, what, most=300):
    if not isinstance(v, str) or not v.strip() or len(v) > most:
        raise ValueError(f"{what}: a text of up to {most} characters is needed")
    return v


def check(name, f):
    """One feature, with only the known fields. ValueError says what to fix."""
    if not isinstance(name, str) or not NAME.fullmatch(name):
        raise ValueError(f"bad feature name {name!r}: lowercase letters, digits and -")
    if not isinstance(f, dict):
        raise ValueError(f"{name}: must be an object with about, args and inputs")
    unknown = set(f) - {"about", "args", "inputs", "files", "stdin", "timeout"}
    if unknown:
        raise ValueError(f"{name}: unknown field {sorted(unknown)[0]!r}")
    out = {"about": _text(f.get("about"), f"{name}: about"), "args": f.get("args") or [], "inputs": {}}
    flat = []
    if not isinstance(out["args"], list):
        raise ValueError(f"{name}: args must be a list")
    for a in out["args"]:
        for x in a if isinstance(a, list) else [a]:
            if not isinstance(x, str):
                raise ValueError(f"{name}: args must be texts, or lists of texts for an optional part")
            flat.append(x)
    files = f.get("files") or {}
    if not isinstance(files, dict) or not all(FILE.fullmatch(str(k)) and isinstance(v, str) for k, v in files.items()):
        raise ValueError(f"{name}: files must be an object of file name to text")
    for k in files:
        if not any("{file:" + k + "}" in x for x in flat):
            raise ValueError(f"{name}: the file {k} is not used: put {{file:{k}}} into args")
    if f.get("stdin") is not None and not isinstance(f["stdin"], str):
        raise ValueError(f"{name}: stdin must be a text")
    everything = "\n".join([*flat, *files.values(), f.get("stdin") or ""])
    inputs = f.get("inputs") or {}
    if not isinstance(inputs, dict):
        raise ValueError(f"{name}: inputs must be an object")
    for k, v in inputs.items():
        if not INPUT.fullmatch(str(k)) or not isinstance(v, dict):
            raise ValueError(f"{name}: bad input {k!r}")
        if "{" + k + "}" not in everything:
            raise ValueError(f"{name}: the input {k} is not used: put {{{k}}} where it belongs")
        one = {"about": _text(v.get("about"), f"{name}: about of input {k}")}
        if v.get("default") is not None:
            one["default"] = str(v["default"])
        if v.get("optional"):
            one["optional"] = True
        if v.get("choices"):
            if not isinstance(v["choices"], list):
                raise ValueError(f"{name}: choices of {k} must be a list")
            one["choices"] = [str(c) for c in v["choices"]]
        out["inputs"][k] = one
    if files:
        out["files"] = files
    if f.get("stdin"):
        out["stdin"] = f["stdin"]
    if f.get("timeout") is not None:
        try:
            out["timeout"] = float(f["timeout"])
        except (TypeError, ValueError):
            raise ValueError(f"{name}: timeout must be a number of seconds") from None
    return out


def _path(cfg, program):
    if not isinstance(program, str) or not PROGRAM.fullmatch(program):
        raise ValueError(f"bad program name: {program!r}")
    return Path(cfg["_config_dir"]) / "features" / f"{program}.json"


def _read(path):
    try:
        got = json.loads(path.read_text(encoding="utf-8")).get("features")
        return got if isinstance(got, dict) else {}
    except FileNotFoundError:
        return {}
    except (OSError, ValueError, AttributeError) as e:
        raise ValueError(f"{path.name} can't be read: {e}") from None


def of(cfg, program):
    """The features of one program: the shipped ones, and the saved ones over them."""
    own = _read(_path(cfg, program))
    both = {**{k: {**v, "shipped": True} for k, v in _read(SHIPPED / f"{program}.json").items()}, **own}
    return {k: both[k] for k in sorted(both) if both[k]}


def programs(cfg):
    dirs = [d for d in (SHIPPED, Path(cfg["_config_dir"]) / "features") if d.is_dir()]
    return sorted(n for n in {p.stem for d in dirs for p in d.glob("*.json")} if PROGRAM.fullmatch(n))


def look(cfg, payload):
    program, name = payload.get("program"), payload.get("name")
    apps = {str(k).lower() for k in cfg.get("apps") or {}}
    if not program:
        out = {}
        for p in programs(cfg):
            try:
                f = of(cfg, p)
            except ValueError as e:
                out[p] = {"error": str(e)}
                continue
            if f:
                out[p] = {"on_this_pc": p in apps, "features": {k: v["about"] for k, v in f.items()}}
        return {"programs": out}
    got = of(cfg, program)
    if name and name not in got:
        raise ValueError(f"{program} has no feature {name!r} (it has: {', '.join(got) or 'none yet'})")
    return {"program": program, "on_this_pc": program in apps, "features": {name: got[name]} if name else got}


def save(cfg, payload):
    program, path = payload.get("program"), _path(cfg, payload.get("program"))
    own = _read(path)
    if payload.get("remove"):
        name = payload["remove"]
        if name not in of(cfg, program):
            raise ValueError(f"{program} has no feature {name!r}")
        own.pop(name, None)
        if name in _read(SHIPPED / f"{program}.json"):
            own[name] = None        # hides the one that came with Studiohand
        done = {"removed": name}
    else:
        new = payload.get("features")
        if not isinstance(new, dict) or not new:
            raise ValueError('nothing to save: give {"features": {NAME: {"about", "args", "inputs"}}}')
        new = {k: check(k, v) for k, v in new.items()}
        there = [k for k in new if own.get(k)]
        if there and not payload.get("replace"):
            raise ValueError(f"{program} already has {', '.join(there)}: choose another name, or replace it")
        own.update(new)
        done = {"saved": sorted(new)}
    text = json.dumps({"program": program, "features": own}, indent=1, ensure_ascii=False) + "\n"
    if len(own) > COUNT_MAX or len(text) > SIZE_MAX:
        raise ValueError(f"too much for one program (at most {COUNT_MAX} features, {SIZE_MAX // 1000} KB)")
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.is_file():
        shutil.copy2(path, path.with_suffix(".json.before"))
    part = path.with_suffix(".json.new")
    part.write_text(text, encoding="utf-8")
    os.replace(part, path)
    return {"program": program, **done, "features": sorted(of(cfg, program))}
