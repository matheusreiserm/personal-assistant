# Changelog

All notable changes to this project are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and this
project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Added

- `app/integrations/` package with automatic discovery: each module exposes
  `TOOLS: list[ToolSpec]`, added to the 28 core tools in `build_default_registry()`
  (46 tools in total). A tool without credentials stays registered and returns `ok=False`
  saying what to configure.
- Obsidian integration (`obsidian_search`, `obsidian_read`, `obsidian_create_note`,
  `obsidian_append_daily`); vault from `OBSIDIAN_VAULT` or auto-detected from
  `%APPDATA%\obsidian\obsidian.json`.
- Waze integration (`waze_navigate`, deep link); "casa" and "trabalho" come from memories
  with topic `endereço <apelido>`.
- Spotify integration (play, pause, next, previous, now playing, volume) with PKCE login
  through `scripts/conectar_spotify.py` (`SPOTIFY_CLIENT_ID`, redirect
  `http://127.0.0.1:8888/callback`; playback control needs Premium).
- Google integration (Calendar, Tasks, Gmail summary) with login through
  `scripts/conectar_google.py` (`GOOGLE_CREDENTIALS_FILE`, `GOOGLE_TOKEN_FILE`, default
  `data/google/`). The watchdog daily digest gains an agenda line when connected.
- Optional local LLM provider, Ollama (`ASSISTANT_LLM_PROVIDER=ollama`, `OLLAMA_BASE_URL`,
  `OLLAMA_MODEL`, `OLLAMA_NUM_CTX`).
- Background launcher `scripts/iniciar_fundo.py` (hidden server plus floating window,
  single instance, stops the server when the window closes) and
  `scripts/inicio_automatico.ps1` (Startup-folder shortcut; `-Remover` turns it off).
- Voice input in the floating window (`app/voice_input.py`, optional
  `requirements-voz.txt`, models via `scripts/baixar_modelos_voz.py`): 🎤 button, global
  Ctrl+Alt+Space hotkey and an optional Vosk wake word built from the persona aliases.
  Speech is detected with webrtcvad plus an energy floor and transcribed locally with
  faster-whisper (`VOICE_STT_MODEL`, default `base`). The reply is spoken.

### Changed

- The project is personal again, not open source: LICENSE, SECURITY.md, CONTRIBUTING.md,
  CODE_OF_CONDUCT.md, the issue/PR templates and the English README were removed; the
  README is in Portuguese.
- `config/personas.toml` ships the two personal personas (Zico pelado, default, and
  Lule/Painho) with their avatars in `static/avatars/` and the Reader voices
  (`FISH_LULA_ID`, `FISH_ZICO_ID`), instead of the neutral persona.

## [0.1.0] - 2026-12-16

First release with F0–F5.

### Added

#### Core (original MVP)

- Single-process app: FastAPI + Uvicorn API, SQLite storage (WAL, foreign keys,
  parameterized SQL) and an installable vanilla-JS PWA served from `static/`.
- Chat in Brazilian Portuguese backed by Google Gemini with function calling, a
  fallback chain of models (`GEMINI_FALLBACK_MODELS`) and an offline fake provider for
  tests.
- Local tabs that work without an API key: Today, Tasks, Shopping, Pantry and Memory.
- Tasks, reminders and a daily summary in the configured time zone
  (`America/Sao_Paulo` by default), with pt-BR date parsing ("hoje", "amanhã às oito").
- Pantry by location (fridge, freezer, cupboard, larder) and editable, searchable
  personal memory.
- PIN login for remote access, HMAC session cookie, strict localhost bypass and login
  rate limiting (HTTP 429 after 10 failures per IP in 5 minutes).
- Windows launchers (`rodar.bat`, `iniciar.ps1`) with local, iPhone (Cloudflare quick
  tunnel + QR code) and floating-window modes.
