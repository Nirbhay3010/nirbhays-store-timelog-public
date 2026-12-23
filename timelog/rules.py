from __future__ import annotations

import hashlib
import os
import re
import shlex
import subprocess
from typing import Dict, Iterable, List, Optional, Tuple

from .model import Work

_TICKET = re.compile(r"(?<![A-Za-z0-9])([A-Za-z][A-Za-z0-9]{0,9})-(\d{1,6})(?![0-9])")
_GIT: Dict[Tuple[str, str], Optional[str]] = {}
_GIT_WRITES = {"add", "am", "apply", "cherry-pick", "commit", "merge", "mv", "pull", "push", "rebase", "reset",
               "restore", "revert", "rm"}
_SEPARATORS = ";&|()\n"
_HEREDOC = re.compile(r"""((?<!<)<<-?[ \t]*(['"]?)([A-Za-z_]\w*)\2[^\n]*)\n(?:.*?\n)?[ \t]*\3[ \t]*(?=\n|$)""", re.S)
_COMMENT = re.compile(r"^[ \t]*#[^\n]*", re.M)
_ASSIGN = re.compile(r"[A-Za-z_]\w*=")
_VAR = re.compile(r"\$\{?([A-Za-z_]\w*)\}?")


def prompt_key(text: str) -> str:
    """A short hash of a prompt, so a scheduled prompt can be recognised without keeping its text."""
    return hashlib.sha256(" ".join(text.split()).encode()).hexdigest()[:16]


def leading_ticket(text: str) -> Tuple[Optional[str], str]:
    """The ticket id text starts with, uppercased, and the rest of the text; None when it starts with none."""
    text = (text or "").strip()
    m = _TICKET.match(text)
    if not m:
        return None, text
    return f"{m.group(1).upper()}-{m.group(2)}", text[m.end():]


def names_a_ticket(text: str) -> bool:
    return bool(_TICKET.search(text or ""))


def tickets_in(text: str, prefixes: Iterable[str]) -> List[str]:
    """Ticket IDs in text whose prefix is allowed, uppercased, in order of appearance."""
    allowed = {p.upper() for p in prefixes}
    if not text or not allowed:
        return []
    found: List[str] = []
    for m in _TICKET.finditer(text):
        prefix = m.group(1).upper()
        ticket = f"{prefix}-{m.group(2)}"
        if prefix in allowed and ticket not in found:
            found.append(ticket)
    return found


def choose_ticket(current: Optional[str], found: List[str]) -> Optional[str]:
    if not found or current in found:
        return current
    return found[0]


def git_write_folders(command: str, cwd: str) -> List[str]:
    """The folders a shell command runs git writes in (commit, push, merge and the like): its `git -C` folder, else
    the folder a `cd` before it moved to, else cwd. Git named in quotes, heredocs or comments counts for nothing, and
    so does a folder named by a variable the command doesn't set."""
    names: Dict[str, Optional[str]] = {}
    here: Optional[str] = cwd
    found: List[str] = []
    for words in _commands(command):
        if words[:1] == ["export"]:
            words = words[1:]
        while words and _ASSIGN.match(words[0]):
            name, _, value = words.pop(0).partition("=")
            names[name] = _expand(value, names)
        if words[:1] == ["cd"] and len(words) > 1:
            folder = _expand(words[1], names)
            here = absolute(folder, here) if folder is not None and here is not None else None
        elif words[:1] == ["git"]:
            folder, i = here, 1
            while i < len(words) and words[i].startswith("-"):
                if words[i] == "-C" and i + 1 < len(words):
                    part = _expand(words[i + 1], names)
                    folder = absolute(part, folder) if part is not None and folder is not None else None
                i += 2 if words[i] in ("-C", "-c") else 1
            if folder is not None and i < len(words) and _writes(words[i], words[i + 1:]) and folder not in found:
                found.append(folder)
    return found


