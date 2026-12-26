# leetcode-daily-solver

I built this to earn LeetCoins from the daily problem automatically. Every day it grabs
the problem, asks Claude to solve it, and submits the answer for you. It only works on
a Mac.

> [!WARNING]
> **This breaks LeetCode's rules, and it's your account on the line.** Their
> [terms](https://leetcode.com/terms/) don't allow processes that run while you're not
> logged in, and they can close an account whenever they decide to.
>
> This project isn't affiliated with LeetCode or Anthropic.

## How it works

A new problem comes out at 00:00 UTC. After that, a background job on your Mac:

1. Claims your daily check-in coin.
2. Gets the problem from LeetCode.
3. Asks Claude to solve it, in Python if the problem allows it. This runs through
   Claude Code, so it uses your Claude plan instead of a paid API key.
4. Tries the answer on LeetCode's sample tests, then submits it.
5. If something fails, shows Claude what went wrong and tries again.

A few things I was careful about:

- **Claude's code never runs on your Mac.** It only goes to LeetCode, and Claude
  can't use any tools while it's solving.
- **It won't fight LeetCode.** It doesn't solve CAPTCHAs, get around Cloudflare or
  pretend to be a browser. If LeetCode turns it away, it stops for the day and tells you.
- **It knows when to quit.** It stops after 5 Claude calls or 3 submissions in a day,
  and saves its last attempt so you can finish the problem yourself.
- **It sticks to the daily problem.** It never touches contests, and it skips
  premium-only problems because they don't earn coins.

It works with one LeetCode account at a time.

## What you need

- A Mac with Python 3.10 or later
- A LeetCode account
- A paid Claude plan (Pro is enough)

## Setup

### 1. Install it

First, check your Python version:

```bash
python3 --version
```

If it's older than 3.10, get a newer one from
[python.org](https://www.python.org/downloads/macos/) or with `brew install python`, then
open a new terminal and check again. The Python that comes with Apple's developer tools
is often 3.9, which is too old. If your Mac offers to install those tools along the way,
say yes, because you need them for `git`.

Then install the app:

```bash
git clone https://github.com/JadenRuan/leetcode-daily-solver.git
cd leetcode-daily-solver
mkdir -m 700 -p "$HOME/Library/Application Support/leetcode-daily"
python3 -m venv --clear "$HOME/Library/Application Support/leetcode-daily/venv"
"$HOME/Library/Application Support/leetcode-daily/venv/bin/pip" install -e .
```

The virtual environment goes outside the project folder on purpose. If iCloud syncs
your Desktop, it hides a `.venv` folder there, and newer versions of Python then fail
with `No module named 'leetcode_daily_solver'`.

If you get an error about `setup.py` not being found, your Python is too old. Update it
and run the last three commands again.

The full path to the command is long, so add a shortcut:

```bash
echo 'alias leetcode-daily-solver="$HOME/Library/Application\ Support/leetcode-daily/venv/bin/leetcode-daily"' >> ~/.zshrc
source ~/.zshrc
```

### 2. Log in to LeetCode

The app signs in with two cookies from your browser. In Chrome:

1. Sign in to leetcode.com and press ⌥⌘I to open DevTools.
2. Go to **Application → Cookies → https://leetcode.com**.
3. Find `LEETCODE_SESSION` and `csrftoken`.

Then run:

```bash
leetcode-daily-solver login
```

When it asks for a cookie, click that row, press ⌘C, then go back to the terminal and
press Enter. Don't paste anything. The app reads your clipboard and then clears it, so
the cookies never show up on screen.

You'll need to do this again about every two weeks, when LeetCode ends the session.
Logging out in your browser seems to end it too, so use a private window if you switch
between accounts.

### 3. Connect Claude

Install Claude Code if you don't have it, then create a token:

```bash
curl -fsSL https://claude.ai/install.sh | bash
~/.local/bin/claude setup-token
```

Copy the token it prints, run this, and press Enter:

```bash
leetcode-daily-solver login --claude-token
```

The token lasts a year. Treat it like a password, and run `clear` afterwards so it
isn't left on your screen.

### 4. Make sure it works

```bash
leetcode-daily-solver doctor
```

This checks both logins and sends a blank answer to LeetCode's sample tests. It doesn't
submit anything or use Claude.

## Using it

Solve today's problem without submitting it:

```bash
leetcode-daily-solver run --dry-run
```

Solve it and submit it. If you just did a dry run that passed, this submits the same
answer:

```bash
leetcode-daily-solver run
```

See how the last couple of weeks went:

```bash
leetcode-daily-solver status
```

`status` also shows a dollar amount for each day. That's what the Claude usage would
have cost through the API, not a bill. The app does share your plan's usage limits with
everything else you use Claude for. If it hits a limit, it tries again at the next
scheduled time.

## Running it every day

From the project folder, run:

```bash
"$HOME/Library/Application Support/leetcode-daily/venv/bin/python" -m leetcode_daily_solver.cli install-schedule
```

That's it. You don't need to keep a terminal open. It runs at 8:30pm, 9am, 1pm, 5pm and
6:30pm your time, and whenever you log in to your Mac. The first run that solves the
problem finishes the day, and the rest are backups.

Those times are set up for US Eastern, where new problems come out at 7pm (8pm in the
summer). To change them, edit `SCHEDULE` in `leetcode_daily_solver/config.py` and run the
command above again.

Your Mac has to be awake and online at some point each day. If it's asleep at one of
those times, it runs when it wakes up.

You'll get a notification if:

- LeetCode logs you out. Run `leetcode-daily-solver login`.
- Your Claude token stops working. Make a new one with step 3.
- LeetCode turns the app away.
- It runs out of tries on a problem.
- It's 6:30pm and the problem still isn't solved.

To see what it's been doing, check `~/Library/Logs/leetcode-daily/run.log`.

## Turning it off

```bash
leetcode-daily-solver uninstall-schedule
```

This stops the daily runs but keeps your logins and history. To remove those too,
delete `~/Library/Application Support/leetcode-daily` and
`~/Library/Logs/leetcode-daily`.

Your cookies and Claude token are stored in `credentials.json` in that first folder,
and only your Mac user account can read the file.

## Changing the code

The daily job runs its own copy of the app, so your changes won't take effect until you
run `install-schedule` again from the project folder.

## Credits

The LeetCode code in `leetcode_daily_solver/leetcode.py` is adapted from
[lc-cli](https://github.com/Elliott-byte/lc-cli) by Elliott Jing, under the MIT license.
See [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).

This project is under the MIT license too. See [LICENSE](LICENSE).
