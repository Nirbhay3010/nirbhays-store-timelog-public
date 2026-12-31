from __future__ import annotations

import json
import os
from typing import List, Mapping, Optional, Tuple

from .. import rules
from ..model import ACTIVITY, END, PROMPT, Event, Reply
from .base import AgentAdapter

ACTIVITY_HOOKS = {
    "PreToolUse", "PostToolUse", "PostToolUseFailure", "PostToolBatch", "Stop", "SubagentStop",
    "SessionStart", "PreCompact",
}
# Claude Code also submits these as prompts: background task results, subagents' and other sessions' messages and
# system notices. Each opens with its marker; a person mentioning one later in a prompt is still the person.
MACHINE_MARKERS = ("<task-notification", "<agent-message", "<cross-session-message", "<system-reminder",
                   "Another Claude session sent a message")
# Prompts that /loop and scheduled (cron) tasks fire while the person may be away. Claude Code 2.1 documents
# these sources but sends a scheduled prompt without one, so the tools below also mark what they schedule, and the
# transcript, where each fired prompt is written with its wakeupSource, shows schedules made before that.
SCHEDULED_SOURCES = ("loop_wakeup", "schedule_wakeup")
# The tools that change a file, with the input field that names it.
FILE_TOOLS = {"Edit": "file_path", "MultiEdit": "file_path", "Write": "file_path", "NotebookEdit": "notebook_path"}
SCHEDULING_TOOLS = ("CronCreate", "ScheduleWakeup")
WAKEUP_FIELD = b'"wakeupSource"'
FIRED_KEEP = 50  # keys of fired prompts kept per transcript
TRANSCRIPTS_KEEP = 30
READ_BYTES = 8 << 20


def delivered_by_machine(payload: dict) -> bool:
    """Whether a submitted prompt came from Claude Code itself rather than from the person typing."""
    return (payload.get("source") in SCHEDULED_SOURCES
            or (payload.get("prompt") or "").lstrip().startswith(MACHINE_MARKERS))


def changed_paths(tool: object, tool_input: object, cwd: str) -> List[str]:
    """What a tool call changed: the file an edit tool wrote, or the folders a shell command ran git writes in."""
    if not isinstance(tool, str) or not isinstance(tool_input, dict):
        return []
    if tool in FILE_TOOLS:
        path = tool_input.get(FILE_TOOLS[tool])
        return [rules.absolute(path, cwd)] if isinstance(path, str) and path else []
    command = tool_input.get("command")
    return rules.git_write_folders(command, cwd) if tool == "Bash" and isinstance(command, str) else []


def fired_keys(path: str, start: int, inode: int) -> Tuple[List[str], int, int]:
    """The keys of prompts that schedules fired, from the transcript's rows at byte start on, where its complete
    rows end, and its inode; a replaced or shorter transcript is read from the start."""
    keys: List[str] = []
    with open(path, "rb") as f:
        info = os.fstat(f.fileno())
        end = 0 if info.st_ino != inode or start > info.st_size else start
        f.seek(end)
        carry = b""
        while True:
            chunk = f.read(READ_BYTES)
            if not chunk:
                return keys, end, info.st_ino
            rows = carry + chunk
            cut = rows.rfind(b"\n") + 1
            rows, carry = rows[:cut], rows[cut:]
            at = rows.find(WAKEUP_FIELD)
            while at != -1:
                eol = rows.find(b"\n", at)
                key = _fired_key(rows[rows.rfind(b"\n", 0, at) + 1:eol])
                if key and key not in keys:
                    keys.append(key)
                at = rows.find(WAKEUP_FIELD, eol)
            end += cut


def _fired_key(line: bytes) -> str:
    """The key of the prompt a transcript row records as fired by a schedule, or "" for any other row."""
    try:
        row = json.loads(line)
        if row.get("type") != "user" or row.get("wakeupSource") not in SCHEDULED_SOURCES:
            return ""
        content = row["message"]["content"]
        if isinstance(content, list):
            content = "".join(b["text"] for b in content if b.get("type") == "text")
        return rules.prompt_key(content) if content.strip() else ""
    except (ValueError, LookupError, AttributeError, TypeError):
        return ""


