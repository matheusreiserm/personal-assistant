"""Testes da camada de dados do life_log (registros de vida e estatísticas)."""

from __future__ import annotations

import json
import re
import subprocess
import sys
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from app import lifelog, services
from app.config import Settings
from app.db import db_session, init_db

TZ = ZoneInfo("America/Sao_Paulo")
NOW = datetime(2026, 12, 16, 15, 0, tzinfo=TZ)
ROOT_DIR = Path(__file__).resolve().parent.parent
SCRIPT = ROOT_DIR / "scripts" / "importar_life_log.py"


@pytest.fixture()
def db_path(test_settings: Settings) -> Path:
    init_db(test_settings.db_path)
    return test_settings.db_path


def _at(days_ago: int, hour: int = 10, minute: int = 0) -> str:
    day = NOW.date() - timedelta(days=days_ago)
    return datetime(day.year, day.month, day.day, hour, minute, tzinfo=TZ).isoformat()


def _add(db_path: Path, kind: str, name: str, value=None, when: str | None = None, **kw):
    return lifelog.add_entry(
        db_path, kind, name, value=value, occurred_at=when, base_now=NOW, tz=TZ, **kw
    )


def _wd(days_ago: int) -> str:
    return lifelog.WEEKDAYS[(NOW.date() - timedelta(days=days_ago)).weekday()]


# --- parse_occurred_at ---
@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (None, "2026-12-16T15:00:00-03:00"),
        ("", "2026-12-16T15:00:00-03:00"),
        ("Agora", "2026-12-16T15:00:00-03:00"),
        ("hoje", "2026-12-16T15:00:00-03:00"),
        ("hoje às 9h", "2026-12-16T09:00:00-03:00"),
        ("hoje 14:30", "2026-12-16T14:30:00-03:00"),
        ("ontem", "2026-12-15T12:00:00-03:00"),
        ("ontem às 14h", "2026-12-15T14:00:00-03:00"),
        ("ontem 22:15", "2026-12-15T22:15:00-03:00"),
        ("ontem à noite", "2026-12-15T20:00:00-03:00"),
        ("ontem às 8 da noite", "2026-12-15T20:00:00-03:00"),
        ("anteontem", "2026-12-14T12:00:00-03:00"),
        ("anteontem às 7h30", "2026-12-14T07:30:00-03:00"),
        ("12/12", "2026-12-12T12:00:00-03:00"),
        ("dia 12/12/2026 às 18h", "2026-12-12T18:00:00-03:00"),
        ("2026-12-10T08:00:00Z", "2026-12-10T05:00:00-03:00"),
        ("2026-12-10T08:00:00-02:00", "2026-12-10T07:00:00-03:00"),
        ("2026-12-10 08:00", "2026-12-10T08:00:00-03:00"),
        ("2026-12-10T08:00:00.123", "2026-12-10T08:00:00-03:00"),
        ("2026-12-10", "2026-12-10T12:00:00-03:00"),
        ("2026-12-16", "2026-12-16T15:00:00-03:00"),
        ("hoje às 15h04", "2026-12-16T15:04:00-03:00"),  # dentro da tolerância de 5 min
    ],
)
def test_parse_occurred_at_text_forms(raw, expected) -> None:
    assert lifelog.parse_occurred_at(raw, tz=TZ, base_now=NOW) == expected


def test_parse_occurred_at_datetime_naive_and_aware() -> None:
    naive = datetime(2026, 12, 15, 9, 30)
    utc = datetime(2026, 12, 15, 12, 0, tzinfo=ZoneInfo("UTC"))
    assert lifelog.parse_occurred_at(naive, tz=TZ, base_now=NOW) == "2026-12-15T09:30:00-03:00"
    assert lifelog.parse_occurred_at(utc, tz=TZ, base_now=NOW) == "2026-12-15T09:00:00-03:00"


@pytest.mark.parametrize("raw", ["hoje às 20h", "2026-12-17", "2026-12-16T15:06:00-03:00"])
def test_parse_occurred_at_rejects_future(raw) -> None:
    with pytest.raises(ValueError, match="futuro"):
        lifelog.parse_occurred_at(raw, tz=TZ, base_now=NOW)


@pytest.mark.parametrize("raw", ["semana passada", "31/02", "2026-13-01"])
def test_parse_occurred_at_rejects_unknown_text(raw) -> None:
    with pytest.raises(ValueError):
        lifelog.parse_occurred_at(raw, tz=TZ, base_now=NOW)


