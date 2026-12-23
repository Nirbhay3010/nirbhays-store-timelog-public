"""Parallel tickets, two projects, descriptions and Linear comments (spec 2026-12-21-timelog-parallel-tickets-design.md)."""
from __future__ import annotations

import dataclasses
import json
import unittest

from timelog.agents import get_adapter
from timelog.model import ACTIVITY, END, PROMPT, Reply, Target
from timelog.service import Service, _session_tickets, set_key
from timelog.trackers import TrackerError

from .test_service import ServiceCase


class ParallelCase(ServiceCase):
    def setUp(self):
        super().setUp()
        self.can_create(True)

    def can_create(self, on: bool) -> None:
        data = json.loads((self.home / "fake_tracker.json").read_text())
        data["can_create"] = on
        (self.home / "fake_tracker.json").write_text(json.dumps(data))

    def turn_end(self, session="a", folder=None, automated=False) -> Reply:
        ev = dataclasses.replace(self.ev(ACTIVITY, folder, session=session), turn_end=True, automated=automated)
        return self.service().handle_full(ev)

    def end(self, session="a", folder=None) -> Reply:
        return self.service().handle_full(self.ev(END, folder, session=session))

    def waiting(self, session="a", folder=None) -> Reply:
        ev = dataclasses.replace(self.ev(ACTIVITY, folder, session=session), waiting=True)
        return self.service().handle_full(ev)

    def task_named(self, name):
        return next((t for t in self.fake_state()["tasks"] if t["name"] == name), None)

    def shared(self):
        """Sessions a and b on UI-2670 and UI-2671 in Initech, sharing one created task."""
        self.full("UI-2670", session="a")
        return self.full("UI-2671", session="b")


class SharedTask(ParallelCase):
    def test_two_sessions_in_one_project_share_a_created_task(self):
        reply = self.shared()
        task = self.task_named("UI-2670 + UI-2671")
        self.assertIsNotNone(task)
        self.assertTrue(self.timer().is_on("1", task["id"]))
        self.assertIn("tracking Initech / UI-2670 + UI-2671", " ".join(reply.person))
        self.assertTrue(any("`describe`" in m for m in reply.agent))

    def test_a_prompt_that_moves_the_timer_to_a_new_shared_task_says_the_time_goes_there(self):
        self.can_create(False)
        self.full("UI-2670", session="a")
        self.full("UI-2671", session="b")
        self.can_create(True)
        lines = [m for m in self.full("carry on", session="a").agent if "time goes to" in m]
        self.assertEqual(len(lines), 1)
        self.assertIn("time goes to Initech / UI-2670 + UI-2671", lines[0])

    def test_an_existing_shared_task_is_reused_even_when_described(self):
        data = self.fake_state()
        data["tasks"].append({"id": "50", "name": "UI-2670 + UI-2671: filters", "project_id": "1"})
        (self.home / "fake_tracker.json").write_text(json.dumps(data))
        reply = self.shared()
        self.assertTrue(self.timer().is_on("1", "50"))
        self.assertNotIn("create_task", [c[0] for c in self.fake_state()["calls"]])
        self.assertFalse(any("`describe`" in m for m in reply.agent))

    def test_a_shared_task_is_not_either_tickets_own_task(self):
        data = self.fake_state()
        data["tasks"] = [t for t in data["tasks"] if t["id"] != "11"]
        data["tasks"].append({"id": "50", "name": "UI-2670 + UI-2671", "project_id": "1"})
        (self.home / "fake_tracker.json").write_text(json.dumps(data))
        self.full("UI-2670")
        self.assertTrue(self.timer().is_on("1", None))

    def test_tickets_sort_by_number_so_the_same_set_reuses_its_task(self):
        self.assertEqual(set_key(["UI-10", "UI-9", "QA-3", "UI-9"]), "QA-3 + UI-9 + UI-10")

    def test_a_ticket_in_progress_elsewhere_keeps_the_timer_when_this_session_names_none(self):
        self.full("UI-2670", session="a")
        self.full("what does this repo do?", session="b")
        self.assertTrue(self.timer().is_on("1", "11"))

    def test_without_task_creation_the_focus_ticket_is_tracked_alone_and_the_person_told_once(self):
        self.can_create(False)
        self.full("UI-2670", session="b")
        reply = self.full("UI-2671", session="a")
        self.assertTrue(self.timer().is_on("1", None))
        self.assertIn("need a shared task", reply.person[0])
        self.assertIn("Tracking UI-2671 alone", reply.person[0])
        self.assertFalse(any("need a shared task" in m for m in self.full("go on UI-2671", session="a").person))

    def test_a_failed_create_falls_back_and_is_not_retried_that_day(self):
        calls = []

        def create_task(project_id, summary):
            calls.append(summary)
            raise TrackerError("Hubstaff API POST /projects/1/tasks failed with HTTP 500")

        self.tracker.create_task = create_task
        svc = self.service()
        svc.handle_full(self.ev(PROMPT, text="UI-2670", session="a"))
        reply = svc.handle_full(self.ev(PROMPT, text="UI-2671", session="b"))
        self.assertIn("their shared task isn't ready. Hubstaff API POST /projects/1/tasks failed with HTTP 500.",
                      " ".join(reply.person))
        svc.handle_full(self.ev(PROMPT, text="still on UI-2671", session="b"))
        self.assertEqual(calls, ["UI-2670 + UI-2671"])
        self.assertTrue(self.timer().is_on("1", None))
        self.assertIn("error", [e["action"] for e in self.log_lines()])

    def test_the_timer_follows_when_a_tickets_session_ends(self):
        self.shared()
        self.end(session="b")
        self.assertTrue(self.timer().is_on("1", "11"))

    def test_the_timer_follows_when_a_tickets_session_goes_idle(self):
        self.shared()
        self.clock.advance(10)
        self.activity(session="a")
        self.clock.advance(6)
        self.assertIsNone(self.service().tick())
        self.assertTrue(self.timer().is_on("1", "11"))

    def test_a_shared_task_being_created_is_not_created_again_meanwhile(self):
        original, calls = self.tracker.create_task, []

        def create_task(project_id, summary):
            calls.append(summary)
            if len(calls) == 1:
                self.full("also UI-2670", session="c")
            return original(project_id, summary)

        self.tracker.create_task = create_task
        self.shared()
        self.assertEqual(calls, ["UI-2670 + UI-2671"])
        self.assertTrue(self.timer().is_on("1", self.task_named("UI-2670 + UI-2671")["id"]))

    def test_a_created_task_the_tracker_does_not_list_yet_is_not_created_again(self):
        original = self.tracker.tasks
        self.tracker.tasks = lambda project_id: [t for t in original(project_id) if "+" not in t.name]
        self.shared()
        self.clock.advance(11)  # past the task cache
        self.activity(session="a")
        self.full("more on UI-2671", session="b")
        self.assertEqual([c[0] for c in self.fake_state()["calls"]].count("create_task"), 1)
        self.assertTrue(self.timer().is_on("1", self.task_named("UI-2670 + UI-2671")["id"]))

    def test_a_tick_leaves_the_once_a_day_notice_for_the_persons_next_prompt(self):
        self.can_create(False)
        for session, ticket in (("a", "UI-2670"), ("b", "UI-2671"), ("c", "UI-2672")):
            self.full(ticket, session=session)
        self.clock.advance(10)
        self.activity(session="a")
        self.activity(session="c")
        self.clock.advance(6)
        self.service().tick()
        reply = self.full("go on", session="a")
        self.assertTrue(any("UI-2670 + UI-2672 are in progress together" in m for m in reply.person))

    def test_no_shared_task_is_made_after_a_stop_by_hand(self):
        self.full("UI-2670", session="a")
        self.tracker.stop()
        reply = self.full("UI-2670 and UI-2671 together", session="a")
        self.assertIsNone(self.task_named("UI-2670 + UI-2671"))
        self.assertIn("keeps it off today", reply.person[0])
        self.assertFalse(self.timer().tracking)

    def test_ticks_do_not_retry_a_set_the_timer_cannot_cover(self):
        self.can_create(False)
        self.full("UI-2670", session="a")
        self.full("UI-2671", session="b")
        self.clock.advance(1)
        self.service().tick()
        calls = len(self.fake_state()["calls"])
        status_reads = []
        original = self.tracker.status
        self.tracker.status = lambda: status_reads.append(1) or original()
        for _ in range(3):
            self.clock.advance(1)
            self.service().tick()
        # Each tick reads the timer once, to notice a stop by hand, and changes nothing.
        self.assertEqual((len(self.fake_state()["calls"]), status_reads), (calls, [1, 1, 1]))

    def test_a_switch_pin_still_wins_over_the_set(self):
        self.full("UI-2670", session="a")
        self.service().switch(project="Initech", task="General", cwd=str(self.initech))
        self.full("UI-2671", session="b")
        self.full("carry on", session="a")
        self.assertTrue(self.timer().is_on("1", "12"))

    def test_a_hand_set_timer_is_left_alone(self):
        self.full("UI-2670", session="a")
        self.tracker.stop()
        from timelog.model import Target
        self.tracker.start(Target("1", "12", "theirs"))
        self.full("carry on", session="b")
        self.assertTrue(self.timer().is_on("1", "12"))


