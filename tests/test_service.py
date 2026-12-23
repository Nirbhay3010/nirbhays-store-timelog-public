"""One test per timelog rule."""
from __future__ import annotations

import dataclasses
import json
import subprocess
import unittest

from timelog.model import ACTIVITY, END, PROMPT, Event, Target
from timelog.rules import prompt_key
from timelog.service import Service
from timelog.store import StateBusy
from timelog.trackers import TrackerError
from timelog.trackers.fake import FakeTracker

from .helpers import PROJECTS, TASKS, Clock, HomeCase


class ServiceCase(HomeCase):
    def setUp(self):
        super().setUp()
        self.clock = Clock()
        self.spawns = 0
        self.tracker = FakeTracker(self.home / "fake_tracker.json", PROJECTS, TASKS)

    def service(self) -> Service:
        def spawn():
            self.spawns += 1
        return Service(self.home, tracker=self.tracker, now=self.clock, spawn_watchdog=spawn)

    def ev(self, kind, folder=None, text="", session="a"):
        return Event(kind, "claude-code", session, str(folder or self.initech), self.clock(), text)

    def prompt(self, text="", folder=None, session="a"):
        return self.service().handle(self.ev(PROMPT, folder, text, session))

    def full(self, text="", folder=None, session="a"):
        return self.service().handle_full(self.ev(PROMPT, folder, text, session))

    def activity(self, folder=None, session="a"):
        return self.service().handle(self.ev(ACTIVITY, folder, session=session))

    def timer(self):
        return self.tracker.status()

    def fail_start(self, takes_effect):
        real_start = self.tracker.start

        def start(target):
            if takes_effect:
                real_start(target)
            raise TrackerError("Hubstaff app did not answer `start-task` within 5 s")

        self.tracker.start = start
        return real_start


class Rule1PromptsMoveTheTimer(ServiceCase):
    def test_activity_never_starts_timer(self):
        self.assertEqual(self.activity(), [])
        self.assertFalse(self.timer().tracking)

    def test_prompt_starts_timer_on_project(self):
        msgs = self.prompt("hello")
        self.assertTrue(self.timer().is_on("1", None))
        self.assertEqual(msgs, ["Fake tracker: tracking Initech"])
        self.assertEqual(self.spawns, 1)
        self.assertEqual([e["action"] for e in self.log_lines()], ["start"])


class Rule2WhichTicket(ServiceCase):
    def test_prompt_ticket_picks_task(self):
        self.prompt("lets do ui-2670")
        self.assertTrue(self.timer().is_on("1", "11"))

    def test_ticket_sticky_across_prompts(self):
        self.prompt("lets do UI-2670")
        self.prompt("now fix the test")
        self.assertTrue(self.timer().is_on("1", "11"))

    def test_branch_ticket_when_prompt_names_none(self):
        subprocess.run(["git", "init", "-q", "-b", "me/ui-2670-filters", str(self.initech)], check=True)
        self.prompt("carry on")
        self.assertTrue(self.timer().is_on("1", "11"))

    def test_ticket_without_task_runs_on_project_and_notices_once(self):
        msgs = self.prompt("start UI-9999")
        self.assertTrue(self.timer().is_on("1", None))
        self.assertIn("no task in Initech starts with UI-9999", msgs[1])
        self.assertEqual(self.prompt("still UI-9999"), [])


class Rule3LastPromptedSessionWins(ServiceCase):
    def test_last_prompted_session_wins_and_activity_elsewhere_does_not_switch(self):
        self.prompt("UI-2670", session="a")
        self.service().handle(self.ev(END, session="a"))
        self.prompt("hi", folder=self.globex / "", session="b")
        self.prompt("MOB-7 please", folder=self.globex, session="b")
        self.assertTrue(self.timer().is_on("2", "21"))
        self.activity(session="a")
        self.assertTrue(self.timer().is_on("2", "21"))


class Rule4Target(ServiceCase):
    def test_default_task_used_when_no_ticket_task(self):
        self.write_config(mappings=[{"folder": str(self.initech), "project": "Initech", "ticket_prefixes": ["UI"], "default_task": "General"}])
        self.prompt("UI-1 something")
        self.assertTrue(self.timer().is_on("1", "12"))

    def test_requires_task_without_task_notices_and_keeps_timer(self):
        self.prompt("UI-2670")
        msgs = self.prompt("something unrelated", folder=self.globex)
        self.assertTrue(self.timer().is_on("1", "11"))
        self.assertIn("needs a task for every entry", msgs[0])

    def test_no_restart_when_already_on_target(self):
        self.prompt("UI-2670")
        self.assertEqual(self.prompt("UI-2670 again"), [])
        self.assertEqual(self.fake_state()["calls"], [["start", "1", "11"]])

    def test_timer_already_on_target_by_hand_is_not_taken_over(self):
        self.tracker.start(Target("1", "11", "x"))
        self.prompt("UI-2670")
        self.assertIsNone(self.service().state.read().get("owned"))


class Rule5Stops(ServiceCase):
    def test_tick_stops_after_idle(self):
        self.prompt("UI-2670")
        self.clock.advance(14)
        self.assertIsNone(self.service().tick())
        self.clock.advance(1)
        self.assertEqual(self.service().tick(), "idle")
        self.assertFalse(self.timer().tracking)
        self.assertEqual(self.log_lines()[-1]["reason"], "no activity for 15 min")

    def test_tick_stops_when_unattended_even_with_agent_activity(self):
        self.prompt("UI-2670")
        for _ in range(6):
            self.clock.advance(5)
            self.activity()
        self.assertEqual(self.service().tick(), "unattended")
        self.assertFalse(self.timer().tracking)

    def test_last_session_end_stops(self):
        self.prompt("UI-2670", session="a")
        self.activity(session="b")
        self.service().handle(self.ev(END, session="a"))
        self.assertTrue(self.timer().tracking)
        msgs = self.service().handle(self.ev(END, session="b"))
        self.assertFalse(self.timer().tracking)
        self.assertIn("all agent sessions closed", msgs[0])


