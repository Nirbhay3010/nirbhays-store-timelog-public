"""A minimal MCP server (JSON-RPC 2.0, one message per line on stdio) exposing timelog to any agent."""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import IO, Optional

from . import __version__, rules
from .service import DESCRIPTION_MAX, SCOPES, Service
from .trackers import TrackerError

PROTOCOL_VERSION = "2025-06-18"
SUPPORTED_VERSIONS = (PROTOCOL_VERSION, "2025-03-26", "2024-11-05")

INSTRUCTIONS = (
    "timelog keeps the person's time tracker (for example Hubstaff) on the ticket they are working on, or on one "
    "shared task when several tickets are in progress at once. It switches by itself when the person names a ticket "
    "in a prompt, follows the mapped repos you change files in at the person's next prompt, and tells you after "
    "each prompt where its time goes. Call `switch` yourself when the work is on other tickets than that, or on "
    "another project whose files you don't change: pass every ticket you are working on (several share one task, "
    "which timelog creates), or `project` and `task` for work with no ticket. If you can't tell where the time "
    "belongs, ask the person. Call `switch` with only `project` when "
    "timelog asks which project gets the time. Call `create_task` when status or a notice says a ticket has no "
    "task, passing the ticket's real title. Call `describe` when timelog asks for a shared task's description. Call "
    "`map_folder` when the person asks, or after they confirm the project for an unmapped folder; call `stop` only "
    "when the person asks. The person decides what is logged: when they say this work is personal or not to be "
    "logged, call `set_logging` with `on: false` before you go on, and `on: true` when they want it logged again. If "
    "the work looks personal and they haven't said, ask once."
)

_OBJ = {"type": "object", "additionalProperties": False}
TOOLS = [
    {"name": "status", "description": "Show the running timer, what timelog thinks the person is working on, and the folder mappings.",
     "inputSchema": {**_OBJ, "properties": {}}},
    {"name": "switch", "description": "Move the timer timelog started to a ticket (e.g. UI-2670), to the shared task of several tickets worked on together (timelog creates it), or to an explicit project and task. Works only if the person prompted recently in this folder. Starts a stopped timer only within 2 minutes of that prompt (for example right after they approve a plan) and only if nobody stopped it since; never moves a timer the person set. A ticket from another folder's project needs `project`. When timelog asks which project gets the time, pass only `project`. After the person stopped the timer, it refuses unless `resume` is true, which you pass only when they ask to start the timer.",
     "inputSchema": {**_OBJ, "properties": {
         "ticket": {"type": "string", "description": "One ticket ID such as UI-2670; pass several in `tickets`"},
         "tickets": {"type": "array", "items": {"type": "string"},
                     "description": "Every ticket in progress together, e.g. [\"UI-2670\", \"UI-2671\"]; they share one task"},
         "project": {"type": "string", "description": "Project name or ID; default: the mapped project"},
         "task": {"type": "string", "description": "Task name or ID"},
         "resume": {"type": "boolean", "description": "The person asked to start the timer they stopped"}}}},
    {"name": "describe", "description": "Rename the shared task the timer is on (e.g. 'UI-2750 + UI-2751') to '<tickets>: <description>'. Call it once when timelog asks, with " + f"{DESCRIPTION_MAX} characters or less based on the tickets' titles.",
     "inputSchema": {**_OBJ, "properties": {
         "description": {"type": "string", "description": f"Short description of the work, {DESCRIPTION_MAX} characters or less"}},
         "required": ["description"]}},
    {"name": "stop", "description": "Stop the timer timelog started (never one the person set). Use only when the person asks.",
     "inputSchema": {**_OBJ, "properties": {}}},
    {"name": "set_logging", "description": "Turn time logging off or on when the person says so ('this is personal', 'don't log this', 'log this again'). Off, the work can't start the timer or open the tracker's app, and a timer running for it stops or moves to the other work in progress. `scope` is what they mean: `chat` (default) this chat until they ask again; `folder` a folder for good, or with `remote` every repo of its git owner, so timelog never tracks it or asks about it; `today` everything for the rest of today. On starts the timer for this chat again, opening the tracker's app if it is closed.",
     "inputSchema": {**_OBJ, "properties": {
         "on": {"type": "boolean", "description": "Whether to log the work"},
         "scope": {"type": "string", "enum": list(SCOPES)},
         "folder": {"type": "string", "description": "With scope folder: the folder (default: this repo)"},
         "remote": {"type": "boolean", "description": "With scope folder: every repo of the git owner of that folder's repo"}},
         "required": ["on"]}},
    {"name": "projects", "description": "List the tracker's projects.",
     "inputSchema": {**_OBJ, "properties": {}}},
    {"name": "tasks", "description": "List a project's tasks, optionally only those containing `query` (e.g. a ticket ID).",
     "inputSchema": {**_OBJ, "properties": {
         "project": {"type": "string"}, "query": {"type": "string"}}, "required": ["project"]}},
    {"name": "create_task", "description": "Create a task named '<ticket> <title>' in the mapped (or given) project, unless one exists; the timer moves to it if that ticket is being worked on.",
     "inputSchema": {**_OBJ, "properties": {
         "ticket": {"type": "string"}, "title": {"type": "string", "description": "The ticket's real title"},
         "project": {"type": "string"}}, "required": ["ticket", "title"]}},
    {"name": "map_folder", "description": "Map a folder (default: the agent's working folder) to a project, with the ticket prefixes used there. With `remote`, map the owner of the folder's git repo (from its `origin` URL) instead, so every clone and worktree of that owner's repos gets the project. A folder mapping wins over a remote rule.",
     "inputSchema": {**_OBJ, "properties": {
         "project": {"type": "string"}, "folder": {"type": "string"},
         "ticket_prefixes": {"type": "array", "items": {"type": "string"}},
         "default_task": {"type": "string"},
         "remote": {"type": "boolean", "description": "Save a rule for the repo's owner, covering every clone and worktree of its repos, instead of this one folder"}},
         "required": ["project"]}},
    {"name": "today", "description": "Minutes timelog tracked today, by project and task, and recent errors.",
     "inputSchema": {**_OBJ, "properties": {}}},
]


