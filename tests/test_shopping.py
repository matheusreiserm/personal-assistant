"""Testes da Fatia Vertical 1: Saúde, Lista de Compras, Chat e Persistência."""

from __future__ import annotations

from fastapi.testclient import TestClient

from app.config import Settings
from app.llm.fake import FakeLLMProvider
from app.llm.gemini import GeminiProvider
from app.main import create_app


def test_shopping_rest_crud_local(client: TestClient) -> None:
    res = client.post("/api/shopping", json={"name": "Pão integral", "quantity": "2"})
    assert res.status_code == 201
    item_id = res.json()["item"]["id"]

    res_list = client.get("/api/shopping")
    assert res_list.status_code == 200
    items = res_list.json()["items"]
    assert len(items) == 1
    assert items[0]["name"] == "Pão integral"
    assert items[0]["checked"] is False

    res_patch = client.patch(f"/api/shopping/{item_id}", json={"checked": True})
    assert res_patch.status_code == 200
    assert res_patch.json()["item"]["checked"] is True

    res_del = client.delete(f"/api/shopping/{item_id}")
    assert res_del.status_code == 200
    assert client.get("/api/shopping").json()["items"] == []


def test_shopping_chat_e2e_and_restart_persistence(test_settings: Settings) -> None:
    app1 = create_app(settings=test_settings, llm_provider=FakeLLMProvider())
    with TestClient(app1) as c1:
        r1 = c1.post("/api/chat", json={"message": "Adiciona café e leite à lista de compras."})
        assert r1.status_code == 200
        body1 = r1.json()
        assert body1["actions"][0]["tool"] == "add_shopping_items"
        assert body1["actions"][0]["ok"] is True

        r2 = c1.post("/api/chat", json={"message": "O que preciso comprar?"})
        assert r2.status_code == 200
        reply2 = r2.json()["reply"].lower()
        assert "café" in reply2
        assert "leite" in reply2

    # Reinicia a aplicação apontando para o mesmo SQLite
    app2 = create_app(settings=test_settings, llm_provider=FakeLLMProvider())
    with TestClient(app2) as c2:
        items = c2.get("/api/shopping").json()["items"]
        names = [i["name"].lower() for i in items]
        assert "café" in names
        assert "leite" in names

        history = c2.get("/api/chat").json()["messages"]
        assert len(history) == 4


def test_missing_gemini_key_graceful_guidance(test_settings: Settings) -> None:
    app = create_app(settings=test_settings, llm_provider=GeminiProvider(test_settings))
    with TestClient(app) as c:
        health = c.get("/api/health").json()
        assert health["status"] == "ok"
        assert health["gemini_configured"] is False

        # Aba local continua funcionando normalmente
        add_res = c.post("/api/shopping", json={"name": "Arroz", "quantity": "1"})
        assert add_res.status_code == 201

        # Chat orienta como colar a chave no .env sem quebrar
        chat_res = c.post("/api/chat", json={"message": "Oi"})
        assert chat_res.status_code == 200
        data = chat_res.json()
        assert data["configured"] is False
        assert "GEMINI_API_KEY" in data["reply"]
        assert ".env" in data["reply"]
