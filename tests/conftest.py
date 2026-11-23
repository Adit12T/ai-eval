"""Shared fixtures: a tiny threaded HTTP server whose handler each test supplies."""
from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest


class Reply:
    def __init__(self, status=200, body="", headers=None, ctype="application/json"):
        self.status, self.body, self.headers, self.ctype = status, body, headers or {}, ctype


def serve(handler_fn):
    """handler_fn(method, path, headers, body_bytes) -> Reply. Returns (base_url, server)."""
    class H(BaseHTTPRequestHandler):
        def _do(self):
            length = int(self.headers.get("content-length") or 0)
            body = self.rfile.read(length) if length else b""
            rep = handler_fn(self.command, self.path, {k.lower(): v for k, v in self.headers.items()}, body)
            data = rep.body if isinstance(rep.body, bytes) else (
                rep.body if isinstance(rep.body, str) else json.dumps(rep.body)).encode()
            self.send_response(rep.status)
            self.send_header("content-type", rep.ctype)
            self.send_header("content-length", str(len(data)))
            for k, v in rep.headers.items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(data)

        do_GET = do_POST = do_PUT = do_DELETE = _do

        def log_message(self, *args):
            pass

    srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return f"http://127.0.0.1:{srv.server_address[1]}", srv


@pytest.fixture
def http_server():
    servers = []

    def start(fn):
        url, srv = serve(fn)
        servers.append(srv)
        return url
    yield start
    for s in servers:
        s.shutdown()
