"""Testes da Fatia Vertical 2: Tarefas, Lembretes (America/Sao_Paulo) e Resumo Diário."""

from __future__ import annotations

from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from fastapi.testclient import TestClient

from app import services


def test_parse_pt_remind_at_sao_paulo() -> None:
    tz = ZoneInfo("America/Sao_Paulo")
    base = datetime(2026, 11, 30, 12, 0, tzinfo=tz)
    iso = services.parse_pt_remind_at("amanhã às oito", base_now=base, tz=tz)
    assert iso == "2026-12-01T08:00:00-03:00"


def test_tasks_rest_crud_and_today_summary(client: TestClient) -> None:
    r_create = client.post("/api/tasks", json={"title": "Pagar conta de luz", "due_date": "hoje"})
    assert r_create.status_code == 201
    task_id = r_create.json()["task"]["id"]

    r_tom = client.post("/api/tasks", json={"title": "Levar pacote ao correio", "due_date": "amanhã"})
    assert r_tom.status_code == 201

    summary = client.get("/api/today").json()
    assert summary["timezone"] == "America/Sao_Paulo"
    assert any(t["title"] == "Pagar conta de luz" for t in summary["today"]["tasks"])
    assert any(t["title"] == "Levar pacote ao correio" for t in summary["tomorrow"]["tasks"])

    r_done = client.patch(f"/api/tasks/{task_id}", json={"status": "done"})
    assert r_done.status_code == 200
    assert r_done.json()["task"]["status"] == "done"

    r_del = client.delete(f"/api/tasks/{task_id}")
    assert r_del.status_code == 200


def test_reminder_and_tomorrow_summary_via_chat(client: TestClient) -> None:
    r1 = client.post(
        "/api/chat",
        json={"message": "Me lembra amanhã às oito de tirar o frango do freezer."},
    )
    assert r1.status_code == 200
    body1 = r1.json()
    assert body1["actions"][0]["tool"] == "create_reminder"
    assert body1["actions"][0]["ok"] is True

    tomorrow_iso = (services.now_sp() + timedelta(days=1)).date().isoformat()
    rem = body1["actions"][0]["data"]["reminder"]
    assert rem["remind_at"].startswith(f"{tomorrow_iso}T08:00:00-03:00")

    r2 = client.post("/api/chat", json={"message": "O que tenho para fazer amanhã?"})
    assert r2.status_code == 200
    reply2 = r2.json()["reply"].lower()
    assert "tirar o frango do freezer" in reply2
    assert "08:00" in reply2
