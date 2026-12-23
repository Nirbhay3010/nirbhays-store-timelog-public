from __future__ import annotations

import fcntl
import os
import time
import unittest
from pathlib import Path
from unittest import mock

from timelog import watchdog
from timelog.model import PROMPT, Event
from timelog.service import Service
from timelog.trackers import TrackerError
from timelog.trackers.fake import FakeTracker

from .helpers import PROJECTS, TASKS, Clock, HomeCase


class WatchdogTest(HomeCase):
    def setUp(self):
        super().setUp()
        self.clock = Clock()
        self.tracker = FakeTracker(self.home / "fake_tracker.json", PROJECTS, TASKS)

    def make_service(self):
        return Service(self.home, tracker=self.tracker, now=self.clock, spawn_watchdog=lambda: None)

    def start_owned_timer(self):
        self.make_service().handle(Event(PROMPT, "claude-code", "a", str(self.initech), self.clock(), "UI-2670"))
        self.assertTrue(self.tracker.status().tracking)

    def test_exits_when_nothing_owned(self):
        self.assertEqual(watchdog.run(self.home, 0, self.make_service), 0)

    def test_stops_idle_timer_then_exits(self):
        self.start_owned_timer()
        ticks = []

        def service():
            ticks.append(1)
            if len(ticks) == 3:
                self.clock.advance(16)
            return self.make_service()

        self.assertEqual(watchdog.run(self.home, 0, service), 0)
        self.assertFalse(self.tracker.status().tracking)
        self.assertEqual(len(ticks), 3)

    def test_a_timer_it_cannot_stop_stays_owned_is_retried_slowly_and_reported_on_the_next_prompt(self):
        self.start_owned_timer()
        self.clock.advance(16)
        svc = self.make_service()
        sleeps = []
        with mock.patch.object(FakeTracker, "stop", side_effect=TrackerError("app gone")), \
                mock.patch.object(watchdog.time, "sleep", sleeps.append):
            self.assertEqual(watchdog.run(self.home, 1, lambda: svc), 0)
        self.assertTrue(svc.owns())
        slow = [watchdog.SLOW_TICK] * watchdog.MAX_SLOW_TRIES
        self.assertEqual(sleeps, [1] * (watchdog.MAX_FAILED_STOPS - 1) + slow)
        prompt = Event(PROMPT, "claude-code", "a", str(self.initech), self.clock(), "back")
        reply = self.make_service().handle(prompt)
        self.assertIn("couldn't stop Initech / UI-2670 Filters while you were away (app gone)", reply[0])
        self.assertEqual(self.make_service().handle(prompt), [])

    def test_spawned_watchdog_runs_the_plugins_code_not_a_package_in_the_project(self):
        shadow = self.work / "shadow" / "timelog"
        shadow.mkdir(parents=True)
        (shadow / "__init__.py").write_text("")
        (shadow / "__main__.py").write_text("open(__file__ + '.ran', 'w').close()\n")
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(shadow.parent)
        with mock.patch.dict(os.environ, {"TIMELOG_NO_WATCHDOG": ""}):
            watchdog.ensure_running(self.home)
        time.sleep(2)
        self.assertFalse((shadow / "__main__.py.ran").exists())

    def test_second_instance_exits_immediately(self):
        self.start_owned_timer()
        with open(self.home / "watchdog.lock", "a") as held:
            fcntl.flock(held, fcntl.LOCK_EX)
            started = time.time()
            self.assertEqual(watchdog.run(self.home, 30, self.make_service), 0)
            self.assertLess(time.time() - started, 5)

    def test_ensure_running_spawns_only_when_no_watchdog_holds_the_lock(self):
        with open(self.home / "watchdog.lock", "a") as held:
            fcntl.flock(held, fcntl.LOCK_EX)
            with mock.patch("subprocess.Popen") as popen:
                watchdog.ensure_running(self.home)
            self.assertEqual(popen.call_count, 0)
        with mock.patch.dict(os.environ, {"TIMELOG_NO_WATCHDOG": "1"}), mock.patch("subprocess.Popen") as popen:
            watchdog.ensure_running(self.home)
        self.assertEqual(popen.call_count, 0)
        with mock.patch.dict(os.environ, {"TIMELOG_NO_WATCHDOG": ""}), mock.patch("subprocess.Popen") as popen:
            watchdog.ensure_running(self.home)
        self.assertEqual(popen.call_count, 1)
        self.assertEqual(popen.call_args[0][0][1:], ["-m", "timelog", "watchdog"])
        self.assertTrue(popen.call_args[1]["start_new_session"])
        self.assertEqual(popen.call_args[1]["cwd"], watchdog.PACKAGE_PARENT)

    def test_spawned_watchdog_gets_an_absolute_home(self):
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(self.work)
        with mock.patch.dict(os.environ, {"TIMELOG_NO_WATCHDOG": ""}), mock.patch("subprocess.Popen") as popen:
            watchdog.ensure_running(Path("relhome"))
        self.assertEqual(popen.call_args[1]["env"]["TIMELOG_HOME"], str((self.work / "relhome").resolve()))

    def test_running_watchdog_writes_its_pid_into_the_lock(self):
        self.start_owned_timer()
        seen = []

        def service():
            seen.append((self.home / "watchdog.lock").read_text())
            self.clock.advance(16)
            return self.make_service()

        watchdog.run(self.home, 0, service)
        self.assertEqual(seen[0], str(os.getpid()))

if __name__ == "__main__":
    unittest.main()