class TwoProjects(ParallelCase):
    def test_a_second_project_asks_and_leaves_the_timer(self):
        self.full("UI-2670", session="a")
        reply = self.full("MOB-7", folder=self.globex, session="b")
        self.assertTrue(self.timer().is_on("1", "11"))
        self.assertIn("Globex (MOB-7); Initech (UI-2670)", reply.person[0])
        self.assertTrue(any("ask the person which project" in m for m in reply.agent))
        self.assertEqual(self.service().status()["waiting_for_project_choice"], ["globex", "initech"])
        self.assertEqual(self.full("again MOB-7", folder=self.globex, session="b").agent, [])

    def test_the_answer_moves_the_timer_and_holds(self):
        self.full("UI-2670", session="a")
        self.full("MOB-7", folder=self.globex, session="b")
        out = self.service().switch(project="Globex", cwd=str(self.globex))
        self.assertIn("tracking Globex / MOB-7 Scraper", out)
        self.assertTrue(self.timer().is_on("2", "21"))
        reply = self.full("back to UI-2670", session="a")
        self.assertTrue(self.timer().is_on("2", "21"))
        self.assertEqual(reply.agent, [])

    def test_after_the_answer_prompts_are_not_told_to_move_the_time(self):
        self.full("UI-2670", session="a")
        self.full("MOB-7", folder=self.globex, session="b")
        self.service().switch(project="Globex", cwd=str(self.globex))
        self.assertFalse(any("time goes to" in m for m in self.full("carry on", session="a").agent))

    def start_that_never_took(self):
        """Leave the timer off without the person stopping it: the first start never takes effect."""
        real_start = self.fail_start(takes_effect=False)
        self.full("UI-2670", session="a")
        self.tracker.start = real_start
        self.assertFalse(self.timer().tracking)

    def test_the_answer_can_start_a_stopped_timer_after_two_minutes(self):
        self.start_that_never_took()
        self.full("MOB-7", folder=self.globex, session="b")
        self.clock.advance(4)
        self.full("Globex", folder=self.globex, session="b")
        self.service().switch(project="Globex", cwd=str(self.globex))
        self.assertTrue(self.timer().is_on("2", "21"))

    def test_after_the_person_stops_the_timer_nobody_is_asked_which_project_gets_the_time(self):
        self.full("UI-2670", session="a")
        self.tracker.stop()
        reply = self.full("MOB-7", folder=self.globex, session="b")
        self.assertFalse(any("which project" in m for m in reply.agent))
        self.assertIn("keeps it off today", reply.person[0])
        self.assertNotIn("choice_pending", self.service().state.read())
        self.assertFalse(self.timer().tracking)

    def test_an_agents_late_answer_never_starts_a_stopped_timer(self):
        self.start_that_never_took()
        self.full("MOB-7", folder=self.globex, session="b")
        self.clock.advance(4)
        self.assertIn("2 minutes", self.service().switch(project="Globex", cwd=str(self.globex)))
        self.assertFalse(self.timer().tracking)

    def test_a_person_prompting_elsewhere_while_the_answers_task_is_created_keeps_their_answer(self):
        self.full("UI-2670", session="a")
        self.full("MOB-7", folder=self.globex, session="b")
        self.full("UI-2671", session="c")
        self.full("Initech", session="a")
        self.assertIsNone(self.task_named("UI-2670 + UI-2671"))
        real_create = self.tracker.create_task

        def create(project_id, name):
            task = real_create(project_id, name)
            self.clock.advance(0.5)
            self.full("more MOB-7", folder=self.globex, session="b")
            return task

        self.tracker.create_task = create
        # The timer isn't on the Globex work they prompted about, so the Initech agent still carries out the answer.
        self.assertIn("tracking Initech / UI-2670 + UI-2671", self.service().switch(project="Initech",
                                                                                   cwd=str(self.initech)))
        self.assertTrue(self.timer().is_on("1", self.task_named("UI-2670 + UI-2671")["id"]))

    def test_an_agent_cannot_finish_an_answer_once_the_person_works_on_the_timers_project_elsewhere(self):
        self.full("UI-2670", session="a")
        self.full("MOB-7", folder=self.globex, session="b")
        self.service().switch(project="Globex", cwd=str(self.globex), by_person=True)
        self.full("more MOB-7", folder=self.globex, session="b")
        self.assertIn("another folder", self.service().switch(task="General", cwd=str(self.initech)))
        self.assertTrue(self.timer().is_on("2", "21"))

    def test_the_answer_ignores_a_session_pinned_to_that_project_from_an_unmapped_folder(self):
        notes = self.work / "notes"
        notes.mkdir()
        self.full("hello", folder=notes, session="a")
        self.service().switch(project="Globex", task="MOB-7 Scraper", cwd=str(notes), by_person=True)
        self.full("carry on", folder=notes, session="a")
        self.full("MOB-7", folder=self.globex, session="b")
        self.full("UI-2670", session="c")
        self.assertIn("waiting_for_project_choice", self.service().status())
        self.service().switch(project="Globex", cwd=str(self.globex), by_person=True)
        self.assertTrue(self.timer().is_on("2", "21"))

    def test_the_timer_moves_to_the_other_project_when_the_chosen_ones_last_session_ends(self):
        self.full("UI-2670", session="a")
        self.full("MOB-7", folder=self.globex, session="b")
        self.service().switch(project="Globex", cwd=str(self.globex), by_person=True)
        self.assertTrue(self.timer().is_on("2", "21"))
        self.end(session="b", folder=self.globex)
        self.assertTrue(self.timer().is_on("1", "11"))
        self.assertNotIn("chosen_project", self.service().status())

    def choose_initech(self):
        self.full("UI-2670", session="a")
        self.full("MOB-7", folder=self.globex, session="b")
        self.service().switch(project="Initech", cwd=str(self.initech), by_person=True)
        self.assertTrue(self.timer().is_on("1", "11"))

    def test_the_timer_moves_to_the_other_projects_tickets_once_the_chosen_projects_agent_finishes(self):
        self.choose_initech()
        self.waiting(session="a")
        for _ in range(3):
            self.clock.advance(2)
            self.service().handle(self.ev(ACTIVITY, self.globex, session="b"))
        self.assertIsNone(self.service().tick())
        self.assertTrue(self.timer().is_on("2", "21"))
        self.assertNotIn("chosen_project", self.service().status())

    def test_the_timer_stops_when_the_other_projects_work_is_due_to_stop_too(self):
        self.choose_initech()
        self.clock.advance(31)
        self.service().handle(self.ev(ACTIVITY, self.globex, session="b"))
        self.waiting(session="a")
        self.clock.advance(5)
        self.assertEqual(self.service().tick(), "done")
        self.assertFalse(self.timer().tracking)

    def test_once_the_chosen_projects_agent_finished_a_prompt_in_the_other_project_takes_the_time(self):
        self.choose_initech()
        self.waiting(session="a")
        self.clock.advance(6)
        self.full("carry on", folder=self.globex, session="b")
        self.assertTrue(self.timer().is_on("2", "21"))

    def test_closing_a_pinned_session_hands_the_timer_to_the_other_projects_tickets(self):
        self.choose_initech()
        self.full("keep going", session="a")
        self.service().switch(task="General", cwd=str(self.initech), by_person=True)
        self.assertTrue(self.timer().is_on("1", "12"))
        self.end(session="a")
        self.assertTrue(self.timer().is_on("2", "21"))

    def test_a_pinned_pair_whose_agent_finished_does_not_take_the_timer_back(self):
        self.full("UI-2670", session="a")
        self.service().switch("UI-2670", tickets=["UI-2671"], cwd=str(self.initech), by_person=True)
        self.full("MOB-7", folder=self.globex, session="b")
        self.service().switch(project="Initech", cwd=str(self.initech), by_person=True)
        self.full("keep going", session="a")
        pair = self.task_named("UI-2670 + UI-2671")["id"]
        self.assertTrue(self.timer().is_on("1", pair))
        self.waiting(session="a")
        for _ in range(3):
            self.clock.advance(2)
            self.service().handle(self.ev(ACTIVITY, self.globex, session="b"))
        self.service().tick()
        for _ in range(6):
            self.clock.advance(1)
            self.service().handle(self.ev(ACTIVITY, self.globex, session="b"))
            self.service().tick()
            self.assertTrue(self.timer().is_on("2", "21"))

    def test_the_timer_moves_to_the_other_project_even_when_its_agent_pinned_its_ticket(self):
        self.full("MOB-7", folder=self.globex, session="b")
        self.service().switch("MOB-7", cwd=str(self.globex))
        self.full("UI-2670", session="a")
        self.service().switch(project="Initech", cwd=str(self.initech), by_person=True)
        self.assertTrue(self.timer().is_on("1", "11"))
        self.waiting(session="a")
        for _ in range(3):
            self.clock.advance(2)
            self.service().handle(self.ev(ACTIVITY, self.globex, session="b"))
        self.assertIsNone(self.service().tick())
        self.assertTrue(self.timer().is_on("2", "21"))

    def test_the_choice_ends_when_one_project_is_left(self):
        self.full("UI-2670", session="a")
        self.full("MOB-7", folder=self.globex, session="b")
        self.service().switch(project="Globex", cwd=str(self.globex))
        self.end(session="b", folder=self.globex)
        self.full("UI-2670 again", session="a")
        self.assertTrue(self.timer().is_on("1", "11"))
        self.assertNotIn("chosen_project", self.service().status())


