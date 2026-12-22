# SPDX-License-Identifier: GPL-3.0-or-later
"""Studiohand's live FreeCAD GUI bridge. Loaded only by the user's FreeCAD."""
import base64
import contextlib
import hmac
import io
import importlib
import json
import os
import queue
import secrets
import shutil
import tempfile
import threading
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

VERSION = 2
PORT = 9893
MAX_REQUEST = 1024 * 1024
MAX_REPLY = 12 * 1024 * 1024
VIEWS = {"iso": "viewAxonometric", "front": "viewFront", "rear": "viewRear",
         "top": "viewTop", "bottom": "viewBottom", "left": "viewLeft", "right": "viewRight"}


# Deterministic, built-in handlers (also available in non-GUI FreeCAD tests).
CORE_FORMATS = {
    ".step": "Import", ".stp": "Import", ".iges": "Part", ".igs": "Part",
    ".brep": "Part", ".brp": "Part",
    ".stl": "Mesh", ".obj": "Mesh", ".ply": "Mesh", ".off": "Mesh",
}
SCRIPT_EXTS = {".py", ".pyw", ".pyc", ".pyo", ".fcmacro", ".fcscript", ".meshpy"}


def formats(app):
    """Discover installed handlers; macro/script formats are never file commands."""
    result = {}
    for action, method in (("import", "getImportType"), ("export", "getExportType")):
        table = {ext: [mod] for ext, mod in CORE_FORMATS.items()}
        getter = getattr(app, method, None)
        if callable(getter):
            for ext, mods in getter().items():
                ext = "." + ext.lower().lstrip(".")
                if ext in SCRIPT_EXTS or ext == ".fcstd":
                    continue
                # Some FreeCAD builds return duplicate module names in a list.
                if isinstance(mods, str):
                    mods = [mods]
                for mod in mods:
                    if isinstance(mod, str) and mod not in table.setdefault(ext, []):
                        table[ext].append(mod)
        result[action] = {ext: names for ext, names in sorted(table.items()) if names}
    result["import"][".fcstd"] = ["native merge"]
    return result


def format_handler(app, action, path, requested=None):
    table = formats(app)[action]
    name = Path(path).name.lower()
    ext = next((ext for ext in sorted(table, key=len, reverse=True) if name.endswith(ext)), None)
    if ext is None:
        raise ValueError("Unsupported FreeCAD format; run freecad formats")
    choices = table[ext]
    handler = requested or choices[0]
    if handler not in choices:
        raise ValueError("Handler is not registered for this extension; run freecad formats")
    return ext, handler


def _publish_export(path, objects, writer, overwrite):
    """Stage exporter output (including sidecars); refuse existing sidecars."""
    dest = Path(path)
    with tempfile.TemporaryDirectory(prefix=".studiohand-export-", dir=dest.parent) as tmp:
        staging = Path(tmp)
        writer(objects, str(staging / dest.name))
        if not (staging / dest.name).is_file() or not (staging / dest.name).stat().st_size:
            raise ValueError("FreeCAD did not create a nonempty export")
        outputs = sorted(staging.iterdir(), key=lambda p: (p.name == dest.name, p.name))
        for source in outputs:
            # Keep all outputs in the approved destination directory. Plugins
            # which generate nested assets should be used via trusted scripts.
            if source.is_symlink() or not source.is_file():
                raise ValueError("Exporter created unsupported nested or linked assets")
            target = dest.parent / source.name
            if target.is_symlink() or (target.exists() and (target != dest or not overwrite)):
                raise ValueError("Export destination or sidecar already exists: " + str(target))
        created = []
        try:
            for source in outputs:
                target = dest.parent / source.name
                if target == dest and overwrite:
                    os.replace(source, target)
                else:
                    # Exclusive creation prevents races with a person/other process.
                    with target.open("xb") as stream:
                        created.append(target)
                        with source.open("rb") as fh:
                            shutil.copyfileobj(fh, stream)
        except BaseException:
            for target in created:
                target.unlink(missing_ok=True)
            raise
        return [{"path": str(dest.parent / p.name),
                 "bytes": (dest.parent / p.name).stat().st_size} for p in outputs]


