from __future__ import annotations

import re
import subprocess
import sys
import time
from typing import Callable, Optional

LOOKS = (0.0, 0.15)
_BUNDLE = re.compile(r'bundleID="([^"]+)"')


class FocusKeeper:
    """Puts the app that was in front back in front when a tracker app brings its own window forward (macOS only)."""

    def __init__(self, tracker_app: str, run: Callable[..., subprocess.CompletedProcess] = subprocess.run,
                 sleep: Callable[[float], None] = time.sleep, enabled: Optional[bool] = None):
        self.tracker_app = tracker_app
        self.run = run
        self.sleep = sleep
        self.enabled = sys.platform == "darwin" if enabled is None else enabled

    def front(self) -> Optional[str]:
        """The bundle id of the app in front, or None when macOS can't say."""
        if not self.enabled:
            return None
        asn = self._out("lsappinfo", "front").strip()
        found = _BUNDLE.search(self._out("lsappinfo", "info", "-only", "bundleID", asn)) if asn else None
        return found.group(1) if found else None

    def give_back(self, before: Optional[str]) -> bool:
        """Bring `before` back to the front if the tracker app has taken it; True when it did."""
        if not self.enabled or not before or before == self.tracker_app:
            return False
        for wait in LOOKS:
            if wait:
                self.sleep(wait)
            if self.front() == self.tracker_app:
                self._out("open", "-b", before)
                return True
        return False

    def _out(self, *args: str) -> str:
        try:
            return self.run(list(args), capture_output=True, text=True, timeout=1).stdout or ""
        except (OSError, subprocess.SubprocessError):
            return ""
