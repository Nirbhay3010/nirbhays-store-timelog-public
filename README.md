# timelog

Keeps your time tracker on the ticket you are working on with a coding agent. Hubstaff is the first tracker, and Claude Code is the first agent.

- **Your prompt moves the timer.** A prompt in a mapped folder starts or switches it to that folder's project. If the prompt or the git branch names a ticket (`UI-2670`), the timer goes to the task named after it.
- **The time follows the repos the agent changes.** When the agent edits files or runs a git write (`commit`, `push` and the like) in another mapped repo, your next prompt moves the time to that repo's project. A session that changed files in two projects counts in both, so your next prompt asks once which gets the time. Changes older than `idle_minutes` stop counting, and a ticket you name decides. Tickets stay with their project and come back when the work does. A `switch` pin wins. Changes in an unmapped repo leave the time where it is, and the agent asks you once whether to map that repo. Edits made with the agent's edit tools and git writes count; reads, other shell commands, and files outside any mapped folder or git repo count for nothing.
- **Agent activity only keeps it alive.** A background agent can't start the timer or pull it off your meeting. Prompts from scripts (`claude -p`, the Agent SDKs, or anything run with `TIMELOG_AUTOMATED=1`) count as activity too, and so do prompts Claude Code sends by itself: `/loop` and scheduled task fires, background task results, and messages from subagents and other sessions. Claude Code sends a scheduled task's prompt just like a typed one, so when an agent schedules a prompt (`CronCreate` or `ScheduleWakeup`), timelog keeps a short hash of it for eight days and treats that exact text, sent in the same folder, as the agent's. For a schedule timelog didn't see being made (say, before it was installed), Claude Code's transcript marks each fire, so from its second fire in a session on, it counts as the agent's. Typing a scheduled prompt's exact text yourself counts as the agent's too.
- **Tickets in parallel share one task.** A ticket is in progress while a session that names it is open and has been active in the last 15 minutes. A prompt that names several tickets puts all of them in progress; naming one of them next keeps the set, and naming a different ticket alone replaces it. Any mention counts, so to track one of them alone, run `switch` with that ticket; `switch` with several tickets (`switch UI-2750 UI-2751`) sets the set. When two or more tickets of one project are in progress, the timer goes to one task named after all of them (`UI-2750 + UI-2751`), created if needed (this needs a token, see below), and the agent is asked to add a short description (`UI-2750 + UI-2751: job title, phone search`). As sessions end or go idle, the timer follows the tickets still in progress. Without a token, the ticket you typed about last is tracked alone.
- **Two projects at once: you choose.** A Hubstaff task belongs to one project, so when work in two projects is in progress the timer stays put and the agent asks you which project gets the time. Work counts with or without a ticket while a session you prompted in the last 30 minutes (`unattended_minutes`) has been active in the last 15 (`idle_minutes`) and its agent hasn't waited 5 minutes for you (`done_minutes`); a session switched to a project or task counts for that project. Your answer holds for prompts in every session, switched ones included, until only one project has work in progress or timelog stops the timer; then the next prompt asks again. After you stop the timer yourself, prompts neither ask nor start it that day. A `switch` to another project changes the answer.
- **Linear comments.** When the timer leaves a ticket after 10 or more minutes on it (`comment_minutes`; 0 turns this off), the agent that worked on it is asked, once, to post a 1-2 line comment on the Linear ticket saying what was done and roughly how long. It uses its own Linear tools; timelog never calls Linear.
- **It stops when the work is done.** Only the sessions working on the timer's project count: it stops 5 minutes after their agents have all finished answering (`done_minutes`; 0 turns this off), after 15 minutes with no activity in them (`idle_minutes`), 30 minutes after your last prompt in them even if an agent is still working (`unattended_minutes`), or when the project's last session closes. If another project's agents are still working on tickets then, the timer moves to those tickets instead. Chats in unmapped folders or in other projects' folders never keep it running or stop it. It only ever stops a timer it started. If Hubstaff can't be reached to stop it, timelog keeps trying and, if the timer is still running, tells you on your next prompt, `switch` or `stop`.
- **You decide what is logged.** Tell the agent "this is personal" and that chat is off until you say "log this": it can't start the timer or open Hubstaff, and a timer running for it stops or moves to your other work in progress. "Never log this folder" (or every repo of a GitHub account) keeps timelog out of it for good, and "no more logging today" turns everything off until tomorrow. Only mapped folders are logged in the first place. When a logged chat changes files in a repo you marked personal, the agent asks you once whether to stop logging that chat. `timelog log off` and `timelog log on` do the same from a terminal.
- **It opens Hubstaff when it's closed.** If a prompt should start the timer and Hubstaff isn't running, timelog opens it in the background and starts the timer once it's ready. Unmapped, personal and turned-off work never opens it, and neither do background agents or scripts. Close it again within the hour and timelog takes that as your stop. `trackers.hubstaff.open` set to `false` turns this off.
- **It checks that time is really being logged.** While you work, a small background process looks at the timer every minute. If Hubstaff was closed or crashed, it opens it and restarts the timer; if a start failed, it tries again. If the timer was stopped by hand it stays off, and after 5 minutes of work going on without it (`check_minutes`) you get one desktop notification. You also get one if Hubstaff can't be made ready, for example when it's signed out. `notify` set to `false` turns the notifications off.
- **Your hand wins.** If you start or change the timer yourself, timelog leaves it alone until you name a ticket in a prompt or run `timelog switch`.
- **Your stop sticks for the day.** If you stop the timer (in Hubstaff, with `timelog stop`, or by asking the agent), it stays off for the rest of the day; Hubstaff stopping it while you work counts the same. A stop timelog only finds when its own stop is due anyway (the Mac slept, say) doesn't keep it off. Prompts don't restart it, even ones naming a ticket, and agents can't either. It starts again when you start it in Hubstaff, run `timelog switch`, or ask the agent to start the timer. Each session is told once that it's off, and again after a break. timelog's own stops (idle, done, sessions closed) don't keep it off.
- **Each prompt says where its time goes.** After a prompt that names no ticket, the agent is told which task the timer is on (not while you are choosing, or have chosen, between two projects). If the work belongs to another ticket, or to another project whose files it doesn't change, the agent calls `switch` itself; if it can't tell, it asks you where to log the time.
- **Agents switch for their own folder.** The agent's `switch` and `stop` tools work within 30 minutes of your last prompt in the agent's folder, and only on a timer timelog started. They are refused while your last prompt was in another folder whose work the timer is on. `switch` can start a stopped timer, but only within 2 minutes of your prompt (so approving a daily plan can start the day's first ticket), and not if the timer was stopped after that prompt or is one you set. After you stop the timer, an agent's `switch` is refused unless you asked it to start the timer. `timelog switch`, `timelog stop` and `timelog event prompt` run from Claude Code's shell (including your own `!` commands) count as the agent; run them in a normal terminal to act as yourself. These rules stop mistakes, not a determined agent: anything with a shell can drive the Hubstaff app directly.
- **`switch` sticks.** A ticket, set of tickets, project or task set with `switch` holds until a prompt names a different ticket. A pinned set holds while prompts name all of it or one of its tickets, and is released by a ticket outside it or a different subset.
- **No ticket, the agent is asked.** When a prompt leaves the timer on a project with no ticket, timelog asks the agent, once per session and folder, to `switch` to the tickets it is working on, so the time lands on their task.
- **Unmapped folders:** a prompt in one leaves timelog's timer where it is and tells you once how to map the folder. The agent is asked, once per folder, whether you want it tracked; it suggests a project from the repo and maps the folder only after you say yes.
- **Your editor stays in front.** Hubstaff brings its window to the front when its timer starts, where its screenshots would show the tracker instead of your work. On macOS timelog puts the app you were in back in front straight away (`trackers.hubstaff.keep_focus`; `false` turns this off).
- **Never breaks a prompt.** The prompt hook normally takes about half a second; if Hubstaff can't be reached, you see the error once a day and your prompt goes through.
- **Never stores prompt text.** Only short hashes of scheduled prompts. Everything stays on your machine in `~/.config/timelog/`.

## Install (Claude Code)

Claude Code clones plugins over SSH. If your GitHub account has no SSH key, set `CLAUDE_CODE_PLUGIN_PREFER_HTTPS=1` before starting Claude Code (for example, add `export CLAUDE_CODE_PLUGIN_PREFER_HTTPS=1` to your shell profile).

In Claude Code:

```
/plugin marketplace add Nirbhay3010/nirbhays-store-public
/plugin install timelog@nirbhays-store
```

You need `python3` 3.9 or newer, and the Hubstaff desktop app installed and signed in. timelog runs on macOS and Linux (not Windows). On Linux, point it at the app's `HubstaffCLI` with `"trackers": {"hubstaff": {"cli": "/path/to/HubstaffCLI"}}` in `~/.config/timelog/config.json`, or the `HUBSTAFF_CLI` environment variable.

Then ask Claude to "set up timelog" (the `/timelog:setup` skill). It finds the `timelog` command for your install and maps your folders to Hubstaff projects, for example:

```
timelog map --folder ~/work/Initech --project Initech --prefixes UI,QA,DB
timelog map --folder ~/work/Globex --project "Globex Mobile Automations" --prefixes MOB --default-task "General"
```

Optional: to have tasks created from tickets, store a Hubstaff personal access token in a normal terminal (not in the chat). Give it the `hubstaff:read`, `hubstaff:write`, `tasks:read` and `tasks:write` scopes: projects linked to Hubstaff Tasks get their tasks created there, which takes about ten seconds to reach the timer. The setup skill prints the exact command; it is read with a hidden prompt and saved in a file only you can read.

```
timelog auth hubstaff
```

## Update

Updates are not automatic. To get the latest version, run this in a terminal and restart Claude Code:

```
claude plugin marketplace update nirbhays-store
claude plugin update timelog@nirbhays-store
```

## Commands

`timelog` is `python3 <plugin folder>/scripts/timelog`, where the plugin folder is under `~/.claude/plugins/cache/nirbhays-store/timelog/` (the setup skill prints the exact path). To have it on your PATH (and for other agents), install it with `uv tool install git+https://github.com/Nirbhay3010/nirbhays-store-timelog-public` or `pipx install git+https://github.com/Nirbhay3010/nirbhays-store-timelog-public`.

| Command | Does |
|---|---|
| `status [--json]` | The timer, what timelog thinks you work on, the mappings |
| `switch [TICKET ...] [--project P] [--task T]` | Point the timer by hand; each TICKET is one ticket ID, and several go to their shared task. It holds until a prompt names another ticket. With only `--project`, answers timelog's question of which project gets the time |
| `stop` | Stop the timer (from Claude Code's shell, only timelog's own timer) |
| `log off\|on [--folder [D]] [--remote [OWNER[/REPO]]] [--today]` | Turn logging off or on: for the chat you typed in last, for a folder or a git owner's repos for good, or for the rest of today |
| `map --project P [--folder D] [--prefixes A,B] [--default-task T]` | Map a folder |
| `map --remote [OWNER[/REPO]] --project P [--prefixes A,B] [--default-task T]` | Map every clone and worktree of a git owner's repos, or of one repo, by the `origin` URL (default: this repo's owner) |
| `projects`, `tasks PROJECT [--query Q]` | Look things up |
| `today` | Time timelog tracked today, by task |
| `auth [TRACKER]` | Store the tracker's token (e.g. `auth hubstaff`) so tasks can be created |
| `doctor` | Check the setup |
| `event prompt\|activity\|end --agent A --session S --cwd D [--text T]` | Report an event from any agent; `--text -` reads the prompt from stdin |
| `mcp` | Run the MCP server on stdio |

