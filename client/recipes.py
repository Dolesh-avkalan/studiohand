# SPDX-License-Identifier: GPL-3.0-or-later
"""`feature`: run and save features of programs. The inputs are filled in here; the PC gets an ordinary `app run`."""

import json
import re
from pathlib import Path

_INPUT = re.compile(r"\{([a-z][a-z0-9_]*)\}")


def fill(feature, given):
    """(args, files, stdin) of a feature with its inputs filled in."""
    inputs = feature.get("inputs") or {}
    wrong = [k for k in given if k not in inputs]
    if wrong:
        raise ValueError(f"no input called {wrong[0]!r} (it has: {', '.join(inputs) or 'none'})")
    vals = {k: v["default"] for k, v in inputs.items() if "default" in v}
    vals.update(given)
    for k, v in inputs.items():
        if k not in vals and not v.get("optional"):
            raise ValueError(f"missing --set {k}=... ({v['about']})")
        if v.get("choices") and k in vals and vals[k] not in v["choices"]:
            raise ValueError(f"{k} must be one of: {', '.join(v['choices'])}")

    def put(text):
        return _INPUT.sub(lambda m: vals.get(m[1], "" if m[1] in inputs else m[0]), text)

    def whole(text):
        return all(m in vals for m in _INPUT.findall(text) if m in inputs)

    args = []
    for a in feature.get("args") or []:
        part = a if isinstance(a, list) else [a]
        if all(whole(x) for x in part):         # an optional part without its input is left out
            args += [put(x) for x in part]
    files = {k: put(v) for k, v in (feature.get("files") or {}).items()}
    return args, files, put(feature["stdin"]) if feature.get("stdin") else None


def add_parser(sub, common):
    p = sub.add_parser("feature", parents=[common],
                       help="saved features of programs: list, show, run, or save what you worked out")
    p.add_argument("action", choices=["list", "show", "run", "save", "remove"])
    p.add_argument("program", nargs="?", default=None, help="program name from `app list`")
    p.add_argument("name", nargs="?", default=None, help="feature name")
    p.add_argument("--set", action="append", default=[], metavar="INPUT=VALUE", help="run: one input (repeatable)")
    p.add_argument("--from", dest="source", default=None, metavar="@FILE", help="save: the JSON file with the features")
    p.add_argument("--replace", action="store_true", help="save: overwrite features of the same name")
    p.add_argument("--dry-run", action="store_true", help="run: only show the command")
    p.add_argument("--detach", action="store_true", help="run: return an id at once (`job --status ID`)")
    p.add_argument("--wait", type=float, nargs="?", const=3600, default=None,
                   help="run: wait until it ends, printing progress")
    p.add_argument("--job-timeout", type=float, default=None, dest="job_timeout", help="run: seconds it may take")
    p.add_argument("--why", default=None)


def run(args, call, emit, run_app):
    """call(type, payload) -> response; run_app(program, args, files, stdin) sends the ordinary `app run`."""
    def finish(r):
        emit({"status": r.get("status"), "type": "feature", "result": r.get("result"), "error": r.get("error"),
              "channel": r.get("channel")})

    if args.action != "list" and not args.program:
        raise SystemExit(f"feature {args.action}: give the program's name (`feature list` shows them)")
    if args.action in ("run", "remove") and not args.name:
        raise SystemExit(f"feature {args.action}: give the feature's name (`feature show {args.program}`)")
    if args.action in ("list", "show"):
        return finish(call("feature", {"program": args.program, "name": args.name}))
    why = args.why or f"feature {args.action} {args.program} {args.name or ''}".strip()
    if args.action == "remove":
        return finish(call("feature_save", {"program": args.program, "remove": args.name, "why": why}))
    if args.action == "save":
        if not args.source:
            raise SystemExit("feature save: give the JSON file, --from @file.json")
        try:
            spec = json.loads(Path(args.source.removeprefix("@")).read_text(encoding="utf-8-sig"))
        except ValueError as e:
            raise SystemExit(f"feature save: not JSON ({e})") from None
        if not isinstance(spec, dict):
            raise SystemExit("feature save: the file must hold an object")
        if spec.get("program") not in (None, args.program):
            raise SystemExit(f"feature save: the file is for {spec['program']}, not {args.program}")
        return finish(call("feature_save", {"program": args.program, "features": spec.get("features"),
                                            "replace": args.replace, "why": why}))
    r = call("feature", {"program": args.program, "name": args.name})
    if r.get("status") != "ok":
        return finish(r)
    feature, given = r["result"]["features"][args.name], {}
    for s in args.set:
        k, sep, v = s.partition("=")
        if not sep:
            raise SystemExit(f"--set needs INPUT=VALUE, not {s!r}")
        given[k] = v
    try:
        argv, files, stdin = fill(feature, given)
    except ValueError as e:
        raise SystemExit(f"feature {args.program} {args.name}: {e}") from None
    if args.dry_run:
        return emit({"status": "ok", "type": "feature",
                     "result": {"program": args.program, "args": argv, "files": files, "stdin": stdin}})
    args.why, args.job_timeout = why, args.job_timeout or feature.get("timeout")
    return run_app(args.program, argv, files, stdin)
