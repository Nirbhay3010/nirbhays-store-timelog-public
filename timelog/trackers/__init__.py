from __future__ import annotations

import importlib
from pathlib import Path

from .base import NotRunning, Tracker, TrackerError, Unreachable, Unsupported

REGISTRY = {
    "hubstaff": "timelog.trackers.hubstaff:HubstaffTracker",
    "fake": "timelog.trackers.fake:FakeTracker",
}

__all__ = ["REGISTRY", "NotRunning", "Tracker", "TrackerError", "Unreachable", "Unsupported", "build_tracker"]


def build_tracker(cfg: dict, home: Path) -> Tracker:
    """Build the configured tracker; `tracker` is a registry name or a `module:Class` path."""
    name = cfg.get("tracker") or "hubstaff"
    spec = REGISTRY.get(name, name)
    if ":" not in spec:
        raise TrackerError(f"Unknown tracker '{name}'. Known: {', '.join(sorted(REGISTRY))}")
    module, cls = spec.split(":", 1)
    try:
        klass = getattr(importlib.import_module(module), cls)
    except (ImportError, AttributeError) as e:
        raise TrackerError(f"Cannot load tracker '{name}': {e}") from e
    return klass.from_config(dict((cfg.get("trackers") or {}).get(name) or {}), home)