- Floating always-on-top window on Windows (Tkinter) with avatar, compact chat and voice.
- Voice: browser dictation, replies read aloud with edge-tts (`POST /api/tts`) and a
  "▶ Ouvir" button that also works in iOS Safari.
- Reader tab that turns pasted text into MP3 or WAV with Fish Audio
  (`POST /api/reader/speech`).

#### F0 — Foundations

- Numbered, transactional SQLite migrations (`app/db.py`).
- `TurnContext` in the LLM provider contract to override the system prompt and the
  first model per turn.

#### F1 — Orchestrator and telemetry

- Chat-turn orchestrator (`app/agents/orchestrator.py`).
- Local telemetry: `agent_runs` and `tool_calls` tables, `GET /api/runs` and a rotating
  `data/logs/assistant.log` with metadata only.
- `[registro]` lines with the IDs of earlier actions in the history sent to the model.
  Failed replies are left out of that history.

#### F2 — Watchdog and confirmations

- Background watchdog with fixed rules: due reminders, overdue tasks (`OVERDUE_HOUR`),
  daily digest (`DIGEST_HOUR`) and health checks. Ticks are idempotent through a unique
  `dedupe_key`.
- Alerts in the PWA and the floating window, with snooze (10 min, 1 h, tomorrow 9:00)
  and the `reschedule_reminder` tool.
- Server-side confirmation for `clear_shopping_list`: pending actions with a deadline
  (`PENDING_ACTION_TTL_MIN`), resolved by a button or a short "sim"/"não".
- 🩺 Diagnostics panel (`GET /api/diagnostics`).

#### F3 — Personas and agents

- Declarative personas in TOML (`config/personas.toml`), with a lookup order of
  `PERSONAS_FILE` (environment), `PERSONAS_FILE` (`.env`), `config/personas.local.toml`
  and `config/personas.toml`, and validation at startup.
- Specialist agents (`app/agents/specs.py`) with prompts in `app/agents/prompts/*.md`
  and a rule-based router (`app/agents/router.py`). The persona sets only the tone.
- `GEMINI_DEEP_MODEL` for agents of the "deep" tier.

#### F4 — Life logs and the `vida` agent

- `life_log` table (migration 5): habits, focus sessions, metrics and notes.
- Stats by hour band, weekday and streak, productivity numbers and an activity timeline
  (`/api/lifelog*`).
- CSV/JSON import with idempotent keys (`scripts/importar_life_log.py`).
- `vida` agent with six new tools (28 in total), the deep model tier and a personal
  context block (saved rules and today's logs).
- Quick log on the Today tab (focus timer, habits, metrics, notes) and an agent badge on
  chat replies.

#### F5 — Weekly review and retention

- AI weekly review (`REVIEW_*`): the server computes the numbers and makes one model
  call with no tools. The review compares itself with the previous one.
- Daily retention of old telemetry, closed alerts and resolved pending actions
  (`RETENTION_DAYS`).
- Migration 6: the alert rule is validated in Python, so new rules need no table
  rebuild.

#### Open-source preparation

- MIT license, `SECURITY.md`, `CONTRIBUTING.md`, `CODE_OF_CONDUCT.md`, and issue and
  pull request templates.
- GitHub Actions CI: `ruff check`, plus pytest and the end-to-end script on Ubuntu and
  Windows with Python 3.11 and 3.14.
- `iniciar.sh` launcher for macOS and Linux (local and iPhone modes).
- `requirements-dev.txt` (pytest + ruff) and `pyproject.toml` with the ruff and pytest
  settings.
- English and Portuguese READMEs, an updated `ARCHITECTURE.md` and a `ROADMAP.md`.

### Changed

- The repository ships one neutral persona (`assistente`). Personal personas and avatars
  stay in local files that Git ignores.

### Removed

- Personal avatars from the repository.

[Unreleased]: https://github.com/matheusreiserm/personal-assistant/compare/v0.1.0...HEAD
[0.1.0]: https://github.com/matheusreiserm/personal-assistant/releases/tag/v0.1.0
