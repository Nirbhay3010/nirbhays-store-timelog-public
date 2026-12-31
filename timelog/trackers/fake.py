from __future__ import annotations

from pathlib import Path
from typing import List, Optional

from ..files import read_json, write_json
from ..model import Project, Target, Task, TimerStatus
from .base import NotRunning, Tracker, TrackerError, Unsupported


class FakeTracker(Tracker):
    """A tracker kept in one JSON file, for tests and dry runs; it records every call."""

    name = "fake"
    title = "Fake tracker"

    def __init__(self, path: Path, projects: Optional[list] = None, tasks: Optional[list] = None, can_create: bool = False):
        self.path = Path(path)
        if not self.path.exists():
            write_json(self.path, {
                "timer": {"tracking": False},
                "projects": projects or [],
                "tasks": tasks or [],
                "can_create": can_create,
                "calls": [],
            })

    @classmethod
    def from_config(cls, options: dict, home: Path) -> "FakeTracker":
        options.setdefault("path", str(home / "fake_tracker.json"))
        return cls(**options)

    def _load(self) -> dict:
        data = read_json(self.path, {})
        if data.get("closed"):
            raise NotRunning(f"{self.title} is not running.")
        return data

    def _save(self, data: dict, call: list) -> None:
        data["calls"].append(call)
        write_json(self.path, data)

    def status(self) -> TimerStatus:
        timer = self._load()["timer"]
        if not timer.get("tracking"):
            return TimerStatus(False)
        project = self._project(timer["project_id"])
        task = self._task(timer.get("task_id"))
        return TimerStatus(True, project.id, task.id if task else None, project.name, task.name if task else "")

    def start(self, target: Target) -> None:
        data = self._load()
        self._project(target.project_id)
        if target.task_id:
            self._task(target.task_id)
        data["timer"] = {"tracking": True, "project_id": target.project_id, "task_id": target.task_id}
        self._save(data, ["start", target.project_id, target.task_id])

    def stop(self) -> None:
        data = self._load()
        data["timer"] = {"tracking": False}
        self._save(data, ["stop"])

    def open(self) -> Optional[str]:
        data = read_json(self.path, {})
        self._save(dict(data, closed=False), ["open"])
        return None

    def projects(self) -> List[Project]:
        return [Project(str(p["id"]), p["name"], bool(p.get("requires_task"))) for p in self._load()["projects"]]

    def tasks(self, project_id: str) -> List[Task]:
        return [
            Task(str(t["id"]), t["name"], str(t["project_id"]))
            for t in self._load()["tasks"]
            if str(t["project_id"]) == str(project_id)
        ]

    def can_create_tasks(self) -> bool:
        return bool(self._load().get("can_create"))

    def create_task(self, project_id: str, summary: str) -> Task:
        if not self.can_create_tasks():
            raise Unsupported(self.create_task_help())
        data = self._load()
        task = {"id": str(1000 + len(data["tasks"])), "name": summary, "project_id": str(project_id)}
        data["tasks"].append(task)
        self._save(data, ["create_task", project_id, summary])
        return Task(task["id"], summary, str(project_id))

    def rename_task(self, task_id: str, name: str) -> Task:
        if not self.can_create_tasks():
            raise Unsupported(self.create_task_help())
        data = self._load()
        for t in data["tasks"]:
            if str(t["id"]) == str(task_id):
                t["name"] = name
                self._save(data, ["rename_task", task_id, name])
                return Task(str(t["id"]), name, str(t["project_id"]))
        raise TrackerError(f"No task {task_id}")

    def _project(self, project_id: str) -> Project:
        for p in self.projects():
            if p.id == str(project_id):
                return p
        raise TrackerError(f"No project {project_id}")

    def _task(self, task_id: Optional[str]) -> Optional[Task]:
        if not task_id:
            return None
        for t in self._load()["tasks"]:
            if str(t["id"]) == str(task_id):
                return Task(str(t["id"]), t["name"], str(t["project_id"]))
        raise TrackerError(f"No task {task_id}")
