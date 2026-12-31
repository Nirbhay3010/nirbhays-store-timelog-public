"""timelog opens a closed tracker app for work it logs, and checks that the timer really runs while the work goes on."""
from __future__ import annotations

import json
import os
import time
import unittest
from unittest import mock

from timelog import notify, watchdog
from timelog.model import ACTIVITY, END, Target
from timelog.service import OPENING_STEP, Service
from timelog.trackers import TrackerError, Unreachable, Unsupported

from .test_agents import fixture
from .test_service import ServiceCase


class OpeningCase(ServiceCase):
    def setUp(self):
        super().setUp()
        self.write_config(notify=True)
        self.told = []

    def service(self) -> Service:
        svc = super().service()
        svc.notify = self.told.append
        return svc

    def change(self, **fields):
        path = self.home / "fake_tracker.json"
        path.write_text(json.dumps(dict(json.loads(path.read_text()), **fields)))

    def close_app(self):
        self.change(closed=True, timer={"tracking": False})

    def boot_slowly(self):
        """The app takes until change(closed=False) to answer after it is opened."""
        opened = []
        self.tracker.open = lambda: opened.append(1)
        return opened

    def opens(self):
        return self.fake_state()["calls"].count(["open"])

    def tick(self, minutes=0.0):
        self.clock.advance(minutes)
        return self.service().tick()

    def state(self):
        return self.service().state.read()

    def paused(self):
        return self.service().status()["paused"]


class APromptWithTheAppClosed(OpeningCase):
    def test_it_opens_the_app_and_the_watchdog_starts_the_timer(self):
        self.close_app()
        msgs = self.prompt("UI-2670")
        self.assertEqual(msgs, ["timelog: Fake tracker was closed, so timelog is opening it. The timer starts once "
                                "it's ready."])
        self.assertEqual((self.opens(), self.spawns), (1, 1))
        self.assertTrue(self.state()["wanted"])
        self.tick()
        self.assertTrue(self.timer().is_on("1", "11"))
        self.assertTrue(self.service().owns())
        self.assertFalse(self.service().status()["waiting_for_tracker"])
        self.assertEqual(self.told, [])

    def test_a_slow_app_is_opened_once_watched_closely_and_told_about_once(self):
        self.close_app()
        opened = self.boot_slowly()
        self.prompt("UI-2670")
        self.assertEqual(self.service().next_check(60), OPENING_STEP)
        for _ in range(6):
            self.tick(0.5)
        self.assertEqual(self.prompt("and this"), [])
        self.assertEqual(len(opened), 1)
        self.assertEqual(len(self.told), 1)
        self.assertIn("No time is being logged for Initech: Fake tracker isn't ready", self.told[0])
        self.assertEqual(self.service().next_check(60), 60)
        self.change(closed=False)
        self.tick()
        self.assertTrue(self.timer().is_on("1", "11"))

    def test_nothing_starts_when_the_work_ended_meanwhile(self):
        for end in (lambda: self.service().handle(self.ev(END)), lambda: self.clock.advance(16)):
            with self.subTest():
                self.close_app()
                self.boot_slowly()
                self.prompt("UI-2670")
                end()
                self.change(closed=False)
                self.tick()
                self.assertFalse(self.timer().tracking)
                self.assertIsNone(self.service().next_check(60))

    def test_nothing_starts_when_the_person_says_not_to_log_it_meanwhile(self):
        for scope in ("chat", "folder", "today"):
            with self.subTest(scope):
                self.setUp()
                self.close_app()
                self.boot_slowly()
                self.prompt("UI-2670")
                self.service().set_logging(False, scope, cwd=str(self.initech))
                self.change(closed=False)
                self.tick()
                self.assertFalse(self.timer().tracking)
                self.assertIsNone(self.service().next_check(60))

    def test_a_shared_task_is_made_once_it_can_be(self):
        self.change(can_create=True)
        self.close_app()
        self.prompt("UI-1 and UI-2")
        self.tick()
        self.tick()
        self.assertEqual(self.timer().label, "Initech / UI-1 + UI-2")

    def test_a_pinned_chat_gets_its_pin(self):
        self.prompt("hi")
        self.service().switch(project="Initech", task="General", cwd=str(self.initech), by_person=True)
        self.close_app()
        self.prompt("go on")
        self.tick()
        self.assertTrue(self.timer().is_on("1", "12"))

    def test_a_timer_the_person_starts_meanwhile_wins(self):
        self.close_app()
        self.boot_slowly()
        self.prompt("UI-2670")
        self.change(closed=False)
        self.tracker.start(Target("1", "12", "Initech / General"))
        self.tick()
        self.tick()
        self.assertTrue(self.timer().is_on("1", "12"))
        self.assertFalse(self.service().owns())
        self.assertIsNone(self.service().next_check(60))

    def test_the_screen_is_given_back_once_after_an_opening(self):
        self.close_app()
        fronts = []
        open_, self.tracker.give_back = self.tracker.open, fronts.append
        self.tracker.open = lambda: open_() or "com.microsoft.VSCode"
        self.prompt("UI-2670")
        self.tick()
        self.prompt("UI-1")
        self.assertEqual(fronts, ["com.microsoft.VSCode", None])

    def test_a_timer_that_did_not_start_is_tried_again(self):
        start = self.tracker.start
        self.tracker.start = mock.Mock(side_effect=Unreachable("Hubstaff app did not answer `start-task` within 5 s"))
        self.prompt("UI-2670")
        self.tracker.start = start
        self.assertFalse(self.timer().tracking)
        self.tick(1)
        self.assertTrue(self.timer().is_on("1", "11"))

    def test_an_app_timelog_may_not_open_is_said_once_and_used_when_the_person_opens_it(self):
        self.close_app()
        self.tracker.open = mock.Mock(side_effect=Unsupported("Open Hubstaff to track time."))
        self.assertEqual(self.prompt("UI-2670"), ["timelog: no time is logged. Open Hubstaff to track time."])
        self.assertEqual(self.prompt("more"), [])
        self.change(closed=False)
        self.tick(1)
        self.assertTrue(self.timer().is_on("1", "11"))


