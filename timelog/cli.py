from __future__ import annotations

import argparse
import dataclasses
import getpass
import json
import os
import sys
from pathlib import Path
from typing import List, Optional

from . import __version__, clock, config
from .agents import AgentAdapter, get_adapter
from .agents.base import automated_env
from .model import ACTIVITY, KINDS, PROMPT
from .service import Service
from .store import ActionLog, State, StateBusy
from .trackers import TrackerError, build_tracker


def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="timelog", description="Keep your time tracker on the work you do with a coding agent.")
    p.add_argument("--version", action="version", version=f"timelog {__version__}")
    sub = p.add_subparsers(dest="cmd", required=True)
    h = sub.add_parser("hook", help="handle an agent's hook payload from stdin (used by agent plugins)")
    h.add_argument("agent", help="adapter name, e.g. claude-code")
    e = sub.add_parser("event", help="report an event from any agent or script; it never fails the caller")
    e.add_argument("kind", choices=KINDS)
    e.add_argument("--agent", default="generic")
    e.add_argument("--session", default="default")
    e.add_argument("--cwd", default=None)
    e.add_argument("--text", default="", help="the prompt text, or - to read it from stdin")
    s = sub.add_parser("status", help="what is tracked and why")
    s.add_argument("--json", action="store_true")
    sw = sub.add_parser("switch", help="point the timer at a ticket, at several tickets' shared task, or a project and task")
    sw.add_argument("tickets", nargs="*", metavar="ticket", help="one or more ticket ids, e.g. UI-2670 UI-2671")
    sw.add_argument("--project")
    sw.add_argument("--task")
    sub.add_parser("stop", help="stop the timer")
    lg = sub.add_parser("log", help="turn logging off or on for the chat you typed in last, a folder, or today")
    lg.add_argument("state", choices=("on", "off"))
    lg.add_argument("--folder", nargs="?", const=".", default=None, help="this folder for good (default: the current one)")
    lg.add_argument("--remote", nargs="?", const=True, default=None, metavar="OWNER[/REPO]",
                    help="every repo of a git owner for good (default: this repo's owner)")
    lg.add_argument("--today", action="store_true", help="everything, for the rest of today")
    m = sub.add_parser("map", help="map a folder, or every repo of a git owner, to a project")
    m.add_argument("--project", required=True)
    m.add_argument("--folder", default=None, help="default: the current folder")
    m.add_argument("--remote", nargs="?", const=True, default=None, metavar="OWNER[/REPO]",
                   help="map by the git remote instead, covering every clone and worktree (default: this repo's owner)")
    m.add_argument("--prefixes", default="", help="ticket prefixes, e.g. UI,QA,DB")
    m.add_argument("--default-task", default=None)
    sub.add_parser("projects", help="list projects")
    t = sub.add_parser("tasks", help="list a project's tasks")
    t.add_argument("project")
    t.add_argument("--query", default="")
    sub.add_parser("today", help="time timelog tracked today, by task")
    a = sub.add_parser("auth", help="store the tracker's token, read from stdin or a hidden prompt")
    a.add_argument("tracker", nargs="?", help="tracker name, e.g. hubstaff (default: the configured tracker)")
    a.add_argument("--no-verify", action="store_true", help="save without calling the tracker")
    sub.add_parser("doctor", help="check the setup")
    sub.add_parser("watchdog", help=argparse.SUPPRESS)
    sub.add_parser("mcp", help="run the MCP server on stdio")
    return p


def main(argv: Optional[List[str]] = None) -> int:
    args = _parser().parse_args(argv)
    home = config.home()
    if args.cmd == "hook":
        return _never_fail(home, f"hook {args.agent}", lambda: _hook(home, args.agent))
    if args.cmd == "event":
        return _never_fail(home, f"event {args.agent}", lambda: _event(home, args))
    if args.cmd == "mcp":
        from . import mcp_server

        return mcp_server.serve(home)
    if args.cmd == "watchdog":
        from . import watchdog

        return watchdog.run(home)
    try:
        return _run(home, args)
    except (TrackerError, StateBusy) as e:
        print(f"timelog: {e}", file=sys.stderr)
        return 1