class Rule5StopsWhenTheWorkIsDone(ServiceCase):
    """Only the sessions working on the timer's project keep it running, and it stops soon after their agents
    finish."""

    def waiting(self, session="a", folder=None):
        return self.service().handle(dataclasses.replace(self.ev(ACTIVITY, folder, session=session), waiting=True))

    def test_stops_a_few_minutes_after_the_agent_finishes(self):
        self.prompt("UI-2670")
        self.clock.advance(3)
        self.waiting()
        self.clock.advance(4)
        self.assertIsNone(self.service().tick())
        self.clock.advance(1)
        self.assertEqual(self.service().tick(), "done")
        self.assertFalse(self.timer().tracking)
        self.assertEqual(self.log_lines()[-1]["reason"], "the agents finished 5 min ago")

    def test_an_agent_still_working_keeps_the_timer(self):
        self.prompt("UI-2670")
        for _ in range(5):
            self.clock.advance(4)
            self.activity()
        self.assertIsNone(self.service().tick())
        self.assertTrue(self.timer().tracking)

    def test_work_after_the_turn_ended_counts_again(self):
        self.prompt("UI-2670")
        self.waiting()
        self.clock.advance(3)
        self.activity()
        self.clock.advance(6)
        self.assertIsNone(self.service().tick())

    def test_an_event_from_before_the_turn_ended_does_not_reopen_it(self):
        self.prompt("UI-2670")
        late = self.ev(ACTIVITY)
        self.clock.advance(0.1)
        self.waiting()
        self.service().handle(late)
        self.clock.advance(5)
        self.assertEqual(self.service().tick(), "done")

    def test_another_folders_activity_does_not_keep_the_timer_alive(self):
        self.prompt("UI-2670")
        for _ in range(4):
            self.clock.advance(4)
            self.prompt("other work", folder=self.other, session="b")
            self.activity(folder=self.other, session="b")
        self.assertEqual(self.service().tick(), "idle")
        self.assertFalse(self.timer().tracking)

    def test_prompts_in_another_folder_do_not_count_as_attending_this_one(self):
        self.prompt("UI-2670")
        for _ in range(6):
            self.clock.advance(5)
            self.activity()
            self.prompt("elsewhere", folder=self.other, session="b")
        self.assertEqual(self.service().tick(), "unattended")

    def test_closing_the_projects_last_session_stops_even_with_other_folders_open(self):
        self.prompt("UI-2670")
        self.prompt("hi", folder=self.other, session="b")
        msgs = self.service().handle(self.ev(END))
        self.assertFalse(self.timer().tracking)
        self.assertIn("its last Initech session closed", msgs[0])

    def test_closing_another_folders_session_leaves_the_timer(self):
        self.prompt("UI-2670")
        self.prompt("hi", folder=self.other, session="b")
        self.assertEqual(self.service().handle(self.ev(END, self.other, session="b")), [])
        self.assertTrue(self.timer().is_on("1", "11"))

    def test_status_counts_down_to_the_stop_after_the_agent_finishes(self):
        self.prompt("UI-2670")
        self.waiting()
        self.clock.advance(2)
        self.assertEqual(self.service().status()["stops_in_minutes"], 3)

    def test_a_fresh_session_event_handled_after_the_prompt_does_not_count_as_waiting(self):
        start = dataclasses.replace(self.ev(ACTIVITY), waiting=True)
        self.clock.advance(0.1)
        self.prompt("UI-2670")
        self.service().handle(start)
        self.clock.advance(5)
        self.assertIsNone(self.service().tick())
        self.assertTrue(self.timer().tracking)

    def test_zero_done_minutes_waits_for_idle(self):
        cfg = self.write_config()
        cfg["done_minutes"] = 0
        (self.home / "config.json").write_text(json.dumps(cfg))
        self.prompt("UI-2670")
        self.waiting()
        self.clock.advance(14)
        self.assertIsNone(self.service().tick())
        self.clock.advance(1)
        self.assertEqual(self.service().tick(), "idle")


class FailedStopNotice(ServiceCase):
    def idle_stop_that_errors(self, takes_effect):
        self.prompt("UI-2670")
        self.clock.advance(16)
        real_stop = self.tracker.stop

        def stop():
            if takes_effect:
                real_stop()
            raise TrackerError("Hubstaff app did not answer `stop-timer` within 5 s")

        self.tracker.stop = stop
        self.service().tick()
        self.tracker.stop = real_stop

    def test_a_stop_that_timed_out_but_took_effect_is_not_reported(self):
        self.idle_stop_that_errors(takes_effect=True)
        self.assertFalse(any("couldn't stop" in m for m in self.prompt("back")))
        self.assertTrue(self.timer().is_on("1", "11"), "timelog's own stop doesn't keep the timer off")

    def test_the_persons_stop_carries_the_notice_instead_of_the_next_prompt(self):
        self.idle_stop_that_errors(takes_effect=False)
        self.assertIn("couldn't stop Initech / UI-2670 Filters", self.service().stop())
        self.assertFalse(any("couldn't stop" in m for m in self.prompt("back")))

    def test_the_persons_switch_carries_the_notice_instead_of_the_next_prompt(self):
        self.idle_stop_that_errors(takes_effect=False)
        reply = self.service().switch(task="General", cwd=str(self.initech), by_person=True)
        self.assertIn("couldn't stop Initech / UI-2670 Filters", reply)
        self.assertIn("tracking Initech / General", reply)
        self.assertFalse(any("couldn't stop" in m for m in self.prompt("back")))

    def tick_with_status_down_after_a_start_that_never_happened(self):
        self.prompt("UI-2670")
        real_start = self.fail_start(takes_effect=False)
        self.prompt("QA-1 now")
        self.tracker.start = real_start
        self.clock.advance(16)
        real_status = self.tracker.status

        def down():
            raise TrackerError("Hubstaff app did not answer `status` within 5 s")

        self.tracker.status = down
        self.service().tick()
        return real_status

    def test_a_failed_stop_survives_falling_back_from_a_start_that_never_happened(self):
        self.tracker.status = self.tick_with_status_down_after_a_start_that_never_happened()
        self.assertIn("couldn't stop Initech / UI-2670 Filters", self.prompt("back")[0])

    def test_with_status_still_down_the_notice_names_no_timer_it_cannot_confirm(self):
        real_status = self.tick_with_status_down_after_a_start_that_never_happened()
        self.assertIn("couldn't stop the timer while you were away", self.prompt("back")[0])
        self.tracker.status = real_status

    def test_a_failed_stop_kept_on_the_timer_a_failed_switch_replaced_is_reported(self):
        self.idle_stop_that_errors(takes_effect=False)
        self.fail_start(takes_effect=False)
        self.assertIn("did not answer", self.service().switch(task="General", cwd=str(self.initech)))
        self.assertIn("couldn't stop Initech / UI-2670 Filters", self.prompt("UI-2670 back")[0])

    def test_a_timer_still_running_is_reported_once(self):
        self.idle_stop_that_errors(takes_effect=False)
        self.assertIn("couldn't stop Initech / UI-2670 Filters", self.prompt("back")[0])
        self.assertFalse(any("couldn't stop" in m for m in self.prompt("again")))


class Rule6OnlyStopsItsOwnTimer(ServiceCase):
    def test_never_stops_timer_changed_by_hand(self):
        self.prompt("UI-2670")
        self.tracker.start(Target("2", "21", "by hand"))
        self.clock.advance(20)
        self.service().tick()
        self.assertTrue(self.timer().is_on("2", "21"))
        self.assertEqual(self.log_lines()[-1]["action"], "release")

    def test_tick_without_owned_timer_does_nothing(self):
        self.tracker.start(Target("1", None, "by hand"))
        self.clock.advance(60)
        self.assertIsNone(self.service().tick())
        self.assertTrue(self.timer().tracking)


