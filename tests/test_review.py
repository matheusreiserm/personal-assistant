"""Testes da F5: revisão semanal (IA dentro do vigia) e retenção de dados antigos."""

from __future__ import annotations

import json
import time
from datetime import datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient

from app import lifelog, services, telemetry, watchdog
from app.config import Settings
from app.db import db_session, init_db
from app.llm.base import ChatTurnResult, LLMProvider, TurnContext
from app.main import create_app
from app.tools import ToolExecutor

SP = ZoneInfo("America/Sao_Paulo")
# 2026-12-06 é domingo, último dia da semana ISO 2026-W49 (30/11 a 06/12)
SUNDAY = 6


def at(day: int, hour: int, minute: int = 0) -> datetime:
    return datetime(2026, 12, day, hour, minute, tzinfo=SP)


Step = ChatTurnResult | Exception


class SpyProvider(LLMProvider):
    """Devolve resultados prontos (ou levanta exceções) e guarda cada chamada."""

    def __init__(self, steps: list[Step] | None = None, configured: bool = True) -> None:
        self.steps = list(steps or [])
        self.calls: list[dict[str, Any]] = []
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
        self.calls.append(
            {"message": user_message, "history": history, "executor": executor, "context": context}
        )
        step = self.steps.pop(0)
        if isinstance(step, Exception):
            raise step
        return step


def ok(text: str = "Revisão da semana.") -> ChatTurnResult:
    return ChatTurnResult(reply=text, model_used="modelo-x", rounds=1)


@pytest.fixture()
def settings(test_settings: Settings) -> Settings:
    test_settings.digest_hour = 24
    test_settings.overdue_hour = 24
    test_settings.review_enabled = True
    test_settings.review_weekday = 6
    test_settings.review_hour = 19
    test_settings.review_min_events = 5
    init_db(test_settings.db_path)
    return test_settings


def _focus(settings: Settings, minutes: int, when: datetime, base_now: datetime) -> None:
    lifelog.add_entry(
        settings.db_path, "focus", "Estudo", value=minutes, occurred_at=when, base_now=base_now, tz=SP
    )


def _habit(settings: Settings, name: str, when: datetime, base_now: datetime) -> None:
    lifelog.add_entry(settings.db_path, "habit", name, occurred_at=when, base_now=base_now, tz=SP)


def _week_data(settings: Settings, sunday: int = SUNDAY, focus: int = 3, habits: int = 2) -> None:
    """Registros na semana que termina no domingo `sunday` (25 min de foco cada)."""
    base = at(sunday, 18)
    for i in range(focus):
        _focus(settings, 25, at(sunday - 1 - i, 9), base)
    for i in range(habits):
        _habit(settings, "Leitura", at(sunday - 1 - i, 21), base)


def _done_task(settings: Settings, title: str, done_at: datetime) -> None:
    ts = done_at.isoformat(timespec="seconds")
    with db_session(settings.db_path) as conn:
        conn.execute(
            "INSERT INTO tasks (title, status, created_at, updated_at, completed_at) "
            "VALUES (?, 'done', ?, ?, ?)",
            (title, ts, ts, ts),
        )


def _runs(settings: Settings, agent_id: str = "vida") -> list[dict[str, Any]]:
    return [r for r in telemetry.list_runs(settings.db_path) if r["agent_id"] == agent_id]


def _attempts(settings: Settings) -> dict[str, Any]:
    raw = services.get_preference(settings.db_path, watchdog.REVIEW_ATTEMPTS_KEY)
    return json.loads(raw) if raw else {}


def _package(message: str) -> dict[str, Any]:
    start = message.index("<dados>\n") + len("<dados>\n")
    return json.loads(message[start : message.index("\n</dados>")])


# --- Agendamento ---
def test_schedule_helpers_use_iso_week() -> None:
    assert watchdog.review_week_label(at(6, 19)) == "2026-W49"
    assert watchdog.review_week_label(at(7, 0)) == "2026-W50"
    assert watchdog.review_scheduled_at(at(2, 10), 6, 19) == at(6, 19)
    assert watchdog.review_scheduled_at(at(6, 23), 0, 8) == datetime(2026, 11, 30, 8, tzinfo=SP)