# --- add_entry ---
def test_add_entry_defaults_per_kind(db_path: Path) -> None:
    habit = _add(db_path, "habit", "  Meditar  ")
    assert habit["value"] == 1.0
    assert habit["name"] == "Meditar" and habit["name_norm"] == "meditar"
    assert habit["source"] == "chat" and habit["import_key"] is None
    assert habit["occurred_at"] == "2026-12-16T15:00:00-03:00"
    assert habit["created_at"] == "2026-12-16T15:00:00-03:00"

    focus = _add(db_path, "focus", "Leitura", "45", unit="h", when="ontem às 20h")
    assert focus["value"] == 45.0 and focus["unit"] == "min"

    metric = _add(db_path, "metric", "Peso", "81,4", unit="kg", source="tab")
    assert metric["value"] == 81.4 and metric["unit"] == "kg" and metric["source"] == "tab"

    note = _add(db_path, "note", "Humor", 3)
    assert note["value"] is None and note["note"] == "Humor"
    note2 = _add(db_path, "NOTE", "Dia", note="Foi bom")
    assert note2["kind"] == "note" and note2["note"] == "Foi bom"


@pytest.mark.parametrize(
    ("kind", "name", "value", "message"),
    [
        ("sono", "x", None, "Tipo inválido"),
        ("habit", "   ", None, "nome"),
        ("habit", "x" * 121, None, "120"),
        ("habit", "Água", 0, "maior que zero"),
        ("focus", "Leitura", None, "minutos"),
        ("focus", "Leitura", 0, "minutos"),
        ("focus", "Leitura", 721, "minutos"),
        ("metric", "Peso", None, "valor da métrica"),
        ("metric", "Peso", "abc", "numérico"),
        ("metric", "Peso", True, "numérico"),
        ("metric", "Peso", float("nan"), "numérico"),
    ],
)
def test_add_entry_validations(db_path: Path, kind, name, value, message) -> None:
    with pytest.raises(ValueError, match=message):
        _add(db_path, kind, name, value)


def test_add_entry_rejects_bad_source_and_future(db_path: Path) -> None:
    with pytest.raises(ValueError, match="Origem"):
        _add(db_path, "habit", "Meditar", source="api")
    with pytest.raises(ValueError, match="futuro"):
        _add(db_path, "habit", "Meditar", when="hoje às 18h")
    with pytest.raises(ValueError, match="Não entendi"):
        _add(db_path, "habit", "Meditar", when="amanhã")
    assert lifelog.list_entries(db_path, base_now=NOW) == []


def test_import_key_is_idempotent(db_path: Path) -> None:
    first = _add(db_path, "habit", "Meditar", import_key="k1", source="import")
    assert first is not None and first["import_key"] == "k1"
    assert _add(db_path, "habit", "Outro", import_key="k1", source="import") is None
    assert len(lifelog.list_entries(db_path, base_now=NOW)) == 1


# --- list / delete ---
def test_list_entries_filters_and_order(db_path: Path) -> None:
    _add(db_path, "habit", "Meditar", when=_at(10))
    _add(db_path, "habit", "meditar", when=_at(1))
    _add(db_path, "focus", "Leitura", 30, when=_at(0, 9))
    _add(db_path, "metric", "Peso", 80, when=_at(40))

    everything = lifelog.list_entries(db_path, base_now=NOW)
    assert [e["name"] for e in everything] == ["Leitura", "meditar", "Meditar", "Peso"]
    assert [e["name"] for e in lifelog.list_entries(db_path, days=7, base_now=NOW)] == [
        "Leitura",
        "meditar",
    ]
    assert len(lifelog.list_entries(db_path, name="MEDITAR", base_now=NOW)) == 2
    assert len(lifelog.list_entries(db_path, kind="focus", base_now=NOW)) == 1
    assert len(lifelog.list_entries(db_path, limit=1, base_now=NOW)) == 1
    with pytest.raises(ValueError):
        lifelog.list_entries(db_path, kind="sono", base_now=NOW)


def test_delete_entry(db_path: Path) -> None:
    entry = _add(db_path, "habit", "Meditar")
    removed = lifelog.delete_entry(db_path, entry["id"])
    assert removed["id"] == entry["id"]
    assert lifelog.delete_entry(db_path, entry["id"]) is None
    assert lifelog.list_entries(db_path, base_now=NOW) == []


