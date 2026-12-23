from __future__ import annotations

import os
from pathlib import Path

from .files import read_json, write_json


def _path(home: Path, name: str) -> Path:
    return home / "secrets" / f"{name}.json"


def load(home: Path, name: str) -> dict:
    return read_json(_path(home, name), {})


def save(home: Path, name: str, data: dict) -> None:
    """Write a secret file readable only by its owner."""
    folder = home / "secrets"
    folder.mkdir(parents=True, exist_ok=True)
    os.chmod(folder, 0o700)
    write_json(_path(home, name), data, mode=0o600)