def _jsonable(value):
    # FreeCAD's Vector/Quantity/Shape objects are not JSON types.
    return json.loads(json.dumps(value, default=str, allow_nan=False))


def _atomic_text(path, text):
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent,
                                     delete=False) as fh:
        temporary = Path(fh.name)
        fh.write(text)
    try:
        if os.name != "nt":
            temporary.chmod(0o600)
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


class Commands:
    """All FreeCAD/Qt calls happen on the GUI thread."""
    def __init__(self, app, gui, home):
        self.app, self.gui, self.home = app, gui, Path(home)

    def _doc(self, name=None):
        doc = self.app.getDocument(name) if name else self.app.ActiveDocument
        if doc is None:
            raise ValueError("No document open. Use freecad new or open.")
        if name and (self.app.ActiveDocument is None or self.app.ActiveDocument.Name != name):
            raise ValueError("The active document changed; inspect it before trying again.")
        return doc

    def status(self):
        doc = self.app.ActiveDocument
        return {"version": list(self.app.Version()), "bridge_version": VERSION,
                "document": self._document(doc) if doc else None,
                "documents": [self._document(d) for d in self.app.listDocuments().values()]}

    def _transaction(self, doc, why):
        @contextlib.contextmanager
        def transaction():
            if getattr(doc, "UndoMode", 1) == 0:
                doc.UndoMode = 1
            doc.openTransaction("Studiohand: " + str(why)[:120])
            try:
                yield
                doc.recompute()
                doc.commitTransaction()
            except BaseException:
                doc.abortTransaction()
                raise
        return transaction()

    def _document(self, doc):
        try:
            dirty = bool(self.gui.getDocument(doc.Name).Modified)
        except (AttributeError, RuntimeError):
            dirty = None
        return {"name": doc.Name, "label": doc.Label, "file": doc.FileName or None,
                "objects": len(doc.Objects), "undo_count": getattr(doc, "UndoCount", None),
                "dirty": dirty,
                "needs_recompute": doc.isTouched() if callable(getattr(doc, "isTouched", None)) else None}

    @staticmethod
    def _object(obj, properties=False):
        view = getattr(obj, "ViewObject", None)
        data = {"name": obj.Name, "label": obj.Label, "type": obj.TypeId,
                "visible": bool(getattr(view, "Visibility", False)),
                "children": list(dict.fromkeys(x.Name for x in getattr(obj, "OutList", []))),
                "state": [str(x) for x in getattr(obj, "State", [])]}
        shape = getattr(obj, "Shape", None)
        # Infinite datum planes/axes are reference geometry, not measurable solids.
        if shape is not None and not shape.isNull() and obj.TypeId not in ("App::Line", "App::Plane"):
            bb = shape.BoundBox
            data["shape"] = {"valid": bool(shape.isValid()), "volume_mm3": shape.Volume,
                             "faces": len(shape.Faces), "edges": len(shape.Edges),
                             "solids": len(shape.Solids), "area_mm2": shape.Area,
                             "bounds_mm": [bb.XLength, bb.YLength, bb.ZLength]}
        mesh = getattr(obj, "Mesh", None)
        if mesh is not None:
            bb = mesh.BoundBox
            data["mesh"] = {"facets": mesh.CountFacets, "points": mesh.CountPoints,
                            "closed_solid": bool(mesh.isSolid()) if mesh.CountFacets else False,
                            "bounds_mm": [bb.XLength, bb.YLength, bb.ZLength]}
        if getattr(obj, "TypeId", "") == "Sketcher::SketchObject":
            data["sketch"] = {"fully_constrained": getattr(obj, "FullyConstrained", None),
                              "degrees_of_freedom": getattr(obj, "DoF", None),
                              "constraints": getattr(obj, "ConstraintCount", None)}
        if properties:
            data["properties"] = {name: str(getattr(obj, name, ""))[:2000]
                                  for name in obj.PropertiesList[:200]}
        return data

    def run(self, request):
        action, app, gui = request.get("action"), self.app, self.gui
        if action == "status":
            return self.status()
        if action == "formats":
            return formats(app)
        if action == "activate":
            name = request["name"]
            if name not in app.listDocuments():
                raise ValueError("Document not found; run freecad status")
            app.setActiveDocument(name)
            return self._document(app.ActiveDocument)
        if action == "new":
            label = str(request.get("name") or "Studiohand")
            doc = app.newDocument(label)
            return self._document(doc)
        if action == "open":
            doc = app.openDocument(request["path"])
            return self._document(doc)
        doc = self._doc(request.get("document"))
        if action == "inspect":
            target = request.get("object")
            if target:
                obj = doc.getObject(target)
                if obj is None:
                    raise ValueError("Object not found: use its internal Name from inspect")
                objects = [self._object(obj, True)]
            else:
                objects = [self._object(o) for o in doc.Objects[:500]]
            return {"document": self._document(doc), "objects": objects,
                    "selected": [o.Name for o in gui.Selection.getSelection() if o.Document == doc],
                    "truncated": not target and len(doc.Objects) > 500}
        if action == "validate":
            objects = [self._object(o) for o in doc.Objects
                       if getattr(o, "TypeId", "") not in ("App::Line", "App::Plane", "App::Origin")]
            invalid = [o["name"] for o in objects if o.get("shape", {}).get("valid") is False
                       or any(any(word in state.lower() for word in ("invalid", "error")) for state in o["state"])]
            return {"document": self._document(doc), "valid": not invalid,
                    "invalid_objects": invalid, "objects": objects[:500],
                    "truncated": len(objects) > 500}
        if action == "select":
            names = request["objects"]
            objects = [doc.getObject(name) for name in names]
            if any(o is None for o in objects):
                raise ValueError("Object not found; use internal Names from inspect")
            gui.Selection.clearSelection()
            for obj in objects:
                gui.Selection.addSelection(obj)
            return {"selected": names}
        if action == "recompute":
            doc.recompute()
            return self._document(doc)
        if action == "shot":
            view = gui.activeDocument().activeView()
            with tempfile.TemporaryDirectory(prefix="shot-", dir=self.home) as folder:
                path = Path(folder) / "viewport.png"
                view.saveImage(str(path), 1280, 800, "Current")
                image = path.read_bytes()
            if not image.startswith(b"\x89PNG\r\n\x1a\n"):
                raise ValueError("FreeCAD did not return a PNG viewport image")
            return {"document": self._document(doc),
                    "_screenshot_b64": base64.b64encode(image).decode("ascii")}
        if action == "view":
            view = gui.activeDocument().activeView()
            if request.get("view"):
                getattr(view, VIEWS[request["view"]])()
            if request.get("fit"):
                view.fitAll()
            return {"document": self._document(doc)}
        if action == "exec":
            import Part
            import Sketcher
            code = compile(request["code"], "<Studiohand FreeCAD>", "exec")
            namespace = {"App": app, "Gui": gui, "FreeCAD": app, "FreeCADGui": gui,
                         "Part": Part, "Sketcher": Sketcher, "doc": doc, "result": None}
            stdout, stderr = io.StringIO(), io.StringIO()
            with self._transaction(doc, request.get("why") or "edit"):
                with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
                    exec(code, namespace, namespace)
            try:
                value = _jsonable(namespace.get("result"))
            except (ValueError, TypeError, RecursionError):
                value = "<result could not be serialized; the edit was committed>"
            return {"document": self._document(doc), "result": value,
                    "stdout": stdout.getvalue()[-16000:], "stderr": stderr.getvalue()[-16000:]}
        if action in ("undo", "redo"):
            if getattr(doc, "UndoCount" if action == "undo" else "RedoCount", 0) == 0:
                raise ValueError("Nothing to " + action)
            getattr(doc, action)()
            doc.recompute()
            return self._document(doc)
        if action == "save":
            path = request["path"]
            if os.path.exists(path) and not request.get("overwrite"):
                raise ValueError("File exists; use --overwrite to replace it")
            doc.recompute()
            doc.saveAs(path)
            if not Path(path).is_file():
                raise ValueError("FreeCAD did not save the document")
            return self._document(doc)
        if action == "import":
            path = request["path"]
            if not Path(path).is_file():
                raise ValueError("Import file not found")
            ext, handler = format_handler(app, action, path, request.get("handler"))
            before = {obj.Name for obj in doc.Objects}
            with self._transaction(doc, request.get("why") or "import " + Path(path).name):
                if ext == ".fcstd":
                    doc.mergeProject(path)
                else:
                    reader = getattr(importlib.import_module(handler), "insert", None)
                    if not callable(reader):
                        raise ValueError("Registered handler has no insert API: " + handler)
                    reader(path, doc.Name)
                if app.ActiveDocument is None or app.ActiveDocument.Name != doc.Name:
                    raise ValueError("Importer changed the active document; inspect before continuing")
                added = [obj for obj in doc.Objects if obj.Name not in before]
                if not added:
                    raise ValueError("Importer did not add any objects")
            return {"document": self._document(doc), "handler": handler,
                    "added": [self._object(o) for o in added[:500]], "count": len(added)}
        if action == "export":
            path = request["path"]
            if os.path.exists(path) and not request.get("overwrite"):
                raise ValueError("File exists; use --overwrite to replace it")
            names = request.get("objects") or []
            if request.get("all"):
                roots = getattr(doc, "RootObjects", None)
                if roots is None:
                    roots = [o for o in doc.Objects if not getattr(o, "InList", [])]
                objects = [o for o in roots if getattr(o, "Visibility", True)
                           and getattr(o, "TypeId", "") not in ("App::Origin", "App::Line", "App::Plane")]
            else:
                objects = ([doc.getObject(name) for name in names] if names else
                           [o for o in gui.Selection.getSelection() if o.Document == doc])
            if not objects or any(o is None for o in objects):
                raise ValueError("Select objects, use --objects internal Names, or --all for visible root objects")
            doc.recompute()
            _, handler = format_handler(app, action, path, request.get("handler"))
            writer = getattr(importlib.import_module(handler), "export", None)
            if not callable(writer):
                raise ValueError("Registered handler has no export API: " + handler)
            outputs = _publish_export(path, objects, writer, request.get("overwrite") is True)
            return {"path": path, "handler": handler, "objects": [o.Name for o in objects], "files": outputs}
        raise ValueError("Unknown FreeCAD action")


