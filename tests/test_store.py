from __future__ import annotations

import fcntl
import multiprocessing
import time
import unittest
from unittest import mock

from timelog import store
from timelog.store import ActionLog, State, StateBusy

from .helpers import HomeCase


def _bump(home, times):
    for _ in range(times):
        with State(home).update() as st:
            st["n"] = st.get("n", 0) + 1


class StoreTest(HomeCase):
    def test_state_round_trip(self):
        with State(self.home).update() as st:
            st["owned"] = {"label": "Initech"}
        self.assertEqual(State(self.home).read()["owned"], {"label": "Initech"})

    def test_exception_inside_update_writes_nothing(self):
        with self.assertRaises(RuntimeError):
            with State(self.home).update() as st:
                st["x"] = 1
                raise RuntimeError("boom")
        self.assertEqual(State(self.home).read(), {})

    def test_concurrent_updates_do_not_lose_writes(self):
        procs = [multiprocessing.Process(target=_bump, args=(self.home, 5)) for _ in range(8)]
        for p in procs:
            p.start()
        for p in procs:
            p.join(20)
        self.assertEqual(State(self.home).read()["n"], 40)

    def test_lock_held_too_long_raises_instead_of_hanging(self):
        self.home.mkdir(parents=True, exist_ok=True)
        with open(self.home / "state.lock", "a") as held:
            fcntl.flock(held, fcntl.LOCK_EX)
            started = time.monotonic()
            with self.assertRaises(StateBusy):
                with State(self.home).update(timeout=0.3):
                    pass
            self.assertLess(time.monotonic() - started, 2)

    def test_flush_writes_inside_an_update(self):
        with State(self.home).update() as st:
            st["owned"] = {"label": "x"}
            State(self.home).flush(st)
            self.assertEqual(State(self.home).read()["owned"], {"label": "x"})

    def test_log_rotates_when_large(self):
        log = ActionLog(self.home, now=lambda: 1.0)
        with mock.patch.object(store, "LOG_MAX_BYTES", 200):
            for _ in range(5):
                log.add("start", label="Initech / UI-2670 Filters and a long label")
        self.assertTrue((self.home / "log.jsonl.1").exists())
        self.assertLessEqual(len(log.since(0)), 4)

    def test_corrupt_state_resets_and_keeps_a_copy(self):
        (self.home / "state.json").write_text("{not json")
        self.assertEqual(State(self.home).read(), {})
        self.assertTrue((self.home / "state.json.corrupt").exists())

    def test_log_appends_and_reads_since(self):
        t = [100.0]
        log = ActionLog(self.home, now=lambda: t[0])
        log.add("start", label="A")
        t[0] = 200.0
        log.add("stop", label="A", reason="idle")
        self.assertEqual([e["action"] for e in log.since(150)], ["stop"])
        self.assertEqual(len(log.since(0)), 2)


if __name__ == "__main__":
    unittest.main()
