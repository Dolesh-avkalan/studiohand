# SPDX-License-Identifier: GPL-3.0-or-later
"""Studiohand's FreeCAD commands (live GUI, not FreeCADCmd)."""
from pathlib import Path

READ = {"status", "inspect", "shot"}
EDIT = {"exec", "view", "undo", "new"}
FILES = {"open", "save", "export"}


def add_parser(sub, common):
    p = sub.add_parser("freecad", parents=[common], help="work in the live FreeCAD GUI")
    p.add_argument("action", choices=sorted(READ | EDIT | FILES))
    p.add_argument("target", nargs="?", help="inspect: internal object name; new: document name; open/save/export: path")
    p.add_argument("--document", help="guard: require this internal document Name to still be active")
    p.add_argument("--code", help="exec: FreeCAD Python, or @script.py")
    p.add_argument("--why", help="why this change is needed (shown in Studiohand)")
    p.add_argument("--view", choices=["iso", "front", "rear", "top", "bottom", "left", "right"],
                   help="view: change the orientation of the active viewport")
    p.add_argument("--fit", action="store_true", help="view: fit the model in the viewport")
    p.add_argument("--objects", help="export: comma-separated internal object names (default: selection)")
    p.add_argument("--overwrite", action="store_true", help="save/export: replace an existing file")
    p.add_argument("-o", "--out", help="shot: local PNG path (default: shots/)")


def build(args):
    action = args.action
    payload = {"action": action}
    if args.document:
        payload["document"] = args.document
    if action not in READ:
        payload["why"] = args.why or "freecad " + action
    if action == "exec":
        if not args.code:
            raise SystemExit("freecad exec: give --code @script.py")
        payload["code"] = Path(args.code[1:]).read_text(encoding="utf-8") if args.code.startswith("@") else args.code
    if action == "inspect":
        payload["object"] = args.target
    if action == "new":
        payload["name"] = args.target
    if action == "view":
        payload.update(view=args.view, fit=args.fit)
    if action in FILES:
        if not args.target:
            raise SystemExit(f"freecad {action}: give a path such as @/final/model.FCStd")
        payload.update(path=args.target, overwrite=args.overwrite)
        if action == "export":
            payload["objects"] = [s.strip() for s in (args.objects or "").split(",") if s.strip()]
    return ("freecad" if action in READ else "freecad_edit" if action in EDIT else "freecad_file"), payload
