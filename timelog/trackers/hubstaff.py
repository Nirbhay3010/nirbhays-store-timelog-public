from __future__ import annotations

import json
import os
import subprocess
import time
from pathlib import Path
from typing import Callable, List, Optional

from ..model import Project, Target, Task, TimerStatus
from .base import Tracker, TrackerError, Unsupported
from .focus import FocusKeeper
from .hubstaff_api import HubstaffApi

DEFAULT_CLI = "/Applications/Hubstaff.app/Contents/MacOS/HubstaffCLI"
BUNDLE_ID = "com.netsoft.Hubstaff"
APP_TRIES = 3


class HubstaffTracker(Tracker):
    """Drives the Hubstaff desktop app's timer through HubstaffCLI; creates and renames tasks through the API when a token is stored."""

    name = "hubstaff"
    title = "Hubstaff"
    secret_prompt = "Hubstaff personal access token"

    def __init__(self, cli: str = DEFAULT_CLI, organization: Optional[str] = None, api: Optional[HubstaffApi] = None,
                 timeout: float = 5, sleep: Callable[[float], None] = time.sleep, focus: Optional[FocusKeeper] = None):
        self.cli = cli
        self.organization = str(organization) if organization else None
        self.api = api
        self.timeout = timeout
        self.sleep = sleep
        self.focus = focus

    @classmethod
    def from_config(cls, options: dict, home: Path) -> "HubstaffTracker":
        cli = options.get("cli") or os.environ.get("HUBSTAFF_CLI") or DEFAULT_CLI
        focus = FocusKeeper(BUNDLE_ID) if options.get("keep_focus", True) else None
        return cls(cli=cli, organization=options.get("organization"), api=HubstaffApi(home), focus=focus)

    def _send(self, *args: str) -> dict:
        try:
            proc = subprocess.run([self.cli, "send", *args], capture_output=True, text=True, timeout=self.timeout)
        except FileNotFoundError:
            raise TrackerError(f"Hubstaff CLI not found at {self.cli}. Is the Hubstaff desktop app installed?") from None
        except subprocess.TimeoutExpired:
            raise TrackerError(f"Hubstaff app did not answer `{args[0]}` within {self.timeout:.0f} s") from None
        if proc.returncode != 0:
            lines = [l for l in (proc.stderr + proc.stdout).splitlines() if l.strip() and not l.startswith("objc[")]
            detail = lines[-1] if lines else f"exit {proc.returncode}"
            raise TrackerError(f"Hubstaff `{args[0]}` failed: {detail}. Is the app running and signed in?")
        out = proc.stdout.strip()
        if not out:
            return {}
        try:
            data = json.loads(out)
        except ValueError:
            return {"output": out}
        if isinstance(data, dict) and data.get("error"):
            raise TrackerError(f"Hubstaff `{args[0]}` failed: {data['error']}")
        return data if isinstance(data, dict) else {"result": data}

    def status(self) -> TimerStatus:
        d = self._send("status")
        if not isinstance(d.get("tracking"), bool):
            raise TrackerError("Hubstaff `status` did not say whether the timer is running. Is the app signed in?")
        project = d.get("active_project") or {}
        task = d.get("active_task") or {}
        return TimerStatus(
            tracking=d["tracking"],
            project_id=str(project["id"]) if project.get("id") is not None else None,
            task_id=str(task["id"]) if task.get("id") is not None else None,
            project_name=project.get("name") or "",
            task_name=task.get("name") or "",
        )

    def start(self, target: Target) -> None:
        # Starting a stopped timer brings the Hubstaff window to the front, where its screenshots then catch it.
        before = self.focus.front() if self.focus else None
        if target.task_id:
            self._send("start-task", "--task_id", str(target.task_id))
        else:
            self._send("start-project", "--project_id", str(target.project_id))
        if self.focus:
            self.focus.give_back(before)

    def stop(self) -> None:
        self._send("stop")

    def projects(self) -> List[Project]:
        org = (self.organization or "").lower()
        return [
            Project(str(p["id"]), p.get("name") or "", bool(p.get("requires_task")))
            for p in self._send("projects").get("projects") or []
            if not org or org in (str(p.get("organization_id")), (p.get("organization_name") or "").lower())
        ]

    def tasks(self, project_id: str) -> List[Task]:
        d = self._send("tasks", "--project_id", str(project_id))
        return [Task(str(t["id"]), t.get("summary") or t.get("name") or "", str(project_id)) for t in d.get("tasks") or []]

    def can_create_tasks(self) -> bool:
        return bool(self.api and self.api.has_token())

    def create_task(self, project_id: str, summary: str) -> Task:
        if not self.can_create_tasks():
            raise Unsupported(self.create_task_help())
        task = self.api.create_task(project_id, summary)
        created = Task(str(task["id"]), task.get("summary") or summary, str(project_id))
        # The desktop app learns of a new task a moment after the API, and can't start it before then.
        for attempt in range(APP_TRIES):
            if attempt:
                self.sleep(1)
            if any(t.id == created.id for t in self.tasks(project_id)):
                break
        return created

    def rename_task(self, task_id: str, name: str) -> Task:
        if not self.can_create_tasks():
            raise Unsupported(self.create_task_help())
        task = self.api.rename_task(task_id, name)
        return Task(str(task["id"]), task.get("summary") or name, str(task.get("project_id") or ""))

    def create_task_help(self) -> str:
        return ("timelog can't create Hubstaff tasks until you store a personal access token with the "
                "hubstaff:read, hubstaff:write, tasks:read and tasks:write scopes: run `timelog auth hubstaff` in a "
                "terminal, or create the task in Hubstaff.")

    def save_secret(self, secret: str, verify: bool = True) -> str:
        if self.api is None:
            raise Unsupported("This Hubstaff setup has no web API to store a token for.")
        self.api.set_token(secret)
        if not verify:
            return "Saved. Not verified."
        return f"Saved. Hubstaff user {self.api.me()} verified; timelog can now create tasks."
