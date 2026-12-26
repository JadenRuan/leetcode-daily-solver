"""What happened on each UTC day, and a lock so two runs can't overlap."""

from __future__ import annotations

import fcntl
import json
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path
from typing import Iterator

from . import config

PENDING = "pending"
DONE = "done"
SKIPPED = "skipped"
GAVE_UP = "gave_up"
BLOCKED = "blocked"

#: Scheduled runs leave these alone until the next problem.
FINISHED = {DONE, SKIPPED, GAVE_UP, BLOCKED}


@dataclass
class DayState:
    date: str
    status: str = PENDING
    slug: str = ""
    lang: str = ""
    model_calls: int = 0
    submissions: int = 0
    #: What today's Claude calls would cost at API rates. The plan covers this, so it's
    #: not a bill, but it shows how hard the job is drawing on the plan's limits.
    plan_usage_usd: float = 0.0
    #: The current solution: written by Claude and not rejected yet.
    code: str = ""
    samples_passed: bool = False
    #: Saved before waiting on the judge, so a crash can't cause a second submission.
    pending_submission_id: str = ""
    #: The last rejected solution and why, so a later run can pick up from there.
    rejected_code: str = ""
    feedback: str = ""
    #: One entry per judge verdict.
    verdicts: list[dict[str, str]] = field(default_factory=list)
    #: Notifications already sent today, so each one only goes out once.
    notified: list[str] = field(default_factory=list)

    def save(self) -> None:
        config.write_private(_path(self.date), json.dumps(asdict(self), indent=2))


def _path(date: str) -> Path:
    return config.STATE_DIR / f"{date}.json"


def load_day(date: str) -> DayState:
    try:
        data = json.loads(_path(date).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return DayState(date=date)
    known = {f.name for f in fields(DayState)}
    return DayState(**{key: value for key, value in data.items() if key in known})


def all_days() -> list[DayState]:
    """Every recorded day, newest first."""
    paths = sorted(config.STATE_DIR.glob("*.json"), reverse=True)
    return [load_day(path.stem) for path in paths]


@contextmanager
def run_lock() -> Iterator[bool]:
    """Yields False if another run holds the lock. It's released on exit, even after a crash."""
    config.RUN_LOCK_PATH.parent.mkdir(parents=True, exist_ok=True)
    with open(config.RUN_LOCK_PATH, "w") as fh:
        try:
            fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            yield False
            return
        yield True
