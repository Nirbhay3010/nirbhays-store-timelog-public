from __future__ import annotations

import subprocess
import sys

TITLE = "timelog"


def send(text: str) -> None:
    """Show a desktop notification, for news that can't wait for the person's next prompt."""
    if sys.platform == "darwin":
        script = ("on run argv", "display notification (item 1 of argv) with title (item 2 of argv)", "end run")
        command = ["osascript", *(part for line in script for part in ("-e", line)), text, TITLE]
    else:
        command = ["notify-send", TITLE, text]
    try:
        subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         start_new_session=True)
    except OSError:
        pass  # no notifier here; the log has it, and the next prompt says it
