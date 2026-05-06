# Course Automation Bot

A modular, production-quality Playwright bot that automates watching
lecture videos on a CIE / TCS-style online course portal.

It opens modules, opens lectures, plays each video at your chosen
playback rate, waits for the video to finish naturally, marks the
lecture as completed through normal UI interactions, and moves on to
the next lecture - across hundreds of videos, resuming after crashes.

> **Important:** This project drives a real browser exactly the way a
> human would. It does **not** tamper with course APIs, fake watch
> events, bypass DRM, or spoof browser fingerprints. If your portal's
> Terms of Service forbid automation, do **not** use it.

---

## Table of contents

1. [What you get](#what-you-get)
2. [How it works (architecture)](#how-it-works-architecture)
3. [Installation](#installation)
4. [Configuration](#configuration)
5. [Running the bot](#running-the-bot)
6. [Per-file walkthrough](#per-file-walkthrough)
7. [Playwright concepts cheat-sheet](#playwright-concepts-cheat-sheet)
8. [Debugging workflow](#debugging-workflow)
9. [Common errors and fixes](#common-errors-and-fixes)
10. [Adapting to a different portal](#adapting-to-a-different-portal)

---

## What you get

```
course_automation/
├── main.py               # CLI entry point + asyncio bootstrap
├── config.py             # Central, env-overridable configuration
├── login.py              # Manual-login-once + storage state reuse
├── navigator.py          # Module / lecture discovery and orchestration
├── video_handler.py      # HTML5 <video> control, completion detection
├── progress_tracker.py   # JSON-backed progress, atomic writes, resume
├── human_behavior.py     # Random delays, mouse jitter, keep-alive
├── logger.py             # Coloured console + rotating file logging
├── utils.py              # Retry, screenshots, selector resilience
├── requirements.txt
├── state.json            # Progress (auto-managed)
├── logs/                 # Rotating run logs
└── screenshots/          # Captured on errors
```

Every module is independently testable and replaceable.

---

## How it works (architecture)

```
            ┌──────────────┐
            │   main.py    │  parse args, apply overrides, run asyncio loop
            └──────┬───────┘
                   │ async_playwright()
            ┌──────▼───────┐
            │  login.py    │  reuse auth_state.json or trigger interactive login
            └──────┬───────┘
                   │ Page (authenticated)
            ┌──────▼───────────┐
            │  navigator.py    │  discover modules → discover lectures
            └─────┬────────────┘
                  │ for each lecture:
            ┌─────▼────────────┐
            │ video_handler.py │  find <video>, play, watch until ended
            └─────┬────────────┘
                  │
        ┌─────────▼──────────┐         ┌────────────────────┐
        │ human_behavior.py  │ ◄──────►│  utils.py          │
        │ (delays, jitter)   │         │  (retry, ss, sels) │
        └─────────┬──────────┘         └────────────────────┘
                  │
            ┌─────▼─────────────┐
            │ progress_tracker  │  atomic JSON, resume across crashes
            └───────────────────┘
```

Key design choices:

- **One responsibility per file.** Module redesigns happen often; the
  goal is "a portal redesign is a one-file change".
- **Selectors live in `config.py`.** Each "kind" of element has a list
  of candidate selectors; we fall through until one matches.
- **Persistence is atomic.** `state.json` is written via tmpfile +
  `os.replace`, so a power loss can never corrupt it.
- **Async everywhere.** The bot uses Playwright's async API so the
  keep-alive watchdog can run concurrently with the main flow on a
  single thread.

---

## Installation

### 1. Python 3.12

```bash
python3 --version    # must be >= 3.12
```

If you don't have it, install from <https://www.python.org/downloads/>
or via your package manager (`brew install python@3.12`,
`sudo apt install python3.12 python3.12-venv`, etc.).

### 2. Create a virtual environment

A virtual environment isolates this project's packages from the rest
of your system Python.

```bash
cd course_automation
python3 -m venv .venv
source .venv/bin/activate          # macOS / Linux
# .venv\Scripts\activate           # Windows PowerShell
```

### 3. Install Python dependencies

```bash
pip install --upgrade pip
pip install -r requirements.txt
```

### 4. Install Chromium for Playwright

Playwright ships its own browser binaries so you don't have to wrestle
with system Chrome:

```bash
python -m playwright install chromium
# Linux only - install the OS libs Chromium needs:
python -m playwright install-deps chromium
```

That's it. You're ready to run.

---

## Configuration

All knobs live in `config.py` and can be overridden via environment
variables. The most useful ones:

| Setting                    | Env var                  | Default | Notes |
|----------------------------|--------------------------|---------|-------|
| `login_url`                | `COURSE_LOGIN_URL`       | placeholder | **You must set this** |
| `dashboard_url`            | `COURSE_DASHBOARD_URL`   | placeholder | **You must set this** |
| `headless`                 | `COURSE_HEADLESS`        | `false` | Run with a visible window by default |
| `slow_mo_ms`               | `COURSE_SLOW_MO_MS`      | `0`     | Adds a delay between every Playwright call - great for debugging |
| `playback_rate`            | `COURSE_PLAYBACK_RATE`   | `1.0`   | `1.0`, `1.5`, `2.0` |
| `mute_video`               | `COURSE_MUTE`            | `true`  | |
| `default_timeout_ms`       | `COURSE_TIMEOUT_MS`      | `30000` | |
| `navigation_timeout_ms`    | `COURSE_NAV_TIMEOUT_MS`  | `60000` | |
| `video_max_seconds`        | `COURSE_VIDEO_MAX_SECONDS` | `10800` | Hard cap per video (3h default) |
| `retry_count`              | `COURSE_RETRY_COUNT`     | `3`     | |
| `retry_backoff_seconds`    | `COURSE_RETRY_BACKOFF`   | `2.0`   | Exponential |
| `keepalive_interval_seconds` | `COURSE_KEEPALIVE_S`   | `25.0`  | How often the watchdog wiggles the mouse |
| `log_level`                | `COURSE_LOG_LEVEL`       | `INFO`  | `DEBUG`, `INFO`, `WARNING`, `ERROR` |
| `take_screenshots_on_error`| `COURSE_SCREENSHOTS`     | `true`  | |
| `verbose_dom_dump`         | `COURSE_DOM_DUMP`        | `false` | Print DOM outline when selectors fail |

Selector lists (`module_card_selectors`, `lecture_card_selectors`,
`mark_complete_button_selectors`, …) are defined in `config.py`. To
adapt to a different portal, just append to those lists; the navigator
will try each in order.

---

## Running the bot

### First run (interactive login)

```bash
source .venv/bin/activate
export COURSE_LOGIN_URL="https://your-portal.example/login"
export COURSE_DASHBOARD_URL="https://your-portal.example/dashboard"
python main.py
```

A Chromium window opens. Sign in normally (including any 2FA / captcha).
Once the bot detects you've reached the dashboard it saves your session
to `auth_state.json` and starts processing modules.

### Subsequent runs

```bash
python main.py
```

The bot reuses `auth_state.json` and goes straight to the dashboard.

### Useful CLI flags

```bash
python main.py --rate 1.5          # 1.5x playback
python main.py --headless          # No visible window (CI / overnight runs)
python main.py --headed            # Force visible window even if config says headless
python main.py --reset-auth        # Force re-login next run
python main.py --reset             # Wipe progress and start over
python main.py --retry-failed      # Re-attempt every previously-failed lecture
python main.py --login-url ...     # Override login URL on the command line
python main.py --dashboard-url ... # Override dashboard URL
```

### Stopping the bot

`Ctrl+C` is honoured: the bot cancels the current task, writes the
final state, closes Chromium and exits cleanly. Running it again will
resume from where it left off because every status change is persisted
to `state.json` immediately.

---

## Per-file walkthrough

### `config.py` - Why it exists

A single source of truth for "anything you might want to tweak". Built
on `@dataclass` so attributes have type hints and IDE auto-complete.
Values fall through `os.environ` first, so you can override anything
from the shell or a `.env` loader without touching the file.

Notable details:

- `_env_bool`, `_env_int`, `_env_float` parse environment strings
  safely (env values are always strings).
- The `*_selectors` tuples are **ordered**: try the most specific first,
  fall back to looser ones. This is the "selector resilience" pattern.
- `CONFIG = Config()` at module bottom gives every other module a
  shared singleton without the import gymnastics of a global.

### `logger.py` - Structured logging

- A `RotatingFileHandler` keeps `logs/bot_<timestamp>.log` capped at
  5 MB with 5 backups so disk usage stays bounded over multi-hour runs.
- A custom `_ColourFormatter` adds ANSI colour to console output when
  stdout is a TTY (no extra dependency on `colorama`/`rich`).
- `ContextLogger.bind(module_name=…, lecture_name=…)` returns a new
  adapter carrying that context. Every log line under a lecture gets
  prefixed with `[Module › Lecture]` automatically. This is
  invaluable when scrolling through 8h of logs.

### `utils.py` - Cross-cutting helpers

- `async_retry(attempts=…, backoff=…)` is a decorator that wraps any
  async function with exponential-backoff retries. Used by
  `play_video_on_page`.
- `screenshot_on_error(page, label)` is an async context manager. Use
  it like `async with screenshot_on_error(page, "open-lecture"): …` -
  if the block raises, a full-page screenshot lands in
  `screenshots/<timestamp>_<label>.png`.
- `find_first_locator(page, selectors)` polls each candidate selector
  in turn and returns the first that matches. Lets the navigator
  survive minor DOM rewrites.
- `inspect_dom(page)` dumps a compact tree of the document body for
  selector debugging when `COURSE_DOM_DUMP=1`.

### `human_behavior.py` - Looking less like a bot

- `short_pause`, `medium_pause`, `long_pause` introduce randomised
  delays (configurable ranges) between actions.
- `move_mouse_naturally` interpolates a wobbly path to a target with
  jitter, instead of teleporting to the centre of an element.
- `hover_and_click` scrolls into view, hovers, jitters the click
  position, then issues mouse-down / mouse-up with a small delay -
  much more human than `locator.click()`.
- `keep_alive(page, stop_event)` is a coroutine that periodically
  wiggles the mouse and presses Shift to defeat naive idle-detection.
  It runs as an `asyncio.Task` alongside the main video loop and
  exits when the caller sets `stop_event`.

### `progress_tracker.py` - Resuming after crashes

JSON file at `state.json`, written atomically via
`tempfile.NamedTemporaryFile` + `os.replace`. Schema (versioned):

```json
{
  "version": 1,
  "started_at": "...",
  "updated_at": "...",
  "modules": {
    "<id>": {
      "title": "Algebra",
      "url": "...",
      "lectures": {
        "<id>": {
          "title": "Polynomials",
          "url": "...",
          "status": "completed | in_progress | failed | pending",
          "attempts": 1,
          "last_error": null,
          "completed_at": "..."
        }
      }
    }
  }
}
```

Module / lecture IDs are SHA-1 prefixes derived from `(title, url)`
because URLs can carry session-dependent query strings.

### `login.py` - Session management

- First run: opens Chromium headed, navigates to the login URL, polls
  every 3 seconds until you've reached the dashboard, then dumps cookies
  + localStorage to `auth_state.json` via `context.storage_state(...)`.
- Subsequent runs: passes `storage_state=auth_state.json` to
  `browser.new_context(...)` and navigates straight to the dashboard.
  If the dashboard redirects to the login page, the saved state is
  considered expired and we drop back to interactive login.
- Heuristic checks (`_is_logged_in`) look for "Logout" / "Sign out"
  links to confirm authenticated state, and for password fields to
  confirm the opposite.

### `video_handler.py` - HTML5 video control

- `find_video(page)` searches every frame (including iframes) for the
  first `<video>` element whose `readyState >= 1`.
- `_start_playback` does a real mouse click on the player, then issues
  `video.play()` (and retries after a body click if autoplay was
  blocked).
- `_wait_until_ended` polls `video.currentTime`, `video.duration`,
  `video.ended`, `video.paused`, network state and buffered ranges
  every 2 seconds. Behaviours:
  - Re-plays if the video paused unexpectedly.
  - Detects stalls (no `currentTime` movement for 20 s) and nudges
    the buffer; gives up after 3 strikes.
  - Re-asserts `playbackRate` if the player resets it post-buffer.
  - Hard ceiling at `video_max_seconds` so a stuck video can never
    block the run forever.
- `click_mark_complete` and `click_next_lecture` use selector
  fall-through and hover-then-click humanisation.

### `navigator.py` - Walking the course

- `discover_modules` enumerates dashboard cards; `discover_lectures`
  enumerates a module's lecture cards. Each carries a stable hashed ID.
- `process_lecture` opens the page, plays the video, marks it complete,
  and updates the tracker. Failures are logged and persisted but do
  not abort the run - the navigator just moves on.
- `process_module` prefers the in-page "Next lecture" button (faster,
  fewer reloads) and falls back to revisiting the module page when
  unavailable.
- `process_all` is the top-level loop over modules with long pauses
  in between.

### `main.py` - Glue

- `argparse`-based CLI; flags can override `Config` for the run.
- `_install_signal_handlers` turns SIGINT / SIGTERM into task
  cancellations so Ctrl+C doesn't leave a zombie Chromium behind.
- `asyncio.new_event_loop()` + `loop.run_until_complete(run())` is the
  classic asyncio bootstrap.

---

## Playwright concepts cheat-sheet

If you're new to Playwright, here are the concepts the code uses:

| Concept           | What it is | Where in this project |
|-------------------|------------|------------------------|
| `Playwright`      | Top-level handle to the driver. `async with async_playwright() as pw:` | `main.py` |
| `Browser`         | A Chromium process. Created with `pw.chromium.launch(...)`. | `login.py` |
| `BrowserContext`  | A "private window" with its own cookies/storage. | `login.py` |
| `Page`            | A tab. Created from a context. | passed everywhere |
| `Frame`           | An (i)frame inside a page. `page.frames` lists all frames. | `video_handler.py` |
| `Locator`         | **Lazy** description of an element. Re-queries on every action - so it survives DOM re-renders. | navigator, video_handler |
| `ElementHandle`   | A reference to a *specific* live DOM element. Faster for repeated property reads. | `video_handler.py` (poll `<video>`) |
| `storage_state`   | JSON dump of cookies + localStorage. Persistable; pass back into `new_context` to restore login. | `login.py` |
| `evaluate`        | Run JS in the page and return the result. | `video_handler.py` |
| `wait_for_load_state` | Wait for `domcontentloaded` / `networkidle`. | navigator |
| `wait_for_selector` / `locator.wait_for` | Wait for an element to appear. | utility helpers |

### Async / await in 30 seconds

- `async def foo(): ...` declares a *coroutine*.
- `await foo()` runs it and pauses your function until it returns.
- Multiple coroutines can run "at the same time" on a single thread
  via `asyncio.create_task(...)` (see `keep_alive`).
- The "event loop" is the engine that picks which coroutine to advance
  next when the current one is waiting on I/O.

---

## Debugging workflow

1. **Use slow-motion + headed.** Set `COURSE_SLOW_MO_MS=300` and run
   without `--headless`. You'll *see* every action the bot takes.
2. **Bump log level.** `COURSE_LOG_LEVEL=DEBUG python main.py`.
3. **Dump the DOM on selector failures.**
   `COURSE_DOM_DUMP=1 python main.py`. The DOM tree appears in the
   logs whenever the navigator can't find module/lecture cards.
4. **Read screenshots.** Every error captures a full-page screenshot
   into `screenshots/`. Often you'll see a cookie banner or modal
   blocking the click.
5. **Playwright Inspector.** Run with
   `PWDEBUG=1 python main.py` to open Playwright's interactive
   inspector - step through actions, view selectors, generate code.
6. **Trace viewer.** For deeper post-mortems, you can edit
   `login.py::_new_context` to enable tracing
   (`ctx.tracing.start(screenshots=True, snapshots=True)`) and view
   the resulting `.zip` with
   `python -m playwright show-trace trace.zip`.

---

## Common errors and fixes

### `playwright._impl._errors.Error: Executable doesn't exist`

You forgot `python -m playwright install chromium`. Run it.

### `BrowserType.launch: Host system is missing dependencies`

On Linux, run `python -m playwright install-deps chromium` (needs
`sudo`).

### "Could not find any module cards on the dashboard"

The navigator's selector list doesn't match this portal. Open the
dashboard manually, right-click a module card → "Inspect", and add a
new selector to `module_card_selectors` in `config.py`. Re-run with
`COURSE_DOM_DUMP=1` for a tree view in logs.

### "No `<video>` element found on the page or any iframe"

Either the video is in a frame that hasn't loaded yet (try increasing
`navigation_timeout_ms`), or the player uses a non-HTML5 backend (DRM
players sometimes do). Check the page source - if there is no
`<video>` tag at all, this bot can't help you.

### "Video did not finish within … seconds"

The hard ceiling kicked in. Either the video is genuinely longer than
`video_max_seconds` (raise the limit) or playback stalled and our
recovery couldn't unblock it. Check the screenshot.

### Autoplay errors in `video.play()`

Modern browsers refuse autoplay when there's audio AND no user
gesture. We mute by default precisely to dodge this. If it still
happens, the helper falls back to clicking `document.body` and
retrying.

### Login session expires every time

The portal probably ties cookies to user-agent or IP. Set
`COURSE_USER_AGENT` to your real browser's UA string. Don't move the
machine across networks between runs.

### "Bot was detected"

Slow down: raise `COURSE_KEEPALIVE_S`, widen the delay ranges in
`config.py`, lower `COURSE_PLAYBACK_RATE` to `1.0`. We do **not**
recommend installing fingerprint-spoofing libraries - they tend to
break Playwright in subtle ways and may violate the portal's ToS.

---

## Adapting to a different portal

If your portal isn't a CIE/TCS clone, the only file you should need
to touch is `config.py`. Walk through these steps:

1. Set `login_url` and `dashboard_url`.
2. Open the dashboard with DevTools and find a stable selector for
   module cards (look for `data-*` attributes first - they're the
   most resilient). Add it at the **top** of
   `module_card_selectors`.
3. Open one module and find a selector for lecture cards. Add to
   `lecture_card_selectors`.
4. Find the visual indicator that a lecture is completed (often a
   check icon). Add to `completed_marker_selectors`.
5. (Optional) Find the "Mark as complete" button and the "Next
   lecture" button; add them to their respective selector lists.
6. Run with `--rate 1.0`, `--headed`, `COURSE_SLOW_MO_MS=300`,
   `COURSE_LOG_LEVEL=DEBUG`, and watch one full lecture before
   leaving it unattended.

---

## License & disclaimer

This code is provided as a learning tool. Automating logged-in
sessions on a service you don't own typically violates that
service's Terms of Service - using this bot may get your account
banned. **Make sure you have permission before running it against any
production portal.**
