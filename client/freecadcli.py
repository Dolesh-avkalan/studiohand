# SPDX-License-Identifier: GPL-3.0-or-later
"""Studiohand's FreeCAD commands (live GUI, not FreeCADCmd)."""
from pathlib import Path

READ = {"status", "inspect", "shot", "formats", "validate"}
EDIT = {"exec", "view", "undo", "redo", "new", "activate", "select", "recompute"}
FILES = {"open", "save", "import", "export"}


def add_parser(sub, common):
    p = sub.add_parser("freecad", parents=[common], help="work in the live FreeCAD GUI")
    p.add_argument("action", choices=sorted(READ | EDIT | FILES))
    p.add_argument("target", nargs="?", help="inspect: internal object name; new/activate: document name; open/save/import/export: path")
    p.add_argument("--document", help="guard: require this internal document Name to still be active")
    p.add_argument("--code", help="exec: FreeCAD Python, or @script.py")
    p.add_argument("--why", help="why this change is needed (shown in Studiohand)")
    p.add_argument("--view", choices=["iso", "front", "rear", "top", "bottom", "left", "right"],
                   help="view: change the orientation of the active viewport")
    p.add_argument("--fit", action="store_true", help="view: fit the model in the viewport")
    p.add_argument("--objects", help="select/export: comma-separated internal object names (export default: selection)")
    p.add_argument("--all", action="store_true", help="export: export visible root objects rather than selected objects")
    p.add_argument("--handler", help="import/export: choose an installed handler listed by freecad formats")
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
    if action in ("new", "activate"):
        payload["name"] = args.target
    if action == "view":
        payload.update(view=args.view, fit=args.fit)
    if action == "select":
        payload["objects"] = [s.strip() for s in (args.objects or args.target or "").split(",") if s.strip()]
    if action in FILES:
        if not args.target:
            raise SystemExit(f"freecad {action}: give a path such as @/final/model.FCStd")
        payload.update(path=args.target, overwrite=args.overwrite)
        if action in ("import", "export") and args.handler:
            payload["handler"] = args.handler
        if action == "export":
            payload.update(objects=[s.strip() for s in (args.objects or "").split(",") if s.strip()], all=args.all)
            if payload["objects"] and args.all:
                raise SystemExit("Choose --objects or --all, not both")
    return ("freecad" if action in READ else "freecad_edit" if action in EDIT else "freecad_file"), payload
