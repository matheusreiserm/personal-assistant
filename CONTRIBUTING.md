# Contributing

Thanks for your interest in personal-assistant, a small home assistant in
Brazilian Portuguese (FastAPI + SQLite + PWA). Read [ARCHITECTURE.md](ARCHITECTURE.md)
first to see how the pieces fit together.

By participating you agree to the [Code of Conduct](CODE_OF_CONDUCT.md).

## Requirements

- Python 3.11 or newer
- Git
- [uv](https://docs.astral.sh/uv/) (optional)

## Setting up

### Windows

Run `rodar.bat` or `iniciar.ps1`, which prepare the environment and start the app.
Or manually:

```powershell
python -m venv .venv
.venv\Scripts\Activate.ps1
pip install -r requirements-dev.txt
```

### macOS / Linux

```bash
./iniciar.sh local
```

Or manually:

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements-dev.txt
```

`requirements-dev.txt` installs `requirements.txt` plus `pytest` and `ruff`.

## Tests and lint

```bash
python -m pytest              # offline, no GEMINI_API_KEY needed
python scripts/verify_e2e.py  # end-to-end: fake provider, real uvicorn server
ruff check .
```

Ruff is configured in `pyproject.toml`. CI requires `ruff check .` to pass, plus pytest
and `verify_e2e.py` on Ubuntu and Windows with Python 3.11 and 3.14.

`ruff format --check .` is **not** required yet: the code has not been formatted in one
go, and about 29 files would change today. Don't reformat files you are not otherwise
touching, so that diffs stay readable. Adopting the formatter is tracked in
[ROADMAP.md](ROADMAP.md).

## Commits

Use [Conventional Commits](https://www.conventionalcommits.org/): `feat`, `fix`,
`docs`, `test`, `refactor`, `chore`. Messages may be in Portuguese or English,
for example `fix: lembrete não disparava após reinício`.

## Pull requests

1. Fork the repository and create a branch such as `feat/short-name`.
2. Make your change, with tests.
3. Make sure tests and lint are green.
4. Update the docs and `CHANGELOG.md` when behavior changes.
5. Open the PR and fill in the template.

## Never commit

- `.env` (secrets)
- `data/` (database and logs)
- `static/avatars/`
- `config/personas.local.toml`
- `tools/`

## Style

- Use type hints.
- User-facing messages are in Brazilian Portuguese (pt-BR).
- SQL is always parameterized; never build queries by string formatting.
- Every new model tool is typed with Pydantic, registered in `app/tools.py` and
  described in `ARCHITECTURE.md`.
- Every change comes with a test.

## Reporting

- Bugs and ideas: open an issue using the templates.
- Security problems: follow [SECURITY.md](SECURITY.md), never a public issue.