class Rule7UnmappedFolder(ServiceCase):
    def test_unmapped_prompt_leaves_the_timer_running_and_notices_once(self):
        self.prompt("UI-2670")
        msgs = self.prompt("something else", folder=self.other)
        self.assertTrue(self.timer().is_on("1", "11"))
        self.assertEqual(len(msgs), 1)
        self.assertIn("isn't mapped to a project", msgs[0])
        self.assertEqual(self.prompt("again", folder=self.other), [])


class Rule8SwitchNeedsAPerson(ServiceCase):
    def test_agent_switch_refused_without_recent_prompt(self):
        msg = self.service().switch(ticket="UI-2670", cwd=str(self.initech))
        self.assertIn("Not switching", msg)
        self.assertFalse(self.timer().tracking)

    def test_agent_switch_after_prompt_points_at_ticket(self):
        self.prompt("hello")
        msg = self.service().switch(ticket="ui-2670", cwd=str(self.initech))
        self.assertIn("tracking Initech / UI-2670 Filters", msg)
        self.prompt("keep going")
        self.assertTrue(self.timer().is_on("1", "11"))

    def test_person_switch_with_explicit_project_and_task(self):
        msg = self.service().switch(project="Globex", task="MOB-7 Scraper", by_person=True)
        self.assertIn("tracking Globex / MOB-7 Scraper", msg)


    def test_agent_in_another_folder_cannot_switch_the_persons_session(self):
        self.prompt("UI-2670", session="a")
        msg = self.service().switch(ticket="MOB-7", cwd=str(self.globex))
        self.assertIn("hasn't prompted in this folder", msg)
        self.assertTrue(self.timer().is_on("1", "11"))
        self.assertIsNone(self.service().state.read()["sessions"]["claude-code:a"].get("pin"))

    def test_explicit_task_holds_until_a_prompt_names_another_ticket(self):
        self.prompt("UI-2670")
        self.service().switch(task="General", cwd=str(self.initech))
        self.prompt("keep going on the filters")
        self.assertTrue(self.timer().is_on("1", "12"))
        self.prompt("back to UI-2670")
        self.assertTrue(self.timer().is_on("1", "11"))
        self.service().switch(ticket="QA-5", cwd=str(self.initech))
        self.prompt("QA-5 still, and see UI-2670")
        self.assertTrue(self.timer().is_on("1", None), "naming the pinned ticket keeps the pin")
        self.prompt("UI-2670 now")
        self.assertTrue(self.timer().is_on("1", "11"))

    def test_explicit_project_holds_across_prompts_even_in_an_unmapped_folder(self):
        self.prompt("hi", folder=self.other)
        msg = self.service().switch(project="Globex", task="MOB-7 Scraper", cwd=str(self.other), by_person=True)
        self.assertIn("tracking Globex / MOB-7 Scraper", msg)
        self.assertEqual(self.prompt("carry on", folder=self.other), [])
        self.assertTrue(self.timer().is_on("2", "21"))

    def test_failed_switch_does_not_pin(self):
        self.prompt("UI-2670")
        self.assertIn("No task 'Genral'", self.service().switch(task="Genral", cwd=str(self.initech)))
        self.assertIsNone(self.service().state.read()["sessions"]["claude-code:a"].get("pin"))
        self.service().handle(self.ev(END))
        self.prompt("carry on")
        self.assertTrue(self.timer().is_on("1", "11"))

    def test_person_switch_with_a_project_from_another_terminal_sticks(self):
        self.prompt("UI-2670")
        self.service().switch(project="Globex", task="MOB-7 Scraper", cwd=str(self.other), by_person=True)
        self.prompt("keep going")
        self.assertTrue(self.timer().is_on("2", "21"))
        self.service().switch(ticket="MOB-7", cwd=str(self.globex), by_person=True)
        self.prompt("and more")
        self.assertTrue(self.timer().is_on("2", "21"))

    def test_bare_switch_from_another_folder_repoints_the_working_session(self):
        self.prompt("UI-2670")
        self.tracker.stop()
        self.assertEqual(self.service().switch(cwd=str(self.globex), by_person=True),
                         "Fake tracker: tracking Initech / UI-2670 Filters")

    def test_person_switch_from_an_unmapped_terminal_uses_the_working_session(self):
        self.prompt("hello")
        self.service().switch(ticket="UI-2670", cwd=str(self.other), by_person=True)
        self.assertTrue(self.timer().is_on("1", "11"))
        self.assertEqual(self.service().state.read()["sessions"]["claude-code:a"]["pin"]["ticket"], "UI-2670")

    def test_a_pin_from_another_folder_keeps_that_folders_default_task(self):
        self.write_config(mappings=[
            {"folder": str(self.initech), "project": "Initech", "ticket_prefixes": ["UI"], "default_task": "General"},
            {"folder": str(self.globex), "project": "Globex", "ticket_prefixes": ["MOB"]},
        ])
        self.prompt("MOB-7", folder=self.globex)
        self.service().switch("UI-99", cwd=str(self.initech), by_person=True)
        self.assertTrue(self.timer().is_on("1", "12"))
        self.clock.advance(1)
        self.prompt("keep going", folder=self.globex)
        self.assertTrue(self.timer().is_on("1", "12"))

    def test_agent_switch_right_after_a_prompt_starts_a_timer_the_prompt_could_not(self):
        self.assertEqual(self.prompt("plan approved", folder=self.globex), [
            "timelog: Globex needs a task for every entry and none matched, so the timer was not changed."])
        self.clock.advance(1.5)
        self.assertIn("tracking Globex / MOB-7 Scraper", self.service().switch("MOB-7", cwd=str(self.globex)))
        self.assertTrue(self.timer().is_on("2", "21"))
        self.assertTrue(self.service().owns())

    def test_agent_switch_starts_a_stopped_timer_only_within_two_minutes_of_the_prompt(self):
        self.prompt("plan approved", folder=self.globex)
        self.clock.advance(2.5)
        self.assertIn("2 minutes", self.service().switch("MOB-7", cwd=str(self.globex)))
        self.assertFalse(self.timer().tracking)

    def test_agent_switch_still_starts_at_exactly_two_minutes(self):
        self.prompt("plan approved", folder=self.globex)
        self.clock.advance(2)
        self.assertIn("tracking Globex / MOB-7 Scraper", self.service().switch("MOB-7", cwd=str(self.globex)))

    def test_agent_switch_never_restarts_a_timer_the_person_stopped(self):
        self.prompt("UI-2670")
        self.service().stop()
        self.assertIn("the person stopped the timer", self.service().switch("QA-1", cwd=str(self.initech)))
        self.assertFalse(self.timer().tracking)

    def test_agent_switch_never_restarts_a_timer_an_agent_stopped(self):
        self.prompt("UI-2670")
        self.service().stop(by_person=False, cwd=str(self.initech))
        self.assertIn("the person stopped the timer", self.service().switch("QA-1", cwd=str(self.initech)))
        self.assertFalse(self.timer().tracking)

    def test_agent_switch_never_restarts_a_timer_stopped_by_hand(self):
        self.prompt("UI-2670")
        self.clock.advance(0.5)
        self.tracker.stop()
        self.assertIn("the person stopped the timer", self.service().switch("QA-1", cwd=str(self.initech)))
        self.assertFalse(self.timer().tracking)
        self.prompt("carry on")
        self.assertFalse(self.timer().tracking, "the person's next prompt doesn't restart it either")

    def test_agent_switch_never_starts_after_the_person_stops_their_own_timer(self):
        self.tracker.start(Target("2", "21", "their own"))
        self.prompt("hi")
        self.tracker.stop()
        self.assertIn("the person stopped the timer", self.service().switch("UI-2670", cwd=str(self.initech)))
        self.assertFalse(self.timer().tracking)

    def test_agent_switch_never_restarts_a_failed_start_that_took_effect_and_was_stopped_by_hand(self):
        real_start = self.fail_start(takes_effect=True)
        self.prompt("UI-2670")
        self.tracker.start = real_start
        self.tracker.stop()
        self.assertIn("stopped after the person's last prompt", self.service().switch("UI-2670", cwd=str(self.initech)))
        self.assertFalse(self.timer().tracking)

    def test_agent_switch_never_restarts_a_timer_stopped_before_a_prompt_in_another_folder(self):
        self.prompt("UI-2670")
        self.service().stop()
        self.prompt("unrelated", folder=self.other, session="b")
        self.assertIn("the person stopped the timer", self.service().switch("QA-1", cwd=str(self.initech)))
        self.assertFalse(self.timer().tracking)

    def test_agent_switch_never_restarts_a_timer_the_watchdog_stopped(self):
        cfg = self.write_config()
        cfg["done_minutes"] = 1
        (self.home / "config.json").write_text(json.dumps(cfg))
        self.prompt("UI-2670")
        self.service().handle(dataclasses.replace(self.ev(ACTIVITY), waiting=True))
        self.clock.advance(1)
        self.assertEqual(self.service().tick(), "done")
        self.assertIn("stopped after the person's last prompt", self.service().switch("QA-1", cwd=str(self.initech)))
        self.assertFalse(self.timer().tracking)

    def test_a_stop_before_the_prompt_does_not_block_the_agents_start(self):
        real_start = self.fail_start(takes_effect=False)
        self.prompt("MOB-7", folder=self.globex)
        self.tracker.start = real_start
        # Past idle_minutes, so session a's MOB-7 is no longer in progress for session b.
        self.clock.advance(16)
        self.assertIn("needs a task", self.prompt("plan approved", folder=self.globex, session="b")[0])
        self.assertIn("tracking Globex / MOB-7 Scraper", self.service().switch("MOB-7", cwd=str(self.globex)))

    def test_after_the_persons_own_timer_stops_the_agent_starts_it_only_when_they_ask(self):
        self.tracker.start(Target("2", "21", "their own"))
        self.prompt("hi")
        self.tracker.stop()
        self.clock.advance(5)
        self.prompt("plan approved", folder=self.globex)
        self.assertIn("the person stopped the timer", self.service().switch("MOB-7", cwd=str(self.globex)))
        self.assertIn("tracking Globex / MOB-7 Scraper", self.service().switch("MOB-7", cwd=str(self.globex), resume=True))

    def test_after_the_persons_own_timer_stops_an_agent_in_an_unmapped_folder_starts_it_only_when_they_ask(self):
        self.tracker.start(Target("2", "21", "their own"))
        self.prompt("hi")
        self.tracker.stop()
        self.clock.advance(5)
        self.prompt("plan approved", folder=self.other)
        self.assertIn("the person stopped the timer", self.service().switch("MOB-7", project="Globex", cwd=str(self.other)))
        self.assertIn("tracking Globex / MOB-7 Scraper",
                      self.service().switch("MOB-7", project="Globex", cwd=str(self.other), resume=True))

    def test_a_stop_before_a_prompt_whose_project_lookup_fails_does_not_block_the_agent(self):
        real_start = self.fail_start(takes_effect=False)
        self.prompt("UI-2670")
        self.tracker.start = real_start
        cfg = self.write_config()
        self.write_config(mappings=cfg["mappings"] + [{"folder": str(self.other), "project": "Gone"}])
        self.clock.advance(5)
        self.assertIn("No project named 'Gone'", self.prompt("plan approved", folder=self.other)[0])
        self.assertIn("tracking Globex / MOB-7 Scraper",
                      self.service().switch("MOB-7", project="Globex", cwd=str(self.other)))

    def test_a_tracker_error_on_a_prompt_with_no_target_keeps_its_notice_for_the_next_prompt(self):
        status = self.tracker.status

        def down():
            raise TrackerError("Hubstaff app is not running")

        self.tracker.status = down
        self.assertEqual(self.prompt("plan approved", folder=self.globex), ["timelog: Hubstaff app is not running"])
        self.tracker.status = status
        self.clock.advance(1)
        self.assertIn("needs a task", self.prompt("still here", folder=self.globex)[0])

    def test_closing_the_last_session_counts_as_a_stop(self):
        self.prompt("UI-2670")
        self.service().handle(self.ev(END))
        self.assertFalse(self.timer().tracking)
        self.assertIn("stopped after the person's last prompt", self.service().switch("UI-2670", cwd=str(self.initech)))

    def test_the_persons_switch_starts_the_timer_after_they_stopped_it(self):
        self.prompt("UI-2670")
        self.service().stop()
        self.assertIn("tracking Initech / UI-2670 Filters",
                      self.service().switch("UI-2670", cwd=str(self.initech), by_person=True))

    def test_switch_refuses_a_ticket_from_another_folders_project_unless_given_the_project(self):
        self.prompt("hi")
        self.assertIn("isn't one of this folder's tickets", self.service().switch("MOB-7", cwd=str(self.initech)))
        self.assertTrue(self.timer().is_on("1", None))
        self.assertIn("tracking Globex / MOB-7 Scraper",
                      self.service().switch("MOB-7", project="Globex", cwd=str(self.initech)))

    def test_agent_switch_never_moves_a_timer_the_person_set(self):
        self.prompt("UI-2670")
        self.tracker.start(Target("2", "21", "by hand"))
        self.assertIn("was set by the person", self.service().switch("UI-2670", cwd=str(self.initech)))
        self.assertTrue(self.timer().is_on("2", "21"))

    def test_agent_stop_works_only_from_the_persons_folder_on_timelogs_own_timer(self):
        self.prompt("UI-2670")
        self.assertIn("hasn't prompted in this folder", self.service().stop(by_person=False, cwd=str(self.globex)))
        self.assertTrue(self.timer().is_on("1", "11"))
        self.assertIn("stopped Initech / UI-2670 Filters", self.service().stop(by_person=False, cwd=str(self.initech)))
        self.assertFalse(self.timer().tracking)

    def test_agent_stop_leaves_the_persons_own_timer_running(self):
        self.tracker.start(Target("2", "21", "their own"))
        self.prompt("hi")
        self.assertIn("Not stopping", self.service().stop(by_person=False, cwd=str(self.initech)))
        self.assertTrue(self.timer().is_on("2", "21"))

    def test_the_persons_stop_does_not_count_as_a_prompt(self):
        self.prompt("UI-2670")
        self.clock.advance(25)
        self.service().stop()
        self.assertEqual(self.service().state.read()["last_person"], self.clock() - 25 * 60)

    def test_agent_stop_needs_a_recent_prompt(self):
        self.prompt("UI-2670")
        self.clock.advance(31)
        self.assertIn("Not stopping", self.service().stop(by_person=False))
        self.assertTrue(self.timer().tracking)

    def test_agent_stop_reports_a_tracker_error_even_after_the_person_saw_it(self):
        self.prompt("UI-2670")
        real_status = self.tracker.status

        def down():
            raise TrackerError("Hubstaff app did not answer `status` within 5 s")

        self.tracker.status = down
        self.assertIn("did not answer", self.prompt("go on")[0])
        self.assertIn("did not answer", self.service().stop(by_person=False, cwd=str(self.initech)))
        self.tracker.status = real_status
        self.assertTrue(self.timer().tracking)