# --- life_stats ---
def test_life_stats_counts_totals_and_bands(db_path: Path) -> None:
    _add(db_path, "focus", "Leitura", 30, when=_at(0, 9))  # manhã, hoje
    _add(db_path, "focus", "Leitura", 60, when=_at(1, 20))  # noite
    _add(db_path, "focus", "Código", 90, when=_at(1, 14))  # tarde
    _add(db_path, "focus", "Leitura", 15, when=_at(3, 7))  # manhã
    _add(db_path, "focus", "Leitura", 45, when=_at(8, 10))  # fora da janela de 7
    _add(db_path, "habit", "Meditar", when=_at(0, 8))

    stats = lifelog.life_stats(db_path, kind="focus", days=7, base_now=NOW)
    assert stats["period"] == {
        "days": 7,
        "start": "2026-12-10T00:00:00-03:00",
        "end": "2026-12-16T15:00:00-03:00",
    }
    assert stats["filters"] == {"kind": "focus", "name": None}
    assert stats["count"] == 4
    assert stats["total_value"] == 195
    assert stats["avg_value"] == 48.75
    assert stats["units"] == ["min"]
    assert stats["days_active"] == 3
    assert stats["by_hour_band"] == {
        "madrugada": {"count": 0, "total": 0.0},
        "manha": {"count": 2, "total": 45.0},
        "tarde": {"count": 1, "total": 90.0},
        "noite": {"count": 1, "total": 60.0},
    }
    assert stats["best_band"] == "tarde"
    assert stats["empty_bands"] == ["madrugada"]
    assert stats["by_weekday"][_wd(1)] == {"count": 2, "total": 150.0}
    assert stats["by_weekday"][_wd(0)] == {"count": 1, "total": 30.0}
    assert sum(v["count"] for v in stats["by_weekday"].values()) == 4
    assert list(stats["by_weekday"]) == list(lifelog.WEEKDAYS)
    assert stats["by_name"] == [
        {"name": "Leitura", "kind": "focus", "count": 3, "total": 105.0},
        {"name": "Código", "kind": "focus", "count": 1, "total": 90.0},
    ]
    assert stats["enough_data"] is False

    wide = lifelog.life_stats(db_path, kind="focus", days=30, base_now=NOW)
    assert wide["count"] == 5 and wide["enough_data"] is True

    only = lifelog.life_stats(db_path, name="leitura", days=7, base_now=NOW)
    assert only["count"] == 3 and only["filters"]["name"] == "leitura"


def test_life_stats_empty(db_path: Path) -> None:
    stats = lifelog.life_stats(db_path, days=7, base_now=NOW)
    assert stats["count"] == 0
    assert stats["total_value"] == 0
    assert stats["avg_value"] is None
    assert stats["best_band"] is None
    assert stats["empty_bands"] == ["madrugada", "manha", "tarde", "noite"]
    assert stats["current_streak"] == 0 and stats["best_streak"] == 0
    assert stats["by_name"] == [] and stats["enough_data"] is False


def test_life_stats_streaks(db_path: Path) -> None:
    # Sequência viva até ontem (hoje sem registro): ontem, anteontem, 3 dias atrás
    for days_ago in (1, 2, 3, 5, 6, 20, 21, 22, 23, 24, 25):
        _add(db_path, "habit", "Meditar", when=_at(days_ago))
    _add(db_path, "habit", "Correr", when=_at(0))

    stats = lifelog.life_stats(db_path, name="Meditar", days=7, base_now=NOW)
    assert stats["current_streak"] == 3
    assert stats["best_streak"] == 3  # dentro da janela: 1-3 (5-6 tem 2)
    month = lifelog.life_stats(db_path, name="Meditar", days=30, base_now=NOW)
    assert month["best_streak"] == 6
    assert month["current_streak"] == 3

    _add(db_path, "habit", "Meditar", when=_at(0))
    assert lifelog.life_stats(db_path, name="Meditar", base_now=NOW)["current_streak"] == 4

    # Sem registro hoje nem ontem: a sequência morreu
    corrida = lifelog.life_stats(db_path, name="Correr", base_now=NOW + timedelta(days=2))
    assert corrida["current_streak"] == 0


def test_life_stats_streak_looks_beyond_window(db_path: Path) -> None:
    for days_ago in range(0, 40):
        _add(db_path, "habit", "Ler", when=_at(days_ago))
    stats = lifelog.life_stats(db_path, days=7, base_now=NOW)
    assert stats["current_streak"] == 40
    assert stats["best_streak"] == 7


