# personal-assistant

[Leia em português](README.pt-BR.md)

A small, self-hosted home assistant that speaks **Brazilian Portuguese**. One Python
process (FastAPI + Uvicorn + SQLite) serves a REST API and an installable PWA for the
desktop browser and the iPhone. You talk to it in a chat, and it keeps your shopping
list, tasks, reminders, pantry, personal facts and life logs (habits, focus sessions,
metrics, notes).

The language model (Google Gemini) can only call **28 typed tools**. It never runs SQL
or shell commands. Without an API key the chat is off, but every other tab still works
locally.

The user interface, the prompts and the messages are in pt-BR. The code comments and
`ARCHITECTURE.md` are in Portuguese as well.

## Screenshots

Coming soon. The planned files are `docs/screenshots/chat.png`,
`docs/screenshots/today.png`, `docs/screenshots/diagnostics.png` and
`docs/screenshots/floating-window.png`.

## Features

- **Chat** in pt-BR, backed by Gemini with function calling. Every action shows up as a
  pill under the reply. Hidden `[registro]` lines with the IDs of earlier actions go into
  the history sent to the model, so "remove the second one" points at the right item.
- **Two agents and a rule-based router.** `geral` handles household requests with all
  tools. `vida` handles productivity and habits with a subset of tools, the "deep" model
  tier and a context block with your personal rules and today's logs. A `/vida`, `@vida`
  or `vida:` prefix forces the agent.
- **Tabs:** Chat, Today (with a quick log: focus timer, habits, metrics, notes), Tasks,
  Shopping, Pantry (fridge, freezer, cupboard, larder), Memory and Reader. The 🩺 button
  opens a read-only Diagnostics panel.
- **Reminders that fire.** A background watchdog checks every minute. It raises alerts
  for due reminders, sends a daily digest (default 8:00) and an overdue-tasks notice
  (default 17:00), and reports health problems. Reminder alerts can be snoozed (10 min,
  1 h, tomorrow 9:00) or rescheduled from the chat.
- **Weekly review.** Once a week (default Sunday 19:00) the server computes the week's
  numbers and makes one model call, with no tools, to write the review. The review
  compares itself with the previous one.
- **Server-side confirmation.** Clearing the shopping list never runs from the model
  alone. The server stores a pending action and runs it only after the Confirm button or
  a short "sim". Pending actions expire after 10 minutes.
- **Life logs:** habits, focus minutes, metrics and notes, with stats by hour band,
  weekday and streak, productivity numbers and an activity timeline. You can import
  history from CSV or JSON with `scripts/importar_life_log.py`.
- **Personas** in a TOML file: name, aliases, avatar, tone of voice, synthetic voice and
  Reader voice. The repository ships one neutral persona. Your own personas go in a
  local file that Git ignores.
- **Voice:** dictation with the browser's speech recognition, replies read aloud through
  edge-tts (`POST /api/tts`), and a **Reader** tab that turns pasted text into MP3 or WAV
  with Fish Audio.
- **Floating window on Windows:** an always-on-top avatar with a compact chat, alerts and
  voice (Tkinter).
- **iPhone access** through a Cloudflare quick tunnel, with a QR code in the terminal and
  PIN login.
- **Local telemetry:** every model turn is stored in `agent_runs` and `tool_calls`. The
  rotating log `data/logs/assistant.log` holds metadata only.

## Requirements

