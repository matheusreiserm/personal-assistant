"""Testes do Leitor (Fish Audio) com httpx.post simulado: nenhuma chamada de rede."""

from __future__ import annotations

import dataclasses
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from app import personas
from app.routes import reader

VOICE_ID = "0123456789abcdef0123456789abcdef"
PCM = b"\x01\x02" * 64


class FakeFish:
    """Substitui httpx.post e guarda o que o servidor enviaria ao Fish Audio."""

    def __init__(self, response: httpx.Response | Exception) -> None:
        self.response = response
        self.calls: list[dict[str, Any]] = []

    def __call__(self, url: str, **kwargs: Any) -> httpx.Response:
        self.calls.append({"url": url, **kwargs})
        if isinstance(self.response, Exception):
            raise self.response
        return self.response


@pytest.fixture()
def fish_env(monkeypatch: pytest.MonkeyPatch) -> pytest.MonkeyPatch:
    monkeypatch.setenv("FISH_API_KEY", "chave-fish-de-teste")
    monkeypatch.setenv("FISH_MODEL", "s2.1-pro-free")
    monkeypatch.setenv("FISH_DONA_ANA_ID", VOICE_ID)
    return monkeypatch


def _install(monkeypatch: pytest.MonkeyPatch, response: httpx.Response | Exception) -> FakeFish:
    fake = FakeFish(response)
    monkeypatch.setattr(reader.httpx, "post", fake)
    return fake


def _speech(client: TestClient, voice: str, fmt: str = "wav") -> httpx.Response:
    return client.post(
        "/api/reader/speech", json={"text": "Bom dia.", "voice": voice, "speed": 1.1, "format": fmt}
    )


@pytest.mark.parametrize("voice", ["dona_ana", "ana", "Dona Ana"])
def test_speech_by_persona_id_or_alias(client: TestClient, fish_env: pytest.MonkeyPatch, voice: str) -> None:
    fake = _install(fish_env, httpx.Response(200, content=PCM))

    res = _speech(client, voice)

    assert res.status_code == 200
    assert res.content == PCM
    assert res.headers["content-type"] == "application/octet-stream"
    [call] = fake.calls
    assert call["url"] == "https://api.fish.audio/v1/tts"
    assert call["json"]["reference_id"] == VOICE_ID
    assert call["json"]["prosody"] == {"speed": 1.1}
    assert call["headers"]["Authorization"] == "Bearer chave-fish-de-teste"


def test_voice_id_from_file_when_env_is_empty(
    client: TestClient, fish_env: pytest.MonkeyPatch
) -> None:
    ana = personas.PERSONAS["dona_ana"]
    assert ana.reader is not None
    with_id = dataclasses.replace(ana, reader=dataclasses.replace(ana.reader, voice_id="f" * 32))
    fish_env.setitem(personas.PERSONAS, "dona_ana", with_id)
    fish_env.setenv("FISH_DONA_ANA_ID", "")
    fake = _install(fish_env, httpx.Response(200, content=PCM))

    assert _speech(client, "dona_ana").status_code == 200
    assert fake.calls[0]["json"]["reference_id"] == "f" * 32


def test_missing_voice_id_names_the_variable(client: TestClient, fish_env: pytest.MonkeyPatch) -> None:
    fish_env.delenv("FISH_DONA_ANA_ID")
    fake = _install(fish_env, httpx.Response(200, content=PCM))

    res = _speech(client, "dona_ana")

    assert res.status_code == 400
    assert res.json()["detail"] == "Configure FISH_DONA_ANA_ID com o ID da voz no .env."
    assert fake.calls == []


@pytest.mark.parametrize("voice", ["assistente", "ninguem", "Dona"])
def test_persona_without_reader_or_unknown_is_rejected(
    client: TestClient, fish_env: pytest.MonkeyPatch, voice: str
) -> None:
    fake = _install(fish_env, httpx.Response(200, content=PCM))
    res = _speech(client, voice)
    assert res.status_code == 400
    assert res.json()["detail"] == "Essa voz não está configurada no Leitor."
    assert fake.calls == []


def test_missing_api_key_is_503(client: TestClient, fish_env: pytest.MonkeyPatch) -> None:
    fish_env.delenv("FISH_API_KEY")
    _install(fish_env, httpx.Response(200, content=PCM))
    assert _speech(client, "dona_ana").status_code == 503


def test_missing_api_key_wins_over_missing_voice_id(
    client: TestClient, fish_env: pytest.MonkeyPatch
) -> None:
    # Instalação nova (nada configurado): o aviso aponta a chave, o primeiro passo
    fish_env.delenv("FISH_API_KEY")
    fish_env.delenv("FISH_DONA_ANA_ID")
    fake = _install(fish_env, httpx.Response(200, content=PCM))

    res = _speech(client, "dona_ana")

    assert res.status_code == 503
    assert "FISH_API_KEY" in res.json()["detail"]
    assert fake.calls == []


def test_fish_errors_are_translated(client: TestClient, fish_env: pytest.MonkeyPatch) -> None:
    _install(fish_env, httpx.Response(401, content=b"{}"))
    res = _speech(client, "dona_ana")
    assert res.status_code == 401
    assert "FISH_API_KEY" in res.json()["detail"]

    _install(fish_env, httpx.ConnectError("sem rede"))
    res = _speech(client, "dona_ana")
    assert res.status_code == 502
    assert "conexão" in res.json()["detail"]

    _install(fish_env, httpx.Response(200, content=b"\x01"))  # PCM com tamanho ímpar
    assert _speech(client, "dona_ana").status_code == 502


def test_mp3_is_encoded_with_ffmpeg(client: TestClient, fish_env: pytest.MonkeyPatch) -> None:
    imageio_ffmpeg = pytest.importorskip("imageio_ffmpeg")
    fish_env.setattr(imageio_ffmpeg, "get_ffmpeg_exe", lambda: "ffmpeg-falso")
    runs: list[dict[str, Any]] = []

    def fake_run(cmd: list[str], **kwargs: Any) -> SimpleNamespace:
        runs.append({"cmd": cmd, **kwargs})
        return SimpleNamespace(stdout=b"MP3FALSO")

    fish_env.setattr(reader.subprocess, "run", fake_run)
    _install(fish_env, httpx.Response(200, content=PCM))

    res = _speech(client, "dona_ana", fmt="mp3")

    assert res.status_code == 200
    assert res.content == b"MP3FALSO"
    assert res.headers["content-type"] == "audio/mpeg"
    assert runs[0]["cmd"][0] == "ffmpeg-falso"
    assert runs[0]["input"] == PCM