def _commands(command: str) -> List[List[str]]:
    """The simple commands of a shell command line as lists of words, with heredoc bodies and comment lines left out;
    none when its quotes don't balance."""
    text = _COMMENT.sub("", _HEREDOC.sub(r"\1", command))
    lex = shlex.shlex(text, posix=True, punctuation_chars=_SEPARATORS)
    lex.whitespace, lex.whitespace_split, lex.commenters = " \t\r", True, ""
    out: List[List[str]] = [[]]
    try:
        for word in lex:
            if not word.strip(_SEPARATORS):
                out.append([])
            else:
                out[-1].append(word)
    except ValueError:
        return []
    return [words for words in out if words]


def _expand(word: str, names: Dict[str, Optional[str]]) -> Optional[str]:
    """word with the variables set earlier in the command filled in; None if any is unknown."""
    out = _VAR.sub(lambda m: names.get(m.group(1)) or m.group(0), word)
    return None if "$" in out or "`" in out else out


def _writes(verb: str, args: List[str]) -> bool:
    """Whether a git subcommand writes; a dry run or check doesn't."""
    given = set(args)
    return (verb in _GIT_WRITES and not given & {"--dry-run", "--check"}
            and not (verb in ("add", "mv", "push", "rm") and "-n" in given))


def absolute(path: str, base: str) -> str:
    return os.path.normpath(os.path.join(base, os.path.expanduser(path)))


def ticket_from_branch(cwd: str, prefixes: Iterable[str]) -> Optional[str]:
    prefixes = list(prefixes)
    if not prefixes:
        return None
    try:
        out = subprocess.run(
            ["git", "-C", cwd, "symbolic-ref", "--short", "-q", "HEAD"],
            capture_output=True,
            text=True,
            timeout=2,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    found = tickets_in(out.stdout.strip(), prefixes) if out.returncode == 0 else []
    return found[0] if found else None


def _git(cwd: str, *args: str) -> Optional[str]:
    """The output of a quick git command in cwd, cached per folder for this process; None if it fails."""
    key = (os.path.realpath(os.path.expanduser(cwd)), " ".join(args))
    if key not in _GIT:
        try:
            out = subprocess.run(["git", "-C", key[0], *args], capture_output=True, text=True, timeout=2)
            _GIT[key] = (out.stdout.strip() or None) if out.returncode == 0 else None
        except (OSError, subprocess.TimeoutExpired):
            _GIT[key] = None
    return _GIT[key]


def clear_git_cache() -> None:
    _GIT.clear()


def git_toplevel(cwd: str) -> Optional[str]:
    return _git(cwd, "rev-parse", "--show-toplevel")


def git_remote(cwd: str) -> Optional[Tuple[str, str]]:
    """(owner, repo) from origin's URL (scp-style, ssh or https, any host); the last two path parts."""
    url = _git(cwd, "remote", "get-url", "origin")
    if not url:
        return None
    if "://" in url:
        path = url.split("://", 1)[1].partition("/")[2]
    elif re.match(r"[^/]+:", url):
        path = url.split(":", 1)[1]
    else:
        path = url
    parts = [p for p in path.split("/") if p]
    if len(parts) < 2:
        return None
    repo = parts[-1][:-4] if parts[-1].endswith(".git") else parts[-1]
    return (parts[-2], repo) if repo else None


def stop_due(work: Work, cfg: dict, now: float) -> Tuple[Optional[str], float]:
    """Why the owned timer should stop now, or None and the seconds until it would."""
    last_work = max(work.last_activity, work.last_person)
    limits = [("idle", last_work + float(cfg["idle_minutes"]) * 60)]
    if work.agents_done and float(cfg["done_minutes"]) > 0:
        limits.append(("done", last_work + float(cfg["done_minutes"]) * 60))
    limits.append(("unattended", work.last_person + float(cfg["unattended_minutes"]) * 60))
    for reason, at in limits:
        if now >= at:
            return reason, 0.0
    return None, min(at for _, at in limits) - now
