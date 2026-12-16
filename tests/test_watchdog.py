"""Testes do vigia (F2): regras, idempotência, adiamento, resumo do dia, saúde e lifespan."""

from __future__ import annotations

import time
from datetime import datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient

from app import services, telemetry, watchdog
from app.config import Settings
from app.db import db_session, init_db
from app.llm.fake import FakeLLMProvider
from app.main import create_app
from app.tools import ToolExecutor

SP = ZoneInfo("America/Sao_Paulo")
CF_HEADERS = {
    "CF-Connecting-IP": "198.51.100.42",
    "X-Forwarded-Proto": "https",
    "Host": "meu-tunel.trycloudflare.com",
}


def at(day: int, hour: int, minute: int = 0) -> datetime:
    return datetime(2026, 12, day, hour, minute, tzinfo=SP)


@pytest.fixture()
def settings(test_settings: Settings) -> Settings:
    # Resumo e atrasadas desligados (hora 24 nunca chega); os testes deles ligam
    test_settings.digest_hour = 24
    test_settings.overdue_hour = 24
    init_db(test_settings.db_path)
    return test_settings


def _reminder(settings: Settings, message: str, when: datetime) -> dict[str, Any]:
    return services.create_reminder(settings.db_path, message, when.isoformat(), tz=SP)


def _app(settings: Settings) -> Any:
    return create_app(settings=settings, llm_provider=FakeLLMProvider())


# --- Regras puras ---
def test_reminder_due_rule_marks_late_and_skips_done_or_future() -> None:
    reminders = [
        {"id": 1, "status": "pending", "message": "Tirar o frango", "remind_at": "2026-12-01T08:00:00-03:00"},
        {"id": 2, "status": "pending", "message": "Remédio", "remind_at": "2026-12-01T09:00:00-03:00"},
        {"id": 3, "status": "done", "message": "Já feito", "remind_at": "2026-12-01T07:00:00-03:00"},
        {"id": 4, "status": "pending", "message": "Pagar conta", "remind_at": "2026-11-29T18:30:00-03:00"},
    ]
    drafts = watchdog.reminder_due_alerts(reminders, at(1, 8, 5))
    assert [(d.ref_id, d.message) for d in drafts] == [
        (1, "Tirar o frango"),
        (4, "Pagar conta (era para 29/11 às 18:30)"),
    ]
    assert drafts[0].dedupe_key == "reminder:1:2026-12-01T08:00:00-03:00"
    [late] = watchdog.reminder_due_alerts(reminders[:1], at(1, 8, 40))
    assert late.message == "Tirar o frango (era para 08:00)"


def test_snooze_presets_compute_local_targets() -> None:
    base = at(1, 22, 55)
    assert services.snooze_target("10min", base) == at(1, 23, 5)
    assert services.snooze_target("1h", base) == at(1, 23, 55)
    assert services.snooze_target("amanha_9h", base).isoformat() == "2026-12-02T09:00:00-03:00"
    with pytest.raises(ValueError):
        services.snooze_target("1semana", base)


# --- Idempotência ---
def test_tick_fires_reminder_once_even_after_restart(settings: Settings) -> None:
    rem = _reminder(settings, "Tirar o frango do freezer", at(1, 8))
    assert watchdog.tick(settings, at(1, 7, 59)) == []

    [alert] = watchdog.tick(settings, at(1, 8))
    assert (alert["rule"], alert["ref_id"], alert["status"]) == ("reminder_due", rem["id"], "pending")
    assert watchdog.tick(settings, at(1, 8, 1)) == []

    _app(settings)  # reinício sobre o mesmo banco
    assert watchdog.tick(settings, at(1, 8, 2)) == []
    assert len(watchdog.list_alerts(settings.db_path, status="all")) == 1


def test_tick_without_news_records_nothing_but_marks_last_tick(settings: Settings) -> None:
    assert watchdog.tick(settings, at(1, 8)) == []
    assert telemetry.list_runs(settings.db_path) == []
    assert services.get_preference(settings.db_path, watchdog.LAST_TICK_KEY) == "2026-12-01T08:00:00-03:00"


