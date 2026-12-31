from __future__ import annotations

import os
import time
from contextlib import contextmanager
from dataclasses import asdict, replace
from datetime import datetime
from pathlib import Path
from typing import Callable, Dict, Iterable, Iterator, List, Optional, Tuple

from . import clock, config, rules
from .model import ACTIVITY, END, PROMPT, Event, Mapping, Project, Reply, Target, Task, TimerStatus, Work
from .store import ActionLog, State
from .trackers import NotRunning, Tracker, TrackerError, Unreachable, build_tracker

CACHE_SECONDS = 600
RECHECK_SECONDS = 60
SESSION_TTL = 24 * 3600
OFF_TTL = 30 * SESSION_TTL  # a chat the person said not to log stays that way when it is resumed days later
OPENING_SECONDS = 90  # how long an app timelog opened may take to get ready before the person is told
OPENING_STEP = 2
REOPEN_SECONDS = 3600  # closed again this soon after timelog opened it, the app stays closed
CALLER_SECONDS = 600  # the person may take a while to allow the call
REASONS = {
    "idle": "no activity for {idle} min",
    "unattended": "no prompt from you for {unattended} min",
    "done": "the agents finished {done} min ago",
}
HANDS_OFF = ("timelog: the timer is on something set by hand, so timelog leaves it alone until you name a ticket "
             "in a prompt or run `timelog switch`. If you stop it, it stays off today until you start it again.")
STOPPED = "you stopped the timer (or {tracker} did)"
CLOSED_AGAIN = "{tracker} was closed again after timelog opened it"
PAUSED = ("timelog: {why}, so timelog keeps it off today until you start it again: "
          "ask the agent to start the timer, run `timelog switch` in your own terminal, or start it in {tracker}.")
PAUSED_AGENT = ("timelog: the person stopped the timer, so no time is tracked and timelog won't start it today. Don't "
                "call `switch` for the work's tickets or project. Only if the person asks to start the timer, call "
                "`switch` with `resume: true`.")
PAUSED_REFUSAL = ("Not switching: the person stopped the timer, and it stays off today. Only if they asked to start "
                  "it, call the timelog `switch` tool with `resume: true`.")
# Prompts an agent scheduled are kept by key for as long as a recurring Claude Code task lives (seven days).
SCHEDULED_SECONDS = 8 * 24 * 3600
SCHEDULED_MAX = 50
AGENT_START_SECONDS = 120
HANDOVER = " The person's next prompt naming a ticket, or `timelog switch` in their own terminal, hands it over."
NOT_OWNED = ("Not stopping: the timer is stopped or was set by the person, and an agent only changes a timer timelog "
             "started." + HANDOVER)
NOT_STARTED = {
    "set": "Not switching: the running timer was set by the person, and an agent only changes a timer timelog started.",
    "late": (f"Not switching: the timer is stopped, and an agent starts it only within {AGENT_START_SECONDS // 60} "
             "minutes of the person's prompt in this folder."),
    "stopped": ("Not switching: the timer was stopped after the person's last prompt (timelog stopped it, or a "
                "start didn't take), and an agent never restarts it."),
}


NOT_LOGGED = ("Not {doing}: the person said not to log this chat's work, or marked its folder personal. Only if they ask "
              "to log it, call the timelog `set_logging` tool with `on: true`.")
SCOPES = ("chat", "folder", "today")
DESCRIPTION_MAX = 60
UNMAPPED_AGENT = (
    "timelog: {folder} isn't mapped to a {tracker} project, so no time is tracked for work in it. Call the timelog "
    "`projects` tool and read that repo's git remote and README. If one of those projects fits, ask the person once "
    "whether to track {folder} there, naming the project exactly as `projects` lists it; if none fits, drop it. If "
    "yes, call `map_folder` with `folder` set to {folder}, that project and the ticket prefixes used there; pass "
    "`remote: true` to cover every clone and worktree of that repo's owner. If they say no or that it's personal, call "
    "`set_logging` with `on: false`, `scope: \"folder\"` and that `folder`, so timelog never tracks it or asks again."
)
PERSONAL_WORK = (
    "timelog: files changed in {folder}, which the person marked personal, while this chat's time is logged. If the "
    "chat has moved to that personal work, call the timelog `set_logging` tool with `on: false`; if it was only in "
    "passing, do nothing."
)
ASK_PROJECT = (
    "timelog: the person has work in progress in more than one {tracker} project: {listing}. A {tracker} task "
    "belongs to one project, so before you continue, ask the person which project this time should go to, then "
    "call the timelog `switch` tool with only `project` set to their answer. The timer stays as it is until then."
)
DESCRIBE_ASK = (
    "timelog: the timer is on the shared {tracker} task '{key}', which covers the tickets in progress together. Call "
    f"the timelog `describe` tool once with a short description of that work ({DESCRIPTION_MAX} characters or less, "
    "without the ticket ids); it renames the task to '{key}: <description>'. {titles}"
)
NO_TASK_AGENT = (
    "timelog: {project} has no {tracker} task for {ticket}, so its time goes to the project itself. Call the timelog "
    "`create_task` tool with {ticket} and the ticket's title (from your Linear tools, or ask the person) so the "
    "time lands on the ticket."
)
NO_TICKET_AGENT = (
    "timelog: the timer is on {label}, not on a ticket. If you are working on tickets, call the timelog `switch` "
    "tool with all of them; several tickets share one {tracker} task, which timelog creates. For a single ticket "
    "with no task, call `create_task` with its Linear title first."
)
COMMENT_ASK = (
    "timelog: time tracking has moved off the tickets below. Post one short Linear comment (1-2 lines) on each, "
    "saying what was done on it and roughly the time spent, using your Linear tools. If you didn't work on a "
    "ticket, give only the time. Skip a ticket you have no Linear access for, and don't change any ticket's "
    "status.\n{lines}"
)
COMMENT_DAYS = 7
WHERE_TIME_GOES = (
    "timelog: this prompt's time goes to {label}. If the work belongs to another ticket, or to another project "
    "whose files you don't change (timelog follows the mapped repos you change), call the timelog `switch` tool "
    "yourself; if you can't tell where it belongs, ask the person where to log the time."
)
_TICKET_KEYS = ("ticket", "tickets", "ticket_from")
# Where changes counted: the repo or mapped folder each is in, with its mapping if any.
Found = List[Tuple[str, Optional[Mapping]]]


def _takes(mapping: Mapping, tickets: List[str]) -> bool:
    """Whether every ticket has one of the mapping's ticket prefixes."""
    return bool(mapping.ticket_prefixes) and all(t.split("-", 1)[0] in mapping.ticket_prefixes for t in tickets)


def _starts_with_ticket(name: str, ticket: str) -> bool:
    """Whether a task is the ticket's own: named after it, and not a shared task such as 'UI-1 + UI-2'."""
    n = name.strip().lstrip("[(").upper()
    if not n.startswith(ticket) or (len(n) > len(ticket) and n[len(ticket)].isalnum()):
        return False
    return not n[len(ticket):].lstrip().startswith("+")


def _ticket_order(ticket: str) -> Tuple[str, int]:
    prefix, _, number = ticket.partition("-")
    return prefix, int(number) if number.isdigit() else 0


def set_key(tickets) -> str:
    """The shared task's name for tickets worked on together, e.g. 'UI-2750 + UI-2751'."""
    return " + ".join(sorted(set(tickets), key=_ticket_order))


def _pinned_tickets(pin: dict) -> List[str]:
    """The ticket or set of tickets a switch pinned; none for a pinned project or task."""
    return list(pin.get("tickets") or ([pin["ticket"]] if pin.get("ticket") else []))


def _by_project(pairs: Iterable[Tuple[str, List[str]]]) -> Dict[str, Tuple[str, List[str]]]:
    """Tickets grouped by project, keyed by the lowercased project name."""
    found: Dict[str, Tuple[str, set]] = {}
    for project, tickets in pairs:
        found.setdefault(project.lower(), (project, set()))[1].update(tickets or [])
    return {p: (name, sorted(t, key=_ticket_order)) for p, (name, t) in found.items()}


def _session_tickets(s: dict) -> List[str]:
    """The tickets a session works on: its pinned ticket or set, else all those its last ticket-naming prompt
    named."""
    return _pinned_tickets(s.get("pin") or {}) or list(s.get("tickets") or ([s["ticket"]] if s.get("ticket") else []))


def _ticket_ids(items, prefixes: List[str]) -> Tuple[List[str], Optional[str]]:
    """The ticket id each item starts with (a title may follow it), without repeats; or why an item is refused.
    A title may mention ids outside the configured prefixes, such as GPT-4."""
    out: List[str] = []
    for item in items:
        if not (item or "").strip():
            continue
        ticket, rest = rules.leading_ticket(item)
        if ticket is None:
            return [], f"'{item.strip()}' doesn't start with a ticket id."
        if rules.tickets_in(rest, prefixes) if prefixes else rules.names_a_ticket(rest):
            return [], (f"'{item.strip()}' names more than one ticket. Pass several tickets as a list: `tickets` in "
                        "the tool, or separate arguments to `timelog switch`.")
        if ticket not in out:
            out.append(ticket)
    return out, None


def _names_set(name: str, key: str) -> bool:
    n = name.strip().upper()
    return n == key or n.startswith(key + ":")


def _duration(minutes: float) -> str:
    m = max(5, int(round(minutes / 5.0)) * 5)
    return f"about {m} min" if m < 60 else f"about {m // 60}h" + (f" {m % 60:02d}m" if m % 60 else "")