def _need(args: dict, *names: str) -> None:
    for n in names:
        if not isinstance(args.get(n), str) or not args[n].strip():
            raise ValueError(f"missing argument '{n}'")


def _call(home: Path, name: str, args: dict) -> str:
    rules.clear_git_cache()  # this server outlives repos and remotes changing under it
    svc = Service(home)
    cwd = os.getcwd()
    if name == "status":
        return json.dumps(svc.status(), indent=2)
    if name == "switch":
        several = args.get("tickets") or []
        if not isinstance(several, list) or not all(isinstance(t, str) for t in several):
            raise ValueError("'tickets' must be a list of ticket ids")
        return svc.switch(ticket=args.get("ticket"), tickets=several, project=args.get("project"), task=args.get("task"),
                          cwd=cwd, resume=args.get("resume") is True)
    if name == "describe":
        _need(args, "description")
        return svc.describe(args["description"], cwd=cwd)
    if name == "stop":
        return svc.stop(by_person=False, cwd=cwd)
    if name == "set_logging":
        if not isinstance(args.get("on"), bool) or not isinstance(args.get("remote") or False, bool):
            raise ValueError("'on' and 'remote' must be true or false")
        return svc.set_logging(args["on"], args.get("scope") or "chat", args.get("folder"), args.get("remote") or None,
                               cwd=cwd)
    if name == "projects":
        return "\n".join(f"{p.name} (id {p.id}{', needs a task' if p.requires_task else ''})" for p in svc.projects())
    if name == "tasks":
        _need(args, "project")
        found = svc.tasks(args["project"], args.get("query") or "")
        return "\n".join(f"{t.name} (id {t.id})" for t in found) or "No matching tasks."
    if name == "create_task":
        _need(args, "ticket", "title")
        return svc.create_task(args["ticket"], args["title"], args.get("project"), cwd=cwd)
    if name == "map_folder":
        _need(args, "project")
        remote = args.get("remote") or False
        if not isinstance(remote, bool):
            raise ValueError("'remote' must be true or false")
        return svc.map_folder(args["project"], args.get("folder") or cwd, args.get("ticket_prefixes"), args.get("default_task"),
                              remote=remote)
    if name == "today":
        return json.dumps(svc.today(), indent=2)
    raise ValueError(f"Unknown tool '{name}'")


def handle(home: Path, msg: dict) -> Optional[dict]:
    """The reply to one JSON-RPC message, or None for notifications."""
    if "id" not in msg:
        return None
    method, params = msg.get("method"), msg.get("params")
    params = params if isinstance(params, dict) else {}
    if method == "initialize":
        asked = params.get("protocolVersion")
        result = {
            "protocolVersion": asked if asked in SUPPORTED_VERSIONS else PROTOCOL_VERSION,
            "capabilities": {"tools": {"listChanged": False}},
            "serverInfo": {"name": "timelog", "version": __version__},
            "instructions": INSTRUCTIONS,
        }
    elif method == "ping":
        result = {}
    elif method == "tools/list":
        result = {"tools": TOOLS}
    elif method == "tools/call":
        arguments = params.get("arguments")
        try:
            text = _call(home, str(params.get("name") or ""), arguments if isinstance(arguments, dict) else {})
            result = {"content": [{"type": "text", "text": text}], "isError": False}
        except Exception as e:
            if isinstance(e, (TrackerError, ValueError)):
                detail = str(e)
            else:
                detail = f"{type(e).__name__}: {e}"
            result = {"content": [{"type": "text", "text": f"timelog: {detail}"}], "isError": True}
    else:
        return {"jsonrpc": "2.0", "id": msg["id"], "error": {"code": -32601, "message": f"Method not found: {method}"}}
    return {"jsonrpc": "2.0", "id": msg["id"], "result": result}


def serve(home: Path, stdin: IO[str] = sys.stdin, stdout: IO[str] = sys.stdout) -> int:
    for line in stdin:
        if not line.strip():
            continue
        try:
            msg = json.loads(line)
        except ValueError:
            reply: Optional[dict] = {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Parse error"}}
        else:
            reply = handle(home, msg) if isinstance(msg, dict) else None
        if reply is not None:
            stdout.write(json.dumps(reply) + "\n")
            stdout.flush()
    return 0
