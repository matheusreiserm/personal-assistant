"""Validação dos 8 comandos obrigatórios de aceitação e persistência pós-restart."""

from __future__ import annotations

from datetime import timedelta

from fastapi.testclient import TestClient

from app import services
from app.config import Settings
from app.llm.fake import FakeLLMProvider
from app.main import create_app


ACCEPTANCE_COMMANDS = [
    "Adiciona café e leite à lista de compras.",
    "O que preciso comprar?",
    "Registra que tenho dois pacotes de arroz no armário.",
    "Tenho arroz no armário?",
    "Me lembra amanhã às oito de tirar o frango do freezer.",
    "O que tenho para fazer amanhã?",
    "Guarda que a saída para a praia X é a saída 12.",
    "Qual era a saída que eu te falei?",
]


def test_all_8_mandatory_acceptance_commands_and_persistence(test_settings: Settings) -> None:
    app1 = create_app(settings=test_settings, llm_provider=FakeLLMProvider())
    with TestClient(app1) as c1:
        responses = []
        for cmd in ACCEPTANCE_COMMANDS:
            r = c1.post("/api/chat", json={"message": cmd})
            assert r.status_code == 200
            responses.append(r.json())

        assert "café" in responses[1]["reply"].lower()
        assert "leite" in responses[1]["reply"].lower()
        assert "2" in responses[3]["reply"] and "arroz" in responses[3]["reply"].lower()
        assert "tirar o frango do freezer" in responses[5]["reply"].lower()
        assert "12" in responses[7]["reply"]

    # Novo processo/app com o mesmo SQLite
    app2 = create_app(settings=test_settings, llm_provider=FakeLLMProvider())
    with TestClient(app2) as c2:
        shopping = [i["name"].lower() for i in c2.get("/api/shopping").json()["items"]]
        assert "café" in shopping and "leite" in shopping

        inv = c2.get("/api/inventory?location=armario").json()["items"]
        assert len(inv) == 1
        assert inv[0]["name"].lower() == "arroz"
        assert inv[0]["quantity"] == 2
        assert inv[0]["unit"] == "pacotes"

        tomorrow_iso = (services.now_sp() + timedelta(days=1)).date().isoformat()
        rems = c2.get("/api/reminders").json()["reminders"]
        assert any(
            "frango do freezer" in r["message"].lower()
            and r["remind_at"].startswith(f"{tomorrow_iso}T08:00:00-03:00")
            for r in rems
        )

        mems = c2.get("/api/memory?q=saída").json()["memories"]
        assert any("12" in m["fact"] for m in mems)
