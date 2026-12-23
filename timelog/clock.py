from __future__ import annotations

import os
import time


def now() -> float:
    """Current time; TIMELOG_NOW pins it to a number, or to the number in a file when it starts with @."""
    pinned = os.environ.get("TIMELOG_NOW")
    if not pinned:
        return time.time()
    if pinned.startswith("@"):
        with open(pinned[1:]) as f:
            return float(f.read().strip())
    return float(pinned)