def _never_fail(home: Path, what: str, fn) -> int:
    """Run an agent-facing command; problems go to the log and the exit code stays 0."""
    try:
        fn()
    except Exception as e:
        try:
            ActionLog(home).add("error", message=f"{what}: {type(e).__name__}: {e}")
        except Exception:
            pass
    return 0


def _hook(home: Path, agent: str) -> None:
    _deliver(home, get_adapter(agent), json.loads(sys.stdin.read() or "{}"))


def _event(home: Path, args: argparse.Namespace) -> None:
    text = sys.stdin.read() if args.text == "-" else args.text
    payload = {"kind": args.kind, "agent": args.agent, "session": args.session, "cwd": args.cwd or os.getcwd(), "text": text}
    # Run from Claude Code's shell, a reported prompt is the agent's, not the person's.
    _deliver(home, get_adapter("generic"), payload, automated=bool(os.environ.get("CLAUDECODE")))


def _deliver(home: Path, adapter: AgentAdapter, payload: dict, automated: bool = False) -> None:
    event = adapter.parse(payload, clock.now())
    if event is None:
        return
    if (automated or adapter.automated(payload, os.environ)
            or (event.kind == PROMPT and _fired_before(home, adapter, payload, event.ts))):
        event = dataclasses.replace(event, automated=True)
        if event.kind == PROMPT:
            event = dataclasses.replace(event, kind=ACTIVITY, text="")
    out = adapter.render(Service(home).handle_full(event))
    if out:
        print(out)


def _fired_before(home: Path, adapter: AgentAdapter, payload: dict, now: float) -> bool:
    """Whether the agent's records show a schedule firing this prompt before; a busy cache counts as no."""
    try:
        with State(home, "fired").update(timeout=2) as cache:
            return adapter.fired_before(payload, cache, now)
    except StateBusy:
        return False
    except Exception as e:
        # A broken cache must never keep the prompt from being handled.
        ActionLog(home).add("error", message=f"fired cache: {type(e).__name__}: {e}")
        return False


def _from_person() -> bool:
    """A person at a terminal; Claude Code's shell (an agent's Bash, also `!` commands) and scripts count as the agent."""
    return not (os.environ.get("CLAUDECODE") or automated_env(os.environ))


def _run(home: Path, args: argparse.Namespace) -> int:
    svc = Service(home)
    if args.cmd == "status":
        st = svc.status()
        print(json.dumps(st, indent=2) if args.json else _format_status(st))
    elif args.cmd == "switch":
        print(svc.switch(tickets=args.tickets, project=args.project, task=args.task, cwd=os.getcwd(),
                         by_person=_from_person()))
    elif args.cmd == "stop":
        print(svc.stop(by_person=_from_person(), cwd=os.getcwd()))
    elif args.cmd == "log":
        scope = "today" if args.today else "folder" if args.folder or args.remote else "chat"
        print(svc.set_logging(args.state == "on", scope, args.folder, args.remote, cwd=os.getcwd(),
                              by_person=_from_person()))
    elif args.cmd == "map":
        print(svc.map_folder(args.project, args.folder, args.prefixes.split(","), args.default_task, args.remote))
    elif args.cmd == "projects":
        for p in svc.projects():
            print(f"{p.id}\t{p.name}" + ("\t(needs a task)" if p.requires_task else ""))
    elif args.cmd == "tasks":
        for t in svc.tasks(args.project, args.query):
            print(f"{t.id}\t{t.name}")
    elif args.cmd == "today":
        today = svc.today()
        print(f"Started by timelog on {today['date']}:")
        for label, minutes in today["minutes_started_by_timelog"].items():
            print(f"  {minutes // 60}h {minutes % 60:02d}m  {label}")
        for err in today["errors"]:
            print(f"  error: {err}")
    elif args.cmd == "auth":
        return _auth(home, svc, args.tracker, verify=not args.no_verify)
    elif args.cmd == "doctor":
        return _doctor(home, svc)
    return 0


