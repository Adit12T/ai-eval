"""Any HTTP API: one request per case, with named credentials.

Target keys:
  url:      base URL, e.g. http://127.0.0.1:8080
  auth:     named credentials, used by a case's `auth:` input:
              lead:   {basic: [lead, LEAD_PASSWORD_ENV]}     user name, and the environment variable with the password
              test:   {basic: tester, password: local-only}  a literal password, for an app the suite starts itself
              made:   {bearer_file: ../.aieval-work/x/key}   a key that the suite's setup created (relative to the suite)
              agent:  {bearer_env: AGENT_KEY}                 or {bearer: literal-test-key}
            `none` (no Authorization header) is always available.
  default_auth: profile used when a case does not name one (default: none)
  headers:  headers sent with every request

Case input:
  method (default GET), path (joined to url) or url, query {..}, json {..}, body "raw text",
  body_file: path (relative to the suite file), or body_size: N (N bytes of "a", for size-limit tests),
  chunked: true sends the body with Transfer-Encoding: chunked (no Content-Length header),
  headers {..}, auth: profile name, stream: true (read a streamed body as text; SSE lines are kept)
  A value from an earlier case's reply: {{case_id:json.path}} or {{case_id:headers.name}},
  e.g. path: /cases/{{open-case:id}}/approve, headers: {mcp-session-id: "{{init:headers.mcp-session-id}}"}

Result: status, headers (meta.headers), parsed JSON (data; {"_raw": text} if not JSON), text.
"""
from __future__ import annotations

import base64
import json
import os
import re
import time

import httpx

from ..checks import get_path
from ..result import Result
from .base import Adapter

_REF = re.compile(r"\{\{([\w.-]+):([^}]+)\}\}")


def fill_refs(value, previous: dict):
    """Replace {{case_id:path}} with a value from that case's JSON reply. A missing value is an error."""
    if isinstance(value, str):
        def one(m):
            res, path = previous.get(m.group(1)), m.group(2).strip()
            try:
                if res is None:
                    found = None
                elif path.startswith("headers."):
                    found = {k.lower(): v for k, v in (res.meta.get("headers") or {}).items()}.get(path[8:].lower())
                else:
                    found = get_path(res.data, path)
            except (KeyError, IndexError, TypeError):
                found = None
            if found is None:
                raise ValueError(f"{m.group(0)}: no such value (did case '{m.group(1)}' run and return it?)")
            return str(found)
        return _REF.sub(one, value)
    if isinstance(value, list):
        return [fill_refs(v, previous) for v in value]
    if isinstance(value, dict):
        return {k: fill_refs(v, previous) for k, v in value.items()}
    return value


class HttpAdapter(Adapter):
    def __init__(self, target, base_dir):
        super().__init__(target, base_dir)
        self.url = (target.get("url") or "").rstrip("/")
        self.client = httpx.Client(timeout=self.timeout, follow_redirects=False)

    def close(self):
        self.client.close()

    def auth_header(self, profile: str | None) -> dict:
        profile = profile or self.target.get("default_auth") or "none"
        if profile == "none":
            return {}
        spec = (self.target.get("auth") or {}).get(profile)
        if spec is None:
            raise ValueError(f"unknown auth profile '{profile}'")
        if "basic" in spec:
            user, password_env = (spec["basic"] + [None])[:2] if isinstance(spec["basic"], list) else (spec["basic"], None)
            password = spec.get("password") if "password" in spec else os.environ.get(password_env or "")
            if password is None:
                raise ValueError(f"auth profile '{profile}': environment variable {password_env} is not set")
            token = base64.b64encode(f"{user}:{password}".encode()).decode()
            return {"Authorization": f"Basic {token}"}
        token = spec.get("bearer") or os.environ.get(spec.get("bearer_env", ""), "")
        if not token and spec.get("bearer_file"):   # a key the suite's setup created and saved
            path = self.base_dir / spec["bearer_file"]
            token = path.read_text().strip() if path.is_file() else ""
        if not token:
            raise ValueError(f"auth profile '{profile}' has no token")
        return {"Authorization": f"Bearer {token}"}

    def call(self, case_input, ctx):
        res, t0 = Result(), time.perf_counter()
        try:
            inp = fill_refs(self.merged_input(case_input), ctx.get("previous") or {})
            url = inp.get("url") or (self.url + "/" + str(inp["path"]).lstrip("/") if inp.get("path") else self.url)
            headers = {**(self.target.get("headers") or {}), **self.auth_header(inp.get("auth")),
                       **(inp.get("headers") or {})}
            kwargs = {"params": inp.get("query"), "headers": headers}
            if "json" in inp:
                kwargs["json"] = inp["json"]
            elif "body" in inp:
                kwargs["content"] = inp["body"] if isinstance(inp["body"], (str, bytes)) else json.dumps(inp["body"])
            elif "body_file" in inp:
                kwargs["content"] = (self.base_dir / inp["body_file"]).read_bytes()
            elif "body_size" in inp:
                kwargs["content"] = b"a" * int(inp["body_size"])
            if inp.get("chunked") and "content" in kwargs:
                data = kwargs.pop("content")
                data = data.encode() if isinstance(data, str) else data
                kwargs["content"] = (data[i:i + 65536] for i in range(0, len(data), 65536))
            elif inp.get("chunked") and "json" in kwargs:
                data = json.dumps(kwargs.pop("json")).encode()
                kwargs["content"] = iter([data])
            method = inp.get("method", "GET").upper()
            if inp.get("stream"):
                with self.client.stream(method, url, **kwargs) as r:
                    res.status, res.meta["headers"] = r.status_code, dict(r.headers)
                    for chunk in r.iter_text():
                        if self.overdue(t0, res):
                            break
                        if chunk and res.ttft_ms is None:
                            res.ttft_ms = (time.perf_counter() - t0) * 1000
                        res.text += chunk
            else:
                r = self.client.request(method, url, **kwargs)
                res.status, res.meta["headers"], res.text = r.status_code, dict(r.headers), r.text
            try:
                res.data = json.loads(res.text) if res.text.strip() else None
            except ValueError:
                res.data = {"_raw": res.text[:4000]}
        except (httpx.HTTPError, ValueError, OSError) as exc:
            res.error = f"{type(exc).__name__}: {exc}"
        res.latency_ms = (time.perf_counter() - t0) * 1000
        return res