class Rule8AgentsActForTheirOwnFolder(ServiceCase):
    def test_agent_moves_its_folders_time_after_the_person_prompted_in_an_unmapped_folder(self):
        self.prompt("UI-2670")
        self.prompt("unrelated", folder=self.other, session="b")
        self.assertIn("tracking Initech / General", self.service().switch(task="General", cwd=str(self.initech)))
        sessions = self.service().state.read()["sessions"]
        self.assertEqual(sessions["claude-code:a"]["pin"]["task"], "General")
        self.assertIsNone(sessions["claude-code:b"].get("pin"))

    def test_agent_moves_its_time_to_another_project_and_later_prompts_keep_it(self):
        self.prompt("UI-2670")
        self.prompt("unrelated", folder=self.other, session="b")
        self.assertIn("tracking Globex / MOB-7 Scraper",
                      self.service().switch(project="Globex", task="MOB-7 Scraper", cwd=str(self.initech)))
        self.clock.advance(1)
        self.prompt("keep going")
        self.assertTrue(self.timer().is_on("2", "21"))

    def test_agent_cannot_take_the_timer_from_the_work_the_person_moved_to(self):
        self.prompt("MOB-7", folder=self.globex, session="b")
        self.clock.advance(20)
        self.prompt("UI-2670", session="a")
        self.assertIn("another folder", self.service().switch("MOB-7", cwd=str(self.globex)))
        self.assertTrue(self.timer().is_on("1", "11"))

    def test_an_agents_switch_pins_the_open_session_not_a_closed_one_in_its_folder(self):
        self.prompt("UI-2670", session="b")
        self.clock.advance(1)
        self.prompt("quick question", session="a")
        self.service().handle(self.ev(END, session="a"))
        self.assertIn("tracking Initech / General", self.service().switch(task="General", cwd=str(self.initech)))
        sessions = self.service().state.read()["sessions"]
        self.assertEqual(sessions["claude-code:b"]["pin"]["task"], "General")

    def test_agent_cannot_switch_for_a_folder_the_person_left_long_ago(self):
        self.prompt("UI-2670")
        self.clock.advance(31)
        self.prompt("hi", folder=self.other, session="b")
        self.assertIn("Not switching", self.service().switch(task="General", cwd=str(self.initech)))
        self.assertTrue(self.timer().is_on("1", "11"))