@pytest.mark.parametrize("days", [0, 1, 14, 365, "7", True])
def test_life_stats_rejects_days_outside_periods(db_path: Path, days) -> None:
    with pytest.raises(ValueError, match="Período"):
        lifelog.life_stats(db_path, days=days, base_now=NOW)


def test_life_stats_counts_other_offset_in_local_day(db_path: Path) -> None:
    # 02:30Z do dia 10 é 23:30 local do dia 9: fica fora da janela de 7 dias
    lifelog.import_entries(
        db_path,
        [
            {"kind": "habit", "name": "Ler", "occurred_at": "2026-12-10T02:30:00Z"},
            {"kind": "habit", "name": "Ler", "occurred_at": "2026-12-10T03:30:00Z"},
        ],
        tz=TZ,
        base_now=NOW,
    )
    stats = lifelog.life_stats(db_path, days=7, base_now=NOW)
    assert stats["count"] == 1
    assert stats["by_hour_band"]["madrugada"]["count"] == 1


# --- productivity_stats ---
def _insert_task(db_path: Path, title: str, created: str, done: str | None = None, due=None) -> None:
    with db_session(db_path) as conn:
        conn.execute(
            "INSERT INTO tasks (title, due_date, status, created_at, updated_at, completed_at) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (title, due, "done" if done else "pending", created, created, done),
        )


def _insert_reminder(db_path: Path, message: str, at: str, status: str = "pending") -> int:
    with db_session(db_path) as conn:
        cur = conn.execute(
            "INSERT INTO reminders (message, remind_at, status, created_at, updated_at) "
            "VALUES (?, ?, ?, 'x', 'x')",
            (message, at, status),
        )
        return int(cur.lastrowid)


def _insert_alert(db_path: Path, ref_id: int, status: str, created: str, closed: str | None, message="m"):
    with db_session(db_path) as conn:
        conn.execute(
            "INSERT INTO alerts (rule, dedupe_key, title, message, ref_type, ref_id, status, "
            "created_at, closed_at) VALUES ('reminder_due', ?, 'Lembrete', ?, 'reminder', ?, ?, ?, ?)",
            (f"reminder:{ref_id}:{created}:{status}", message, ref_id, status, created, closed),
        )


def test_productivity_stats(db_path: Path) -> None:
    _insert_task(db_path, "Pagar luz", _at(2, 9), done=_at(1, 9))  # 24 h
    _insert_task(db_path, "Lavar carro", _at(3, 10), done=_at(3, 22))  # 12 h
    _insert_task(db_path, "Antiga", _at(20, 10), done=_at(0, 8))  # concluída no período
    _insert_task(db_path, "Comprar pão", _at(1, 10), due="2026-12-15")  # atrasada
    _insert_task(db_path, "Futuro", _at(1, 11), due="2026-12-20")
    _insert_task(db_path, "Velha pendente", _at(30, 11))

    r1 = _insert_reminder(db_path, "Remédio", _at(1, 8), status="done")
    _insert_reminder(db_path, "Ligar", _at(2, 8))  # pendente, venceu na janela
    _insert_reminder(db_path, "Muito antigo", _at(40, 8))  # pendente, fora da janela
    _insert_reminder(db_path, "Amanhã", "2026-12-17T09:00:00-03:00")
    _insert_reminder(db_path, "Hoje mais tarde", _at(0, 18))
    _insert_alert(db_path, r1, "acked", _at(1, 8), _at(1, 8, 5))
    _insert_alert(db_path, r1, "snoozed", _at(2, 8), _at(2, 8, 1))
    _insert_alert(db_path, r1, "snoozed", _at(10, 8), _at(10, 8, 1))  # fora
    _insert_alert(db_path, r1, "pending", _at(0, 8), None)

    _add(db_path, "focus", "Leitura", 30, when=_at(0, 9))
    _add(db_path, "focus", "Leitura", 50, when=_at(6, 9))
    _add(db_path, "focus", "Leitura", 50, when=_at(9, 9))  # fora

    stats = lifelog.productivity_stats(db_path, days=7, base_now=NOW)
    assert stats["period"]["start"] == "2026-12-10T00:00:00-03:00"
    assert stats["tasks"] == {
        "created": 4,
        "completed": 3,
        "completion_rate": 0.75,
        "pending_now": 3,
        "overdue_now": 1,
        "avg_lead_time_hours": round((24 + 12 + 24 * 20 - 2) / 3, 1),
    }
    assert stats["reminders"] == {"due_in_period": 2, "done": 1, "pending_past_due": 2}
    assert stats["alerts"] == {"reminders_snoozed": 1, "reminders_acked": 1}
    assert stats["focus"] == {"minutes": 80, "sessions": 2}


