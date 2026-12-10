# SPDX-License-Identifier: GPL-3.0-or-later
"""Per-project text memory for Studiohand.

A project lives in <root>/<project>/ and may contain only a fixed set of
files.  Every path is validated, and links are resolved so that they can
never lead outside the project folder.
"""

from __future__ import annotations

import json
import os
import re
import tempfile
import threading
from pathlib import Path

MAX_FILE_BYTES = 1024 * 1024
MAX_FILES = 50
MAX_LOG_BYTES = 5 * 1024 * 1024

_TEMP_PREFIX = ".sh-tmp-"
_FOLDERS = ("scripts", "scripts/retired", "sessions")
_PROJECT_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")
_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,119}$")
_RESERVED_PROJECTS = (
    {"con", "prn", "aux", "nul"}
    | {f"com{i}" for i in range(1, 10)}
    | {f"lpt{i}" for i in range(1, 10)}
)

# -- small helpers ---------------------------------------------------------

def _is_link(path: Path) -> bool:
    """True for symlinks and (on Windows) junctions."""
    try:
        if path.is_symlink():
            return True
        checker = getattr(path, "is_junction", None)
        return bool(checker()) if checker is not None else False
    except OSError:
        return False

def _inside(child: Path, base: Path) -> bool:
    """True when child is base or below it (case-insensitive on Windows)."""
    try:
        c = os.path.normcase(os.path.abspath(os.fspath(child)))
        b = os.path.normcase(os.path.abspath(os.fspath(base)))
        return os.path.commonpath([c, b]) == b
    except (OSError, ValueError):
        return False

def _resolve(path: Path, label: str) -> Path:
    try:
        return path.resolve()
    except (OSError, RuntimeError) as exc:
        raise ValueError(f"could not resolve a path in the project: {label}") from exc

def _check_project(project: str) -> None:
    if not isinstance(project, str) or not _PROJECT_RE.match(project):
        raise ValueError(
            "project name must be 1-64 characters of a-z, 0-9, '_' or '-', "
            "starting with a letter or digit"
        )
    if project in _RESERVED_PROJECTS:
        raise ValueError(
            f"'{project}' is a reserved name on Windows; choose another project name"
        )

def _valid_name(segment: str, suffix: str) -> bool:
    if not segment.endswith(suffix):
        return False
    return bool(_NAME_RE.match(segment[: -len(suffix)]))

def _check_rel_path(path: str) -> str:
    """Return the path unchanged if it is one of the few allowed workspace files."""
    if not isinstance(path, str) or not path:
        raise ValueError("file path must be text")
    if "\\" in path:
        raise ValueError(f"use forward slashes in file paths: {path}")
    if ".." in path:
        raise ValueError(f"file path may not contain '..': {path}")
    if path.startswith("/"):
        raise ValueError(f"file path must be relative to the project: {path}")
    parts = path.split("/")
    if any(part == "" for part in parts):
        raise ValueError(f"file path has an empty part: {path}")
    if len(parts) == 1 and parts[0] in ("PROJECT.md", "project.json"):
        return path
    if len(parts) == 2 and parts[0] == "scripts" and _valid_name(parts[1], ".py"):
        return path
    if (
        len(parts) == 3
        and parts[0] == "scripts"
        and parts[1] == "retired"
        and _valid_name(parts[2], ".py")
    ):
        return path
    if len(parts) == 2 and parts[0] == "sessions" and _valid_name(parts[1], ".md"):
        return path
    raise ValueError(
        "not a workspace file (allowed: PROJECT.md, project.json, "
        "scripts/<name>.py, scripts/retired/<name>.py, sessions/<name>.md): "
        f"{path}"
    )

def _walk_dir(base: Path, parts, label: str) -> Path:
    """Resolve folder components below base, refusing links that leave base."""
    current = base
    for part in parts:
        nxt = current / part
        if _is_link(nxt):
            target = _resolve(nxt, label)
            if not _inside(target, base):
                raise ValueError(f"refusing to follow a link outside the project: {label}")
            if not target.is_dir():
                raise ValueError(f"not a folder in the project: {label}")
            current = target
        elif nxt.exists():
            if not nxt.is_dir():
                raise ValueError(f"a file is in the way: {label}")
            current = nxt
        else:
            current = nxt  # will be created later
    return current

def _atomic_write(target: Path, data: bytes, rel: str) -> None:
    fd, temp = tempfile.mkstemp(
        prefix=_TEMP_PREFIX, suffix=".tmp", dir=str(target.parent)
    )
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp, target)
    except OSError as exc:
        raise OSError(f"could not save {rel}: {exc.strerror or exc}") from exc
    finally:
        try:
            os.unlink(temp)
        except OSError:
            pass

