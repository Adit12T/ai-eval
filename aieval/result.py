"""The common shape every adapter returns, so checks and the judge work the same for every project."""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any


@dataclass
class Result:
    text: str = ""                                   # the answer / report / tool text
    sources: list[str] = field(default_factory=list)  # retrieved file names or paths, in rank order
    tools: list[dict] = field(default_factory=list)   # [{"name", "arguments", "result"}]
    data: Any = None                                  # structured payload (JSON-RPC result, parsed JSON...)
    files: dict[str, str] = field(default_factory=dict)  # output files written by a command
    status: int | None = None                         # HTTP status code
    exit_code: int | None = None                      # process exit code
    latency_ms: float = 0.0
    ttft_ms: float | None = None                      # time to first token, for streaming chat
    error: str | None = None                          # transport failure (could not reach the target)
    meta: dict = field(default_factory=dict)          # anything else worth keeping in the report

    def to_dict(self, max_text: int = 4000) -> dict:
        d = asdict(self)
        if len(d["text"]) > max_text:
            d["text"] = d["text"][:max_text] + f"... [{len(self.text) - max_text} more chars]"
        d["files"] = {k: (v[:max_text] + "..." if len(v) > max_text else v) for k, v in self.files.items()}
        return d
