# SPDX-License-Identifier: GPL-3.0-or-later
"""Studiohand's live FreeCAD GUI bridge. Loaded only by the user's FreeCAD."""
import base64
import contextlib
import hmac
import io
import json
import os
import queue
import secrets
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

VERSION = 1
PORT = 9893
MAX_REQUEST = 1024 * 1024
MAX_REPLY = 12 * 1024 * 1024
VIEWS = {"iso": "viewAxonometric", "front": "viewFront", "rear": "viewRear",
         "top": "viewTop", "bottom": "viewBottom", "left": "viewLeft", "right": "viewRight"}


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
                "children": list(dict.fromkeys(x.Name for x in getattr(obj, "OutList", [])))}
        shape = getattr(obj, "Shape", None)
        # Infinite datum planes/axes are reference geometry, not measurable solids.
        if shape is not None and not shape.isNull() and obj.TypeId not in ("App::Line", "App::Plane"):
            bb = shape.BoundBox
            data["shape"] = {"valid": bool(shape.isValid()), "volume_mm3": shape.Volume,
                             "faces": len(shape.Faces), "edges": len(shape.Edges),
                             "bounds_mm": [bb.XLength, bb.YLength, bb.ZLength]}
        if properties:
            data["properties"] = {name: str(getattr(obj, name, ""))[:2000]
                                  for name in obj.PropertiesList[:200]}
        return data

    def run(self, request):
        action, app, gui = request.get("action"), self.app, self.gui
        if action == "status":
            return self.status()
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
            stdout = io.StringIO()
            if getattr(doc, "UndoMode", 1) == 0:
                doc.UndoMode = 1  # enable the document's undo stack before modifying it
            doc.openTransaction("Studiohand: " + str(request.get("why") or "edit")[:120])
            try:
                with contextlib.redirect_stdout(stdout):
                    exec(code, namespace, namespace)
                    doc.recompute()
                doc.commitTransaction()
            except BaseException:
                doc.abortTransaction()
                raise
            try:
                value = _jsonable(namespace.get("result"))
            except (ValueError, TypeError, RecursionError):
                value = "<result could not be serialized; the edit was committed>"
            return {"document": self._document(doc), "result": value,
                    "stdout": stdout.getvalue()[-16000:]}
        if action == "undo":
            if doc.UndoCount == 0:
                raise ValueError("Nothing to undo")
            doc.undo()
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
        if action == "export":
            path = request["path"]
            if os.path.exists(path) and not request.get("overwrite"):
                raise ValueError("File exists; use --overwrite to replace it")
            names = request.get("objects") or []
            objects = ([doc.getObject(name) for name in names] if names else
                       [o for o in gui.Selection.getSelection() if o.Document == doc])
            if not objects or any(o is None for o in objects):
                raise ValueError("Select objects in FreeCAD or pass their internal names with --objects")
            doc.recompute()
            if Path(path).suffix.lower() == ".stl":
                import Mesh
                Mesh.export(objects, path)
            else:
                import Import
                Import.export(objects, path)
            if not Path(path).is_file():
                raise ValueError("FreeCAD did not create the export")
            return {"path": path, "objects": [o.Name for o in objects]}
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
            job["reply"] = {"status": "error", "error": f"{type(exc).__name__}: {exc}"[:2000]}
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
