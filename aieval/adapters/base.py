from __future__ import annotations

import os
import time
from pathlib import Path
from typing import Any

import httpx

from ..result import Result


class Adapter:
    """Subclasses implement `call`. `health` is used to skip a suite whose app is not running."""

    def __init__(self, target: dict, base_dir: Path):
        self.target = target
        self.base_dir = Path(base_dir)
        self.timeout = float(target.get("timeout", 120))

    # -- lifecycle -----------------------------------------------------------------
    def health(self) -> str | None:
        """Return None if reachable, else a reason. Default: GET the health URL if one is set."""
        url = self.target.get("health_url")
        if not url:
            return None
        try:
            r = httpx.get(url, timeout=5, headers=self.headers())
            return None if r.status_code < 500 else f"{url} returned {r.status_code}"
        except httpx.HTTPError as exc:
            return f"{url} unreachable ({type(exc).__name__})"

    def close(self) -> None:
        pass

    # -- helpers -------------------------------------------------------------------
    def headers(self) -> dict:
        h = dict(self.target.get("headers") or {})
        token = self.target.get("token") or os.environ.get(self.target.get("token_env", ""), "")
        if token:
            h["Authorization"] = f"Bearer {token}"
        return h

    def overdue(self, t0: float, res: Result) -> bool:
        """`timeout` is also a limit for the whole streamed answer. The HTTP read timeout alone never
        fires while tokens keep coming, so a model stuck in a loop would hold the run for as long as it
        writes. Marks the result as a transport error when the limit is passed."""
        if time.perf_counter() - t0 <= self.timeout:
            return False
        res.error = f"no complete answer within {self.timeout:g} s (the stream was still going)"
        return True

    def merged_input(self, case_input: dict) -> dict:
        return {**(self.target.get("defaults") or {}), **case_input}

    def call(self, case_input: dict, ctx: dict) -> Result:  # pragma: no cover - abstract
        raise NotImplementedError


def render(value: Any, variables: dict) -> Any:
    """Fill `{name}` placeholders (e.g. {out}, {case_id}) in strings, lists and dicts."""
    if isinstance(value, str):
        try:
            return value.format(**variables)
        except (KeyError, IndexError, ValueError):
            return value
    if isinstance(value, list):
        return [render(v, variables) for v in value]
    if isinstance(value, dict):
        return {k: render(v, variables) for k, v in value.items()}
    return value
