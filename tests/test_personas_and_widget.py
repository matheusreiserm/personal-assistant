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


def test_fixture_personas_are_loaded() -> None:
    assert personas.REGISTRY.path.name == "personas.toml"
    assert personas.REGISTRY.path.parent.name == "fixtures"
    assert list(personas.PERSONAS) == ["assistente", "dona_ana"]
    assert personas.DEFAULT_PERSONA_ID == "assistente"
    assert personas.ALIAS_TO_PERSONA == {
        "assistente": "assistente",
        "dona ana": "dona_ana",
        "ana": "dona_ana",
    }
    ana = personas.PERSONAS["dona_ana"]
    assert (ana.label, ana.file_stem, ana.fallback_initials) == ("Ana", "dona_ana", "DO")
    assert ana.reader == personas.ReaderVoice(label="Dona Ana", voice_env="FISH_DONA_ANA_ID")
    neutral = personas.PERSONAS["assistente"]
    assert (neutral.label, neutral.file_stem, neutral.reader) == ("Assistente", "assistente", None)
    assert neutral.voice_preset == personas.DEFAULT_VOICE_PRESET


def test_avatar_resolution_formats_cache_bust_and_fallback(tmp_path: Path) -> None:
    empty_dir = tmp_path / "empty_avatars"
    empty_dir.mkdir()
    assert personas.resolve_avatar_url(personas.PERSONAS["assistente"], empty_dir) is None
    assert personas.resolve_avatar_url(personas.PERSONAS["dona_ana"], empty_dir) is None

    (empty_dir / "assistente.webp").write_bytes(b"webp")
    (empty_dir / "dona_ana.jpg").write_bytes(b"jpg")

    url_a = personas.resolve_avatar_url(personas.PERSONAS["assistente"], empty_dir)
    url_d = personas.resolve_avatar_url(personas.PERSONAS["dona_ana"], empty_dir)
    assert url_a is not None and url_a.startswith("/avatars/assistente.webp?v=")
    assert url_d is not None and url_d.startswith("/avatars/dona_ana.jpg?v=")


def test_persona_api_and_sqlite_persistence(test_settings: Settings) -> None:
    app1 = create_app(settings=test_settings, llm_provider=FakeLLMProvider())
    with TestClient(app1) as c1:
        res_get = c1.get("/api/personas")
        assert res_get.status_code == 200
        body = res_get.json()
        assert body["active_persona"]["id"] == "assistente"
        assert [(p["id"], p["label"], p["reader_label"]) for p in body["personas"]] == [
            ("assistente", "Assistente", None),
            ("dona_ana", "Ana", "Dona Ana"),
        ]

        res_put = c1.put("/api/personas/active", json={"persona_id": "dona_ana"})
        assert res_put.status_code == 200
        assert res_put.json()["active_persona"]["id"] == "dona_ana"
        assert res_put.json()["active_persona"]["name"] == "Dona Ana"

        assert c1.put("/api/personas/active", json={"persona_id": "ninguem"}).status_code == 400

    # Reinício mantém persona ativa no SQLite
    app2 = create_app(settings=test_settings, llm_provider=FakeLLMProvider())
    with TestClient(app2) as c2:
        res_get2 = c2.get("/api/personas")
        assert res_get2.status_code == 200
        assert res_get2.json()["active_persona"]["id"] == "dona_ana"


def test_deterministic_persona_switch_zero_llm_calls(test_settings: Settings) -> None:
    spy = SpyLLMProvider()
    app = create_app(settings=test_settings, llm_provider=spy)
    with TestClient(app) as c:
        for msg, expected_id in [
            ("chama a Dona Ana", "dona_ana"),
            ("troca pro Assistente", "assistente"),
            ("muda pra Ana", "dona_ana"),
            ("Assistente", "assistente"),
            ("Dona Ana!", "dona_ana"),
            ("oi, assistente", "assistente"),
        ]:
            res = c.post("/api/chat", json={"message": msg})
            assert res.status_code == 200
            body = res.json()
            assert body["persona"]["id"] == expected_id, msg
            assert body["actions"] == []
            assert body["agent_id"] == ""

    # Nenhuma chamada deve ter chegado ao provedor LLM
    assert spy.call_count == 0


def test_callout_prefix_stripped_and_tools_work_cleanly(test_settings: Settings) -> None:
    spy = SpyLLMProvider()
    app = create_app(settings=test_settings, llm_provider=spy)
    with TestClient(app) as c:
        # 1. Alias mais longo ("dona ana") sai inteiro do texto
        r1 = c.post("/api/chat", json={"message": "Dona Ana, adiciona café à lista de compras."})
        assert r1.status_code == 200
        assert r1.json()["persona"]["id"] == "dona_ana"
        assert r1.json()["actions"][0]["tool"] == "add_shopping_items"
        assert spy.received_messages[-1] == "adiciona café à lista de compras."
        items = [i["name"].lower() for i in c.get("/api/shopping").json()["items"]]
        assert items == ["café"]

        # 2. Alias curto da mesma persona
        r2 = c.post("/api/chat", json={"message": "Ana, o que tenho para fazer amanhã?"})
        assert r2.status_code == 200
        assert r2.json()["persona"]["id"] == "dona_ana"
        assert r2.json()["actions"][0]["tool"] == "get_daily_summary"
        assert spy.received_messages[-1] == "o que tenho para fazer amanhã?"

        # 3. Volta para a persona neutra pelo chamado
        r3 = c.post(
            "/api/chat",
            json={"message": "Assistente, guarda que a saída para a praia X é a saída 12."},
        )
        assert r3.status_code == 200
        assert r3.json()["persona"]["id"] == "assistente"
        assert r3.json()["actions"][0]["tool"] == "save_memory"
        assert spy.received_messages[-1] == "guarda que a saída para a praia X é a saída 12."
        mems = c.get("/api/memory?q=praia").json()["memories"]
        assert "assistente" not in mems[0]["fact"].lower()
        assert "12" in mems[0]["fact"]

        # 4. Menção no meio da frase NÃO troca a persona ativa
        r4 = c.post("/api/chat", json={"message": "Guarda que a Dona Ana e a Ana jogaram bem."})
        assert r4.status_code == 200
        assert r4.json()["persona"]["id"] == "assistente"


