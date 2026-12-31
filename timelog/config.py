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
    "check_minutes": 5,
    "notify": True,
    "mappings": [],
    "remotes": [],
    "personal": [],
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


def _personal(folder: str) -> Mapping:
    return Mapping(folder, "", personal=True)


def mappings(cfg: dict) -> List[Mapping]:
    return [_mapping(normalize(m["folder"]), m) for m in cfg.get("mappings") or []]


def _remote_key(value: object) -> str:
    return str(value or "").strip().strip("/").lower()


def find_mapping(cfg: dict, cwd: str) -> Optional[Mapping]:
    """The mapping that covers cwd; None when nothing does, or when the person marked it personal."""
    rule = _rule(cfg, cwd)
    return None if rule is None or rule.personal else rule


def is_personal(cfg: dict, cwd: str) -> bool:
    """Whether the person said never to track work in cwd."""
    rule = _rule(cfg, cwd)
    return rule is not None and rule.personal


def _rule(cfg: dict, cwd: str) -> Optional[Mapping]:
    """The folder rule that holds cwd (the deepest wins), else the remote rule for its repo's origin. At the same
    level a personal rule beats a mapping.

    A remote rule covers the repo's top level; `owner/repo` beats `owner`, and git runs only if rules exist.
    """
    here = Path(normalize(cwd))
    personal = cfg.get("personal") or []
    best: Optional[Mapping] = None
    for m in mappings(cfg) + [_personal(normalize(p["folder"])) for p in personal if p.get("folder")]:
        folder = Path(m.folder)
        if here == folder or folder in here.parents:
            if best is None or len(folder.parts) + m.personal > len(Path(best.folder).parts):
                best = m
    remotes = list(cfg.get("remotes") or []) + [{"remote": p["remote"]} for p in personal if p.get("remote")]
    if best is not None or not remotes:
        return best
    origin = rules.git_remote(cwd)
    if origin is None:
        return None
    rank = {origin[0].lower(): 1, "/".join(origin).lower(): 2}
    found = [r for r in remotes if _remote_key(r.get("remote")) in rank]
    if not found:
        return None
    top = rules.git_toplevel(cwd)
    if not top:
        return None
    wins = max(found, key=lambda r: (rank[_remote_key(r["remote"])], "project" not in r))
    return _mapping(normalize(top), wins) if "project" in wins else _personal(normalize(top))


def upsert_mapping(cfg: dict, entry: dict) -> None:
    unmark_personal(cfg, folder=entry["folder"])
    key = normalize(entry["folder"])
    cfg["mappings"] = [
        m for m in cfg.get("mappings") or [] if normalize(m["folder"]) != key
    ] + [entry]


def upsert_remote(cfg: dict, entry: dict) -> None:
    unmark_personal(cfg, remote=entry["remote"])
    key = _remote_key(entry["remote"])
    cfg["remotes"] = [r for r in cfg.get("remotes") or [] if _remote_key(r.get("remote")) != key] + [entry]


def mark_personal(cfg: dict, folder: Optional[str] = None, remote: Optional[str] = None) -> None:
    unmark_personal(cfg, folder, remote)
    cfg["personal"].append({"remote": remote} if remote else {"folder": folder})


def unmark_personal(cfg: dict, folder: Optional[str] = None, remote: Optional[str] = None) -> None:
    """Drop the personal rule for exactly this folder or remote, if there is one."""
    marked = cfg.get("personal") or []
    if remote:
        cfg["personal"] = [p for p in marked if _remote_key(p.get("remote")) != _remote_key(remote)]
    else:
        cfg["personal"] = [p for p in marked
                           if not (p.get("folder") and normalize(p["folder"]) == normalize(folder or ""))]
