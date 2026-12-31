from __future__ import annotations

import json
import shutil
import tempfile
import unittest
from pathlib import Path

from timelog.agents import get_adapter
from timelog.agents.claude_code import TRANSCRIPTS_KEEP, fired_keys
from timelog.model import ACTIVITY, END, PROMPT, Reply
from timelog.rules import prompt_key

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "claude_code"


def fixture(name: str) -> dict:
    return json.loads((FIXTURES / name).read_text())


def typed_row(text: str) -> dict:
    """A transcript row for a prompt the person typed, as Claude Code 2.1.353 writes it."""
    return {"type": "user", "promptSource": "sdk", "turnOrigin": "human",
            "message": {"role": "user", "content": [{"type": "text", "text": text}]}}


def fired_row(text: str) -> dict:
    """A transcript row for a prompt a schedule fired, as Claude Code 2.1.353 writes it."""
    return {"type": "user", "isMeta": True, "promptSource": "system", "wakeupSource": "schedule_wakeup",
            "turnOrigin": "scheduled", "message": {"role": "user", "content": text}}


def write_transcript(path: Path, rows: list) -> None:
    with open(path, "w") as f:
        f.writelines(json.dumps(r) + "\n" for r in rows)


class ClaudeCodeTest(unittest.TestCase):
    def setUp(self):
        self.adapter = get_adapter("claude-code")

    def tmpdir(self) -> Path:
        tmp = Path(tempfile.mkdtemp(prefix="timelog-transcript-"))
        self.addCleanup(shutil.rmtree, tmp, True)
        return tmp

    def test_only_a_call_about_to_set_logging_is_asking(self):
        call = dict(fixture("post_tool_use.json"), hook_event_name="PreToolUse",
                    tool_name="mcp__plugin_timelog_timelog__set_logging", tool_input={"on": False})
        ev = self.adapter.parse(call, 0)
        self.assertEqual((ev.kind, ev.asking), (ACTIVITY, True))
        self.assertFalse(self.adapter.parse(dict(call, hook_event_name="PostToolUse"), 0).asking)
        self.assertFalse(self.adapter.parse(dict(call, tool_name="Bash"), 0).asking)

    def test_a_scheduling_tool_call_carries_the_key_of_the_prompt_it_scheduled(self):
        cron = fixture("post_tool_use_cron_create.json")
        key = prompt_key(cron["tool_input"]["prompt"])
        self.assertEqual(self.adapter.parse(cron, 0).scheduled, key)
        wakeup = dict(cron, tool_name="ScheduleWakeup", tool_input={"delaySeconds": 600, "prompt": "check CI"})
        self.assertEqual(self.adapter.parse(wakeup, 0).scheduled, prompt_key("check CI"))
        for other in (fixture("post_tool_use.json"), dict(cron, tool_input={"cron": "* * * * *"}),
                      dict(cron, tool_input="CronCreate"), dict(cron, hook_event_name="PostToolUseFailure")):
            self.assertEqual(self.adapter.parse(other, 0).scheduled, "")

    def test_a_prompt_a_schedule_fired_before_is_known_from_the_transcript(self):
        tmp = self.tmpdir()
        path = tmp / "t.jsonl"
        review = "Hubstaff screenshot review (runs every 2 hours)."
        write_transcript(path, [typed_row("set up the review"), fired_row(review),
                                typed_row('the field "wakeupSource" in a typed prompt'), {"type": "queue-operation"}])
        prompt = dict(fixture("user_prompt_submit.json"), transcript_path=str(path))
        cache: dict = {}
        self.assertTrue(self.adapter.fired_before(dict(prompt, prompt=f"  {review}\n"), cache, 0))
        for text in ("set up the review", 'the field "wakeupSource" in a typed prompt', "something new"):
            self.assertFalse(self.adapter.fired_before(dict(prompt, prompt=text), cache, 0), text)
        self.assertFalse(self.adapter.fired_before(dict(prompt, transcript_path=str(tmp / "gone.jsonl")), cache, 0))
        self.assertTrue(self.adapter.fired_before(dict(prompt, prompt=review), cache, 0), "known from an earlier read")
        self.assertNotIn("Hubstaff", json.dumps(cache), "only keys are kept, never the text")

    def test_a_read_starts_where_the_last_complete_row_ended(self):
        path = self.tmpdir() / "t.jsonl"
        write_transcript(path, [fired_row("first")])
        keys, end, inode = fired_keys(str(path), 0, -1)
        self.assertEqual((keys, end), ([prompt_key("first")], path.stat().st_size))
        with open(path, "a") as f:
            f.write(json.dumps(fired_row("second")) + "\n" + json.dumps(fired_row("half")))
        keys, later, _ = fired_keys(str(path), end, inode)
        self.assertEqual(keys, [prompt_key("second")], "only the rows after end, and no half-written row")
        with open(path, "a") as f:
            f.write("\n")
        self.assertEqual(fired_keys(str(path), later, inode)[:2], ([prompt_key("half")], path.stat().st_size))
        write_transcript(path, [fired_row("new")])
        self.assertEqual(fired_keys(str(path), path.stat().st_size + 1, inode)[0], [prompt_key("new")],
                         "shorter: read again")
        replaced = path.with_name("other.jsonl")
        write_transcript(replaced, [fired_row("replaced"), typed_row("x" * 400)])
        replaced.replace(path)
        self.assertEqual(fired_keys(str(path), 10, inode)[0], [prompt_key("replaced")], "replaced: read again")
        path.write_text("")
        self.assertEqual(fired_keys(str(path), 0, -1)[:2], ([], 0))

    def test_only_a_prompt_row_a_schedule_fired_counts_and_odd_rows_are_skipped(self):
        path = self.tmpdir() / "t.jsonl"
        odd = [dict(fired_row("x"), message=None), dict(fired_row("x"), message="text"),
               dict(fired_row("x"), message={"content": [{"type": "text", "text": 5}]}), ["list"], "string",
               dict(fired_row("reply"), type="assistant"), dict(fired_row("other"), wakeupSource="something_else")]
        write_transcript(path, odd + [dict(fired_row(""), message={"content": [{"type": "text", "text": "listed"}]})])
        self.assertEqual(fired_keys(str(path), 0, -1)[:2], ([prompt_key("listed")], path.stat().st_size))

    def test_a_malformed_cache_entry_counts_as_none(self):
        path = self.tmpdir() / "t.jsonl"
        write_transcript(path, [fired_row("job")])
        payload = dict(fixture("user_prompt_submit.json"), transcript_path=str(path), prompt="job")
        for entry in ({"end": [1], "inode": 1, "keys": []}, {"end": 5, "inode": 1, "keys": 5},
                      {"end": -3, "inode": 1, "keys": []}, {"end": 1, "inode": "x", "keys": [1]}, "junk", None):
            cache = {str(path): entry, "/other": {"at": "x"}}
            self.assertTrue(self.adapter.fired_before(payload, cache, 1.0), entry)
            self.assertEqual(cache[str(path)]["keys"], [prompt_key("job")])

    def test_the_transcript_cache_keeps_the_newest_transcripts(self):
        tmp = self.tmpdir()
        cache: dict = {}
        for i in range(TRANSCRIPTS_KEEP + 3):
            path = tmp / f"{i}.jsonl"
            write_transcript(path, [fired_row(f"job {i}")])
            payload = dict(fixture("user_prompt_submit.json"), transcript_path=str(path), prompt=f"job {i}")
            self.assertTrue(self.adapter.fired_before(payload, cache, float(i)))
        self.assertEqual(len(cache), TRANSCRIPTS_KEEP)
        self.assertNotIn(str(tmp / "0.jsonl"), cache)

    def test_each_hook_maps_to_its_kind(self):
        expected = {
            "user_prompt_submit.json": PROMPT,
            "post_tool_use.json": ACTIVITY,
            "stop.json": ACTIVITY,
            "session_start.json": ACTIVITY,
            "session_end.json": END,
        }
        for name, kind in expected.items():
            with self.subTest(name=name):
                ev = self.adapter.parse(fixture(name), 5.0)
                self.assertEqual((ev.kind, ev.agent, ev.session, ev.ts), (kind, "claude-code", "6f1c2a9e-sess-a", 5.0))

    def test_touched_is_what_a_tool_call_changed(self):
        payload = dict(fixture("post_tool_use.json"), cwd="/w/home", tool_name="Edit",
                       tool_input={"file_path": "src/a.py"})
        self.assertEqual(self.adapter.parse(payload, 0).touched, ("/w/home/src/a.py",))
        cases = {
            ("Write", "file_path", "/r/b.md"): ("/r/b.md",),
            ("NotebookEdit", "notebook_path", "/r/n.ipynb"): ("/r/n.ipynb",),
            ("Bash", "command", "git -C /r commit -m x"): ("/r",),
            ("Bash", "command", "git -C /r log -1"): (),
            ("Read", "file_path", "/r/a.py"): (),
            ("Edit", "file_path", 7): (),
        }
        for (tool, field, value), want in cases.items():
            with self.subTest(tool=tool, value=value):
                ev = self.adapter.parse(dict(payload, tool_name=tool, tool_input={field: value}), 0)
                self.assertEqual(ev.touched, want)
        self.assertEqual(self.adapter.parse(dict(payload, tool_input=None), 0).touched, ())
        self.assertEqual(self.adapter.parse(dict(payload, tool_name=["Edit"]), 0).touched, ())
        for hook in ("PostToolUseFailure", "Stop"):
            with self.subTest(hook=hook):
                self.assertEqual(self.adapter.parse(dict(payload, hook_event_name=hook), 0).touched, ())

    def test_prompt_text_only_on_prompts(self):
        self.assertIn("ui-2670", self.adapter.parse(fixture("user_prompt_submit.json"), 0).text)
        payload = dict(fixture("stop.json"), prompt="UI-1")
        self.assertEqual(self.adapter.parse(payload, 0).text, "")

    def test_clear_ends_the_session_but_the_work_continues(self):
        ev = self.adapter.parse(dict(fixture("session_end.json"), reason="clear"), 0)
        self.assertEqual((ev.kind, ev.continues), (END, True))
        self.assertFalse(self.adapter.parse(fixture("session_end.json"), 0).continues)

    def test_headless_and_sdk_runs_are_automated(self):
        payload = fixture("user_prompt_submit.json")
        self.assertTrue(self.adapter.automated(payload, {"CLAUDE_CODE_ENTRYPOINT": "sdk-cli"}))
        self.assertTrue(self.adapter.automated(payload, {"CLAUDE_CODE_ENTRYPOINT": "sdk-py"}))
        self.assertTrue(self.adapter.automated(payload, {"CLAUDE_CODE_ENTRYPOINT": "cli", "TIMELOG_AUTOMATED": "1"}))
        self.assertFalse(self.adapter.automated(payload, {"CLAUDE_CODE_ENTRYPOINT": "cli"}))
        self.assertFalse(self.adapter.automated(payload, {"CLAUDE_CODE_ENTRYPOINT": "claude-vscode"}))

    def test_messages_claude_code_delivers_as_prompts_are_not_the_persons(self):
        payload = fixture("user_prompt_submit.json")
        env = {"CLAUDE_CODE_ENTRYPOINT": "claude-vscode"}
        delivered = [
            "<task-notification>\n<task-id>b1</task-id>\n<status>completed</status>\nbuilt UI-2670 and UI-2671",
            "Another Claude session sent a message:\n<agent-message from=\"fork\">done UI-2670</agent-message>",
            "<agent-message from=\"fork\">done UI-2670</agent-message>",
            "<cross-session-message from=\"other\">UI-2670 is merged</cross-session-message>",
            "<system-reminder>\n[SYSTEM NOTIFICATION - NOT USER INPUT]\n<task-notification>UI-2670</task-notification>",
        ]
        for prompt in delivered:
            self.assertTrue(self.adapter.automated(dict(payload, prompt=prompt), env), prompt)

    def test_a_person_mentioning_a_notification_is_still_the_person(self):
        payload = fixture("user_prompt_submit.json")
        env = {"CLAUDE_CODE_ENTRYPOINT": "claude-vscode"}
        typed = [
            "why did the task-notification for UI-2670 never arrive?",
            "the <task-notification> said UI-2670 finished, check it",
            "UI-2670 is done, see:\n<task-notification>pasted</task-notification>",
        ]
        for prompt in typed:
            self.assertFalse(self.adapter.automated(dict(payload, prompt=prompt), env), prompt)

    def test_scheduled_loop_and_cron_fires_are_not_the_persons(self):
        payload = dict(fixture("user_prompt_submit.json"), prompt="check UI-2670 again")
        env = {"CLAUDE_CODE_ENTRYPOINT": "claude-vscode"}
        for source in ("loop_wakeup", "schedule_wakeup"):
            self.assertTrue(self.adapter.automated(dict(payload, source=source), env), source)
        self.assertFalse(self.adapter.automated(payload, env))

    def test_unrelated_hooks_ignored(self):
        self.assertIsNone(self.adapter.parse(fixture("notification.json"), 0))

    def test_missing_session_id(self):
        payload = fixture("stop.json")
        del payload["session_id"]
        self.assertEqual(self.adapter.parse(payload, 0).session, "unknown")

    def test_render_is_system_message_json_or_nothing(self):
        self.assertEqual(self.adapter.render(Reply()), "")
        self.assertEqual(json.loads(self.adapter.render(Reply(["a", "b"]))), {"systemMessage": "a | b"})


class GenericTest(unittest.TestCase):
    def test_parse(self):
        ev = get_adapter("generic").parse({"kind": "prompt", "agent": "cursor", "session": "s", "cwd": "/x", "text": "UI-1"}, 1.0)
        self.assertEqual((ev.kind, ev.agent, ev.session, ev.cwd, ev.text), ("prompt", "cursor", "s", "/x", "UI-1"))

    def test_automated_only_by_opt_in(self):
        self.assertTrue(get_adapter("generic").automated({}, {"TIMELOG_AUTOMATED": "yes"}))
        self.assertFalse(get_adapter("generic").automated({}, {"CLAUDE_CODE_ENTRYPOINT": "sdk-cli"}))

    def test_unknown_kind(self):
        with self.assertRaises(ValueError):
            get_adapter("generic").parse({"kind": "typing"}, 0)

    def test_unknown_adapter(self):
        with self.assertRaises(ValueError):
            get_adapter("nope")

    def test_module_path_adapter(self):
        self.assertEqual(get_adapter("timelog.agents.generic:GenericAdapter").name, "generic")


if __name__ == "__main__":
    unittest.main()
