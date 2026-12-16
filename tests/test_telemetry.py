"""Testes da F1: orquestrador, telemetria (agent_runs/tool_calls), log e histórico do modelo."""

from __future__ import annotations

import sqlite3
from collections.abc import Callable
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app import schemas, services, telemetry
from app.config import Settings
from app.db import init_db
from app.llm.base import ChatTurnResult, LLMProvider, TurnContext
from app.llm.fake import FakeLLMProvider
from app.main import create_app
from app.tools import ToolExecutor, ToolSpec

ADD_COFFEE_MILK = "Adiciona café e leite à lista de compras"
CF_HEADERS = {
    "CF-Connecting-IP": "198.51.100.42",
    "X-Forwarded-Proto": "https",
    "Host": "meu-tunel.trycloudflare.com",
}
Step = ChatTurnResult | Callable[[ToolExecutor], ChatTurnResult]


class ScriptedProvider(LLMProvider):
    """Devolve resultados prontos, em ordem, e guarda o histórico recebido a cada turno."""

    def __init__(self, steps: list[Step], configured: bool = True) -> None:
        self.steps = list(steps)
        self.histories: list[list[dict[str, Any]]] = []
        self._configured = configured

    def is_configured(self) -> bool:
        return self._configured

    def respond(
        self,
        user_message: str,
        history: list[dict[str, Any]],
        executor: ToolExecutor,
        *,
        context: TurnContext | None = None,
    ) -> ChatTurnResult:
        self.histories.append([dict(m) for m in history])
        step = self.steps.pop(0)
        return step(executor) if callable(step) else step


class RecordingFake(FakeLLMProvider):
    """FakeLLMProvider que guarda o histórico recebido."""

    def __init__(self) -> None:
        self.histories: list[list[dict[str, Any]]] = []

    def respond(
        self,
        user_message: str,
        history: list[dict[str, Any]],
        executor: ToolExecutor,
        *,
        context: TurnContext | None = None,
    ) -> ChatTurnResult:
        self.histories.append([dict(m) for m in history])
        return super().respond(user_message, history, executor, context=context)


def _boom(_executor: ToolExecutor) -> ChatTurnResult:
    raise RuntimeError("provedor caiu")


# --- Execuções e chamadas de tools ---
def test_chat_turn_records_run_and_tool_calls(client: TestClient) -> None:
    assert client.post("/api/chat", json={"message": ADD_COFFEE_MILK}).status_code == 200

    runs = client.get("/api/runs").json()["runs"]
    assert len(runs) == 1
    run = runs[0]
    assert (run["status"], run["agent_id"], run["trigger"]) == ("ok", "geral", "chat")
    assert run["persona_id"] == "assistente"
    assert (run["route_reason"], run["model_requested"]) == ("padrão", "")
    assert run["finished_at"] and run["latency_ms"] >= 0
    assert [(c["tool"], c["ok"]) for c in run["tool_calls"]] == [("add_shopping_items", True)]
    assert run["tool_calls"][0]["args"] == {"items": ["café", "leite"]}

    msgs = client.get("/api/chat").json()["messages"]
    assert [(m["role"], m["agent_id"], m["is_error"]) for m in msgs] == [
        ("user", "geral", 0),
        ("assistant", "geral", 0),
    ]
    assert (run["user_message_id"], run["assistant_message_id"]) == (msgs[0]["id"], msgs[1]["id"])


def test_persona_switch_only_creates_no_run(client: TestClient) -> None:
    assert client.post("/api/chat", json={"message": "chama a Dona Ana"}).status_code == 200

    assert client.get("/api/runs").json()["runs"] == []
    msgs = client.get("/api/chat").json()["messages"]
    assert [m["agent_id"] for m in msgs] == ["", ""]


def test_runs_endpoint_requires_auth_externally(client: TestClient) -> None:
    assert client.get("/api/runs", headers=CF_HEADERS).status_code == 401


def test_tool_exception_is_recorded_and_reraised(test_settings: Settings) -> None:
    init_db(test_settings.db_path)

    def explode(_settings: Settings, _args: Any) -> dict[str, Any]:
        raise RuntimeError("quebrou")

    registry = {
        "explode": ToolSpec("explode", "sempre falha", schemas.ShoppingListInput, explode)
    }
    run_id = telemetry.start_run(
        test_settings.db_path, trigger="chat", persona_id="dona_ana", agent_id="geral"
    )
    assert run_id is not None
    executor = telemetry.InstrumentedExecutor(ToolExecutor(test_settings, registry=registry), run_id)

    with pytest.raises(RuntimeError, match="quebrou"):
        executor.execute("explode", {})

    [run] = telemetry.list_runs(test_settings.db_path)
    assert run["status"] == "running"  # nada fechou a execução
    [call] = run["tool_calls"]
    assert call["ok"] is False and "RuntimeError" in call["summary"]


def test_provider_exception_closes_run_as_error(test_settings: Settings) -> None:
    app = create_app(settings=test_settings, llm_provider=ScriptedProvider([_boom]))
    with TestClient(app, raise_server_exceptions=False) as c:
        assert c.post("/api/chat", json={"message": "oi"}).status_code == 500
        [run] = c.get("/api/runs").json()["runs"]
    assert run["status"] == "error"
    assert run["error"].startswith("RuntimeError: provedor caiu")
    assert run["finished_at"]


