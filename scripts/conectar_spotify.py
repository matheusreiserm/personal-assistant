"""Login único no Spotify (OAuth PKCE): abre o navegador e grava data/spotify/token.json."""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.config import Settings  # noqa: E402
from app.integrations import spotify  # noqa: E402


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    settings = Settings.from_env()
    try:
        nome = spotify.connect(settings)
    except spotify.SpotifyError as exc:
        print(exc)
        return 1
    except Exception as exc:
        print(f"Não consegui concluir o login no Spotify: {exc}")
        return 1
    print(f"Spotify conectado como {nome}. Token em {settings.spotify_token_path}.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
