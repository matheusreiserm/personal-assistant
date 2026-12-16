"""Testes da F2: confirmação de ações decidida pelo servidor (pending_actions)."""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient

from app import services, watchdog
from app.agents import confirmations
from app.config import Settings
from app.db import db_session, init_db
from app.llm.base import ChatTurnResult, LLMProvider, ToolActionRecord, TurnContext
from app.main import create_app
from app.tools import ToolExecutor

SP = ZoneInfo("America/Sao_Paulo")
CLEAR_LABEL = "remover 2 item(ns) da lista de compras"
Step = ChatTurnResult | Callable[[ToolExecutor], ChatTurnResult]


class ScriptedProvider(LLMProvider):
    """Devolve resultados prontos, em ordem; um passo a mais do que o previsto quebra o teste."""

    def __init__(self, steps: list[Step]) -> None:
        self.steps = list(steps)
        self.messages: list[str] = []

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
        self.messages.append(user_message)
        step = self.steps.pop(0)
        return step(executor) if callable(step) else step


def clear_step(confirmed: bool = True) -> Step:
    """O "modelo" pede para limpar a lista e tenta confirmar sozinho (confirmed=True)."""

    def step(executor: ToolExecutor) -> ChatTurnResult:
        out = executor.execute("clear_shopping_list", {"only_checked": False, "confirmed": confirmed})
        record = ToolActionRecord(
            tool="clear_shopping_list",
            ok=bool(out["ok"]),
            summary=out["summary"],
            data=out["data"],
            requires_confirmation=bool(out["requires_confirmation"]),
        )
        return ChatTurnResult(reply="Confirma a limpeza?", actions=[record])

    return step


@pytest.fixture()
def settings(test_settings: Settings) -> Settings:
    init_db(test_settings.db_path)
    return test_settings


def _seed(c: TestClient) -> None:
    c.post("/api/shopping", json={"name": "Café", "quantity": "1"})
    c.post("/api/shopping", json={"name": "Leite", "quantity": "1"})


def _items(c: TestClient) -> int:
    return len(c.get("/api/shopping").json()["items"])


def _ask_clear(c: TestClient) -> dict[str, Any]:
    body = c.post("/api/chat", json={"message": "limpa a lista de compras"}).json()
    assert body["pending_action"] is not None
    return body["pending_action"]


def _expire(settings: Settings, action_id: int) -> None:
    with db_session(settings.db_path) as conn:
        conn.execute(
            "UPDATE pending_actions SET expires_at = '2000-01-01T00:00:00-03:00' WHERE id = ?",
            (action_id,),
        )


# --- O modelo não confirma sozinho ---
def test_model_confirmed_true_is_ignored_and_becomes_pending(settings: Settings) -> None:
    with TestClient(create_app(settings=settings, llm_provider=ScriptedProvider([clear_step()]))) as c:
        _seed(c)
        pending = _ask_clear(c)
        assert _items(c) == 2
        assert (pending["status"], pending["tool"], pending["summary"]) == (
            "pending", "clear_shopping_list", CLEAR_LABEL
        )
        ttl = datetime.fromisoformat(pending["expires_at"]) - services.now_sp(SP)
        assert 590 <= ttl.total_seconds() <= 600
        assert c.get("/api/chat").json()["pending_action"]["id"] == pending["id"]

        stored = services.get_pending_action(settings.db_path, pending["id"])
        assert stored["args"] == {"only_checked": False, "confirmed": True}
        assert stored["run_id"] == c.get("/api/runs").json()["runs"][0]["id"]


def test_fake_provider_one_shot_confirm_is_blocked(client: TestClient) -> None:
    _seed(client)
    body = client.post("/api/chat", json={"message": "confirmo limpar compras"}).json()
    assert _items(client) == 2
    assert body["pending_action"]["summary"] == CLEAR_LABEL


def test_empty_list_needs_no_confirmation(settings: Settings) -> None:
    out = ToolExecutor(settings).execute("clear_shopping_list", {"only_checked": False})
    assert out["ok"] is True and out["requires_confirmation"] is False
    assert services.get_active_pending_action(settings.db_path, tz=SP) is None


