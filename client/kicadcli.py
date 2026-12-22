# SPDX-License-Identifier: GPL-3.0-or-later
"""KiCad IPC PCB editor and native KiCad CLI commands."""
from pathlib import Path

READ = {"status", "inspect", "shot"}
EDIT = {"outline", "move", "route", "via", "select", "refill", "exec"}
FILES = {"new", "save", "drc", "erc", "export", "render"}
FORMATS = ["gerbers", "drill", "step", "glb", "stl", "pos", "pcb-pdf", "sch-pdf", "netlist", "bom"]


def add_parser(sub, common):
    p = sub.add_parser("kicad", parents=[common], help="live KiCad PCB editor and manufacturing exports")
    p.add_argument("action", choices=sorted(READ | EDIT | FILES))
    p.add_argument("target", nargs="?", help="new: board or schematic path; save: board path; move: reference; export: format")
    p.add_argument("--board-id", help="guard from kicad status (required for live mutations and snapshots)")
    p.add_argument("--why", help="reason for changes, shown in Studiohand")
    p.add_argument("--kind", choices=["all", "footprints", "nets", "tracks", "vias", "shapes", "zones", "selection"], default="all")
    p.add_argument("--ref", dest="reference", help="inspect one footprint (including pads)")
    p.add_argument("--limit", type=int, default=50)
    p.add_argument("--offset", type=int, default=0)
    p.add_argument("--start", nargs=2, type=float, metavar=("X", "Y"), help="outline: top-left mm")
    p.add_argument("--end", nargs=2, type=float, metavar=("X", "Y"), help="outline: bottom-right mm")
    p.add_argument("--at", nargs=2, type=float, metavar=("X", "Y"), help="move/via: position mm")
    p.add_argument("--rotation", type=float, help="move: absolute orientation degrees")
    p.add_argument("--refs", help="select: comma-separated reference designators")
    p.add_argument("--net", help="route: exact existing net name")
    p.add_argument("--points", help="route: x,y;x,y;... (mm)")
    p.add_argument("--layer", default="F.Cu", help="route: enabled copper layer")
    p.add_argument("--width", type=float, default=0.25, help="route: width mm")
    p.add_argument("--diameter", type=float, default=0.6, help="via: copper diameter mm")
    p.add_argument("--drill", type=float, default=0.3, help="via: drill diameter mm")
    p.add_argument("--code", help="exec: Python or @script.py (official kipy board API)")
    p.add_argument("--input", help="DRC/ERC/export/render: saved board or schematic")
    p.add_argument("--live", action="store_true", help="DRC/export/render: use a snapshot of the live PCB")
    p.add_argument("--out", help="shot: local preview PNG destination")
    p.add_argument("-o", "--output", help="DRC/ERC/export/render: destination (new file or directory)")
    p.add_argument("--layers", help="Gerbers / PCB PDF: explicit comma-separated layer names")
    p.add_argument("--include-project", action="store_true", help="save: also save project rule/settings sidecar when available")
    p.add_argument("--board-only", action="store_true", help="3D export: no component models")


def build(args):
    a = args.action
    payload = {"action": a}
    if args.board_id:
        payload["board_id"] = args.board_id
    if a not in READ:
        if not args.why:
            raise SystemExit("KiCad changes require --why")
        payload["why"] = args.why
    if a in EDIT or a in ("save", "shot") or args.live:
        if not args.board_id:
            raise SystemExit("Live changes/snapshots require --board-id from kicad status")
    if a == "inspect":
        payload.update(kind=args.kind, reference=args.reference, limit=args.limit, offset=args.offset)
        if args.reference and args.kind == "all":
            payload["kind"] = "footprints"
    if a == "outline":
        payload.update(start=args.start, end=args.end)
    if a == "move":
        payload.update(reference=args.target, position=args.at, rotation=args.rotation)
    if a == "select":
        payload["references"] = [x.strip() for x in (args.refs or args.target or "").split(",") if x.strip()]
    if a == "route":
        try:
            points = [[float(v.strip()) for v in p.split(",")] for p in (args.points or "").split(";")]
        except ValueError:
            raise SystemExit("Route points must be 'x,y;x,y;...' in mm") from None
        payload.update(net=args.net, points=points, width=args.width, layer=args.layer)
    if a == "via":
        payload.update(net=args.net, position=args.at, diameter=args.diameter, drill=args.drill)
    if a == "exec":
        if not args.code:
            raise SystemExit("KiCad exec needs --code @script.py")
        payload["code"] = Path(args.code[1:]).read_text(encoding="utf-8") if args.code.startswith("@") else args.code
    if a in ("new", "save"):
        if not args.target:
            raise SystemExit("Give a .kicad_pcb destination (new also accepts .kicad_sch)")
        payload["path"] = args.target
        if a == "save":
            payload["include_project"] = args.include_project
    if a in ("drc", "erc", "export", "render"):
        if bool(args.input) == args.live or not args.output:
            raise SystemExit("Give exactly one of --input PATH / --live and --output PATH")
        payload.update(path=args.input, live=args.live, output=args.output, layers=args.layers, board_only=args.board_only)
    if a == "export":
        if args.target not in FORMATS:
            raise SystemExit("Choose export format: " + ", ".join(FORMATS))
        payload["format"] = args.target
    tier = "kicad" if a in READ else "kicad_edit" if a in EDIT else "kicad_file"
    return tier, payload