def _cached(entry: object) -> Tuple[int, int, List[str]]:
    """A transcript's cache entry as (end, inode, keys); a malformed one counts as none."""
    if isinstance(entry, dict):
        end, inode, keys = entry.get("end"), entry.get("inode"), entry.get("keys")
        if (type(end) is int and end >= 0 and type(inode) is int and isinstance(keys, list)
                and all(isinstance(k, str) for k in keys)):
            return end, inode, keys
    return 0, -1, []


def _scheduled(payload: dict) -> str:
    """The key of the prompt a scheduling tool call set up, or "" for any other tool call."""
    given = payload.get("tool_input")
    prompt = given.get("prompt") if isinstance(given, dict) else None
    if payload.get("tool_name") not in SCHEDULING_TOOLS or not isinstance(prompt, str) or not prompt.strip():
        return ""
    return rules.prompt_key(prompt)


def _when(entry: object) -> float:
    """When a cache entry was last used; a malformed one counts as oldest."""
    at = entry.get("at") if isinstance(entry, dict) else None
    return float(at) if type(at) in (int, float) else 0.0


class ClaudeCodeAdapter(AgentAdapter):
    name = "claude-code"

    def parse(self, payload: dict, now: float) -> Optional[Event]:
        hook = payload.get("hook_event_name")
        if hook == "UserPromptSubmit":
            kind = PROMPT
        elif hook == "SessionEnd":
            kind = END
        elif hook in ACTIVITY_HOOKS:
            kind = ACTIVITY
        else:
            return None
        cwd = payload.get("cwd") or os.getcwd()
        return Event(
            kind=kind,
            agent=self.name,
            session=str(payload.get("session_id") or "unknown"),
            cwd=cwd,
            ts=now,
            text=(payload.get("prompt") or "") if kind == PROMPT else "",
            continues=kind == END and payload.get("reason") == "clear",
            # A Stop that follows our own block must not block again.
            turn_end=hook == "Stop" and not payload.get("stop_hook_active"),
            waiting=hook == "Stop" or (hook == "SessionStart" and payload.get("source") in ("startup", "resume", "clear")),
            asking=hook == "PreToolUse" and str(payload.get("tool_name")).endswith("__set_logging"),
            touched=tuple(changed_paths(payload.get("tool_name"), payload.get("tool_input"), cwd))
            if hook == "PostToolUse" else (),
            scheduled=_scheduled(payload) if hook == "PostToolUse" else "",
        )

    def automated(self, payload: dict, env: Mapping[str, str]) -> bool:
        if delivered_by_machine(payload):
            return True
        # `claude -p` and the Agent SDKs run with an sdk-* entrypoint; a person types in cli or an IDE.
        return super().automated(payload, env) or env.get("CLAUDE_CODE_ENTRYPOINT", "").startswith("sdk")

    def fired_before(self, payload: dict, cache: dict, now: float) -> bool:
        path = payload.get("transcript_path")
        if not isinstance(path, str) or not path:
            return False
        end, inode, known = _cached(cache.get(path))
        try:
            keys, end, now_inode = fired_keys(path, end, inode)
        except OSError:
            return False
        known = ([k for k in known if k not in keys] if now_inode == inode else []) + keys
        cache[path] = {"end": end, "inode": now_inode, "keys": known[-FIRED_KEEP:], "at": now}
        for old in sorted(cache, key=lambda p: _when(cache[p]))[:-TRANSCRIPTS_KEEP]:
            del cache[old]
        return rules.prompt_key(payload.get("prompt") or "") in known

    def render(self, reply: Reply) -> str:
        out: dict = {"systemMessage": " | ".join(reply.person)} if reply.person else {}
        if reply.block:
            out.update(decision="block", reason=reply.block)
        elif reply.agent:
            out["hookSpecificOutput"] = {"hookEventName": "UserPromptSubmit", "additionalContext": "\n\n".join(reply.agent)}
        return json.dumps(out) if out else ""