# --- Confirmação e recusa por mensagem ---
def test_short_confirmation_executes_without_calling_model(settings: Settings) -> None:
    provider = ScriptedProvider([clear_step()])  # um passo só: chamar o modelo de novo quebraria
    with TestClient(create_app(settings=settings, llm_provider=provider)) as c:
        _seed(c)
        pending = _ask_clear(c)
        body = c.post("/api/chat", json={"message": "Sim!"}).json()
        runs = c.get("/api/runs").json()["runs"]
        assert _items(c) == 0

    assert body["reply"] == "Feito: 2 item(ns) removido(s) da lista de compras."
    assert [(a["tool"], a["ok"]) for a in body["actions"]] == [("clear_shopping_list", True)]
    assert body["pending_action"] is None
    assert provider.messages == ["limpa a lista de compras"]
    stored = services.get_pending_action(settings.db_path, pending["id"])
    assert (stored["status"], stored["resolution"]) == ("confirmed", "mensagem")
    assert stored["result_summary"] == "2 item(ns) removido(s) da lista de compras."
    assert runs[0]["route_reason"] == "confirmação (mensagem)"
    assert [(t["tool"], t["ok"]) for t in runs[0]["tool_calls"]] == [("clear_shopping_list", True)]


def test_confirmation_with_persona_prefix(settings: Settings) -> None:
    with TestClient(create_app(settings=settings, llm_provider=ScriptedProvider([clear_step()]))) as c:
        _seed(c)
        _ask_clear(c)
        body = c.post("/api/chat", json={"message": "Dona Ana, pode limpar"}).json()
        assert _items(c) == 0
    assert body["persona"]["id"] == "dona_ana"
    assert body["reply"].startswith("Feito:")


def test_refusal_cancels_without_calling_model(settings: Settings) -> None:
    provider = ScriptedProvider([clear_step()])
    with TestClient(create_app(settings=settings, llm_provider=provider)) as c:
        _seed(c)
        pending = _ask_clear(c)
        body = c.post("/api/chat", json={"message": "não"}).json()
        assert _items(c) == 2
    assert body["reply"] == f"Ok, não vou {CLEAR_LABEL}."
    assert len(provider.messages) == 1
    stored = services.get_pending_action(settings.db_path, pending["id"])
    assert (stored["status"], stored["resolution"]) == ("cancelled", "recusa")


def test_other_message_cancels_pending_and_goes_to_model(settings: Settings) -> None:
    provider = ScriptedProvider(
        [clear_step(), ChatTurnResult(reply="Arroz anotado."), ChatTurnResult(reply="Sim o quê?")]
    )
    with TestClient(create_app(settings=settings, llm_provider=provider)) as c:
        _seed(c)
        pending = _ask_clear(c)
        assert c.post("/api/chat", json={"message": "adiciona arroz"}).json()["reply"] == "Arroz anotado."
        stored = services.get_pending_action(settings.db_path, pending["id"])
        assert (stored["status"], stored["resolution"]) == ("cancelled", "nova mensagem")

        # Um "sim" tardio não ressuscita a ação cancelada: vai para o modelo
        assert c.post("/api/chat", json={"message": "sim"}).json()["reply"] == "Sim o quê?"
        assert _items(c) == 2


def test_expired_pending_is_not_executed_by_a_late_yes(settings: Settings) -> None:
    provider = ScriptedProvider([clear_step(), ChatTurnResult(reply="Do que você está falando?")])
    with TestClient(create_app(settings=settings, llm_provider=provider)) as c:
        _seed(c)
        pending = _ask_clear(c)
        _expire(settings, pending["id"])
        assert c.post("/api/chat", json={"message": "sim"}).json()["reply"] == "Do que você está falando?"
        assert _items(c) == 2
    stored = services.get_pending_action(settings.db_path, pending["id"])
    assert (stored["status"], stored["resolution"]) == ("expired", "prazo")


