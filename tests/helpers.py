from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Optional

from timelog import rules

ROOT = Path(__file__).resolve().parents[1]
BIN = ROOT / "scripts" / "timelog"
FAKE_HUBSTAFF = Path(__file__).resolve().parent / "fake_hubstaff_cli.py"

PROJECTS = [
    {"id": "1", "name": "Initech", "requires_task": False},
    {"id": "2", "name": "Globex", "requires_task": True},
]
TASKS = [
    {"id": "11", "name": "UI-2670 Filters", "project_id": "1"},
    {"id": "12", "name": "General", "project_id": "1"},
    {"id": "21", "name": "MOB-7 Scraper", "project_id": "2"},
]
T0 = 1_800_000_000.0


class Clock:
    def __init__(self, t: float = T0):
        self.t = t

    def __call__(self) -> float:
        return self.t

    def advance(self, minutes: float) -> None:
        self.t += minutes * 60


class HomeCase(unittest.TestCase):
    """A temp TIMELOG_HOME with the fake tracker and one Initech mapping."""

    def setUp(self) -> None:
        self.home = Path(tempfile.mkdtemp(prefix="timelog-test-"))
        self.addCleanup(shutil.rmtree, self.home, True)
        self.work = Path(tempfile.mkdtemp(prefix="timelog-work-"))
        self.addCleanup(shutil.rmtree, self.work, True)
        self.initech = self.work / "Initech"
        self.initech.mkdir()
        self.globex = self.work / "Globex"
        self.globex.mkdir()
        self.other = self.work / "Other"
        self.other.mkdir()
        self.write_config()
        rules.clear_git_cache()
        self.addCleanup(rules.clear_git_cache)

    def git_repo(self, path: Path, url: Optional[str] = None) -> Path:
        """A real git repo at path, with origin set to url if given."""
        path.mkdir(parents=True, exist_ok=True)
        subprocess.run(["git", "init", "-q", str(path)], check=True, capture_output=True)
        if url:
            subprocess.run(["git", "-C", str(path), "remote", "add", "origin", url], check=True, capture_output=True)
        return path

    def write_config(self, **overrides) -> dict:
        cfg = {
            "tracker": "fake",
            "notify": False,  # a detached watchdog would show real notifications
            "trackers": {
                "fake": {
                    "path": str(self.home / "fake_tracker.json"),
                    "projects": PROJECTS,
                    "tasks": TASKS,
                }
            },
            "mappings": [
                {"folder": str(self.initech), "project": "Initech", "ticket_prefixes": ["ui", "QA"]},
                {"folder": str(self.globex), "project": "Globex", "ticket_prefixes": ["MOB"]},
            ],
        }
        cfg.update(overrides)
        (self.home / "config.json").write_text(json.dumps(cfg))
        return cfg

    def fake_state(self) -> dict:
        return json.loads((self.home / "fake_tracker.json").read_text())

    def log_lines(self) -> list:
        path = self.home / "log.jsonl"
        if not path.exists():
            return []
        return [json.loads(line) for line in path.read_text().splitlines()]

    def run_cli(self, *args: str, stdin: str = "", now: Optional[float] = None, env: Optional[dict] = None):
        full_env = dict(os.environ, TIMELOG_HOME=str(self.home), TIMELOG_NO_WATCHDOG="1",
                        CLAUDE_CODE_ENTRYPOINT="cli", TIMELOG_AUTOMATED="", CLAUDECODE="")
        if now is not None:
            full_env["TIMELOG_NOW"] = str(now)
        full_env.update(env or {})
        return subprocess.run(
            [sys.executable, str(BIN), *args],
            input=stdin,
            capture_output=True,
            text=True,
            env=full_env,
            timeout=30,
        )
