from __future__ import annotations

from dataclasses import dataclass, field
from typing import List, Optional, Tuple

PROMPT = "prompt"
ACTIVITY = "activity"
END = "end"
KINDS = (PROMPT, ACTIVITY, END)


@dataclass(frozen=True)
class Event:
    kind: str
    agent: str
    session: str
    cwd: str
    ts: float
    text: str = ""
    continues: bool = False  # an end whose work goes on in a new session (Claude Code's /clear)
    turn_end: bool = False  # the agent finished answering (Claude Code's Stop), so it can still be asked for more
    waiting: bool = False  # the agent waits for the person: its turn ended, or its session just opened
    automated: bool = False  # sent by a script rather than a session the person types in
    touched: Tuple[str, ...] = ()  # what the agent changed: files it edited, folders it ran git writes in
    asking: bool = False  # the agent is about to call timelog's set_logging, so that call is for this session
    scheduled: str = ""  # rules.prompt_key of a prompt the agent scheduled for Claude Code to send later

    @property
    def key(self) -> str:
        return f"{self.agent}:{self.session}"


@dataclass
class Reply:
    """What to show the person, what to tell the agent, and an instruction that makes the agent continue."""

    person: List[str] = field(default_factory=list)
    agent: List[str] = field(default_factory=list)
    block: Optional[str] = None

    def add(self, other: "Reply") -> "Reply":
        self.person += [m for m in other.person if m not in self.person]
        self.agent += [m for m in other.agent if m not in self.agent]
        self.block = self.block or other.block
        return self


@dataclass(frozen=True)
class Target:
    project_id: str
    task_id: Optional[str]
    label: str


@dataclass(frozen=True)
class Project:
    id: str
    name: str
    requires_task: bool = False


@dataclass(frozen=True)
class Task:
    id: str
    name: str
    project_id: str


@dataclass(frozen=True)
class TimerStatus:
    tracking: bool
    project_id: Optional[str] = None
    task_id: Optional[str] = None
    project_name: str = ""
    task_name: str = ""

    def is_on(self, project_id: Optional[str], task_id: Optional[str]) -> bool:
        return (
            self.tracking
            and self.project_id == project_id
            and (self.task_id or None) == (task_id or None)
        )

    @property
    def label(self) -> str:
        if not self.tracking:
            return "not tracking"
        return self.project_name + (f" / {self.task_name}" if self.task_name else "")


@dataclass(frozen=True)
class Work:
    """The sessions behind the owned timer, as the stop rules read them."""

    last_activity: float
    last_person: float  # the person's last prompt in them, or their own move of the timer
    agents_done: bool  # some are open, and each one's agent waits for the person or has gone quiet


@dataclass(frozen=True)
class Mapping:
    folder: str
    project: str
    ticket_prefixes: Tuple[str, ...] = ()
    default_task: Optional[str] = None
    personal: bool = False  # never tracked, and timelog doesn't ask about it
