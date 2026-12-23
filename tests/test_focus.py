from __future__ import annotations

import subprocess
import unittest

from timelog.trackers.focus import FocusKeeper

HUBSTAFF = "com.netsoft.Hubstaff"
EDITOR = "com.microsoft.VSCode"

# `lsappinfo info -only bundleID <asn>` as macOS prints it.
INFO = """[ NULL ]  ASN:0x0-0x11011: (in front)
    bundleID="{bundle}"
    bundle path=[ NULL ]
    executable path=[ NULL ]
 !cgsConnection !signalled type=[ NULL ]  flavor=[ NULL ]  Version=[ NULL ]  Arch=!!none
"""


class FakeMac:
    """Answers lsappinfo with the next app in `fronts` (the last one repeats) and records every command."""

    def __init__(self, *fronts: str):
        self.fronts = list(fronts)
        self.calls = []

    def __call__(self, args, **_):
        self.calls.append(args)
        out = ""
        if args[:2] == ["lsappinfo", "front"]:
            out = "ASN:0x0-0x11011:\n"
        elif args[:2] == ["lsappinfo", "info"]:
            out = INFO.format(bundle=self.fronts.pop(0) if len(self.fronts) > 1 else self.fronts[0])
        return subprocess.CompletedProcess(args, 0, out, "")

    @property
    def opened(self):
        return [c[2] for c in self.calls if c[:2] == ["open", "-b"]]


class FocusKeeperTest(unittest.TestCase):
    def keeper(self, mac):
        self.sleeps = []
        return FocusKeeper(HUBSTAFF, run=mac, sleep=self.sleeps.append, enabled=True)

    def test_the_editor_comes_back_when_hubstaff_takes_the_screen(self):
        mac = FakeMac(EDITOR, HUBSTAFF)
        k = self.keeper(mac)
        before = k.front()
        self.assertEqual(before, EDITOR)
        self.assertTrue(k.give_back(before))
        self.assertEqual(mac.opened, [EDITOR])
        self.assertEqual(self.sleeps, [])

    def test_a_late_grab_is_caught_on_the_second_look(self):
        mac = FakeMac(EDITOR, EDITOR, HUBSTAFF)
        k = self.keeper(mac)
        self.assertTrue(k.give_back(k.front()))
        self.assertEqual(mac.opened, [EDITOR])
        self.assertEqual(self.sleeps, [0.15])

    def test_the_screen_is_left_alone_when_hubstaff_stays_behind(self):
        mac = FakeMac(EDITOR)
        k = self.keeper(mac)
        self.assertFalse(k.give_back(k.front()))
        self.assertEqual(mac.opened, [])
        self.assertEqual(self.sleeps, [0.15])

    def test_nothing_is_given_back_when_hubstaff_was_already_in_front(self):
        mac = FakeMac(HUBSTAFF)
        k = self.keeper(mac)
        before = k.front()
        looked = len(mac.calls)
        self.assertFalse(k.give_back(before))
        self.assertEqual(len(mac.calls), looked)

    def test_without_lsappinfo_nothing_happens(self):
        def missing(args, **_):
            raise FileNotFoundError(args[0])
        k = FocusKeeper(HUBSTAFF, run=missing, sleep=lambda s: None, enabled=True)
        self.assertIsNone(k.front())
        self.assertFalse(k.give_back(k.front()))

    def test_a_slow_lsappinfo_counts_as_unknown(self):
        def slow(args, **kw):
            raise subprocess.TimeoutExpired(args, kw.get("timeout"))
        self.assertIsNone(FocusKeeper(HUBSTAFF, run=slow, enabled=True).front())

    def test_off_outside_macos(self):
        mac = FakeMac(EDITOR, HUBSTAFF)
        k = FocusKeeper(HUBSTAFF, run=mac, sleep=self.fail, enabled=False)
        self.assertIsNone(k.front())
        self.assertFalse(k.give_back(EDITOR))
        self.assertEqual(mac.calls, [])


if __name__ == "__main__":
    unittest.main()
