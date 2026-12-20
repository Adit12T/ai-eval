"""Adapters turn a test case input into a call to the system under test and return a Result."""
from __future__ import annotations

from .base import Adapter
from .chat import AdiGptAdapter, LocalRagAdapter, OpenAIAdapter
from .command import CommandAdapter
from .http import HttpAdapter
from .mcp import McpAdapter

ADAPTERS: dict[str, type[Adapter]] = {
    "openai": OpenAIAdapter,     # any OpenAI-compatible endpoint: OpenAI, Ollama /v1, LM Studio, vLLM
    "ollama": OpenAIAdapter,     # same, with Ollama's default URL
    "adigpt": AdiGptAdapter,     # adi-gpt web app (SSE /api/chat)
    "local-rag": LocalRagAdapter,  # local-rag web app (NDJSON /api/chat)
    "command": CommandAdapter,   # any CLI agent: Java, Python, Docker...
    "mcp": McpAdapter,           # MCP server over Streamable HTTP
    "http": HttpAdapter,         # any HTTP API: status, headers, JSON, named credentials
}


def make_adapter(target: dict, base_dir) -> Adapter:
    kind = target["type"]
    if kind not in ADAPTERS:
        raise ValueError(f"unknown target type '{kind}'. Known: {', '.join(ADAPTERS)}")
    return ADAPTERS[kind](target, base_dir)