class ProjectsById(ParallelCase):
    def test_a_task_created_with_a_project_id_keeps_the_timer_with_the_sessions_project(self):
        self.full("UI-2671")
        self.assertIn("Created task", self.service().create_task("UI-2671", "Grid", project="1", cwd=str(self.initech)))
        task = self.task_named("UI-2671 Grid")
        self.assertTrue(self.timer().is_on("1", task["id"]))
        self.clock.advance(1)
        self.assertIsNone(self.service().tick())
        self.assertTrue(self.timer().is_on("1", task["id"]))

    def test_a_folder_mapped_to_a_project_id_keeps_and_stops_its_timer_like_any_other(self):
        cfg = self.write_config()
        cfg["mappings"][0]["project"] = "1"
        (self.home / "config.json").write_text(json.dumps(cfg))
        self.full("carry on")
        self.clock.advance(1)
        self.assertIsNone(self.service().tick())
        self.assertTrue(self.timer().is_on("1", None))
        self.full("hi", folder=self.other, session="b")
        self.end()
        self.assertFalse(self.timer().tracking)

    def test_a_switch_to_a_project_id_keeps_the_timer_with_the_session(self):
        self.full("UI-2670")
        self.assertIn("tracking Globex / MOB-7 Scraper",
                      self.service().switch(project="2", task="MOB-7 Scraper", cwd=str(self.initech)))
        self.clock.advance(1)
        self.assertIsNone(self.service().tick())
        self.assertTrue(self.timer().is_on("2", "21"))


