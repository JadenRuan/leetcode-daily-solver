"""macOS notifications."""

from __future__ import annotations

import subprocess

# Title and message go in as arguments, so text from LeetCode can't alter the script.
_SCRIPT = (
    "on run argv",
    "display notification (item 2 of argv) with title (item 1 of argv)",
    "end run",
)


def notify(title: str, message: str) -> bool:
    """Show a notification. Returns False if it couldn't be sent, and never raises:
    a failed notification shouldn't take down the run that wanted to send it."""
    command = ["osascript"]
    for line in _SCRIPT:
        command += ["-e", line]
    command += [title, message]
    try:
        return subprocess.run(command, capture_output=True, timeout=15).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False
