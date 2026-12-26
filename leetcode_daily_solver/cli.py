"""Command line entry point."""

from __future__ import annotations

import argparse
import getpass
import logging
import re
import subprocess
import sys
from datetime import datetime

from .config import CREDENTIALS_PATH, SCHEDULE, Credentials, load_credentials, save_credentials
from .leetcode import AuthError, BlockedError, LeetCode, LeetCodeError
from .notify import notify
from .pipeline import DRY_RUN, run_daily
from .schedule import LOG_PATH, ScheduleError, install, is_installed, uninstall
from .solver import find_claude
from .state import DONE, SKIPPED, all_days, run_lock


# --------------------------------------------------------------------------- login

# What each value looks like. Anything else that gets copied along with it, such as
# the rest of a row from the browser's cookie table, is left behind.
_SESSION = re.compile(r"[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+")  # a JWT
_CSRF = re.compile(r"[A-Za-z0-9]{16,}")
_PRINTABLE = re.compile(r"[\x21-\x7e]+")
_QUOTES = "\"'“”‘’"


def _read_clipboard(label: str, pattern: re.Pattern[str] = _PRINTABLE) -> str:
    """Returns the value, or "" if nothing on the clipboard looks like one."""
    # The clipboard avoids the terminal's 1024-byte limit on a pasted line, which
    # can silently cut off a long session cookie. It also keeps the value out of
    # the shell history. getpass doesn't echo, so a value pasted here by habit stays
    # out of the scrollback too; whatever is typed is ignored either way.
    getpass.getpass(f"Copy {label} to the clipboard, then press Enter: ")
    result = subprocess.run(["pbpaste"], capture_output=True, text=True, check=True)
    return _find_value(result.stdout, label, pattern)


def _find_value(text: str, label: str, pattern: re.Pattern[str]) -> str:
    pieces = [piece.strip(_QUOTES) for piece in text.split()]
    # Forgive copying the whole "name=value" pair.
    pieces = [p.split("=", 1)[1] if p.startswith(f"{label}=") else p for p in pieces]
    # Just the value, possibly wrapped across lines by a narrow terminal.
    joined = "".join(pieces)
    if pattern.fullmatch(joined):
        return joined
    # A whole row from the cookie table, where the value is one of the columns.
    matches = [p for p in pieces if pattern.fullmatch(p)]
    return matches[0] if len(matches) == 1 else ""


def _clear_clipboard() -> None:
    subprocess.run(["pbcopy"], input="", text=True, check=True)


def cmd_login(args: argparse.Namespace) -> int:
    if not sys.stdin.isatty():
        print("login waits for you at each step, so run it in a terminal window.")
        return 1

    existing = load_credentials()

    if args.claude_token:
        if not existing:
            print("Log in to LeetCode first: leetcode-daily-solver login")
            return 1
        token = _read_clipboard("your Claude token")
        _clear_clipboard()
        if not token:
            print("There was no Claude token on the clipboard. Nothing was saved.")
            return 1
        existing.claude_token = token
        save_credentials(existing)
        print(f"Saved the Claude token to {CREDENTIALS_PATH}")
        print("It's still on screen where it was printed, so run `clear` in that terminal.")
        return 0

    print("Sign in to leetcode.com in your browser and open DevTools, then")
    print("Application, Cookies, https://leetcode.com.\n")
    values = {}
    for label, pattern in (("LEETCODE_SESSION", _SESSION), ("csrftoken", _CSRF)):
        values[label] = _read_clipboard(label, pattern)
        if not values[label]:
            _clear_clipboard()
            print(f"There was no {label} value on the clipboard. Copy its value, then run")
            print("login again. Nothing was saved.")
            return 1
    _clear_clipboard()
    session, csrf = values["LEETCODE_SESSION"], values["csrftoken"]
    if session == csrf:
        print("Both values were the same, so one wasn't copied. Nothing was saved.")
        return 1

    creds = Credentials(
        session=session,
        csrf=csrf,
        claude_token=existing.claude_token if existing else "",
    )
    try:
        with LeetCode(creds) as lc:
            account = lc.account()
    except LeetCodeError as exc:
        print(f"Couldn't check those cookies: {exc}. Nothing was saved.")
        return 1
    if not account.signed_in:
        print("LeetCode says those cookies aren't signed in. Nothing was saved.")
        return 1
    save_credentials(creds)
    print(f"Signed in as {account.username}. Saved to {CREDENTIALS_PATH}")
    return 0


# --------------------------------------------------------------------------- doctor

def _python_stub(snippet: str) -> str:
    """Give every empty method in a Python starter a body, so it compiles."""
    return re.sub(
        r"^( *)def .*:[ \t]*$",
        lambda m: f"{m.group(0)}\n{m.group(1)}    pass",
        snippet,
        flags=re.MULTILINE,
    )


def _check(label: str, ok: bool, detail: str) -> bool:
    print(f"{'PASS' if ok else 'FAIL'}  {label}: {detail}")
    return ok


