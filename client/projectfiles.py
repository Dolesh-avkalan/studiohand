# SPDX-License-Identifier: GPL-3.0-or-later
"""Project workspace format helpers (pure functions, stdlib only).

Everything here is deterministic and offline so it can be unit-tested and
reused by humans' own tools. The on-disk format is specified in
docs/project-format.md.

projects/<slug>/
    PROJECT.md          human-readable project file (source of truth for intent)
    project.json        machine-readable manifest (SCHEMA below)
    events-tail.jsonl   recent command log (mirrored by the gateway)
    scripts/<id>.py     every successful exec, in order -> replayable build
    sessions/<ts>.md    per-session handoff notes
    screenshots/        viewport captures
"""

import json
import re
import sys
from datetime import datetime, timezone
from pathlib import Path

SCHEMA_VERSION = 1
SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,48}$")
STATUSES = ("active", "paused", "done", "archived")
NOTE_KINDS = ("note", "decision", "milestone", "todo", "issue")
TEMPLATE_DIR = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent.parent)) / "templates"

_FALLBACK_PROJECT_MD = "# {title}\n\n> {description}\n\n**Slug:** `{slug}` · **Status:** {status} · **Created:** {created_date}\n\n## Log\n\n- {created_date} [milestone] Project created.\n"
_FALLBACK_SESSION_MD = "# Session {date} — {slug}\n\n## What was done\n\n{summary}\n\n## Next\n\n{next}\n\n## Notes\n\n{notes}\n"


def utcnow():
    return datetime.now(timezone.utc)


def iso(dt=None):
    return (dt or utcnow()).strftime("%Y-%m-%dT%H:%M:%SZ")


def valid_slug(slug):
    return bool(slug) and bool(SLUG_RE.match(slug))


def title_from_slug(slug):
    return " ".join(w.capitalize() for w in slug.split("-")) or slug


def _template(name, fallback):
    p = TEMPLATE_DIR / name
    try:
        return p.read_text(encoding="utf-8")
    except OSError:
        return fallback


def _fill(template, **values):
    # str.format would choke on literal braces in templates (code blocks etc.)
    out = template
    for k, v in values.items():
        out = out.replace("{" + k + "}", str(v))
    return out


def new_manifest(slug, description="", title=None, now=None):
    now = now or utcnow()
    return {
        "schema": SCHEMA_VERSION,
        "slug": slug,
        "title": title or title_from_slug(slug),
        "description": description or "",
        "status": "active",
        "created": iso(now),
        "updated": iso(now),
        "tags": [],
        "saves": [],
        "last_session": None,
    }


def render_project_md(manifest):
    created = manifest.get("created", iso())[:10]
    return _fill(_template("PROJECT.md", _FALLBACK_PROJECT_MD),
                 title=manifest.get("title") or manifest["slug"],
                 description=manifest.get("description") or "(no description yet)",
                 slug=manifest["slug"], status=manifest.get("status", "active"),
                 created_date=created)


def dump_manifest(manifest):
    return json.dumps(manifest, indent=2, ensure_ascii=False) + "\n"


def touch(manifest, now=None, **changes):
    m = dict(manifest)
    m.update(changes)
    m["schema"] = SCHEMA_VERSION
    m["updated"] = iso(now)
    return m


def append_note(project_md, text, kind="note", now=None):
    """Append a dated bullet to the '## Log' section (created if missing)."""
    if kind not in NOTE_KINDS:
        raise ValueError(f"kind must be one of {NOTE_KINDS}")
    text = " ".join(str(text).split())
    if not text:
        raise ValueError("empty note")
    line = f"- {iso(now)[:10]} [{kind}] {text}"
    lines = project_md.rstrip("\n").split("\n")
    try:
        start = next(i for i, l in enumerate(lines) if l.strip().lower() == "## log")
    except StopIteration:
        return project_md.rstrip("\n") + f"\n\n## Log\n\n{line}\n"
    end = next((i for i in range(start + 1, len(lines)) if lines[i].startswith("## ")), len(lines))
    insert_at = end
    while insert_at > start + 1 and not lines[insert_at - 1].strip():
        insert_at -= 1
    lines.insert(insert_at, line)
    if end < len(lines) - 1 and lines[insert_at + 1].strip():
        lines.insert(insert_at + 1, "")
    return "\n".join(lines) + "\n"


def script_filename(cmd_id):
    return f"{cmd_id}.py"