class WorkThatIsntLoggedNeverOpensIt(OpeningCase):
    def setUp(self):
        super().setUp()
        self.prompt("UI-2670")

    def assertClosed(self):
        for _ in range(3):
            self.tick(1)
        self.assertEqual(self.opens(), 0)

    def test_a_folder_that_is_not_mapped(self):
        self.service().handle(self.ev(END))
        self.close_app()
        self.prompt("hi", folder=self.other, session="b")
        self.assertClosed()

    def test_a_personal_folder_and_a_chat_that_is_off(self):
        self.service().set_logging(False, cwd=str(self.initech))
        self.write_config(personal=[{"folder": str(self.other)}])
        self.close_app()
        self.prompt("UI-2670")
        self.prompt("UI-2670", folder=self.other, session="b")
        self.assertClosed()

    def test_after_the_person_stopped_the_timer(self):
        self.service().stop()
        self.close_app()
        self.prompt("UI-2670")
        self.assertClosed()

    def test_background_activity(self):
        self.service().handle(self.ev(END))
        self.close_app()
        self.service().handle(self.ev(ACTIVITY, session="b"))
        self.assertClosed()

    def test_a_timer_that_should_have_stopped_already(self):
        stop, self.tracker.stop = self.tracker.stop, mock.Mock(side_effect=TrackerError("no answer"))
        self.tick(16)
        self.tracker.stop = stop
        self.activity()
        self.close_app()
        self.assertClosed()

    def test_a_timer_that_was_due_to_stop(self):
        self.close_app()
        self.assertEqual(self.tick(16), "idle")
        self.assertFalse(self.service().owns())
        self.assertClosed()
        self.assertEqual([e for e in self.log_lines() if e["action"] == "error"], [])


