# Roadmap

This is a draft. Items are not promises and have no dates. If you want to work on one,
open an issue first so we can agree on the approach. Read
[CONTRIBUTING.md](CONTRIBUTING.md) and [ARCHITECTURE.md](ARCHITECTURE.md) before you start.

## Good first issues

Small, well-scoped changes. Each one names the file where the work starts.

- **Read the Fish Audio settings from `Settings`.** `app/routes/reader.py` reads
  `FISH_API_KEY` and `FISH_MODEL` with `os.getenv` on every request, while every other
  setting goes through `app/config.py`. Move them into `Settings`, use
  `request.app.state.settings` in the route and adapt `tests/test_reader.py`.
- **Accept avatar extensions in any case.** `AVATAR_EXTENSIONS` in `app/personas.py` holds
  only lowercase names, and `resolve_avatar_url` builds `<stem><ext>` from them. On a
  case-sensitive file system (Linux, some macOS volumes), `assistente.PNG` is never found.
  `app/desktop_widget.py` imports the same constant.
- **Adopt `ruff format`.** Run `ruff format .` in a single commit with no other change
  (about 29 files would change today). Then add `ruff format --check .` to the lint job in
  `.github/workflows/ci.yml`, remove the comment there that explains why it is skipped,
  and update `CONTRIBUTING.md`.
- **Add a global limit on PIN attempts.** `RateLimiter` in `app/auth.py` counts failures
  per client IP, and the IP comes from `CF-Connecting-IP` or `X-Forwarded-For`. Add a
  second, global bucket (for example 50 failures in 5 minutes) so that many addresses
  cannot share the guessing work. Extend `tests/test_security_auth.py`.
- **Write a guide for a named Cloudflare tunnel.** The launchers (`iniciar.ps1`,
  `iniciar.sh`) open a quick tunnel, and its `*.trycloudflare.com` URL changes on every
  start, so the iPhone home-screen icon breaks. A short guide in `docs/` for a named
  tunnel with a stable hostname would help, and optionally a launcher flag to use it.
- **Recover a missed weekly review.** `run_weekly_review` in `app/watchdog.py` only
  looks at the current ISO week. A week where the app was off at review time is skipped
  for good (the comment above `review_week_label` says so). Offer to generate the
  previous week's review on the next start, within the existing attempt limits.
- **Split focus sessions across hour bands.** `life_stats` in `app/lifelog.py` counts a
  focus session entirely in the band where it started (90 minutes from 11:30 all go to
  "manha"). Split the minutes at band boundaries and keep the docstring and
  `tests/test_lifelog.py` in sync.

## Bigger items

Changes that touch several modules or need a design discussion first.

- **Split `app/services.py` by domain.** The file has about 1,300 lines covering
  shopping, tasks, reminders, pantry, memory, chat history, preferences and pending
  actions. Move each domain to its own module (for example `app/services/shopping.py`)
  and keep the public functions importable from the old path during the transition.
- **Full-text memory search with FTS5.** `search_memory` in `app/services.py` uses
  `LIKE` on a normalized column and falls back to token overlap. An FTS5 virtual table,
  added in a new migration in `app/db.py`, would give ranking and prefix search.
- **Life-log charts.** `api.getLifeStats` exists in `static/js/api.js` and
  `GET /api/lifelog/stats` returns weekday, hour-band and streak data, but no screen uses
  it. Add a stats view (vanilla JS and SVG, no build step) to the Today tab or a new tab.
- **Database export and backup from the UI.** The only way to back up today is to copy
  `data/assistant.db` by hand. Add an authenticated route that returns a consistent copy
  (SQLite backup API) and a button in the Diagnostics panel, plus an import or restore
  path.
- **Floating window for macOS and Linux.** `app/desktop_widget.py` depends on Tkinter's
  `-transparentcolor` and on `winmm` for audio, so `iniciar.sh` rejects the `flutuante`
  mode. A cross-platform version needs another way to draw the cut-out avatar and to
  play audio.
- **Automated UI tests.** The 319 tests in `tests/` cover the API, the services and the
  agents, but nothing exercises `static/js/`. A small browser suite (for example
  Playwright against the fake provider) for login, chat, confirmations and alerts would
  catch frontend regressions. It could run as a separate CI job.