class Describe(ParallelCase):
    def test_describe_renames_the_shared_task(self):
        self.shared()
        out = self.service().describe("  Filters   and search  ", cwd=str(self.initech))
        self.assertEqual(out, "Renamed the shared task to 'UI-2670 + UI-2671: Filters and search'.")
        self.assertEqual(self.timer().task_name, "UI-2670 + UI-2671: Filters and search")
        self.assertEqual(self.service().status()["started_by_timelog"], "Initech / UI-2670 + UI-2671: Filters and search")
        self.assertFalse(any("`describe`" in m for m in self.full("go on", session="b").agent))

    def test_descriptions_are_cut_to_60_characters(self):
        self.shared()
        self.service().describe("x" * 80, cwd=str(self.initech))
        self.assertEqual(self.timer().task_name, "UI-2670 + UI-2671: " + "x" * 60)

    def test_nothing_to_describe_off_a_shared_task(self):
        self.full("UI-2670")
        self.assertIn("Nothing to describe", self.service().describe("filters", cwd=str(self.initech)))

    def test_a_description_with_a_slash_keeps_the_label_whole(self):
        self.shared()
        self.service().describe("filters / search", cwd=str(self.initech))
        self.service().describe("v2", cwd=str(self.initech))
        self.assertEqual(self.service().status()["started_by_timelog"], "Initech / UI-2670 + UI-2671: v2")

    def test_only_an_agent_in_the_tasks_project_is_asked_or_may_describe_it(self):
        for session, ticket in (("a", "UI-2670"), ("b", "UI-2671"), ("c", "UI-2672")):
            self.full(ticket, session=session)
        self.end(session="b")
        self.assertTrue(self.timer().is_on("1", self.task_named("UI-2670 + UI-2672")["id"]))
        reply = self.full("MOB-7", folder=self.globex, session="d")
        self.assertFalse(any("`describe`" in m for m in reply.agent))
        self.assertIn("Not renaming", self.service().describe("filters", cwd=str(self.globex)))
        self.assertTrue(any("`describe`" in m for m in self.full("go on", session="a").agent))

    def test_the_today_total_survives_a_rename(self):
        self.shared()
        self.clock.advance(20)
        self.service().describe("filters", cwd=str(self.initech))
        minutes = self.service().today()["minutes_started_by_timelog"]
        self.assertEqual(minutes.get("Initech / UI-2670 + UI-2671"), 20)


class Comments(ParallelCase):
    def test_a_ticket_left_after_ten_minutes_gets_one_comment_at_the_next_prompt(self):
        self.full("UI-2670")
        self.clock.advance(12)
        reply = self.full("now UI-2671")
        asks = [m for m in reply.agent if "Linear comment" in m]
        self.assertEqual(len(asks), 1)
        self.assertIn("- UI-2670: about 10 min", asks[0])
        self.assertIsNone(self.turn_end().block)

    def test_a_turn_end_that_asks_for_comments_is_not_the_end_of_the_turn(self):
        self.shared()
        self.clock.advance(10)
        self.activity(session="a")
        self.clock.advance(5)
        self.end(session="b")
        ask = dataclasses.replace(self.ev(ACTIVITY, session="a"), turn_end=True, waiting=True)
        self.assertIsNotNone(self.service().handle_full(ask).block)
        self.clock.advance(6)
        self.assertIsNone(self.service().tick())
        self.assertTrue(self.timer().tracking)

    def test_short_stints_get_no_comment(self):
        self.full("UI-2670")
        self.clock.advance(4)
        reply = self.full("now UI-2671")
        self.assertFalse(any("Linear comment" in m for m in reply.agent))

    def test_a_session_end_makes_comments_due_and_the_turn_end_hands_them_over_once(self):
        self.shared()
        self.clock.advance(10)
        self.activity(session="a")
        self.clock.advance(5)
        self.end(session="b")
        block = self.turn_end(session="a").block
        self.assertIn("- UI-2671: about 15 min, shared with UI-2670", block)
        self.assertNotIn("UI-2670:", block)
        self.assertIsNone(self.turn_end(session="a").block)

    def test_time_on_a_ticket_still_tracked_keeps_adding_up(self):
        self.shared()
        self.clock.advance(10)
        self.activity(session="a")
        self.clock.advance(5)
        self.end(session="b")
        self.clock.advance(30)
        self.service().stop(by_person=True)
        self.end(session="a")
        asks = [m for m in self.full("hello", session="c").agent if "Linear comment" in m]
        self.assertIn("- UI-2670: about 45 min, shared with UI-2671", asks[0])
        self.assertIn("- UI-2671: about 15 min, shared with UI-2670", asks[0])
        self.assertIsNone(self.turn_end(session="c").block)

    def test_a_scripted_turn_end_never_blocks(self):
        self.full("UI-2670")
        self.clock.advance(12)
        self.service().stop(by_person=True)
        self.assertIsNone(self.turn_end(automated=True).block)
        self.assertIsNotNone(self.turn_end().block)

    def test_zero_comment_minutes_turns_comments_off(self):
        cfg = self.write_config()
        cfg["comment_minutes"] = 0
        (self.home / "config.json").write_text(json.dumps(cfg))
        self.full("UI-2670")
        self.clock.advance(30)
        self.assertFalse(any("Linear comment" in m for m in self.full("now UI-2671").agent))

    def test_a_turn_end_ask_also_tells_the_person(self):
        self.full("UI-2670")
        self.clock.advance(12)
        self.service().stop(by_person=True)
        self.assertEqual(self.turn_end().person, ["timelog: asking the agent for a short Linear comment on UI-2670."])

    def test_a_ticket_goes_to_the_session_that_worked_on_it(self):
        self.full("UI-2670", session="a")
        self.full("hello", session="b")
        self.clock.advance(12)
        self.service().stop(by_person=True)
        self.assertIsNone(self.turn_end(session="b").block)
        self.assertIn("- UI-2670: about 10 min", self.turn_end(session="a").block)

    def test_time_before_the_person_stops_the_timer_by_hand_still_counts(self):
        self.full("UI-2670")
        self.clock.advance(20)
        self.activity()
        self.tracker.stop()
        self.clock.advance(30)
        asks = [m for m in self.full("now UI-2671").agent if "Linear comment" in m]
        self.assertIn("- UI-2670: about 20 min", asks[0])

    def test_tickets_on_the_same_fallback_task_keep_their_own_time(self):
        self.full("UI-9998")
        self.clock.advance(40)
        asks = [m for m in self.full("now UI-9999").agent if "Linear comment" in m]
        self.assertIn("- UI-9998: about 40 min", asks[0])
        self.clock.advance(5)
        self.assertFalse(any("Linear comment" in m for m in self.full("now UI-2670").agent))