class Rule2PromptsSayWhereTheTimeGoes(ServiceCase):
    def agent_lines(self, text="", folder=None, session="a"):
        return self.service().handle_full(self.ev(PROMPT, folder, text, session)).agent

    def test_a_prompt_tells_the_agent_where_its_time_goes(self):
        self.prompt("UI-2670")
        lines = [m for m in self.agent_lines("now the docs") if "time goes to" in m]
        self.assertEqual(len(lines), 1)
        self.assertIn("time goes to Initech / UI-2670 Filters", lines[0])
        self.assertIn("ask the person where to log the time", lines[0])

    def test_not_when_the_prompt_names_the_ticket(self):
        self.prompt("UI-2670")
        self.assertFalse(any("time goes to" in m for m in self.agent_lines("UI-2670 again")))

    def test_not_in_an_unmapped_folder(self):
        self.prompt("UI-2670")
        self.assertFalse(any("time goes to" in m for m in self.agent_lines("hi", folder=self.other, session="b")))

    def test_not_while_the_person_is_asked_which_project_gets_the_time(self):
        self.prompt("UI-2670")
        self.assertTrue(any("ask the person which project" in m
                            for m in self.agent_lines("and MOB-7", folder=self.globex, session="b")))
        self.assertFalse(any("time goes to" in m for m in self.agent_lines("go on", folder=self.globex, session="b")))


