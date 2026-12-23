"""A session's time follows the repos its agent changes files in; the person's next prompt decides where it goes."""
from __future__ import annotations

import dataclasses
import json
import os
import subprocess
import unittest

from timelog.model import ACTIVITY, Target

from .test_parallel import ParallelCase


class FollowsTheRepo(ParallelCase):
    def setUp(self):
        super().setUp()
        data = self.fake_state()
        for p in data["projects"]:
            if p["name"] == "Globex":
                p["requires_task"] = False
        (self.home / "fake_tracker.json").write_text(json.dumps(data))

    def edit(self, path, session="a", folder=None, ago=0):
        """The agent changed path; ago, in minutes, is how late its async hook lands."""
        ev = self.ev(ACTIVITY, folder, session=session)
        return self.service().handle_full(dataclasses.replace(ev, touched=(str(path),), ts=ev.ts - ago * 60))

    def map_also(self, folder, project, prefixes):
        cfg = self.write_config()
        self.write_config(mappings=cfg["mappings"] + [
            {"folder": str(folder), "project": project, "ticket_prefixes": prefixes}])

    @staticmethod
    def asks(reply):
        return [m for m in reply.agent if "ask the person which project" in m]

    @staticmethod
    def map_asks(reply):
        return [m for m in reply.agent if "`map_folder`" in m]

    def test_an_edit_in_another_projects_repo_moves_the_time_at_the_next_prompt(self):
        self.full("hello")
        self.edit(self.globex / "scraper.py")
        self.assertTrue(self.timer().is_on("1", None))
        reply = self.full("carry on")
        self.assertTrue(self.timer().is_on("2", None))
        self.assertFalse(self.map_asks(reply) or self.asks(reply))
        working = self.service().status()["working_on"]
        self.assertEqual((working["folder"], working["project"]), (os.path.realpath(self.globex), "Globex"))
        self.full("and more")
        self.assertTrue(self.timer().is_on("2", None))

    def test_a_ticket_of_the_repo_worked_in_goes_to_its_project(self):
        self.full("hello")
        self.edit(self.globex / "scraper.py")
        self.full("now MOB-7")
        self.assertTrue(self.timer().is_on("2", "21"))

    def test_the_sessions_own_tickets_come_back_once_its_work_is_home_again(self):
        self.full("UI-2670")
        self.edit(self.globex / "scraper.py")
        self.full("carry on")
        self.assertTrue(self.timer().is_on("2", None))
        self.clock.advance(16)
        self.edit(self.initech / "api.py")
        self.full("carry on")
        self.assertTrue(self.timer().is_on("1", "11"))

    def test_alternating_edits_ask_once_and_never_move_the_timer_back_and_forth(self):
        self.full("UI-2670")
        self.edit(self.globex / "scraper.py")
        self.full("carry on")
        asked, told = [], []
        for path in [self.initech / "api.py", self.globex / "scraper.py"] * 3:
            self.clock.advance(1)
            self.edit(path)
            reply = self.full("next")
            asked += self.asks(reply)
            told += reply.person
            self.assertTrue(self.timer().is_on("2", None))
            self.assertEqual(self.service().status()["working_on"]["project"], "Globex")
        self.assertEqual(len(asked), 1)
        self.assertIn("Globex (no ticket); Initech (UI-2670)", " ".join(told))
        self.assertEqual(len([e for e in self.log_lines() if e["action"] == "start"]), 2)

    def test_an_edit_in_another_folder_of_the_same_project_keeps_the_tickets(self):
        api = self.work / "initech-api"
        api.mkdir()
        self.map_also(api, "Initech", ["UI"])
        self.full("UI-2670")
        self.edit(api / "x.py")
        reply = self.full("carry on")
        self.assertTrue(self.timer().is_on("1", "11"))
        self.assertFalse(self.asks(reply))
        self.assertEqual(self.service().status()["working_on"]["folder"], os.path.realpath(self.initech))

    def test_edits_in_the_sessions_own_project_keep_the_branch_ticket_of_its_repo(self):
        api = self.initech / "api"
        subprocess.run(["git", "init", "-q", "-b", "me/ui-2670-filters", str(api)], check=True)
        self.full("hello", folder=api)
        self.assertTrue(self.timer().is_on("1", "11"))
        self.edit(api / "x.py", folder=api)
        self.full("carry on", folder=api)
        self.assertTrue(self.timer().is_on("1", "11"))

    def test_an_edit_in_a_mapped_parent_folder_of_another_project_moves_the_time(self):
        inner = self.globex / "initech-part"
        inner.mkdir()
        self.map_also(inner, "Initech", ["UI"])
        self.full("hello", folder=inner)
        self.assertTrue(self.timer().is_on("1", None))
        self.edit(self.globex / "scraper.py", folder=inner)
        self.full("carry on", folder=inner)
        self.assertTrue(self.timer().is_on("2", None))

    def test_a_prompt_naming_a_ticket_of_the_sessions_own_folder_brings_it_home(self):
        self.full("hello")
        self.edit(self.globex / "scraper.py")
        self.full("carry on")
        reply = self.full("back to UI-2670")
        self.assertTrue(self.timer().is_on("1", "11"))
        self.assertFalse(self.asks(reply))
        self.full("more")
        self.assertTrue(self.timer().is_on("1", "11"))

    def test_a_prompt_after_the_changes_aged_starts_from_the_sessions_own_folder(self):
        self.full("hello")
        self.edit(self.globex / "scraper.py")
        self.full("carry on")
        self.clock.advance(16)
        self.full("good morning")
        self.assertTrue(self.timer().is_on("1", None))

    def test_an_edit_in_an_unmapped_repo_keeps_the_time_and_asks_once(self):
        tool = self.git_repo(self.work / "tool")
        self.full("hello")
        self.edit(tool / "main.py")
        reply = self.full("carry on")
        self.assertTrue(self.timer().is_on("1", None))
        asks = self.map_asks(reply)
        self.assertEqual(len(asks), 1)
        self.assertIn(os.path.realpath(tool), asks[0])
        self.edit(tool / "main.py")
        self.assertFalse(self.map_asks(self.full("more")))

    def test_an_unmapped_repo_holding_the_sessions_folder_is_not_home(self):
        mono = self.git_repo(self.work / "mono")
        api = mono / "api"
        api.mkdir()
        self.map_also(api, "Initech", ["UI"])
        self.full("hello", folder=api)
        self.edit(self.globex / "scraper.py", folder=api)
        self.full("carry on", folder=api)
        self.assertTrue(self.timer().is_on("2", None))
        self.edit(mono / "README.md", folder=api)
        reply = self.full("carry on", folder=api)
        self.assertTrue(self.timer().is_on("2", None))
        self.assertFalse(self.map_asks(reply) or self.asks(reply))

    def test_edits_outside_any_repo_or_mapping_change_nothing(self):
        self.full("hello")
        self.edit(self.other / "notes.md")
        reply = self.full("carry on")
        self.assertTrue(self.timer().is_on("1", None))
        self.assertFalse(self.map_asks(reply))

    def test_another_sessions_live_work_holds_the_timer_and_asks_once(self):
        self.full("hello", session="a")
        self.clock.advance(1)
        self.full("fix the build", session="b")
        self.edit(self.globex / "scraper.py", session="a")
        reply = self.full("and the lint", session="b")
        self.assertTrue(self.timer().is_on("1", None))
        self.assertIn("Globex (no ticket); Initech (no ticket)", reply.person[0])
        self.service().switch(project="Globex", cwd=str(self.initech))
        self.assertTrue(self.timer().is_on("2", None))
        self.clock.advance(1)
        self.assertEqual(self.full("more lint", session="b").agent, [])
        self.assertTrue(self.timer().is_on("2", None))

    def test_choosing_the_home_project_does_not_carry_a_ticket_of_the_repo_worked_in(self):
        self.full("hello")
        self.edit(self.globex / "scraper.py")
        self.full("now MOB-7")
        self.edit(self.initech / "api.py")
        self.assertTrue(self.asks(self.full("carry on")))
        out = self.service().switch(project="Initech", cwd=str(self.initech))
        self.assertTrue(self.timer().is_on("1", None), out)
        self.assertNotIn("MOB-7", out)

    def test_a_detour_home_keeps_the_tickets_named_for_the_repo_worked_in(self):
        self.full("UI-2670")
        self.edit(self.globex / "scraper.py")
        self.full("now MOB-7")
        self.assertTrue(self.timer().is_on("2", "21"))
        self.edit(self.initech / "api.py")
        reply = self.full("carry on")
        self.assertIn("Globex (MOB-7); Initech (UI-2670)", reply.person[0])
        self.assertTrue(self.timer().is_on("2", "21"))
        self.clock.advance(16)
        self.edit(self.globex / "scraper.py")
        self.full("carry on")
        self.assertTrue(self.timer().is_on("2", "21"))
        self.assertEqual([t["name"] for t in self.fake_state()["tasks"] if "+" in t["name"]], [])

    def test_no_comment_is_asked_for_a_ticket_the_timer_comes_back_to(self):
        self.full("UI-2670")
        self.clock.advance(12)
        self.edit(self.globex / "scraper.py")
        self.full("carry on")
        self.assertTrue(self.timer().is_on("2", None))
        self.clock.advance(16)
        self.edit(self.initech / "api.py")
        reply = self.full("carry on")
        self.assertTrue(self.timer().is_on("1", "11"))
        self.assertFalse(any("Linear comment" in m for m in reply.agent))
        self.assertIsNone(self.turn_end().block)

    def test_a_pinned_sessions_edits_elsewhere_change_nothing(self):
        tool = self.git_repo(self.work / "tool")
        self.full("log this to General")
        self.service().switch(project="Initech", task="General", cwd=str(self.initech))
        self.assertTrue(self.timer().is_on("1", "12"))
        self.edit(self.globex / "scraper.py")
        self.edit(tool / "main.py")
        reply = self.full("carry on")
        self.assertTrue(self.timer().is_on("1", "12"))
        self.assertFalse(self.map_asks(reply) or self.asks(reply))

    def test_a_timer_the_person_set_is_left_alone(self):
        self.full("hello")
        self.tracker.start(Target("1", "12", "Initech / General"))
        self.edit(self.globex / "scraper.py")
        self.full("carry on")
        self.assertTrue(self.timer().is_on("1", "12"))

    def test_an_agents_switch_while_working_elsewhere_uses_that_repos_project(self):
        self.full("hello")
        self.edit(self.globex / "scraper.py")
        self.full("carry on")
        out = self.service().switch(ticket="MOB-7", cwd=str(self.initech))
        self.assertTrue(self.timer().is_on("2", "21"), out)

    def test_create_task_while_working_elsewhere_goes_to_that_repos_project(self):
        self.full("hello")
        self.edit(self.globex / "scraper.py")
        self.full("MOB-9 export")
        out = self.service().create_task("MOB-9", "Export", cwd=str(self.initech))
        task = self.task_named("MOB-9 Export")
        self.assertIsNotNone(task, out)
        self.assertEqual(task["project_id"], "2")
        self.assertTrue(self.timer().is_on("2", task["id"]))

    def test_a_shared_task_in_the_repo_worked_in_can_be_described_from_the_sessions_folder(self):
        data = self.fake_state()
        data["tasks"].append({"id": "22", "name": "MOB-8 Login", "project_id": "2"})
        (self.home / "fake_tracker.json").write_text(json.dumps(data))
        self.full("hello")
        self.edit(self.globex / "scraper.py")
        self.full("MOB-7 and MOB-8")
        self.assertEqual(self.timer().task_name, "MOB-7 + MOB-8")
        out = self.service().describe("login scraper", cwd=str(self.initech))
        self.assertEqual(out, "Renamed the shared task to 'MOB-7 + MOB-8: login scraper'.")

    def test_a_change_older_than_the_last_prompt_is_ignored_and_hook_order_does_not_matter(self):
        self.full("hello")
        self.clock.advance(2)
        self.full("carry on")
        self.edit(self.globex / "scraper.py", ago=1)
        self.full("next")
        self.assertTrue(self.timer().is_on("1", None))
        self.clock.advance(2)
        self.edit(self.globex / "scraper.py")
        self.edit(self.initech / "api.py", ago=1)
        reply = self.full("next")
        self.assertTrue(self.timer().is_on("1", None))
        self.assertEqual(len(self.asks(reply)), 1)

    def test_tickets_set_aside_never_move_the_timer_without_their_sessions_prompt(self):
        data = self.fake_state()
        data["tasks"].append({"id": "22", "name": "MOB-8 Login", "project_id": "2"})
        (self.home / "fake_tracker.json").write_text(json.dumps(data))
        self.full("hello", session="b")
        self.edit(self.globex / "login.py", session="b")
        self.full("MOB-8", session="b")
        self.full("back to UI-2670", session="b")
        self.full("MOB-7", folder=self.globex, session="a")
        self.service().switch(project="Globex", cwd=str(self.globex), by_person=True)
        self.assertTrue(self.timer().is_on("2", "21"))
        self.edit(self.globex / "login.py", session="b")
        self.service().tick()
        self.assertTrue(self.timer().is_on("2", "21"))
        self.assertIsNone(self.task_named("MOB-7 + MOB-8"))

    def test_another_sessions_work_elsewhere_does_not_redirect_an_agents_tools(self):
        self.full("UI-2670", session="b")
        self.full("UI-2671", session="c")
        self.assertEqual(self.timer().task_name, "UI-2670 + UI-2671")
        self.clock.advance(1)
        self.full("hello", session="a")
        self.edit(self.globex / "scraper.py", session="a")
        self.clock.advance(1)
        self.full("carry on", session="a")
        out = self.service().describe("filters", cwd=str(self.initech))
        self.assertEqual(out, "Renamed the shared task to 'UI-2670 + UI-2671: filters'.")
        out = self.service().create_task("UI-2690", "Exports", cwd=str(self.initech))
        task = self.task_named("UI-2690 Exports")
        self.assertIsNotNone(task, out)
        self.assertEqual(task["project_id"], "1")

    def test_naming_the_ticket_the_timer_is_on_keeps_it_after_the_changes_age_out(self):
        self.full("hello")
        self.edit(self.globex / "scraper.py")
        self.full("MOB-7")
        for _ in range(2):
            self.clock.advance(10)
            self.activity()
        self.full("keep going on MOB-7")
        self.assertTrue(self.timer().is_on("2", "21"))

    def test_the_agent_that_worked_on_a_ticket_is_asked_for_its_comment_after_going_home(self):
        self.full("hello")
        self.edit(self.globex / "scraper.py")
        self.full("MOB-7")
        self.clock.advance(12)
        reply = self.full("back to UI-2670")
        self.assertTrue(self.timer().is_on("1", "11"))
        asks = [m for m in reply.agent if "Linear comment" in m]
        self.assertEqual(len(asks), 1, reply.agent)
        self.assertIn("- MOB-7:", asks[0])

    def test_the_branch_ticket_of_the_repo_worked_in_counts_when_its_mapping_holds_several_repos(self):
        scraper = self.globex / "scraper"
        subprocess.run(["git", "init", "-q", "-b", "me/mob-7-scraper", str(scraper)], check=True)
        self.full("hello")
        self.edit(scraper / "x.py")
        self.full("carry on")
        self.assertTrue(self.timer().is_on("2", "21"))

    def test_a_command_that_writes_in_two_projects_counts_both(self):
        self.full("UI-2670")
        ev = self.ev(ACTIVITY, None, session="a")
        self.service().handle_full(dataclasses.replace(ev, touched=(str(self.globex), str(self.initech))))
        reply = self.full("next")
        self.assertTrue(self.timer().is_on("1", "11"))
        self.assertEqual(len(self.asks(reply)), 1)

    def test_a_cd_in_the_agents_shell_does_not_change_the_sessions_own_folder(self):
        self.full("UI-2670")
        self.edit(self.initech / "api.py", folder=self.globex)
        reply = self.full("carry on")
        self.assertTrue(self.timer().is_on("1", "11"))
        self.assertFalse(self.asks(reply))
        self.activity(folder=self.globex)
        out = self.service().switch(project="Initech", task="General", cwd=str(self.initech))
        self.assertTrue(self.timer().is_on("1", "12"), out)

    def test_a_repo_whose_mapping_is_gone_no_longer_counts(self):
        self.full("hello")
        self.edit(self.globex / "scraper.py")
        self.full("carry on")
        self.assertTrue(self.timer().is_on("2", None))
        self.write_config(mappings=[{"folder": str(self.initech), "project": "Initech", "ticket_prefixes": ["UI"]}])
        self.full("carry on")
        self.assertTrue(self.timer().is_on("1", None))
        self.assertEqual(self.service().status()["working_on"]["folder"], os.path.realpath(self.initech))


if __name__ == "__main__":
    unittest.main()
