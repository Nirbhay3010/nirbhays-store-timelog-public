from __future__ import annotations

import importlib

from .base import AgentAdapter

REGISTRY = {
    "claude-code": "timelog.agents.claude_code:ClaudeCodeAdapter",
    "generic": "timelog.agents.generic:GenericAdapter",
}

__all__ = ["REGISTRY", "AgentAdapter", "get_adapter"]


def get_adapter(name: str) -> AgentAdapter:
    """An adapter by registry name, or by `module:Class` path for one kept outside this package."""
    spec = REGISTRY.get(name, name)
    if ":" not in spec:
        raise ValueError(f"Unknown agent '{name}'. Known: {', '.join(sorted(REGISTRY))}")
    module, cls = spec.split(":", 1)
    return getattr(importlib.import_module(module), cls)()
