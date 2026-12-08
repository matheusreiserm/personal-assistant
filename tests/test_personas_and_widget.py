"""Testes de personas, resolução de avatares, chamados, voz sintética e widget."""

from __future__ import annotations

import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app import main as app_main
from app import personas, voice
from app.config import Settings
from app.llm.base import ChatTurnResult, LLMProvider, TurnContext
from app.llm.fake import FakeLLMProvider
from app.main import create_app
from app.tools import ToolExecutor


class SpyLLMProvider(LLMProvider):
    """Espião que conta chamadas à IA e delega ao FakeLLMProvider."""

    def __init__(self) -> None:
        self.call_count = 0
        self.received_messages: list[str] = []
        self._delegate = FakeLLMProvider()

    def is_configured(self) -> bool:
        return True

    def respond(
        self,
        user_message: str,
        history: list[dict[str, Any]],
        executor: ToolExecutor,
        *,
        context: TurnContext | None = None,
    ) -> ChatTurnResult:
        self.call_count += 1
        self.received_messages.append(user_message)
        return self._delegate.respond(user_message, history, executor, context=context)


def test_avatar_resolution_formats_cache_bust_and_fallback(tmp_path: Path) -> None:
    empty_dir = tmp_path / "empty_avatars"
    empty_dir.mkdir()
    assert personas.resolve_avatar_url(personas.PERSONAS["zico_pelado"], empty_dir) is None
    assert personas.resolve_avatar_url(personas.PERSONAS["lule"], empty_dir) is None

    (empty_dir / "zico_pelado.webp").write_bytes(b"webp")
    (empty_dir / "painho.jpg").write_bytes(b"jpg")

    url_z = personas.resolve_avatar_url(personas.PERSONAS["zico_pelado"], empty_dir)
    url_l = personas.resolve_avatar_url(personas.PERSONAS["lule"], empty_dir)
    assert url_z is not None and url_z.startswith("/avatars/zico_pelado.webp?v=")
    assert url_l is not None and url_l.startswith("/avatars/painho.jpg?v=")


def test_persona_api_and_sqlite_persistence(test_settings: Settings) -> None:
    app1 = create_app(settings=test_settings, llm_provider=FakeLLMProvider())
    with TestClient(app1) as c1:
        res_get = c1.get("/api/personas")
        assert res_get.status_code == 200
        assert res_get.json()["active_persona"]["id"] == "zico_pelado"

        res_put = c1.put("/api/personas/active", json={"persona_id": "lule"})
        assert res_put.status_code == 200
        assert res_put.json()["active_persona"]["id"] == "lule"
        assert res_put.json()["active_persona"]["name"] == "Lule"

    # Reinício mantém persona ativa no SQLite
    app2 = create_app(settings=test_settings, llm_provider=FakeLLMProvider())
    with TestClient(app2) as c2:
        res_get2 = c2.get("/api/personas")
        assert res_get2.status_code == 200
        assert res_get2.json()["active_persona"]["id"] == "lule"


def test_deterministic_persona_switch_zero_llm_calls(test_settings: Settings) -> None:
    spy = SpyLLMProvider()
    app = create_app(settings=test_settings, llm_provider=spy)
    with TestClient(app) as c:
        for msg, expected_id in [
            ("chama o Painho", "lule"),
            ("troca pro Zico pelado", "zico_pelado"),
            ("muda pro Lule", "lule"),
            ("Zico", "zico_pelado"),
            ("Painho!", "lule"),
        ]:
            res = c.post("/api/chat", json={"message": msg})
            assert res.status_code == 200
            body = res.json()
            assert body["persona"]["id"] == expected_id
            assert body["actions"] == []

    # Nenhuma chamada deve ter chegado ao provedor LLM
    assert spy.call_count == 0


