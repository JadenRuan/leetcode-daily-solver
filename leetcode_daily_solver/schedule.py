"""Installs the launchd job that runs the app on its own."""

from __future__ import annotations

import os
import plistlib
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

from . import config

LABEL = "local.leetcode-daily"
PLIST_PATH = Path.home() / "Library" / "LaunchAgents" / f"{LABEL}.plist"
LOG_DIR = Path.home() / "Library" / "Logs" / "leetcode-daily"
LOG_PATH = LOG_DIR / "run.log"

_LAUNCHCTL = "/bin/launchctl"


class ScheduleError(RuntimeError):
    """The schedule couldn't be installed."""


def build_plist() -> dict[str, Any]:
    return {
        "Label": LABEL,
        "ProgramArguments": [str(config.VENV_DIR / "bin" / "leetcode-daily"), "run", "--scheduled"],
        # launchd runs a missed time when the Mac wakes, and each run exits straight
        # away once the day is done, so extra times only add chances to catch up.
        "StartCalendarInterval": [{"Hour": hour, "Minute": minute} for hour, minute in config.SCHEDULE],
        # Covers a Mac that was shut down rather than asleep at a scheduled time.
        "RunAtLoad": True,
        "StandardOutPath": str(LOG_PATH),
        "StandardErrorPath": str(LOG_PATH),
    }


def install() -> None:
    _copy_app_out_of_the_project()
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    PLIST_PATH.parent.mkdir(parents=True, exist_ok=True)
    # Replaces an earlier install, and fails harmlessly if there isn't one.
    _launchctl("bootout", f"{_domain()}/{LABEL}", check=False)
    PLIST_PATH.write_bytes(plistlib.dumps(build_plist()))
    _launchctl("bootstrap", _domain(), str(PLIST_PATH))


def uninstall() -> bool:
    """Returns False if there was nothing to remove."""
    existed = PLIST_PATH.exists()
    _launchctl("bootout", f"{_domain()}/{LABEL}", check=False)
    PLIST_PATH.unlink(missing_ok=True)
    return existed


def is_installed() -> bool:
    return PLIST_PATH.exists()


def _copy_app_out_of_the_project() -> None:
    """macOS can block background jobs from reading ~/Desktop, and iCloud can move files
    out from under them, so the job runs a copy installed in the virtualenv."""
    if Path(sys.prefix).resolve() != config.VENV_DIR.resolve():
        raise ScheduleError(f"Run this with {config.VENV_DIR / 'bin' / 'leetcode-daily'}")
    project = Path(__file__).resolve().parents[1]
    if not (project / "pyproject.toml").exists():
        return  # already running from the installed copy
    with tempfile.TemporaryDirectory() as tmp:
        # Building from a temporary copy keeps build leftovers out of the project.
        build = Path(tmp) / "build"
        shutil.copytree(
            project / "leetcode_daily_solver",
            build / "leetcode_daily_solver",
            ignore=shutil.ignore_patterns("__pycache__"),
        )
        for name in ("pyproject.toml", "README.md"):
            shutil.copy(project / name, build)
        done = subprocess.run(
            [sys.executable, "-m", "pip", "install", "--quiet", "--no-deps", "--force-reinstall", str(build)],
            capture_output=True,
            encoding="utf-8",
            errors="replace",
            cwd=tmp,
        )
    if done.returncode != 0:
        raise ScheduleError(f"couldn't install the app's copy: {done.stderr.strip()[-500:]}")


def _domain() -> str:
    return f"gui/{os.getuid()}"


def _launchctl(*args: str, check: bool = True) -> None:
    done = subprocess.run(
        [_LAUNCHCTL, *args], capture_output=True, encoding="utf-8", errors="replace"
    )
    if check and done.returncode != 0:
        detail = (done.stderr or done.stdout).strip()
        raise ScheduleError(f"launchctl {args[0]} failed: {detail}")