def test_review_created_on_sunday_at_hour_once(settings: Settings) -> None:
    _week_data(settings)
    provider = SpyProvider([ok("Boa semana: 3 sessões de foco.")])

    assert watchdog.tick(settings, at(6, 18, 59), provider=provider) == []
    assert provider.calls == []

    [alert] = watchdog.tick(settings, at(6, 19), provider=provider)
    assert (alert["rule"], alert["dedupe_key"]) == ("weekly_review", "weekly_review:2026-W49")
    assert (alert["title"], alert["message"]) == ("Revisão semanal", "Boa semana: 3 sessões de foco.")

    # Repetir o tick (ou reiniciar) não duplica nem chama o modelo de novo
    assert watchdog.tick(settings, at(6, 19, 1), provider=provider) == []
    assert watchdog.tick(settings, at(6, 23, 30), provider=provider) == []
    assert len(provider.calls) == 1

    [run] = _runs(settings)
    assert (run["trigger"], run["route_reason"], run["status"]) == (
        "watchdog", "revisão semanal", "ok"
    )
    assert (run["model_requested"], run["model_used"], run["rounds"]) == ("", "modelo-x", 1)
    # A revisão tem execução própria: o tick não abre uma execução do vigia por ela
    assert _runs(settings, "vigia") == []
    assert _attempts(settings)["count"] == 1


def test_review_call_has_no_tools_no_history_and_review_prompt(settings: Settings) -> None:
    _week_data(settings)
    settings.review_model = "modelo-revisao"
    provider = SpyProvider([ok()])
    watchdog.tick(settings, at(6, 19), provider=provider)

    [call] = provider.calls
    assert call["history"] == []
    assert call["executor"].registry == {}
    assert call["executor"].list_specs() == []
    ctx = call["context"]
    assert ctx.model == "modelo-revisao"
    assert ctx.system_instruction == watchdog.REVIEW_PROMPT_PATH.read_text(encoding="utf-8")
    assert "coach de produtividade" in ctx.system_instruction
    [run] = _runs(settings)
    assert run["model_requested"] == "modelo-revisao"


def test_default_review_model_is_none_in_context(settings: Settings) -> None:
    _week_data(settings)
    provider = SpyProvider([ok()])
    watchdog.tick(settings, at(6, 19), provider=provider)
    assert provider.calls[0]["context"].model is None


def test_review_falls_back_to_deep_model_of_agents(settings: Settings) -> None:
    _week_data(settings)
    settings.gemini_deep_model = "modelo-profundo"
    provider = SpyProvider([ok()])
    watchdog.tick(settings, at(6, 19), provider=provider)
    assert provider.calls[0]["context"].model == "modelo-profundo"
    [run] = _runs(settings)
    assert run["model_requested"] == "modelo-profundo"


def test_review_only_after_scheduled_moment_of_the_week(settings: Settings) -> None:
    settings.review_weekday = 2  # quarta-feira
    for i in range(5):
        _habit(settings, f"Hábito {i}", at(1, 8 + i), at(1, 18))
    provider = SpyProvider([ok()])

    assert watchdog.tick(settings, at(1, 20), provider=provider) == []  # terça
    assert watchdog.tick(settings, at(2, 18, 59), provider=provider) == []  # quarta, antes
    # Passado o momento, ainda na mesma semana ISO (app ligado só na quinta), a revisão sai
    [alert] = watchdog.tick(settings, at(3, 10), provider=provider)
    assert alert["dedupe_key"] == "weekly_review:2026-W49"
    # Segunda seguinte: semana nova, antes da quarta
    assert watchdog.tick(settings, at(7, 20), provider=provider) == []
    assert len(provider.calls) == 1


def test_saturday_does_not_run_with_sunday_schedule(settings: Settings) -> None:
    _week_data(settings)
    provider = SpyProvider([ok()])
    assert watchdog.tick(settings, at(5, 23, 59), provider=provider) == []
    assert provider.calls == []


def test_insufficient_data_skips_without_counting_attempt(settings: Settings) -> None:
    _week_data(settings, focus=2, habits=1)
    _done_task(settings, "Pagar luz", at(4, 10))  # 3 registros + 1 tarefa = 4 < 5
    provider = SpyProvider([ok()])

    assert watchdog.tick(settings, at(6, 19), provider=provider) == []
    assert provider.calls == [] and _attempts(settings) == {} and _runs(settings) == []

    # Com o quinto evento (tarefa concluída) roda logo, sem esperar 1 h
    _done_task(settings, "Renovar CNH", at(5, 15))
    [alert] = watchdog.tick(settings, at(6, 19, 5), provider=provider)
    assert alert["rule"] == "weekly_review"
    assert _package(provider.calls[0]["message"])["eventos_considerados"] == 5