Settings live in `~/.config/timelog/config.json` (`$TIMELOG_HOME` moves the folder): `tracker`, `idle_minutes` (15), `unattended_minutes` (30), `done_minutes` (5), `comment_minutes` (10), `check_minutes` (5), `notify` (true), `mappings` (folders; the deepest wins), `remotes` (a git owner such as `Initech-Software`, or `owner/repo`, matched against `origin` when no folder mapping holds the folder; `owner/repo` beats `owner`), `personal` (folders and remotes that are never logged; at the same level they beat a mapping), and per-tracker options such as `trackers.hubstaff.organization`, `trackers.hubstaff.cli`, `trackers.hubstaff.keep_focus` (true) or `trackers.hubstaff.open` (true).

## Other agents

Any agent that runs hooks can drive timelog with the generic event command. It never fails or blocks the caller:

```
printf %s "$PROMPT" | timelog event prompt --agent cursor --session "$SESSION_ID" --cwd "$PWD" --text -
timelog event activity --agent cursor --session "$SESSION_ID" --cwd "$PWD"
timelog event end --agent cursor --session "$SESSION_ID" --cwd "$PWD"
```

These events can't say when the agent is waiting for you, so for other agents the done stop doesn't apply and the idle stop ends the timer.

Any agent that speaks MCP gets the tools by running `timelog mcp` as a stdio server.