def test_failing_rule_is_isolated_and_recorded(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    _reminder(settings, "Remédio", at(1, 8))

    def broken(*_args: Any, **_kwargs: Any) -> Any:
        raise RuntimeError("regra quebrada")

    monkeypatch.setattr(watchdog, "tasks_overdue_alerts", broken)
    [alert] = watchdog.tick(settings, at(1, 8))
    assert alert["rule"] == "reminder_due"

    [run] = telemetry.list_runs(settings.db_path)
    assert (run["trigger"], run["agent_id"], run["status"]) == ("watchdog", "vigia", "error")
    assert "tasks_overdue: RuntimeError: regra quebrada" in run["error"]
    assert run["route_reason"] == "reminder_due"


# --- Adiar e reagendar ---
def test_snooze_endpoint_moves_reminder_and_fires_again(settings: Settings) -> None:
    with TestClient(_app(settings)) as c:
        rem = _reminder(settings, "Ligar para a mãe", at(1, 8))
        [alert] = watchdog.tick(settings, at(1, 8))

        body = c.post(f"/api/alerts/{alert['id']}/snooze", json={"preset": "10min"}).json()
        assert body["alert"]["status"] == "snoozed"
        new_at = datetime.fromisoformat(body["reminder"]["remind_at"])
        assert abs((new_at - services.now_sp(SP)).total_seconds() - 600) < 5
        assert body["reminder"]["remind_at"].endswith("-03:00")
        # Alerta já resolvido não aceita outra ação
        assert c.post(f"/api/alerts/{alert['id']}/snooze", json={"preset": "1h"}).status_code == 409

        assert watchdog.tick(settings, new_at - timedelta(minutes=1)) == []
        [again] = watchdog.tick(settings, new_at)
        assert again["ref_id"] == rem["id"] and again["id"] != alert["id"]

        tomorrow = c.post(f"/api/alerts/{again['id']}/snooze", json={"preset": "amanha_9h"}).json()
        expected_day = (services.now_sp(SP).date() + timedelta(days=1)).isoformat()
        assert tomorrow["reminder"]["remind_at"] == f"{expected_day}T09:00:00-03:00"


def test_snooze_rejects_alerts_that_are_not_reminders(settings: Settings) -> None:
    settings.digest_hour = 8
    with TestClient(_app(settings)) as c:
        [digest] = watchdog.tick(settings, at(1, 8))
        r = c.post(f"/api/alerts/{digest['id']}/snooze", json={"preset": "1h"})
        assert r.status_code == 400
        assert c.post(f"/api/alerts/{digest['id']}/snooze", json={"preset": "1sem"}).status_code == 422


def test_reschedule_tool_refires_even_at_a_reused_time(settings: Settings) -> None:
    executor = ToolExecutor(settings)
    rem = _reminder(settings, "Remédio", at(1, 8))
    [first] = watchdog.tick(settings, at(1, 8))

    out = executor.execute(
        "reschedule_reminder", {"reminder_id_or_text": "remédio", "remind_at": "2026-12-01T09:30"}
    )
    assert out["ok"] and out["data"]["reminder"]["remind_at"] == "2026-12-01T09:30:00-03:00"
    assert watchdog.get_alert(settings.db_path, first["id"])["status"] == "snoozed"
    [second] = watchdog.tick(settings, at(1, 9, 30))

    # Voltar ao horário original: a chave antiga foi liberada e o alerta toca de novo
    executor.execute(
        "reschedule_reminder", {"reminder_id_or_text": str(rem["id"]), "remind_at": "2026-12-01T08:00"}
    )
    [third] = watchdog.tick(settings, at(1, 9, 31))
    assert third["dedupe_key"] == first["dedupe_key"]
    assert len({first["id"], second["id"], third["id"]}) == 3

    missing = executor.execute(
        "reschedule_reminder", {"reminder_id_or_text": "inexistente", "remind_at": "amanhã às 9"}
    )
    assert missing["ok"] is False


# --- Fechamento de alertas ---
def test_ack_completes_reminder_and_dismiss_keeps_it(settings: Settings) -> None:
    with TestClient(_app(settings)) as c:
        r1 = _reminder(settings, "A", at(1, 8))
        r2 = _reminder(settings, "B", at(1, 8))
        a1, a2 = watchdog.tick(settings, at(1, 8))

        assert c.post(f"/api/alerts/{a1['id']}/ack").json()["alert"]["status"] == "acked"
        assert c.post(f"/api/alerts/{a2['id']}/dismiss").json()["alert"]["status"] == "dismissed"
        statuses = {
            r["id"]: r["status"] for r in services.list_reminders(settings.db_path, status="all")
        }
        assert statuses == {r1["id"]: "done", r2["id"]: "pending"}
        assert c.post(f"/api/alerts/{a1['id']}/ack").status_code == 409
        assert c.post("/api/alerts/999/ack").status_code == 404
        assert c.get("/api/alerts").json()["alerts"] == []
        assert len(c.get("/api/alerts?status=all").json()["alerts"]) == 2


def test_completing_or_deleting_reminder_closes_its_alert(settings: Settings) -> None:
    with TestClient(_app(settings)) as c:
        r1 = _reminder(settings, "A", at(1, 8))
        r2 = _reminder(settings, "B", at(1, 8))
        a1, a2 = watchdog.tick(settings, at(1, 8))
        c.patch(f"/api/reminders/{r1['id']}", json={"status": "done"})
        c.delete(f"/api/reminders/{r2['id']}")
        assert watchdog.get_alert(settings.db_path, a1["id"])["status"] == "acked"
        assert watchdog.get_alert(settings.db_path, a2["id"])["status"] == "dismissed"


# --- Resumo do dia e tarefas atrasadas ---
def test_daily_digest_after_hour_in_fixed_order(settings: Settings) -> None:
    settings.digest_hour = 8
    db = settings.db_path
    services.create_task(db, "Pagar luz", due_date="2026-11-29", tz=SP)
    services.create_task(db, "Ligar para o banco", due_date="2026-12-01", tz=SP)
    services.create_task(db, "Tarefa sem data", tz=SP)
    _reminder(settings, "Reunião", at(1, 18, 30))
    _reminder(settings, "Tirar o frango", at(1, 10))

    assert watchdog.tick(settings, at(1, 7, 59)) == []
    [digest] = watchdog.tick(settings, at(1, 8))
    assert (digest["rule"], digest["dedupe_key"]) == ("daily_digest", "daily_digest:2026-12-01")
    assert digest["message"] == (
        "Prioridades de hoje (01/12):\n"
        "1. Atrasadas: Pagar luz (venceu 29/11)\n"
        "2. Para hoje: Ligar para o banco\n"
        "3. Lembretes: 10:00 Tirar o frango; 18:30 Reunião\n"
        "Sistema: ok."
    )
    assert watchdog.tick(settings, at(1, 9)) == []
    next_day = watchdog.tick(settings, at(2, 8))
    assert [a["dedupe_key"] for a in next_day if a["rule"] == "daily_digest"] == [
        "daily_digest:2026-12-02"
    ]


def test_pending_reminders_come_before_older_alerts(settings: Settings) -> None:
    # O resumo do dia chega antes, mas a faixa e o widget mostram o primeiro da lista:
    # um lembrete vencido não pode ficar escondido atrás dele
    settings.digest_hour = 8
    [digest] = watchdog.tick(settings, at(1, 8))
    _reminder(settings, "Tirar o frango", at(1, 9))
    [reminder] = watchdog.tick(settings, at(1, 9))
    assert digest["id"] < reminder["id"]

    pending = watchdog.list_alerts(settings.db_path)
    assert [a["rule"] for a in pending] == ["reminder_due", "daily_digest"]
    # O histórico completo continua do mais recente para o mais antigo
    assert [a["id"] for a in watchdog.list_alerts(settings.db_path, status="all")] == [
        reminder["id"],
        digest["id"],
    ]


def test_empty_digest_still_confirms_health() -> None:
    [draft] = watchdog.daily_digest_alerts([], [], [], at(1, 8), 8)
    assert draft.message.splitlines()[1:] == [
        "1. Atrasadas: nenhuma",
        "2. Para hoje: nenhuma",
        "3. Lembretes: nenhum",
        "Sistema: ok.",
    ]


def test_tasks_overdue_once_per_day_after_overdue_hour(settings: Settings) -> None:
    settings.overdue_hour = 17
    db = settings.db_path
    t1 = services.create_task(db, "Pagar luz", due_date="2026-11-29", tz=SP)
    t2 = services.create_task(db, "Renovar CNH", due_date="2026-11-30", tz=SP)

    assert watchdog.tick(settings, at(1, 16, 59)) == []
    [alert] = watchdog.tick(settings, at(1, 17))
    assert alert["message"] == (
        "2 tarefa(s) atrasada(s): Pagar luz (venceu 29/11); Renovar CNH (venceu 30/11)"
    )
    assert watchdog.tick(settings, at(1, 18)) == []

    services.complete_task(db, str(t1["id"]), tz=SP)
    services.complete_task(db, str(t2["id"]), tz=SP)
    assert watchdog.tick(settings, at(2, 17)) == []


# --- Saúde ---
def _insert_chat_runs(settings: Settings, statuses: list[str], start: datetime) -> None:
    with db_session(settings.db_path) as conn:
        for i, status in enumerate(statuses):
            conn.execute(
                "INSERT INTO agent_runs (started_at, trigger, status) VALUES (?, 'chat', ?)",
                ((start + timedelta(minutes=i)).isoformat(timespec="seconds"), status),
            )


def test_health_alert_once_per_day_and_digest_line(settings: Settings) -> None:
    settings.digest_hour = 8
    _insert_chat_runs(settings, ["error", "error", "error", "ok"], at(1, 7, 30))

    created = watchdog.tick(settings, at(1, 8), llm_configured=False)
    by_rule = {a["rule"]: a for a in created}
    # IA desligada entra no resumo, mas não vira alerta próprio
    assert sorted(by_rule) == ["daily_digest", "health"]
    assert by_rule["health"]["message"] == "3 de 4 turnos com erro na última hora"
    assert by_rule["health"]["dedupe_key"] == "health:llm_errors:2026-12-01"
    assert by_rule["daily_digest"]["message"].endswith(
        "Sistema: IA desligada (sem GEMINI_API_KEY); 3 de 4 turnos com erro na última hora."
    )
    assert watchdog.tick(settings, at(1, 8, 30), llm_configured=False) == []


def test_stuck_run_is_closed_and_reported_once(settings: Settings) -> None:
    _insert_chat_runs(settings, ["running"], at(1, 7))

    [alert] = watchdog.tick(settings, at(1, 8))
    assert alert["message"] == "1 turno(s) interrompido(s) sem conclusão"
    [chat_run] = [r for r in telemetry.list_runs(settings.db_path) if r["trigger"] == "chat"]
    assert chat_run["status"] == "error"
    assert chat_run["error"] == "turno interrompido (sem conclusão)"
    assert watchdog.tick(settings, at(1, 9)) == []


# --- Ciclo de vida e API ---
def test_lifespan_runs_watchdog_when_enabled(test_settings: Settings) -> None:
    test_settings.watchdog_enabled = True
    test_settings.watchdog_interval_s = 3600
    test_settings.digest_hour = 24
    test_settings.overdue_hour = 24
    init_db(test_settings.db_path)
    past = services.now_sp(SP) - timedelta(minutes=5)
    services.create_reminder(
        test_settings.db_path, "Já venceu", past.isoformat(timespec="seconds"), tz=SP
    )

    alerts: list[dict[str, Any]] = []
    with TestClient(_app(test_settings)) as c:
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline and not alerts:
            alerts = c.get("/api/alerts").json()["alerts"]
            time.sleep(0.05)
    assert [a["message"] for a in alerts] == ["Já venceu"]


def test_watchdog_is_off_by_default_in_tests(settings: Settings) -> None:
    _reminder(settings, "Não deve disparar sozinho", at(1, 8))
    with TestClient(_app(settings)) as c:
        time.sleep(0.2)
        assert c.get("/api/alerts").json()["alerts"] == []


def test_alert_and_confirmation_endpoints_require_auth(client: TestClient) -> None:
    calls = [
        ("get", "/api/alerts", None),
        ("get", "/api/diagnostics", None),
        ("post", "/api/alerts/1/ack", None),
        ("post", "/api/alerts/1/dismiss", None),
        ("post", "/api/alerts/1/snooze", {"preset": "10min"}),
        ("post", "/api/pending-actions/1/confirm", None),
        ("post", "/api/pending-actions/1/cancel", None),
    ]
    for method, path, body in calls:
        kwargs: dict[str, Any] = {"headers": CF_HEADERS}
        if body is not None:
            kwargs["json"] = body
        assert getattr(client, method)(path, **kwargs).status_code == 401, path


def test_diagnostics_reports_health_alerts_and_runs(settings: Settings) -> None:
    with TestClient(_app(settings)) as c:
        _reminder(settings, "Remédio", at(1, 8))
        watchdog.tick(settings, at(1, 8))
        c.post("/api/chat", json={"message": "Adiciona café à lista de compras"})

        d = c.get("/api/diagnostics").json()
    h = d["health"]
    assert h["llm_configured"] is True and h["problems"] == []
    assert (h["chat_runs_last_hour"], h["pending_alerts"], h["pending_actions"]) == (1, 1, 0)
    assert h["watchdog_last_tick"] == "2026-12-01T08:00:00-03:00"
    assert [a["rule"] for a in d["alerts"]] == ["reminder_due"]
    assert [r["agent_id"] for r in d["runs"]] == ["geral", "vigia"]
