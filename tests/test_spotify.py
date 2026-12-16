"""Integração Spotify com cliente falso (sem rede e sem spotipy real)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from app.config import Settings
from app.integrations import spotify
from app.tools import ToolExecutor


class FakeSpotifyException(Exception):
    """Imita spotipy.SpotifyException (http_status e reason)."""

    def __init__(self, http_status: int, reason: str = ""):
        super().__init__(f"{http_status} {reason}")
        self.http_status = http_status
        self.reason = reason


class FakeClient:
    def __init__(self, *, fail: Exception | None = None, playback: dict[str, Any] | None = None):
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.fail = fail
        self.playback = playback

    def _go(self, name: str, **kwargs: Any) -> None:
        self.calls.append((name, kwargs))
        if self.fail:
            raise self.fail

    def search(self, q: str, type: str, limit: int = 1) -> dict[str, Any]:  # noqa: A002
        self.calls.append(("search", {"q": q, "type": type}))
        if q == "inexistente":
            return {f"{type}s": {"items": []}}
        item = {"name": "Alvo", "uri": f"spotify:{type}:1", "artists": [{"name": "Artista"}]}
        return {f"{type}s": {"items": [item]}}

    def start_playback(self, **kwargs: Any) -> None:
        self._go("start_playback", **kwargs)

    def pause_playback(self) -> None:
        self._go("pause_playback")

    def next_track(self) -> None:
        self._go("next_track")

    def previous_track(self) -> None:
        self._go("previous_track")

    def volume(self, percent: int) -> None:
        self._go("volume", percent=percent)

    def current_playback(self) -> dict[str, Any] | None:
        return self.playback


@pytest.fixture()
def settings(tmp_path: Path) -> Settings:
    return Settings(db_path=tmp_path / "a.db", spotify_client_id="cid")


@pytest.fixture()
def use_client(monkeypatch: pytest.MonkeyPatch):
    def _install(client: FakeClient) -> FakeClient:
        monkeypatch.setattr(spotify, "_get_client", lambda _settings: client)
        return client

    return _install


def test_tools_registered(settings: Settings) -> None:
    names = {s.name for s in ToolExecutor(settings).list_specs()}
    assert {
        "spotify_play", "spotify_pause", "spotify_next",
        "spotify_previous", "spotify_now_playing", "spotify_volume",
    } <= names


def test_play_track_by_default(settings: Settings, use_client) -> None:
    client = use_client(FakeClient())
    out = ToolExecutor(settings).execute("spotify_play", {"query": "Garota de Ipanema"})
    assert out["ok"] and "Alvo — Artista" in out["summary"]
    assert ("start_playback", {"uris": ["spotify:track:1"]}) in client.calls


def test_play_playlist_uses_context_uri(settings: Settings, use_client) -> None:
    client = use_client(FakeClient())
    out = ToolExecutor(settings).execute("spotify_play", {"query": "foco", "kind": "playlist"})
    assert out["ok"]
    assert ("start_playback", {"context_uri": "spotify:playlist:1"}) in client.calls


def test_play_without_query_resumes(settings: Settings, use_client) -> None:
    client = use_client(FakeClient())
    out = ToolExecutor(settings).execute("spotify_play", {})
    assert out["ok"]
    assert client.calls == [("start_playback", {})]


def test_play_not_found(settings: Settings, use_client) -> None:
    use_client(FakeClient())
    out = ToolExecutor(settings).execute("spotify_play", {"query": "inexistente"})
    assert not out["ok"] and "Não encontrei" in out["summary"]


def test_play_invalid_kind(settings: Settings, use_client) -> None:
    use_client(FakeClient())
    out = ToolExecutor(settings).execute("spotify_play", {"query": "x", "kind": "podcast"})
    assert not out["ok"] and "inválidos" in out["summary"]


@pytest.mark.parametrize(
    ("tool", "call"),
    [("spotify_pause", "pause_playback"), ("spotify_next", "next_track"),
     ("spotify_previous", "previous_track")],
)
def test_simple_controls(settings: Settings, use_client, tool: str, call: str) -> None:
    client = use_client(FakeClient())
    assert ToolExecutor(settings).execute(tool, {})["ok"]
    assert client.calls == [(call, {})]


def test_volume_and_bounds(settings: Settings, use_client) -> None:
    client = use_client(FakeClient())
    executor = ToolExecutor(settings)
    assert executor.execute("spotify_volume", {"percent": 40})["ok"]
    assert client.calls == [("volume", {"percent": 40})]
    assert not executor.execute("spotify_volume", {"percent": 150})["ok"]


def test_now_playing(settings: Settings, use_client) -> None:
    use_client(FakeClient(playback={
        "is_playing": True,
        "item": {"name": "Música", "artists": [{"name": "Banda"}]},
        "device": {"name": "PC", "volume_percent": 55},
    }))
    out = ToolExecutor(settings).execute("spotify_now_playing", {})
    assert out["ok"] and out["summary"] == "Tocando: Música — Banda"
    assert out["data"]["device"] == "PC"


def test_now_playing_nothing(settings: Settings, use_client) -> None:
    use_client(FakeClient(playback=None))
    out = ToolExecutor(settings).execute("spotify_now_playing", {})
    assert out["ok"] and "Nada está tocando" in out["summary"]


@pytest.mark.parametrize(
    ("error", "trecho"),
    [
        (FakeSpotifyException(404, "NO_ACTIVE_DEVICE"), "abra o Spotify no PC ou no celular"),
        (FakeSpotifyException(403, "PREMIUM_REQUIRED"), "Premium"),
        (FakeSpotifyException(401), "conectar_spotify.py"),
        (FakeSpotifyException(429), "esperar"),
        (ConnectionError("rede"), "conexão"),
    ],
)
def test_errors_translated(settings: Settings, use_client, error: Exception, trecho: str) -> None:
    use_client(FakeClient(fail=error))
    out = ToolExecutor(settings).execute("spotify_pause", {})
    assert not out["ok"] and trecho in out["summary"]


def test_without_client_id(tmp_path: Path) -> None:
    out = ToolExecutor(Settings(db_path=tmp_path / "a.db")).execute("spotify_pause", {})
    assert not out["ok"] and "SPOTIFY_CLIENT_ID" in out["summary"]


def test_without_login(settings: Settings) -> None:
    out = ToolExecutor(settings).execute("spotify_pause", {})
    assert not out["ok"] and "python scripts/conectar_spotify.py" in out["summary"]


def test_token_path_next_to_db(settings: Settings) -> None:
    assert settings.spotify_token_path == settings.db_path.parent / "spotify" / "token.json"
