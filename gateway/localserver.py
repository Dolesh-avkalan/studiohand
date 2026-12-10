# SPDX-License-Identifier: GPL-3.0-or-later

"""The gateway's door for agents on this PC: 127.0.0.1 only, same messages as the cloud broker."""

import hmac
import json
import os
import socket
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

_MAX_BODY = 24 * 1024 * 1024

def _as_bytes(value):
    if isinstance(value, bytes):
        return value
    return str(value).encode("utf-8")

def _json_bytes(value):
    return json.dumps(value, separators=(",", ":")).encode("utf-8")

def _valid_host(host):
    if not host:
        return False
    host = host.strip().lower()
    if not host:
        return False
    if host.startswith("["):
        end = host.find("]")
        if end < 0:
            return False
        if host[1:end] != "::1":
            return False
        rest = host[end + 1:]
        if rest == "":
            return True
        return rest.startswith(":") and rest[1:].isdigit()
    if ":" in host:
        name, sep, port = host.rpartition(":")
        if not sep or not port.isdigit() or ":" in name:
            return False
    else:
        name = host
    return name in ("127.0.0.1", "localhost")

class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.0"

    def setup(self):
        super().setup()
        self.connection.settimeout(30.0)

    def log_message(self, format, *args):
        pass

    def _send(self, code, body=b"", content_type=None, close=False):
        if close:
            self.close_connection = True
        self.send_response(code)
        if content_type is not None:
            self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        if close:
            self.send_header("Connection", "close")
        self.end_headers()
        if body:
            try:
                self.wfile.write(body)
            except (BrokenPipeError, ConnectionError, OSError):
                pass

    def _check_origin_host(self):
        if self.headers.get("Origin") is not None:
            self._send(403, close=True)
            return False
        if not _valid_host(self.headers.get("Host")):
            self._send(403, close=True)
            return False
        return True

    def _check_auth(self):
        provided = self.headers.get("x-relay-auth")
        if provided is None:
            self._send(403, close=True)
            return False
        expected = self.server.owner.auth
        if not hmac.compare_digest(_as_bytes(provided), _as_bytes(expected)):
            self._send(403, close=True)
            return False
        return True

    def _content_length(self):
        value = self.headers.get("Content-Length")
        if value is None:
            return None
        value = value.strip()
        if not value or not value.isascii() or not value.isdigit():
            return None
        try:
            length = int(value)
        except ValueError:
            return None
        if length < 0:
            return None
        return length

    def do_GET(self):
        if not self._check_origin_host():
            return
        split = urlsplit(self.path)
        if split.path != "/health":
            self._send(404, close=True)
            return
        data = {
            "ok": True,
            "provider": "local",
            "version": 1,
            "gateway_connected": True,
        }
        health = self.server.owner.health
        if health is not None:
            try:
                extra = health()
            except Exception:
                extra = None
            if isinstance(extra, dict):
                data.update(extra)
        try:
            body = _json_bytes(data)
        except (TypeError, ValueError):
            body = _json_bytes({
                "ok": True,
                "provider": "local",
                "version": 1,
                "gateway_connected": True,
            })
        self._send(200, body=body, content_type="application/json")

    def do_POST(self):
        if not self._check_origin_host():
            return
        split = urlsplit(self.path)
        if split.path != "/cmd":
            self._send(404, close=True)
            return
        if not self._check_auth():
            return
        length = self._content_length()
        if length is None:
            self._send(411, close=True)
            return
        if length > _MAX_BODY:
            self._send(413, close=True)
            return
        try:
            body = self.rfile.read(length)
        except (TimeoutError, OSError):
            self.close_connection = True
            return
        if len(body) != length:
            self.close_connection = True
            return
        try:
            text = body.decode("utf-8")
        except UnicodeDecodeError:
            self._send(
                400,
                body=_json_bytes({"status": "error", "error": "bad request"}),
                content_type="application/json",
                close=True,
            )
            return
        query = parse_qs(split.query, keep_blank_values=True)
        gw = query.get("gw", [None])[0]
        if gw == "":
            gw = None
        try:
            reply = self.server.owner.on_command(text, gw)
        except Exception:
            self._send(
                500,
                body=_json_bytes({"status": "error", "error": "gateway error"}),
                content_type="application/json",
                close=True,
            )
            return
        if not isinstance(reply, str):
            reply = str(reply)
        self._send(
            200,
            body=reply.encode("utf-8"),
            content_type="application/json",
        )

class _Server(ThreadingHTTPServer):
    # on Windows "reuse address" would let a second program share the port
    allow_reuse_address = os.name != "nt"

    def server_bind(self):
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()


class LocalServer:
    def __init__(self, on_command, auth, port=9870, health=None):
        self.on_command = on_command
        self.auth = auth
        self.port = int(port)
        self.health = health
        self._lock = threading.Lock()
        self._http = None
        self._thread = None

    def start(self):
        with self._lock:
            if self._http is not None:
                return
            httpd = _Server(("127.0.0.1", self.port), _Handler)
            httpd.owner = self
            self._http = httpd
            self.port = httpd.server_address[1]
            self._thread = threading.Thread(target=httpd.serve_forever, daemon=True)
            self._thread.start()

    def stop(self):
        with self._lock:
            httpd = self._http
            thread = self._thread
            if httpd is None:
                return
            self._http = None
            self._thread = None
            httpd.shutdown()
            httpd.server_close()
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=5)