## Adding a tracker

Write one file in `timelog/trackers/` that subclasses `Tracker` (`trackers/base.py`) and implements `status`, `start`, `stop`, `projects` and `tasks`. If it can create tasks, also implement `can_create_tasks`, `create_task`, `rename_task` and `create_task_help`. If it needs a stored token, set `secret_prompt` and implement `save_secret`; `timelog auth <name>` then works for it. If its app can be closed, raise `NotRunning` when it is and implement `open`, which starts it without waiting (and `give_back`, if the app takes the screen); raise `Unreachable` for other failures that may pass by themselves. Then add one line to `REGISTRY` in `trackers/__init__.py`, or set `"tracker": "your.module:YourTracker"` to keep it outside this package. Add a test class to `tests/test_tracker_contract.py` that subclasses `TrackerContract`; every tracker passes the same suite.

## Adding an agent

Write one file in `timelog/agents/` that subclasses `AgentAdapter` (`agents/base.py`). `parse()` turns the agent's hook payload into a `prompt`, `activity` or `end` event (an activity with `waiting` set when the agent's turn ends, which the done stop needs), `automated()` says when a prompt didn't come from the person typing (a script, a scheduled fire, or a message the agent delivered to itself), `fired_before()` (optional) says when the agent's own records, such as its transcript, show a schedule sent this prompt before, and `render()` says what to print back (by default every message as plain text; `agents/claude_code.py` overrides it to keep the person's messages apart from the agent's instructions). Add it to `REGISTRY` in `agents/__init__.py` and point the agent's hooks at `timelog hook <name>`. `agents/claude_code.py` is the example.

## Tests

From the repo root:

```
python3 -m unittest discover -s tests -t . -v
```
