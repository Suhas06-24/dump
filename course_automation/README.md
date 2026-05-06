# Course Automation Bot

A modular, layered Playwright bot that automates watching lecture
videos on a CIE/TCS-style online course portal. Production-quality
architecture with strategy-based selectors, a retry middleware, a
circuit breaker, schema-migrated persistence with crash recovery, and
a domain event bus for instrumentation.

> **Important.** This project drives a real browser exactly the way a
> human would. It does **not** tamper with course APIs, fake watch
> events, bypass DRM, or spoof browser fingerprints. If your portal's
> Terms of Service forbid automation, do **not** use it.

---

## Table of contents

1. [Highlights](#highlights)
2. [Architecture at a glance](#architecture-at-a-glance)
3. [Project layout](#project-layout)
4. [Installation](#installation)
5. [Configuration](#configuration)
6. [Running the bot](#running-the-bot)
7. [Layer-by-layer walkthrough](#layer-by-layer-walkthrough)
8. [Adapting to a different portal](#adapting-to-a-different-portal)
9. [Debugging workflow](#debugging-workflow)
10. [Common errors and fixes](#common-errors-and-fixes)
11. [Extending the bot](#extending-the-bot)

---

## Highlights

| Concern | Implementation |
|---|---|
| Selectors | `SelectorIntent` enum + `SelectorStrategy` hierarchy (CSS / Role / Text / DataAttr / XPath), assembled in a `SelectorRegistry`. The `SelectorEngine` tries strategies in order and **caches the winner** per scope. |
| Retries | `RetryPolicy(max_attempts, BackoffStrategy, retry_on, give_up_on)` + `RetryExecutor.run(func, *a)`. Exponential / linear / constant backoff with jitter. Publishes `RetryAttempted` / `RetryGivenUp` events. |
| Failure containment | Three-state `CircuitBreaker` (CLOSED → OPEN → HALF_OPEN) wrapping each playback call. Publishes `CircuitOpened` / `CircuitReset`. |
| Persistence | `JsonLectureRepository` implements `LectureRepository` protocol. **Atomic writes** via tmpfile + `os.replace`. **Backup snapshots** in `state_backups/`. **Schema migrations** via `MigrationRegistry`. **Recovery** on startup: stuck `IN_PROGRESS` lectures are reset to `PENDING`, and a corrupt main file silently falls back to the newest valid backup. |
| Domain layer | Pure-Python `Module` / `Lecture` entities with a `LectureStatus` enum. Zero external dependencies; safe to import anywhere. |
| Observability | `EventBus` (sync + async subscribers) decouples telemetry from workflow code. |
| Configuration | Frozen `Settings` dataclass with sub-settings for browser / playback / retry / circuit / human / logging / persistence. `Settings.from_env()` for deployment, `with_overrides(...)` for tests. |
| DI | `Application.create(...)` is the composition root; every other class takes its dependencies as constructor parameters. No globals, no service locator. |

---

## Architecture at a glance

```
       cli.py / main.py
             │
             ▼
        ┌────────┐
        │  app   │  Application.create(settings=...)
        └───┬────┘
            │
   ┌────────┼────────────────────────────────────────┐
   ▼        ▼                                        ▼
 config   infrastructure                         workflows
 ┌────┐   ┌────────────────┐  ┌──────────────┐   ┌────────────────────────┐
 │Sett│   │BrowserSession  │  │SelectorEngine│   │LoginWorkflow           │
 │ings│   │JsonRepository  │  │ContextLogger │   │NavigationWorkflow      │
 │Sel.│   │RecoveryService │  └──────┬───────┘   │VideoPlaybackWorkflow   │
 │Reg.│   └──────┬─────────┘         │           │LectureWorkflow ◄───────┤
 └────┘          │                   │           └────────────┬───────────┘
                 │                   │                        │
                 └────────┬──────────┘                        │
                          ▼                                   │
                 ┌──────────────────┐                         │
                 │   middleware     │ ◄───────────────────────┘
                 │ RetryExecutor    │
                 │ CircuitBreaker   │
                 │ instrumentation  │
                 └────────┬─────────┘
                          ▼
                 ┌──────────────────┐
                 │      core        │  Module, Lecture, EventBus,
                 │  (pure domain)   │  Exceptions, Protocols
                 └──────────────────┘
```

Dependency arrows always point **inward** to the core. Outer layers
implement the protocols defined in `core/protocols.py`. This is plain
clean architecture — easy to test, easy to swap (e.g. replace the JSON
repository with SQLite without touching workflows).

---

## Project layout

```
course_automation/
├── main.py                       # entrypoint shim (sys.path + cli.main)
├── cli.py                        # argparse + signals + bootstrap
├── app.py                        # composition root: wires everything
├── pyproject.toml                # package metadata, optional `pip install -e .`
├── requirements.txt
├── README.md
├── state.json                    # auto-managed
├── state_backups/                # rolling JSON snapshots
├── logs/
├── screenshots/
├── config/
│   ├── __init__.py
│   ├── settings.py               # Settings, BrowserSettings, RetrySettings, ...
│   └── selectors.py              # SelectorIntent, strategies, default_registry()
├── core/                         # PURE domain - no I/O, no Playwright
│   ├── __init__.py
│   ├── domain.py                 # Module, Lecture, LectureStatus, stable_id
│   ├── events.py                 # EventBus + event dataclasses
│   ├── exceptions.py             # CourseAutomationError hierarchy
│   └── protocols.py              # LectureRepository, BrowserSession, ...
├── middleware/
│   ├── __init__.py
│   ├── retry.py                  # RetryPolicy, BackoffStrategy, RetryExecutor
│   ├── circuit_breaker.py        # 3-state breaker
│   └── instrumentation.py        # screenshot_on_error, timed
├── infrastructure/
│   ├── __init__.py
│   ├── browser.py                # BrowserSession (async with)
│   ├── selector_engine.py        # SelectorEngine + winner cache
│   ├── persistence.py            # JsonLectureRepository, migrations, recovery
│   └── logging_setup.py          # configure_logging, ContextLogger
├── humanization/
│   ├── __init__.py
│   ├── delays.py                 # short/medium/long_pause, jittered_sleep
│   ├── pointer.py                # move_mouse_naturally, hover_and_click
│   └── keepalive.py              # KeepAliveWatchdog (async context manager)
└── workflows/
    ├── __init__.py
    ├── login.py                  # LoginWorkflow.ensure_logged_in()
    ├── navigation.py             # NavigationWorkflow.discover_modules/lectures
    ├── playback.py               # VideoPlaybackWorkflow.play_to_completion
    └── lecture.py                # LectureWorkflow - the per-lecture pipeline
```

---

## Installation

### 1. Python 3.12

```bash
python3 --version    # must be >= 3.12
```

### 2. Virtual environment + dependencies

```bash
cd course_automation
python3 -m venv .venv
source .venv/bin/activate
pip install --upgrade pip
pip install -r requirements.txt
```

Optional - install as a console script:

```bash
pip install -e .
# now you can run the bot anywhere as:
course-automation --rate 1.5
```

### 3. Chromium for Playwright

```bash
python -m playwright install chromium
python -m playwright install-deps chromium    # Linux only
```

---

## Configuration

`config/settings.py` exposes a `Settings` dataclass with grouped
sub-settings. Each top-level group is itself a frozen dataclass:

| Group | Useful keys |
|---|---|
| `browser` | `headless`, `slow_mo_ms`, `viewport_width/height`, `default_timeout_ms`, `navigation_timeout_ms`, `user_agent`, `locale`, `timezone_id` |
| `playback` | `rate`, `mute`, `video_max_seconds`, `stall_strikes_allowed`, `stall_window_seconds`, `progress_log_interval_seconds`, `poll_interval_seconds` |
| `retry` | `max_attempts`, `base_backoff_seconds`, `max_backoff_seconds`, `jitter` |
| `circuit` | `enabled`, `failure_threshold`, `reset_timeout_seconds` |
| `human` | `short_delay_range`, `medium_delay_range`, `long_delay_range`, `keepalive_interval_seconds` |
| `logging` | `level`, `take_screenshots_on_error`, `verbose_dom_dump` |
| `persistence` | `backup_count`, `schema_version`, `reset_in_progress_on_startup` |

Most values are also overridable from the environment via
`COURSE_*` variables (see `Settings.from_env()`). The CLI flags
(`--headless`, `--rate`, etc.) act as final overrides.

### Selectors

`config/selectors.py` defines a vocabulary of intents:

```
MODULE_CARDS, LECTURE_CARDS, COMPLETED_INDICATOR,
VIDEO_PLAYER, MARK_COMPLETE_BUTTON, NEXT_LECTURE_BUTTON,
LOGGED_IN_INDICATOR, LOGIN_FORM_INDICATOR, COOKIE_BANNER
```

For each intent, `default_registry()` registers ordered strategies:

```python
r.register_many(
    SelectorIntent.MODULE_CARDS,
    [
        DataAttrStrategy("testid", "module-card"),
        DataAttrStrategy("module-id"),
        CssStrategy('article[class*="module" i]'),
        RoleStrategy("link", name_pattern=r"^module\s*\d+"),
        ...
    ],
)
```

Adapting to a new portal becomes:

```python
from config.selectors import (
    SelectorIntent, DataAttrStrategy, default_registry,
)
registry = default_registry()
registry.register(
    SelectorIntent.MODULE_CARDS,
    DataAttrStrategy("portal-module-id"),
    priority=True,    # try this BEFORE the defaults
)
app = Application.create(selector_registry=registry)
```

The `SelectorEngine` then automatically prefers your strategy and
caches it as the winner for the rest of the run.

---

## Running the bot

```bash
export COURSE_LOGIN_URL="https://your-portal/login"
export COURSE_DASHBOARD_URL="https://your-portal/dashboard"
python main.py                       # first run - sign in interactively
python main.py                       # subsequent runs reuse auth_state.json
```

### CLI flags

```bash
python main.py --rate 1.5            # 1.5x playback
python main.py --headless            # no visible window
python main.py --headed              # force visible window
python main.py --reset               # wipe progress + backups
python main.py --reset-auth          # discard saved login session
python main.py --retry-failed        # reset FAILED → PENDING before running
python main.py --login-url ...
python main.py --dashboard-url ...
python main.py --log-level DEBUG
```

`Ctrl+C` is honoured: the bot cancels the current task, flushes the
state, closes Chromium, and exits with code 130.

---

## Layer-by-layer walkthrough

### `core/` (pure domain)

- **`domain.py`** - `LectureStatus` (enum), `Lecture`, `Module`,
  `stable_id(*parts)`. Mutators are intent-revealing
  (`mark_in_progress`, `mark_completed`, `mark_failed`,
  `mark_skipped`, `reset_to_pending`).
- **`events.py`** - `Event` base class + concrete dataclasses
  (`RunStarted`, `LectureStarted`, `LectureCompleted`,
  `LectureFailed`, `RetryAttempted`, `RetryGivenUp`,
  `CircuitOpened`, ...). `EventBus` supports sync and async
  subscribers; subscriber failures never propagate to publishers.
- **`exceptions.py`** - typed hierarchy
  (`CourseAutomationError` → `BrowserError`, `VideoError`,
  `PersistenceError`, `CircuitOpenError`, ...). The retry policy
  decides what to retry based on these classes.
- **`protocols.py`** - `LectureRepository`, `BrowserSessionProtocol`,
  `SelectorEngineProtocol`, `Clock`. PEP 544 `Protocol`s so tests can
  inject simple stubs.

### `config/`

Frozen `Settings` (with `from_env()` and `with_overrides()`), plus the
selector strategy hierarchy and `default_registry()`.

### `middleware/`

- `RetryPolicy` (declarative), `RetryExecutor` (imperative), and a
  `retry_async` decorator for static call sites. Backoffs:
  `ConstantBackoff`, `LinearBackoff`, `ExponentialBackoff(jitter=...)`.
- `CircuitBreaker` with `CLOSED / OPEN / HALF_OPEN` states.
- `screenshot_on_error(session, label)` and `timed(label)` async
  context managers.

### `infrastructure/`

- **`browser.py`** - `BrowserSession` (`async with`), wraps Browser +
  Context + Page, exposes `screenshot(label)` and `all_frames()`.
- **`selector_engine.py`** - `SelectorEngine.resolve(scope, intent)`
  iterates the registry's strategies, caches the winner, returns a
  Locator (or `None`).
- **`persistence.py`** - `JsonLectureRepository` (atomic writes,
  rolling backups, schema migrations) plus `RecoveryService` that
  resets `IN_PROGRESS` → `PENDING` on startup. Add a new migration by
  registering a `Migration(from_version=N, apply=fn)`.
- **`logging_setup.py`** - colour console + rotating file logger;
  `ContextLogger.bind(module_name=..., lecture_name=...)` decorates
  log output with the current task.

### `humanization/`

Delays (`short/medium/long_pause`), pointer (`move_mouse_naturally`,
`hover_and_click`), and the `KeepAliveWatchdog` (async context
manager that nudges the mouse / taps Shift periodically).

### `workflows/`

- `LoginWorkflow.ensure_logged_in()` - reuse storage state, fall back
  to interactive login.
- `NavigationWorkflow.discover_modules() / discover_lectures(module)` -
  uses the SelectorEngine, dismisses cookie banners, scrolls
  irregularly, returns domain entities.
- `VideoPlaybackWorkflow.play_to_completion()` - locates `<video>`
  in any frame, starts playback, runs a poll loop with stall and
  pause recovery, all under an injected `RetryExecutor`.
- `LectureWorkflow.process_module(module) / process_lecture(...)` -
  the orchestrator: sets `IN_PROGRESS`, navigates (with retry), plays
  (under circuit breaker), marks complete, persists, publishes
  events.

### `app.py` and `cli.py`

`Application.create(...)` builds and wires everything; `cli.main()`
parses arguments, applies overrides, installs signal handlers and
runs the event loop.

---

## Adapting to a different portal

You should only need to touch **`config/selectors.py`** and the
`Settings.login_url` / `dashboard_url`. Walk through:

1. Open the dashboard with DevTools and find a stable hook for module
   cards. Prefer `data-*` attributes.
2. Add a `DataAttrStrategy` (or `RoleStrategy`, etc.) at the **front**
   of the registry for `SelectorIntent.MODULE_CARDS` (use
   `priority=True` or `register(... priority=True)`).
3. Repeat for `LECTURE_CARDS`, `COMPLETED_INDICATOR`,
   `MARK_COMPLETE_BUTTON`, `NEXT_LECTURE_BUTTON`,
   `LOGGED_IN_INDICATOR`, `LOGIN_FORM_INDICATOR`.
4. Run with `--rate 1.0`, `--headed`, `COURSE_SLOW_MO_MS=300`,
   `--log-level DEBUG`. Watch one full lecture before leaving the
   bot unattended.

---

## Debugging workflow

1. Slow-motion + headed: `COURSE_SLOW_MO_MS=300 python main.py --headed`.
2. Verbose logs: `python main.py --log-level DEBUG`.
3. DOM dump on selector failure: `COURSE_DOM_DUMP=1`.
4. Read `screenshots/` after errors - the `screenshot_on_error`
   middleware captures the page at the moment of failure.
5. Inspect `state_backups/` if `state.json` looks wrong - the bot
   keeps the last 10 snapshots.
6. Subscribe a custom listener:
   ```python
   from core.events import LectureCompleted
   app = Application.create()
   app.event_bus.subscribe(
       LectureCompleted,
       lambda e: print(f"DONE: {e.lecture_title}"),
   )
   ```

---

## Common errors and fixes

| Symptom | Likely fix |
|---|---|
| `Executable doesn't exist` | `python -m playwright install chromium` |
| `Host system is missing dependencies` | `python -m playwright install-deps chromium` |
| `SelectorNotFoundError` | Add a portal-specific strategy (see "Adapting to a different portal"). |
| `VideoNotFoundError` | The player isn't HTML5 (DRM-only) or hasn't loaded yet — raise `browser.navigation_timeout_ms`. |
| `VideoStalledError` | Network issues. Increase `playback.stall_window_seconds` or `playback.stall_strikes_allowed`. |
| `CircuitOpenError` repeatedly | Something systemic is broken. Run with `--log-level DEBUG`, inspect screenshots, lower `playback.rate`, raise `circuit.failure_threshold`. |
| Saved session expires every run | Set `COURSE_USER_AGENT` to your real browser's UA; run from a stable IP. |
| `state.json` won't load | The repository auto-falls-back to the newest valid backup in `state_backups/`. Inspect them manually if you need to. |

---

## Extending the bot

* **New persistence backend.** Implement
  `core.protocols.LectureRepository` (e.g. SQLite) and pass it to
  `Application.create(repository=...)`.
* **New event consumer.** `app.event_bus.subscribe(LectureCompleted, my_handler)` in
  your bootstrap script. Handlers can be sync or `async def`.
* **New retry policy.** Build a `RetryPolicy(...)` and wrap the call
  with `RetryExecutor(policy).run(func, *args)` (or the
  `@retry_async(policy)` decorator). Mix and match `BackoffStrategy`
  implementations.
* **New selector strategy.** Subclass `SelectorStrategy`, implement
  `build(scope) -> Locator`, and register it. The engine handles the
  rest.
* **New workflow.** Inject the dependencies you need in the
  constructor, expose async methods, and wire it into `Application.run()`.

---

## License & disclaimer

MIT. This code is a learning tool. Automating logged-in sessions on a
service you don't own typically violates that service's Terms of
Service - you may get your account banned. **Make sure you have
permission before running it.**