def test_no_review_without_configured_provider_or_when_disabled(settings: Settings) -> None:
    _week_data(settings)
    offline = SpyProvider([ok()], configured=False)
    assert watchdog.tick(settings, at(6, 19), provider=offline) == []
    assert watchdog.tick(settings, at(6, 19, 1)) == []  # chamada antiga, sem provedor
    assert offline.calls == []

    settings.review_enabled = False
    online = SpyProvider([ok()])
    assert watchdog.tick(settings, at(6, 19, 2), provider=online) == []
    assert online.calls == [] and _runs(settings) == [] and _attempts(settings) == {}


def test_failures_count_attempts_retry_after_an_hour_max_three(settings: Settings) -> None:
    _week_data(settings)
    _week_data(settings, sunday=13)
    provider = SpyProvider(
        [
            ChatTurnResult(reply="Não consegui consultar o Gemini agora.", error="503 UNAVAILABLE"),
            RuntimeError("provedor caiu"),
            ChatTurnResult(reply="   ", model_used="modelo-x", rounds=1),
            ok("Revisão da semana 50."),
        ]
    )

    assert watchdog.tick(settings, at(6, 19), provider=provider) == []
    assert watchdog.tick(settings, at(6, 19, 59), provider=provider) == []  # menos de 1 h
    assert len(provider.calls) == 1
    # Exceção do provedor não derruba o tick
    assert watchdog.tick(settings, at(6, 20, 1), provider=provider) == []
    assert watchdog.tick(settings, at(6, 21, 2), provider=provider) == []
    assert watchdog.tick(settings, at(6, 23, 30), provider=provider) == []  # já foram 3
    assert len(provider.calls) == 3
    assert _attempts(settings) == {"week": "2026-W49", "count": 3, "last": "2026-12-06T21:02:00-03:00"}
    assert watchdog.list_alerts(settings.db_path, status="all") == []

    runs = list(reversed(_runs(settings)))
    assert [r["status"] for r in runs] == ["error", "error", "error"]
    assert runs[0]["error"] == "503 UNAVAILABLE"
    assert runs[1]["error"].startswith("RuntimeError: provedor caiu")
    assert runs[2]["error"] == "resposta vazia"
    assert all(r["finished_at"] for r in runs)
    assert _runs(settings, "vigia") == []  # falha da revisão não vira falha do tick

    # Semana nova: contador recomeça
    [alert] = watchdog.tick(settings, at(13, 19), provider=provider)
    assert alert["dedupe_key"] == "weekly_review:2026-W50"
    assert _attempts(settings)["count"] == 1


def test_not_configured_result_is_recorded(settings: Settings) -> None:
    _week_data(settings)
    provider = SpyProvider([ChatTurnResult(reply="Configure a chave.", configured=False)])
    assert watchdog.tick(settings, at(6, 19), provider=provider) == []
    [run] = _runs(settings)
    assert (run["status"], run["error"]) == ("not_configured", "provedor não configurado")
    assert _attempts(settings)["count"] == 1


def test_request_carries_package_numbers_and_previous_review(settings: Settings) -> None:
    _week_data(settings)
    _week_data(settings, sunday=13, focus=4, habits=1)
    _done_task(settings, "Pagar luz", at(10, 11))
    services.save_memory(settings.db_path, "regra de foco", "Nada de foco depois das 22h", tz=SP)
    previous = "Recomendações: 1. Três blocos de foco de manhã."
    provider = SpyProvider([ok(previous), ok("Semana 50.")])

    watchdog.tick(settings, at(6, 19), provider=provider)
    first = _package(provider.calls[0]["message"])
    assert first["revisao_anterior"] is None

    watchdog.tick(settings, at(13, 19), provider=provider)
    message = provider.calls[1]["message"]
    assert "semana 2026-W50" in message
    assert previous in message
    pkg = _package(message)
    assert pkg["semana"] == "2026-W50"
    assert pkg["revisao_anterior"] == {
        "semana": "2026-W49",
        "criada_em": "2026-12-06T19:00:00-03:00",
        "texto": previous,
    }
    assert pkg["periodo"]["start"] == "2026-12-07T00:00:00-03:00"
    assert (pkg["foco"]["count"], pkg["foco"]["total_value"]) == (4, 100.0)
    assert pkg["habitos"]["count"] == 1
    assert pkg["registros_de_vida"]["count"] == 5
    assert pkg["produtividade"]["tasks"]["completed"] == 1
    assert pkg["eventos_considerados"] == 6
    assert pkg["regras_do_usuario"] == ["Nada de foco depois das 22h"]
    assert any(e["type"] == "task_completed" for e in pkg["linha_do_tempo"]["events"])
    assert "Foco: Estudo (25 min)" in message