def test_productivity_stats_empty_and_period(db_path: Path) -> None:
    stats = lifelog.productivity_stats(db_path, days=30, base_now=NOW)
    assert stats["tasks"]["completion_rate"] is None
    assert stats["tasks"]["avg_lead_time_hours"] is None
    assert stats["focus"] == {"minutes": 0, "sessions": 0}
    with pytest.raises(ValueError):
        lifelog.productivity_stats(db_path, days=10, base_now=NOW)


def test_productivity_stats_with_real_services(db_path: Path) -> None:
    # Serviços reais gravam com o relógio do sistema: a janela usa o relógio real também
    task = services.create_task(db_path, "Pagar luz")
    services.complete_task(db_path, str(task["id"]))
    services.create_task(db_path, "Outra")
    stats = lifelog.productivity_stats(db_path, days=7)
    assert stats["tasks"]["created"] == 2
    assert stats["tasks"]["completed"] == 1
    assert stats["tasks"]["pending_now"] == 1


# --- activity_timeline ---
def test_activity_timeline_order_types_and_truncation(db_path: Path) -> None:
    _insert_task(db_path, "Pagar luz", _at(3, 9), done=_at(2, 9), due="2026-12-14")
    rid = _insert_reminder(db_path, "Remédio", _at(2, 8), status="done")
    _insert_alert(db_path, rid, "acked", _at(2, 8), _at(2, 8, 10), message="Remédio")
    _insert_alert(db_path, rid, "snoozed", _at(1, 8), _at(1, 8, 2), message="Ligar")
    _add(db_path, "focus", "leitura", 30, when=_at(1, 20))
    _add(db_path, "habit", "Meditar", when=_at(1, 7))
    _add(db_path, "metric", "Peso", 81.5, unit="kg", when=_at(0, 7))
    _add(db_path, "note", "Humor", note="Dia bom", when=_at(0, 8))
    with db_session(db_path) as conn:
        conn.execute(
            "INSERT INTO memories (topic, fact, search_text, created_at, updated_at) "
            "VALUES ('Casa', 'Senha do wifi na geladeira', 'casa senha', ?, ?)",
            (_at(0, 10), _at(0, 10)),
        )
    _add(db_path, "habit", "Antigo", when=_at(20))  # fora da janela

    timeline = lifelog.activity_timeline(db_path, days=7, base_now=NOW)
    events = timeline["events"]
    assert timeline["truncated"] is False
    assert timeline["period"]["days"] == 7
    assert [e["type"] for e in events] == [
        "task_created",
        "reminder_done",
        "task_completed",
        "life_habit",
        "reminder_snoozed",
        "life_focus",
        "life_metric",
        "life_note",
        "memory_saved",
    ]
    assert [e["at"] for e in events] == sorted(e["at"] for e in events)
    titles = {e["type"]: e["title"] for e in events}
    assert titles["task_completed"] == "Concluiu: Pagar luz"
    assert titles["task_created"] == "Criou: Pagar luz"
    assert titles["life_focus"] == "Foco: leitura (30 min)"
    assert titles["life_metric"] == "Métrica: Peso = 81,5 kg"
    assert titles["life_habit"] == "Hábito: Meditar"
    assert titles["reminder_done"] == "Lembrete feito: Remédio"
    assert titles["reminder_snoozed"] == "Adiou: Ligar"
    assert titles["memory_saved"] == "Memória: Casa"
    details = {e["type"]: e["detail"] for e in events}
    assert details["task_created"] == "prazo 14/12"
    assert details["life_note"] == "Dia bom"

    short = lifelog.activity_timeline(db_path, days=7, limit=3, base_now=NOW)
    assert short["truncated"] is True
    assert [e["type"] for e in short["events"]] == ["life_metric", "life_note", "memory_saved"]

    assert len(lifelog.activity_timeline(db_path, days=30, base_now=NOW)["events"]) == 10
    with pytest.raises(ValueError):
        lifelog.activity_timeline(db_path, days=0, base_now=NOW)


