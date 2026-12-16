"""Integração com o Spotify (OAuth PKCE do spotipy, sem client secret).

Login uma única vez com `python scripts/conectar_spotify.py`; o token fica em
data/spotify/token.json e é renovado sozinho. O import do spotipy é adiado para dentro das
funções: sem o pacote ou sem login, as tools continuam registradas e respondem ok=False
explicando o que fazer.
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field

from app.config import Settings
from app.tools import ToolSpec

REDIRECT_URI = "http://127.0.0.1:8888/callback"
SCOPE = "user-modify-playback-state user-read-playback-state user-read-currently-playing"

MSG_SEM_CLIENT_ID = (
    "O Spotify ainda não foi configurado: preencha SPOTIFY_CLIENT_ID no .env "
    "e rode python scripts/conectar_spotify.py."
)
MSG_SEM_LOGIN = "O Spotify não está conectado: rode python scripts/conectar_spotify.py."
MSG_SEM_PREMIUM = "O Spotify só aceita controle remoto de reprodução em contas Premium."
MSG_SEM_APARELHO = "Não há aparelho do Spotify ativo: abra o Spotify no PC ou no celular."


class SpotifyError(Exception):
    """Falha já traduzida para o usuário (mensagem em pt-BR)."""


# --- Modelos de entrada ---
class SpotifyPlayInput(BaseModel):
    query: str | None = Field(
        default=None,
        description="O que tocar (nome da música, artista, álbum ou playlist). Vazio retoma a reprodução.",
    )
    kind: Literal["track", "playlist", "artist", "album"] = Field(
        default="track", description="Tipo do que buscar em `query`."
    )


class SpotifyNoArgsInput(BaseModel):
    """Tools sem parâmetros."""


class SpotifyVolumeInput(BaseModel):
    percent: int = Field(ge=0, le=100, description="Volume de 0 a 100.")


# --- Cliente ---
def _build_auth_manager(settings: Settings, *, open_browser: bool = False) -> Any:
    from spotipy.cache_handler import CacheFileHandler
    from spotipy.oauth2 import SpotifyPKCE

    token_path = settings.spotify_token_path
    token_path.parent.mkdir(parents=True, exist_ok=True)
    return SpotifyPKCE(
        client_id=settings.spotify_client_id,
        redirect_uri=REDIRECT_URI,
        scope=SCOPE,
        cache_handler=CacheFileHandler(cache_path=str(token_path)),
        open_browser=open_browser,
        requests_timeout=10,
    )


def _get_client(settings: Settings) -> Any:
    """Cliente spotipy autenticado; SpotifyError se faltar configuração ou login."""
    if not settings.spotify_client_id:
        raise SpotifyError(MSG_SEM_CLIENT_ID)
    if not settings.spotify_token_path.exists():
        raise SpotifyError(MSG_SEM_LOGIN)  # evita abrir o navegador dentro do servidor
    try:
        import spotipy
    except ImportError as exc:
        raise SpotifyError("O pacote spotipy não está instalado: pip install spotipy.") from exc
    auth = _build_auth_manager(settings)
    if auth.cache_handler.get_cached_token() is None:
        raise SpotifyError(MSG_SEM_LOGIN)
    return spotipy.Spotify(auth_manager=auth, requests_timeout=10, retries=1)


def connect(settings: Settings) -> str:
    """Faz o login interativo (navegador) e grava o token; devolve o nome do usuário."""
    import spotipy

    if not settings.spotify_client_id:
        raise SpotifyError(MSG_SEM_CLIENT_ID)
    auth = _build_auth_manager(settings, open_browser=True)
    auth.get_access_token()
    profile = spotipy.Spotify(auth_manager=auth).current_user() or {}
    return str(profile.get("display_name") or profile.get("id") or "usuário")


def _translate_error(exc: Exception) -> str:
    """Traduz erros do spotipy/rede em mensagens pt-BR (sem importar o spotipy)."""
    if isinstance(exc, SpotifyError):
        return str(exc)
    status = getattr(exc, "http_status", None)
    reason = str(getattr(exc, "reason", "") or "").upper()
    if reason == "NO_ACTIVE_DEVICE" or status == 404:
        return MSG_SEM_APARELHO
    if reason == "PREMIUM_REQUIRED":
        return MSG_SEM_PREMIUM
    if status == 401 or type(exc).__name__ == "SpotifyOauthError":
        return MSG_SEM_LOGIN
    if status == 403:
        return MSG_SEM_PREMIUM
    if status == 429:
        return "O Spotify pediu para esperar um pouco; tente de novo em instantes."
    if status:
        return f"O Spotify recusou o pedido (erro {status})."
    return "Não consegui falar com o Spotify agora (verifique a conexão)."


def _result(ok: bool, action: str, summary: str, data: dict[str, Any] | None = None) -> dict[str, Any]:
    return {
        "ok": ok,
        "action": action,
        "summary": summary,
        "data": data or {},
        "requires_confirmation": False,
    }


def _run(settings: Settings, action: str, fn: Any) -> dict[str, Any]:
    """Executa `fn(client)` devolvendo erros do Spotify como resultado ok=False."""
    try:
        return fn(_get_client(settings))
    except Exception as exc:
        return _result(False, action, _translate_error(exc))


def _artists(item: dict[str, Any]) -> str:
    return ", ".join(a.get("name", "") for a in item.get("artists") or [] if a.get("name"))


def _describe(item: dict[str, Any], kind: str) -> str:
    name = str(item.get("name") or "?")
    if kind in {"track", "album"} and _artists(item):
        return f"{name} — {_artists(item)}"
    return name


# --- Handlers ---
def _h_play(settings: Settings, args: SpotifyPlayInput) -> dict[str, Any]:
    def go(client: Any) -> dict[str, Any]:
        query = (args.query or "").strip()
        if not query:
            client.start_playback()
            return _result(True, "spotify_play", "Reprodução retomada no Spotify.")
        found = client.search(q=query, type=args.kind, limit=1)
        items = ((found or {}).get(f"{args.kind}s") or {}).get("items") or []
        item = next((i for i in items if i), None)
        if not item:
            return _result(False, "spotify_play", f"Não encontrei nada no Spotify para: {query}")
        if args.kind == "track":
            client.start_playback(uris=[item["uri"]])
        else:
            client.start_playback(context_uri=item["uri"])
        label = _describe(item, args.kind)
        return _result(
            True,
            "spotify_play",
            f"Tocando no Spotify: {label}",
            {"kind": args.kind, "name": item.get("name"), "uri": item["uri"]},
        )

    return _run(settings, "spotify_play", go)


def _simple(action: str, call: str, ok_text: str) -> Any:
    def handler(settings: Settings, args: SpotifyNoArgsInput) -> dict[str, Any]:
        def go(client: Any) -> dict[str, Any]:
            getattr(client, call)()
            return _result(True, action, ok_text)

        return _run(settings, action, go)

    return handler


def _h_now_playing(settings: Settings, args: SpotifyNoArgsInput) -> dict[str, Any]:
    def go(client: Any) -> dict[str, Any]:
        state = client.current_playback()
        item = (state or {}).get("item")
        if not state or not item:
            return _result(True, "spotify_now_playing", "Nada está tocando no Spotify agora.", {"playing": False})
        label = _describe(item, "track")  # episódios não têm artistas: sai só o nome
        playing = bool(state.get("is_playing"))
        device = (state.get("device") or {}).get("name", "")
        estado = "Tocando" if playing else "Em pausa"
        return _result(
            True,
            "spotify_now_playing",
            f"{estado}: {label}",
            {
                "playing": playing,
                "name": item.get("name"),
                "artists": _artists(item),
                "device": device,
                "volume_percent": (state.get("device") or {}).get("volume_percent"),
            },
        )

    return _run(settings, "spotify_now_playing", go)


def _h_volume(settings: Settings, args: SpotifyVolumeInput) -> dict[str, Any]:
    def go(client: Any) -> dict[str, Any]:
        client.volume(args.percent)
        return _result(True, "spotify_volume", f"Volume do Spotify em {args.percent}%.", {"percent": args.percent})

    return _run(settings, "spotify_volume", go)


TOOLS: list[ToolSpec] = [
    ToolSpec(
        name="spotify_play",
        description=(
            "Toca algo no Spotify (música, playlist, artista ou álbum buscado pelo nome). "
            "Sem `query`, retoma a reprodução pausada."
        ),
        input_model=SpotifyPlayInput,
        handler=_h_play,
    ),
    ToolSpec(
        name="spotify_pause",
        description="Pausa a reprodução do Spotify.",
        input_model=SpotifyNoArgsInput,
        handler=_simple("spotify_pause", "pause_playback", "Spotify pausado."),
    ),
    ToolSpec(
        name="spotify_next",
        description="Pula para a próxima faixa do Spotify.",
        input_model=SpotifyNoArgsInput,
        handler=_simple("spotify_next", "next_track", "Próxima faixa no Spotify."),
    ),
    ToolSpec(
        name="spotify_previous",
        description="Volta para a faixa anterior do Spotify.",
        input_model=SpotifyNoArgsInput,
        handler=_simple("spotify_previous", "previous_track", "Faixa anterior no Spotify."),
    ),
    ToolSpec(
        name="spotify_now_playing",
        description="Informa o que está tocando agora no Spotify.",
        input_model=SpotifyNoArgsInput,
        handler=_h_now_playing,
    ),
    ToolSpec(
        name="spotify_volume",
        description="Ajusta o volume do Spotify (0 a 100).",
        input_model=SpotifyVolumeInput,
        handler=_h_volume,
    ),
]
