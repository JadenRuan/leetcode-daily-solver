"""Paths, limits and the credentials file."""

from __future__ import annotations

import json
import os
import tempfile
from dataclasses import asdict, dataclass, field
from pathlib import Path

# Everything lives outside ~/Desktop, which macOS can block background jobs from
# reading and iCloud may sync. iCloud flags synced dot-folders as hidden, and Python
# 3.13+ ignores hidden .pth files, which breaks a venv kept there. Credentials live
# here too because launchd doesn't read shell profiles.
APP_DIR = Path.home() / "Library" / "Application Support" / "leetcode-daily"
CREDENTIALS_PATH = APP_DIR / "credentials.json"
STATE_DIR = APP_DIR / "state"
RUN_LOCK_PATH = APP_DIR / "run.lock"
VENV_DIR = APP_DIR / "venv"
# An empty folder to run `claude -p` in, so no project's settings apply to it.
SOLVER_DIR = APP_DIR / "solver-workspace"
# Where Claude Code's native installer puts the command. launchd's PATH doesn't include it.
CLAUDE_PATH = Path.home() / ".local" / "bin" / "claude"

MODEL = "claude-opus-5-5"
FIRST_EFFORT = "medium"
RETRY_EFFORT = "high"
# A hard problem at high effort can take minutes, but it shouldn't take this long.
SOLVER_TIMEOUT_SECONDS = 900

# Hard daily caps. Once one is reached, the app stops until the next problem.
MAX_MODEL_CALLS = 5
MAX_SUBMISSIONS = 3

# Local (hour, minute) times for the background job. The problem resets at 00:00 UTC,
# which is 7pm EST and 8pm EDT, so the first time falls after the reset and the last
# falls before it in both seasons.
SCHEDULE = ((20, 30), (9, 0), (13, 0), (17, 0), (18, 30))

# A scheduled run this close to the reset warns if the day isn't done. In US Eastern
# time, this means the 18:30 run in both seasons, and not the 17:00 one.
LAST_CHANCE_MINUTES = 100


@dataclass
class Credentials:
    # repr=False keeps secrets out of tracebacks and logs.
    session: str = field(repr=False)
    csrf: str = field(repr=False)
    #: From `claude setup-token`. Only ever handed to the `claude` command.
    claude_token: str = field(default="", repr=False)


def load_credentials() -> Credentials | None:
    try:
        data = json.loads(CREDENTIALS_PATH.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    return Credentials(
        session=data.get("session", ""),
        csrf=data.get("csrf", ""),
        claude_token=data.get("claude_token", ""),
    )


def save_credentials(creds: Credentials) -> None:
    APP_DIR.mkdir(parents=True, exist_ok=True)
    APP_DIR.chmod(0o700)  # mkdir's mode wouldn't fix a folder that already exists
    write_private(CREDENTIALS_PATH, json.dumps(asdict(creds)))


def write_private(path: Path, text: str) -> None:
    """Write atomically, readable only by you."""
    path.parent.mkdir(parents=True, exist_ok=True)
    # mkstemp creates the file with mode 0600.
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}-")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise
