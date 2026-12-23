"""The CLI and hook entry, run as real subprocesses with recorded Claude Code payloads."""
from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import time
import unittest

from timelog.trackers.fake import FakeTracker

from .helpers import BIN, PROJECTS, T0, TASKS, HomeCase
from .test_agents import fired_row, fixture, typed_row, write_transcript


class CliTest(HomeCase):
    def hook(self, name: str, folder=None, **extra):
        extra.setdefault("transcript_path", str(self.home / "no-transcript.jsonl"))
        payload = dict(fixture(name), cwd=str(folder or self.initech), **extra)
        return self.run_cli("hook", "claude-code", stdin=json.dumps(payload), now=T0)

    def test_prompt_hook_starts_timer_and_prints_system_message(self):
        out = self.hook("user_prompt_submit.json")
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertEqual(json.loads(out.stdout), {"systemMessage": "Fake tracker: tracking Initech / UI-2670 Filters"})
        self.assertEqual(self.fake_state()["timer"], {"tracking": True, "project_id": "1", "task_id": "11"})

    def test_prompt_hook_with_no_ticket_asks_the_agent_for_its_tickets(self):
        out = self.hook("user_prompt_submit.json", prompt="done, start logging")
        context = json.loads(out.stdout)["hookSpecificOutput"]["additionalContext"]
        self.assertIn("the timer is on Initech, not on a ticket", context)
        self.assertIn("call the timelog `switch` tool with all of them", context)

    def test_a_task_notification_is_activity_and_never_moves_the_timer(self):
        prompt = "<task-notification>\n<status>completed</status>\nbuilt UI-2670 and UI-2671\n</task-notification>"
        out = self.hook("user_prompt_submit.json", prompt=prompt)
        self.assertEqual((out.returncode, out.stdout), (0, ""))
        self.assertFalse((self.home / "fake_tracker.json").exists())
        self.assertNotIn("last_person", json.loads((self.home / "state.json").read_text()))

    def test_a_scheduled_fire_is_activity_and_never_moves_the_timer(self):
        out = self.hook("user_prompt_submit.json", prompt="check UI-2670", source="schedule_wakeup")
        self.assertEqual((out.returncode, out.stdout), (0, ""))
        self.assertFalse((self.home / "fake_tracker.json").exists())
        self.assertNotIn("last_person", json.loads((self.home / "state.json").read_text()))

    def test_a_prompt_the_agent_scheduled_never_moves_the_timer_when_it_fires(self):
        self.assertEqual(self.hook("post_tool_use_cron_create.json").stdout, "")
        # Shaped as Claude Code 2.1.353 sends a CronCreate fire: no `source`, so only its text tells it apart.
        out = self.hook("user_prompt_submit_scheduled.json")
        self.assertEqual((out.returncode, out.stdout), (0, ""))
        self.assertFalse((self.home / "fake_tracker.json").exists())
        self.assertNotIn("last_person", json.loads((self.home / "state.json").read_text()))
        for name in ("state.json", "scheduled.json"):
            self.assertNotIn("screenshots", (self.home / name).read_text(), "timelog keeps a key, never the text")
        self.assertIn("tracking", self.hook("user_prompt_submit.json").stdout)

    def test_a_schedule_made_before_timelog_saw_it_never_moves_the_timer(self):
        review = fixture("user_prompt_submit_scheduled.json")["prompt"]
        transcript = self.work / "transcript.jsonl"
        write_transcript(transcript, [typed_row("set up a review every 2 hours"), fired_row(review)])
        out = self.hook("user_prompt_submit_scheduled.json", transcript_path=str(transcript))
        self.assertEqual((out.returncode, out.stdout), (0, ""))
        self.assertFalse((self.home / "fake_tracker.json").exists())
        self.assertNotIn("last_person", json.loads((self.home / "state.json").read_text()))
        self.assertNotIn("screenshots", (self.home / "fired.json").read_text(), "timelog keeps a key, never the text")
        self.assertIn("tracking", self.hook("user_prompt_submit.json", transcript_path=str(transcript)).stdout)

    def test_a_broken_fired_cache_never_keeps_a_prompt_from_moving_the_timer(self):
        (self.home / "fired.json").write_text('{"' + str(self.work / "t.jsonl") + '": {"at": [1]}, "x": {"at": "y"}}')
        transcript = self.work / "t.jsonl"
        write_transcript(transcript, [dict(fired_row("x"), message=None)])
        self.assertIn("tracking", self.hook("user_prompt_submit.json", transcript_path=str(transcript)).stdout)
        self.assertNotIn("error", [e["action"] for e in self.log_lines()])

    def test_activity_hooks_print_nothing(self):
        for name in ("post_tool_use.json", "stop.json", "session_start.json", "notification.json"):
            out = self.hook(name)
            self.assertEqual((out.returncode, out.stdout), (0, ""), name)
        self.assertFalse((self.home / "fake_tracker.json").exists(), "activity must not even reach the tracker")

    def test_bad_payload_exits_zero_and_logs(self):
        out = self.run_cli("hook", "claude-code", stdin="{not json")
        self.assertEqual((out.returncode, out.stdout), (0, ""))
        self.assertEqual(self.log_lines()[-1]["action"], "error")

    def test_broken_config_never_blocks_the_prompt(self):
        (self.home / "config.json").write_text('{"tracker": "nope", "mappings": [{"folder": "/", "project": "x"}]}')
        out = self.hook("user_prompt_submit.json")
        self.assertEqual(out.returncode, 0)
        self.assertIn("Unknown tracker", json.loads(out.stdout)["systemMessage"])

    def test_generic_event_for_other_agents(self):
        out = self.run_cli("event", "prompt", "--agent", "cursor", "--session", "s1", "--cwd", str(self.globex),
                           "--text", "-", stdin="please look at MOB-7", now=T0)
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertIn("tracking Globex / MOB-7 Scraper", out.stdout)
        out = self.run_cli("event", "prompt", "--session", "s2", "--cwd", str(self.initech), "--text", "UI-2670", now=T0)
        # MOB-7 is still in progress, so the agent is told to ask which project gets the time.
        self.assertIn("ask the person which project this time should go to", out.stdout)
        self.assertIn("Globex (MOB-7); Initech (UI-2670)", out.stdout)

    def test_event_never_waits_on_an_open_stdin(self):
        env = dict(os.environ, TIMELOG_HOME=str(self.home), TIMELOG_NO_WATCHDOG="1", TIMELOG_NOW=str(T0))
        proc = subprocess.Popen([sys.executable, str(BIN), "event", "prompt", "--cwd", str(self.initech)],
                                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env)
        try:
            self.assertEqual(proc.wait(timeout=20), 0)
        finally:
            for pipe in (proc.stdin, proc.stdout, proc.stderr):
                pipe.close()

    def test_event_never_fails_its_caller(self):
        (self.home / "config.json").write_text("{broken")
        out = self.run_cli("event", "prompt", "--cwd", str(self.initech), "--text", "UI-1")
        self.assertEqual((out.returncode, out.stderr), (0, ""))
        self.assertEqual(self.log_lines()[-1]["action"], "error")

    def test_automated_prompts_only_count_as_activity(self):
        out = self.hook_env("user_prompt_submit.json", {"CLAUDE_CODE_ENTRYPOINT": "sdk-cli"})
        self.assertEqual((out.returncode, out.stdout), (0, ""))
        out = self.run_cli("event", "prompt", "--cwd", str(self.initech), "--text", "UI-2670", now=T0,
                           env={"TIMELOG_AUTOMATED": "1"})
        self.assertEqual((out.returncode, out.stdout), (0, ""))
        out = self.run_cli("event", "prompt", "--cwd", str(self.initech), "--text", "UI-2670", now=T0,
                           env={"CLAUDECODE": "1"})
        self.assertEqual((out.returncode, out.stdout), (0, ""))
        self.assertFalse((self.home / "fake_tracker.json").exists())

    def hook_env(self, name: str, env: dict):
        payload = dict(fixture(name), cwd=str(self.initech))
        return self.run_cli("hook", "claude-code", stdin=json.dumps(payload), now=T0, env=env)

    def test_map_then_status(self):
        out = self.run_cli("map", "--project", "globex", "--folder", str(self.other), "--prefixes", "mob", "--default-task", "MOB-7 Scraper")
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertIn("Mapped", out.stdout)
        status = json.loads(self.run_cli("status", "--json").stdout)
        self.assertIn({"folder": str(self.other), "project": "Globex", "ticket_prefixes": ["MOB"]}, status["mappings"])
        self.assertIn("Mappings:", self.run_cli("status").stdout)

    def test_map_remote_then_status(self):
        repo = self.git_repo(self.other / "api", "https://github.com/Initech-Software/api.git")
        out = self.run_cli("map", "--remote", "--project", "initech", "--prefixes", "ui", "--folder", str(repo))
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertIn("Mapped every clone and worktree of Initech-Software's repos to Initech", out.stdout)
        out = self.run_cli("map", "--project", "Globex", "--remote", "Initech-Software/web")
        self.assertIn("Mapped every clone and worktree of Initech-Software/web to Globex", out.stdout)
        status = json.loads(self.run_cli("status", "--json").stdout)
        self.assertEqual(status["remotes"], [
            {"remote": "Initech-Software", "project": "Initech", "ticket_prefixes": ["UI"]},
            {"remote": "Initech-Software/web", "project": "Globex", "ticket_prefixes": []},
        ])
        text = self.run_cli("status").stdout
        self.assertIn(f"  {self.globex} -> Globex [MOB]\n  git remote Initech-Software -> Initech [UI]\n"
                      "  git remote Initech-Software/web -> Globex", text)

    def test_map_remote_without_origin_fails_clearly(self):
        out = self.run_cli("map", "--remote", "--project", "Initech", "--folder", str(self.other))
        self.assertEqual(out.returncode, 1)
        self.assertIn("isn't in a git repo with an `origin` remote", out.stderr)

    def test_only_remote_rules_still_count_as_mapped(self):
        self.write_config(mappings=[], remotes=[{"remote": "Initech-Software", "project": "Initech"}])
        self.assertIn("Mappings:\n  git remote Initech-Software -> Initech", self.run_cli("status").stdout)
        out = self.run_cli("doctor")
        self.assertNotIn("no folders mapped yet", out.stdout)
        self.assertEqual(out.returncode, 0, out.stdout)

    def test_doctor_checks_remote_rules_projects(self):
        self.write_config(remotes=[{"remote": "Initech-Software", "project": "initech"}, {"remote": "Old-Org/x", "project": "Gone"}])
        out = self.run_cli("doctor")
        self.assertEqual(out.returncode, 1)
        self.assertIn("ok  remote rule Initech-Software -> initech", out.stdout)
        self.assertIn("!!  remote rule Old-Org/x -> Gone", out.stdout)

    def test_map_unknown_project_fails_clearly(self):
        out = self.run_cli("map", "--project", "Nope")
        self.assertEqual(out.returncode, 1)
        self.assertIn("No project named 'Nope'", out.stderr)

    def test_switch_and_stop_by_person(self):
        out = self.run_cli("switch", "--project", "Initech", "--task", "General", now=T0)
        self.assertIn("tracking Initech / General", out.stdout)
        self.assertIn("Stopped Initech / General", self.run_cli("stop", now=T0).stdout)

    def test_switch_and_stop_from_claude_codes_shell_count_as_the_agent(self):
        agent = {"CLAUDECODE": "1"}
        self.assertIn("Not switching", self.run_cli("switch", "--project", "Initech", now=T0, env=agent).stdout)
        self.assertIn("Not stopping", self.run_cli("stop", now=T0, env=agent).stdout)
        self.assertFalse((self.home / "fake_tracker.json").exists())
        self.assertIn("isn't running", self.run_cli("stop", now=T0, env={"TIMELOG_AUTOMATED": "0"}).stdout)

    def test_auth_for_a_tracker_without_a_token_says_so(self):
        out = self.run_cli("auth", stdin="x\n")
        self.assertEqual(out.returncode, 1)
        self.assertIn("doesn't use a stored token", out.stderr)

    def test_auth_reads_stdin_and_never_prints_the_token(self):
        out = self.run_cli("auth", "hubstaff", "--no-verify", stdin="pat-SECRET-123\n")
        self.assertNotIn("pat-SECRET-123", out.stdout + out.stderr)
        saved = json.loads((self.home / "secrets" / "hubstaff.json").read_text())
        self.assertEqual(saved["refresh_token"], "pat-SECRET-123")

    def test_doctor_reports_problems(self):
        self.write_config(tracker="hubstaff", trackers={"hubstaff": {"cli": str(self.home / "missing")}})
        out = self.run_cli("doctor")
        self.assertEqual(out.returncode, 1)
        self.assertIn("Hubstaff CLI not found", out.stdout)

    def test_detached_watchdog_stops_idle_timer(self):
        clock_file = self.home / "clock"
        clock_file.write_text(str(T0))
        env = {"TIMELOG_NOW": f"@{clock_file}", "TIMELOG_TICK_SECONDS": "0.2", "TIMELOG_NO_WATCHDOG": ""}
        payload = dict(fixture("user_prompt_submit.json"), cwd=str(self.initech))
        self.run_cli("hook", "claude-code", stdin=json.dumps(payload), env=env)
        self.addCleanup(self._kill_watchdog)
        self.assertTrue(self.fake_state()["timer"]["tracking"])
        clock_file.write_text(str(T0 + 16 * 60))
        deadline = time.time() + 15
        while time.time() < deadline and self.fake_state()["timer"]["tracking"]:
            time.sleep(0.2)
        self.assertFalse(self.fake_state()["timer"]["tracking"])
        self.assertEqual(self.log_lines()[-1]["reason"], "no activity for 15 min")

    def _kill_watchdog(self):
        try:
            os.kill(int((self.home / "watchdog.lock").read_text()), signal.SIGTERM)
        except (OSError, ValueError):
            pass


class CliSeveralTickets(HomeCase):
    def test_switch_takes_several_tickets_and_status_shows_the_pinned_set(self):
        FakeTracker(self.home / "fake_tracker.json", PROJECTS, TASKS, can_create=True)
        self.run_cli("event", "prompt", "--cwd", str(self.initech), "--text", "carry on", now=T0)
        out = self.run_cli("switch", "UI-2670", "UI-2671", now=T0)
        self.assertIn("UI-2670 + UI-2671", out.stdout)
        self.assertIn("Pinned by switch: tickets UI-2670 + UI-2671", self.run_cli("status", now=T0).stdout)

    def test_switch_with_one_positional_ticket_still_works(self):
        self.run_cli("event", "prompt", "--cwd", str(self.initech), "--text", "carry on", now=T0)
        self.assertIn("tracking Initech / UI-2670 Filters", self.run_cli("switch", "UI-2670", now=T0).stdout)


if __name__ == "__main__":
    unittest.main()