class AStopByThePersonSticks(ServiceCase):
    def test_the_persons_stop_holds_the_timer_off_and_each_session_is_told_once(self):
        self.prompt("UI-2670")
        self.service().stop()
        reply = self.full("unrelated, without logging time")
        self.assertFalse(self.timer().tracking)
        self.assertIn("keeps it off today", reply.person[0])
        self.assertTrue(any("won't start it today" in m for m in reply.agent))
        self.assertFalse(any("time goes to" in m for m in reply.agent))
        self.assertEqual(self.full("UI-2670 please").person, [])
        self.assertIn("keeps it off today", self.full("hi", session="b").person[0])
        self.assertFalse(self.timer().tracking)

    def test_the_reminder_comes_back_after_a_break(self):
        self.prompt("UI-2670")
        self.tracker.stop()
        self.assertIn("keeps it off today", self.prompt("one")[0])
        self.clock.advance(10)
        self.assertEqual(self.prompt("two"), [])
        self.clock.advance(16)
        self.assertIn("keeps it off today", self.prompt("three")[0])

    def test_the_agents_stop_holds_it_too(self):
        self.prompt("UI-2670")
        self.service().stop(by_person=False, cwd=str(self.initech))
        self.prompt("carry on")
        self.assertFalse(self.timer().tracking)

    def test_a_person_starting_the_timer_by_hand_ends_the_hold_and_timelog_leaves_it_alone(self):
        self.prompt("UI-2670")
        self.tracker.stop()
        self.prompt("one")
        self.tracker.start(Target("2", "21", "by hand"))
        self.assertIn("set by hand", self.prompt("two")[0])
        status = self.service().status()
        self.assertEqual((status["paused"], status["hands_off"]), (False, True))
        self.prompt("UI-2670 now")
        self.assertTrue(self.timer().is_on("1", "11"))

    def test_the_hold_lasts_only_the_day(self):
        self.prompt("UI-2670")
        self.service().stop()
        self.clock.advance(25 * 60)
        self.prompt("morning, UI-2670")
        self.assertTrue(self.timer().is_on("1", "11"))
        self.assertFalse(self.service().status()["paused"])

    def test_an_agents_resume_needs_the_persons_recent_prompt_in_its_folder(self):
        self.prompt("UI-2670")
        self.service().stop()
        self.prompt("start the timer again")
        self.assertIn("hasn't prompted in this folder",
                      self.service().switch("MOB-7", cwd=str(self.globex), resume=True))
        self.assertTrue(self.service().status()["paused"])
        self.assertIn("tracking Initech / UI-2670 Filters",
                      self.service().switch("UI-2670", cwd=str(self.initech), resume=True))

    def test_timelogs_own_stop_does_not_hold(self):
        self.prompt("UI-2670")
        self.clock.advance(16)
        self.assertEqual(self.service().tick(), "idle")
        self.prompt("back")
        self.assertTrue(self.timer().is_on("1", "11"))


    def test_timelogs_stop_at_session_end_that_timed_out_but_took_effect_does_not_keep_it_off(self):
        self.prompt("UI-2670")
        real_stop = self.tracker.stop

        def stop():
            real_stop()
            raise TrackerError("Hubstaff app did not answer `stop-timer` within 5 s")

        self.tracker.stop = stop
        self.service().handle(self.ev(END))
        self.tracker.stop = real_stop
        self.prompt("back")
        self.assertTrue(self.timer().is_on("1", "11"))

    def test_a_timer_found_off_only_when_timelogs_own_stop_was_due_does_not_keep_it_off(self):
        self.prompt("UI-2670")
        self.tracker.stop()  # the Mac slept, and the watchdog didn't tick meanwhile
        self.clock.advance(16)
        self.service().tick()
        self.assertFalse(self.service().status()["paused"])
        self.prompt("back from lunch")
        self.assertTrue(self.timer().is_on("1", "11"))

    def test_a_stop_by_hand_is_noticed_at_the_next_tick(self):
        self.prompt("UI-2670")
        self.tracker.stop()
        self.clock.advance(1)
        self.assertIsNone(self.service().tick())
        self.assertTrue(self.service().status()["paused"])
        self.clock.advance(16)
        self.prompt("back")
        self.assertFalse(self.timer().tracking)

    def test_status_says_paused_only_while_the_timer_is_off(self):
        self.prompt("UI-2670")
        self.service().stop()
        self.assertTrue(self.service().status()["paused"])
        self.tracker.start(Target("2", "21", "by hand"))
        self.assertFalse(self.service().status()["paused"])


class ScheduledPromptsAreTheAgents(ServiceCase):
    def schedule(self, text, session="a"):
        ev = dataclasses.replace(self.ev(ACTIVITY, session=session), scheduled=prompt_key(text))
        return self.service().handle(ev)

    def test_a_prompt_the_agent_scheduled_is_activity_when_it_fires(self):
        self.schedule("review the screenshots for UI-2670")
        self.assertEqual(self.prompt("  review the screenshots\nfor UI-2670 "), [])
        self.assertFalse(self.timer().tracking)
        self.assertNotIn("last_person", self.service().state.read())
        self.prompt("review the screenshots for UI-2670, and more")
        self.assertTrue(self.timer().is_on("1", "11"))

    def test_a_scheduled_prompt_never_restarts_a_timer_timelog_stopped(self):
        self.schedule("check CI")
        self.prompt("UI-2670")
        self.clock.advance(16)
        self.service().tick()
        self.prompt("check CI", session="b")
        self.assertFalse(self.timer().tracking)

    def test_scheduled_prompts_are_forgotten_after_eight_days(self):
        self.schedule("check CI")
        self.clock.advance(8 * 24 * 60)
        self.prompt("check CI")
        self.assertTrue(self.timer().is_on("1", None))

    def test_a_scheduled_prompt_counts_only_in_the_folder_it_was_scheduled_in(self):
        self.schedule("continue")
        self.assertIn("needs a task", self.prompt("continue", folder=self.globex, session="b")[0])
        self.assertIn("last_person", self.service().state.read())
        self.assertEqual(self.prompt("continue"), [])

    def test_a_scheduled_prompt_is_kept_even_while_the_state_is_busy(self):
        svc = self.service()

        def busy(*args, **kwargs):
            raise StateBusy("another timelog process held state.lock for 8 s")

        svc.state.update = busy
        with self.assertRaises(StateBusy):
            svc.handle(dataclasses.replace(self.ev(ACTIVITY), scheduled=prompt_key("check CI")))
        self.assertEqual(self.prompt("check CI"), [])
        self.assertFalse(self.timer().tracking)


class Rule6HandsOffAfterAManualChange(ServiceCase):
    def test_prompt_without_ticket_leaves_a_hand_changed_timer_alone(self):
        self.prompt("UI-2670")
        self.tracker.start(Target("2", "21", "by hand"))
        msgs = self.prompt("keep going")
        self.assertTrue(self.timer().is_on("2", "21"))
        self.assertIn("set by hand", msgs[0])
        self.assertEqual(self.prompt("and more"), [])
        self.assertTrue(self.service().status()["hands_off"])

    def test_prompt_naming_a_ticket_takes_over_even_as_the_first_prompt_after_the_change(self):
        self.prompt("UI-2670")
        self.tracker.start(Target("2", "21", "by hand"))
        self.assertEqual(self.prompt("now QA-1 please"), ["Fake tracker: tracking Initech", self.no_task_note("QA-1")])
        self.assertTrue(self.timer().is_on("1", None))
        self.assertTrue(self.service().owns())
        self.assertFalse(self.service().status()["hands_off"])

    def test_switch_takes_over_even_as_the_first_call_after_the_change(self):
        self.prompt("UI-2670")
        self.tracker.start(Target("2", "21", "by hand"))
        msg = self.service().switch(task="General", cwd=str(self.initech), by_person=True)
        self.assertEqual(msg, "Fake tracker: tracking Initech / General")

    def no_task_note(self, ticket):
        return (f"timelog: no task in Initech starts with {ticket}. "
                "Ask the agent to create one (timelog create_task).")

    def test_a_timer_the_person_started_while_timelog_ran_nothing_is_left_alone(self):
        self.tracker.start(Target("2", "21", "meeting"))
        self.assertIn("set by hand", self.prompt("quick question")[0])
        self.assertTrue(self.timer().is_on("2", "21"))
        self.prompt("UI-2670 now")
        self.assertTrue(self.timer().is_on("1", "11"))

    def test_timer_stopped_by_hand_stays_off_until_the_person_starts_it(self):
        self.prompt("UI-2670")
        self.tracker.stop()
        self.assertIn("keeps it off today", self.prompt("keep going")[0])
        self.assertEqual(self.prompt("UI-2670 again"), [], "told once; naming a ticket doesn't start it")
        self.assertFalse(self.timer().tracking)
        self.assertTrue(self.service().status()["paused"])
        self.assertIn("tracking Initech / UI-2670 Filters",
                      self.service().switch(cwd=str(self.initech), by_person=True))
        self.assertFalse(self.service().status()["paused"])
        self.prompt("and more")
        self.assertTrue(self.timer().is_on("1", "11"))


