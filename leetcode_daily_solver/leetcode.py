"""Client for leetcode.com's GraphQL and judge endpoints.

Adapted from ``lc/api.py`` in lc-cli by Elliott Jing (MIT licensed, see
THIRD_PARTY_NOTICES.md).

Auth is cookie-based: LeetCode issues ``LEETCODE_SESSION`` and ``csrftoken``, and
judge requests must echo the csrf token in the ``x-csrftoken`` header. The client
sends its own User-Agent. If Cloudflare challenges or refuses a request it raises
``BlockedError`` and leaves it at that: nothing here tries to get past a block.
"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from typing import Any

import httpx2 as httpx

from . import __version__
from .config import Credentials

BASE = "https://leetcode.com"
GRAPHQL = f"{BASE}/graphql"
USER_AGENT = f"leetcode-daily/{__version__}"


class LeetCodeError(RuntimeError):
    """Any failure talking to LeetCode that the user needs to see."""


class NetworkError(LeetCodeError):
    """The request never got an answer, so trying again later is reasonable."""


class AuthError(LeetCodeError):
    """The session is missing, expired or rejected. Logging in again fixes it."""


class BlockedError(LeetCodeError):
    """Cloudflare or a rate limit refused the request. Stop for the day."""


# --------------------------------------------------------------------------- models

@dataclass
class Account:
    signed_in: bool
    username: str
    premium: bool
    checked_in_today: bool
    day_completed: bool
    streak: int


@dataclass
class Daily:
    date: str
    slug: str
    difficulty: str
    paid_only: bool
    #: Per-user progress on today's problem, as LeetCode reports it.
    user_status: str | None


@dataclass
class Problem:
    question_id: str
    frontend_id: str
    title: str
    slug: str
    difficulty: str
    content: str
    paid_only: bool
    example_testcases: str
    #: langSlug -> starter code, in LeetCode's order.
    snippets: dict[str, str]

    @property
    def url(self) -> str:
        return f"{BASE}/problems/{self.slug}/"


@dataclass
class JudgeResult:
    """Normalised view of the judge's ``/check/`` payload.

    LeetCode returns a different shape for compile errors, runtime errors,
    wrong answers and accepted runs; this flattens all of them.
    """

    raw: dict[str, Any]
    accepted: bool
    status: str
    is_run: bool
    total_correct: int | None = None
    total_testcases: int | None = None
    runtime: str = ""
    memory: str = ""
    error: str = ""
    last_testcase: str = ""
    code_output: list[str] = field(default_factory=list)
    expected_output: list[str] = field(default_factory=list)
    std_output: str = ""

    @property
    def display_status(self) -> str:
        """status_msg, except runs say what actually happened: LeetCode reports
        any run that merely executed as "Accepted", whatever the outputs were."""
        if self.is_run and self.status == "Accepted":
            return "Samples passed" if self.accepted else "Samples failed"
        return self.status


# --------------------------------------------------------------------------- queries

_Q_ACCOUNT = """
query account {
  userStatus { username isSignedIn isPremium checkedInToday }
  streakCounter { streakCount currentDayCompleted }
}
"""

_Q_DAILY = """
query questionOfToday {
  activeDailyCodingChallengeQuestion {
    date
    userStatus
    question { titleSlug difficulty isPaidOnly }
  }
}
"""

_Q_QUESTION = """
query questionData($titleSlug: String!) {
  question(titleSlug: $titleSlug) {
    questionId
    questionFrontendId
    title
    titleSlug
    difficulty
    content
    isPaidOnly
    exampleTestcases
    codeSnippets { langSlug code }
  }
}
"""

_M_CHECK_IN = """
mutation checkin {
  checkin { checkedIn ok error }
}
"""


# --------------------------------------------------------------------------- client

class LeetCode:
    def __init__(
        self,
        creds: Credentials | None = None,
        timeout: float = 30.0,
        transport: httpx.BaseTransport | None = None,
    ):
        self.creds = creds
        #: True once the server rotated a cookie, so the caller can save it.
        self.creds_changed = False
        self._http = httpx.Client(
            headers={"User-Agent": USER_AGENT, "Origin": BASE},
            timeout=timeout,
            # A redirect here means a login page, and following one would drop
            # the Cookie header this client sets explicitly anyway.
            follow_redirects=False,
            transport=transport,  # tests inject a mock here
        )

    def close(self) -> None:
        self._http.close()

    def __enter__(self) -> "LeetCode":
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()

    def _require_auth(self) -> None:
        if not self.creds:
            raise AuthError("not logged in, run `leetcode-daily-solver login` first")

    # ----------------------------------------------------------------- transport

    def _request(
        self,
        method: str,
        url: str,
        *,
        slug: str | None = None,
        accept: str = "application/json",
        **kwargs: Any,
    ) -> httpx.Response:
        headers = {
            "Accept": accept,
            "Referer": f"{BASE}/problems/{slug}/" if slug else f"{BASE}/",
        }
        if self.creds:
            headers["Cookie"] = (
                f"LEETCODE_SESSION={self.creds.session}; csrftoken={self.creds.csrf}"
            )
            headers["x-csrftoken"] = self.creds.csrf
        try:
            resp = self._http.request(method, url, headers=headers, **kwargs)
        except httpx.HTTPError as exc:
            raise NetworkError(f"network error talking to LeetCode: {exc}") from exc
        self._adopt_cookies(resp)
        return resp

    def _adopt_cookies(self, resp: httpx.Response) -> None:
        """Keep auth cookies the server rotates, ignoring any it blanks out."""
        self._http.cookies.clear()  # self.creds is the only cookie store
        if not self.creds:
            return
        attrs = {"LEETCODE_SESSION": "session", "csrftoken": "csrf"}
        for header in resp.headers.get_list("set-cookie"):
            name, _, rest = header.partition("=")
            value = rest.split(";", 1)[0].strip().strip('"')
            attr = attrs.get(name.strip())
            if attr and value and value != getattr(self.creds, attr):
                setattr(self.creds, attr, value)
                self.creds_changed = True

    def graphql(self, query: str, variables: dict[str, Any] | None = None) -> dict[str, Any]:
        resp = self._request(
            "POST", GRAPHQL, json={"query": query, "variables": variables or {}}
        )
        _raise_for_block(resp)
        if resp.status_code in (401, 403) or resp.is_redirect:
            raise AuthError("LeetCode rejected the session, run `leetcode-daily-solver login`")
        if resp.status_code >= 400:
            raise LeetCodeError(f"LeetCode returned HTTP {resp.status_code}")
        try:
            body = resp.json()
        except json.JSONDecodeError as exc:
            raise LeetCodeError("LeetCode returned a non-JSON response") from exc
        if body.get("errors"):
            message = "; ".join(e.get("message", "?") for e in body["errors"])
            if "authentication" in message.lower() or "login" in message.lower():
                raise AuthError(message)
            raise LeetCodeError(message)
        return body.get("data") or {}

    # ----------------------------------------------------------------- reads

    def account(self) -> Account:
        data = self.graphql(_Q_ACCOUNT)
        status = data.get("userStatus") or {}
        streak = data.get("streakCounter") or {}
        return Account(
            signed_in=bool(status.get("isSignedIn")),
            username=status.get("username") or "",
            premium=bool(status.get("isPremium")),
            checked_in_today=bool(status.get("checkedInToday")),
            day_completed=bool(streak.get("currentDayCompleted")),
            streak=int(streak.get("streakCount") or 0),
        )

    def daily(self) -> Daily:
        data = self.graphql(_Q_DAILY)
        block = data.get("activeDailyCodingChallengeQuestion") or {}
        question = block.get("question")
        if not question:
            raise LeetCodeError("could not fetch today's daily problem")
        return Daily(
            date=block.get("date", ""),
            slug=question.get("titleSlug", ""),
            difficulty=question.get("difficulty", ""),
            paid_only=bool(question.get("isPaidOnly")),
            user_status=block.get("userStatus"),
        )

    def problem(self, slug: str) -> Problem:
        data = self.graphql(_Q_QUESTION, {"titleSlug": slug})
        q = data.get("question")
        if not q:
            raise LeetCodeError(f"no such problem: {slug}")
        return Problem(
            question_id=str(q.get("questionId", "")),
            frontend_id=str(q.get("questionFrontendId", "")),
            title=q.get("title", ""),
            slug=q.get("titleSlug", ""),
            difficulty=q.get("difficulty", ""),
            content=q.get("content") or "",
            paid_only=bool(q.get("isPaidOnly")),
            example_testcases=q.get("exampleTestcases") or "",
            snippets={
                s["langSlug"]: s["code"]
                for s in (q.get("codeSnippets") or [])
                if s.get("code")
            },
        )

    def check_in(self) -> bool:
        """Claim the daily check-in coin. This call is undocumented and unverified,
        so callers should treat a failure as normal."""
        self._require_auth()
        data = self.graphql(_M_CHECK_IN)
        return bool((data.get("checkin") or {}).get("ok"))

    # ----------------------------------------------------------------- judge

    def run(self, problem: Problem, lang: str, code: str, data_input: str) -> JudgeResult:
        """Run against sample input. LeetCode calls this 'interpret', and it
        doesn't count as a submission."""
        self._require_auth()
        payload = self._judge_post(
            f"{BASE}/problems/{problem.slug}/interpret_solution/",
            problem.slug,
            {
                "lang": lang,
                "question_id": problem.question_id,
                "typed_code": code,
                "data_input": data_input,
            },
        )
        token = payload.get("interpret_id")
        if not token:
            raise LeetCodeError(f"judge did not return a run id: {payload}")
        return self._poll(token, problem.slug, is_run=True, timeout=90.0)

    def start_submission(self, problem: Problem, lang: str, code: str) -> str:
        """Submit and return the submission id without waiting for the verdict,
        so the caller can save the id first and never submit twice."""
        self._require_auth()
        payload = self._judge_post(
            f"{BASE}/problems/{problem.slug}/submit/",
            problem.slug,
            {"lang": lang, "question_id": problem.question_id, "typed_code": code},
        )
        token = payload.get("submission_id")
        if not token:
            raise LeetCodeError(f"judge did not return a submission id: {payload}")
        return str(token)

    def wait_for_verdict(self, submission_id: str, slug: str) -> JudgeResult:
        # Full submissions run the whole test suite, so they get a longer budget.
        return self._poll(submission_id, slug, is_run=False, timeout=180.0)

    def _judge_post(self, url: str, slug: str, body: dict[str, Any]) -> dict[str, Any]:
        resp = self._request("POST", url, slug=slug, json=body)

        # GraphQL reads accept LEETCODE_SESSION alone, so they can succeed while a
        # stale csrf token makes the judge answer with HTTP 499 and an HTML "403
        # Forbidden" page. A browser gets a fresh token by loading the problem
        # page, so do that once and retry.
        if _stale_csrf(resp):
            self._refresh_csrf(slug)
            resp = self._request("POST", url, slug=slug, json=body)

        _raise_for_block(resp)
        if resp.status_code in (401, 403) or resp.is_redirect:
            raise AuthError("LeetCode rejected the session, run `leetcode-daily-solver login`")
        if resp.status_code >= 400:
            raise LeetCodeError(f"judge returned HTTP {resp.status_code}: {resp.text[:200]}")
        try:
            return resp.json()
        except json.JSONDecodeError as exc:
            raise LeetCodeError("judge returned a non-JSON response") from exc

    def _refresh_csrf(self, slug: str) -> None:
        """Load the problem page and adopt the csrf cookie it issues."""
        before = self.creds.csrf
        resp = self._request("GET", f"{BASE}/problems/{slug}/", slug=slug, accept="text/html")
        _raise_for_block(resp)
        if self.creds.csrf == before:
            raise AuthError(
                "LeetCode did not issue a fresh csrf token, run `leetcode-daily-solver login`"
            )

    def _poll(self, token: str, slug: str, is_run: bool, timeout: float) -> JudgeResult:
        url = f"{BASE}/submissions/detail/{token}/check/"
        deadline = time.monotonic() + timeout
        delay = 1.0
        last_error: str | None = None
        while time.monotonic() < deadline:
            try:
                resp = self._request("GET", url, slug=slug)
            except NetworkError as exc:
                # One dropped poll must not lose the verdict: the code already
                # went in, so keep asking until the deadline.
                last_error = str(exc)
                time.sleep(delay)
                delay = min(delay * 1.3, 3.0)
                continue
            if not _is_challenge(resp) and (resp.status_code == 429 or resp.status_code >= 500):
                # Throttled or a transient server error: the verdict still exists.
                last_error = f"HTTP {resp.status_code}"
                time.sleep(delay)
                delay = min(delay * 1.3, 3.0)
                continue
            _raise_for_block(resp)
            if resp.status_code in (401, 403) or resp.is_redirect:
                raise AuthError("LeetCode rejected the session, run `leetcode-daily-solver login`")
            if resp.status_code >= 400:
                raise LeetCodeError(f"judge poll failed: HTTP {resp.status_code}")
            last_error = None
            try:
                payload = resp.json()
            except json.JSONDecodeError:
                payload = {}
            state = payload.get("state")
            if state == "SUCCESS":
                return _to_result(payload, is_run=is_run)
            if state == "FAILURE":
                # Terminal: the judge gave up on this run, so waiting is useless.
                raise LeetCodeError("the judge failed to process this submission")
            time.sleep(delay)
            delay = min(delay * 1.3, 3.0)
        if last_error is not None:
            raise NetworkError(f"lost the judge while waiting for the verdict: {last_error}")
        raise NetworkError("timed out waiting for the judge")


