"""One daily run: check, solve, test on the samples, submit, confirm."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Callable

from . import config
from .config import Credentials, save_credentials
from .leetcode import Account, AuthError, BlockedError, JudgeResult, LeetCode, LeetCodeError, Problem
from .notify import notify
from .solver import Solver, SolverError
from .state import BLOCKED, DONE, FINISHED, GAVE_UP, PENDING, SKIPPED, load_day

log = logging.getLogger(__name__)

# Outcomes that don't finish the day, on top of the statuses in state.py.
AUTH = "auth"
RETRY_LATER = "retry_later"
DRY_RUN = "dry_run"

_FEEDBACK_FIELD_LIMIT = 4_000


@dataclass
class Outcome:
    status: str
    message: str


def run_daily(
    creds: Credentials,
    *,
    dry_run: bool = False,
    scheduled: bool = False,
    client: Any = None,
    solver: Any = None,
    notifier: Callable[[str, str], Any] = notify,
    now: datetime | None = None,
) -> Outcome:
    return _DailyRun(creds, dry_run, scheduled, client, solver, notifier, now).execute()


def describe_rejection(result: JudgeResult) -> str:
    """What Claude needs to know to fix a rejected solution."""
    lines = [f"Verdict: {result.display_status}"]
    if result.total_testcases:
        lines.append(f"Passed {result.total_correct} of {result.total_testcases} tests.")
    fields = (
        ("Error", result.error),
        ("Failing input", result.last_testcase),
        ("Expected output", "\n".join(result.expected_output)),
        ("Your output", "\n".join(result.code_output)),
    )
    for label, value in fields:
        if value:
            # Inputs can be huge, and every token here draws on the plan's limits.
            if len(value) > _FEEDBACK_FIELD_LIMIT:
                value = value[:_FEEDBACK_FIELD_LIMIT] + "\n(truncated)"
            lines.append(f"{label}:\n{value}")
    return "\n".join(lines)


class _DailyRun:
    def __init__(self, creds, dry_run, scheduled, client, solver, notifier, now):
        self.creds = creds
        self.dry_run = dry_run
        self.scheduled = scheduled
        self.lc = client
        self.solver = solver
        self.notifier = notifier
        self.now = now or datetime.now(timezone.utc)
        self.state = load_day(self.now.date().isoformat())

    # ----------------------------------------------------------------- top level

    def execute(self) -> Outcome:
        # A finished day costs nothing: no network and no API.
        finished = self._already_finished()
        if finished:
            return finished

        if self.lc is None:
            self.lc = LeetCode(self.creds)
        try:
            outcome = self._attempt()
        except AuthError as exc:
            self._notify_once("auth", "LeetCode session expired", "Run: leetcode-daily-solver login")
            outcome = Outcome(AUTH, str(exc))
        except BlockedError as exc:
            self.state.status = BLOCKED
            self.state.save()
            self._notify_once("blocked", "LeetCode refused the app", f"{exc}. Stopping for today.")
            outcome = Outcome(BLOCKED, str(exc))
        except SolverError as exc:
            self._record_solver_failure(exc)
            outcome = Outcome(RETRY_LATER, str(exc))
        except LeetCodeError as exc:
            # Includes network trouble. A later run tries again.
            outcome = Outcome(RETRY_LATER, str(exc))
        finally:
            self.lc.close()
            if self.lc.creds_changed:
                save_credentials(self.creds)

        self._warn_if_last_chance(outcome)
        return outcome

    def _already_finished(self) -> Outcome | None:
        state = self.state
        if state.status == DONE or (self.scheduled and state.status in FINISHED):
            return Outcome(state.status, f"Nothing to do: {state.date} is already {state.status}.")
        return None

    def _attempt(self) -> Outcome:
        account = self.lc.account()
        if not account.signed_in:
            raise AuthError("LeetCode says this session isn't signed in")
        if not self.dry_run:
            self._check_in(account)

        daily = self.lc.daily()
        # LeetCode's date is the one that counts, if the two ever disagree.
        if daily.date and daily.date != self.state.date:
            self.state = load_day(daily.date)
            finished = self._already_finished()
            if finished:
                return finished

        state = self.state
        state.slug = daily.slug
        if state.status == BLOCKED:
            state.status = PENDING  # only a manual run gets here

        if daily.user_status == "Finish" or account.day_completed:
            state.status = DONE
            state.save()
            return Outcome(DONE, f"{daily.slug} is already solved for {daily.date}.")
        if daily.paid_only:
            state.status = SKIPPED
            state.save()
            message = f"{daily.slug} is premium-only, which earns no coins. Skipping it."
            self._notify_once("skipped", "LeetCode daily skipped", message)
            return Outcome(SKIPPED, message)

        problem = self.lc.problem(daily.slug)
        if not state.lang:
            state.lang = "python3" if "python3" in problem.snippets else next(iter(problem.snippets), "")
        if not state.lang:
            raise LeetCodeError(f"{daily.slug} has no starter code in any language")
        state.save()
        return self._solve_until_accepted(problem)

    # ----------------------------------------------------------------- the loop

    def _solve_until_accepted(self, problem: Problem) -> Outcome:
        state = self.state
        while True:
            # A submission from an earlier run may still be waiting for its verdict.
            if state.pending_submission_id:
                result = self.lc.wait_for_verdict(state.pending_submission_id, problem.slug)
                state.pending_submission_id = ""
                self._record_verdict("submission", result)
                if result.accepted:
                    return self._finish(result)
                self._reject(result)

            if not state.code:
                if state.submissions >= config.MAX_SUBMISSIONS:
                    return self._give_up(f"Used all {config.MAX_SUBMISSIONS} submissions.")
                if state.model_calls >= config.MAX_MODEL_CALLS:
                    return self._give_up(f"Used all {config.MAX_MODEL_CALLS} model calls.")
                self._ask_claude(problem)

            if not state.samples_passed:
                result = self.lc.run(problem, state.lang, state.code, problem.example_testcases)
                self._record_verdict("samples", result)
                if not result.accepted:
                    self._reject(result)
                    continue
                state.samples_passed = True
                state.save()

            if self.dry_run:
                return Outcome(
                    DRY_RUN,
                    f"The solution to {state.slug} passes the samples. Nothing was submitted. "
                    f"Today's Claude usage is worth ${state.plan_usage_usd:.2f} at API rates, "
                    "which your plan covers.",
                )

            if state.submissions >= config.MAX_SUBMISSIONS:
                return self._give_up(f"Used all {config.MAX_SUBMISSIONS} submissions.")
            # Counted before sending, so a crash can't quietly go past the cap.
            state.submissions += 1
            state.save()
            state.pending_submission_id = self.lc.start_submission(problem, state.lang, state.code)
            state.save()
            log.info("Submitted %s as %s", state.slug, state.pending_submission_id)

    def _ask_claude(self, problem: Problem) -> None:
        state = self.state
        effort = config.FIRST_EFFORT if state.model_calls == 0 else config.RETRY_EFFORT
        log.info("Asking %s to solve %s at %s effort", config.MODEL, problem.slug, effort)
        if self.solver is None:
            self.solver = Solver(self.creds.claude_token)
        solution = self.solver.solve(
            problem, state.lang, effort, rejected_code=state.rejected_code, feedback=state.feedback
        )
        state.model_calls += 1
        state.plan_usage_usd += solution.plan_usage_usd
        state.code = solution.code
        state.samples_passed = False
        state.save()
        log.info(
            "Approach: %s (today's usage is worth $%.2f at API rates)",
            solution.approach,
            state.plan_usage_usd,
        )

    def _record_verdict(self, kind: str, result: JudgeResult) -> None:
        self.state.verdicts.append({"kind": kind, "verdict": result.display_status})
        self.state.save()
        log.info("%s verdict: %s", kind.capitalize(), result.display_status)

    def _reject(self, result: JudgeResult) -> None:
        state = self.state
        state.rejected_code = state.code
        state.feedback = describe_rejection(result)
        state.code = ""
        state.samples_passed = False
        state.save()

    # ----------------------------------------------------------------- endings

    def _finish(self, result: JudgeResult) -> Outcome:
        state = self.state
        state.status = DONE
        state.save()
        message = f"{state.slug} was accepted."
        # The answer is in either way, so trouble confirming it shouldn't change the outcome.
        try:
            account = self.lc.account()
        except LeetCodeError as exc:
            message += f" Couldn't confirm the daily credit: {exc}."
        else:
            if account.day_completed:
                message += f" Streak: {account.streak}."
            else:
                message += " LeetCode doesn't show the day as complete yet."
        self._notify_once("done", "LeetCode daily solved", message)
        return Outcome(DONE, message)

    def _give_up(self, reason: str) -> Outcome:
        state = self.state
        path = config.STATE_DIR / f"{state.date}.last_attempt.txt"
        config.write_private(path, f"{state.feedback}\n\n{state.rejected_code or state.code}\n")
        state.status = GAVE_UP
        state.save()
        message = f"{state.slug} wasn't solved. {reason} Last attempt: {path}"
        self._notify_once("gave_up", "LeetCode daily not solved", message)
        return Outcome(GAVE_UP, message)

    # ----------------------------------------------------------------- helpers

    def _check_in(self, account: Account) -> None:
        if account.checked_in_today:
            return
        # LeetCode doesn't document this call, so any failure just means no coin.
        try:
            log.info("Daily check-in: %s", "claimed" if self.lc.check_in() else "not claimed")
        except LeetCodeError as exc:
            log.info("Daily check-in didn't work: %s", exc)

    def _record_solver_failure(self, exc: SolverError) -> None:
        state = self.state
        if exc.responded:
            state.model_calls += 1
            state.plan_usage_usd += exc.plan_usage_usd
            state.save()
        if not exc.transient:
            self._notify_once("solver", "Claude couldn't solve today's problem", str(exc))

    def _warn_if_last_chance(self, outcome: Outcome) -> None:
        minutes_left = 24 * 60 - (self.now.hour * 60 + self.now.minute)
        if (
            self.scheduled
            and outcome.status in (AUTH, RETRY_LATER)
            and minutes_left <= config.LAST_CHANCE_MINUTES
        ):
            self._notify_once(
                "last_chance",
                "LeetCode daily isn't done",
                f"{minutes_left} minutes left. {outcome.message}",
            )

    def _notify_once(self, key: str, title: str, message: str) -> None:
        if key in self.state.notified:
            return
        self.notifier(title, message)
        self.state.notified.append(key)
        self.state.save()
