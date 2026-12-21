"""Chat-style targets: a plain model endpoint, adi-gpt, and local-rag."""
from __future__ import annotations

import json
import time

import httpx

from ..result import Result
from .base import Adapter


class OpenAIAdapter(Adapter):
    """POST {url}/chat/completions. Works for OpenAI, Ollama (http://127.0.0.1:11434/v1), LM Studio, vLLM.

    Case input: `prompt` (string) or `messages` (list), optional `system`, `temperature`, `model`.
    """

    def __init__(self, target, base_dir):
        super().__init__(target, base_dir)
        default = "http://127.0.0.1:11434/v1" if target["type"] == "ollama" else "https://api.openai.com/v1"
        self.url = (target.get("url") or default).rstrip("/")
        self.target.setdefault("token_env", "OPENAI_API_KEY" if target["type"] == "openai" else "")
        if target["type"] == "ollama" and not target.get("health_url"):
            self.target["health_url"] = self.url.removesuffix("/v1") + "/api/tags"

    def call(self, case_input, ctx):
        inp = self.merged_input(case_input)
        messages = list(inp.get("messages") or [])
        if inp.get("system"):
            messages.insert(0, {"role": "system", "content": inp["system"]})
        if inp.get("prompt"):
            messages.append({"role": "user", "content": inp["prompt"]})
        body = {"model": inp.get("model") or self.target.get("model"), "messages": messages,
                "temperature": inp.get("temperature", self.target.get("temperature", 0)), "stream": True}
        res, t0 = Result(), time.perf_counter()
        try:
            with httpx.stream("POST", f"{self.url}/chat/completions", json=body,
                              headers=self.headers(), timeout=self.timeout) as r:
                res.status = r.status_code
                if r.status_code >= 400:
                    r.read()
                    res.error = f"HTTP {r.status_code}: {r.text[:300]}"
                    return res
                for line in r.iter_lines():
                    if self.overdue(t0, res):
                        break
                    if not line.startswith("data:") or line.strip() == "data: [DONE]":
                        continue
                    delta = json.loads(line[5:])["choices"][0].get("delta", {}).get("content") or ""
                    if delta and res.ttft_ms is None:
                        res.ttft_ms = (time.perf_counter() - t0) * 1000
                    res.text += delta
        except (httpx.HTTPError, json.JSONDecodeError, KeyError, IndexError) as exc:
            res.error = f"{type(exc).__name__}: {exc}"
        res.latency_ms = (time.perf_counter() - t0) * 1000
        return res


class AdiGptAdapter(Adapter):
    """adi-gpt: POST /api/chat with Server-Sent Events.

    Case input: `message`, plus any ChatRequest field (mode, use_docs, use_web, strict, think).
    Runs incognito by default so evaluations do not write to your memories or history.
    """

    def __init__(self, target, base_dir):
        super().__init__(target, base_dir)
        self.url = (target.get("url") or "http://127.0.0.1:8000").rstrip("/")
        self.target.setdefault("health_url", self.url + "/api/status")

    def call(self, case_input, ctx):
        body = {"incognito": True, **self.merged_input(case_input)}
        res, t0 = Result(), time.perf_counter()
        try:
            with httpx.stream("POST", self.url + "/api/chat", json=body,
                              headers=self.headers(), timeout=self.timeout) as r:
                res.status = r.status_code
                if r.status_code >= 400:
                    r.read()
                    res.error = f"HTTP {r.status_code}: {r.text[:300]}"
                    return res
                for line in r.iter_lines():
                    if self.overdue(t0, res):
                        break
                    if line.startswith("data:"):
                        self._event(json.loads(line[5:]), res, t0)
        except (httpx.HTTPError, json.JSONDecodeError) as exc:
            res.error = f"{type(exc).__name__}: {exc}"
        res.latency_ms = (time.perf_counter() - t0) * 1000
        return res

    @staticmethod
    def _event(ev: dict, res: Result, t0: float) -> None:
        kind = ev.get("type")
        if kind == "token":
            if res.ttft_ms is None:
                res.ttft_ms = (time.perf_counter() - t0) * 1000
            res.text += ev.get("text", "")
        elif kind == "tool":
            res.tools.append({k: ev.get(k) for k in ("name", "arguments", "result")})
        elif kind == "sources":
            res.sources = [s.get("path") or s.get("url") or s.get("title") or "" for s in ev.get("sources", [])]
            res.meta["source_previews"] = [s.get("preview", "") for s in ev.get("sources", [])]
        elif kind == "revision":   # the app replaced the streamed text (e.g. added missing citations)
            res.meta.setdefault("drafts", []).append(res.text)
            res.text = ev.get("text", "")
            res.data = {**(res.data or {}), "revised": True}
        elif kind == "verify":
            res.meta["verify"] = ev
            res.data = {**(res.data or {}), "abstain": bool(ev.get("abstained"))}
        elif kind == "done":
            res.meta["stats"] = ev.get("stats", {})
        elif kind == "warning":
            res.meta.setdefault("warnings", []).append(ev.get("message"))
        elif kind == "error":
            res.error = ev.get("message", "error event")


