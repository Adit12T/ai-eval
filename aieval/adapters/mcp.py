"""MCP server over Streamable HTTP (JSON-RPC 2.0, JSON or SSE responses).

Target keys:
  url:               e.g. http://localhost:8080/mcp
  protocol_version:  sent in initialize, default 2025-06-18
  auth:              named token profiles, e.g.
                       engineering: {token_command: "./docker/get-token.sh engineering"}
                       orders:      {token_env: MCP_ORDERS_TOKEN}
                     Every target also has two built-in profiles: `none` (no header) and
                     `invalid` (a malformed bearer token).
  default_auth:      profile used when a case does not say, default `none`

Case input (one of):
  tool: name, arguments: {...}           -> tools/call
  method: tools/list | prompts/get | ..., params: {...}
  raw: '<any body>'                      -> sent as-is, for malformed-request tests
  auth: profile name; session: false to skip initialize (tests a request without a session)
"""
from __future__ import annotations

import itertools
import json
import os
import shlex
import subprocess
import time

import httpx

from ..result import Result
from .base import Adapter

INVALID_TOKEN = "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiJhaWV2YWwifQ.invalid-signature"


class McpAdapter(Adapter):
    def __init__(self, target, base_dir):
        super().__init__(target, base_dir)
        self.url = target["url"]
        self.version = target.get("protocol_version", "2025-06-18")
        self._tokens: dict[str, str | None] = {"none": None, "invalid": INVALID_TOKEN}
        self._sessions: dict[str, str | None] = {}
        self._ids = itertools.count(1)
        self.client = httpx.Client(timeout=self.timeout)

    def close(self):
        self.client.close()

    def health(self):
        try:
            self.client.post(self.url, json={}, timeout=5)
            return None
        except httpx.HTTPError as exc:
            return f"{self.url} unreachable ({type(exc).__name__})"

    # -- auth ----------------------------------------------------------------------
    def token(self, profile: str) -> str | None:
        if profile not in self._tokens:
            spec = (self.target.get("auth") or {}).get(profile)
            if spec is None:
                raise ValueError(f"unknown auth profile '{profile}'")
            if spec.get("token"):
                tok = spec["token"]
            elif spec.get("token_env"):
                tok = os.environ.get(spec["token_env"], "")
            else:
                cmd = spec["token_command"]
                p = subprocess.run(cmd if isinstance(cmd, list) else shlex.split(cmd), cwd=self.base_dir / spec.get("cwd", "."),
                                   capture_output=True, text=True, timeout=60)
                if p.returncode != 0:
                    raise RuntimeError(f"token_command for '{profile}' failed: {p.stderr.strip()[:200]}")
                tok = p.stdout.strip()
            if not tok:
                raise RuntimeError(f"auth profile '{profile}' produced an empty token")
            self._tokens[profile] = tok
        return self._tokens[profile]

    # -- transport -----------------------------------------------------------------
    def _post(self, body, token, session=None, raw=False):
        headers = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream",
                   "MCP-Protocol-Version": self.version, **(self.target.get("headers") or {})}
        if token:
            headers["Authorization"] = f"Bearer {token}"
        if session:
            headers["Mcp-Session-Id"] = session
        if isinstance(body, dict) and body.get("method"):
            headers["Mcp-Method"] = body["method"]          # required by the 2026-07-28 revision
            name = (body.get("params") or {}).get("name")
            if name:
                headers["Mcp-Name"] = name
        content = body if raw else json.dumps(body)
        r = self.client.post(self.url, content=content, headers=headers)
        return r, self._parse(r)

    @staticmethod
    def _parse(r: httpx.Response):
        ctype = r.headers.get("content-type", "")
        if "text/event-stream" in ctype:
            last = None
            for line in r.text.splitlines():
                if line.startswith("data:"):
                    try:
                        msg = json.loads(line[5:])
                    except json.JSONDecodeError:
                        continue
                    if "result" in msg or "error" in msg:
                        last = msg
            return last
        try:
            return r.json()
        except ValueError:
            return {"_raw": r.text[:2000]} if r.text else None

    def _session(self, profile: str, token):
        if profile in self._sessions:
            return self._sessions[profile]
        init = {"jsonrpc": "2.0", "id": next(self._ids), "method": "initialize",
                "params": {"protocolVersion": self.version, "capabilities": {},
                           "clientInfo": {"name": "ai-eval", "version": "1.0"}}}
        r, _ = self._post(init, token)
        if r.status_code != 200:
            return None     # let the real call show the failure (e.g. 401 for anonymous)
        sid = r.headers.get("mcp-session-id")
        self._post({"jsonrpc": "2.0", "method": "notifications/initialized"}, token, sid)
        self._sessions[profile] = sid
        return sid

    # -- call ----------------------------------------------------------------------
    def call(self, case_input, ctx):
        inp = self.merged_input(case_input)
        profile = inp.get("auth") or self.target.get("default_auth", "none")
        res, t0 = Result(), time.perf_counter()
        try:
            token = self.token(profile)
            if "raw" in inp:
                body, raw = inp["raw"], True
            else:
                raw = False
                if "tool" in inp:
                    method, params = "tools/call", {"name": inp["tool"], "arguments": inp.get("arguments") or {}}
                else:
                    method, params = inp["method"], inp.get("params") or {}
                body = {"jsonrpc": "2.0", "id": next(self._ids), "method": method, "params": params}
            sid = self._session(profile, token) if inp.get("session", True) else None
            t0 = time.perf_counter()
            r, msg = self._post(body, token, sid, raw=raw)
            res.status, res.data = r.status_code, msg
            res.meta["headers"] = dict(r.headers)
            result = (msg or {}).get("result") if isinstance(msg, dict) else None
            if isinstance(result, dict):
                parts = [c.get("text", "") for c in result.get("content", []) if isinstance(c, dict)]
                if result.get("structuredContent") is not None:
                    parts.append(json.dumps(result["structuredContent"]))
                if "tools" in result:
                    parts.append("\n".join(f"{t.get('name')}: {t.get('description', '')}" for t in result["tools"]))
                res.text = "\n".join(p for p in parts if p) or json.dumps(result)
                for c in result.get("content", []):     # tool results are often JSON text: expose it for json_path
                    if isinstance(c, dict) and c.get("type") == "text":
                        try:
                            res.meta["content_json"] = json.loads(c["text"])
                            msg.setdefault("content_json", res.meta["content_json"])
                        except (ValueError, TypeError):
                            pass
                        break
            elif isinstance(msg, dict) and "error" in msg:
                res.text = json.dumps(msg["error"])
            else:
                res.text = r.text[:4000]
        except (httpx.HTTPError, RuntimeError, ValueError, OSError, subprocess.TimeoutExpired) as exc:
            res.error = f"{type(exc).__name__}: {exc}"
        res.latency_ms = (time.perf_counter() - t0) * 1000
        return res