# --------------------------------------------------------------------------- blocks

def _is_html(resp: httpx.Response) -> bool:
    return "html" in resp.headers.get("content-type", "").lower()


def _is_challenge(resp: httpx.Response) -> bool:
    if resp.headers.get("cf-mitigated", "").lower() == "challenge":
        return True
    return _is_html(resp) and "just a moment" in resp.text[:2_000].lower()


def _stale_csrf(resp: httpx.Response) -> bool:
    return (
        resp.status_code in (403, 499)
        and _is_html(resp)
        and not _is_challenge(resp)
        and "403 forbidden" in resp.text[:2_000].lower()
    )


def _raise_for_block(resp: httpx.Response) -> None:
    if _is_challenge(resp):
        raise BlockedError(f"Cloudflare challenged the request (HTTP {resp.status_code})")
    if resp.status_code == 429:
        raise BlockedError("LeetCode rate limited the request (HTTP 429)")
    if resp.status_code in (403, 499) and _is_html(resp):
        raise BlockedError(f"LeetCode refused the request with an HTML {resp.status_code} page")


# --------------------------------------------------------------------------- mapping

def _as_lines(value: Any) -> list[str]:
    if value is None:
        return []
    if isinstance(value, list):
        return [str(v) for v in value]
    return [str(value)]