class Unmapped(ParallelCase):
    def test_the_agent_is_asked_about_an_unmapped_folder_once(self):
        notes = self.work / "notes"
        notes.mkdir()
        first = self.full("hello", folder=notes, session="a")
        self.assertTrue(any("`map_folder`" in m for m in first.agent))
        self.clock.advance(60 * 30)
        self.assertEqual(self.full("hello", folder=notes, session="b").agent, [])


class AgentChannel(unittest.TestCase):
    def setUp(self):
        self.adapter = get_adapter("claude-code")

    def test_prompts_tell_the_agent_through_additional_context(self):
        out = json.loads(self.adapter.render(Reply(["shown"], ["for the agent"])))
        self.assertEqual(out["systemMessage"], "shown")
        self.assertEqual(out["hookSpecificOutput"], {"hookEventName": "UserPromptSubmit",
                                                     "additionalContext": "for the agent"})

    def test_a_turn_end_blocks_with_the_reason(self):
        out = json.loads(self.adapter.render(Reply(block="post the comments")))
        self.assertEqual(out, {"decision": "block", "reason": "post the comments"})

    def test_nothing_to_say_prints_nothing(self):
        self.assertEqual(self.adapter.render(Reply()), "")

    def test_only_a_fresh_stop_is_a_turn_end(self):
        base = {"hook_event_name": "Stop", "session_id": "s", "cwd": "/tmp"}
        self.assertTrue(self.adapter.parse(base, 0).turn_end)
        self.assertFalse(self.adapter.parse(dict(base, stop_hook_active=True), 0).turn_end)
        self.assertFalse(self.adapter.parse(dict(base, hook_event_name="SubagentStop"), 0).turn_end)

    def test_any_stop_or_a_fresh_session_means_the_agent_is_waiting(self):
        base = {"hook_event_name": "Stop", "session_id": "s", "cwd": "/tmp"}
        self.assertTrue(self.adapter.parse(base, 0).waiting)
        self.assertTrue(self.adapter.parse(dict(base, stop_hook_active=True), 0).waiting)
        for source in ("startup", "resume", "clear"):
            self.assertTrue(self.adapter.parse(dict(base, hook_event_name="SessionStart", source=source), 0).waiting)
        self.assertFalse(self.adapter.parse(dict(base, hook_event_name="SessionStart", source="compact"), 0).waiting)
        self.assertFalse(self.adapter.parse(dict(base, hook_event_name="SubagentStop"), 0).waiting)
        self.assertFalse(self.adapter.parse(dict(base, hook_event_name="PostToolUse"), 0).waiting)

    def test_other_agents_get_both_lists_as_lines(self):
        self.assertEqual(get_adapter("generic").render(Reply(["a"], ["b"], "c")), "a\nb\nc")



class OnePromptSeveralTickets(ParallelCase):
    def shared_task_id(self):
        return self.task_named("UI-2670 + UI-2671")["id"]

    def test_a_prompt_naming_two_tickets_shares_one_task(self):
        self.full("work on UI-2670 and UI-2671")
        self.assertTrue(self.timer().is_on("1", self.shared_task_id()))
        self.assertEqual(self.service().status()["working_on"]["tickets"], ["UI-2670", "UI-2671"])

    def test_naming_one_of_them_next_keeps_the_shared_task(self):
        self.full("work on UI-2670 and UI-2671")
        self.full("now the tests for UI-2671")
        self.assertTrue(self.timer().is_on("1", self.shared_task_id()))
        self.assertEqual([c[0] for c in self.fake_state()["calls"]].count("create_task"), 1)

    def test_naming_a_new_ticket_alone_moves_to_it(self):
        self.full("work on UI-2671 and UI-2672")
        self.assertTrue(self.timer().is_on("1", self.task_named("UI-2671 + UI-2672")["id"]))
        self.full("back to UI-2670")
        self.assertTrue(self.timer().is_on("1", "11"))
        self.assertEqual(self.service().status()["in_progress"], {"Initech": ["UI-2670"]})

    def test_a_prompt_naming_no_ticket_keeps_the_set(self):
        self.full("work on UI-2670 and UI-2671")
        self.full("run the tests")
        self.assertTrue(self.timer().is_on("1", self.shared_task_id()))

    def test_a_session_saved_before_ticket_sets_still_counts_its_ticket(self):
        self.full("UI-2670", session="a")
        with self.service().state.update() as st:
            st["sessions"]["claude-code:a"].pop("tickets", None)
        self.full("UI-2671 and UI-2672", session="b")
        task = self.task_named("UI-2670 + UI-2671 + UI-2672")
        self.assertIsNotNone(task)
        self.assertTrue(self.timer().is_on("1", task["id"]))

    def test_a_prompt_naming_several_tickets_releases_a_pin_on_one_of_them(self):
        self.full("UI-2670")
        self.service().switch(ticket="UI-2670", cwd=str(self.initech), by_person=True)
        self.full("work on UI-2670 and UI-2671")
        self.assertTrue(self.timer().is_on("1", self.shared_task_id()))

    def test_switch_with_no_ticket_resumes_the_whole_set(self):
        self.full("work on UI-2670 and UI-2671")
        self.service().stop(by_person=True, cwd=str(self.initech))
        self.service().switch(cwd=str(self.initech), by_person=True)
        self.assertTrue(self.timer().is_on("1", self.shared_task_id()))

    def test_an_explicit_switch_narrows_to_one_ticket(self):
        self.full("work on UI-2670 and UI-2671")
        self.assertTrue(self.timer().is_on("1", self.shared_task_id()))
        self.service().switch(ticket="UI-2670", cwd=str(self.initech), by_person=True)
        self.full("keep going")
        self.assertTrue(self.timer().is_on("1", "11"))
        self.assertEqual(self.service().status()["working_on"]["tickets"], ["UI-2670"])

    def test_both_tickets_get_their_comment_when_the_set_is_left(self):
        self.full("work on UI-2670 and UI-2671")
        self.clock.advance(15)
        asks = [m for m in self.full("UI-2672 next").agent if "Linear comment" in m]
        self.assertEqual(len(asks), 1)
        self.assertIn("- UI-2670: about 15 min, shared with UI-2671", asks[0])
        self.assertIn("- UI-2671: about 15 min, shared with UI-2670", asks[0])


