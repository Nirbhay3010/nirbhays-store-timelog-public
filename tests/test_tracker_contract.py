"""The behaviour every tracker adapter must have. A new adapter subclasses TrackerContract with make_tracker()."""
from __future__ import annotations

import json
import os
import stat
import subprocess
import time
import unittest
from unittest import mock

from timelog.model import Target, Task
from timelog.trackers import NotRunning, Tracker, TrackerError, Unreachable, Unsupported, build_tracker
from timelog.trackers.fake import FakeTracker
from timelog.trackers.focus import FocusKeeper
from timelog.trackers.hubstaff import BUNDLE_ID, HubstaffTracker
from timelog.trackers.hubstaff_api import HubstaffApi

from .helpers import FAKE_HUBSTAFF, PROJECTS, TASKS, HomeCase
from .test_hubstaff_api import FakeHttp

INITECH = Target("1", None, "Initech")
FILTERS = Target("1", "11", "Initech / UI-2670 Filters")
SCRAPER = Target("2", "21", "Globex / MOB-7 Scraper")


class TrackerContract:
    def make_tracker(self, can_create: bool = False):
        raise NotImplementedError

    def test_idle_initially(self):
        self.assertFalse(self.make_tracker().status().tracking)

    def test_start_project(self):
        t = self.make_tracker()
        t.start(INITECH)
        s = t.status()
        self.assertTrue(s.is_on("1", None))
        self.assertEqual(s.project_name, "Initech")

    def test_start_task(self):
        t = self.make_tracker()
        t.start(FILTERS)
        s = t.status()
        self.assertTrue(s.is_on("1", "11"))
        self.assertEqual(s.label, "Initech / UI-2670 Filters")

    def test_start_replaces_running_timer(self):
        t = self.make_tracker()
        t.start(FILTERS)
        t.start(SCRAPER)
        self.assertTrue(t.status().is_on("2", "21"))

    def test_stop(self):
        t = self.make_tracker()
        t.start(FILTERS)
        t.stop()
        self.assertFalse(t.status().tracking)

    def test_lists(self):
        t = self.make_tracker()
        self.assertEqual([(p.id, p.name, p.requires_task) for p in t.projects()], [("1", "Initech", False), ("2", "Globex", True)])
        self.assertEqual([(x.id, x.name) for x in t.tasks("1")], [("11", "UI-2670 Filters"), ("12", "General")])

    def test_create_task_unsupported_without_capability(self):
        t = self.make_tracker()
        self.assertFalse(t.can_create_tasks())
        with self.assertRaises(Unsupported) as e:
            t.create_task("1", "UI-1 Thing")
        self.assertEqual(str(e.exception), t.create_task_help())

    def test_rename_task_unsupported_without_capability(self):
        t = self.make_tracker()
        with self.assertRaises(Unsupported) as e:
            t.rename_task("11", "UI-2670 + UI-2671: filters")
        self.assertEqual(str(e.exception), t.create_task_help())
        self.assertEqual([x.name for x in t.tasks("1")], ["UI-2670 Filters", "General"])


class FakeTrackerContract(TrackerContract, HomeCase):
    def make_tracker(self, can_create: bool = False):
        return FakeTracker(self.home / "fake_tracker.json", PROJECTS, TASKS, can_create)

    def test_create_task_when_supported(self):
        t = self.make_tracker(can_create=True)
        task = t.create_task("1", "UI-9 New")
        self.assertIn(task.id, [x.id for x in t.tasks("1")])

    def test_rename_task_when_supported(self):
        t = self.make_tracker(can_create=True)
        self.assertEqual(t.rename_task("11", "UI-2670 + UI-2671: filters"), Task("11", "UI-2670 + UI-2671: filters", "1"))
        self.assertEqual([x.name for x in t.tasks("1")], ["UI-2670 + UI-2671: filters", "General"])
        self.assertEqual(self.fake_state()["calls"][-1], ["rename_task", "11", "UI-2670 + UI-2671: filters"])

    def test_rename_unknown_task(self):
        with self.assertRaisesRegex(TrackerError, "No task 99"):
            self.make_tracker(can_create=True).rename_task("99", "UI-1: x")

    def test_a_tracker_without_rename_says_to_rename_in_the_tracker(self):
        with self.assertRaisesRegex(Unsupported, "rename the task in Fake tracker"):
            Tracker.rename_task(self.make_tracker(can_create=True), "11", "UI-1: x")


