"""The person decides what is logged: a chat, a folder or git owner for good, or nothing more today."""
from __future__ import annotations

import dataclasses
import json
import unittest
import unittest.mock

from timelog import config
from timelog.model import ACTIVITY, END, PROMPT, Target
from timelog.trackers import TrackerError

from .test_service import ServiceCase


class SetLoggingCase(ServiceCase):
    def set(self, on, scope="chat", folder=None, remote=None, cwd=None):
        return self.service().set_logging(on, scope, folder and str(folder), remote, cwd=str(cwd or self.initech))

    def starts(self):
        return [c for c in self.fake_state()["calls"] if c[0] == "start"]


class ChatOff(SetLoggingCase):
    def test_it_stops_the_timer_and_later_prompts_never_start_it(self):
        self.prompt("UI-2670")
        said = self.set(False)
        self.assertIn("Work in this chat isn't logged until the person asks to log it.", said)
        self.assertIn("stopped Initech / UI-2670 Filters", said)
        self.assertFalse(self.timer().tracking)
        reply = self.full("now UI-2670 again")
        self.assertEqual((reply.person, reply.agent), ([], []))
        self.assertFalse(self.timer().tracking)
        self.assertEqual(len(self.starts()), 1)

    def test_other_chats_still_log(self):
        self.prompt("UI-2670", session="a")
        self.set(False)
        self.prompt("hello", session="b")
        self.assertTrue(self.timer().is_on("1", None))

    def test_the_timer_moves_to_the_same_projects_other_chat(self):
        self.prompt("carry on", session="b")
        self.clock.advance(1)
        self.prompt("UI-2670", session="a")
        self.assertTrue(self.timer().is_on("1", "11"))
        self.assertIn("tracking Initech", self.set(False))
        self.assertTrue(self.timer().is_on("1", None))
        self.assertTrue(self.service().owns())

    def test_the_timer_moves_to_the_other_projects_tickets(self):
        self.prompt("MOB-7", folder=self.globex, session="b")
        self.prompt("UI-2670", session="a")
        self.service().choose("Initech", str(self.initech), by_person=True)
        self.assertTrue(self.timer().is_on("1", "11"))
        self.assertIn("The timer is now on Globex / MOB-7 Scraper.", self.set(False))
        self.assertTrue(self.timer().is_on("2", "21"))

    def test_a_timer_on_other_work_is_left_alone(self):
        self.prompt("MOB-7", folder=self.globex, session="b")
        self.prompt("hi", folder=self.other, session="a")
        said = self.set(False, cwd=self.other)
        self.assertIn("The timer still runs on Globex / MOB-7 Scraper; that isn't this work.", said)
        self.assertTrue(self.timer().is_on("2", "21"))

    def test_a_timer_the_person_set_is_left_alone(self):
        self.tracker.start(Target("1", "12", "Initech / General"))
        self.prompt("hi")
        self.assertIn("still runs on Initech / General", self.set(False))
        self.assertTrue(self.timer().tracking)

    def test_the_agent_cannot_switch_until_the_person_asks(self):
        self.prompt("UI-2670")
        self.set(False)
        self.assertIn("said not to log this chat's work", self.service().switch("UI-2670", cwd=str(self.initech)))
        self.assertFalse(self.timer().tracking)
        self.assertIn("tracking", self.prompt_then(lambda: self.set(True)))
        self.assertTrue(self.timer().is_on("1", "11"))
        self.prompt("more")
        self.assertTrue(self.timer().is_on("1", "11"))

    def prompt_then(self, act):
        self.clock.advance(1)
        self.assertEqual(self.prompt("log this again"), [])
        return act()

    def test_the_persons_switch_in_a_terminal_does_not_turn_it_back_on(self):
        self.prompt("UI-2670")
        self.set(False)
        self.service().switch("UI-2670", cwd=str(self.initech), by_person=True)
        self.assertTrue(self.timer().is_on("1", "11"))
        self.assertEqual(self.prompt("something personal"), [])
        self.assertEqual(len(self.service().status()["chats_not_logged"]), 1)

    def test_resume_also_turns_it_back_on(self):
        self.prompt("UI-2670")
        self.set(False)
        self.prompt("start the timer")
        self.service().switch(cwd=str(self.initech), resume=True)
        self.assertTrue(self.timer().is_on("1", "11"))

    def test_the_agent_may_still_stop_from_it(self):
        self.prompt("UI-2670", session="b")
        self.prompt("personal", session="a")
        self.set(False)
        self.assertIn("stopped", self.service().stop(by_person=False, cwd=str(self.initech)))

    def test_activity_in_it_does_not_keep_the_timer_running(self):
        self.prompt("UI-2670", session="b")
        self.clock.advance(1)
        self.prompt("personal", session="a")
        self.set(False)
        self.clock.advance(16)
        self.activity(session="a")
        self.assertEqual(self.service().tick(), "idle")
        self.assertFalse(self.timer().tracking)

    def test_it_holds_when_the_chat_is_resumed_days_later(self):
        self.prompt("UI-2670")
        self.set(False)
        self.clock.advance(3 * 24 * 60)
        self.assertEqual(self.prompt("UI-2670"), [])
        self.assertFalse(self.timer().tracking)

    def test_it_is_the_chat_that_asked_even_when_another_one_was_prompted_since(self):
        self.prompt("UI-2670", session="a")
        self.clock.advance(0.1)
        self.prompt("UI-1", session="b")
        self.service().handle(dataclasses.replace(self.ev(ACTIVITY, session="a"), asking=True))
        self.set(False)
        sessions = self.service().state.read()["sessions"]
        self.assertEqual([bool(sessions[f"claude-code:{k}"].get("off")) for k in "ab"], [True, False])
        self.set(False)
        self.assertTrue(self.service().state.read()["sessions"]["claude-code:b"]["off"], "the caller holds for one call")

    def test_an_agent_nobody_is_attending_is_refused(self):
        self.prompt("UI-2670")
        self.clock.advance(31)
        self.assertIn("hasn't prompted in this folder", self.set(False))
        self.assertTrue(self.timer().tracking)

    def test_no_linear_comment_is_asked_of_it(self):
        self.prompt("UI-2670")
        self.clock.advance(12)
        self.set(False)
        end = dataclasses.replace(self.ev(ACTIVITY), turn_end=True, waiting=True)
        self.assertIsNone(self.service().handle_full(end).block)

    def test_the_shared_task_loses_its_ticket(self):
        state = self.fake_state()
        state["can_create"] = True
        (self.home / "fake_tracker.json").write_text(json.dumps(state))
        for ticket, session in (("QA-1", "c"), ("UI-1", "b"), ("UI-2", "a")):
            self.clock.advance(0.1)
            self.prompt(ticket, session=session)
        self.assertIn("QA-1 + UI-1 + UI-2", self.timer().label)
        self.assertIn("Initech / QA-1 + UI-1", self.set(False))
        self.assertEqual(self.timer().label, "Initech / QA-1 + UI-1")

    def test_a_stop_that_fails_is_said_and_retried_by_the_watchdog(self):
        self.prompt("UI-2670")
        real, self.tracker.stop = self.tracker.stop, unittest.mock.Mock(side_effect=TrackerError("no answer"))
        self.assertIn("no answer", self.set(False))
        self.tracker.stop = real
        self.clock.advance(16)
        self.assertEqual(self.service().tick(), "idle")
        self.assertFalse(self.timer().tracking)

    def test_status_lists_it(self):
        self.prompt("UI-2670")
        self.set(False)
        self.assertEqual(self.service().status()["chats_not_logged"], [config.normalize(str(self.initech))])
        self.service().handle(self.ev(END))
        self.assertEqual(self.service().status()["chats_not_logged"], [])