def _iter_last_lines(handle, block: int = 65536):
    """Yield the lines of an open binary file, newest first, without loading it all."""
    handle.seek(0, os.SEEK_END)
    position = handle.tell()
    carry = b""
    while position > 0:
        step = min(block, position)
        position -= step
        handle.seek(position)
        lines = (handle.read(step) + carry).split(b"\n")
        carry = lines[0]
        for raw in reversed(lines[1:]):
            yield raw.rstrip(b"\r")
    if carry:
        yield carry.rstrip(b"\r")

def _read_events(base: Path, n: int):
    path = base / "events.jsonl"
    try:
        if _is_link(path) and not _inside(_resolve(path, path.name), base):
            raise ValueError("refusing to follow a link outside the project: events.jsonl")
        found = []
        with open(path, "rb") as handle:
            for raw in _iter_last_lines(handle):
                if not raw.strip():
                    continue
                try:
                    value = json.loads(raw.decode("utf-8"))
                except (UnicodeDecodeError, ValueError, RecursionError):
                    continue
                if isinstance(value, dict):
                    found.append(value)
                    if len(found) >= n:
                        break
    except FileNotFoundError:
        return []
    found.reverse()
    return found

def _title_from_slug(slug: str) -> str:
    words = [word for word in re.split(r"[-_]+", slug) if word]
    text = " ".join(words)
    return text[:1].upper() + text[1:] if text else slug

def _project_info(data: dict) -> dict:
    info = {}
    title = data.get("title")
    if isinstance(title, str) and title.strip():
        info["title"] = title
    status = data.get("status")
    if isinstance(status, str) and status.strip():
        info["status"] = status
    updated = data.get("updated")
    if isinstance(updated, str):
        info["updated"] = updated
    description = data.get("description")
    if isinstance(description, str):
        info["description"] = description
    return info

def _ts_key(entry: dict) -> str:
    ts = entry.get("ts")
    return ts if isinstance(ts, str) else ""

# -- the workspace ---------------------------------------------------------