# --- Botões Confirmar / Cancelar ---
def test_confirm_endpoint_runs_once(settings: Settings) -> None:
    with TestClient(create_app(settings=settings, llm_provider=ScriptedProvider([clear_step()]))) as c:
        _seed(c)
        pending = _ask_clear(c)
        r = c.post(f"/api/pending-actions/{pending['id']}/confirm")
        assert r.status_code == 200
        assert r.json()["reply"] == "Feito: 2 item(ns) removido(s) da lista de compras."
        assert r.json()["pending_action"]["status"] == "confirmed"
        assert _items(c) == 0

        again = c.post(f"/api/pending-actions/{pending['id']}/confirm")
        assert again.status_code == 409 and "já foi resolvida" in again.json()["detail"]
        assert c.post(f"/api/pending-actions/{pending['id']}/cancel").status_code == 409
        assert c.post("/api/pending-actions/999/confirm").status_code == 404
        last = c.get("/api/chat").json()["messages"][-1]
        assert (last["role"], last["content"]) == ("assistant", r.json()["reply"])


def test_cancel_endpoint_and_expired_confirm(settings: Settings) -> None:
    provider = ScriptedProvider([clear_step(), clear_step()])
    with TestClient(create_app(settings=settings, llm_provider=provider)) as c:
        _seed(c)
        first = _ask_clear(c)
        r = c.post(f"/api/pending-actions/{first['id']}/cancel")
        assert r.status_code == 200 and r.json()["reply"] == f"Ok, não vou {CLEAR_LABEL}."
        assert _items(c) == 2

        second = _ask_clear(c)
        _expire(settings, second["id"])
        late = c.post(f"/api/pending-actions/{second['id']}/confirm")
        assert late.status_code == 409 and "expirou" in late.json()["detail"]
        assert _items(c) == 2
    assert services.get_pending_action(settings.db_path, second["id"])["status"] == "expired"


# --- Regras de negócio ---
def test_new_pending_replaces_previous(settings: Settings) -> None:
    db = settings.db_path
    a = services.create_pending_action(db, "clear_shopping_list", {}, "ação A", ttl_s=600, tz=SP)
    b = services.create_pending_action(db, "clear_shopping_list", {}, "ação B", ttl_s=600, tz=SP)
    replaced = services.get_pending_action(db, a["id"])
    assert (replaced["status"], replaced["resolution"]) == ("cancelled", "substituída")
    assert services.get_active_pending_action(db, tz=SP)["id"] == b["id"]


def test_watchdog_tick_expires_pending_actions(settings: Settings) -> None:
    created_at = datetime(2026, 12, 1, 8, 0, tzinfo=SP)
    pending = services.create_pending_action(
        settings.db_path, "clear_shopping_list", {}, "ação", ttl_s=600, tz=SP, now=created_at
    )
    watchdog.tick(settings, created_at + timedelta(minutes=9, seconds=59))
    assert services.get_pending_action(settings.db_path, pending["id"])["status"] == "pending"
    watchdog.tick(settings, created_at + timedelta(minutes=10))
    assert services.get_pending_action(settings.db_path, pending["id"])["status"] == "expired"


@pytest.mark.parametrize(
    ("text", "confirm", "refuse"),
    [
        ("sim", True, False),
        ("Sim!", True, False),
        ("confirmo limpar compras", True, False),
        ("pode sim", True, False),
        ("ok", True, False),
        ("sim, mas antes adiciona arroz", False, False),
        ("pode deixar", False, False),
        ("simples assim", False, False),
        ("não", False, True),
        ("Não, cancela", False, True),
        ("deixa pra lá", False, True),
        ("adiciona arroz", False, False),
        ("", False, False),
    ],
)
def test_confirmation_and_refusal_matching(text: str, confirm: bool, refuse: bool) -> None:
    assert confirmations.is_confirmation(text) is confirm
    assert confirmations.is_refusal(text) is refuse


def test_fake_provider_still_works_for_normal_chat(client: TestClient) -> None:
    # Sanidade: sem pendência, mensagens comuns seguem o fluxo de antes
    body = client.post("/api/chat", json={"message": "Adiciona café à lista de compras"}).json()
    assert body["pending_action"] is None and body["actions"][0]["ok"] is True