class FolderPersonal(SetLoggingCase):
    def test_an_unmapped_folder_is_never_asked_about(self):
        self.assertIn("isn't mapped", self.full("hi", folder=self.other).person[0])
        said = self.set(False, "folder", cwd=self.other)
        self.assertIn(f"Work in {config.normalize(str(self.other))} isn't logged and timelog won't ask about it.", said)
        for session in ("a", "new"):
            reply = self.full("hi", folder=self.other, session=session)
            self.assertEqual((reply.person, reply.agent), ([], []))

    def test_a_mapped_folder_stops_and_stays_off_for_new_chats(self):
        self.prompt("UI-2670")
        self.assertIn("stopped", self.set(False, "folder"))
        self.prompt("UI-2670", session="new")
        self.assertFalse(self.timer().tracking)
        self.assertIn("said not to log", self.service().switch("UI-2670", cwd=str(self.initech)))

    def test_on_again_uses_the_old_mapping(self):
        self.prompt("UI-2670")
        self.set(False, "folder")
        self.prompt("log this folder again")
        self.set(True, "folder")
        self.assertTrue(self.timer().is_on("1", None))
        self.assertEqual(config.load(self.home)["personal"], [])

    def test_mapping_it_ends_the_rule(self):
        self.prompt("hi", folder=self.other)
        self.set(False, "folder", cwd=self.other)
        self.service().map_folder("Initech", str(self.other))
        self.prompt("hi", folder=self.other)
        self.assertTrue(self.timer().is_on("1", None))

    def test_this_chat_can_still_be_logged_when_the_person_asks(self):
        self.prompt("hi", folder=self.other)
        self.set(False, "folder", cwd=self.other)
        self.prompt("log this chat to Initech", folder=self.other)
        switch = lambda **kw: self.service().switch(project="Initech", cwd=str(self.other), **kw)
        self.assertIn("said not to log", switch())
        self.assertIn("with a project and `resume: true`", self.set(True, cwd=self.other))
        self.assertIn("tracking Initech", switch(resume=True))

    def test_a_chat_pinned_there_and_resumed_later_is_not_logged(self):
        self.prompt("hi", folder=self.other)
        self.service().switch(project="Initech", cwd=str(self.other), by_person=True)
        self.service().handle(self.ev(END, self.other))
        self.prompt("UI-2670", session="b")
        self.set(False, "folder", folder=self.other)
        self.assertTrue(self.timer().tracking)
        self.service().stop()
        self.service().state.path.write_text(json.dumps(dict(self.service().state.read(), paused=None)))
        self.prompt("back", folder=self.other)
        self.assertFalse(self.timer().tracking)

    def test_a_personal_folder_inside_a_mapped_one(self):
        mine = self.initech / "mine"
        mine.mkdir()
        self.prompt("hi")
        self.set(False, "folder", folder=mine)
        self.assertTrue(self.timer().tracking)
        self.service().handle(self.ev(END))
        self.prompt("hi", folder=mine, session="b")
        self.assertFalse(self.timer().tracking)

    def test_a_mapped_folder_inside_a_personal_one_is_logged(self):
        self.prompt("hi", folder=self.work)
        self.set(False, "folder", folder=self.work)
        self.prompt("UI-2670", session="b")
        self.assertTrue(self.timer().is_on("1", "11"))

    def test_a_git_owner_covers_every_repo_of_theirs(self):
        one, two = (self.git_repo(self.work / n, f"git@github.com:me/{n}.git") for n in ("one", "two"))
        self.prompt("hi", folder=one)
        self.assertIn("the repos of me isn't logged", self.set(False, remote=True, cwd=one))
        reply = self.full("hi", folder=two, session="b")
        self.assertEqual((reply.person, reply.agent), ([], []))

    def test_an_owner_repo_mapping_beats_a_personal_owner(self):
        self.write_config(personal=[{"remote": "me"}], remotes=[{"remote": "me/work", "project": "Initech"}])
        self.prompt("hi", folder=self.git_repo(self.work / "work", "https://github.com/me/work.git"))
        self.assertTrue(self.timer().is_on("1", None))

    def test_the_agent_is_asked_once_when_a_logged_chat_changes_files_there(self):
        mine = self.git_repo(self.work / "mine")
        self.write_config(personal=[{"folder": str(mine)}])
        self.prompt("UI-2670")
        for _ in range(2):
            self.service().handle(dataclasses.replace(self.ev(ACTIVITY), touched=(str(mine / "x.py"),)))
            self.clock.advance(1)
            asked = [m for m in self.full("go on").agent if "marked personal" in m]
            self.assertEqual(len(asked), 0 if _ else 1)
        self.assertTrue(self.timer().is_on("1", "11"))