def test_callout_prefix_stripped_and_tools_work_cleanly(test_settings: Settings) -> None:
    spy = SpyLLMProvider()
    app = create_app(settings=test_settings, llm_provider=spy)
    with TestClient(app) as c:
        # 1. "Painho, adiciona café na lista de compras."
        r1 = c.post("/api/chat", json={"message": "Painho, adiciona café à lista de compras."})
        assert r1.status_code == 200
        assert r1.json()["persona"]["id"] == "lule"
        assert r1.json()["actions"][0]["tool"] == "add_shopping_items"
        assert spy.received_messages[-1] == "adiciona café à lista de compras."
        items = [i["name"].lower() for i in c.get("/api/shopping").json()["items"]]
        assert items == ["café"]

        # 2. "Lule, o que tenho para fazer amanhã?"
        r2 = c.post("/api/chat", json={"message": "Lule, o que tenho para fazer amanhã?"})
        assert r2.status_code == 200
        assert r2.json()["persona"]["id"] == "lule"
        assert r2.json()["actions"][0]["tool"] == "get_daily_summary"
        assert spy.received_messages[-1] == "o que tenho para fazer amanhã?"

        # 3. "Zico pelado, guarda que a saída para a praia X é a saída 12."
        r3 = c.post(
            "/api/chat",
            json={"message": "Zico pelado, guarda que a saída para a praia X é a saída 12."},
        )
        assert r3.status_code == 200
        assert r3.json()["persona"]["id"] == "zico_pelado"
        assert r3.json()["actions"][0]["tool"] == "save_memory"
        assert spy.received_messages[-1] == "guarda que a saída para a praia X é a saída 12."
        mems = c.get("/api/memory?q=praia").json()["memories"]
        assert "zico" not in mems[0]["fact"].lower()
        assert "12" in mems[0]["fact"]

        # 4. Menção no meio da frase NÃO troca a persona ativa
        r4 = c.post("/api/chat", json={"message": "Guarda que o Lula e o Zico jogaram bem."})
        assert r4.status_code == 200
        assert r4.json()["persona"]["id"] == "zico_pelado"


def test_avatar_http_serving_and_synthetic_voice_ssml(
    client: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Avatares reais ficam fora do Git; o teste usa PNGs temporários na mesma rota
    avatars = tmp_path / "static" / "avatars"
    avatars.mkdir(parents=True)
    for name in ("zico_pelado.png", "painho.png"):
        (avatars / name).write_bytes(b"\x89PNG\r\n\x1a\n")
    monkeypatch.setattr(app_main, "STATIC_DIR", tmp_path / "static")

    for path in (
        "/avatars/zico_pelado.png",
        "/avatars/painho.png",
        "/static/avatars/zico_pelado.png",
        "/static/avatars/painho.png",
    ):
        res = client.get(path)
        assert res.status_code == 200
        assert "image/png" in res.headers.get("content-type", "")

    ssml_z = voice.build_ssml("Teste <Zico> & café!", "zico_pelado")
    ssml_l = voice.build_ssml("Teste <Painho> & arroz!", "lule")
    root_z = ET.fromstring(ssml_z)
    root_l = ET.fromstring(ssml_l)
    assert root_z.tag.endswith("speak")
    assert root_l.tag.endswith("speak")
    assert ssml_z != ssml_l

    preset_z = personas.PERSONAS["zico_pelado"].voice_preset
    preset_l = personas.PERSONAS["lule"].voice_preset
    assert preset_z["edge_voice"] == "pt-BR-AntonioNeural"
    assert preset_l["edge_voice"] == "pt-BR-AntonioNeural"
    assert preset_z["edge_pitch"] != preset_l["edge_pitch"]
    assert preset_z["edge_rate"] != preset_l["edge_rate"]


def test_tts_endpoint_returns_mpeg_and_validates(client: TestClient, monkeypatch: Any) -> None:
    monkeypatch.setattr(
        voice,
        "synthesize_neural_mp3",
        lambda text, persona_id="zico_pelado": b"ID3FAKEAUDIO" + persona_id.encode("utf-8"),
    )
    res_ok = client.post("/api/tts", json={"text": "Olá!", "persona_id": "lule"})
    assert res_ok.status_code == 200
    assert res_ok.headers.get("content-type", "").startswith("audio/mpeg")
    assert b"lule" in res_ok.content

    res_empty = client.post("/api/tts", json={"text": ""})
    assert res_empty.status_code == 422