class AgentNamesTickets(ParallelCase):
    def switch(self, *tickets, **kw):
        return self.service().switch(tickets=list(tickets), cwd=str(self.initech), **kw)

    def test_agent_switch_with_several_tickets_tracks_their_created_shared_task(self):
        self.full("carry on")
        msg = self.switch("UI-2670", "UI-2671")
        task = self.task_named("UI-2670 + UI-2671")
        self.assertIsNotNone(task)
        self.assertTrue(self.timer().is_on("1", task["id"]))
        self.assertIn("UI-2670 + UI-2671", msg)
        working = self.service().status()["working_on"]
        self.assertEqual(working["tickets"], ["UI-2670", "UI-2671"])
        self.assertEqual(working["pinned"], {"tickets": ["UI-2670", "UI-2671"]})

    def test_an_existing_shared_task_is_reused(self):
        data = self.fake_state()
        data["tasks"].append({"id": "50", "name": "UI-2670 + UI-2671: filters", "project_id": "1"})
        (self.home / "fake_tracker.json").write_text(json.dumps(data))
        self.full("carry on")
        self.switch("UI-2671", "UI-2670")
        self.assertTrue(self.timer().is_on("1", "50"))
        self.assertNotIn("create_task", [c[0] for c in self.fake_state()["calls"]])

    def test_a_single_ticket_with_its_title_stays_one_ticket(self):
        self.full("carry on")
        self.service().switch(ticket="UI-2670 Filters", cwd=str(self.initech))
        self.assertTrue(self.timer().is_on("1", "11"))
        self.assertNotIn("create_task", [c[0] for c in self.fake_state()["calls"]])

    def test_the_pinned_set_holds_while_prompts_name_none_or_one_of_them(self):
        self.full("carry on")
        self.switch("UI-2670", "UI-2671")
        shared = self.task_named("UI-2670 + UI-2671")["id"]
        self.full("keep going")
        self.full("now the tests for UI-2671")
        self.assertTrue(self.timer().is_on("1", shared))
        self.assertEqual(self.service().status()["working_on"]["pinned"], {"tickets": ["UI-2670", "UI-2671"]})
        self.assertEqual([c[0] for c in self.fake_state()["calls"]].count("create_task"), 1)

    def test_a_prompt_naming_a_ticket_outside_the_set_releases_it(self):
        self.full("carry on")
        self.switch("UI-2670", "UI-2671")
        self.full("back to UI-2670 and QA-5")
        self.assertIsNone(self.service().status()["working_on"]["pinned"])
        self.assertTrue(self.timer().is_on("1", self.task_named("QA-5 + UI-2670")["id"]))

    def test_agent_switch_with_several_tickets_is_still_guarded(self):
        self.assertIn("Not switching", self.switch("UI-2670", "UI-2671"))
        self.assertFalse(self.timer().tracking)

    def test_a_ticket_from_another_project_in_the_set_is_refused(self):
        self.full("carry on")
        self.assertIn("MOB-7 isn't one of this folder's tickets", self.switch("UI-2670", "MOB-7"))

    def test_several_tickets_and_a_task_are_refused(self):
        self.full("carry on")
        self.assertIn("not both", self.switch("UI-2670", "UI-2671", task="General"))

    def creates(self):
        return [c for c in self.fake_state()["calls"] if c[0] == "create_task"]

    def test_a_refused_switch_never_creates_a_task_when_the_person_set_the_timer(self):
        self.tracker.start(Target("1", "12", "Initech / General"))
        self.full("carry on")
        self.assertIn("set by the person", self.switch("UI-2670", "UI-2671"))
        self.assertEqual(self.creates(), [])
        self.assertTrue(self.timer().is_on("1", "12"))

    def test_a_late_switch_never_creates_a_task(self):
        self.full("plan approved", folder=self.globex)
        self.clock.advance(2.5)
        msg = self.service().switch(tickets=["MOB-7", "MOB-8"], cwd=str(self.globex))
        self.assertIn("2 minutes", msg)
        self.assertEqual(self.creates(), [])
        self.assertFalse(self.timer().tracking)

    def test_a_person_prompting_elsewhere_while_the_task_is_created_keeps_the_timer(self):
        self.full("carry on")
        real_create = self.tracker.create_task

        def create(project_id, name):
            task = real_create(project_id, name)
            self.waiting(session="a")
            self.clock.advance(5.5)
            self.full("now MOB-7", folder=self.globex, session="b")
            return task

        self.tracker.create_task = create
        msg = self.switch("UI-2670", "UI-2671")
        self.assertIn("prompted since", msg)
        self.assertTrue(self.timer().is_on("2", "21"))
        self.assertIsNone(self.service().state.read()["sessions"]["claude-code:a"].get("pin"))

    def test_a_prompt_in_another_project_while_the_task_is_created_asks(self):
        self.full("carry on")
        real_create = self.tracker.create_task

        def create(project_id, name):
            task = real_create(project_id, name)
            self.clock.advance(0.5)
            self.full("now MOB-7", folder=self.globex, session="b")
            return task

        self.tracker.create_task = create
        msg = self.switch("UI-2670", "UI-2671")
        self.assertIn("prompted since", msg)
        self.assertTrue(self.timer().is_on("1", None))
        self.assertEqual(self.service().status()["waiting_for_project_choice"], ["globex", "initech"])

    def test_a_ticket_followed_by_other_text_is_tracked_by_its_id(self):
        self.full("carry on")
        self.service().switch(ticket="UI-2670 fix the filter bug", cwd=str(self.initech))
        self.assertTrue(self.timer().is_on("1", "11"))
        self.assertEqual(self.service().status()["working_on"]["pinned"]["ticket"], "UI-2670")
        self.full("keep going on UI-2670")
        self.assertEqual(self.service().status()["working_on"]["pinned"]["ticket"], "UI-2670")

    def test_a_title_may_mention_an_id_outside_the_ticket_prefixes(self):
        self.full("carry on")
        self.service().switch(ticket="UI-2670 move to GPT-4", cwd=str(self.initech))
        self.assertTrue(self.timer().is_on("1", "11"))

    def test_several_tickets_in_one_string_are_refused(self):
        self.full("carry on")
        for text in ("UI-2670, UI-2671", "fix the filter bug"):
            msg = self.service().switch(ticket=text, cwd=str(self.initech))
            self.assertIn("as a list" if "," in text else "doesn't start with a ticket id", msg)
        self.assertEqual(self.creates(), [])
        self.assertTrue(self.timer().is_on("1", None))
        self.assertIsNone(self.service().status()["working_on"]["pinned"])

    def prompt_while_creating(self, text, session):
        real_create = self.tracker.create_task

        def create(project_id, name):
            task = real_create(project_id, name)
            self.clock.advance(0.5)
            self.full(text, session=session)
            return task

        self.tracker.create_task = create

    def test_a_prompt_in_the_same_session_while_the_task_is_created_decides(self):
        self.full("carry on")
        self.prompt_while_creating("now QA-5", session="a")
        self.assertIn("prompted since", self.switch("UI-2670", "UI-2671"))
        session = self.service().state.read()["sessions"]["claude-code:a"]
        self.assertIsNone(session.get("pin"))
        self.assertEqual(_session_tickets(session), ["QA-5"])
        self.assertFalse(self.timer().is_on("1", self.task_named("UI-2670 + UI-2671")["id"]))

    def test_a_prompt_in_another_session_while_the_task_is_created_decides(self):
        self.full("carry on")
        self.prompt_while_creating("now QA-5", session="b")
        self.assertIn("prompted since", self.switch("UI-2670", "UI-2671"))
        self.assertIsNone(self.service().state.read()["sessions"]["claude-code:a"].get("pin"))
        self.assertFalse(self.timer().is_on("1", self.task_named("UI-2670 + UI-2671")["id"]))

    def test_a_pinned_set_moves_the_timer_once_another_hooks_create_finishes(self):
        self.full("carry on")
        key = "UI-2670 + UI-2671"
        with self.service().state.update() as st:
            st["shared"] = {key: {"day": self.service()._day(), "creating": self.clock()}}
        self.switch("UI-2670", "UI-2671")
        task = self.tracker.create_task("1", key)
        with self.service().state.update() as st:
            st["shared"][key] = {"day": self.service()._day(), "project_id": "1", "task": dataclasses.asdict(task)}
        self.service().tick()
        self.assertTrue(self.timer().is_on("1", task.id))

    def test_a_set_whose_task_another_hook_is_creating_is_pinned(self):
        self.full("carry on")
        with self.service().state.update() as st:
            st["shared"] = {"UI-2670 + UI-2671": {"day": self.service()._day(), "creating": self.clock()}}
        msg = self.switch("UI-2670", "UI-2671")
        self.assertIn("UI-2670 + UI-2671 is being created", msg)
        self.assertEqual(self.service().status()["working_on"]["pinned"], {"tickets": ["UI-2670", "UI-2671"]})
        self.assertEqual(self.creates(), [])