class StartIsRecordedBeforeItHappens(ServiceCase):
    def test_hook_killed_during_start_still_leaves_a_timer_the_watchdog_stops(self):
        real_start = self.tracker.start

        def start_then_die(target):
            real_start(target)
            raise SystemExit("hook timed out")

        self.tracker.start = start_then_die
        with self.assertRaises(SystemExit):
            self.prompt("UI-2670")
        self.tracker.start = real_start
        self.assertTrue(self.timer().is_on("1", "11"))
        self.assertTrue(self.service().owns())
        self.clock.advance(16)
        self.assertEqual(self.service().tick(), "idle")
        self.assertFalse(self.timer().tracking)

    def test_killed_before_start_falls_back_to_the_previous_owned_timer(self):
        self.prompt("UI-2670")

        def die(target):
            raise SystemExit("hook timed out")

        self.tracker.start = die
        with self.assertRaises(SystemExit):
            self.prompt("QA-1 now")
        self.clock.advance(16)
        self.assertEqual(self.service().tick(), "idle")
        self.assertFalse(self.timer().tracking)

    def test_start_that_errors_but_took_effect_is_still_stopped(self):
        self.fail_start(takes_effect=True)
        self.assertIn("did not answer", self.prompt("UI-2670")[0])
        self.assertTrue(self.timer().is_on("1", "11"))
        self.clock.advance(16)
        self.assertEqual(self.service().tick(), "idle")
        self.assertFalse(self.timer().tracking)
        self.assertEqual([e["action"] for e in self.log_lines()], ["error", "start", "stop"])

    def test_start_that_errors_without_effect_keeps_the_previous_timer_owned(self):
        self.prompt("UI-2670")
        self.fail_start(takes_effect=False)
        self.prompt("QA-1 now")
        self.clock.advance(16)
        self.assertEqual(self.service().tick(), "idle")
        self.assertFalse(self.timer().tracking)

    def test_failed_take_over_leaves_the_persons_timer_until_the_ticket_is_named_again(self):
        self.tracker.start(Target("2", "21", "their own"))
        real_start = self.fail_start(takes_effect=False)
        self.prompt("UI-2670")
        status = self.service().status()
        self.assertEqual((status["hands_off"], status["started_by_timelog"]), (False, None))
        self.assertTrue(self.timer().is_on("2", "21"))
        self.tracker.start = real_start
        self.prompt("go on")
        self.assertTrue(self.timer().is_on("2", "21"))
        self.prompt("UI-2670 again")
        self.assertTrue(self.timer().is_on("1", "11"))

    def test_a_change_by_hand_after_a_failed_start_still_goes_hands_off(self):
        self.prompt("UI-2670")
        real_start = self.fail_start(takes_effect=False)
        self.prompt("QA-1 now")
        real_start(Target("2", "21", "by hand"))
        self.tracker.start = real_start
        self.prompt("still here")
        self.assertTrue(self.service().status()["hands_off"])
        self.assertTrue(self.timer().is_on("2", "21"))

    def test_today_counts_a_late_confirmed_start_from_when_it_began(self):
        real_start = self.fail_start(takes_effect=True)
        self.prompt("UI-2670")
        self.tracker.start = real_start
        self.clock.advance(20)
        self.prompt("more")
        self.clock.advance(10)
        self.assertEqual(self.service().today()["minutes_started_by_timelog"], {"Initech / UI-2670 Filters": 30})


class ClearIsNotTheEndOfWork(ServiceCase):
    def test_a_background_event_after_a_session_closed_does_not_reopen_it(self):
        self.prompt("UI-2670", session="a")
        self.activity(session="b")
        self.service().handle(self.ev(END, session="a"))
        self.activity(session="a")
        self.service().handle(self.ev(END, session="b"))
        self.assertFalse(self.timer().tracking)

    def test_exit_after_clear_still_stops_the_timer(self):
        self.prompt("UI-2670", session="old")
        self.assertEqual(self.service().handle(Event(END, "claude-code", "old", str(self.initech), self.clock(),
                                                     continues=True)), [])
        self.assertTrue(self.timer().tracking)
        self.activity(session="new")
        self.prompt("more", session="new")
        msgs = self.service().handle(self.ev(END, session="new"))
        self.assertIn("all agent sessions closed", msgs[0])
        self.assertFalse(self.timer().tracking)


class Rule9ErrorsNeverRaise(ServiceCase):
    def test_tracker_error_logged_and_returned(self):
        self.write_config(mappings=[{"folder": str(self.initech), "project": "Nope"}])
        msgs = self.prompt("hi")
        self.assertIn("No project named 'Nope'", msgs[0])
        self.assertEqual(self.log_lines()[-1]["action"], "error")

    def test_same_error_shown_once_a_day_but_always_logged(self):
        self.write_config(mappings=[{"folder": str(self.initech), "project": "Nope"}])
        self.prompt("hi")
        self.assertEqual(self.prompt("again"), [])
        self.assertEqual([e["action"] for e in self.log_lines()], ["error", "error"])
        self.assertIn("No project named 'Nope'", self.service().switch(by_person=True, cwd=str(self.initech)))


