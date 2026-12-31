from __future__ import annotations

import fcntl
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Callable, Optional

from .store import ActionLog

PACKAGE_PARENT = str(Path(__file__).resolve().parent.parent)
MAX_FAILED_STOPS = 10  # then retry every SLOW_TICK seconds, for about a day
SLOW_TICK = 600
MAX_SLOW_TRIES = 144


def _held(lock_path: Path) -> bool:
    """Whether a running watchdog holds the lock; the lock dies with its process, unlike a pid file."""
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    with open(lock_path, "a") as f:
        try:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return True
        fcntl.flock(f, fcntl.LOCK_UN)
        return False


def ensure_running(home: Path) -> None:
    """Start the background check unless one is already running."""
    if os.environ.get("TIMELOG_NO_WATCHDOG") or _held(home / "watchdog.lock"):
        return
    # Absolute, because the watchdog runs from another folder.
    env = dict(os.environ, TIMELOG_HOME=str(home.resolve()))
    env["PYTHONPATH"] = os.pathsep.join(filter(None, [PACKAGE_PARENT, env.get("PYTHONPATH")]))
    subprocess.Popen(
        [sys.executable, "-m", "timelog", "watchdog"],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
        env=env,
        # Not the agent's folder: a project's own `timelog/` or `json.py` would be imported instead of ours.
        cwd=PACKAGE_PARENT,
    )


def run(home: Path, tick_seconds: Optional[float] = None, make_service: Optional[Callable] = None) -> int:
    """Check the timer every tick until there is no timer or stop left to watch; one instance per home.

    A timer it can't stop stays owned, so it is retried here, then by the next watchdog an agent event starts.
    """
    from . import notify
    from .service import Service

    tick = tick_seconds if tick_seconds is not None else float(os.environ.get("TIMELOG_TICK_SECONDS", "60"))
    make_service = make_service or (lambda: Service(home, notify=notify.send))
    home.mkdir(parents=True, exist_ok=True)
    lock = open(home / "watchdog.lock", "a")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        lock.close()
        return 0
    lock.truncate(0)
    lock.write(str(os.getpid()))
    lock.flush()
    failed = 0
    try:
        while True:
            svc = make_service()
            try:
                reason = svc.tick()
            except Exception as e:
                ActionLog(home).add("error", message=f"watchdog: {type(e).__name__}: {e}")
                reason = "error"
            wait = svc.next_check(tick)
            if wait is None:
                return 0
            failed = failed + 1 if reason else 0
            if failed >= MAX_FAILED_STOPS + MAX_SLOW_TRIES:
                return 0
            time.sleep(wait if failed < MAX_FAILED_STOPS else max(tick, SLOW_TICK))
    finally:
        lock.close()
