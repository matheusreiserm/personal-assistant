"""Testes da integração Google (Agenda, Tasks, Gmail) com serviços falsos, sem rede."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient

from app import services, watchdog
from app.config import BASE_DIR, Settings
from app.db import init_db
from app.integrations import _google_auth
from app.integrations import google as g
from app.llm.fake import FakeLLMProvider
from app.main import create_app
from app.tools import ToolExecutor, build_default_registry

SP = ZoneInfo("America/Sao_Paulo")
NOW = datetime(2026, 12, 16, 15, 0, tzinfo=SP)
GOOGLE_TOOLS = (
    "google_calendar_list",
    "google_calendar_create",
    "google_calendar_delete",
    "google_tasks_list",
    "google_tasks_add",
    "google_tasks_complete",
    "gmail_summary",
)


# --- Serviços falsos (mesma forma encadeada do googleapiclient) ---
class _Req:
    def __init__(self, result: Any) -> None:
        self.result = result

    def execute(self) -> Any:
        if isinstance(self.result, Exception):
            raise self.result
        return self.result


class FakeHttpError(Exception):
    """Imita googleapiclient.errors.HttpError (status_code)."""

    def __init__(self, status: int) -> None:
        super().__init__(f"HTTP {status}")
        self.status_code = status


class FakeCalendar:
    def __init__(self, items: list[dict[str, Any]] | None = None) -> None:
        self.items = list(items or [])
        self.calls: list[tuple[str, Any]] = []
        self.fail: Exception | None = None

    def events(self) -> FakeCalendar:
        return self

    def list(self, **kw: Any) -> _Req:
        self.calls.append(("list", kw))
        return _Req(self.fail or {"items": list(self.items)})

    def get(self, calendarId: str, eventId: str) -> _Req:
        self.calls.append(("get", eventId))
        found = [e for e in self.items if e["id"] == eventId]
        return _Req(found[0] if found else FakeHttpError(404))

    def insert(self, calendarId: str, body: dict[str, Any]) -> _Req:
        self.calls.append(("insert", body))
        return _Req({**body, "id": "novo123"})

    def delete(self, calendarId: str, eventId: str) -> _Req:
        self.calls.append(("delete", eventId))
        self.items = [e for e in self.items if e["id"] != eventId]
        return _Req("")


class FakeTasks:
    def __init__(self) -> None:
        self.lists = [{"id": "L1", "title": "Minhas tarefas"}, {"id": "L2", "title": "Mercado"}]
        self.tasks_by_list: dict[str, list[dict[str, Any]]] = {
            "@default": [
                {"id": "t1", "title": "Pagar boleto", "status": "needsAction", "due": "2026-12-18T00:00:00.000Z"},
                {"id": "t2", "title": "Ligar pro dentista", "status": "needsAction"},
                {"id": "t3", "title": "Feita", "status": "completed"},
            ],
            "L2": [{"id": "m1", "title": "Comprar pão", "status": "needsAction"}],
        }
        self.calls: list[tuple[str, Any]] = []

    def tasklists(self) -> FakeTasks:
        self._mode = "lists"
        return self

    def tasks(self) -> FakeTasks:
        self._mode = "tasks"
        return self

    def list(self, **kw: Any) -> _Req:
        self.calls.append((f"{self._mode}.list", kw))
        if self._mode == "lists":
            return _Req({"items": self.lists})
        return _Req({"items": self.tasks_by_list.get(kw["tasklist"], [])})

    def insert(self, tasklist: str, body: dict[str, Any]) -> _Req:
        self.calls.append(("insert", (tasklist, body)))
        return _Req({**body, "id": "nova", "status": "needsAction"})

    def patch(self, tasklist: str, task: str, body: dict[str, Any]) -> _Req:
        self.calls.append(("patch", (tasklist, task, body)))
        return _Req({"id": task, **body})


class FakeGmail:
    def __init__(self) -> None:
        self.calls: list[tuple[str, Any]] = []
        self.messages_by_id = {
            "a": {
                "id": "a",
                "snippet": "Sua fatura de dezembro est&aacute; dispon&iacute;vel " + "x" * 300,
                "internalDate": str(int(datetime(2026, 12, 16, 10, 30, tzinfo=SP).timestamp() * 1000)),
                "payload": {
                    "headers": [
                        {"name": "From", "value": "Banco Exemplo <avisos@banco.example>"},
                        {"name": "Subject", "value": "Fatura disponível"},
                    ],
                    "parts": [{"body": {"data": "CORPO-SECRETO"}}],
                },
            },
            "b": {"id": "b", "snippet": "Oi!", "payload": {"headers": [{"name": "From", "value": "ana@example.com"}]}},
        }

    def users(self) -> FakeGmail:
        return self

    def messages(self) -> FakeGmail:
        return self

    def list(self, **kw: Any) -> _Req:
        self.calls.append(("list", kw))
        return _Req({"messages": [{"id": "a"}, {"id": "b"}]})

    def get(self, **kw: Any) -> _Req:
        self.calls.append(("get", kw))
        return _Req(self.messages_by_id[kw["id"]])


def _event(eid: str, title: str, start: str, end: str, **extra: Any) -> dict[str, Any]:
    key = "date" if len(start) == 10 else "dateTime"
    return {"id": eid, "summary": title, "start": {key: start}, "end": {key: end}, **extra}


@pytest.fixture()
def fakes(test_settings: Settings, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """Conta "conectada" (token falso) e fábrica de serviços trocada pelos falsos."""
    init_db(test_settings.db_path)
    token = test_settings.google_token_path
    token.parent.mkdir(parents=True, exist_ok=True)
    token.write_text("{}", encoding="utf-8")
    services_map: dict[str, Any] = {
        "calendar": FakeCalendar(
            [
                # 17:00 UTC = 14:00 em São Paulo
                _event("evt001", "Reunião", "2026-12-16T17:00:00Z", "2026-12-16T18:00:00Z", location="Sala 2"),
                _event("evt002", "Aniversário da Ana", "2026-12-17", "2026-12-18"),
            ]
        ),
        "tasks": FakeTasks(),
        "gmail": FakeGmail(),
    }
    monkeypatch.setattr(_google_auth, "build_service", lambda _s, api: services_map[api])
    monkeypatch.setattr(services, "now_sp", lambda _tz=None: NOW)
    return services_map


@pytest.fixture()
def executor(test_settings: Settings, fakes: dict[str, Any]) -> ToolExecutor:
    return ToolExecutor(test_settings)


# --- Registro e sem conexão ---
def test_google_tools_are_registered() -> None:
    registry = build_default_registry()
    assert set(GOOGLE_TOOLS) <= set(registry)
    assert registry["google_calendar_delete"].needs_confirmation
    assert not registry["gmail_summary"].needs_confirmation


def test_without_token_every_tool_asks_to_connect(
    test_settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    init_db(test_settings.db_path)

    def no_network(*_a: Any) -> Any:
        raise AssertionError("não pode criar serviço sem conexão")

    monkeypatch.setattr(_google_auth, "build_service", no_network)
    ex = ToolExecutor(test_settings)
    args = {
        "google_calendar_list": {},
        "google_calendar_create": {"title": "X", "start": "amanhã 10h"},
        "google_calendar_delete": {"event_id_or_title": "X"},
        "google_tasks_list": {},
        "google_tasks_add": {"title": "X"},
        "google_tasks_complete": {"task_id_or_title": "X"},
        "gmail_summary": {},
    }
    for name in GOOGLE_TOOLS:
        out = ex.execute(name, args[name])
        assert out["ok"] is False
        assert out["summary"] == "Conecte a conta Google: rode python scripts/conectar_google.py"
        assert not out["requires_confirmation"]
    assert services.get_active_pending_action(test_settings.db_path) is None


def test_invalid_token_becomes_connect_message(test_settings: Settings) -> None:
    init_db(test_settings.db_path)
    test_settings.google_token_path.parent.mkdir(parents=True, exist_ok=True)
    test_settings.google_token_path.write_text("não é json", encoding="utf-8")
    out = ToolExecutor(test_settings).execute("google_calendar_list", {})
    assert out["ok"] is False
    assert out["summary"].startswith("Conecte a conta Google")


# --- Agenda ---
def test_calendar_list_uses_local_timezone(executor: ToolExecutor, fakes: dict[str, Any]) -> None:
    out = executor.execute("google_calendar_list", {})
    assert out["ok"] is True
    _, kw = fakes["calendar"].calls[-1]
    assert kw["timeMin"] == "2026-12-16T00:00:00-03:00"
    assert kw["timeMax"] == "2026-12-18T00:00:00-03:00"
    assert (kw["singleEvents"], kw["orderBy"], kw["timeZone"]) == (True, "startTime", "America/Sao_Paulo")
    first, second = out["data"]["events"]
    assert first["start"] == "2026-12-16T14:00-03:00" and first["all_day"] is False
    assert second["all_day"] is True
    assert out["summary"] == (
        "2 evento(s) na Google Agenda hoje e amanhã: "
        "16/12 14:00–15:00 Reunião (Sala 2); 17/12 dia todo Aniversário da Ana"
    )


def test_calendar_list_days_limits(executor: ToolExecutor, fakes: dict[str, Any]) -> None:
    assert executor.execute("google_calendar_list", {"days": 31})["ok"] is False
    out = executor.execute("google_calendar_list", {"days": 1})
    assert fakes["calendar"].calls[-1][1]["timeMax"] == "2026-12-17T00:00:00-03:00"
    assert "hoje:" in out["summary"]


def test_calendar_create_parses_portuguese_dates(executor: ToolExecutor, fakes: dict[str, Any]) -> None:
    out = executor.execute(
        "google_calendar_create", {"title": "Dentista", "start": "amanhã às 14h", "location": "Centro"}
    )
    assert out["ok"] is True
    _, body = fakes["calendar"].calls[-1]
    assert body["start"] == {"dateTime": "2026-12-17T14:00:00-03:00", "timeZone": "America/Sao_Paulo"}
    assert body["end"]["dateTime"] == "2026-12-17T15:00:00-03:00"
    assert body["location"] == "Centro" and "description" not in body
    assert out["summary"] == "Evento criado na Google Agenda: Dentista em 17/12 14:00–15:00"

    out = executor.execute(
        "google_calendar_create",
        {"title": "Almoço", "start": "2026-12-20T12:00:00", "end": "2026-12-20T13:30:00"},
    )
    assert fakes["calendar"].calls[-1][1]["end"]["dateTime"] == "2026-12-20T13:30:00-03:00"


def test_calendar_create_rejects_end_before_start(executor: ToolExecutor, fakes: dict[str, Any]) -> None:
    out = executor.execute(
        "google_calendar_create",
        {"title": "X", "start": "2026-12-20T12:00:00", "end": "2026-12-20T11:00:00"},
    )
    assert out == {**out, "ok": False, "summary": "O fim do evento precisa ser depois do início."}
    assert not [c for c in fakes["calendar"].calls if c[0] == "insert"]


def test_calendar_delete_needs_user_confirmation(
    test_settings: Settings, fakes: dict[str, Any]
) -> None:
    cal = fakes["calendar"]
    app = create_app(settings=test_settings, llm_provider=FakeLLMProvider())
    with TestClient(app) as client:
        executor = ToolExecutor(test_settings)
        # O modelo tenta confirmar sozinho: vira pendência, nada é apagado
        out = executor.execute("google_calendar_delete", {"event_id_or_title": "reunião", "confirmed": True})
        assert out["ok"] is False and out["requires_confirmation"] is True
        assert out["data"]["action_label"] == 'excluir o evento "Reunião" (16/12 14:00–15:00) da Google Agenda'
        assert not [c for c in cal.calls if c[0] == "delete"]
        pending = services.get_active_pending_action(test_settings.db_path)
        assert pending["args"]["event_id_or_title"] == "evt001"  # ID fixado na prévia
        assert pending["args"]["confirmed"] is True

        r = client.post(f"/api/pending-actions/{out['data']['pending_action']['id']}/confirm")
        assert r.status_code == 200
    assert ("delete", "evt001") in cal.calls
    assert [e["id"] for e in cal.items] == ["evt002"]


def test_calendar_delete_ambiguous_or_missing(executor: ToolExecutor, fakes: dict[str, Any]) -> None:
    fakes["calendar"].items.append(
        _event("evt003", "Reunião de pais", "2026-12-18T19:00:00-03:00", "2026-12-18T20:00:00-03:00")
    )
    exact = executor.execute("google_calendar_delete", {"event_id_or_title": "Reunião"})
    assert exact["requires_confirmation"] is True  # título exato vence o parcial
    partial = executor.execute("google_calendar_delete", {"event_id_or_title": "reuni"})
    assert partial["ok"] is False and "Mais de um(a) evento" in partial["summary"]
    missing = executor.execute("google_calendar_delete", {"event_id_or_title": "Viagem"})
    assert missing["ok"] is False and "não encontrado" in missing["summary"]


def test_google_failure_is_reported_without_crashing(executor: ToolExecutor, fakes: dict[str, Any]) -> None:
    fakes["calendar"].fail = FakeHttpError(503)
    out = executor.execute("google_calendar_list", {})
    assert out["ok"] is False
    assert out["summary"] == "O Google não respondeu (erro 503)."


# --- Tasks ---
def test_tasks_list_default_and_named(executor: ToolExecutor, fakes: dict[str, Any]) -> None:
    out = executor.execute("google_tasks_list", {})
    assert [t["id"] for t in out["data"]["tasks"]] == ["t1", "t2"]
    assert out["summary"] == (
        "2 tarefa(s) pendente(s) no Google Tasks (lista padrão): "
        "Pagar boleto (até 18/12); Ligar pro dentista"
    )
    named = executor.execute("google_tasks_list", {"list_name": "mercado"})
    assert named["data"]["list"] == "Mercado" and named["data"]["tasks"][0]["title"] == "Comprar pão"
    missing = executor.execute("google_tasks_list", {"list_name": "Trabalho"})
    assert missing["ok"] is False and "Minhas tarefas, Mercado" in missing["summary"]


def test_tasks_add_with_due_date(executor: ToolExecutor, fakes: dict[str, Any]) -> None:
    out = executor.execute("google_tasks_add", {"title": "Renovar CNH", "due": "amanhã"})
    assert out["ok"] is True
    assert fakes["tasks"].calls[-1] == (
        "insert",
        ("@default", {"title": "Renovar CNH", "due": "2026-12-17T00:00:00.000Z"}),
    )
    assert out["summary"] == "Tarefa criada no Google Tasks (lista padrão): Renovar CNH (até 17/12)"
    bad = executor.execute("google_tasks_add", {"title": "X", "due": "semana que vem"})
    assert bad["ok"] is False and bad["summary"].startswith("Data inválida")


def test_tasks_complete_by_title_or_id(executor: ToolExecutor, fakes: dict[str, Any]) -> None:
    out = executor.execute("google_tasks_complete", {"task_id_or_title": "dentista"})
    assert out["ok"] is True
    assert fakes["tasks"].calls[-1] == ("patch", ("@default", "t2", {"status": "completed"}))
    by_id = executor.execute("google_tasks_complete", {"task_id_or_title": "m1", "list_name": "Mercado"})
    assert fakes["tasks"].calls[-1] == ("patch", ("L2", "m1", {"status": "completed"}))
    assert by_id["summary"] == "Tarefa concluída no Google Tasks (Mercado): Comprar pão"
    done = executor.execute("google_tasks_complete", {"task_id_or_title": "Feita"})
    assert done["ok"] is False  # concluída não entra na busca


# --- Gmail ---
def test_gmail_summary_only_metadata_and_snippet(executor: ToolExecutor, fakes: dict[str, Any]) -> None:
    out = executor.execute("gmail_summary", {})
    assert out["ok"] is True
    gm = fakes["gmail"]
    assert gm.calls[0] == ("list", {"userId": "me", "q": "is:unread newer_than:2d", "maxResults": 10})
    assert all(kw["format"] == "metadata" for name, kw in gm.calls if name == "get")
    first, second = out["data"]["messages"]
    assert first["from"] == "Banco Exemplo" and first["subject"] == "Fatura disponível"
    assert first["snippet"].startswith("Sua fatura de dezembro está disponível")
    assert len(first["snippet"]) == g.SNIPPET_MAX_CHARS and first["snippet"].endswith("…")
    assert first["received_at"] == "2026-12-16T10:30-03:00"
    assert second["from"] == "ana@example.com" and second["subject"] == "(sem assunto)"
    assert "CORPO-SECRETO" not in str(out)
    assert out["summary"] == (
        '2 e-mail(s) para "is:unread newer_than:2d": '
        "Banco Exemplo — Fatura disponível; ana@example.com — (sem assunto)"
    )
    assert executor.execute("gmail_summary", {"max_results": 26})["ok"] is False


# --- Resumo do dia do vigia ---
def _digest_settings(test_settings: Settings) -> Settings:
    test_settings.digest_hour = 8
    test_settings.overdue_hour = 24
    init_db(test_settings.db_path)
    return test_settings


def test_digest_without_google_has_no_agenda_line(
    test_settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings = _digest_settings(test_settings)

    def no_network(*_a: Any) -> Any:
        raise AssertionError("sem conexão não chama o Google")

    monkeypatch.setattr(_google_auth, "build_service", no_network)
    [digest] = watchdog.tick(settings, datetime(2026, 12, 16, 8, 0, tzinfo=SP))
    assert "Agenda" not in digest["message"]
    assert digest["message"].endswith("3. Lembretes: nenhum\nSistema: ok.")


def test_digest_includes_today_events_when_connected(
    test_settings: Settings, fakes: dict[str, Any]
) -> None:
    settings = _digest_settings(test_settings)
    cal = fakes["calendar"]
    cal.items = [
        _event("e1", "Dentista", "2026-12-16T09:00:00-03:00", "2026-12-16T10:00:00-03:00"),
        _event("e2", "Feriado local", "2026-12-16", "2026-12-17"),
    ]
    assert watchdog.tick(settings, datetime(2026, 12, 16, 7, 0, tzinfo=SP)) == []
    assert cal.calls == []  # antes da hora do resumo, nada de rede
    [digest] = watchdog.tick(settings, datetime(2026, 12, 16, 8, 0, tzinfo=SP))
    assert "4. Agenda: 09:00 Dentista; dia todo Feriado local\nSistema: ok." in digest["message"]
    _, kw = cal.calls[0]
    assert (kw["timeMin"], kw["timeMax"]) == ("2026-12-16T00:00:00-03:00", "2026-12-17T00:00:00-03:00")
    calls = len(cal.calls)
    watchdog.tick(settings, datetime(2026, 12, 16, 9, 0, tzinfo=SP))
    assert len(cal.calls) == calls  # resumo já gravado: não consulta de novo


def test_digest_survives_calendar_failure(test_settings: Settings, fakes: dict[str, Any]) -> None:
    settings = _digest_settings(test_settings)
    fakes["calendar"].fail = FakeHttpError(500)
    [digest] = watchdog.tick(settings, datetime(2026, 12, 16, 8, 0, tzinfo=SP))
    assert digest["rule"] == "daily_digest"
    assert f"4. Agenda: {watchdog.AGENDA_UNAVAILABLE}\nSistema: ok." in digest["message"]


def test_digest_agenda_pure_rule() -> None:
    now = datetime(2026, 12, 16, 8, 0, tzinfo=SP)
    [draft] = watchdog.daily_digest_alerts([], [], [], now, 8, agenda=[])
    assert draft.message.splitlines()[4] == "4. Agenda: nada marcado"


# --- Configuração e token ---
def test_google_paths_default_next_to_db_and_env_override(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    s = Settings(db_path=tmp_path / "x.db")
    assert s.google_credentials_path == tmp_path / "google" / "credentials.json"
    assert s.google_token_path == tmp_path / "google" / "token.json"
    monkeypatch.setenv("GOOGLE_CREDENTIALS_FILE", "segredos/cliente.json")
    monkeypatch.setenv("GOOGLE_TOKEN_FILE", str(tmp_path / "tok.json"))
    loaded = Settings.from_env(env_file=tmp_path / "nao-existe.env")
    assert loaded.google_credentials_path == BASE_DIR / "segredos" / "cliente.json"
    assert loaded.google_token_path == tmp_path / "tok.json"


def test_save_token_replaces_file(tmp_path: Path) -> None:
    target = tmp_path / "google" / "token.json"
    _google_auth.save_token(target, '{"a": 1}')
    _google_auth.save_token(target, '{"a": 2}')
    assert target.read_text(encoding="utf-8") == '{"a": 2}'
    assert not list(target.parent.glob("*.tmp"))