def test_telemetry_failure_does_not_break_chat(
    test_settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken_session(*_args: Any, **_kwargs: Any) -> Any:
        raise sqlite3.OperationalError("database is locked")

    app = create_app(settings=test_settings, llm_provider=FakeLLMProvider())
    monkeypatch.setattr(telemetry, "db_session", broken_session)
    with TestClient(app) as c:
        r = c.post("/api/chat", json={"message": ADD_COFFEE_MILK})
        assert r.status_code == 200
        assert [a["tool"] for a in r.json()["actions"]] == ["add_shopping_items"]
        assert len(c.get("/api/shopping").json()["items"]) == 2


# --- Turnos sem resposta do modelo ---
def test_error_turn_is_flagged_and_left_out_of_llm_history(test_settings: Settings) -> None:
    provider = ScriptedProvider(
        [
            ChatTurnResult(reply="Não consegui consultar o Gemini agora.", error="503 UNAVAILABLE"),
            ChatTurnResult(reply="Agora foi.", model_used="modelo-x", rounds=1),
        ]
    )
    app = create_app(settings=test_settings, llm_provider=provider)
    with TestClient(app) as c:
        c.post("/api/chat", json={"message": "adiciona arroz"})
        c.post("/api/chat", json={"message": "tenta de novo"})
        runs = c.get("/api/runs").json()["runs"]  # mais recente primeiro
        ui = c.get("/api/chat").json()["messages"]

    assert [r["status"] for r in runs] == ["ok", "error"]
    assert runs[1]["error"] == "503 UNAVAILABLE"
    assert (runs[0]["model_used"], runs[0]["rounds"]) == ("modelo-x", 1)
    # A tela continua mostrando a falha; o modelo não a recebe de volta
    assert [m["is_error"] for m in ui] == [0, 1, 0, 0]
    assert [m["content"] for m in provider.histories[1]] == ["adiciona arroz"]


def test_not_configured_turn_is_flagged(test_settings: Settings) -> None:
    provider = ScriptedProvider(
        [ChatTurnResult(reply="Configure a GEMINI_API_KEY.", configured=False)], configured=False
    )
    app = create_app(settings=test_settings, llm_provider=provider)
    with TestClient(app) as c:
        r = c.post("/api/chat", json={"message": "oi"})
        [run] = c.get("/api/runs").json()["runs"]
        ui = c.get("/api/chat").json()["messages"]
    assert r.json()["configured"] is False
    assert run["status"] == "not_configured"
    assert ui[-1]["is_error"] == 1


# --- Linha [registro] no histórico do modelo ---
def test_llm_history_carries_action_ids(test_settings: Settings) -> None:
    provider = RecordingFake()
    app = create_app(settings=test_settings, llm_provider=provider)
    with TestClient(app) as c:
        c.post("/api/chat", json={"message": ADD_COFFEE_MILK})
        c.post("/api/chat", json={"message": "O que preciso comprar?"})
        ui = c.get("/api/chat").json()["messages"]

    assistant_for_llm = provider.histories[1][1]["content"]
    assert assistant_for_llm.endswith("\n[registro] add_shopping_items ok: item#1, item#2")
    assert all("[registro]" not in m["content"] for m in ui)


def test_format_action_log_statuses_refs_and_cap() -> None:
    actions = [
        {"tool": "list_tasks", "ok": True, "data": {"tasks": [{"id": i} for i in range(1, 9)]}},
        {"tool": "complete_task", "ok": False, "data": {}},
        {
            "tool": "clear_shopping_list",
            "ok": False,
            "requires_confirmation": True,
            "data": {"target_count": 3},
        },
        {
            "tool": "get_daily_summary",
            "ok": True,
            "data": {
                "today": {"tasks": [{"id": 4}], "reminders": [{"id": 7}]},
                "undated_tasks": [{"id": 9}],
            },
        },
    ]
    assert services.format_action_log(actions) == (
        "[registro] list_tasks ok: task#1, task#2, task#3, task#4, task#5 (+3); "
        "complete_task falhou; clear_shopping_list pede confirmação; "
        "get_daily_summary ok: task#4, reminder#7, task#9"
    )
    assert services.format_action_log([]) == ""

    many = [{"tool": f"ferramenta_{i}", "ok": True, "data": {"item": {"id": i}}} for i in range(40)]
    capped = services.format_action_log(many)
    assert len(capped) == services.ACTION_LOG_MAX_CHARS
    assert capped.endswith("…")


def test_echoed_action_log_is_stripped_from_reply(test_settings: Settings) -> None:
    provider = ScriptedProvider(
        [
            ChatTurnResult(reply="Feito.\n[registro] add_shopping_items ok: item#1"),
            ChatTurnResult(reply="  [registro] só a anotação"),
        ]
    )
    app = create_app(settings=test_settings, llm_provider=provider)
    with TestClient(app) as c:
        first = c.post("/api/chat", json={"message": "oi"}).json()["reply"]
        second = c.post("/api/chat", json={"message": "oi de novo"}).json()["reply"]
        ui = c.get("/api/chat").json()["messages"]
    assert first == "Feito."
    assert second == "Ação concluída."
    assert [m["content"] for m in ui if m["role"] == "assistant"] == ["Feito.", "Ação concluída."]


# --- Log rotativo ---
def test_log_file_has_metadata_but_not_message_text(
    client: TestClient, test_settings: Settings
) -> None:
    client.post("/api/chat", json={"message": ADD_COFFEE_MILK})

    log = (test_settings.log_dir / "assistant.log").read_text(encoding="utf-8")
    assert "tool=add_shopping_items ok=True" in log
    assert "agente=geral persona=assistente status=ok" in log
    assert "café" not in log and "leite" not in log