def script_body(code, cmd_id, why="", channel="", ts=None):
    header = [
        f"# id: {cmd_id}",
        f"# when: {ts or iso()}",
        f"# why: {' '.join((why or '').split()) or '-'}",
    ]
    if channel:
        header.append(f"# channel: {channel}")
    return "\n".join(header) + "\n\n" + code.rstrip("\n") + "\n"


def parse_script(text):
    """Return (meta dict, code) for a recorded script."""
    meta, lines = {}, text.split("\n")
    i = 0
    while i < len(lines) and lines[i].startswith("# ") and ":" in lines[i]:
        k, v = lines[i][2:].split(":", 1)
        meta[k.strip()] = v.strip()
        i += 1
    while i < len(lines) and not lines[i].strip():
        i += 1
    return meta, "\n".join(lines[i:])


def select_scripts(names, start=None, stop=None):
    """Sorted script names within [start, stop] by id (inclusive)."""
    ids = sorted(n for n in names if n.endswith(".py"))
    out = []
    for n in ids:
        cid = n[:-3]
        if start and cid < start:
            continue
        if stop and cid > stop:
            continue
        out.append(n)
    return out


def session_filename(now=None):
    return (now or utcnow()).strftime("%Y%m%dT%H%M%SZ") + ".md"


def render_session_md(slug, summary, next_steps="", notes="", author="agent", now=None):
    now = now or utcnow()
    return _fill(_template("SESSION.md", _FALLBACK_SESSION_MD),
                 date=now.strftime("%Y-%m-%d"), ts=iso(now), slug=slug, author=author,
                 summary=summary.strip() or "-", next=(next_steps or "").strip() or "-",
                 notes=(notes or "").strip() or "-")


def format_context(bundle):
    """Human-readable session-start briefing from a context bundle dict."""
    out = ["# Studiohand session", ""]
    conn = bundle.get("connection") or {}
    if conn:
        state = "ONLINE" if conn.get("ok") else "OFFLINE"
        out.append(f"Blender: {state}"
                   + (f" · version {conn['blender']}" if conn.get("blender") else "")
                   + (f" · channel {conn['channel']}" if conn.get("channel") else "")
                   + (f" · {conn['error']}" if conn.get("error") else ""))
        bs = bundle.get("blender_state") or {}
        if bs:
            out.append(f"Open file: {bs.get('file')}"
                       + (" · UNSAVED CHANGES" if bs.get("dirty") else " · saved"))
            out.append(f"Scene `{bs.get('scene')}` · camera `{bs.get('camera')}` · frame "
                       f"{bs.get('frame')} of {bs.get('frame_range')} @ {bs.get('fps')} fps · "
                       f"{bs.get('engine')} {bs.get('samples') or ''} · output {bs.get('output_size')}")
            if bs.get("material_override"):
                out.append(f"Material override ON: `{bs['material_override']}`")
            if bs.get("objects_without_material"):
                out.append(f"Objects without material: {', '.join(bs['objects_without_material'][:8])}")
            if bs.get("busy_rendering"):
                out.append("Blender is RENDERING — commands will wait")
        out.append("")
    out.append("## Projects")
    out.append("")
    projects = bundle.get("projects") or []
    if not projects:
        out.append("(none yet — start one with `project start --name <slug> --desc \"...\"`)")
    for p in projects:
        out.append(f"- `{p['slug']}` — {p.get('status', '?')} — {p.get('title', '')}"
                   + (f" (updated {p['updated'][:10]})" if p.get("updated") else ""))
    cur = bundle.get("project")
    if cur:
        out += ["", f"## Project `{cur['slug']}`", ""]
        out.append((cur.get("project_md") or "(no PROJECT.md)").rstrip())
        if cur.get("last_session"):
            out += ["", "## Last session note", "", cur["last_session"].rstrip()]
        if cur.get("recent_events"):
            out += ["", "## Recent commands (newest last)", ""]
            for e in cur["recent_events"]:
                out.append(f"- {e.get('ts', '')} {e.get('cmd', '')} {e.get('status', '')}"
                           + (f" — {e['why']}" if e.get("why") else "")
                           + (f" — ERROR {e['error']}" if e.get("error") else ""))
        if cur.get("scripts"):
            out += ["", f"## Build scripts ({cur.get('scripts_total', len(cur['scripts']))} total, latest shown)", ""]
            out += [f"- {s}" for s in cur["scripts"]]
    return "\n".join(out) + "\n"