# --- life_rules / today_snapshot ---
def test_life_rules(db_path: Path) -> None:
    services.save_memory(db_path, "Regra de foco", "Sem celular antes das 10h")
    services.save_memory(db_path, "Casa", "regra: lixo às terças")  # tópico não é regra
    services.save_memory(db_path, "Regras", "Dormir antes da meia-noite")
    services.save_memory(db_path, "Régua", "não conta")
    assert lifelog.life_rules(db_path) == ["Dormir antes da meia-noite", "Sem celular antes das 10h"]
    assert lifelog.life_rules(db_path, limit=1) == ["Dormir antes da meia-noite"]


def test_today_snapshot(db_path: Path) -> None:
    _add(db_path, "focus", "Leitura", 30, when=_at(0, 9))
    _add(db_path, "focus", "Código", 50, when=_at(0, 13, 10))
    _add(db_path, "focus", "Leitura", 40, when=_at(1, 21))  # ontem
    _add(db_path, "habit", "Meditar", when=_at(0, 7))
    _add(db_path, "habit", "meditar", when=_at(0, 12))
    _add(db_path, "habit", "Água", 2, when=_at(0, 11))
    _add(db_path, "metric", "Peso", 82, unit="kg", when=_at(0, 7))
    _add(db_path, "metric", "Humor", 4, when=_at(0, 8))
    _add(db_path, "metric", "peso", 81.6, unit="kg", when=_at(0, 10))
    _add(db_path, "note", "Ideia", when=_at(0, 14))

    snap = lifelog.today_snapshot(db_path, base_now=NOW)
    assert snap == {
        "date": "2026-12-16",
        "focus_minutes": 80,
        "focus_sessions": 2,
        "last_focus_end": "2026-12-16T14:00:00-03:00",
        "habits_done": ["Meditar", "Água"],
        "metrics": [
            {"name": "Humor", "value": 4.0, "unit": ""},
            {"name": "peso", "value": 81.6, "unit": "kg"},
        ],
        "notes": 1,
    }
    empty = lifelog.today_snapshot(db_path, base_now=NOW + timedelta(days=3))
    assert empty["focus_sessions"] == 0 and empty["last_focus_end"] is None
    assert empty["habits_done"] == [] and empty["metrics"] == [] and empty["notes"] == 0


# --- import_entries ---
def test_import_entries_dry_run_errors_and_reimport(db_path: Path) -> None:
    rows = [
        {"kind": "habit", "name": "Meditar", "occurred_at": "2026-12-15T07:00:00-03:00"},
        {"kind": "focus", "name": "Leitura", "value": "45", "occurred_at": "ontem às 20h"},
        {"kind": "metric", "name": "Peso", "occurred_at": "ontem"},  # sem valor
        {"kind": "habit", "name": "Meditar", "occurred_at": ""},  # sem data
        "não é objeto",
        {"kind": "note", "name": "Humor", "note": "ok", "occurred_at": "12/12", "import_key": "n1"},
        {"kind": "habit", "name": "Meditar", "occurred_at": "2026-12-15T07:00:00-03:00"},  # repetida
    ]
    dry = lifelog.import_entries(db_path, rows, dry_run=True, tz=TZ, base_now=NOW)
    assert dry["inserted"] == 3 and dry["skipped"] == 1
    assert [e["row"] for e in dry["errors"]] == [3, 4, 5]
    assert "métrica" in dry["errors"][0]["error"]
    assert lifelog.list_entries(db_path, base_now=NOW) == []

    real = lifelog.import_entries(db_path, rows, tz=TZ, base_now=NOW)
    assert (real["inserted"], real["skipped"], len(real["errors"])) == (3, 1, 3)
    entries = lifelog.list_entries(db_path, base_now=NOW)
    assert {e["source"] for e in entries} == {"import"}
    habit = next(e for e in entries if e["kind"] == "habit")
    assert habit["import_key"] == lifelog.default_import_key(
        "habit", "meditar", 1.0, "2026-12-15T07:00:00-03:00"
    )
    assert next(e for e in entries if e["kind"] == "note")["import_key"] == "n1"

    again = lifelog.import_entries(db_path, rows, tz=TZ, base_now=NOW)
    assert (again["inserted"], again["skipped"]) == (0, 4)
    again_dry = lifelog.import_entries(db_path, rows, dry_run=True, tz=TZ, base_now=NOW)
    assert (again_dry["inserted"], again_dry["skipped"]) == (0, 4)
    assert len(lifelog.list_entries(db_path, base_now=NOW)) == 3