class Service:
    """Applies the timelog rules to events and person or agent requests, and drives the tracker."""

    def __init__(
        self,
        home: Path,
        tracker: Optional[Tracker] = None,
        now: Callable[[], float] = clock.now,
        spawn_watchdog: Optional[Callable[[], None]] = None,
        notify: Optional[Callable[[str], None]] = None,
    ):
        self.home = home
        self.cfg = config.load(home)
        self.now = now
        self._tracker = tracker
        self.state = State(home)
        # Apart from the main state, so a prompt hook waiting on the tracker can't make a scheduling event lose it.
        self.scheduled = State(home, "scheduled")
        self.log = ActionLog(home, now)
        self.spawn_watchdog = spawn_watchdog or self._spawn_watchdog
        self.notify = notify
        self._caller: Optional[str] = None  # the session a set_logging call is about, when that is known
        self._unreached: Optional[Unreachable] = None  # why pointing the timer failed, when trying again may work
        self._need_task: Optional[Tuple[Project, str]] = None
        self._handing = False  # a hand-over to another project waits on the shared task being created
        self._quiet = False
        self._stopping = False  # inside timelog's own stop, which a timer found already off doesn't make the person's
        self._work_until: Optional[float] = None  # the last activity before the event being handled
        self._for_agent: List[str] = []  # instructions found while pointing the timer, for the prompting agent

    @property
    def tracker(self) -> Tracker:
        if self._tracker is None:
            self._tracker = build_tracker(self.cfg, self.home)
        return self._tracker

    def _spawn_watchdog(self) -> None:
        from . import watchdog

        watchdog.ensure_running(self.home)

    # Events from agents

    def handle(self, ev: Event) -> List[str]:
        return self.handle_full(ev).person

    def handle_full(self, ev: Event) -> Reply:
        """Apply one agent event; the reply holds what to show the person and what to tell that agent."""
        self._for_agent = []
        ev = self._mark_scheduled(ev)
        # Resolved before taking the lock, since a repo's top level or a remote rule can mean running git.
        found = self._worked_folder(ev.touched)
        try:
            return self._run(lambda st: self._handle(st, ev, found), lambda st: self._refocus(st, ev))
        finally:
            self._work_until = None

    def _mark_scheduled(self, ev: Event) -> Event:
        """Note the key of a prompt an agent scheduled in a folder; when Claude Code later sends it there, it is the
        agent's activity."""
        now = self.now()
        if ev.scheduled:
            with self.scheduled.update() as kept:
                fresh = sorted(((k, at) for k, at in kept.items() if now - at < SCHEDULED_SECONDS), key=lambda x: x[1])
                kept.clear()
                kept.update(fresh[-(SCHEDULED_MAX - 1):])
                kept[f"{self._area(ev.cwd)}|{ev.scheduled}"] = ev.ts
        elif ev.kind == PROMPT:
            at = self.scheduled.read().get(f"{self._area(ev.cwd)}|{rules.prompt_key(ev.text)}")
            if isinstance(at, (int, float)) and now - at < SCHEDULED_SECONDS:
                return replace(ev, kind=ACTIVITY, text="", automated=True)
        return ev

    def _refocus(self, st: dict, ev: Event) -> Reply:
        """Point the timer again once a shared task the event asked for exists."""
        if ev.kind != PROMPT:
            self._follow(st)
            return Reply()
        s = (st.get("sessions") or {}).get(ev.key) or {}
        where = self._work_folder(s, default=ev.cwd)
        mapping = config.find_mapping(self.cfg, where)
        pin = s.get("pin") or {}
        named = bool(mapping and rules.tickets_in(ev.text, mapping.ticket_prefixes))
        # Only a pinned set can need a shared task; a single pinned ticket or task never waits on one.
        if not pin.get("tickets") and (mapping is None or pin):
            return Reply()
        reply = self._point_prompt(st, s, mapping, take_over=named)
        reply.agent += self._time_notice(st, s, mapping, self._area(where), named)
        reply.agent += self._describe_ask(st, s) + self._for_agent
        self._for_agent = []
        return reply

    def _run(self, first: Callable[[dict], Reply], then: Callable[[dict], Reply]) -> Reply:
        """Run first under the state lock; a shared task it needs is created outside the lock, then `then` runs."""
        self._need_task = None
        self._handing = False
        with self.state.update() as st:
            reply = first(st)
        need, self._need_task = self._need_task, None
        if need is None:
            return reply
        project, key = need
        try:
            task: Optional[Task] = self.tracker.create_task(project.id, key)
        except TrackerError as e:
            task, error = None, str(e)
        with self.state.update() as st:
            shared = self._shared(st)
            if task is None:
                shared[key] = {"day": self._day(), "failed": True, "error": error}
                self.log.add("error", message=f"creating '{key}' in {project.name}: {error}")
            else:
                # Kept for the day, in case the tracker's task list doesn't show the new task yet.
                shared[key] = {"day": self._day(), "project_id": project.id, "task": asdict(task)}
                self.log.add("create_task", project=project.name, task=task.name)
            try:
                reply.add(then(st))
            except TrackerError as e:
                self.log.add("error", message=str(e))
        self._need_task = None
        return reply

    def _handle(self, st: dict, ev: Event, found: Found) -> Reply:
        sessions = st.setdefault("sessions", {})
        for key in [k for k, s in sessions.items()
                    if ev.ts - s.get("last_activity", 0) > (OFF_TTL if s.get("off") else SESSION_TTL)]:
            del sessions[key]
        s = sessions.setdefault(ev.key, {})
        if s.get("ended") and ev.kind == ACTIVITY:
            return Reply()
        s["cwd"] = ev.cwd
        # Async hooks can land after a later event: a session's activity never moves back.
        s["last_activity"] = max(s.get("last_activity") or 0, ev.ts)
        self._work_until = st.get("last_activity")
        st["last_activity"] = max(st.get("last_activity") or 0, ev.ts)
        if ev.kind == END:
            s["ended"] = True
            if ev.continues:
                return Reply()
            if not any(not x.get("ended") for x in sessions.values()):
                reason = "all agent sessions closed"
            else:
                owned = st.get("owned")
                last = owned is not None and self._in_project(s, owned.get("project")) and all(
                    x.get("ended") for x in self._sessions_in(st, owned.get("project")))
                if not last:
                    self._repoint(st)
                    return Reply()
                with self._own_stop():
                    if self._hand_over(st):
                        return Reply()
                reason = f"its last {owned['project']} session closed"
            self._count_stop(st)
            return Reply(self._stop_owned(st, reason, seen=False))
        s.pop("ended", None)
        if ev.kind == ACTIVITY:
            if ev.asking:
                st["caller"] = {"session": ev.key, "at": ev.ts}
            if self._watched(st):
                self.spawn_watchdog()
            if ev.turn_end and not ev.automated:
                due = self._comments_due(st, s)
                if due:
                    # The agent goes on to post them, so it isn't waiting for the person yet.
                    return Reply([f"timelog: asking the agent for a short Linear comment on {', '.join(due)}."],
                                 block=COMMENT_ASK.format(lines="\n".join(due.values())))
            if ev.waiting:
                # A fresh session's async event can land after the prompt that followed it.
                if ev.ts >= (s.get("last_prompt") or 0):
                    s["waiting_since"] = ev.ts
            elif ev.ts > (s.get("waiting_since") or 0):
                s.pop("waiting_since", None)
            self._note_work(s, ev, found)
            return Reply()
        reply = Reply(self._failed_stop(st))
        reply.add(self._on_prompt(st, s, ev))
        s["stops_seen"] = st.get("stops") or 0
        return reply

    def _failed_stop(self, st: dict, status: Optional[TimerStatus] = None) -> List[str]:
        """Report, once, a stop nobody saw fail, if timelog's timer is still running."""
        owned = st.get("owned") or {}
        if not (owned.get("stop_failed") or (owned.get("previous") or {}).get("stop_failed")):
            return []
        try:
            self._reconcile(st, status if status is not None else self._status(st))
        except TrackerError:
            pass
        owned = st.get("owned") or {}
        error = owned.pop("stop_failed", None)
        if not error:
            return []
        # Still unconfirmed when the status can't be read: either it or the timer before it may be running.
        label = "the timer" if owned.get("pending") else owned["label"]
        return [f"timelog: couldn't stop {label} while you were away ({error}), so it may have kept logging time."]

    def _on_prompt(self, st: dict, s: dict, ev: Event) -> Reply:
        last_person = st.get("last_person")
        s["last_prompt"] = ev.ts
        s.pop("waiting_since", None)
        home = config.find_mapping(self.cfg, ev.cwd)
        own = home.folder if home else config.normalize(ev.cwd)
        if s.get("area") != own:
            self._forget_work(s)
            s["area"] = own
        if s.get("off"):
            return Reply()
        st["last_person"] = ev.ts
        st["focus"] = ev.key
        s["home_project"] = home.project if home else None
        pin = s.get("pin")
        mapping = home if pin else self._pick_project(s, ev.text, home)
        where = self._work_folder(s, default=ev.cwd)
        area = self._area(where)
        elsewhere = s.pop("unmapped_work", None)
        asks = self._ask_to_map(st, elsewhere)
        if mapping is None and not (pin and pin.get("project")):
            # Work here is untracked, and the timer stays with its own project's sessions.
            if st.get("owned") or st.get("hands_off"):
                try:
                    self._settle(st)
                except TrackerError:
                    pass
            reply = Reply()
            if config.is_personal(self.cfg, ev.cwd):
                return Reply(agent=asks)
            if not s.get("unmapped_noticed"):
                s["unmapped_noticed"] = True
                reply.person.append(
                    "timelog: this folder isn't mapped to a project, so nothing is tracked here. "
                    "Ask the agent to map it, or run `timelog map --project NAME`."
                )
            reply.agent += self._ask_to_map(st, area) + asks
            return reply
        asks += self._personal_work(s, elsewhere)
        found = rules.tickets_in(ev.text, mapping.ticket_prefixes if mapping else ())
        if found:
            current = _session_tickets(s)
            s["ticket"] = rules.choose_ticket(s.get("ticket"), found)
            s["tickets"] = found if len(found) > 1 or found[0] not in current else current
            s["ticket_from"] = "prompt"
            held = _pinned_tickets(pin or {})
            if pin and set(found) != set(held) and not (len(found) == 1 and found[0] in held):
                # Naming exactly the pinned ticket or set, or one ticket of the set, keeps the pin.
                pin = s["pin"] = None
        elif mapping and s.get("ticket_from") not in ("prompt", "explicit"):
            s["ticket"] = rules.ticket_from_branch(where, mapping.ticket_prefixes)
            s["tickets"] = [s["ticket"]] if s["ticket"] else None
            s["ticket_from"] = "branch" if s["ticket"] else None
        if self._paused(st):
            try:
                # A timer the person started by hand since ends the pause.
                self._settle(st)
            except TrackerError:
                pass
        if not pin:
            s["project"] = mapping.project
        reply = Reply() if self._paused(st) else self._point_prompt(st, s, mapping, take_over=bool(found))
        if self._paused(st):
            # Also when this prompt found the stop: the timer stays off, and the person and agent are told so.
            reply.add(self._pause_notice(st, ev.key, last_person))
        mine = _session_tickets(s)
        if mine:
            s["seen"] = ([t for t in s.get("seen") or [] if t not in mine] + mine)[-20:]
        if self._need_task is None:
            # Else it is said once the shared task this prompt needs exists and the timer is on it.
            reply.agent += self._time_notice(st, s, mapping, area, bool(found))
        reply.agent += self._describe_ask(st, s) + self._for_agent + asks
        self._for_agent = []
        due = self._comments_due(st, s)
        if due:
            reply.agent.append(COMMENT_ASK.format(lines="\n".join(due.values())))
        return reply

    def _point_prompt(self, st: dict, s: dict, mapping: Optional[Mapping], take_over: bool) -> Reply:
        """Point the timer for a prompt in session s, at its pin or its project's tickets, unless the person's
        choice of project holds it."""
        where = (self._pinned_where(s) if s.get("pin") else None) or mapping
        if where is None:
            return Reply()
        held = self._held_for_choice(st, where.project)
        if held is not None:
            return held
        self._unreached = None
        if s.get("pin"):
            reply = Reply(self._point_pinned(st, s, where, take_over=take_over)[0])
        else:
            reply = self._point_focus(st, s, where, take_over)
        if self._unreached is None:
            return reply
        st["wanted"] = {"session": st["focus"], "since": self.now()}
        if isinstance(self._unreached, NotRunning):
            reply = Reply(self._open_app(st))
        self.spawn_watchdog()
        return reply

    def _point_focus(self, st: dict, s: dict, mapping: Mapping, take_over: bool) -> Reply:
        """Point the timer at the tickets in progress in the focus session's project."""
        tickets = self._tickets_of(self._in_progress(st), mapping.project)
        return Reply(self._point_tickets(st, mapping, tickets, s.get("ticket"), take_over=take_over)[0])

    def _held_for_choice(self, st: dict, project: str) -> Optional[Reply]:
        """The reply that holds the timer while the person chooses, or has chosen, another project to get the time,
        an answer holding while a timer runs; None when this prompt may move it to project."""
        live = self._live_work(st)
        here = project.lower()
        if not set(live) - {here}:
            st.pop("choice", None)
            st.pop("choice_pending", None)
            return None
        if (st.get("choice") or {}).get("project", "").lower() == here:
            return None
        try:
            # Settle stops made before this prompt: an answer holds only while a timer runs, and may start one.
            running = self._settle(st).tracking
        except TrackerError:
            running = True
        if self._paused(st):
            return Reply()
        if running and self._chosen_elsewhere(st, here, live):
            return Reply()
        st.pop("choice", None)
        return self._ask_project(st, live, project)

    @staticmethod
    def _chosen_elsewhere(st: dict, project: str, live: Dict[str, Tuple[str, List[str]]]) -> bool:
        """Whether the person gave the time to another project that still has live work."""
        chosen = (st.get("choice") or {}).get("project", "").lower()
        return chosen != project.lower() and chosen in live

    @staticmethod
    def _answer(st: dict, project: str) -> None:
        """Record the person's choice of the project that gets the time, settling any open question."""
        st["choice"] = {"project": project}
        st.pop("choice_pending", None)

    def _point_pinned(self, st: dict, s: dict, where: Mapping, take_over: bool = False, must_own: bool = False,
                      starter: Optional[dict] = None) -> Tuple[List[str], Optional[Target]]:
        """Point the timer at what a switch pinned to session s: a ticket, a set of tickets, or a project and task."""
        pin = s["pin"]
        s["project"] = where.project
        kw = dict(take_over=take_over, must_own=must_own, starter=starter)
        if pin.get("tickets"):
            return self._point_tickets(st, where, pin["tickets"], s.get("ticket"), **kw)
        return self._point_at(st, where, pin.get("ticket"), pin.get("task"), errors_once=True, **kw)

    def _pinned_where(self, s: dict) -> Optional[Mapping]:
        """The mapping session s's pin points the timer through: its folder's, its project's, or the session's."""
        pin, area = s["pin"], self._home_folder(s)
        if pin.get("folder"):
            return config.find_mapping(self.cfg, pin["folder"]) or Mapping(area, pin["project"])
        return Mapping(area, pin["project"]) if pin.get("project") else config.find_mapping(self.cfg, area)

    def _no_ticket_ask(self, st: dict, s: dict, mapping: Mapping, area: str) -> List[str]:
        """Ask the agent, once per session and folder, to name its tickets when its time goes to no ticket."""
        owned = st.get("owned") or {}
        asked = s.get("no_ticket_asked") or []
        if (not owned or owned.get("pending") or owned.get("tickets") or area in asked
                or (owned.get("project") or "").lower() != mapping.project.lower()):
            return []
        s["no_ticket_asked"] = (asked + [area])[-20:]
        return [NO_TICKET_AGENT.format(label=owned["label"], tracker=self._title())]

    def _time_notice(self, st: dict, s: dict, mapping: Optional[Mapping], area: str, named: bool) -> List[str]:
        """Tell the prompting agent where the time goes: ask for its tickets when it has none and the timer is on no
        ticket, else name the timer, unless the prompt named tickets itself."""
        if mapping is not None and not s.get("pin") and not _session_tickets(s):
            asked = self._no_ticket_ask(st, s, mapping, area)
            if asked:
                return asked
        return [] if named else self._where_time_goes(st)

    def _where_time_goes(self, st: dict) -> List[str]:
        """Tell the agent where the prompt's time goes, unless the person is choosing, or has chosen, which of two
        projects gets the time."""
        owned = st.get("owned") or {}
        if not owned or owned.get("pending") or st.get("choice") or st.get("choice_pending"):
            return []
        return [WHERE_TIME_GOES.format(label=owned["label"])]

    def _ask_project(self, st: dict, groups: Dict[str, Tuple[str, List[str]]], name: str) -> Reply:
        everything = dict(groups)
        everything.setdefault(name.lower(), (name, []))
        projects = sorted(everything)
        if (st.get("choice_pending") or {}).get("projects") == projects:
            return Reply()
        st["choice_pending"] = {"projects": projects}
        listing = "; ".join(f"{everything[p][0]} ({', '.join(everything[p][1]) or 'no ticket'})" for p in projects)
        return Reply(
            [f"timelog: work is in progress in {listing}. The agent will ask which project gets the time; "
             "the timer stays as it is until you answer."],
            [ASK_PROJECT.format(tracker=self._title(), listing=listing)],
        )

    @staticmethod
    def _tickets_of(groups: Dict[str, Tuple[str, List[str]]], project: str) -> List[str]:
        return groups.get(project.lower(), ("", []))[1]

    def _live_mapping(self, st: dict, project: str) -> Optional[Mapping]:
        """The mapping of an open session working on tickets in project, pinned to them or not. Sessions pinned to a
        project or task don't count."""
        for x in (st.get("sessions") or {}).values():
            pin = x.get("pin") or {}
            if x.get("ended") or pin.get("project") or pin.get("task") or not self._in_project(x, project):
                continue
            m = config.find_mapping(self.cfg, self._work_folder(x, project))
            if m is not None and m.project.lower() == project.lower():
                return m
        return None

    def _active_in(self, st: dict, project: str) -> bool:
        """Whether an open session in project was active within idle_minutes."""
        return any(self._in_project(x, project) for x in self._open_sessions(st))

    def _open_sessions(self, st: dict, live: bool = False) -> List[dict]:
        """Open sessions active within idle_minutes; with live, only those whose agent hasn't finished."""
        now, idle = self.now(), self._minutes("idle_minutes")
        return [s for s in (st.get("sessions") or {}).values()
                if not s.get("ended") and now - (s.get("last_activity") or 0) < idle
                and not (live and self._finished(s, now))]

    def _in_progress(self, st: dict, live: bool = False) -> Dict[str, Tuple[str, List[str]]]:
        """Tickets in progress by project (lowercased): open sessions naming a ticket, active within idle_minutes,
        and with live, whose agent hasn't finished. Sessions pinned to an explicit project or task don't count."""
        pairs = ((p, self._tickets_for(s, p)) for s in self._open_sessions(st, live)
                 if not ((s.get("pin") or {}).get("project") or (s.get("pin") or {}).get("task"))
                 for p in self._projects_of(s, with_current=True))
        return _by_project((p, tickets) for p, tickets in pairs if tickets)

    def _live_sessions(self, st: dict) -> List[Tuple[str, dict]]:
        """Sessions with live work, once for each project they have it in: open, active within idle_minutes, an
        agent that hasn't finished, and a prompt from the person within unattended_minutes."""
        now, unattended = self.now(), self._minutes("unattended_minutes")
        return [(p, s) for s in self._open_sessions(st, live=True)
                if now - (s.get("last_prompt") or 0) < unattended for p in self._projects_of(s)]

    def _live_work(self, st: dict) -> Dict[str, Tuple[str, List[str]]]:
        """Live work by project (lowercased), with its tickets; a pinned session counts with its pinned tickets
        only."""
        return _by_project((p, self._tickets_for(s, p, set_aside=True)) for p, s in self._live_sessions(st))

    def _lead(self, st: dict, project: str) -> Optional[dict]:
        """The session with live work in project that the person prompted last."""
        mine = [s for p, s in self._live_sessions(st) if p.lower() == project.lower()]
        return max(mine, key=lambda s: s.get("last_prompt") or 0, default=None)

    def _finished(self, s: dict, now: float) -> bool:
        """Whether a session's agent has waited done_minutes for the person: the done stop counts that work as
        over."""
        done = self._minutes("done_minutes")
        return done > 0 and bool(s.get("waiting_since")) and now - (s.get("last_activity") or 0) >= done

    def _hand_over(self, st: dict) -> bool:
        """As the work on timelog's timer ends, move the timer to the one other project whose agents still work on
        tickets, unless that work is due to stop as well. True if the timer moved, or will once its shared task
        exists."""
        owned = st.get("owned")
        if not owned or owned.get("pending"):
            return False
        mine = (owned.get("project") or "").lower()
        others = [v for p, v in self._in_progress(st, live=True).items() if p != mine]
        if len(others) != 1:
            return False
        name, tickets = others[0]
        mapping = self._live_mapping(st, name)
        if mapping is None or rules.stop_due(self._work(st, {"project": name}), self.cfg, self.now())[0]:
            return False
        self._quiet = True
        try:
            self._point_tickets(st, mapping, tickets, None, must_own=True)
        finally:
            self._quiet = False
        self._handing = self._need_task is not None
        moved = self._handing or (st.get("owned") or owned) is not owned
        if moved:
            st.pop("choice", None)
            st.pop("choice_pending", None)
        return moved

    def _follow(self, st: dict) -> None:
        """After a shared task was created outside the lock, finish the hand-over or repoint that needed it."""
        if self._handing:
            self._hand_over(st)
        else:
            self._repoint(st)

    def _point_tickets(self, st: dict, mapping: Mapping, tickets: List[str], focus_ticket: Optional[str],
                       take_over: bool = False, must_own: bool = False,
                       starter: Optional[dict] = None) -> Tuple[List[str], Optional[Target]]:
        """Point at one ticket's task, or at the shared task of two or more; a missing shared task is created
        by _run outside the lock, and if it can't be, the focus ticket is tracked alone."""
        kw = dict(take_over=take_over, must_own=must_own, starter=starter, errors_once=True)
        if len(tickets) < 2:
            ticket = tickets[0] if tickets else focus_ticket
            return self._point_at(st, mapping, ticket, **kw)
        key = set_key(tickets)
        shared = self._shared(st)
        entry = shared.get(key) or {}
        try:
            project = self._project(st, mapping.project)
            task = self._find_task(st, project, lambda t: _names_set(t.name, key))
        except TrackerError as e:
            return self._error(st, e, once=True), None
        if task is None and entry.get("project_id") == project.id:
            task = Task(**entry["task"])
        if task is not None:
            target = Target(project.id, task.id, f"{project.name} / {task.name}")
            return self._point_at(st, mapping, None, target=target, tickets=tickets, key=key, **kw)
        if must_own:
            # An agent that may not move the timer must not create a task for it either.
            try:
                refusal = self._not_started(st, self._settle(st), starter)
            except TrackerError as e:
                return self._error(st, e, once=True), None
            if refusal:
                return [refusal], None
        if entry.get("creating"):
            return [], None  # another hook is creating it, and points the timer once it exists
        can_create = self.tracker.can_create_tasks()
        if can_create and not entry.get("failed"):
            try:
                # A stop by hand since the last read pauses timelog, and then no task is made for it.
                self._settle(st)
            except TrackerError as e:
                return self._error(st, e, once=True), None
            if self._paused(st):
                return [PAUSED_REFUSAL] if must_own else [], None
            shared[key] = {"day": self._day(), "creating": self.now()}
            self._need_task = (project, key)
            return [], None
        alone = focus_ticket if focus_ticket in tickets else tickets[0]
        if can_create:
            reason = (entry.get("error") or "Creating their shared task failed").rstrip(".")
            note = f"timelog: {key} are in progress together, but their shared task isn't ready. {reason}. Tracking {alone} alone."
        else:
            note = (f"timelog: {key} are in progress together and need a shared task. "
                    f"{self.tracker.create_task_help()} Tracking {alone} alone meanwhile.")
        notes = self._once(st, f"noshared:{key}", note)
        msgs, target = self._point_at(st, mapping, alone, **kw)
        return notes + msgs, target

    def _repoint(self, st: dict) -> None:
        """Follow the tickets in progress for timelog's own timer when a session ends or goes idle. Nobody sees
        the outcome, so errors only go to the log and once-a-day notices stay unused for the person."""
        owned = st.get("owned")
        if not owned or owned.get("pending") or not owned.get("project"):
            return
        focus = (st.get("sessions") or {}).get(st.get("focus") or "") or {}
        pin = focus.get("pin")
        if pin:
            # A pinned set whose shared task was being created moves the timer once the task exists, unless that
            # work has ended since and the timer went to other work.
            want = sorted(pin.get("tickets") or [], key=_ticket_order)
            over = rules.stop_due(self._work(st, {"project": self._project_of(focus)}), self.cfg, self.now())[0]
            if len(want) > 1 and not over and want not in (sorted(owned.get("tickets") or [], key=_ticket_order),
                                                           owned.get("tried")):
                where = self._pinned_where(focus)
                if where is None or self._chosen_elsewhere(st, where.project, self._live_work(st)):
                    return
                self._quiet = True
                try:
                    self._point_pinned(st, focus, where, take_over=False)
                finally:
                    self._quiet = False
                in_flight = (self._shared(st).get(set_key(want)) or {}).get("creating")
                if self._need_task is None and not in_flight and st.get("owned"):
                    st["owned"]["tried"] = want
            return
        groups = self._in_progress(st)
        project = owned["project"]
        tickets = self._tickets_of(groups, project)
        if not tickets and len(groups) == 1 and not self._active_in(st, project):
            # Nobody works in the timer's project any more and one other project has tickets: the choice is over.
            st.pop("choice", None)
            st.pop("choice_pending", None)
            project, tickets = next(iter(groups.values()))
        # "tried": a set the timer can't cover (no token, a failed create) isn't retried on every tick.
        if not tickets or tickets in (sorted(owned.get("tickets") or [], key=_ticket_order), owned.get("tried")):
            return
        mapping = self._live_mapping(st, project)
        if mapping is None:
            return
        self._quiet = True
        try:
            self._point_tickets(st, mapping, tickets, focus.get("ticket"), must_own=True)
        finally:
            self._quiet = False
        if self._need_task is None and st.get("owned"):
            st["owned"]["tried"] = tickets

    def _describe_ask(self, st: dict, s: dict) -> List[str]:
        """Ask an agent in the timer's project, once, to describe the shared task while it has only ticket ids."""
        owned = st.get("owned") or {}
        key = owned.get("key")
        if (not key or owned.get("pending") or (s.get("project") or "").lower() != (owned.get("project") or "").lower()
                or not owned["label"].upper().endswith(" / " + key) or not self.tracker.can_create_tasks()):
            return []
        cached = ((st.get("cache") or {}).get("tasks", {}).get(owned["project_id"]) or {}).get("items") or []
        own = [t["name"] for k in owned.get("tickets") or [] for t in cached if _starts_with_ticket(t["name"], k)]
        titles = ("The tickets' own tasks: " + "; ".join(f"'{n}'" for n in own) + "." if own
                  else "Get the tickets' titles from your Linear tools.")
        return self._once(st, f"describe:{owned.get('task_id')}",
                          DESCRIBE_ASK.format(tracker=self._title(), key=key, titles=titles))

    def _comments_due(self, st: dict, s: dict) -> Dict[str, str]:
        """Due comments this session's agent should post: tickets it worked on, in any project, or any ticket in its
        project whose sessions are all gone. Each is handed out once, and not while the timer covers it again."""
        due = st.get("comments_due") or {}
        if not due or s.get("off"):
            return {}
        here = (s.get("project") or "").lower()
        alive = [x for x in (st.get("sessions") or {}).values() if not x.get("ended")]
        covered = set((st.get("owned") or {}).get("tickets") or [])
        mine = sorted(
            (t for t, e in due.items()
             if t not in covered and (t in (s.get("seen") or []) or (
                 here and (e.get("project") or "").lower() == here
                 and not any(t in (x.get("seen") or []) for x in alive)))),
            key=_ticket_order,
        )
        lines = {}
        for t in mine:
            e = due.pop(t)
            shared = f", shared with {', '.join(e['shared'])}" if e.get("shared") else ""
            lines[t] = f"- {t}: {_duration(e['minutes'])}{shared}"
        return lines

    def _left(self, st: dict, old: Optional[dict], staying: List[str], until: Optional[float] = None) -> None:
        """Count the time a finished target covered (up to until, default now) toward each of its tickets; tickets
        the timer no longer covers get a due Linear comment once they add up to comment_minutes."""
        limit = float(self.cfg.get("comment_minutes") or 0)
        if not old or not old.get("tickets") or limit <= 0:
            return
        end = self.now() if until is None else until
        minutes = max(0.0, end - old.get("since", end)) / 60
        totals = st.setdefault("ticket_time", {})
        for t in old["tickets"]:
            e = totals.setdefault(t, {"minutes": 0.0, "shared": [], "project": old.get("project")})
            e["minutes"] += minutes
            e["shared"] = sorted(set(e["shared"]) | (set(old["tickets"]) - {t}), key=_ticket_order)
        now = self.now()
        # A comment nobody came back for within a week is dropped.
        due_all = st["comments_due"] = {t: e for t, e in (st.get("comments_due") or {}).items()
                                        if now - e.get("at", now) < COMMENT_DAYS * 86400}
        for t in [t for t in totals if t not in staying]:
            e = totals.pop(t)
            if e["minutes"] < limit:
                continue
            due = due_all.setdefault(t, {"minutes": 0.0, "shared": [], "project": e["project"]})
            due.update(minutes=due["minutes"] + e["minutes"], at=now,
                       shared=sorted(set(due["shared"]) | set(e["shared"]), key=_ticket_order))

    # Requests from the person (CLI) or the agent (MCP)

    def switch(self, ticket: Optional[str] = None, project: Optional[str] = None, task: Optional[str] = None,
               cwd: Optional[str] = None, by_person: bool = False, tickets: Optional[List[str]] = None,
               resume: bool = False) -> str:
        """Point the timer at a ticket, at the shared task of several, or at a project and task, and pin it to the
        session the person works in.

        A project alone answers timelog's open question of which project gets the time, without pinning.
        """
        prefixes = [p for m in self.cfg.get("mappings") or [] for p in m.get("ticket_prefixes") or []]
        named, refused = _ticket_ids([ticket, *(tickets or [])], prefixes)
        if refused:
            return refused
        if len(named) > 1 and task:
            return "Pass several tickets or a task, not both."
        self._open_for_switch(cwd or os.getcwd(), by_person, resume)
        with self.state.update() as st:
            if by_person or resume:
                try:
                    # Read the timer first, so a stop made by hand is lifted here rather than refused in _point_at;
                    # a resume lifts the pause even if the switch then fails, since the person asked to start it.
                    self._settle(st)
                except TrackerError:
                    pass
            here = cwd or os.getcwd()
            acting = (st.get("sessions") or {}).get(self._acting_session(st, here, by_person) or "") or {}
            if self._paused(st) or acting.get("off"):
                if not by_person:
                    refused = PAUSED_REFUSAL if self._paused(st) else NOT_LOGGED.format(doing="switching")
                    refusal = self._agent_refusal(st, here, "switching", asked=True) if resume else refused
                    if refusal:
                        return refusal
                st.pop("paused", None)
                acting.pop("off", None)
        explicit = bool(named or project or task)
        if project and not named and not task:
            answer = self.choose(project, cwd, by_person)
            if answer is not None:
                return answer
        aim: dict = {}

        def pin(st: dict, focus: dict, where: str, mapping: Mapping) -> None:
            elsewhere = self._home_folder(focus) != self._area(where)
            focus["worked"] = None
            focus["pin"] = {"ticket": named[0] if len(named) == 1 else None,
                            "project": mapping.project if project or elsewhere else None,
                            "task": task, "folder": mapping.folder if elsewhere and not project else None}
            if len(named) > 1:
                focus["pin"]["tickets"] = list(named)
            if named:
                focus.update(ticket=named[0], tickets=list(named), ticket_from="explicit")
            if st.get("choice"):
                self._answer(st, mapping.project)

        def first(st: dict) -> Reply:
            now = self.now()
            where = cwd or os.getcwd()
            key = self._acting_session(st, where, by_person) or ""
            focus = (st.get("sessions") or {}).get(key)
            if by_person:
                st["last_person"] = now
                if focus and not project and config.find_mapping(self.cfg, where) is None:
                    where = self._work_folder(focus)
            else:
                refusal = self._agent_refusal(st, where, "switching", asked=resume)
                if refusal:
                    return Reply([refusal])
                if named and not project:
                    where = self._request_folder(st, where, lambda m: _takes(m, named))
            st["last_activity"] = max(st.get("last_activity") or 0, now)
            # The tickets to track: those named, else the working session's pinned or prompted ones.
            chosen, to_project, to_task, focus_ticket = list(named), project, task, named[0] if named else None
            if focus is not None and not explicit:
                where = self._work_folder(focus)
                pinned = focus.get("pin")
                if pinned:
                    to_project, to_task = pinned.get("project"), pinned.get("task")
                    chosen, focus_ticket = _pinned_tickets(pinned), pinned.get("ticket")
                else:
                    chosen, focus_ticket = _session_tickets(focus), focus.get("ticket")
            if to_project:
                try:
                    to_project = self._project(st, to_project).name
                except TrackerError:
                    pass  # _target reports the unknown project
            mapping = Mapping(where, to_project) if to_project else config.find_mapping(self.cfg, where)
            if mapping is None and config.is_personal(self.cfg, where):
                return Reply([f"{where} is marked personal. If the person wants it logged from now on, call "
                              "`set_logging` with `on: true` and `scope: \"folder\"`; for this chat only, call `switch` "
                              "with a project and `resume: true`."])
            if mapping is None:
                return Reply([f"{where} isn't mapped to a project. Pass a project, or map the folder first."])
            for t in chosen:
                refusal = self._foreign_ticket(mapping, t, to_project)
                if refusal:
                    return Reply([refusal])
            notice = self._failed_stop(st) if by_person else []
            kw = dict(take_over=True, must_own=not by_person, starter=focus)
            creating = False
            if len(chosen) < 2:
                msgs, target = self._point_at(st, mapping, chosen[0] if chosen else None, to_task, **kw)
            else:
                aim.update(key=key, where=where, mapping=mapping, chosen=chosen, focus_ticket=focus_ticket, kw=kw,
                           last_person=st.get("last_person"))
                msgs, target = self._point_tickets(st, mapping, chosen, focus_ticket, **kw)
                if self._need_task is not None:
                    return Reply(notice + msgs)
                # Another hook is creating this set's task; pinned, the session follows it once it exists.
                creating = target is None and not msgs and bool(
                    (self._shared(st).get(set_key(chosen)) or {}).get("creating"))
                if creating:
                    msgs = [f"timelog: the shared task {set_key(chosen)} is being created; the timer moves to it "
                            "once it exists."]
            if (target is not None or creating) and focus is not None and explicit:
                pin(st, focus, where, mapping)
            return Reply(notice + (msgs or [f"Already tracking {target.label}." if target else "Nothing changed."]))

        def then(st: dict) -> Reply:
            # The lock was released while the task was created: a prompt since then decides instead, and with
            # none the focus session and its folder are unchanged.
            if st.get("last_person") != aim["last_person"]:
                return Reply([f"Created the shared task {set_key(aim['chosen'])}, but the person has prompted since, "
                              "so the timer stays where that prompt put it."])
            focus = (st.get("sessions") or {}).get(aim["key"])
            kw = dict(aim["kw"], starter=focus)
            msgs, target = self._point_tickets(st, aim["mapping"], aim["chosen"], aim["focus_ticket"], **kw)
            if target is not None and focus is not None and explicit:
                pin(st, focus, aim["where"], aim["mapping"])
            return Reply(msgs or [f"Tracking {target.label}." if target else "Nothing changed."])

        return " ".join(self._run(first, then).person)

    def stop(self, by_person: bool = True, cwd: Optional[str] = None) -> str:
        with self.state.update() as st:
            if not by_person:
                refusal = self._agent_refusal(st, cwd or os.getcwd(), "stopping", asked=True)
                if refusal:
                    return refusal
                self._count_stop(st)
                waiting = bool(st.pop("wanted", None))
                stopped = self._stop_owned(st, "asked by the agent", once=False)
                if (stopped or waiting) and not st.get("owned"):
                    self._pause(st, known=True)
                return " ".join(stopped) or ("The timer won't start." if waiting else NOT_OWNED)
            try:
                status = self._status(st)
            except NotRunning as e:
                self._count_stop(st)
                self._pause(st, known=True)
                return f"{e} The timer stays off today."
            notice = self._failed_stop(st, status)
            owned = st.pop("owned", None)
            st.pop("hands_off", None)
            self._count_stop(st)
            self._pause(st, known=True)
            if not status.tracking:
                return " ".join(notice + ["The timer isn't running."])
            self.tracker.stop()
            if owned and status.is_on(owned["project_id"], owned.get("task_id")):
                self._left(st, owned, [])
            self.log.add("stop", label=status.label, reason="asked", owned=bool(owned))
            return " ".join(notice + [f"Stopped {status.label}."])

    def set_logging(self, on: bool, scope: str = "chat", folder: Optional[str] = None, remote=None,
                    cwd: Optional[str] = None, by_person: bool = False) -> str:
        """Do what the person said about logging: this chat, a folder (or with remote a git owner or owner/repo) for
        good, or everything for the rest of today."""
        if scope not in SCOPES:
            raise TrackerError(f"'{scope}' isn't one of {', '.join(SCOPES)}.")
        where = cwd or os.getcwd()
        if remote:
            scope, remote = "folder", self._remote_named(remote, folder or where)
        elif scope == "folder":
            folder = config.normalize(folder or rules.git_toplevel(where) or where)
        with self.state.update() as st:
            caller = st.pop("caller", None) or {}
            if by_person:
                chats = st.get("sessions") or {}
                self._caller = max(chats, key=lambda k: chats[k].get("last_prompt") or 0, default=None)
            elif self.now() - caller.get("at", 0) < CALLER_SECONDS:
                self._caller = caller["session"]
        what = f"the repos of {remote}" if remote else folder if scope == "folder" else "this chat"

        def off(st: dict) -> Reply:
            sessions = st.get("sessions") or {}
            s = sessions.get(self._acting_session(st, where, by_person) or "")
            if not by_person:
                refusal = self._unattended(s, "changing what is logged")
                if refusal:
                    return Reply([refusal])
            if scope == "today":
                self._count_stop(st)
                msgs = self._stop_owned(st, "the person said not to log today", once=False)
                if st.get("owned"):
                    return Reply(msgs)
                self._pause(st, known=True)
                return Reply(msgs + ["timelog logs nothing for the rest of today unless the person asks."]
                             + self._still_running())
            if scope == "folder":
                self._save_personal(config.mark_personal, folder, remote)
                gone = [x for x in sessions.values()
                        if any(config.is_personal(self.cfg, f) for f in (x.get("area"), x.get("cwd")) if f)]
            elif s is None:
                return Reply(["No chat to stop logging: the person hasn't prompted one yet."])
            else:
                gone = [s]
            owned = st.get("owned") or {}
            mine = any(self._in_project(x, owned.get("project")) for x in gone if not x.get("ended"))
            if any(self._in_project(x, self._wanted_project(st)) for x in gone):
                st.pop("wanted", None)
            for x in gone:
                if scope == "folder":
                    self._forget_work(x)
                else:
                    x["off"] = True
                    if sessions.get(st.get("focus") or "") is x:
                        st.pop("focus")
            forever = " and timelog won't ask about it" if scope == "folder" else " until the person asks to log it"
            reply = Reply([f"Work in {what} isn't logged{forever}."])
            return reply.add(self._move_on(st) if mine else Reply(self._still_running()))

        if not on:
            return " ".join(self._run(off, lambda st: self._followed(st)).person)
        if scope == "folder":
            with self.state.update() as st:
                s = (st.get("sessions") or {}).get(self._acting_session(st, where, by_person) or "")
                refusal = None if by_person else self._unattended(s, "changing what is logged")
                if refusal:
                    return refusal
                self._save_personal(config.unmark_personal, folder, remote)
            if config.find_mapping(self.cfg, where) is None:
                left = config.is_personal(self.cfg, where)
                return (f"{what} can be logged again. " + (
                    f"{where} is still covered by another personal rule; `status` lists them." if left else
                    f"{where} isn't mapped to a project yet: call `map_folder`, or `switch` with a project."))
        return self.switch(cwd=where, by_person=by_person, resume=True)

    def _save_personal(self, change: Callable, folder: Optional[str], remote: Optional[str]) -> None:
        self.cfg = config.load(self.home)
        change(self.cfg, folder, remote)
        config.save(self.home, self.cfg)

    def _move_on(self, st: dict) -> Reply:
        """The work on timelog's timer is no longer to be logged: point the timer at what else is in progress, or
        stop it."""
        project = st["owned"]["project"]
        live = [x for x in self._open_sessions(st, live=True) if self._in_project(x, project)]
        lead = max(live, key=lambda x: x.get("last_prompt") or 0, default=None)
        where = None
        if lead is not None:
            where = self._pinned_where(lead) if lead.get("pin") else config.find_mapping(
                self.cfg, self._work_folder(lead, project))
        with self._own_stop():
            if where is not None and lead.get("pin"):
                return Reply(self._point_pinned(st, lead, where)[0])
            if where is not None:
                return self._point_focus(st, lead, where, take_over=False)
            if self._hand_over(st):
                return self._followed(st, follow=False)
        self._count_stop(st)
        return Reply(self._stop_owned(st, "the person said not to log it", once=False))

    def _followed(self, st: dict, follow: bool = True) -> Reply:
        """Say where the timer went after a change nobody pointed it for."""
        if follow:
            self._follow(st)
        owned = st.get("owned") or {}
        return Reply([f"The timer is now on {owned['label']}."] if owned and not owned.get("pending") else [])

    def _still_running(self) -> List[str]:
        """A note when a timer runs that timelog didn't stop: the person set it, or it is on other work."""
        try:
            status = self.tracker.status()
        except TrackerError:
            return []
        return [f"The timer still runs on {status.label}; that isn't this work."] if status.tracking else []

    def tick(self) -> Optional[str]:
        """Once the work on timelog's timer is done, idle or unattended, hand the timer to another project's work or
        stop it; else follow the tickets in progress as sessions go idle. A timer that should run and doesn't is started
        again. Returns the stop reason, if any."""
        rules.clear_git_cache()
        reason: Optional[str] = None

        def first(st: dict) -> Reply:
            nonlocal reason
            if not st.get("owned"):
                self._start_wanted(st)
                self._tell_stopped(st)
                return Reply()
            due = rules.stop_due(self._work(st, st["owned"]), self.cfg, self.now())[0]
            if due is None:
                try:
                    # A stop by hand is noticed within a tick, so a stop found only when one is due is timelog's.
                    self._settle(st)
                except NotRunning:
                    if st.get("wanted"):
                        self._open_app(st)
                    return Reply()
                except TrackerError:
                    pass
                self._start_wanted(st)
                self._repoint(st)
                return Reply()
            with self._own_stop():
                if not self._hand_over(st):
                    reason = due
                    self._count_stop(st)
                    self._stop_owned(st, seen=False, reason=REASONS[due].format(
                        idle=self.cfg["idle_minutes"], unattended=self.cfg["unattended_minutes"],
                        done=self.cfg["done_minutes"]))
            return Reply()

        def then(st: dict) -> Reply:
            self._follow(st)
            return Reply()

        self._run(first, then)
        return reason

    def next_check(self, tick: float) -> Optional[float]:
        """Seconds until the watchdog looks again, sooner while an app timelog opened gets ready; None when there is
        nothing left to watch."""
        st = self.state.read()
        if not self._watched(st):
            return None
        opened = st.get("opened") or {}
        opening = st.get("wanted") and not opened.get("failed") and self.now() - opened.get("at", 0) < OPENING_SECONDS
        return min(tick, OPENING_STEP) if opening else tick

    def choose(self, project: str, cwd: Optional[str] = None, by_person: bool = False) -> Optional[str]:
        """Answer, or change the answer to, which project gets the time while several have live work; None when
        no question is open or answered for project."""
        where = cwd or os.getcwd()
        with self.state.update() as st:
            pending = st.get("choice_pending") or {}
            projects = pending.get("projects") or (list(self._live_work(st)) if st.get("choice") else [])
            if not projects:
                return None
            name = self._project(st, project).name
            if name.lower() not in projects:
                return None
            if not by_person:
                refusal = self._agent_refusal(st, where, "switching")
                if refusal:
                    return refusal
            self._answer(st, name)

        def point(st: dict) -> Reply:
            focus = (st.get("sessions") or {}).get(self._acting_session(st, where, by_person) or "")
            kw = dict(take_over=True, must_own=not by_person, starter=focus)
            lead = self._lead(st, name)
            via = self._pinned_where(lead) if lead is not None and lead.get("pin") else None
            if via is not None:
                msgs, target = self._point_pinned(st, lead, via, **kw)
            else:
                mapping = self._live_mapping(st, name) or Mapping(where, name)
                tickets = self._tickets_of(self._in_progress(st), name)
                same = lead is not None and (lead.get("project") or "").lower() == name.lower()
                ticket = lead.get("ticket") if same else None
                msgs, target = self._point_tickets(st, mapping, tickets, ticket, **kw)
            return Reply(msgs or [f"Time goes to {name}" + (f"; already tracking {target.label}." if target else ".")])

        def then(st: dict) -> Reply:
            # The lock was released while a shared task was created: the person may have prompted elsewhere since.
            refusal = None if by_person else self._agent_refusal(st, where, "switching")
            return Reply([refusal]) if refusal else point(st)

        return " ".join(self._run(point, then).person)

    def describe(self, description: str, cwd: Optional[str] = None) -> str:
        """Rename the shared task the timer is on to '<tickets>: <description>'."""
        text = " ".join(description.split()).strip(" :")[:DESCRIPTION_MAX].rstrip()
        if not text:
            return "Give a short description of the work."
        with self.state.update() as st:
            refusal = self._agent_refusal(st, cwd or os.getcwd(), "renaming")
            if refusal:
                return refusal
            owned = st.get("owned") or {}
            if not owned.get("key") or owned.get("pending"):
                return "Nothing to describe: the timer isn't on a shared task timelog started."
            project = (owned.get("project") or "").lower()
            where = self._request_folder(st, cwd or os.getcwd(), lambda m: m.project.lower() == project)
            mapping = config.find_mapping(self.cfg, where)
            if mapping is None or mapping.project.lower() != (owned.get("project") or "").lower():
                return (f"Not renaming: the shared task is in {owned.get('project')}, not the project this session "
                        "works in.")
            task_id, key, project_id = owned["task_id"], owned["key"], owned["project_id"]
        # The web API can take seconds; hooks must not wait on the state lock meanwhile.
        task = self.tracker.rename_task(task_id, f"{key}: {text}")
        with self.state.update() as st:
            (st.get("cache") or {}).get("tasks", {}).pop(project_id, None)
            owned = st.get("owned") or {}
            if owned.get("task_id") == task_id:
                owned["label"] = owned["label"].split(" / ", 1)[0] + f" / {task.name}"
            self.log.add("rename_task", task_id=task_id, task=task.name)
        return f"Renamed the shared task to '{task.name}'."

    def owns(self) -> bool:
        return bool(self.state.read().get("owned"))

    def status(self) -> dict:
        st = self.state.read()
        now = self.now()
        focus = (st.get("sessions") or {}).get(st.get("focus") or "") or {}
        folder = self._work_folder(focus) if focus.get("cwd") else None
        mapping = config.find_mapping(self.cfg, folder) if folder else None
        out: Dict[str, object] = {"tracker": self.cfg["tracker"]}
        live: Optional[TimerStatus] = None
        try:
            live = self.tracker.status()
            out["timer"] = live.label
        except TrackerError as e:
            out["timer_error"] = str(e)
        owned = st.get("owned")
        if owned and owned.get("pending") and live is not None and not live.is_on(owned["project_id"], owned.get("task_id")):
            previous = owned.get("previous")
            owned = previous if previous and live.is_on(previous["project_id"], previous.get("task_id")) else None
        out["started_by_timelog"] = owned["label"] if owned else None
        out["waiting_for_tracker"] = bool(st.get("wanted"))
        out["hands_off"] = bool(st.get("hands_off"))
        out["paused"] = self._paused(st) and not (live is not None and live.tracking)
        if owned:
            out["stops_in_minutes"] = round(rules.stop_due(self._work(st, owned), self.cfg, now)[1] / 60)
        out["working_on"] = {
            "folder": folder,
            "ticket": focus.get("ticket"),
            "tickets": _session_tickets(focus),
            "project": mapping.project if mapping else None,
            "pinned": {k: v for k, v in (focus.get("pin") or {}).items() if v} or None,
        }
        out["mappings"] = [
            {"folder": m["folder"], "project": m["project"], "ticket_prefixes": m.get("ticket_prefixes") or []}
            for m in self.cfg.get("mappings") or []
        ]
        out["personal"] = [p.get("remote") or p["folder"] for p in self.cfg.get("personal") or []]
        out["chats_not_logged"] = [self._home_folder(x) for x in (st.get("sessions") or {}).values()
                                   if x.get("off") and not x.get("ended")]
        out["in_progress"] = {name: tickets for name, tickets in self._in_progress(st).values()}
        if st.get("choice_pending"):
            out["waiting_for_project_choice"] = st["choice_pending"]["projects"]
        elif st.get("choice"):
            out["chosen_project"] = st["choice"]["project"]
        out["remotes"] = [
            {"remote": r["remote"], "project": r["project"], "ticket_prefixes": r.get("ticket_prefixes") or []}
            for r in self.cfg.get("remotes") or []
        ]
        return out

    def projects(self) -> List[Project]:
        with self.state.update() as st:
            return self._projects(st, fresh=True)

    def tasks(self, project: str, query: str = "") -> List[Task]:
        with self.state.update() as st:
            p = self._project(st, project)
            q = query.lower()
            return [t for t in self._tasks(st, p.id, fresh=True) if q in t.name.lower()]

    def map_folder(self, project: str, folder: Optional[str] = None, prefixes=None,
                   default_task: Optional[str] = None, remote=None) -> str:
        """Map a folder to a project, or with remote a git owner or owner/repo (True: the owner of the folder's repo)."""
        folder = os.path.abspath(os.path.expanduser(folder or os.getcwd()))
        if isinstance(prefixes, str):
            prefixes = prefixes.split(",")
        if remote:
            remote = self._remote_named(remote, folder)
        with self.state.update() as st:
            p = self._project(st, project)
            task = self._task_named(st, p, default_task) if default_task else None
            if default_task and task is None:
                raise TrackerError(f"No task '{default_task}' in {p.name}.")
            entry: Dict[str, object] = {
                "project": p.name,
                "ticket_prefixes": sorted({x.strip().upper() for x in prefixes or [] if x.strip()}),
            }
            if task:
                entry["default_task"] = task.name
            self.cfg = config.load(self.home)
            if remote:
                config.upsert_remote(self.cfg, dict(entry, remote=remote))
            else:
                config.upsert_mapping(self.cfg, dict(entry, folder=folder))
            config.save(self.home, self.cfg)
        if remote:
            what = f"every clone and worktree of {remote}" + ("" if "/" in remote else "'s repos")
        else:
            what = folder
        extra = f", tickets {', '.join(entry['ticket_prefixes'])}" if entry["ticket_prefixes"] else ""
        return f"Mapped {what} to {p.name}{extra}" + (f", default task {task.name}." if task else ".")

    @staticmethod
    def _remote_named(remote, folder: str) -> str:
        """The git owner or owner/repo a request names; True means the owner of the folder's repo."""
        if remote is True:
            origin = rules.git_remote(folder)
            if origin is None:
                raise TrackerError(f"{folder} isn't in a git repo with an `origin` remote, so it has no owner to map. "
                                   "Map the folder, or name the owner.")
            return origin[0]
        remote = remote.strip().strip("/")
        parts = remote.split("/")
        if len(parts) > 2 or not all(parts):
            raise TrackerError(f"'{remote}' isn't a git owner or owner/repo, such as Initech-Software or "
                               "Initech-Software/api.")
        return remote

    def create_task(self, ticket: str, title: str, project: Optional[str] = None, cwd: Optional[str] = None) -> str:
        """Create '<ticket> <title>' unless it exists; the timer moves to it if the person is on that ticket there."""
        ticket = ticket.strip().upper()
        cwd = cwd or os.getcwd()
        with self.state.update() as st:
            where = cwd if project else self._request_folder(st, cwd, lambda m: _takes(m, [ticket]))
            mapping = Mapping(where, project) if project else config.find_mapping(self.cfg, where)
            if mapping is None:
                return f"{where} isn't mapped to a project. Pass a project."
            refusal = self._foreign_ticket(mapping, ticket, project)
            if refusal:
                return refusal
            p = self._project(st, mapping.project)
            existing = self._task_for_ticket(st, p, ticket)
            if existing:
                return f"{p.name} already has task '{existing.name}'."
            if not self.tracker.can_create_tasks():
                return self.tracker.create_task_help()
        # The web API can take seconds; hooks must not wait on the state lock meanwhile.
        task = self.tracker.create_task(p.id, f"{ticket} {title.strip()}".strip())
        with self.state.update() as st:
            (st.get("cache") or {}).get("tasks", {}).pop(p.id, None)
            self.log.add("create_task", project=p.name, task=task.name)
            msgs = [f"Created task '{task.name}' in {p.name}."]
            focus = (st.get("sessions") or {}).get(self._prompted_in(st, cwd) or "")
            pin = {k: v for k, v in ((focus or {}).get("pin") or {}).items() if v}
            # The session's own name for the project (a name or an id), so the stop rules still find it.
            here = self._project_of(focus or {})
            if (focus is not None and focus.get("ticket") == ticket and pin in ({}, {"ticket": ticket})
                    and here and self._names(st, here, p)
                    and st.get("owned") and self._agent_refusal(st, cwd, "moving") is None):
                moved, target = self._point_at(st, Mapping(where, here), ticket, must_own=True)
                msgs += moved if target is not None else []
            return " ".join(msgs)

    def today(self) -> dict:
        now = self.now()
        midnight = datetime.fromtimestamp(now).replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
        seconds: Dict[str, float] = {}
        current: Optional[dict] = None
        errors: List[str] = []
        for e in sorted(self.log.since(midnight - 86400), key=lambda e: e.get("ts", 0)):
            if e["action"] in ("start", "stop", "release") and current:
                lo, hi = max(current["ts"], midnight), e["ts"]
                if hi > lo:
                    seconds[current["label"]] = seconds.get(current["label"], 0) + hi - lo
            if e["action"] == "start":
                current = e
            elif e["action"] in ("stop", "release"):
                current = None
            elif e["action"] == "error" and e["ts"] >= midnight:
                errors.append(e.get("message", ""))
        owned = self.state.read().get("owned")
        if current and owned and (owned.get("project_id"), owned.get("task_id")) == (current.get("project_id"), current.get("task_id")):
            lo = max(current["ts"], midnight)
            seconds[current["label"]] = seconds.get(current["label"], 0) + now - lo
        return {
            "date": datetime.fromtimestamp(now).strftime("%Y-%m-%d"),
            "minutes_started_by_timelog": {k: round(v / 60) for k, v in sorted(seconds.items())},
            "errors": errors[-5:],
        }

    # Internals

    @staticmethod
    def _forget_work(s: dict) -> None:
        """Forget what session s worked on: its project, tickets, pin and changed repos."""
        s.update(ticket=None, tickets=None, ticket_from=None, pin=None, project=None, worked=None, stash=None)

    def _personal_work(self, s: dict, folder: Optional[str]) -> List[str]:
        """Ask the agent, once per folder, whether a logged chat has moved to work in a folder marked personal."""
        told = s.get("personal_told") or []
        if not folder or folder in told or not config.is_personal(self.cfg, folder):
            return []
        s["personal_told"] = (told + [folder])[-20:]
        return [PERSONAL_WORK.format(folder=folder)]

    def _home_folder(self, s: dict) -> str:
        """A session's own folder: where the person last prompted in it, which an agent's `cd` doesn't change."""
        return s.get("area") or (config.normalize(s["cwd"]) if s.get("cwd") else "")

    def _work_folder(self, s: dict, project: Optional[str] = None, default: Optional[str] = None) -> str:
        """The folder session s works in for project (default: the one it works in): the repo its agent changed
        files in there, else default, else its own folder."""
        worked = (s.get("worked") or {}).get((project or s.get("project") or "").lower()) or {}
        return worked.get("folder") or default or self._home_folder(s)

    def _request_folder(self, st: dict, cwd: str, fits: Callable[[Mapping], bool]) -> str:
        """The folder an agent's request from cwd acts in: cwd when its mapping fits the request, else the repo the
        session prompted there works in when that one's does, else cwd."""
        m = config.find_mapping(self.cfg, cwd)
        if m is not None and fits(m):
            return cwd
        acting = (st.get("sessions") or {}).get(self._prompted_in(st, cwd) or "")
        other = self._work_folder(acting) if acting else None
        om = config.find_mapping(self.cfg, other) if other else None
        return other if other and om is not None and fits(om) else cwd

    def _worked_folder(self, touched: Tuple[str, ...]) -> Found:
        """Where each change counts, in order: its git repo's top level, or the mapped folder that holds it when the
        repo isn't inside that folder, with the mapping if any. Changes in neither count for nothing."""
        found: Found = []
        for path in touched:
            folder = path if os.path.isdir(path) else os.path.dirname(path)
            m = config.find_mapping(self.cfg, folder)
            top = rules.git_toplevel(folder)
            top = config.normalize(top) if top else None
            if m is not None and not (top and Path(m.folder) in (Path(top), *Path(top).parents)):
                top = m.folder
            if top and (top, m) not in found:
                found.append((top, m))
        return found

    def _note_work(self, s: dict, ev: Event, found: Found) -> None:
        """Record the repo session s's agent changed files in, for the person's next prompt to weigh; each project
        keeps its newest change. A pinned session, or a change that lands after a later prompt, counts for nothing."""
        if s.get("pin") or not found or ev.ts < (s.get("last_prompt") or 0):
            return
        own = Path(self._home_folder(s))
        worked = s.get("worked") or {}
        for folder, m in found:
            if m is None:
                # A repo holding the session's own folder is the session's own repo, mapped or not.
                if Path(folder) not in (own, *own.parents):
                    s["unmapped_work"] = folder
                continue
            key = m.project.lower()
            if ev.ts >= (worked.get(key) or {}).get("at", 0):
                # Work in the own folder's project needs no folder: the session's own folder stands for it.
                home = key == (s.get("home_project") or "").lower()
                worked[key] = {"folder": None if home else folder, "at": ev.ts}
        s["worked"] = worked

    def _changed(self, s: dict) -> List[Mapping]:
        """The mappings of the repos session s's agent changed files in within idle_minutes, latest first. A repo
        no longer mapped to the project it was changed for counts for nothing."""
        now, idle = self.now(), self._minutes("idle_minutes")
        found = []
        for key, e in sorted((s.get("worked") or {}).items(), key=lambda kv: kv[1]["at"], reverse=True):
            if now - e["at"] >= idle:
                continue
            m = config.find_mapping(self.cfg, e.get("folder") or self._home_folder(s))
            if m is not None and m.project.lower() == key:
                found.append(m)
        return found

    def _pick_project(self, s: dict, text: str, home: Optional[Mapping]) -> Optional[Mapping]:
        """Where an unpinned session's prompt works: the project of a ticket it names, among the repos its agent
        changed files in and its own folder; else the project it works in if it changed files there, else the one
        it changed files in last, else its own folder's. It moves s to that project; changes elsewhere are forgotten
        once a ticket is named."""
        changed = self._changed(s)
        current = (s.get("project") or "").lower()
        working = config.find_mapping(self.cfg, self._work_folder(s)) if current else None
        options = changed + [m for m in (working, home) if m is not None]
        options.sort(key=lambda m: m.project.lower() != current)
        named = next((m for m in options if rules.tickets_in(text, m.ticket_prefixes)), None)
        pick = (named or next((m for m in changed if m.project.lower() == current), None)
                or (changed[0] if changed else home))
        keep = {m.project.lower() for m in ([named] if named else changed)}
        s["worked"] = {k: e for k, e in (s.get("worked") or {}).items() if k in keep}
        self._switch_project(s, pick.project if pick else None)
        return pick

    @staticmethod
    def _switch_project(s: dict, project: Optional[str]) -> None:
        """Move session s to project, setting aside its tickets for the project it leaves and taking up those it set
        aside for project."""
        old, new = (s.get("project") or "").lower(), (project or "").lower()
        if old == new:
            return
        stash = s.get("stash") or {}
        if old:
            stash[old] = {k: s.get(k) for k in _TICKET_KEYS}
        s.update(stash.pop(new, None) or dict.fromkeys(_TICKET_KEYS), project=project, stash=stash)

    @staticmethod
    def _tickets_for(s: dict, project: str, set_aside: bool = False) -> List[str]:
        """The tickets session s works on in project: a pinned session's pinned ones, else its own while project is
        the one it works in. With set_aside, those it set aside for project name its work there; they never move
        the timer, and come back only with the session's own prompt."""
        if s.get("pin"):
            return _pinned_tickets(s["pin"])
        if (s.get("project") or "").lower() == project.lower():
            return _session_tickets(s)
        return _session_tickets((s.get("stash") or {}).get(project.lower()) or {}) if set_aside else []

    def _ask_to_map(self, st: dict, folder: Optional[str]) -> List[str]:
        """Ask the agent, once per folder, to get an unmapped folder mapped."""
        asked = st.get("unmapped_asked") or []
        if not folder or folder in asked or config.is_personal(self.cfg, folder):
            return []
        st["unmapped_asked"] = (asked + [folder])[-200:]
        return [UNMAPPED_AGENT.format(folder=folder, tracker=self._title())]

    def _minutes(self, key: str) -> float:
        return float(self.cfg[key]) * 60

    def _unattended(self, s: Optional[dict], doing: str) -> Optional[str]:
        """Why an agent may not act for session s: the person hasn't prompted there lately."""
        if s is None or self.now() - (s.get("last_prompt") or 0) > self._minutes("unattended_minutes"):
            return (f"Not {doing}: the person hasn't prompted in this folder in the last "
                    f"{self.cfg['unattended_minutes']} minutes, so timelog won't change the timer for this agent.")
        return None

    def _agent_refusal(self, st: dict, where: str, doing: str, asked: bool = False) -> Optional[str]:
        """Why an agent may not change the timer now: the person hasn't prompted in its folder lately, said not to
        log its work (unless they asked for this change), or prompted last in another folder whose work the timer is
        on."""
        sessions = st.get("sessions") or {}
        here = sessions.get(self._prompted_in(st, where) or "")
        refusal = self._unattended(here, doing)
        if refusal:
            return refusal
        if not asked and self._not_logged(here):
            return NOT_LOGGED.format(doing=doing)
        focus = sessions.get(st.get("focus") or "")
        owned = st.get("owned") or {}
        if (focus is not None and self._home_folder(focus) != self._area(where)
                and self._in_project(focus, owned.get("project"))):
            return (f"Not {doing}: the person's last prompt was in another folder, and the timer is on that "
                    "folder's work.")
        return None

    def _not_logged(self, s: dict) -> bool:
        """Whether the person said not to log session s, or marked its folder personal and gave it no project since."""
        return bool(s.get("off")) or (self._project_of(s) is None
                                      and config.is_personal(self.cfg, self._home_folder(s)))

    def _prompted_in(self, st: dict, where: str) -> Optional[str]:
        """The session in where's folder that the person prompted last, an open one before any closed one. An agent
        can't say which session it is, so that one speaks for it."""
        if self._caller in (st.get("sessions") or {}):
            return self._caller
        area = self._area(where)
        found = [(not x.get("ended"), x["last_prompt"], k) for k, x in (st.get("sessions") or {}).items()
                 if x.get("last_prompt") and self._home_folder(x) == area]
        return max(found)[2] if found else None

    def _acting_session(self, st: dict, where: str, by_person: bool) -> Optional[str]:
        """The session a switch acts for: the one the person typed in last, or an agent's own folder's."""
        return (self._caller or st.get("focus")) if by_person else self._prompted_in(st, where)

    def _project_of(self, s: dict) -> Optional[str]:
        """The project a session works in: its pin's, else the one its prompts put it in, else its folder's."""
        project = (s.get("pin") or {}).get("project") or s.get("project")
        if project or not s.get("cwd"):
            return project
        m = config.find_mapping(self.cfg, self._work_folder(s))
        return m.project if m else None

    def _projects_of(self, s: dict, with_current: bool = False) -> List[str]:
        """The projects session s has live work in: a pinned session its pin's; else those its agent changed files
        in within idle_minutes, or the one it works in when there are none. With with_current, the one it works in
        counts either way, until the person's next prompt decides."""
        if s.get("off"):
            return []
        project = self._project_of(s)
        if s.get("pin"):
            return [project] if project else []
        changed = [m.project for m in self._changed(s)]
        if project and (with_current or not changed) and project.lower() not in {c.lower() for c in changed}:
            changed.append(project)
        return changed

    def _in_project(self, s: dict, project: Optional[str]) -> bool:
        return bool(project) and project.lower() in {p.lower() for p in self._projects_of(s, with_current=True)}

    def _sessions_in(self, st: dict, project: Optional[str]) -> List[dict]:
        """Sessions working in project, ended ones included."""
        return [x for x in (st.get("sessions") or {}).values() if self._in_project(x, project)]

    def _work(self, st: dict, owned: dict) -> Work:
        """The owned timer's project's sessions, as the stop rules read them. An agent quiet for idle_minutes
        counts as done."""
        now, idle = self.now(), self._minutes("idle_minutes")
        sessions = self._sessions_in(st, owned.get("project"))
        open_ = [x for x in sessions if not x.get("ended")]
        return Work(
            last_activity=max([owned.get("since") or 0] + [x.get("last_activity") or 0 for x in sessions]),
            last_person=max([owned.get("person_at") or 0] + [x.get("last_prompt") or 0 for x in sessions]),
            agents_done=bool(open_) and all(x.get("waiting_since") or now - (x.get("last_activity") or 0) >= idle
                                            for x in open_),
        )

    def _names(self, st: dict, ref: str, project: Project) -> bool:
        """Whether ref, a project name or id, is project."""
        try:
            return self._project(st, ref).id == project.id
        except TrackerError:
            return False

    @staticmethod
    def _foreign_ticket(mapping: Mapping, ticket: Optional[str], project: Optional[str]) -> Optional[str]:
        """Why a ticket can't go to the folder's project: its prefix belongs elsewhere and no project was given."""
        if not ticket or project or not mapping.ticket_prefixes or ticket.split("-", 1)[0] in mapping.ticket_prefixes:
            return None
        return (f"{ticket} isn't one of this folder's tickets ({', '.join(mapping.ticket_prefixes)}). "
                "Pass the project it belongs to.")

    def _area(self, path: str) -> str:
        """The mapped folder that holds path, or path itself when no mapping does."""
        m = config.find_mapping(self.cfg, path)
        return m.folder if m else config.normalize(path)

    def _title(self) -> str:
        return self.tracker.title

    def _error(self, st: dict, e: TrackerError, once: bool, seen: bool = True) -> List[str]:
        self.log.add("error", message=str(e))
        if isinstance(e, Unreachable):
            self._unreached = e
        if not seen:
            return []
        message = f"timelog: {e}"
        return self._once(st, f"error:{e}", message) if once else [message]

    def _reconcile(self, st: dict, status: TimerStatus) -> None:
        """Check the owned timer against the live one (rule 6).

        A confirmed timer that no longer runs is dropped, and if the person put the timer on something else,
        timelog goes hands-off. A start that was never confirmed (the hook died, or the tracker errored) proves
        nothing about the person: it is confirmed if it runs, else ownership falls back to the timer before it.
        """
        owned = st.get("owned")
        if not owned:
            return
        if status.is_on(owned["project_id"], owned.get("task_id")):
            if owned.pop("pending", None):
                self.log.add("start", ts=owned["since"], label=owned["label"], project_id=owned["project_id"],
                             task_id=owned.get("task_id"), note="confirmed after the start call failed")
            self._left(st, owned.pop("previous", None), owned.get("tickets") or [], until=owned["since"])
            return
        if owned.get("pending"):
            if owned.get("previous"):
                st["owned"] = owned["previous"]
                if owned.get("stop_failed"):
                    st["owned"]["stop_failed"] = owned["stop_failed"]
                self._reconcile(st, status)
            else:
                st.pop("owned")
                if not status.tracking:
                    self._count_stop(st)
            return
        st.pop("owned")
        # When the person changed it is unknown; count up to the last sign of work before now.
        last = self._work_until if self._work_until is not None else st.get("last_activity")
        self._left(st, owned, [], until=min(self.now(), last or self.now()))
        self.log.add("release", label=owned["label"], reason="timer changed outside timelog")
        if status.tracking:
            st["hands_off"] = True
        else:
            self._count_stop(st)
            if not (self._stopping or owned.get("stop_failed")):
                self._pause(st)

    def _settle(self, st: dict) -> TimerStatus:
        """Read the timer and record what changed by hand: a stop ends hands-off, counts as a stop and pauses
        timelog; a start ends the pause, and timelog leaves the person's timer alone."""
        status = self._status(st)
        self._reconcile(st, status)
        if st.get("hands_off") and not status.tracking:
            st.pop("hands_off")
            self._count_stop(st)
            self._pause(st)
        if status.tracking and st.pop("paused", None) and not st.get("owned"):
            st["hands_off"] = True
        return status

    def _status(self, st: dict) -> TimerStatus:
        """The live timer, noting when the tracker's app is found closed."""
        try:
            status = self.tracker.status()
        except NotRunning:
            self._app_closed(st)
            raise
        if st.get("opened"):
            st["opened"]["ready"] = True
        return status

    def _app_closed(self, st: dict) -> None:
        """The tracker's app is closed, so no timer runs. That isn't the person's stop: timelog's timer is wanted
        again, unless it was due to stop."""
        st.pop("hands_off", None)
        owned = st.pop("owned", None)
        if not owned:
            return
        tickets = owned.get("tickets") or []
        self._left(st, owned.pop("previous", None), tickets, until=owned["since"])
        if not owned.pop("pending", None):
            self._left(st, owned, tickets)
            self.log.add("release", label=owned["label"], reason=f"{self._title()} was closed")
        if not (self._stopping or owned.get("stop_failed")):
            st["wanted"] = {"timer": owned, "since": self.now()}

    def _open_app(self, st: dict) -> List[str]:
        """Open the tracker's closed app; what to tell the person. If it was closed again soon after timelog opened
        it, that is the person's stop."""
        opened = st.get("opened") or {}
        if self.now() - opened.get("at", 0) < REOPEN_SECONDS:
            if opened.get("ready"):
                self._count_stop(st)
                self._pause(st, CLOSED_AGAIN)
            return []
        # Saved first, so a hook killed here doesn't open it over and over.
        st["opened"] = {"at": self.now()}
        self.state.flush(st)
        try:
            st["opened"]["front"] = self.tracker.open()
        except TrackerError as e:
            st["opened"]["failed"] = True
            return self._once(st, f"open:{e}", f"timelog: no time is logged. {e}")
        self.log.add("open", tracker=self._title())
        return [f"timelog: {self._title()} was closed, so timelog is opening it. The timer starts once it's ready."]

    def _open_for_switch(self, where: str, by_person: bool, resume: bool) -> None:
        """Open the closed app and wait until it answers, for a switch that may start the timer."""
        st = self.state.read()
        if not by_person and (self._agent_refusal(st, where, "switching", asked=resume)
                              or (self._paused(st) and not resume)):
            return
        try:
            self.tracker.status()
            return
        except NotRunning:
            pass
        except TrackerError:
            return
        with self.state.update() as st:
            self._app_closed(st)
            if by_person or resume:
                st.pop("opened", None)  # they want the timer now, however recently they closed the app
            self._open_app(st)
            if st["opened"].get("failed") or (self._paused(st) and not (by_person or resume)):
                return
        for _ in range(OPENING_SECONDS // (2 * OPENING_STEP)):
            time.sleep(OPENING_STEP)
            try:
                self.tracker.status()
                return
            except TrackerError:
                pass

    def _wanted_project(self, st: dict) -> Optional[str]:
        """The project of the timer that waits for the tracker's app, if any."""
        wanted = st.get("wanted") or {}
        s = (st.get("sessions") or {}).get(wanted.get("session") or "")
        return (wanted.get("timer") or {}).get("project") or (self._project_of(s) if s else None)

    def _start_wanted(self, st: dict) -> None:
        """Start the timer that a closed or silent tracker app kept from running, while its work goes on. A timer
        the person started meanwhile wins."""
        wanted = st.get("wanted")
        if not wanted:
            return
        project = self._wanted_project(st)
        timer = wanted.get("timer")
        s = (st.get("sessions") or {}).get(wanted.get("session") or "") or {}
        work = self._work(st, dict(timer or {}, project=project, since=wanted["since"]))
        if (self._paused(st) or st.get("owned") or st.get("hands_off")
                or all(x.get("ended") for x in self._sessions_in(st, project))
                or rules.stop_due(work, self.cfg, self.now())[0]):
            st.pop("wanted")
            return
        self._unreached, self._quiet = None, True
        try:
            if timer:
                target = Target(timer["project_id"], timer.get("task_id"), timer["label"])
                _, on = self._point_at(st, Mapping("", project), None, target=target, tickets=timer.get("tickets"),
                                       key=timer.get("key"))
                if on is not None and not st.get("owned"):
                    # The app picked its timer up again by itself.
                    st["owned"] = dict(timer, since=self.now())
                    self.log.add("start", label=on.label, project_id=on.project_id, task_id=on.task_id)
            else:
                where = self._pinned_where(s) if s.get("pin") else config.find_mapping(self.cfg, self._work_folder(s))
                if where is None:
                    st.pop("wanted")
                elif s.get("pin"):
                    self._point_pinned(st, s, where)
                else:
                    self._point_focus(st, s, where, take_over=False)
        finally:
            self._quiet = False
        owned = st.get("owned") or {}
        if owned and not owned.get("pending"):
            st.pop("wanted", None)
            if timer:
                self._tell(f"{self._title()} was closed, so timelog opened it and restarted the timer on "
                           f"{owned['label']}.")
            return
        if isinstance(self._unreached, NotRunning):
            self._open_app(st)
        if st.get("wanted") and not wanted.get("told") and self.now() - wanted["since"] >= OPENING_SECONDS:
            wanted["told"] = True
            self._tell(f"No time is being logged for {project}: {self._title()} isn't ready. Check that it's open and "
                       "signed in; the timer then starts by itself.")

    def _tell_stopped(self, st: dict) -> None:
        """Tell the person, once, that the timer has been off for check_minutes while their agents work on."""
        paused = st.get("paused") or {}
        if not self._stop_untold(st) or self.now() - paused["at"] < self._minutes("check_minutes"):
            return
        project = next((p for x in self._open_sessions(st, live=True) if (x.get("last_activity") or 0) > paused["at"]
                        for p in self._projects_of(x)), None)
        if project is not None:
            paused["known"] = True
            self._tell(f"No time is being logged for {project}: the timer was stopped, and the work goes on. Ask the "
                       "agent to start the timer if you want it back.")

    def _stop_untold(self, st: dict) -> bool:
        """Whether work goes on after a stop the person may not know of: timelog found it, and no chat said so."""
        paused = st.get("paused") or {}
        return bool(paused.get("at")) and self._paused(st) and not paused.get("known") and not paused.get("told") and any(
            self._projects_of(x) for x in self._open_sessions(st, live=True))

    def _watched(self, st: dict) -> bool:
        """Whether the watchdog has something to watch."""
        return bool(st.get("owned") or st.get("wanted")) or self._stop_untold(st)

    def _tell(self, text: str) -> None:
        self.log.add("notice", message=text)
        if self.notify is not None and self.cfg.get("notify"):
            self.notify(text)

    @contextmanager
    def _own_stop(self) -> Iterator[None]:
        """Within timelog's own stop or hand-over, a timer found already off (the Mac slept, say) isn't the person's
        stop."""
        self._stopping = True
        try:
            yield
        finally:
            self._stopping = False

    def _pause(self, st: dict, why: str = STOPPED, known: bool = False) -> None:
        """The person stopped the timer: prompts don't start it again today until they do. known when they asked
        timelog for it, rather than timelog finding it stopped."""
        st.pop("wanted", None)
        st["paused"] = {"day": self._day(), "at": self.now(), "why": why, "known": known}

    def _paused(self, st: dict) -> bool:
        """Whether the person stopped the timer today; a stop on an earlier day no longer holds it."""
        paused = st.get("paused")
        if paused and paused.get("day") != self._day():
            st.pop("paused")
            return False
        return bool(paused)

    def _pause_notice(self, st: dict, key: str, last_person: Optional[float]) -> Reply:
        """Tell each session once that the timer stays off, and again after the person was away."""
        paused = st["paused"]
        told = paused.get("told") or []
        if last_person is not None and self.now() - last_person > self._minutes("idle_minutes"):
            told = []
        if key in told:
            return Reply()
        paused["told"] = told + [key]
        why = (paused.get("why") or STOPPED).format(tracker=self._title())
        return Reply([PAUSED.format(tracker=self._title(), why=why)], [PAUSED_AGENT])

    def _point_at(self, st: dict, mapping: Mapping, ticket: Optional[str], task_ref: Optional[str] = None,
                  errors_once: bool = False, take_over: bool = False, must_own: bool = False,
                  starter: Optional[dict] = None, target: Optional[Target] = None, tickets: Optional[List[str]] = None,
                  key: Optional[str] = None) -> Tuple[List[str], Optional[Target]]:
        """Move the timer to the mapping's target (or the given one); take_over ends hands-off.

        A running timer timelog didn't start is the person's, so it is hands-off; must_own (an agent's switch) only
        moves a timer timelog started, or starts a stopped one for starter, the session the agent acts for (see
        _not_started). The person's own move (take_over without must_own) counts as attending the timer.
        """
        by_person = take_over and not must_own
        covered = list(tickets) if tickets else ([ticket] if ticket else [])
        try:
            # Read first, even when no target matches, so a prompt settles stops made before it.
            status = self._settle(st)
            if self._paused(st):
                return [PAUSED_REFUSAL] if must_own else [], None
            notes: List[str] = []
            if target is None:
                target, notes = self._target(st, mapping, ticket, task_ref)
            if target is None:
                return notes, None
            refusal = self._not_started(st, status, starter) if must_own else None
            if refusal:
                return [refusal], None
            if not st.get("owned") and status.tracking and not status.is_on(target.project_id, target.task_id):
                st["hands_off"] = True
            if st.get("hands_off"):
                if status.tracking and not take_over:
                    return notes + self._once(st, "hands_off", HANDS_OFF), None
                st.pop("hands_off")
            if status.is_on(target.project_id, target.task_id):
                owned = st.get("owned")
                if owned and (owned["project_id"], owned.get("task_id")) == (target.project_id, target.task_id):
                    if sorted(owned.get("tickets") or []) != sorted(covered):
                        # Same task, other tickets: close the old tickets' stint so time isn't moved between them.
                        self._left(st, dict(owned), covered)
                        owned["since"] = self.now()
                    owned.update(tickets=covered, key=key, project=mapping.project)
                    if by_person:
                        owned["person_at"] = self.now()
                return notes, target
            st["owned"] = {"project_id": target.project_id, "task_id": target.task_id, "label": target.label,
                           "since": self.now(), "pending": True, "previous": st.get("owned"),
                           "tickets": covered, "key": key, "project": mapping.project}
            if by_person:
                st["owned"]["person_at"] = self.now()
            # Saved before starting, so a hook killed mid-start still leaves a timer the watchdog will stop.
            self.state.flush(st)
            self.spawn_watchdog()
            self.tracker.start(target)
            self.tracker.give_back((st.get("opened") or {}).pop("front", None))
        except TrackerError as e:
            # A failed start may still have taken effect (a timeout); the next status check settles it.
            return self._error(st, e, errors_once), None
        st["owned"].pop("pending")
        st.pop("wanted", None)
        self._left(st, st["owned"].pop("previous"), covered)
        self.log.add("start", label=target.label, project_id=target.project_id, task_id=target.task_id,
                     ticket=ticket, tickets=covered or None, previous=status.label if status.tracking else None)
        return [f"{self._title()}: tracking {target.label}"] + notes, target

    def _not_started(self, st: dict, status: TimerStatus, starter: Optional[dict]) -> Optional[str]:
        """Why an agent may not take a timer timelog doesn't own: the person set it, the person's prompt in the
        starter session was too long ago, or the timer was stopped since that prompt."""
        if st.get("owned"):
            return None
        if status.tracking:
            reason = "set"
        elif starter is None or self.now() - (starter.get("last_prompt") or 0) > AGENT_START_SECONDS:
            reason = "late"
        elif (st.get("stops") or 0) > (starter.get("stops_seen") or 0):
            reason = "stopped"
        else:
            return None
        return NOT_STARTED[reason] + HANDOVER

    @staticmethod
    def _count_stop(st: dict) -> None:
        """Record that the timer stopped; an agent never restarts it for a session prompted before this."""
        st["stops"] = (st.get("stops") or 0) + 1

    def _stop_owned(self, st: dict, reason: str, seen: bool = True, once: bool = True) -> List[str]:
        """Stop the timer timelog started; when nobody sees the result (watchdog, session end), a failure is kept
        on the owned timer for the person's next prompt, switch or stop."""
        if not st.get("owned"):
            return []
        try:
            label = st["owned"]["label"]
            with self._own_stop():
                try:
                    self._reconcile(st, self._status(st))
                except NotRunning:
                    return [f"{self._title()} is closed, so {label} had already stopped."]
            owned = st.get("owned")
            if not owned:
                return []
            self.tracker.stop()
        except TrackerError as e:
            if not seen and st.get("owned"):
                st["owned"]["stop_failed"] = str(e)
            return self._error(st, e, once=once, seen=seen)
        st.pop("owned")
        self._left(st, owned, [])
        self.log.add("stop", label=owned["label"], reason=reason)
        return [f"{self._title()}: stopped {owned['label']} ({reason})"]

    def _target(self, st: dict, mapping: Mapping, ticket: Optional[str],
                task_ref: Optional[str]) -> Tuple[Optional[Target], List[str]]:
        notes: List[str] = []
        project = self._project(st, mapping.project)
        task: Optional[Task] = None
        if task_ref:
            task = self._task_named(st, project, task_ref)
            if task is None:
                raise TrackerError(f"No task '{task_ref}' in {project.name}.")
        elif ticket:
            task = self._task_for_ticket(st, project, ticket)
            if task is None:
                notice = self._once(st, f"noticket:{project.id}:{ticket}",
                                    f"timelog: no task in {project.name} starts with {ticket}. "
                                    "Ask the agent to create one (timelog create_task).")
                notes += notice
                if notice and self.tracker.can_create_tasks():
                    self._for_agent.append(NO_TASK_AGENT.format(project=project.name, tracker=self._title(),
                                                                ticket=ticket))
        if task is None and not task_ref and mapping.default_task:
            task = self._task_named(st, project, mapping.default_task)
            if task is None:
                notes += self._once(st, f"nodefault:{project.id}",
                                    f"timelog: default task '{mapping.default_task}' isn't in {project.name}.")
        if task is None and project.requires_task:
            notes += self._once(st, f"needtask:{project.id}:{ticket}",
                                f"timelog: {project.name} needs a task for every entry and none matched, "
                                "so the timer was not changed.")
            return None, notes
        label = project.name + (f" / {task.name}" if task else "")
        return Target(project.id, task.id if task else None, label), notes

    def _day(self) -> str:
        return datetime.fromtimestamp(self.now()).strftime("%Y-%m-%d")

    def _shared(self, st: dict) -> dict:
        """Today's shared-task creations by name: in flight (for at most two minutes), failed, or made."""
        day, now = self._day(), self.now()
        st["shared"] = {k: e for k, e in (st.get("shared") or {}).items()
                        if e.get("day") == day and now - e.get("creating", now) < 120}
        return st["shared"]

    def _once(self, st: dict, key: str, message: str) -> List[str]:
        if self._quiet:
            return []
        day = self._day()
        notices = {k: v for k, v in (st.get("notices") or {}).items() if v == day}
        st["notices"] = notices
        if key in notices:
            return []
        notices[key] = day
        return [message]

    def _projects(self, st: dict, fresh: bool = False) -> List[Project]:
        cache = st.setdefault("cache", {})
        entry = cache.get("projects")
        if fresh or not entry or self.now() - entry["at"] > CACHE_SECONDS:
            entry = cache["projects"] = {"at": self.now(), "items": [asdict(p) for p in self.tracker.projects()]}
        return [Project(**p) for p in entry["items"]]

    def _project(self, st: dict, ref: str) -> Project:
        for fresh in (False, True):
            for p in self._projects(st, fresh):
                if p.id == str(ref) or p.name.lower() == str(ref).lower():
                    return p
        names = ", ".join(p.name for p in self._projects(st))
        raise TrackerError(f"No project named '{ref}'. Projects: {names}")

    def _tasks(self, st: dict, project_id: str, fresh: bool = False) -> List[Task]:
        cache = st.setdefault("cache", {}).setdefault("tasks", {})
        entry = cache.get(project_id)
        if fresh or not entry or self.now() - entry["at"] > CACHE_SECONDS:
            entry = cache[project_id] = {"at": self.now(), "items": [asdict(t) for t in self.tracker.tasks(project_id)]}
        return [Task(**t) for t in entry["items"]]

    def _find_task(self, st: dict, project: Project, match: Callable[[Task], bool]) -> Optional[Task]:
        found = next((t for t in self._tasks(st, project.id) if match(t)), None)
        entry = st["cache"]["tasks"][project.id]
        if found is None and self.now() - entry["at"] > RECHECK_SECONDS:
            found = next((t for t in self._tasks(st, project.id, fresh=True) if match(t)), None)
        return found

    def _task_for_ticket(self, st: dict, project: Project, ticket: str) -> Optional[Task]:
        return self._find_task(st, project, lambda t: _starts_with_ticket(t.name, ticket))

    def _task_named(self, st: dict, project: Project, ref: str) -> Optional[Task]:
        ref_l = str(ref).strip().lower()
        return self._find_task(st, project, lambda t: t.id == str(ref).strip() or t.name.strip().lower() == ref_l)