def test_long_reply_is_capped(settings: Settings) -> None:
    _week_data(settings)
    provider = SpyProvider([ok("x" * 5000)])
    [alert] = watchdog.tick(settings, at(6, 19), provider=provider)
    assert len(alert["message"]) == watchdog.REVIEW_MESSAGE_MAX_CHARS


def test_package_json_drops_oldest_events_to_fit() -> None:
    events = [{"at": f"2026-12-0{1 + i % 6}", "title": f"evento {i} " + "x" * 200} for i in range(60)]
    package = {"semana": "2026-W49", "linha_do_tempo": {"events": events, "truncated": False}}
    text = watchdog.review_package_json(package, max_chars=3000)
    assert len(text) <= 3000
    data = json.loads(text)
    assert data["linha_do_tempo"]["truncated"] is True
    kept = data["linha_do_tempo"]["events"]
    assert 0 < len(kept) < 60 and kept[-1]["title"].startswith("evento 59 ")

    huge = {"semana": "x", "revisao_anterior": {"texto": "y" * 5000}}
    assert len(watchdog.review_package_json(huge, max_chars=1000)) == 1000


# --- Regras de alerta ---
def test_insert_alerts_rejects_unknown_rule(settings: Settings) -> None:
    drafts = [
        watchdog.AlertDraft("health", "health:x:2026-12-01", "Saúde", "ok"),
        watchdog.AlertDraft("regra_nova", "regra_nova:1", "?", "?"),
    ]
    with pytest.raises(ValueError, match="regra_nova"):
        watchdog.insert_alerts(settings.db_path, drafts, at(1, 8))
    assert watchdog.list_alerts(settings.db_path, status="all") == []
    assert set(watchdog.ALERT_RULES) >= {"weekly_review", "reminder_due", "health"}