def _format_status(st: dict) -> str:
    lines = [f"Timer: {st.get('timer') or st.get('timer_error')}"]
    if st.get("started_by_timelog"):
        lines.append(f"Started by timelog; stops in about {st.get('stops_in_minutes')} min without activity.")
    if st.get("waiting_for_tracker"):
        lines.append("Waiting for the tracker's app; the timer starts once it's ready.")
    if st.get("hands_off"):
        lines.append("Hands off: the timer was started or changed by hand. Name a ticket in a prompt or run "
                     "`timelog switch` to hand it back.")
    if st.get("paused"):
        lines.append("Paused: you stopped the timer, so prompts don't start it today. Run `timelog switch`, ask "
                     "the agent, or start it by hand.")
    w = st["working_on"]
    if w.get("folder"):
        lines.append(f"Working on: {w.get('ticket') or 'no ticket'} in {w['folder']} ({w.get('project') or 'unmapped'})")
    if w.get("pinned"):
        lines.append("Pinned by switch: " + ", ".join(
            f"{k} {v if isinstance(v, str) else ' + '.join(v)}" for k, v in w["pinned"].items()))
    if st["chats_not_logged"]:
        lines.append("Chats not logged: " + ", ".join(st["chats_not_logged"]))
    if st["personal"]:
        lines.append("Personal, never logged: " + ", ".join(st["personal"]))
    every = st["mappings"] + st["remotes"]
    lines.append("Mappings:" if every else "Mappings: none. Add one with `timelog map --project NAME`.")
    for m in every:
        prefixes = f" [{', '.join(m['ticket_prefixes'])}]" if m["ticket_prefixes"] else ""
        where = m["folder"] if "folder" in m else f"git remote {m['remote']}"
        lines.append(f"  {where} -> {m['project']}{prefixes}")
    return "\n".join(lines)


def _auth(home: Path, svc: Service, name: Optional[str], verify: bool) -> int:
    tracker = build_tracker(dict(svc.cfg, tracker=name or svc.cfg.get("tracker")), home)
    if not tracker.secret_prompt:
        raise TrackerError(f"{tracker.title} doesn't use a stored token.")
    secret = getpass.getpass(f"{tracker.secret_prompt} (input hidden): ") if sys.stdin.isatty() else sys.stdin.readline()
    print(tracker.save_secret(secret, verify=verify))
    return 0


def _doctor(home: Path, svc: Service) -> int:
    ok = True

    def line(good: bool, text: str) -> None:
        nonlocal ok
        ok = ok and good
        print(("ok  " if good else "!!  ") + text)

    line(sys.version_info >= (3, 9), f"Python {sys.version.split()[0]}")
    line((home / "config.json").exists(), f"config at {home / 'config.json'}")
    try:
        tracker = build_tracker(svc.cfg, home)
        line(True, f"tracker {tracker.name}")
        line(True, f"timer: {tracker.status().label}")
        known = {key for p in tracker.projects() for key in (p.name.lower(), p.id)}
        for m in config.mappings(svc.cfg):
            line(m.project.lower() in known or m.project in known, f"mapping {m.folder} -> {m.project}")
        for r in svc.cfg.get("remotes") or []:
            project = str(r["project"])
            line(project.lower() in known or project in known, f"remote rule {r['remote']} -> {project}")
        if not svc.cfg.get("mappings") and not svc.cfg.get("remotes"):
            line(False, "no folders mapped yet: `timelog map --project NAME` in a project folder")
        line(True, "can create tasks" if tracker.can_create_tasks() else f"optional: {tracker.create_task_help()}")
    except TrackerError as e:
        line(False, str(e))
    return 0 if ok else 1