class HubstaffTrackerContract(TrackerContract, HomeCase):
    def setUp(self):
        super().setUp()
        os.chmod(FAKE_HUBSTAFF, os.stat(FAKE_HUBSTAFF).st_mode | stat.S_IXUSR)
        self.state_path = self.home / "hubstaff_state.json"
        self.state_path.write_text(json.dumps({
            "timer": {"tracking": False},
            "projects": [
                {"id": int(p["id"]), "name": p["name"], "organization_id": 9, "organization_name": "Example Org", "requires_task": p["requires_task"]}
                for p in PROJECTS
            ] + [{"id": 5, "name": "Elsewhere", "organization_id": 8, "organization_name": "other", "requires_task": False}],
            "tasks": [{"id": int(t["id"]), "summary": t["name"], "project_id": int(t["project_id"])} for t in TASKS],
        }))
        patcher = mock.patch.dict(os.environ, {"FAKE_HUBSTAFF_STATE": str(self.state_path)})
        patcher.start()
        self.addCleanup(patcher.stop)

    def make_tracker(self, can_create: bool = False):
        return HubstaffTracker(cli=str(FAKE_HUBSTAFF), organization="Example Org")

    def test_create_task_help_names_the_auth_command(self):
        self.assertIn("`timelog auth hubstaff`", self.make_tracker().create_task_help())

    def test_rename_task_through_the_api(self):
        http = FakeHttp((200, {"task": {"id": 11, "summary": "UI-2670", "project_id": 1, "lock_version": 2}}),
                        (200, {"task": {"id": 11, "summary": "UI-2670: filters", "project_id": 1, "lock_version": 3}}))
        api = HubstaffApi(self.home, opener=http)
        api.set_token("hsoat_abc")
        t = HubstaffTracker(cli=str(FAKE_HUBSTAFF), organization="Example Org", api=api)
        self.assertEqual(t.rename_task("11", "UI-2670: filters"), Task("11", "UI-2670: filters", "1"))
        self.assertEqual(json.loads(http.requests[-1].data), {"summary": "UI-2670: filters", "lock_version": 2})

    def test_a_created_task_is_returned_once_the_desktop_app_lists_it(self):
        http = FakeHttp((200, {"user": {"id": 77}}), (200, {"task": {"id": 31, "summary": "UI-9 New", "project_id": 1}}))
        api = HubstaffApi(self.home, opener=http)
        api.set_token("hsoat_abc")
        naps = []

        def sleep(seconds):
            naps.append(seconds)
            state = json.loads(self.state_path.read_text())
            state["tasks"].append({"id": 31, "summary": "UI-9 New", "project_id": 1})
            self.state_path.write_text(json.dumps(state))

        t = HubstaffTracker(cli=str(FAKE_HUBSTAFF), organization="Example Org", api=api, sleep=sleep)
        self.assertEqual(t.create_task("1", "UI-9 New"), Task("31", "UI-9 New", "1"))
        self.assertEqual(naps, [1])
        t.start(Target("1", "31", "Initech / UI-9 New"))
        self.assertEqual(t.status().task_id, "31")

    def test_rename_task_without_a_stored_token_makes_no_request(self):
        http = FakeHttp()
        t = HubstaffTracker(cli=str(FAKE_HUBSTAFF), api=HubstaffApi(self.home, opener=http))
        with self.assertRaises(Unsupported) as e:
            t.rename_task("11", "UI-2670: filters")
        self.assertEqual(str(e.exception), t.create_task_help())
        self.assertEqual(http.requests, [])

    def test_missing_cli_is_a_tracker_error(self):
        with self.assertRaisesRegex(TrackerError, "not found"):
            HubstaffTracker(cli=str(self.home / "nope")).status()

    def test_app_down_is_a_tracker_error_without_objc_noise(self):
        data = json.loads(self.state_path.read_text())
        data["down"] = True
        self.state_path.write_text(json.dumps(data))
        with self.assertRaises(NotRunning) as ctx:
            self.make_tracker().status()
        self.assertIn("not running", str(ctx.exception))
        self.assertNotIn("objc", str(ctx.exception))

    def test_the_error_the_real_app_gives_when_closed_is_recognised(self):
        said = "Error executing command: Application not running while executing IPC command."
        done = subprocess.CompletedProcess([], 1, "", said)
        with mock.patch("subprocess.run", return_value=done), self.assertRaises(NotRunning):
            self.make_tracker().status()

    def test_a_status_that_fails_may_work_later_but_a_bad_task_will_not(self):
        with mock.patch("subprocess.run", return_value=subprocess.CompletedProcess([], 1, "", "Not logged in")):
            for call, kind in ((lambda t: t.status(), Unreachable), (lambda t: t.start(FILTERS), TrackerError)):
                with self.assertRaises(TrackerError) as ctx:
                    call(self.make_tracker())
                self.assertIs(type(ctx.exception), kind)

    def test_open_starts_the_closed_app_through_its_cli(self):
        data = json.loads(self.state_path.read_text())
        data["down"] = True
        self.state_path.write_text(json.dumps(data))
        t = self.make_tracker()
        t.open()
        for _ in range(50):
            try:
                self.assertFalse(t.status().tracking)
                return
            except TrackerError:
                time.sleep(0.1)
        self.fail("the app was never opened")

    def test_open_on_macos_goes_through_the_system_and_stays_in_the_background(self):
        t = HubstaffTracker(cli="/Applications/Hubstaff.app/Contents/MacOS/HubstaffCLI", focus=self.spy_focus())
        with mock.patch("subprocess.Popen") as popen:
            self.assertEqual(t.open(), "com.microsoft.VSCode")
        self.assertEqual(popen.call_args[0][0], ["open", "-g", "/Applications/Hubstaff.app"])
        self.assertTrue(popen.call_args[1]["start_new_session"])

    def test_open_can_be_turned_off(self):
        options = {"cli": str(FAKE_HUBSTAFF), "open": False}
        t = build_tracker({"tracker": "hubstaff", "trackers": {"hubstaff": options}}, self.home)
        with mock.patch("subprocess.Popen") as popen, self.assertRaisesRegex(Unsupported, "trackers.hubstaff.open"):
            t.open()
        self.assertEqual(popen.call_count, 0)

    def test_status_without_a_tracking_flag_is_an_error_not_a_stopped_timer(self):
        data = json.loads(self.state_path.read_text())
        data["status_reply"] = {}
        self.state_path.write_text(json.dumps(data))
        with self.assertRaisesRegex(TrackerError, "did not say whether the timer is running"):
            self.make_tracker().status()

    def test_default_cli_timeout_is_short(self):
        self.assertLessEqual(HubstaffTracker().timeout, 5)

    def test_organization_filter(self):
        self.assertEqual(len(HubstaffTracker(cli=str(FAKE_HUBSTAFF)).projects()), 3)
        self.assertEqual(len(HubstaffTracker(cli=str(FAKE_HUBSTAFF), organization="9").projects()), 2)

    def spy_focus(self):
        state = self.state_path

        class SpyFocus(FocusKeeper):
            """Records whether the fake timer was running each time the tracker looked at the screen."""

            def __init__(self):
                super().__init__(BUNDLE_ID, run=self.refuse, enabled=True)
                self.seen = []

            def refuse(self, *args, **kwargs):
                raise AssertionError("tests never run lsappinfo or open")

            def tracking(self):
                return json.loads(state.read_text())["timer"]["tracking"]

            def front(self):
                self.seen.append(("front", self.tracking()))
                return "com.microsoft.VSCode"

            def give_back(self, before):
                self.seen.append(("give_back", before, self.tracking()))
                return True

        return SpyFocus()

    def test_a_start_notes_the_front_app_first_and_gives_the_screen_back_after(self):
        spy = self.spy_focus()
        HubstaffTracker(cli=str(FAKE_HUBSTAFF), focus=spy).start(FILTERS)
        self.assertEqual(spy.seen, [("front", False), ("give_back", "com.microsoft.VSCode", True)])

    def test_a_stop_leaves_the_screen_alone(self):
        spy = self.spy_focus()
        t = HubstaffTracker(cli=str(FAKE_HUBSTAFF), focus=spy)
        t.start(FILTERS)
        spy.seen.clear()
        t.stop()
        self.assertEqual(spy.seen, [])

    def test_config_keeps_the_screen_by_default_and_can_turn_it_off(self):
        cli = {"cli": str(FAKE_HUBSTAFF)}
        on = build_tracker({"tracker": "hubstaff", "trackers": {"hubstaff": cli}}, self.home)
        self.assertIsInstance(on.focus, FocusKeeper)
        self.assertEqual(on.focus.tracker_app, "com.netsoft.Hubstaff")
        off = build_tracker({"tracker": "hubstaff", "trackers": {"hubstaff": dict(cli, keep_focus=False)}}, self.home)
        self.assertIsNone(off.focus)
        self.assertIsNone(HubstaffTracker(cli=str(FAKE_HUBSTAFF)).focus)

    def test_registry_builds_hubstaff_with_cli_option(self):
        t = build_tracker({"tracker": "hubstaff", "trackers": {"hubstaff": {"cli": str(FAKE_HUBSTAFF)}}}, self.home)
        self.assertIsInstance(t, HubstaffTracker)
        self.assertFalse(t.status().tracking)


class RegistryTest(HomeCase):
    def test_unknown_tracker(self):
        with self.assertRaisesRegex(TrackerError, "Unknown tracker"):
            build_tracker({"tracker": "nope"}, self.home)

    def test_module_path_tracker(self):
        t = build_tracker({"tracker": "timelog.trackers.fake:FakeTracker"}, self.home)
        self.assertIsInstance(t, FakeTracker)


if __name__ == "__main__":
    unittest.main()
