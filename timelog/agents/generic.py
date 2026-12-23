from __future__ import annotations

import os
from typing import Optional

from ..model import KINDS, Event
from .base import AgentAdapter


class GenericAdapter(AgentAdapter):
    """For any CLI with hooks: the payload is already {kind, session, cwd, text, agent}."""

    name = "generic"

    def parse(self, payload: dict, now: float) -> Optional[Event]:
        kind = payload.get("kind")
        if kind not in KINDS:
            raise ValueError(f"kind must be one of {', '.join(KINDS)}, got {kind!r}")
        return Event(
            kind=kind,
            agent=str(payload.get("agent") or self.name),
            session=str(payload.get("session") or "default"),
            cwd=payload.get("cwd") or os.getcwd(),
            ts=now,
            text=payload.get("text") or "",
        )
