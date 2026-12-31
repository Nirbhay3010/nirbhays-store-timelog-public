from __future__ import annotations

from abc import ABC, abstractmethod
from pathlib import Path
from typing import List, Optional

from ..model import Project, Target, Task, TimerStatus


class TrackerError(Exception):
    """A tracker call failed; the message is safe to show the person."""


class Unsupported(TrackerError):
    pass


class Unreachable(TrackerError):
    """The tracker's app didn't answer or isn't ready, so the same call may work in a while."""


class NotRunning(Unreachable):
    """The tracker's app is closed, so its timer isn't running either."""


class Tracker(ABC):
    """One time tracker. Implement this in one file and register it to add a tracker."""

    name = "tracker"
    title = "Time tracker"
    secret_prompt = ""  # what `timelog auth` asks for, e.g. "Hubstaff personal access token"; empty if none

    @classmethod
    def from_config(cls, options: dict, home: Path) -> "Tracker":
        return cls(**options)

    @abstractmethod
    def status(self) -> TimerStatus: ...

    @abstractmethod
    def start(self, target: Target) -> None: ...

    @abstractmethod
    def stop(self) -> None: ...

    @abstractmethod
    def projects(self) -> List[Project]: ...

    @abstractmethod
    def tasks(self, project_id: str) -> List[Task]: ...

    def open(self) -> Optional[str]:
        """Open the closed app in the background without waiting for it; returns the app that was in front, for
        give_back()."""
        raise Unsupported(f"Open {self.title} to track time.")

    def give_back(self, front: Optional[str]) -> None:
        """Put the app open() found in front back there, if the tracker's app has taken its place."""

    def can_create_tasks(self) -> bool:
        return False

    def create_task(self, project_id: str, summary: str) -> Task:
        raise Unsupported(self.create_task_help())

    def rename_task(self, task_id: str, name: str) -> Task:
        raise Unsupported(f"timelog can't rename {self.title} tasks; rename the task in {self.title}.")

    def create_task_help(self) -> str:
        """What the person can do while can_create_tasks() is False."""
        return f"timelog can't create {self.title} tasks; create the task in {self.title}."

    def save_secret(self, secret: str, verify: bool = True) -> str:
        """Store the secret `timelog auth` read from the person; returns what to tell them."""
        raise Unsupported(f"{self.title} doesn't use a stored token.")
