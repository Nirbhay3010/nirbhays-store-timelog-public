---
name: setup
description: Set up or check timelog, which keeps the person's time tracker (Hubstaff) on the ticket they work on with the agent. Use when the person asks to set up time tracking, map a folder or repo to a Hubstaff project, add a Hubstaff token, see what is being tracked, turn logging off or on for a chat, a folder or the day, or asks why the timer did or didn't switch.
---

# timelog setup

timelog moves the person's time tracker from their prompts: a prompt in a mapped folder starts or switches the timer to that folder's project, and to the task named after the ticket in the prompt or the git branch. Only the sessions working on the timer's project keep it running. By default it stops 5 minutes after their agents have all finished answering (`done_minutes`), after 15 minutes with no activity in them (`idle_minutes`), or 30 minutes after the person's last prompt in them (`unattended_minutes`); all are settings in `~/.config/timelog/config.json`. If another project's agents are still working on tickets when one of these comes due, the timer moves to those tickets instead. A prompt in an unmapped folder never stops it. Agent activity alone never starts it. Prompts from `claude -p` or SDK runs, `/loop` and scheduled fires, and messages Claude Code delivers as prompts (background task results, subagent and other-session messages) count only as activity.

The time follows the repos you change files in: after you edit files or run a git write (`commit`, `push` and the like) in another mapped repo, the person's next prompt moves the time to that repo's project, so don't call `switch` for it (a `switch` pins the session, which stops this). Changes in two projects within `idle_minutes` make that prompt ask which project gets the time.

When tickets are worked on in parallel in one project, from separate sessions or from one prompt that names several, the timer goes to one shared task named after all of them (`UI-2750 + UI-2751`); with work in two projects in progress (a live session in each, with or without tickets; a session switched to a project or task counts for that project), the person is asked which project gets the time.

The timelog MCP tools do the work: `status`, `projects`, `tasks`, `map_folder`, `switch`, `describe`, `create_task`, `stop`, `set_logging`, `today`. This skill's base directory is shown when it loads; the command line tool is `python3 <base directory>/../../scripts/timelog`.

## Check

1. Run `python3 <base directory>/../../scripts/timelog doctor` and show the result.
2. If Hubstaff is only closed, that's fine: timelog opens it when it needs to start the timer. If it's open and still can't be reached, ask the person to check that they are signed in.

## Map folders

For each folder the person names (default: the current working folder):

1. Call `projects` and agree the project with the person.
2. Ask which ticket prefixes are used there (for example UI, QA, DB for one client; MOB for another). Prefixes stop false matches such as "GPT-5".
3. If the project needs a task for every entry (the project list says so), ask for a default task for work without a ticket.
4. Call `map_folder` with `project`, `folder`, `ticket_prefixes` and `default_task`. For a git repo, offer `remote: true`: it maps the repo owner from the `origin` URL (for example `Initech-Software`), so every clone and worktree of that owner's repos is covered.

The deepest mapped folder wins, then a remote rule (`owner/repo` beats `owner`), so a client folder and a repo inside it can map to different projects.

When timelog says a folder isn't mapped, read the repo's git remote and README, call `projects`, pick the closest project and ask the person to confirm it before calling `map_folder` with that folder as `folder`.

## What not to log

Only mapped folders are logged. Ask the person whether anything they work on should never be, such as their own projects inside a mapped folder. The person decides; call `set_logging` when they say so:

- "This is personal", "don't log this": `on: false`. This chat is off until they ask again.
- "Never log this folder" or "nothing from my own GitHub account": `on: false` with `scope: "folder"`, plus `folder`, or `remote: true` for every repo of that repo's git owner. It is saved as `personal` in the config; mapping the same folder again removes it.
- "No more logging today": `on: false` with `scope: "today"`.
- "Log this": `on: true`, with the same `scope` they turned off.

Work that is off never starts the timer or opens Hubstaff.

## Tasks for tickets

When a ticket has no task, the timer runs on the project and timelog says so once. To create tasks from tickets, the person stores a Hubstaff personal access token (Hubstaff: Account, Personal access tokens) with the `hubstaff:read`, `hubstaff:write`, `tasks:read` and `tasks:write` scopes; the Tasks scopes are needed for projects linked to Hubstaff Tasks. Give them this command with `<base directory>` resolved to an absolute path; they run it in a normal terminal (not through Claude Code), where the token is read with a hidden prompt:

```
python3 <base directory>/../../scripts/timelog auth hubstaff
```

Never ask the person to paste the token into the chat. After that, `create_task` with the ticket and its real title creates the task, and the timer moves to it. The token also lets timelog create and rename shared tasks for tickets worked on in parallel.

## Explain what happened

Call `status` for the current timer, the ticket timelog thinks is being worked on, and minutes until it stops. Call `today` for time timelog tracked today and recent errors. The local log is `~/.config/timelog/log.jsonl`; it never contains prompt text.

These explain most surprises:
- `hands_off` is true: the person started or changed the timer by hand, so timelog leaves it alone until a prompt names a ticket or the person runs `switch`.
- `paused` is true: the person stopped the timer (or Hubstaff did), so prompts and agents don't start it again today. Call `switch` with `resume: true` only when the person asks to start the timer; starting it in Hubstaff or `timelog switch` in their own terminal works too.
- `chats_not_logged` or `personal` lists this chat or folder: the person said not to log it. Call `set_logging` with `on: true` only when they ask.
- `waiting_for_tracker` is true: Hubstaff was closed or didn't answer. timelog opened it, at most once an hour, and starts the timer when it's ready. If that takes more than a minute or two, it's probably signed out.
- The timer was stopped by hand and work goes on: timelog leaves it off and shows one desktop notification after `check_minutes` (5). `notify: false` in the config turns notifications off, and `trackers.hubstaff.open: false` stops timelog from opening Hubstaff.
- Your `switch` or `stop` was refused: an agent may change the timer only within 30 minutes of the person's last prompt in its folder, not while their last prompt was in another folder whose work the timer is on, and only a timer timelog started. `switch` may also start a stopped timer within 2 minutes of that prompt, unless someone stopped it since; after the person stopped it, only with `resume: true` when they asked. A ticket from another folder's project needs `project`. Tell the person; don't retry through the command line, which counts as the agent too.
- `working_on.folder` is not the session's folder: the agent changed files in that repo, so the session's time goes to its project. Once those changes are older than `idle_minutes`, or the person names a ticket of the session's folder, the time goes back there at the person's next prompt; a `switch` pin wins over both.
- `working_on.pinned` is set: a `switch` pinned a ticket, a set of tickets, a project or a task, and it holds until a prompt names a different ticket. A set holds while prompts name all of it or one of its tickets.
- The timer is on a project with no ticket while you work on tickets (timelog asks once per session and folder): call `switch` with `tickets` set to all of them. Several share one task, which timelog creates; for a single ticket with no task, call `create_task` first.
- `waiting_for_project_choice` is set: work in two projects is in progress and nobody has said which gets the time. Ask the person, then call `switch` with only `project`; the same call changes an earlier answer (`chosen_project`). `in_progress` lists only ticket work, by project, so a project with work but no ticket appears in the question and not there.
