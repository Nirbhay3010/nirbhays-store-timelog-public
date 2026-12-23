from __future__ import annotations

import fcntl
import json
import os
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Callable, Iterator, List

from . import clock
from .files import write_json

LOCK_TIMEOUT = 8.0
LOG_MAX_BYTES = 5_000_000


class StateBusy(RuntimeError):
    """Another timelog process held the state lock for too long."""


def _load(path: Path) -> dict:
    try:
        with open(path) as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except FileNotFoundError:
        return {}
    except ValueError:
        os.replace(path, path.with_name(f"{path.name}.corrupt"))
        return {}


class State:
    """A state file (state.json unless named); update() holds an exclusive lock for a read-modify-write."""

    def __init__(self, home: Path, name: str = "state"):
        self.home = home
        self.path = home / f"{name}.json"
        self.lock_path = home / f"{name}.lock"

    def read(self) -> dict:
        return _load(self.path)

    @contextmanager
    def update(self, timeout: float = LOCK_TIMEOUT) -> Iterator[dict]:
        self.home.mkdir(parents=True, exist_ok=True)
        with open(self.lock_path, "a") as lock:
            deadline = time.monotonic() + timeout
            while True:
                try:
                    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    if time.monotonic() >= deadline:
                        raise StateBusy(f"another timelog process held {self.lock_path} for {timeout:.0f} s") from None
                    time.sleep(0.05)
            try:
                data = _load(self.path)
                yield data
                write_json(self.path, data)
            finally:
                fcntl.flock(lock, fcntl.LOCK_UN)

    def flush(self, data: dict) -> None:
        """Write the state now, inside update(), before a step that may not finish."""
        write_json(self.path, data)


class ActionLog:
    """Append-only JSON lines: one per start, stop, release, notice or error."""

    def __init__(self, home: Path, now: Callable[[], float] = clock.now):
        self.path = home / "log.jsonl"
        self.now = now

    def add(self, action: str, **fields) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        try:
            if self.path.stat().st_size > LOG_MAX_BYTES:
                os.replace(self.path, self.path.with_name(self.path.name + ".1"))
        except FileNotFoundError:
            pass
        line = json.dumps({"ts": self.now(), "action": action, **fields}, sort_keys=True)
        with open(self.path, "a") as f:
            f.write(line + "\n")

    def since(self, ts: float) -> List[dict]:
        out = []
        try:
            with open(self.path) as f:
                for raw in f:
                    try:
                        entry = json.loads(raw)
                    except ValueError:
                        continue
                    if entry.get("ts", 0) >= ts:
                        out.append(entry)
        except FileNotFoundError:
            pass
        return out