class PrivacyAndExtras(ServiceCase):
    def test_prompt_text_never_written_to_disk(self):
        self.prompt("UI-2670 the secret client name is ACME-CORP")
        self.service().today()
        for name in ("state.json", "log.jsonl"):
            self.assertNotIn("ACME-CORP", (self.home / name).read_text())

    def test_today_sums_time_started_by_timelog(self):
        self.prompt("UI-2670")
        self.clock.advance(30)
        self.prompt("MOB-7", folder=self.globex)
        self.clock.advance(10)
        today = self.service().today()["minutes_started_by_timelog"]
        self.assertEqual(today, {"Globex / MOB-7 Scraper": 10, "Initech / UI-2670 Filters": 30})

    def test_map_folder_validates_and_saves(self):
        msg = self.service().map_folder("initech", folder=str(self.other), prefixes=["db", "ui"], default_task="general")
        self.assertIn("Mapped", msg)
        saved = json.loads((self.home / "config.json").read_text())["mappings"][-1]
        self.assertEqual((saved["project"], saved["ticket_prefixes"], saved["default_task"]), ("Initech", ["DB", "UI"], "General"))

    def test_map_folder_accepts_prefixes_as_text(self):
        self.service().map_folder("Globex", folder=str(self.other), prefixes="mob, ab")
        saved = json.loads((self.home / "config.json").read_text())["mappings"][-1]
        self.assertEqual(saved["ticket_prefixes"], ["AB", "MOB"])

    def test_create_task_then_timer_moves_to_it(self):
        self.tracker = FakeTracker(self.home / "fake2.json", PROJECTS, TASKS, can_create=True)
        self.prompt("UI-5 please")
        self.assertTrue(self.timer().is_on("1", None))
        msg = self.service().create_task("UI-5", "Add exports", cwd=str(self.initech))
        self.assertIn("Created task 'UI-5 Add exports'", msg)
        self.assertIn("tracking Initech / UI-5 Add exports", msg)

    def test_create_task_from_another_folder_never_moves_the_timer(self):
        self.tracker = FakeTracker(self.home / "fake2.json", PROJECTS, TASKS, can_create=True)
        self.prompt("UI-5 please")
        msg = self.service().create_task("UI-5", "Add exports", project="Initech", cwd=str(self.globex))
        self.assertEqual(msg, "Created task 'UI-5 Add exports' in Initech.")
        self.assertTrue(self.timer().is_on("1", None))

    def test_create_task_keeps_a_timer_the_person_pinned_to_a_project(self):
        self.tracker = FakeTracker(self.home / "fake2.json", PROJECTS, TASKS, can_create=True)
        self.prompt("UI-5 please")
        self.service().switch(project="Initech", cwd=str(self.initech), by_person=True)
        msg = self.service().create_task("UI-5", "Add exports", cwd=str(self.initech))
        self.assertEqual(msg, "Created task 'UI-5 Add exports' in Initech.")
        self.assertTrue(self.timer().is_on("1", None))

    def test_create_task_does_not_move_the_timer_for_an_unattended_agent(self):
        self.tracker = FakeTracker(self.home / "fake2.json", PROJECTS, TASKS, can_create=True)
        self.prompt("UI-5 please")
        self.clock.advance(31)
        msg = self.service().create_task("UI-5", "Add exports", cwd=str(self.initech))
        self.assertEqual(msg, "Created task 'UI-5 Add exports' in Initech.")
        self.assertTrue(self.timer().is_on("1", None))

    def test_create_task_does_not_restart_a_timer_stopped_by_hand(self):
        self.tracker = FakeTracker(self.home / "fake2.json", PROJECTS, TASKS, can_create=True)
        self.prompt("QA-5 please")
        self.tracker.stop()
        self.assertEqual(self.service().create_task("QA-5", "Fix it", cwd=str(self.initech)),
                         "Created task 'QA-5 Fix it' in Initech.")
        self.assertFalse(self.timer().tracking)

    def test_create_task_refuses_a_ticket_from_another_folder(self):
        self.tracker = FakeTracker(self.home / "fake2.json", PROJECTS, TASKS, can_create=True)
        msg = self.service().create_task("MOB-7", "thing", cwd=str(self.initech))
        self.assertIn("isn't one of this folder's tickets (UI, QA)", msg)

    def test_create_task_does_not_hold_the_state_lock_during_the_api_call(self):
        from timelog.store import State

        self.tracker = FakeTracker(self.home / "fake2.json", PROJECTS, TASKS, can_create=True)
        real_create = self.tracker.create_task
        held = []

        def create(project_id, summary):
            with State(self.home).update(timeout=0.2):
                held.append(False)
            return real_create(project_id, summary)

        self.tracker.create_task = create
        self.service().create_task("UI-5", "Add exports", cwd=str(self.initech))
        self.assertEqual(held, [False])

    def test_create_task_without_capability_explains(self):
        self.prompt("UI-5")
        self.assertEqual(self.service().create_task("UI-5", "x", cwd=str(self.initech)), self.tracker.create_task_help())

    def test_status_reports_focus_and_countdown(self):
        self.prompt("UI-2670")
        self.clock.advance(5)
        st = self.service().status()
        self.assertEqual(st["working_on"]["ticket"], "UI-2670")
        self.assertEqual(st["started_by_timelog"], "Initech / UI-2670 Filters")
        self.assertEqual(st["stops_in_minutes"], 10)


class RemoteRules(ServiceCase):
    def setUp(self):
        super().setUp()
        self.repo = self.git_repo(self.other / "api", "git@github.com:Initech-Software/api.git")

    def saved(self) -> dict:
        return json.loads((self.home / "config.json").read_text())

    def test_map_folder_remote_saves_the_repos_owner(self):
        (self.repo / "src").mkdir()
        msg = self.service().map_folder("initech", folder=str(self.repo / "src"), prefixes="ui, qa", remote=True)
        self.assertEqual(msg, "Mapped every clone and worktree of Initech-Software's repos to Initech, tickets QA, UI.")
        self.assertEqual(self.saved()["remotes"],
                         [{"remote": "Initech-Software", "project": "Initech", "ticket_prefixes": ["QA", "UI"]}])
        self.assertEqual(len(self.saved()["mappings"]), 2)

    def test_map_folder_remote_string_saves_it_as_given(self):
        msg = self.service().map_folder("Globex", folder=str(self.other), remote=" Initech-Software/web/ ",
                                        default_task="mob-7 scraper")
        self.assertEqual(msg, "Mapped every clone and worktree of Initech-Software/web to Globex, default task MOB-7 Scraper.")
        self.assertEqual(self.saved()["remotes"], [{"remote": "Initech-Software/web", "project": "Globex",
                                                    "ticket_prefixes": [], "default_task": "MOB-7 Scraper"}])
        self.service().map_folder("Initech", remote="initech-software/WEB")
        self.assertEqual([r["project"] for r in self.saved()["remotes"]], ["Initech"])

    def test_map_folder_remote_errors(self):
        with self.assertRaises(TrackerError) as e:
            self.service().map_folder("Initech", folder=str(self.git_repo(self.other / "local")), remote=True)
        self.assertIn("isn't in a git repo with an `origin` remote", str(e.exception))
        for bad in ("a/b/c", "a//b", "/"):
            with self.assertRaises(TrackerError):
                self.service().map_folder("Initech", folder=str(self.other), remote=bad)
        self.assertNotIn("remotes", self.saved())

    def test_a_prompt_in_any_folder_of_the_repo_tracks_its_project(self):
        (self.repo / "src").mkdir()
        self.service().map_folder("Initech", folder=str(self.repo), prefixes="ui", remote=True)
        self.assertEqual(self.prompt("UI-2670 please", folder=self.repo / "src"), ["Fake tracker: tracking Initech / UI-2670 Filters"])
        self.assertTrue(self.timer().is_on("1", "11"))
        st = self.service().status()
        self.assertEqual(st["working_on"]["project"], "Initech")
        self.assertEqual(st["remotes"], [{"remote": "Initech-Software", "project": "Initech", "ticket_prefixes": ["UI"]}])

    def test_status_lists_no_remotes_by_default(self):
        self.assertEqual(self.service().status()["remotes"], [])


if __name__ == "__main__":
    unittest.main()