def _run_script(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, str(SCRIPT), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        cwd=str(ROOT_DIR),
        timeout=60,
    )


def test_script_imports_csv_with_bom_and_semicolon(tmp_path: Path) -> None:
    db_file = tmp_path / "script.db"
    csv_file = tmp_path / "registros.csv"
    csv_file.write_text(
        "kind;name;value;unit;note;occurred_at\n"
        "habit;Meditar;;;;2026-12-01T07:30:00-03:00\n"
        "focus;Leitura;45;min;capítulo 3;2026-12-01 20:00\n"
        "metric;Peso;81,4;kg;;2026-12-02T08:00:00-03:00\n"
        "metric;Peso;;kg;;2026-12-02T09:00:00-03:00\n",
        encoding="utf-8-sig",
    )
    dry = _run_script(str(csv_file), "--db", str(db_file), "--dry-run")
    assert dry.returncode == 1
    assert "inseridos: 3" in dry.stdout and "linha 4:" in dry.stdout
    assert lifelog.list_entries(db_file) == []

    real = _run_script(str(csv_file), "--db", str(db_file))
    assert real.returncode == 1 and "inseridos: 3" in real.stdout
    entries = lifelog.list_entries(db_file)
    assert {e["name"]: e["value"] for e in entries} == {"Meditar": 1.0, "Leitura": 45.0, "Peso": 81.4}
    assert next(e for e in entries if e["name"] == "Leitura")["note"] == "capítulo 3"

    again = _run_script(str(csv_file), "--db", str(db_file))
    assert "inseridos: 0" in again.stdout and "ignorados: 3" in again.stdout


def test_script_imports_json_and_comma_csv(tmp_path: Path) -> None:
    db_file = tmp_path / "script.db"
    json_file = tmp_path / "registros.json"
    json_file.write_text(
        json.dumps(
            [
                {"kind": "focus", "name": "Código", "value": 50, "occurred_at": "2026-12-03T14:00:00-03:00"},
                {"kind": "note", "name": "Ideia", "note": "app de leitura", "occurred_at": "2026-12-03"},
            ]
        ),
        encoding="utf-8",
    )
    ok = _run_script(str(json_file), "--db", str(db_file))
    assert ok.returncode == 0, ok.stdout + ok.stderr
    assert "inseridos: 2" in ok.stdout and "erros: 0" in ok.stdout

    csv_file = tmp_path / "virgula.csv"
    csv_file.write_text(
        "kind,name,value,unit,note,occurred_at,import_key\n"
        "habit,Correr,5,km,,2026-12-04T06:00:00-03:00,corrida-1\n",
        encoding="utf-8",
    )
    ok2 = _run_script(str(csv_file), "--db", str(db_file))
    assert ok2.returncode == 0 and "inseridos: 1" in ok2.stdout
    keys = {e["import_key"] for e in lifelog.list_entries(db_file)}
    assert "corrida-1" in keys and len(keys) == 3

    bad = tmp_path / "ruim.csv"
    bad.write_text("tipo,nome\nhabit,x\n", encoding="utf-8")
    fail = _run_script(str(bad), "--db", str(db_file))
    assert fail.returncode == 1 and "Cabeçalho" in fail.stdout


def test_window_start_respects_day_boundary() -> None:
    start, end = lifelog._window(1, TZ, NOW)
    assert start == datetime(2026, 12, 16, 0, 0, tzinfo=TZ) and end == NOW
    start90, _ = lifelog._window(90, TZ, NOW)
    assert start90.date() == date(2026, 9, 18)


def test_tab_input_limits_match_server_limits() -> None:
    # O cartão "Registro rápido" corta o texto no limite do servidor: um valor que o campo
    # aceita nunca volta como 400 ("A unidade deve ter até 20 caracteres")
    js = (ROOT_DIR / "static" / "js" / "tabs.js").read_text(encoding="utf-8")
    limits = {
        name: int(value)
        for name, value in re.findall(r"\b(nameIn|hName|oName|oUnit|oNote)\.maxLength = (\d+);", js)
    }
    assert limits == {
        "nameIn": lifelog.NAME_MAX,
        "hName": lifelog.NAME_MAX,
        "oName": lifelog.NAME_MAX,
        "oUnit": lifelog.UNIT_MAX,
        "oNote": lifelog.NOTE_MAX,
    }