def _registry(tmp_path: Path, body: str) -> personas.PersonaRegistry:
    path = tmp_path / "personas.toml"
    path.write_text(body, encoding="utf-8")
    return personas.load_personas(path)


def test_longest_alias_wins_and_accents_are_ignored(tmp_path: Path) -> None:
    reg = _registry(
        tmp_path,
        """
[[persona]]
id = "ana"
name = "Ana"

[[persona]]
id = "ana_maria"
name = "Ana Maria"

[[persona]]
id = "jose"
name = "José"
""",
    )
    assert reg.alias_to_persona == {"ana": "ana", "ana maria": "ana_maria", "jose": "jose"}

    longer = personas.detect_persona_command("Ana Maria, liga o forno", registry=reg)
    assert (longer.switched_to, longer.cleaned_message) == ("ana_maria", "liga o forno")
    shorter = personas.detect_persona_command("Ana, liga o forno", registry=reg)
    assert (shorter.switched_to, shorter.cleaned_message) == ("ana", "liga o forno")
    # Alias sem acento casa com o nome acentuado; o resto mantém a grafia original
    accented = personas.detect_persona_command("José, anota o café", registry=reg)
    assert (accented.switched_to, accented.cleaned_message) == ("jose", "anota o café")
    spaced = personas.detect_persona_command("chama a   Ana   Maria", registry=reg)
    assert (spaced.switched_to, spaced.switch_only) == ("ana_maria", True)
    plain = personas.detect_persona_command("Anapolis fica longe?", registry=reg)
    assert plain.switched_to is None


def test_persona_without_aliases_only_switches_by_button(tmp_path: Path) -> None:
    reg = _registry(tmp_path, '[[persona]]\nid = "so_botao"\nname = "Só Botão"\naliases = []\n')
    assert reg.alias_to_persona == {}
    result = personas.detect_persona_command("Só Botão, oi", registry=reg)
    assert (result.switched_to, result.cleaned_message) == (None, "Só Botão, oi")


def test_avatar_http_serving_and_synthetic_voice_ssml(
    client: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Avatares reais ficam fora do Git; o teste usa PNGs temporários na mesma rota
    avatars = tmp_path / "static" / "avatars"
    avatars.mkdir(parents=True)
    for name in ("assistente.png", "dona_ana.png"):
        (avatars / name).write_bytes(b"\x89PNG\r\n\x1a\n")
    monkeypatch.setattr(app_main, "STATIC_DIR", tmp_path / "static")

    for path in (
        "/avatars/assistente.png",
        "/avatars/dona_ana.png",
        "/static/avatars/assistente.png",
        "/static/avatars/dona_ana.png",
    ):
        res = client.get(path)
        assert res.status_code == 200
        assert "image/png" in res.headers.get("content-type", "")

    ssml_a = voice.build_ssml("Teste <Assistente> & café!", "assistente")
    ssml_d = voice.build_ssml("Teste <Dona Ana> & arroz!", "dona_ana")
    root_a = ET.fromstring(ssml_a)
    root_d = ET.fromstring(ssml_d)
    assert root_a.tag.endswith("speak")
    assert root_d.tag.endswith("speak")
    assert ssml_a != ssml_d

    preset_a = personas.PERSONAS["assistente"].voice_preset
    preset_d = personas.PERSONAS["dona_ana"].voice_preset
    assert preset_a["edge_voice"] == "pt-BR-FranciscaNeural"
    assert preset_d["edge_voice"] == "pt-BR-FranciscaNeural"
    assert preset_a["edge_pitch"] != preset_d["edge_pitch"]
    assert preset_a["edge_rate"] != preset_d["edge_rate"]
    assert (preset_d["rate"], preset_d["sapi_rate"]) == (0.9, -1)


def test_tts_endpoint_returns_mpeg_and_validates(client: TestClient, monkeypatch: Any) -> None:
    monkeypatch.setattr(
        voice,
        "synthesize_neural_mp3",
        lambda text, persona_id="assistente": b"ID3FAKEAUDIO" + persona_id.encode("utf-8"),
    )
    res_ok = client.post("/api/tts", json={"text": "Olá!", "persona_id": "dona_ana"})
    assert res_ok.status_code == 200
    assert res_ok.headers.get("content-type", "").startswith("audio/mpeg")
    assert b"dona_ana" in res_ok.content

    res_empty = client.post("/api/tts", json={"text": ""})
    assert res_empty.status_code == 422