class NoTicketAsk(ParallelCase):
    def asked(self, reply) -> bool:
        return any("not on a ticket" in m and "`switch`" in m for m in reply.agent)

    def test_a_prompt_with_no_ticket_asks_the_agent_once(self):
        first = self.full("done start logging")
        self.assertTrue(self.timer().is_on("1", None))
        self.assertTrue(self.asked(first))
        self.assertIn("timer is on Initech, not on a ticket", " ".join(first.agent))
        self.assertFalse(self.asked(self.full("keep going")))

    def test_each_session_is_asked_once(self):
        self.full("done start logging", session="a")
        self.assertTrue(self.asked(self.full("hello", session="b")))

    def test_a_session_is_asked_once_per_folder(self):
        initech = {"folder": str(self.initech), "project": "Initech", "ticket_prefixes": ["UI"]}
        self.write_config(mappings=[initech, dict(initech, folder=str(self.other))])
        self.assertTrue(self.asked(self.full("hello")))
        self.assertTrue(self.asked(self.full("hello", folder=self.other)))
        self.assertFalse(self.asked(self.full("hello again")))

    def test_no_ask_when_the_prompt_names_a_ticket(self):
        self.assertFalse(self.asked(self.full("work on UI-2670")))

    def test_no_ask_while_another_sessions_ticket_holds_the_timer(self):
        self.full("UI-2670", session="a")
        self.assertFalse(self.asked(self.full("what does this repo do?", session="b")))

    def test_no_ask_when_the_session_is_pinned_to_a_task(self):
        self.full("hello")
        self.service().switch(task="General", cwd=str(self.initech), by_person=True)
        with self.service().state.update() as st:
            st["sessions"]["claude-code:a"].pop("no_ticket_asked", None)
        self.assertFalse(self.asked(self.full("and again")))

    def test_no_ask_when_the_person_set_the_timer(self):
        self.tracker.start(Target("1", "12", "Initech / General"))
        self.assertFalse(self.asked(self.full("hello")))


