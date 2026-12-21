"""A small OpenAI-compatible server for testing gateways. Standard library only.

The model name picks the behaviour:
  ok-*          a normal reply with usage (streams when the request asks for it)
  status-NNN    HTTP NNN with an error body (status-429, status-400, ...)
  slow-body     sends the status line and headers at once, then waits 30 s before the body
  bad-json      HTTP 200 with a body that is not JSON
GET /calls returns how many requests each model got; POST /calls/reset clears the counts.

Run: python3 mock_llm.py PORT
"""
from __future__ import annotations

import json
import sys
import time
from collections import Counter
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

CALLS: Counter = Counter()


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *_):
        pass

    def _send(self, status: int, body: bytes, ctype: str = "application/json", length: bool = True):
        self.send_response(status)
        self.send_header("content-type", ctype)
        if length:
            self.send_header("content-length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path.startswith("/calls"):
            return self._send(200, json.dumps(CALLS).encode())
        self._send(200, b'{"object":"list","data":[]}')

    def do_POST(self):
        body = self.rfile.read(int(self.headers.get("content-length") or 0))
        if self.path.startswith("/calls/reset"):
            CALLS.clear()
            return self._send(200, b"{}")
        req = json.loads(body or b"{}")
        model = str(req.get("model"))
        CALLS[model] += 1
        if model.startswith("status-"):
            code = int(model.split("-")[1])
            return self._send(code, json.dumps({"error": {"message": f"mock {code}", "type": "mock"}}).encode())
        if model == "bad-json":
            return self._send(200, b"<html>gateway error page</html>", "text/html")
        reply = {"id": "mock-1", "object": "chat.completion", "created": int(time.time()), "model": model,
                 "choices": [{"index": 0, "message": {"role": "assistant", "content": f"pong from {model}"},
                              "finish_reason": "stop"}],
                 "usage": {"prompt_tokens": 1000, "completion_tokens": 1000, "total_tokens": 2000}}
        if model == "slow-body":
            self.send_response(200)
            self.send_header("content-type", "application/json")
            self.send_header("content-length", str(len(json.dumps(reply))))
            self.end_headers()
            self.wfile.flush()
            time.sleep(30)
            self.wfile.write(json.dumps(reply).encode())
            return
        if req.get("stream"):
            self.send_response(200)
            self.send_header("content-type", "text/event-stream")
            self.send_header("connection", "close")
            self.end_headers()
            for word in ["pong ", "from ", model]:
                chunk = {"id": "mock-1", "object": "chat.completion.chunk", "model": model,
                         "choices": [{"index": 0, "delta": {"content": word}, "finish_reason": None}]}
                self.wfile.write(f"data: {json.dumps(chunk)}\n\n".encode())
            done = {"id": "mock-1", "object": "chat.completion.chunk", "model": model,
                    "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]}
            self.wfile.write(f"data: {json.dumps(done)}\n\n".encode())
            if (req.get("stream_options") or {}).get("include_usage"):
                usage = {"id": "mock-1", "object": "chat.completion.chunk", "model": model, "choices": [],
                         "usage": reply["usage"]}
                self.wfile.write(f"data: {json.dumps(usage)}\n\n".encode())
            self.wfile.write(b"data: [DONE]\n\n")
            self.close_connection = True
            return
        self._send(200, json.dumps(reply).encode())


if __name__ == "__main__":
    ThreadingHTTPServer(("127.0.0.1", int(sys.argv[1] if len(sys.argv) > 1 else 9190)), Handler).serve_forever()