class Bridge:
    """Loopback-only, session-token authenticated HTTP; the worker only queues work."""
    def __init__(self, commands, qtcore, home, port=PORT):
        self.commands, self.home = commands, Path(home)
        self.token = secrets.token_urlsafe(32)
        self.pending = queue.Queue(maxsize=1)
        self.busy = threading.Lock()
        self.closed = False
        owner = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *unused):
                pass

            def setup(self):
                super().setup()
                self.connection.settimeout(5)

            def reply(self, status, value):
                try:
                    data = json.dumps(value, default=str, allow_nan=False).encode("utf-8")
                    if len(data) > MAX_REPLY:
                        raise ValueError("FreeCAD response too large")
                except (ValueError, TypeError):
                    status, data = 400, b'{"status":"error","error":"FreeCAD response too large or not JSON"}'
                try:
                    self.send_response(status)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(data)))
                    self.end_headers()
                    self.wfile.write(data)
                except OSError:
                    pass

            def do_POST(self):
                if (self.path != "/command" or self.headers.get("Origin") is not None
                        or self.headers.get("Host") != f"127.0.0.1:{owner.server.server_port}"
                        or not hmac.compare_digest(self.headers.get("X-Studiohand-Token", ""),
                                                   owner.token)):
                    self.reply(403, {"status": "error", "error": "FreeCAD bridge authorization refused"})
                    return
                try:
                    size = int(self.headers.get("Content-Length", "0"))
                    if size < 1 or size > MAX_REQUEST:
                        raise ValueError("Invalid request size")
                    payload = json.loads(self.rfile.read(size))
                    if not isinstance(payload, dict):
                        raise ValueError("Request must be an object")
                except (ValueError, OSError):
                    self.reply(400, {"status": "error", "error": "Invalid FreeCAD request"})
                    return
                if owner.closed or not owner.busy.acquire(blocking=False):
                    self.reply(409, {"status": "error", "error": "FreeCAD is busy; wait and inspect again"})
                    return
                # A queued operation that times out before the GUI picks it up will never run.
                job = {"payload": payload, "done": threading.Event(), "guard": threading.Lock(),
                       "started": False, "cancelled": False, "reply": None}
                try:
                    owner.pending.put_nowait(job)
                except queue.Full:
                    owner.busy.release()
                    self.reply(409, {"status": "error", "error": "FreeCAD is busy"})
                    return
                if not job["done"].wait(100):
                    with job["guard"]:
                        if not job["started"]:
                            job["cancelled"] = True
                    self.reply(408, {"status": "error", "error": (
                        "FreeCAD timed out; a started operation may still finish. Inspect before retrying.")})
                else:
                    self.reply(200, job["reply"])

        self.server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
        self.server.daemon_threads = True
        self.timer = qtcore.QTimer()
        self.timer.timeout.connect(self.poll)
        try:
            _atomic_text(self.home / "endpoint.json",
                         json.dumps({"version": VERSION, "port": self.server.server_port, "token": self.token}))
            self.timer.start(80)
            threading.Thread(target=self.server.serve_forever, daemon=True).start()
        except BaseException:
            self.timer.stop()
            self.server.server_close()
            raise

    def poll(self):
        try:
            job = self.pending.get_nowait()
        except queue.Empty:
            return
        with job["guard"]:
            if job["cancelled"]:
                job["reply"] = {"status": "error", "error": "Queued FreeCAD command expired"}
                self.busy.release()
                job["done"].set()
                return
            job["started"] = True
        # No nested Qt timer calls while a macro processes GUI events.
        self.timer.stop()
        try:
            result = self.commands.run(job["payload"])
            job["reply"] = {"status": "ok", "result": result}
        except BaseException as exc:
            job["reply"] = {"status": "error", "error": f"{type(exc).__name__}: {exc}\n{traceback.format_exc()[-4000:]}"[:6000]}
        finally:
            self.busy.release()
            job["done"].set()
            if not self.closed:
                self.timer.start(80)

    def close(self):
        self.closed = True
        self.timer.stop()
        self.server.shutdown()
        self.server.server_close()
        endpoint = self.home / "endpoint.json"
        try:
            if json.loads(endpoint.read_text(encoding="utf-8")).get("token") == self.token:
                endpoint.unlink()
        except (OSError, ValueError):
            pass


def start(home):
    import FreeCAD as App
    import FreeCADGui as Gui
    try:
        from PySide import QtCore
    except ImportError:
        try:
            from PySide6 import QtCore
        except ImportError:
            from PySide2 import QtCore
    if getattr(Gui, "_studiohand_bridge", None) is not None:
        App.Console.PrintMessage("Studiohand bridge is already loaded. Restart FreeCAD to update it.\n")
        return
    try:
        bridge = Bridge(Commands(App, Gui, home), QtCore, home)
    except Exception as exc:
        App.Console.PrintError(f"Studiohand bridge could not start: {exc}\n")
        return
    Gui._studiohand_bridge = bridge  # keep the timer alive for the GUI session
    QtCore.QCoreApplication.instance().aboutToQuit.connect(bridge.close)
    App.Console.PrintMessage("Studiohand FreeCAD bridge connected.\n")


if __name__ == "__main__":
    start(Path(__file__).resolve().parent)