class Workspace:
    """Text memory for the projects below one workspace folder."""

    def __init__(self, root):
        self.root = Path(root)
        self._log_lock = threading.Lock()

    # -- paths -------------------------------------------------------------

    def _base(self, project: str) -> Path:
        _check_project(project)
        base = _resolve(self.root / project, project)
        if base.exists() and not base.is_dir():
            raise ValueError(f"project path is not a folder: {project}")
        return base

    @staticmethod
    def _target_in(base: Path, rel: str):
        parts = rel.split("/")
        parent = _walk_dir(base, parts[:-1], rel)
        name = parts[-1]
        target = parent / name
        if _is_link(target) and not _inside(_resolve(target, rel), base):
            raise ValueError(f"refusing to follow a link outside the project: {rel}")
        return parent, name

    def _target(self, project: str, rel: str):
        return self._target_in(self._base(project), rel)

    def _file_exists(self, project: str, rel: str) -> bool:
        parent, name = self._target(project, rel)
        return (parent / name).is_file()

    def _ensure_project_dir(self, base: Path, project: str) -> None:
        try:
            base.mkdir(parents=True, exist_ok=True)
        except FileExistsError as exc:
            raise ValueError(f"project path is not a folder: {project}") from exc
        except OSError as exc:
            raise OSError(
                f"could not create the folder for {project}: {exc.strerror or exc}"
            ) from exc

    # -- reading and writing ----------------------------------------------

    def read(self, project: str, path: str):
        rel = _check_rel_path(path)
        parent, name = self._target(project, rel)
        target = parent / name
        try:
            if target.is_dir():
                return None
            return target.read_text(encoding="utf-8")
        except FileNotFoundError:
            return None
        except UnicodeDecodeError as exc:
            raise ValueError(f"not valid UTF-8 text: {rel}") from exc

    def names(self, project: str, folder: str):
        if folder not in _FOLDERS:
            raise ValueError("folder must be 'scripts', 'scripts/retired' or 'sessions'")
        base = self._base(project)
        directory = _walk_dir(base, folder.split("/"), folder)
        try:
            entries = list(os.scandir(directory))
        except OSError:
            return []
        found = []
        for entry in entries:
            if entry.name.startswith(_TEMP_PREFIX):
                continue
            try:
                if entry.is_file():
                    found.append(entry.name)
            except OSError:
                continue
        return sorted(found)

    def write(self, project: str, files):
        _check_project(project)
        if not isinstance(files, dict):
            raise ValueError("files must be a dict of path -> text (or None to delete)")
        if len(files) > MAX_FILES:
            raise ValueError(f"too many files in one write (max {MAX_FILES})")

        # Validate every path and every size before touching the project.
        planned = {}
        for raw_path, text in files.items():
            rel = _check_rel_path(raw_path)
            if text is None:
                planned[rel] = None
                continue
            if not isinstance(text, str):
                raise ValueError(f"file text must be text (or None to delete): {rel}")
            data = text.encode("utf-8")
            if len(data) > MAX_FILE_BYTES:
                raise ValueError(f"file is larger than 1 MB: {rel}")
            planned[rel] = data

        base = self._base(project)
        targets = {rel: self._target_in(base, rel) for rel in planned}
        for rel, (parent, name) in targets.items():
            if (parent / name).is_dir():
                raise ValueError(f"a folder is in the way: {rel}")

        changed = []
        for rel in sorted(planned):
            parent, name = targets[rel]
            target = parent / name
            data = planned[rel]
            if data is None:
                try:
                    target.unlink()
                except FileNotFoundError:
                    continue
                except OSError as exc:
                    raise OSError(
                        f"could not delete {rel}: {exc.strerror or exc}"
                    ) from exc
                changed.append(rel)
                continue
            try:
                parent.mkdir(parents=True, exist_ok=True)
            except OSError as exc:
                raise OSError(
                    f"could not create a folder for {rel}: {exc.strerror or exc}"
                ) from exc
            if not _inside(_resolve(parent, rel), base):
                raise ValueError(f"refusing to follow a link outside the project: {rel}")
            _atomic_write(target, data, rel)
            changed.append(rel)
        return sorted(changed)

    # -- project list ------------------------------------------------------

    def _project_slugs(self):
        try:
            entries = list(os.scandir(self.root))
        except OSError:
            return []
        slugs = []
        for entry in entries:
            try:
                if not entry.is_dir():
                    continue
            except OSError:
                continue
            if _PROJECT_RE.match(entry.name) and entry.name not in _RESERVED_PROJECTS:
                slugs.append(entry.name)
        return sorted(slugs)

    def projects(self):
        result = []
        for slug in self._project_slugs():
            try:
                has_json = self._file_exists(slug, "project.json")
            except (OSError, ValueError):
                has_json = False
            try:
                has_md = self._file_exists(slug, "PROJECT.md")
            except (OSError, ValueError):
                has_md = False
            if not (has_json or has_md):
                continue
            info = {
                "slug": slug,
                "title": _title_from_slug(slug),
                "status": "unknown",
                "updated": "",
                "description": "",
            }
            if has_json:
                data = None
                try:
                    raw = self.read(slug, "project.json")
                except (OSError, ValueError):
                    raw = None
                if raw is not None:
                    try:
                        parsed = json.loads(raw)
                    except (ValueError, RecursionError):
                        parsed = None
                    if isinstance(parsed, dict):
                        data = parsed
                if data is not None:
                    info.update(_project_info(data))
            result.append(info)
        result.sort(key=lambda item: item["slug"])
        return result

    # -- event log ---------------------------------------------------------

    def log(self, project: str, entry) -> None:
        if not isinstance(entry, dict):
            raise ValueError("log entry must be a dict")
        base = self._base(project)
        self._ensure_project_dir(base, project)
        path = base / "events.jsonl"
        data = (json.dumps(entry, ensure_ascii=False) + "\n").encode("utf-8")
        with self._log_lock:
            if _is_link(path) and not _inside(_resolve(path, path.name), base):
                raise ValueError(
                    "refusing to follow a link outside the project: events.jsonl"
                )
            try:
                size = path.stat().st_size
            except FileNotFoundError:
                size = 0
            if size > MAX_LOG_BYTES:
                try:
                    os.replace(path, base / "events.1.jsonl")
                except OSError as exc:
                    raise OSError(
                        f"could not rotate the log for {project}: {exc.strerror or exc}"
                    ) from exc
            try:
                with open(path, "ab") as handle:
                    handle.write(data)
                    handle.flush()
            except OSError as exc:
                raise OSError(
                    f"could not write the log for {project}: {exc.strerror or exc}"
                ) from exc

    def events(self, project: str, n: int = 50):
        base = self._base(project)
        if not isinstance(n, int) or n <= 0:
            return []
        return _read_events(base, n)

    def recent(self, n: int = 30):
        if not isinstance(n, int) or n <= 0:
            return []
        collected = []
        for slug in self._project_slugs():
            try:
                entries = self.events(slug, n)
            except (OSError, ValueError):
                continue
            for entry in entries:
                item = dict(entry)
                item["project"] = slug
                collected.append(item)
        collected.sort(key=_ts_key, reverse=True)
        return collected[:n]