class TheAppClosesDuringWork(OpeningCase):
    def setUp(self):
        super().setUp()
        self.prompt("UI-2670")
        self.clock.advance(8)
        self.activity()
        self.close_app()

    def test_it_is_opened_again_and_the_same_timer_goes_on(self):
        self.tick(1)
        self.assertEqual(self.opens(), 1)
        self.tick(1)
        self.assertTrue(self.timer().is_on("1", "11"))
        self.assertTrue(self.service().owns())
        self.assertFalse(self.paused())
        self.assertEqual(self.told, ["Fake tracker was closed, so timelog opened it and restarted the timer on Initech / "
                                     "UI-2670 Filters."])

    def test_the_tickets_time_before_and_after_adds_up(self):
        self.tick(1)
        self.tick()
        self.clock.advance(3)
        self.service().stop()
        self.assertEqual(round(self.state()["comments_due"]["UI-2670"]["minutes"]), 12)

    def test_a_prompt_that_finds_it_closed_first_does_not_take_it_for_a_stop(self):
        self.assertIn("is opening it", self.prompt("go on")[0])
        self.tick()
        self.assertTrue(self.timer().is_on("1", "11"))
        self.assertFalse(self.paused())

    def test_closed_again_within_the_hour_is_the_persons_stop(self):
        self.tick(1)
        self.tick()
        self.clock.advance(10)
        self.activity()
        self.close_app()
        self.tick()
        self.tick(1)
        self.assertEqual(self.opens(), 1)
        self.assertIn("Fake tracker was closed again after timelog opened it, so timelog keeps it off today",
                      self.prompt("go on")[0])
        self.assertEqual(self.opens(), 1)

    def test_closed_again_hours_later_it_is_opened_again(self):
        self.tick(1)
        self.tick()
        self.clock.advance(120)
        self.prompt("UI-2670")
        self.close_app()
        self.tick(1)
        self.assertEqual(self.opens(), 2)

    def test_a_timer_the_app_starts_by_itself_is_still_timelogs_to_stop(self):
        self.tick(1)
        self.change(timer={"tracking": True, "project_id": "1", "task_id": "11"})
        self.tick()
        self.assertTrue(self.service().owns())
        self.assertEqual(self.tick(16), "idle")
        self.assertFalse(self.timer().tracking)

    def test_another_timer_the_person_starts_is_left_alone(self):
        self.tick(1)
        self.tracker.start(Target("1", "12", "Initech / General"))
        self.tick()
        self.assertTrue(self.timer().is_on("1", "12"))
        self.assertFalse(self.service().owns())

    def test_a_timer_the_person_set_does_not_keep_the_next_prompt_from_logging(self):
        self.change(closed=False)
        self.service().stop()
        self.tracker.start(Target("1", "12", "Initech / General"))
        self.prompt("hi")
        self.close_app()
        self.prompt("hi again")
        self.tick()
        self.assertTrue(self.timer().is_on("1", "11"))


class ASwitchWithTheAppClosed(OpeningCase):
    def setUp(self):
        super().setUp()
        self.close_app()
        self.naps = []
        patcher = mock.patch("timelog.service.time.sleep", self.naps.append)
        patcher.start()
        self.addCleanup(patcher.stop)

    def switch(self, **kw):
        return self.service().switch(cwd=str(self.initech), **kw)

    def test_it_waits_for_the_app(self):
        self.assertIn("tracking Initech / UI-2670 Filters", self.switch(ticket="UI-2670", by_person=True))
        self.assertEqual((self.opens(), len(self.naps)), (1, 1))

    def test_the_agents_switch_does_too_right_after_a_prompt(self):
        self.prompt("hi", folder=self.other)
        said = self.service().switch(project="Initech", cwd=str(self.other))
        self.assertIn("tracking Initech", said)

    def test_a_refused_one_does_not_open_it(self):
        self.assertIn("Not switching", self.switch(ticket="UI-2670"))
        self.assertEqual((self.opens(), self.naps), (0, []))

    def test_it_does_not_wait_for_an_app_it_cannot_open(self):
        self.tracker.open = mock.Mock(side_effect=Unsupported("Open Hubstaff to track time."))
        self.assertIn("is not running", self.switch(ticket="UI-2670", by_person=True))
        self.assertEqual(self.naps, [])

    def test_it_gives_up_after_a_while(self):
        self.boot_slowly()
        self.assertIn("is not running", self.switch(ticket="UI-2670", by_person=True))
        self.assertLessEqual(sum(self.naps), 60)

    def test_logging_turned_back_on_opens_it(self):
        self.change(closed=False)
        self.prompt("UI-2670")
        self.service().set_logging(False, cwd=str(self.initech))
        self.close_app()
        self.prompt("log this again")
        self.service().set_logging(True, cwd=str(self.initech))
        self.assertTrue(self.timer().is_on("1", "11"))

    def test_asking_again_opens_it_even_when_it_was_closed_again(self):
        self.prompt("UI-2670")
        self.tick()
        self.close_app()
        self.tick(1)
        self.assertTrue(self.state()["paused"])
        self.prompt("start the timer")
        self.switch(resume=True)
        self.assertTrue(self.timer().is_on("1", "11"))
        self.assertEqual(self.opens(), 2)

    def test_a_stop_keeps_it_from_starting(self):
        for by_person in (True, False):
            with self.subTest(by_person):
                self.setUp()
                self.boot_slowly()
                self.prompt("UI-2670")
                self.service().stop(by_person=by_person, cwd=str(self.initech))
                self.change(closed=False)
                self.tick()
                self.assertFalse(self.timer().tracking)
                self.assertTrue(self.paused())