class Today(SetLoggingCase):
    def test_nothing_starts_today_even_when_no_timer_ran(self):
        self.prompt("hi", folder=self.other)
        self.assertIn("nothing for the rest of today", self.set(False, "today", cwd=self.other))
        self.prompt("UI-2670", session="b")
        self.assertFalse(self.timer().tracking)
        self.clock.advance(24 * 60)
        self.prompt("UI-2670", session="b")
        self.assertTrue(self.timer().tracking)

    def test_it_stops_timelogs_timer(self):
        self.prompt("UI-2670")
        self.assertIn("stopped Initech / UI-2670 Filters", self.set(False, "today"))
        self.assertFalse(self.timer().tracking)


class Doors(SetLoggingCase):
    def test_the_command_line(self):
        self.prompt("UI-2670")
        out = self.run_cli("log", "off", now=self.clock())
        self.assertIn("isn't logged until", out.stdout, out.stderr)
        self.assertFalse(self.timer().tracking)
        self.assertIn("Chats not logged:", self.run_cli("status", now=self.clock()).stdout)
        self.run_cli("log", "on", now=self.clock())
        self.assertTrue(self.timer().is_on("1", "11"))
        out = self.run_cli("log", "off", "--folder", str(self.other), now=self.clock())
        self.assertIn("won't ask about it", out.stdout, out.stderr)
        self.assertIn("Personal, never logged:", self.run_cli("status", now=self.clock()).stdout)

    def test_an_unknown_scope_is_refused(self):
        with self.assertRaises(TrackerError):
            self.set(False, "week")


if __name__ == "__main__":
    unittest.main()