class LocalRagAdapter(Adapter):
    """local-rag: POST /api/chat, newline-delimited JSON.

    Case input: `question`, optional `history` and `filters` ({roots: [...], exts: [...]}).
    With `search: true` it calls the retrieval-only endpoint instead (GET /api/search, with optional
    `mode`: dense | keyword | hybrid, and `k`), which is how the retrieval ablation is measured.
    Set `token_env: RAG_TOKEN` on the target if you configured `auth_token`.
    """

    def __init__(self, target, base_dir):
        super().__init__(target, base_dir)
        self.url = (target.get("url") or "http://127.0.0.1:8000").rstrip("/")
        self.target.setdefault("health_url", self.url + "/api/status")

    def call(self, case_input, ctx):
        inp = self.merged_input(case_input)
        if inp.get("search"):
            return self._search(inp)
        body = {"question": inp.get("question") or inp.get("message", ""),
                "history": inp.get("history", []), "filters": inp.get("filters", {})}
        res, t0 = Result(data={}), time.perf_counter()
        try:
            with httpx.stream("POST", self.url + "/api/chat", json=body,
                              headers=self.headers(), timeout=self.timeout) as r:
                res.status = r.status_code
                if r.status_code >= 400:
                    r.read()
                    res.error = f"HTTP {r.status_code}: {r.text[:300]}"
                    return res
                for line in r.iter_lines():
                    if self.overdue(t0, res):
                        break
                    if not line.strip():
                        continue
                    ev = json.loads(line)
                    if ev["type"] == "sources":
                        res.sources = [s.get("path") or s.get("name", "") for s in ev.get("sources", [])]
                        res.meta["source_previews"] = [s.get("preview", "") for s in ev.get("sources", [])]
                        res.data.update(abstain=bool(ev.get("abstain")), query=ev.get("query"))
                    elif ev["type"] == "token":
                        if res.ttft_ms is None:
                            res.ttft_ms = (time.perf_counter() - t0) * 1000
                        res.text += ev.get("text", "")
                    elif ev["type"] == "revision":
                        # local-rag replaced the streamed answer (verification rewrite or retry):
                        # grade what the user ends up seeing, keep the first draft for the report.
                        res.meta.setdefault("drafts", []).append(res.text)
                        res.text = ev.get("text", "")
                        res.data["revised"] = True
                    elif ev["type"] == "verification":
                        res.data["verification"] = {k: ev.get(k) for k in ("checked", "unsupported",
                                                                             "citation_errors")}
                    elif ev["type"] == "error":
                        res.error = ev.get("text", "error event")
        except (httpx.HTTPError, json.JSONDecodeError, KeyError) as exc:
            res.error = f"{type(exc).__name__}: {exc}"
        res.latency_ms = (time.perf_counter() - t0) * 1000
        return res

    def _search(self, inp: dict) -> Result:
        params = {"q": inp.get("question") or inp.get("message", "")}
        for key in ("mode", "k"):
            if inp.get(key) is not None:
                params[key] = inp[key]
        res, t0 = Result(data={}), time.perf_counter()
        try:
            r = httpx.get(self.url + "/api/search", params=params, headers=self.headers(), timeout=self.timeout)
            res.status = r.status_code
            if r.status_code >= 400:
                res.error = f"HTTP {r.status_code}: {r.text[:300]}"
            else:
                body = r.json()
                hits = body.get("hits", [])
                res.sources = [h.get("source", "") for h in hits]
                res.meta["source_previews"] = [h.get("text", "")[:400] for h in hits]
                res.data.update(abstain=bool(body.get("abstain")), trace=body.get("trace"))
                res.text = "\n\n".join(h.get("text", "") for h in hits[:3])
        except (httpx.HTTPError, ValueError) as exc:
            res.error = f"{type(exc).__name__}: {exc}"
        res.latency_ms = (time.perf_counter() - t0) * 1000
        return res
