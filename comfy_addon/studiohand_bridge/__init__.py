# SPDX-License-Identifier: GPL-3.0-or-later
"""studiohand_bridge: lets Studiohand work on the graph that is
open in the ComfyUI window. Adds no nodes.

  gateway --POST /studiohand_bridge/call--> this server --websocket--> web/bridge.js
          <------- the result -------              <--POST /studiohand_bridge/reply--

Only fixed operations (see bridge.js) are passed on; no code is sent to the page.
"""
import asyncio
import time
import uuid

from aiohttp import web
from server import PromptServer

VERSION = "1.0"
WEB_DIRECTORY = "./web"
NODE_CLASS_MAPPINGS = {}
NODE_DISPLAY_NAME_MAPPINGS = {}
__all__ = ["NODE_CLASS_MAPPINGS", "NODE_DISPLAY_NAME_MAPPINGS", "WEB_DIRECTORY"]

OPS = {"info", "get", "to_api", "edit", "load", "undo", "shot", "refresh"}
_pages = {}      # websocket id -> when that window was last in front
_waiting = {}    # call id -> (websocket id, future)
_server = PromptServer.instance


def _page():
    """The ComfyUI window the user had in front last."""
    for sid in [s for s in _pages if s not in _server.sockets]:
        del _pages[sid]
    return max(_pages, key=_pages.get) if _pages else None


@_server.routes.post("/studiohand_bridge/hello")
async def hello(request):
    data = await request.json()
    sid = str(data.get("sid") or "")
    if sid in _server.sockets and (data.get("focused") or sid not in _pages):
        _pages[sid] = time.time()
    return web.json_response({"ok": True, "known": sid in _pages})


@_server.routes.post("/studiohand_bridge/call")
async def call(request):
    data = await request.json()
    op = data.get("op")
    if op not in OPS:
        return web.json_response({"ok": False, "error": f"unknown operation {op!r}"}, status=400)
    sid = _page()
    if sid is None:
        return web.json_response({"ok": False, "error": "no ComfyUI window is open on the PC "
                                  "(or it was opened before the add-on was installed: reload it)"})
    cid = uuid.uuid4().hex
    fut = asyncio.get_running_loop().create_future()
    _waiting[cid] = (sid, fut)
    try:
        await _server.send_json("studiohand_bridge.call",
                                {"id": cid, "op": op, "args": data.get("args") or {}}, sid)
        out = await asyncio.wait_for(fut, min(float(data.get("timeout") or 20), 60))
    except asyncio.TimeoutError:
        out = {"ok": False, "error": "the ComfyUI window did not answer (minimised, or showing a "
                                     "dialog?); the operation may still finish: look before retrying"}
    finally:
        _waiting.pop(cid, None)
    if op == "info" and out.get("ok"):
        out["result"]["windows"] = len(_pages)      # the last one in front is used
    return web.json_response(out)


@_server.routes.post("/studiohand_bridge/reply")
async def reply(request):
    data = await request.json()
    sid, fut = _waiting.get(data.get("id"), (None, None))
    if fut is None or fut.done() or data.get("sid") != sid:
        return web.json_response({"ok": False}, status=404)
    fut.set_result({"ok": bool(data.get("ok")), "result": data.get("result"),
                    "error": data.get("error")})
    return web.json_response({"ok": True})