def cmd_doctor(_args: argparse.Namespace) -> int:
    creds = load_credentials()
    if not _check("credentials", creds is not None, str(CREDENTIALS_PATH)):
        print("\nRun: leetcode-daily-solver login")
        return 1

    passed = True
    # These aren't needed for the judge test, so a problem is reported but doesn't end
    # the checks.
    claude = find_claude()
    passed &= _check("Claude Code", claude is not None, claude or "not installed, see the README")
    passed &= _check(
        "Claude token",
        bool(creds.claude_token),
        "saved" if creds.claude_token else "missing, run: leetcode-daily-solver login --claude-token",
    )

    lc = LeetCode(creds)
    try:
        account = lc.account()
        passed &= _check(
            "session",
            account.signed_in,
            f"signed in as {account.username}, streak {account.streak}"
            if account.signed_in
            else "not signed in, run: leetcode-daily-solver login",
        )
        daily = lc.daily()
        print(
            f"INFO  today: {daily.date} {daily.slug} ({daily.difficulty}), "
            f"userStatus={daily.user_status!r}, "
            f"currentDayCompleted={account.day_completed}, "
            f"checkedInToday={account.checked_in_today}"
        )
        # Reads can succeed while the judge rejects everything, so only a real
        # run proves the app can work. A run isn't a submission.
        problem = lc.problem(daily.slug)
        if account.signed_in and problem.snippets:
            lang = "python3" if "python3" in problem.snippets else next(iter(problem.snippets))
            code = problem.snippets[lang]
            if lang == "python3":
                code = _python_stub(code)
            result = lc.run(problem, lang, code, problem.example_testcases)
            # The stub is meant to fail the samples. Any verdict at all means the
            # judge accepted the request and processed it.
            _check("judge", True, f"accepted the request, verdict: {result.display_status}")
        elif account.signed_in:
            passed &= _check("judge", False, "today's problem has no starter code to test with")
    except BlockedError as exc:
        _check("LeetCode", False, f"BLOCKED: {exc}")
        print("\nLeetCode is refusing this app. It won't try to get around that.")
        return 2
    except AuthError as exc:
        _check("session", False, str(exc))
        return 1
    except LeetCodeError as exc:
        _check("LeetCode", False, str(exc))
        return 1
    finally:
        lc.close()
        if lc.creds_changed:
            save_credentials(creds)
            print("INFO  LeetCode rotated a cookie, so the saved copy was updated")

    passed &= _check(
        "notification",
        notify("leetcode-daily", "Test notification from doctor"),
        "sent, check that it appeared",
    )
    return 0 if passed else 1


# --------------------------------------------------------------------------- run

def cmd_run(args: argparse.Namespace) -> int:
    creds = load_credentials()
    if creds is None:
        print("Not logged in. Run: leetcode-daily-solver login")
        if args.scheduled:
            notify("LeetCode daily isn't logged in", "Run: leetcode-daily-solver login")
        return 1
    with run_lock() as acquired:
        if not acquired:
            print("Another run is already going, so this one is stopping.")
            return 0
        outcome = run_daily(creds, dry_run=args.dry_run, scheduled=args.scheduled)
    # Timestamped and flushed so it lines up with the progress lines in the job's log.
    print(f"{datetime.now():%Y-%m-%d %H:%M:%S} {outcome.status}: {outcome.message}", flush=True)
    return 0 if outcome.status in (DONE, SKIPPED, DRY_RUN) else 1


def cmd_status(_args: argparse.Namespace) -> int:
    print(f"Background schedule: {'on' if is_installed() else 'off'}")
    days = all_days()
    if not days:
        print("No runs yet.")
        return 0
    for day in days[:14]:
        print(
            f"{day.date}  {day.status:<8} {day.model_calls} model calls, "
            f"{day.submissions} submissions, usage ${day.plan_usage_usd:.2f}  {day.slug}"
        )
    month = days[0].date[:7]
    total = sum(day.plan_usage_usd for day in days if day.date.startswith(month))
    print(f"\nClaude usage for {month} is worth ${total:.2f} at API rates. Your plan covers it.")
    return 0


# --------------------------------------------------------------------------- schedule

def cmd_install_schedule(_args: argparse.Namespace) -> int:
    try:
        install()
    except ScheduleError as exc:
        print(f"The schedule wasn't installed: {exc}")
        return 1
    print("The background schedule is on. It's running once now, then at these local times:")
    print("  " + ", ".join(f"{hour:02d}:{minute:02d}" for hour, minute in sorted(SCHEDULE)))
    print(f"Log: {LOG_PATH}")
    return 0


def cmd_uninstall_schedule(_args: argparse.Namespace) -> int:
    print("The background schedule is off." if uninstall() else "The background schedule wasn't on.")
    return 0


# --------------------------------------------------------------------------- main

def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="leetcode-daily-solver", description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)

    login = commands.add_parser("login", help="save your LeetCode cookies")
    login.add_argument(
        "--claude-token", action="store_true", help="save the token from `claude setup-token` instead"
    )
    login.set_defaults(func=cmd_login)

    doctor = commands.add_parser("doctor", help="check credentials, session and the judge")
    doctor.set_defaults(func=cmd_doctor)

    run = commands.add_parser("run", help="solve and submit today's problem")
    run.add_argument("--dry-run", action="store_true", help="test on the samples but don't submit")
    run.add_argument("--scheduled", action="store_true", help="used by the background schedule")
    run.set_defaults(func=cmd_run)

    status = commands.add_parser("status", help="show recent days and Claude usage")
    status.set_defaults(func=cmd_status)

    install_schedule = commands.add_parser("install-schedule", help="run on its own in the background")
    install_schedule.set_defaults(func=cmd_install_schedule)

    uninstall_schedule = commands.add_parser("uninstall-schedule", help="stop running in the background")
    uninstall_schedule.set_defaults(func=cmd_uninstall_schedule)

    args = parser.parse_args(argv)
    # Only this app's own progress lines; the HTTP libraries stay at warnings.
    logging.basicConfig(format="%(asctime)s %(message)s", datefmt="%Y-%m-%d %H:%M:%S")
    logging.getLogger("leetcode_daily_solver").setLevel(logging.INFO)
    try:
        return args.func(args)
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    sys.exit(main())