class LiveWorkWithoutTickets(ParallelCase):
    """Work in progress needs no ticket: an open session whose agent is still working counts for its project, so a
    prompt for another project asks once instead of pulling the timer away."""

    def pin_globex(self):
        """Session a prompted in Initech, then its agent moved the time to an Globex task, as the person asked."""
        self.full("log this to the Globex scraper task", session="a")
        self.service().switch(project="Globex", task="MOB-7 Scraper", cwd=str(self.initech))
        self.assertTrue(self.timer().is_on("2", "21"))

    def answer_initech(self):
        """Session b prompts in Initech while a still works, and the person gives Initech the time."""
        self.full("fix the build", session="b")
        self.service().switch(project="Initech", cwd=str(self.initech))
        self.assertTrue(self.timer().is_on("1", None))

    def test_a_prompt_in_another_project_asks_while_a_session_pinned_to_a_task_works(self):
        self.pin_globex()
        worktree = self.initech / "worktrees" / "x"
        worktree.mkdir(parents=True)
        reply = self.full("fix the build", folder=worktree, session="b")
        self.assertTrue(self.timer().is_on("2", "21"))
        self.assertIn("Globex (no ticket); Initech (no ticket)", reply.person[0])
        self.assertTrue(any("ask the person which project" in m for m in reply.agent))
        self.assertEqual(self.service().status()["waiting_for_project_choice"], ["globex", "initech"])

    def test_answering_the_pinned_project_keeps_its_task_and_holds(self):
        self.pin_globex()
        self.full("fix the build", session="b")
        self.service().switch(project="Globex", cwd=str(self.initech))
        self.assertTrue(self.timer().is_on("2", "21"))
        self.full("and the lint", session="b")
        self.assertTrue(self.timer().is_on("2", "21"))

    def test_answering_the_other_project_holds_against_the_pinned_sessions_prompts(self):
        self.pin_globex()
        self.answer_initech()
        reply = self.full("carry on", session="a")
        self.assertTrue(self.timer().is_on("1", None))
        self.assertEqual(reply.agent, [])

    def test_a_pinned_sessions_prompt_asks_while_another_projects_session_works(self):
        self.pin_globex()
        self.waiting(session="a")
        self.clock.advance(6)
        self.full("fix the build", session="b")
        self.assertTrue(self.timer().is_on("1", None))
        reply = self.full("carry on", session="a")
        self.assertTrue(self.timer().is_on("1", None))
        self.assertTrue(any("ask the person which project" in m for m in reply.agent))

    def test_a_session_working_without_a_ticket_counts(self):
        self.full("hello", session="a")
        reply = self.full("MOB-7", folder=self.globex, session="b")
        self.assertTrue(self.timer().is_on("1", None))
        self.assertIn("Globex (MOB-7); Initech (no ticket)", reply.person[0])

    def test_no_question_once_the_other_sessions_agent_has_finished(self):
        self.full("hello", session="a")
        self.waiting(session="a")
        self.clock.advance(6)
        reply = self.full("MOB-7", folder=self.globex, session="b")
        self.assertTrue(self.timer().is_on("2", "21"))
        self.assertNotIn("waiting_for_project_choice", self.service().status())
        self.assertFalse(any("ask the person which project" in m for m in reply.agent))

    def test_no_question_once_the_other_session_is_idle(self):
        self.full("hello", session="a")
        self.clock.advance(16)
        self.full("MOB-7", folder=self.globex, session="b")
        self.assertTrue(self.timer().is_on("2", "21"))

    def test_a_session_that_was_only_opened_does_not_count(self):
        self.waiting(session="a")
        self.full("MOB-7", folder=self.globex, session="b")
        self.assertTrue(self.timer().is_on("2", "21"))

    def test_one_session_moving_to_another_project_never_asks(self):
        self.full("hello", session="a")
        reply = self.full("MOB-7", folder=self.globex, session="a")
        self.assertTrue(self.timer().is_on("2", "21"))
        self.assertFalse(any("ask the person which project" in m for m in reply.agent))

    def test_changing_the_answer_moves_the_timer_to_the_pinned_task(self):
        self.pin_globex()
        self.answer_initech()
        self.service().switch(project="Globex", cwd=str(self.initech))
        self.assertTrue(self.timer().is_on("2", "21"))
        self.assertEqual(self.service().status()["chosen_project"], "Globex")

    def test_a_switch_to_another_projects_task_changes_the_answer(self):
        self.pin_globex()
        self.answer_initech()
        self.clock.advance(1)
        self.full("carry on", session="a")
        self.service().switch(project="Globex", task="MOB-7 Scraper", cwd=str(self.initech))
        self.assertTrue(self.timer().is_on("2", "21"))
        self.full("and the lint", session="b")
        self.assertTrue(self.timer().is_on("2", "21"))

    def test_answering_a_project_whose_session_pinned_a_ticket_tracks_that_ticket(self):
        self.full("log this to the scraper ticket", session="a")
        self.service().switch("MOB-7", project="Globex", cwd=str(self.initech))
        reply = self.full("fix the build", session="b")
        self.assertIn("Globex (MOB-7); Initech (no ticket)", reply.person[0])
        self.service().switch(project="Initech", cwd=str(self.initech))
        self.assertTrue(self.timer().is_on("1", None))
        self.service().switch(project="Globex", cwd=str(self.initech))
        self.assertTrue(self.timer().is_on("2", "21"))

    def test_answering_another_project_leaves_the_answering_sessions_ticket_behind(self):
        data = self.fake_state()
        data["projects"][1]["requires_task"] = False
        (self.home / "fake_tracker.json").write_text(json.dumps(data))
        self.full("hello", folder=self.globex, session="a")
        self.clock.advance(1)
        self.full("UI-2670", session="b")
        self.service().switch(project="Globex", cwd=str(self.initech))
        self.assertTrue(self.timer().is_on("2", None))
        self.assertEqual(self.service().state.read()["owned"]["tickets"], [])

    def test_the_tick_keeps_the_answer_against_a_pinned_set(self):
        self.full("work on the scrapers", session="a")
        self.service().switch(tickets=["MOB-7", "MOB-8"], project="Globex", cwd=str(self.initech))
        self.answer_initech()
        self.full("carry on", session="a")
        self.service().tick()
        self.assertTrue(self.timer().is_on("1", None))

    def test_work_left_unattended_no_longer_holds_the_timer(self):
        self.pin_globex()
        self.answer_initech()
        self.waiting(session="a")
        for _ in range(7):
            self.clock.advance(5)
            self.activity(session="b")
        self.service().tick()
        self.assertFalse(self.timer().tracking)
        self.full("carry on", session="a")
        self.assertTrue(self.timer().is_on("2", "21"))

    def test_after_the_person_stops_the_timer_the_answer_neither_asks_nor_restarts(self):
        self.pin_globex()
        self.answer_initech()
        self.tracker.stop()
        reply = self.full("carry on", session="a")
        self.assertFalse(self.timer().tracking)
        self.assertFalse(any("ask the person which project" in m for m in reply.agent))

    def test_a_prompt_while_the_answers_shared_task_is_created_keeps_the_answer(self):
        self.pin_globex()
        self.clock.advance(1)
        self.full("UI-2670 and UI-2671", session="b")
        real_create = self.tracker.create_task

        def create(project_id, name):
            task = real_create(project_id, name)
            self.clock.advance(0.5)
            self.full("carry on", session="a")
            return task

        self.tracker.create_task = create
        self.service().switch(project="Initech", cwd=str(self.initech))
        self.assertTrue(self.timer().is_on("1", self.task_named("UI-2670 + UI-2671")["id"]))
        status = self.service().status()
        self.assertEqual(status.get("chosen_project"), "Initech")
        self.assertNotIn("waiting_for_project_choice", status)

    def test_the_answer_holds_while_the_person_runs_the_timer(self):
        self.full("MOB-7", folder=self.globex, session="a")
        self.tracker.start(Target("1", "12", "Initech / General"))
        self.clock.advance(1)
        self.full("UI-2670", session="b")
        self.service().switch(project="Initech", cwd=str(self.initech))
        self.clock.advance(1)
        reply = self.full("carry on", folder=self.globex, session="a")
        self.assertFalse(any("ask the person which project" in m for m in reply.agent))
        self.assertTrue(self.timer().is_on("1", "12"))

    def test_a_switch_while_the_question_is_open_leaves_it_open(self):
        self.pin_globex()
        self.clock.advance(1)
        self.full("fix the build", session="b")
        self.service().switch("UI-2670", cwd=str(self.initech))
        self.assertEqual(self.service().status()["waiting_for_project_choice"], ["globex", "initech"])

    def test_a_pinned_set_whose_task_is_created_at_a_prompt_moves_the_timer(self):
        self.can_create(False)
        self.full("carry on", session="a")
        self.service().switch(tickets=["UI-2670", "UI-2671"], cwd=str(self.initech))
        self.can_create(True)
        self.full("carry on", session="a")
        self.assertTrue(self.timer().is_on("1", self.task_named("UI-2670 + UI-2671")["id"]))

    def test_a_project_named_by_id_counts_once(self):
        self.full("log this to the scraper task", session="a")
        self.service().switch(project="2", task="MOB-7 Scraper", cwd=str(self.initech))
        reply = self.full("MOB-7", folder=self.globex, session="b")
        self.assertTrue(self.timer().is_on("2", "21"))
        self.assertFalse(any("ask the person which project" in m for m in reply.agent))

    def test_live_work_without_tickets_does_not_take_the_timer_when_the_work_stops(self):
        self.full("MOB-7", folder=self.globex, session="a")
        self.clock.advance(1)
        self.full("fix the build", session="b")
        self.service().switch(project="Globex", cwd=str(self.initech), by_person=True)
        self.assertTrue(self.timer().is_on("2", "21"))
        self.waiting(session="a")
        self.clock.advance(6)
        self.activity(session="b")
        self.service().tick()
        self.assertFalse(self.timer().tracking)


if __name__ == "__main__":
    unittest.main()