# --- Lifespan ---
def test_lifespan_passes_provider_to_tick(
    test_settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    test_settings.watchdog_enabled = True
    test_settings.watchdog_interval_s = 3600
    seen: list[dict[str, Any]] = []

    def fake_tick(_settings: Settings, now: Any = None, **kwargs: Any) -> list[Any]:
        seen.append(kwargs)
        return []

    monkeypatch.setattr(watchdog, "tick", fake_tick)
    provider = SpyProvider(configured=False)
    with TestClient(create_app(settings=test_settings, llm_provider=provider)):
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline and not seen:
            time.sleep(0.05)
    assert seen and seen[0]["provider"] is provider and seen[0]["llm_configured"] is False


# --- Retenção ---
NOW = at(10, 3)
OLD = NOW - timedelta(days=100)
RECENT = NOW - timedelta(days=10)


def _iso(dt: datetime) -> str:
    return dt.isoformat(timespec="seconds")


def _seed_old_and_recent(settings: Settings) -> dict[str, int]:
    with db_session(settings.db_path) as conn:
        def run(started: datetime) -> int:
            run_id = int(
                conn.execute(
                    "INSERT INTO agent_runs (started_at, trigger, status) VALUES (?, 'chat', 'ok')",
                    (_iso(started),),
                ).lastrowid
            )
            conn.execute(
                "INSERT INTO tool_calls (run_id, tool, ok, created_at) VALUES (?, 'list_tasks', 1, ?)",
                (run_id, _iso(started)),
            )
            return run_id

        def alert(rule: str, key: str, status: str, closed: datetime | None) -> int:
            return int(
                conn.execute(
                    "INSERT INTO alerts (rule, dedupe_key, title, message, status, created_at, "
                    "closed_at) VALUES (?, ?, 't', 'm', ?, ?, ?)",
                    (rule, key, status, _iso(OLD), _iso(closed) if closed else None),
                ).lastrowid
            )

        def action(status: str, resolved: datetime | None) -> int:
            return int(
                conn.execute(
                    "INSERT INTO pending_actions (tool, summary, status, created_at, expires_at, "
                    "resolved_at) VALUES ('clear_shopping_list', 's', ?, ?, ?, ?)",
                    (status, _iso(OLD), _iso(NOW + timedelta(days=1)),
                     _iso(resolved) if resolved else None),
                ).lastrowid
            )

        return {
            "run_old": run(OLD),
            "run_recent": run(RECENT),
            "alert_old_closed": alert("reminder_due", "reminder:1:x", "acked", OLD),
            "alert_old_pending": alert("health", "health:x:old", "pending", None),
            "alert_old_review": alert("weekly_review", "weekly_review:2026-W35", "acked", OLD),
            "alert_recent_closed": alert("daily_digest", "daily_digest:x", "dismissed", RECENT),
            "action_old": action("cancelled", NOW - timedelta(days=40)),
            "action_recent": action("confirmed", NOW - timedelta(days=20)),
            "action_pending": action("pending", None),
        }


def _ids(settings: Settings, table: str) -> set[int]:
    with db_session(settings.db_path) as conn:
        return {r[0] for r in conn.execute(f"SELECT id FROM {table}")}


def test_retention_deletes_old_rows_with_cascade_and_keeps_the_rest(settings: Settings) -> None:
    settings.retention_days = 90
    ids = _seed_old_and_recent(settings)

    assert watchdog.tick(settings, NOW) == []
    assert _ids(settings, "agent_runs") == {ids["run_recent"]}
    with db_session(settings.db_path) as conn:
        assert conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1
        calls = [r[0] for r in conn.execute("SELECT run_id FROM tool_calls")]
    assert calls == [ids["run_recent"]]  # as do turno antigo foram junto (CASCADE)
    assert _ids(settings, "alerts") == {
        ids["alert_old_pending"], ids["alert_old_review"], ids["alert_recent_closed"]
    }
    assert _ids(settings, "pending_actions") == {ids["action_recent"], ids["action_pending"]}
    assert services.get_preference(settings.db_path, watchdog.RETENTION_LAST_RUN_KEY) == "2026-12-10"


def test_retention_runs_once_per_day(settings: Settings) -> None:
    settings.retention_days = 90
    _seed_old_and_recent(settings)
    watchdog.tick(settings, NOW)

    with db_session(settings.db_path) as conn:
        late = conn.execute(
            "INSERT INTO agent_runs (started_at, trigger, status) VALUES (?, 'chat', 'ok')",
            (_iso(OLD),),
        ).lastrowid
    watchdog.tick(settings, NOW + timedelta(hours=20))  # mesmo dia
    assert late in _ids(settings, "agent_runs")
    watchdog.tick(settings, NOW + timedelta(days=1))
    assert late not in _ids(settings, "agent_runs")


def test_retention_counts_are_logged(settings: Settings, caplog: pytest.LogCaptureFixture) -> None:
    settings.retention_days = 90
    _seed_old_and_recent(settings)
    with caplog.at_level("INFO", logger="assistant.watchdog"):
        counts = watchdog.apply_retention(settings, NOW)
    assert counts == {"agent_runs": 1, "tool_calls": 1, "alerts": 1, "pending_actions": 1}
    assert "execuções=1 tool_calls=1 alertas=1 pendências=1" in caplog.text
    assert watchdog.apply_retention(settings, NOW) is None


def test_retention_zero_disables(settings: Settings) -> None:
    settings.retention_days = 0
    ids = _seed_old_and_recent(settings)
    watchdog.tick(settings, NOW)
    assert ids["run_old"] in _ids(settings, "agent_runs")
    assert ids["alert_old_closed"] in _ids(settings, "alerts")
    assert services.get_preference(settings.db_path, watchdog.RETENTION_LAST_RUN_KEY) == ""


def test_settings_from_env_review_and_retention(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Any
) -> None:
    for name in ("REVIEW_ENABLED", "REVIEW_WEEKDAY", "REVIEW_HOUR", "REVIEW_MODEL",
                 "REVIEW_MIN_EVENTS", "RETENTION_DAYS"):
        monkeypatch.delenv(name, raising=False)
    defaults = Settings.from_env(tmp_path / "nao-existe.env")
    assert (defaults.review_enabled, defaults.review_weekday, defaults.review_hour) == (True, 6, 19)
    assert (defaults.review_model, defaults.review_min_events, defaults.retention_days) == ("", 5, 90)

    monkeypatch.setenv("REVIEW_ENABLED", "false")
    monkeypatch.setenv("REVIEW_WEEKDAY", "9")
    monkeypatch.setenv("REVIEW_HOUR", "abc")
    monkeypatch.setenv("REVIEW_MODEL", " gemini-x ")
    monkeypatch.setenv("RETENTION_DAYS", "0")
    custom = Settings.from_env(tmp_path / "nao-existe.env")
    assert (custom.review_enabled, custom.review_weekday, custom.review_hour) == (False, 6, 19)
    assert (custom.review_model, custom.retention_days) == ("gemini-x", 0)
    # O dataclass nasce com revisão e retenção desligadas (testes determinísticos)
    assert (Settings().review_enabled, Settings().retention_days) == (False, 0)
