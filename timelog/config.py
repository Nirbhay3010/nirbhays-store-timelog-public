from __future__ import annotations

import copy
import os
from pathlib import Path
from typing import List, Optional

from . import rules
from .files import read_json, write_json
from .model import Mapping

DEFAULTS = {
    "tracker": "hubstaff",
    "idle_minutes": 15,
    "unattended_minutes": 30,
    "done_minutes": 5,
    "comment_minutes": 10,
    "mappings": [],
    "remotes": [],
    "trackers": {},
}


def home() -> Path:
    return Path(os.environ.get("TIMELOG_HOME") or "~/.config/timelog").expanduser()


def load(home_dir: Path) -> dict:
    cfg = copy.deepcopy(DEFAULTS)
    cfg.update(read_json(home_dir / "config.json", {}))
    return cfg


def save(home_dir: Path, cfg: dict) -> None:
    write_json(home_dir / "config.json", cfg)


def normalize(folder: str) -> str:
    return os.path.realpath(os.path.expanduser(folder))


def _mapping(folder: str, entry: dict) -> Mapping:
    return Mapping(
        folder=folder,
        project=str(entry["project"]),
        ticket_prefixes=tuple(p.upper() for p in entry.get("ticket_prefixes") or ()),
        default_task=entry.get("default_task") or None,
    )


def mappings(cfg: dict) -> List[Mapping]:
    return [_mapping(normalize(m["folder"]), m) for m in cfg.get("mappings") or []]


def _remote_key(value: object) -> str:
    return str(value or "").strip().strip("/").lower()


def find_mapping(cfg: dict, cwd: str) -> Optional[Mapping]:
    """The folder mapping that holds cwd (the deepest wins), else the remote rule for its repo's origin.

    A remote rule's mapping covers the repo's top level; `owner/repo` beats `owner`, and git runs only if rules exist.
    """
    here = Path(normalize(cwd))
    best: Optional[Mapping] = None
    for m in mappings(cfg):
        folder = Path(m.folder)
        if here == folder or folder in here.parents:
            if best is None or len(folder.parts) > len(Path(best.folder).parts):
                best = m
    if best is not None or not cfg.get("remotes"):
        return best
    origin = rules.git_remote(cwd)
    if origin is None:
        return None
    rank = {origin[0].lower(): 1, "/".join(origin).lower(): 2}
    found = [r for r in cfg["remotes"] if _remote_key(r.get("remote")) in rank]
    if not found:
        return None
    top = rules.git_toplevel(cwd)
    return _mapping(normalize(top), max(found, key=lambda r: rank[_remote_key(r.get("remote"))])) if top else None


def upsert_mapping(cfg: dict, entry: dict) -> None:
    key = normalize(entry["folder"])
    cfg["mappings"] = [
        m for m in cfg.get("mappings") or [] if normalize(m["folder"]) != key
    ] + [entry]


def upsert_remote(cfg: dict, entry: dict) -> None:
    key = _remote_key(entry["remote"])
    cfg["remotes"] = [r for r in cfg.get("remotes") or [] if _remote_key(r.get("remote")) != key] + [entry]