def _to_result(payload: dict[str, Any], is_run: bool) -> JudgeResult:
    status = payload.get("status_msg") or "Unknown"
    accepted = status == "Accepted"
    if is_run:
        # A run has no verdict of its own; it "passes" when every sample matches.
        # LeetCode reports that three different ways depending on the problem type.
        if "correct_answer" in payload:
            accepted = bool(payload["correct_answer"])
        elif payload.get("compare_result"):
            accepted = set(payload["compare_result"]) == {"1"}
        else:
            accepted = bool(payload.get("run_success")) and not payload.get("runtime_error")

    error = (
        payload.get("full_compile_error")
        or payload.get("compile_error")
        or payload.get("full_runtime_error")
        or payload.get("runtime_error")
        or ""
    )

    return JudgeResult(
        raw=payload,
        accepted=accepted,
        status=status,
        is_run=is_run,
        total_correct=payload.get("total_correct"),
        total_testcases=payload.get("total_testcases"),
        runtime=payload.get("status_runtime") or payload.get("display_runtime") or "",
        memory=payload.get("status_memory") or "",
        error=error,
        last_testcase=payload.get("last_testcase") or payload.get("input") or "",
        code_output=_as_lines(payload.get("code_answer") or payload.get("code_output")),
        expected_output=_as_lines(
            payload.get("expected_code_answer") or payload.get("expected_output")
        ),
        std_output="".join(_as_lines(payload.get("std_output_list") or payload.get("std_output"))),
    )
