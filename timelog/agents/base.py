from __future__ import annotations

from abc import ABC, abstractmethod
from typing import List, Mapping, Optional

from ..model import Event, Reply


def automated_env(env: Mapping[str, str]) -> bool:
    """TIMELOG_AUTOMATED marks a script: its prompts count as activity and its CLI calls as the agent's."""
    return env.get("TIMELOG_AUTOMATED", "").strip().lower() in ("1", "true", "yes")


class AgentAdapter(ABC):
    """One agent or CLI. Implement this in one file and register it to support a new agent's hooks."""

    name = "agent"

    @abstractmethod
    def parse(self, payload: dict, now: float) -> Optional[Event]:
        """Turn the agent's hook payload into an Event, or None to ignore it."""

    def automated(self, payload: dict, env: Mapping[str, str]) -> bool:
        """Whether a prompt came from a script rather than a person; such prompts count only as activity."""
        return automated_env(env)

    def fired_before(self, payload: dict, cache: dict, now: float) -> bool:
        """Whether the agent's own records, such as its transcript, show a schedule sent this prompt before; cache
        is this adapter's, kept between calls."""
        return False

    def output(self, messages: List[str]) -> str:
        """What to print back to the agent after handling the event."""
        return "\n".join(messages)

    def render(self, reply: Reply) -> str:
        """Print the person's messages and the agent's instructions; agents without a separate channel get both."""
        return self.output(reply.person + reply.agent + ([reply.block] if reply.block else []))