- Python 3.11 or newer (CI runs 3.11 and 3.14)
- Git
- Optional: [uv](https://docs.astral.sh/uv/), which the launchers use when it is installed
- Optional: a Google Gemini API key for the chat and the weekly review
- Optional: a Fish Audio API key for the Reader
- Optional, for iPhone access: `cloudflared`

## Installation

```bash
git clone https://github.com/matheusreiserm/personal-assistant.git
cd personal-assistant
```

### Windows

Double-click `rodar.bat`, or run `.\iniciar.ps1` in PowerShell. On the first run the
launcher creates `.venv`, installs `requirements.txt`, copies `.env.example` to `.env`
and writes a random 6-digit `APP_PIN` to it. Then it asks for a mode:

| Mode | Command | What it does |
| --- | --- | --- |
| 1 | `.\iniciar.ps1 -Modo local` | Server only, at `http://127.0.0.1:8000` |
| 2 | `.\iniciar.ps1 -Modo iphone` | Server + HTTPS tunnel + QR code |
| 3 | `.\iniciar.ps1 -Modo flutuante` | Server + floating window |

iPhone mode expects `tools\cloudflared.exe`:

```powershell
curl.exe -L -o tools\cloudflared.exe https://github.com/cloudflare/cloudflared/releases/latest/download/cloudflared-windows-amd64.exe
```

### macOS / Linux

```bash
./iniciar.sh local     # server only
./iniciar.sh iphone    # server + HTTPS tunnel + QR code
```

Run it without a mode to get a menu. The launcher creates `.venv` (with `uv` when it is
available), copies `.env.example` to `.env` and generates `APP_PIN` the same way. The
floating window is Windows only. For iPhone mode, install `cloudflared`
(`brew install cloudflared` on macOS) or save the binary as `tools/cloudflared`.

### Manual setup

```bash
python -m venv .venv
source .venv/bin/activate          # Windows: .venv\Scripts\Activate.ps1
pip install -r requirements.txt    # requirements-dev.txt adds pytest and ruff
cp .env.example .env
python -m uvicorn app.main:get_uvicorn_app --factory --host 127.0.0.1 --port 8000
```

### iPhone

1. Start iPhone mode and scan the QR code. It opens a `https://*.trycloudflare.com` URL.
2. Type the PIN shown in the terminal (`APP_PIN` in `.env`).
3. In Safari, tap **Share → Add to Home Screen**.

The quick-tunnel URL changes on every start.

## Configuration

Settings come from `.env` in the project root and from environment variables. A
variable that is already set in the environment wins over `.env`. Restart the server
after you change anything.

| Variable | Default | Description |
| --- | --- | --- |
| `GEMINI_API_KEY` | empty | Gemini key. Empty turns the chat and the weekly review off; the tabs keep working. |
| `GEMINI_MODEL` | `gemini-3.5-flash-lite` | First model in the chain. |
| `GEMINI_FALLBACK_MODELS` | `gemini-3.1-flash-lite,gemini-3.8-flash` | Comma-separated models tried after 503, 404 or 429 errors. Not listed in `.env.example`. |
| `GEMINI_DEEP_MODEL` | empty | Model for "deep" agents (`vida`). Empty uses `GEMINI_MODEL`. |
| `APP_PIN` | empty | Access PIN. The launchers write a random 6-digit PIN when it is empty. If it is still empty, the app makes one in memory at startup. |
| `SESSION_SECRET` | empty | HMAC key for the session cookie. Empty picks a random key per process, so you log in again after a restart. Not listed in `.env.example`. |
| `HOST` | `127.0.0.1` | Bind address. |
| `PORT` | `8000` | Port. |
| `TIMEZONE` | `America/Sao_Paulo` | Time zone for dates, reminders and the watchdog. |
| `DB_PATH` | `data/assistant.db` | SQLite file. A relative path starts at the project root. Logs go to `logs/` next to it. |
| `REQUIRE_AUTH_LOCAL` | `false` | `true` asks for the PIN on localhost too. |
| `FISH_API_KEY` | empty | Fish Audio key for the Reader, without the `Bearer` prefix. |
| `FISH_MODEL` | `s2.1-pro-free` | `s2.1-pro-free` (free) or `s2.1-pro` (paid). |
| `FISH_VOICE_ID` | empty | 32-hex Fish voice ID for the default persona's Reader voice (its `voice_env`). |
| `PERSONAS_FILE` | empty | Personas file. Empty uses `config/personas.local.toml` if it exists, otherwise `config/personas.toml`. |
| `WATCHDOG_ENABLED` | `true` | Turns the watchdog on or off. |
| `WATCHDOG_INTERVAL_S` | `60` | Seconds between checks (15 to 3600). |
| `DIGEST_HOUR` | `8` | Hour of the daily digest (0 to 23). |
| `OVERDUE_HOUR` | `17` | Hour of the overdue-tasks alert (0 to 23). |
| `PENDING_ACTION_TTL_MIN` | `10` | Minutes before a pending confirmation expires (1 to 60). |
| `REVIEW_ENABLED` | `true` | Turns the weekly review on or off. It also needs a Gemini key. |
| `REVIEW_WEEKDAY` | `6` | Weekday of the review (0 = Monday, 6 = Sunday). |
| `REVIEW_HOUR` | `19` | Hour of the review (0 to 23). |
| `REVIEW_MODEL` | empty | Model for the review. Empty uses `GEMINI_DEEP_MODEL`, then `GEMINI_MODEL`. |
| `REVIEW_MIN_EVENTS` | `5` | Minimum life logs plus completed tasks in the week. Below it the model is not called. |
| `RETENTION_DAYS` | `90` | Telemetry and closed alerts older than this are deleted once a day. `0` turns retention off. |
| `ASSISTANT_LLM_PROVIDER` | empty | `fake` uses the offline deterministic provider (tests and CI). |

`iniciar.sh` also reads `ASSISTANT_PYTHON`, a ready Python interpreter that skips `.venv`.

## Personas

`config/personas.toml` is the versioned default. It has one neutral persona,
`assistente`, and documents every field. To use your own personas without changing it,
create `config/personas.local.toml`, which Git ignores. The file that is found replaces
the default one (they are not merged), so keep every persona you want in it:

```toml
default = "assistente"

[[persona]]
id = "assistente"            # required: a-z, 0-9 and _, up to 40 characters
name = "Assistente"          # required: shown in the chat and the header

[[persona]]
id = "tia_marta"
name = "Tia Marta"
label = "Marta"                    # short label for the switch buttons
aliases = ["tia marta", "marta"]   # "Marta, adiciona café à lista"
avatar = "tia_marta"               # static/avatars/tia_marta.png|.webp|.jpg|.jpeg
initials = "TM"                    # shown when there is no image
style = "Fala de um jeito caloroso e paciente, com frases curtas."

[persona.voice]                    # synthetic voice (chat and floating window)
edge_voice = "pt-BR-FranciscaNeural"
edge_rate = "-5%"

[persona.reader]                   # optional: voice in the Reader tab
label = "Tia Marta"
voice_env = "FISH_TIA_MARTA_ID"    # .env variable that holds the 32-hex voice ID
```

The app looks for the file in this order:

1. the `PERSONAS_FILE` environment variable;
2. `PERSONAS_FILE` in `.env`;
3. `config/personas.local.toml`;
4. `config/personas.toml`.

The file is validated at startup. A format error stops the server, and the message names
the file and the field. `style` changes only the tone, never the rules, the data or the
tools. Avatars live in `static/avatars/`, which Git ignores.

Switch personas with the header picker, or in the chat ("chama a Marta", or a message
that starts with an alias). Only use Reader voices that you have the right to use.

## Tests

```bash
pip install -r requirements-dev.txt
python -m pytest                   # 322 tests, offline, no API key needed
python scripts/verify_e2e.py       # real Uvicorn server with the fake provider, including a restart
python scripts/verify_e2e.py --live-gemini   # same flow against the real Gemini API
ruff check .
```

CI (`.github/workflows/ci.yml`) runs `ruff check` and then pytest plus `verify_e2e.py`
on Ubuntu and Windows with Python 3.11 and 3.14. `ruff format --check` is not enforced
yet.

## Roadmap

See [ROADMAP.md](ROADMAP.md) for good first issues and bigger items. Release notes are
in [CHANGELOG.md](CHANGELOG.md), and the design is described in
[ARCHITECTURE.md](ARCHITECTURE.md) (in Portuguese).

## Privacy

Your data stays in a local SQLite file. Text leaves your machine only when you use a
feature that needs an external provider:

- **Google Gemini:** chat messages, recent history, tool results and, for the weekly
  review, the week's computed numbers, timeline and your saved rules.
- **Fish Audio:** the text you paste into the Reader, when you press **Gerar áudio**.
- **Microsoft, through edge-tts:** reply text, when you turn on voice or press **▶ Ouvir**.
- **Cloudflare:** all traffic between your phone and the PC, when you use the iPhone tunnel.

Each provider's own terms apply. Leave the keys empty, or don't use the feature, to keep
everything local.

## License and community

- License: [MIT](LICENSE)
- Contributing: [CONTRIBUTING.md](CONTRIBUTING.md)
- Code of conduct: [CODE_OF_CONDUCT.md](CODE_OF_CONDUCT.md)
- Security: [SECURITY.md](SECURITY.md). Report vulnerabilities privately, never in a public issue.

Maintainer: [@matheusreiserm](https://github.com/matheusreiserm)