class TheTimerStopsWhileWorkGoesOn(OpeningCase):
    def setUp(self):
        super().setUp()
        self.prompt("UI-2670")
        self.clock.advance(2)
        self.tracker.stop()

    def keep_working(self, minutes):
        for _ in range(minutes):
            self.clock.advance(1)
            self.activity()
            self.tick()

    def test_the_person_is_told_once_after_five_minutes_and_it_stays_off(self):
        self.keep_working(5)
        self.assertEqual(self.told, [])
        self.assertEqual(self.service().next_check(60), 60)
        self.keep_working(5)
        self.assertEqual(len(self.told), 1)
        self.assertIn("No time is being logged for Initech: the timer was stopped, and the work goes on.", self.told[0])
        self.assertFalse(self.timer().tracking)
        self.assertIsNone(self.service().next_check(60))

    def test_not_when_the_work_stopped_too(self):
        self.tick()
        self.tick(6)
        self.tick(20)
        self.assertEqual(self.told, [])
        self.assertIsNone(self.service().next_check(60))

    def test_not_when_a_chat_said_so(self):
        self.assertIn("you stopped the timer", self.prompt("go on")[0])
        self.keep_working(10)
        self.assertEqual(self.told, [])

    def test_not_when_they_asked_timelog_to_stop(self):
        self.prompt("start again")
        self.service().switch(cwd=str(self.initech), resume=True)
        self.assertTrue(self.timer().tracking)
        self.service().stop(by_person=False, cwd=str(self.initech))
        self.keep_working(10)
        self.assertEqual(self.told, [])

    def test_a_setting_turns_the_notice_off_and_the_log_keeps_it(self):
        self.write_config(notify=False)
        self.keep_working(10)
        self.assertEqual(self.told, [])
        self.assertEqual(len([e for e in self.log_lines() if e["action"] == "notice"]), 1)


class TheWatchdog(OpeningCase):
    def test_it_lives_until_the_timer_runs_and_looks_often_meanwhile(self):
        self.close_app()
        self.boot_slowly()
        self.prompt("UI-2670")
        naps = []

        def sleep(seconds):
            naps.append(seconds)
            self.clock.advance(seconds / 60)
            if len(naps) == 3:
                self.change(closed=False)

        with mock.patch.object(watchdog.time, "sleep", sleep):
            watchdog.run(self.home, 60, self.service)
        self.assertEqual(naps[:5], [2, 2, 2, 60, 60])
        self.assertEqual(self.fake_state()["calls"], [["start", "1", "11"], ["stop"]])

    def test_the_real_processes_end_to_end(self):
        self.write_config()  # notifications off: these are real processes
        self.close_app()
        env = {"TIMELOG_TICK_SECONDS": "0.2", "TIMELOG_NO_WATCHDOG": ""}
        payload = dict(fixture("user_prompt_submit.json"), cwd=str(self.initech), prompt="UI-2670 please")
        out = self.run_cli("hook", "claude-code", stdin=json.dumps(payload), env=env)
        self.addCleanup(self.stop_watchdog)
        self.assertIn("is opening it", out.stdout)
        deadline = time.time() + 10
        while time.time() < deadline and not self.fake_state()["timer"].get("tracking"):
            time.sleep(0.1)
        self.assertTrue(self.timer().is_on("1", "11"))

    def stop_watchdog(self):
        try:
            os.kill(int((self.home / "watchdog.lock").read_text()), 15)
        except (OSError, ValueError):
            pass


class Notify(unittest.TestCase):
    def test_the_text_is_never_part_of_the_script(self):
        text = 'UI-1" with title "x'
        for platform, program in (("darwin", "osascript"), ("linux", "notify-send")):
            with mock.patch.object(notify.sys, "platform", platform), mock.patch("subprocess.Popen") as popen:
                notify.send(text)
            command = popen.call_args[0][0]
            self.assertEqual(command[0], program)
            self.assertEqual([part for part in command if "UI-1" in part], [text])

    def test_no_notifier_is_fine(self):
        with mock.patch("subprocess.Popen", side_effect=OSError):
            notify.send("x")


if __name__ == "__main__":
    unittest.main()
