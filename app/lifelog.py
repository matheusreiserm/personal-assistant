"""Registros de vida (hábitos, foco, métricas, notas) e estatísticas do agente "vida".

Camada só de dados: SQL parametrizado, uma conexão por operação e datas no fuso local
(America/Sao_Paulo). Toda função que depende de "agora" aceita ``base_now`` para que
testes e chamadores usem um relógio fixo.

Janelas de período: ``days=N`` cobre de 00:00 local de hoje-(N-1) até agora. Cada
registro conta no dia/hora locais de ``occurred_at``. As datas são comparadas já
convertidas para o fuso (o SQL só pré-filtra com folga de um dia), então registros
importados com outro offset entram no dia certo.
"""

from __future__ import annotations

import hashlib
import math
import re
import sqlite3
from collections import Counter
from collections.abc import Iterable, Mapping
from datetime import date, datetime, time, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from app.db import db_session
from app.services import DEFAULT_TZ, PT_HOUR_WORDS, _extract_pt_time, normalize_text

KINDS = ("habit", "focus", "metric", "note")
SOURCES = ("chat", "tab", "import")
PERIODS = (7, 30, 90)
HOUR_BANDS = (("madrugada", 0, 6), ("manha", 6, 12), ("tarde", 12, 18), ("noite", 18, 24))
WEEKDAYS = ("seg", "ter", "qua", "qui", "sex", "sab", "dom")

NAME_MAX = 120
UNIT_MAX = 20
NOTE_MAX = 2000
IMPORT_KEY_MAX = 200
FOCUS_MAX_MIN = 720
FUTURE_TOLERANCE = timedelta(minutes=5)
STREAK_LOOKBACK_DAYS = 365
ENOUGH_DATA = 5
TIMELINE_MAX_DAYS = 90
TIMELINE_MAX_LIMIT = 500
LIST_MAX_LIMIT = 500

# Horário presumido quando só o período do dia é dito ("ontem à noite")
_PERIOD_DEFAULT_TIME = (
    ("madrugada", time(3, 0)),
    ("manha", time(9, 0)),
    ("tarde", time(15, 0)),
    ("noite", time(20, 0)),
)
_KIND_LABELS = {"habit": "Hábito", "focus": "Foco", "metric": "Métrica", "note": "Nota"}


# --- Datas ---
def _now(tz: ZoneInfo, base_now: datetime | None) -> datetime:
    if base_now is None:
        return datetime.now(tz)
    aware = base_now if base_now.tzinfo else base_now.replace(tzinfo=tz)
    return aware.astimezone(tz)


def _iso(dt: datetime) -> str:
    return dt.isoformat(timespec="seconds")


def _parse_stored(raw: Any, tz: ZoneInfo) -> datetime | None:
    """Lê um timestamp gravado (ISO, com ou sem offset); None se vazio ou inválido."""
    if not raw:
        return None
    try:
        dt = datetime.fromisoformat(str(raw).strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    return (dt if dt.tzinfo else dt.replace(tzinfo=tz)).astimezone(tz)


def _has_explicit_time(norm: str) -> bool:
    if re.search(r"\d", norm):
        return True
    return any(re.search(rf"\b{re.escape(word)}\b", norm) for word in PT_HOUR_WORDS)


def _time_from_rest(rest: str) -> time | None:
    """Hora dita depois do dia ("às 14h", "14:30", "à noite"); None se não houver."""
    rest = rest.strip()
    if not rest:
        return None
    if _has_explicit_time(rest):
        return _extract_pt_time(rest)
    for word, default in _PERIOD_DEFAULT_TIME:
        if re.search(rf"\b{word}\b", rest):
            return default
    return None


def _day_with_time(day: date, rest: str, ref: datetime, tz: ZoneInfo) -> datetime:
    parsed = _time_from_rest(rest)
    if parsed is None:
        # Sem hora: hoje vira "agora"; outro dia vira meio-dia (meio do dia, neutro)
        if day == ref.date():
            return ref
        parsed = time(12, 0)
    return datetime.combine(day, parsed, tzinfo=tz)


_ISO_RE = re.compile(
    r"^\d{4}-\d{2}-\d{2}(?:[T ]\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?)?(?:Z|[+-]\d{2}:?\d{2})?$"
)
_RELATIVE_RE = re.compile(r"^(hoje|ontem|anteontem)\b(.*)$")
_BR_DATE_RE = re.compile(r"^(?:dia\s+)?(\d{1,2})/(\d{1,2})(?:/(\d{2,4}))?\b(.*)$")


def parse_occurred_at(
    raw: str | datetime | None,
    tz: ZoneInfo = DEFAULT_TZ,
    base_now: datetime | None = None,
) -> str:
    """Converte o momento de um registro em ISO-8601 com segundos e offset local.

    Aceita: None, "" ou "agora" (agora); datetime (sem fuso = fuso local); ISO com Z,
    offset ou sem fuso (data sozinha = meio-dia, ou agora se for hoje); "hoje", "ontem",
    "anteontem" e "DD/MM[/AAAA]", cada um com hora opcional ("às 14h", "14:30", "à noite").
    Sem hora, "hoje" vira agora e os outros dias, 12:00. Recusa mais de 5 min no futuro.
    """
    ref = _now(tz, base_now)
    if isinstance(raw, datetime):
        result = (raw if raw.tzinfo else raw.replace(tzinfo=tz)).astimezone(tz)
    else:
        text = (raw or "").strip()
        norm = normalize_text(text)
        result = _parse_occurred_text(text, norm, ref, tz)
    if result - ref > FUTURE_TOLERANCE:
        raise ValueError("O registro não pode ficar no futuro.")
    return _iso(result)


def _parse_occurred_text(text: str, norm: str, ref: datetime, tz: ZoneInfo) -> datetime:
    if norm in {"", "agora", "agorinha", "now", "agora mesmo"}:
        return ref
    if _ISO_RE.match(text):
        try:
            dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
        except ValueError as exc:
            raise ValueError(f"Data/hora inválida: '{text}'.") from exc
        if len(text) == 10:  # só a data
            return _day_with_time(dt.date(), "", ref, tz)
        return (dt if dt.tzinfo else dt.replace(tzinfo=tz)).astimezone(tz)

    m_rel = _RELATIVE_RE.match(norm)
    if m_rel:
        offset = {"hoje": 0, "ontem": 1, "anteontem": 2}[m_rel.group(1)]
        return _day_with_time(ref.date() - timedelta(days=offset), m_rel.group(2), ref, tz)

    m_br = _BR_DATE_RE.match(norm)
    if m_br:
        year = int(m_br.group(3)) if m_br.group(3) else ref.year
        if year < 100:
            year += 2000
        try:
            day = date(year, int(m_br.group(2)), int(m_br.group(1)))
        except ValueError as exc:
            raise ValueError(f"Data inválida: '{text}'.") from exc
        return _day_with_time(day, m_br.group(4), ref, tz)

    raise ValueError(
        f"Não entendi quando foi: '{text}'. Use agora, hoje, ontem, anteontem (com hora "
        "opcional, ex.: 'ontem às 14h'), DD/MM ou data ISO."
    )


def _window(days: int, tz: ZoneInfo, base_now: datetime | None) -> tuple[datetime, datetime]:
    now = _now(tz, base_now)
    start_day = now.date() - timedelta(days=days - 1)
    return datetime.combine(start_day, time(0, 0), tzinfo=tz), now


def _period(days: int, start: datetime, end: datetime) -> dict[str, Any]:
    return {"days": days, "start": _iso(start), "end": _iso(end)}


def _prefilter(start: datetime) -> str:
    """Limite textual com folga de um dia para pré-filtrar no SQL (offsets diferentes)."""
    return (start - timedelta(days=1)).date().isoformat()


def _check_period(days: Any) -> int:
    if isinstance(days, bool) or not isinstance(days, int) or days not in PERIODS:
        raise ValueError("Período inválido. Use 7, 30 ou 90 dias.")
    return days


# --- Validação ---
def _coerce_value(value: Any) -> float | None:
    if value is None:
        return None
    if isinstance(value, bool):
        raise ValueError("Valor numérico inválido.")
    if isinstance(value, str):
        text = value.strip().replace(" ", "")
        if not text:
            return None
        if "," in text:
            text = text.replace(".", "").replace(",", ".")
        try:
            number = float(text)
        except ValueError as exc:
            raise ValueError(f"Valor numérico inválido: '{value}'.") from exc
    elif isinstance(value, (int, float)):
        number = float(value)
    else:
        raise ValueError("Valor numérico inválido.")
    if not math.isfinite(number):
        raise ValueError("Valor numérico inválido.")
    return number


def _validate_entry(
    kind: Any,
    name: Any,
    value: Any,
    unit: Any,
    note: Any,
    source: Any,
    import_key: Any,
) -> dict[str, Any]:
    """Normaliza e valida os campos de um registro (sem a data); ValueError em pt-BR."""
    clean_kind = str(kind or "").strip().lower()
    if clean_kind not in KINDS:
        raise ValueError(f"Tipo inválido: '{kind}'. Use habit, focus, metric ou note.")
    clean_name = re.sub(r"\s+", " ", str(name or "")).strip()
    if not clean_name:
        raise ValueError("O nome do registro é obrigatório.")
    if len(clean_name) > NAME_MAX:
        raise ValueError(f"O nome deve ter até {NAME_MAX} caracteres.")
    clean_unit = str(unit or "").strip()
    if len(clean_unit) > UNIT_MAX:
        raise ValueError(f"A unidade deve ter até {UNIT_MAX} caracteres.")
    clean_note = str(note or "").strip()
    clean_source = str(source or "").strip().lower()
    if clean_source not in SOURCES:
        raise ValueError("Origem inválida. Use chat, tab ou import.")
    clean_key = str(import_key).strip() if import_key is not None else ""
    if len(clean_key) > IMPORT_KEY_MAX:
        raise ValueError(f"A chave de importação deve ter até {IMPORT_KEY_MAX} caracteres.")

    number = _coerce_value(value)
    if clean_kind == "habit":
        number = 1.0 if number is None else number
        if number <= 0:
            raise ValueError("O valor do hábito deve ser maior que zero.")
    elif clean_kind == "focus":
        if number is None or not 1 <= number <= FOCUS_MAX_MIN:
            raise ValueError(f"Informe a duração do foco em minutos (1 a {FOCUS_MAX_MIN}).")
        clean_unit = "min"
    elif clean_kind == "metric":
        if number is None:
            raise ValueError("Informe o valor da métrica.")
    else:  # note: o texto é a nota; sem nota, o próprio nome serve de texto
        number = None
        clean_note = clean_note or clean_name
    if len(clean_note) > NOTE_MAX:
        raise ValueError(f"A nota deve ter até {NOTE_MAX} caracteres.")

    return {
        "kind": clean_kind,
        "name": clean_name,
        "name_norm": normalize_text(clean_name),
        "value": number,
        "unit": clean_unit,
        "note": clean_note,
        "source": clean_source,
        "import_key": clean_key or None,
    }


def _insert(conn: sqlite3.Connection, fields: dict[str, Any], created_at: str) -> int | None:
    """Grava um registro já validado; None se a import_key já existia."""
    cur = conn.execute(
        """
        INSERT INTO life_log
            (kind, name, name_norm, value, unit, note, occurred_at, source, import_key, created_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(import_key) DO NOTHING
        """,
        (
            fields["kind"],
            fields["name"],
            fields["name_norm"],
            fields["value"],
            fields["unit"],
            fields["note"],
            fields["occurred_at"],
            fields["source"],
            fields["import_key"],
            created_at,
        ),
    )
    return int(cur.lastrowid) if cur.rowcount == 1 else None


# --- CRUD ---
def add_entry(
    db_path: Path | str,
    kind: str,
    name: str,
    value: float | int | str | None = None,
    unit: str = "",
    note: str = "",
    occurred_at: str | datetime | None = None,
    source: str = "chat",
    import_key: str | None = None,
    tz: ZoneInfo = DEFAULT_TZ,
    base_now: datetime | None = None,
) -> dict[str, Any] | None:
    """Grava um registro de vida e o devolve; None se a import_key já existir."""
    fields = _validate_entry(kind, name, value, unit, note, source, import_key)
    fields["occurred_at"] = parse_occurred_at(occurred_at, tz=tz, base_now=base_now)
    created_at = _iso(_now(tz, base_now))
    with db_session(db_path) as conn:
        new_id = _insert(conn, fields, created_at)
        if new_id is None:
            return None
        row = conn.execute("SELECT * FROM life_log WHERE id = ?", (new_id,)).fetchone()
    return dict(row)


def _filters_sql(kind: str | None, name: str | None) -> tuple[list[str], list[Any]]:
    clauses: list[str] = []
    params: list[Any] = []
    if kind:
        clean_kind = kind.strip().lower()
        if clean_kind not in KINDS:
            raise ValueError(f"Tipo inválido: '{kind}'. Use habit, focus, metric ou note.")
        clauses.append("kind = ?")
        params.append(clean_kind)
    if name and normalize_text(name):
        clauses.append("name_norm = ?")
        params.append(normalize_text(name))
    return clauses, params


def _fetch_entries(
    db_path: Path | str,
    kind: str | None,
    name: str | None,
    start: datetime | None,
    end: datetime,
    tz: ZoneInfo,
) -> list[dict[str, Any]]:
    """Registros entre start e o fim do dia de end (local), em ordem cronológica.

    O fim vai até 23:59 do dia de end para incluir os registros da tolerância de 5 min.
    Cada dict ganha a chave auxiliar "_dt" (datetime local).
    """
    clauses, params = _filters_sql(kind, name)
    if start is not None:
        clauses.append("occurred_at >= ?")
        params.append(_prefilter(start))
    where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    with db_session(db_path) as conn:
        rows = conn.execute(f"SELECT * FROM life_log {where_sql}", params).fetchall()
    last_day = end.date()
    result: list[dict[str, Any]] = []
    for row in rows:
        dt = _parse_stored(row["occurred_at"], tz)
        if dt is None or dt.date() > last_day or (start is not None and dt < start):
            continue
        item = dict(row)
        item["_dt"] = dt
        result.append(item)
    result.sort(key=lambda e: (e["_dt"], e["id"]))
    return result


def _public(entry: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in entry.items() if not k.startswith("_")}


def list_entries(
    db_path: Path | str,
    kind: str | None = None,
    name: str | None = None,
    days: int | None = None,
    limit: int = 100,
    tz: ZoneInfo = DEFAULT_TZ,
    base_now: datetime | None = None,
) -> list[dict[str, Any]]:
    """Registros mais recentes primeiro; days (>= 1) limita à janela de N dias locais."""
    limit = max(1, min(LIST_MAX_LIMIT, int(limit)))
    now = _now(tz, base_now)
    start = None
    if days is not None:
        if int(days) < 1:
            raise ValueError("O número de dias deve ser pelo menos 1.")
        start, now = _window(int(days), tz, base_now)
    entries = _fetch_entries(db_path, kind, name, start, now, tz)
    entries.reverse()
    return [_public(e) for e in entries[:limit]]


def delete_entry(db_path: Path | str, entry_id: int) -> dict[str, Any] | None:
    """Apaga um registro por ID e o devolve; None se não existir."""
    with db_session(db_path) as conn:
        row = conn.execute("SELECT * FROM life_log WHERE id = ?", (int(entry_id),)).fetchone()
        if not row:
            return None
        conn.execute("DELETE FROM life_log WHERE id = ?", (int(entry_id),))
    return dict(row)


# --- Estatísticas ---
def _band_of(hour: int) -> str:
    for band, lo, hi in HOUR_BANDS:
        if lo <= hour < hi:
            return band
    return HOUR_BANDS[-1][0]


def _round(value: float) -> float:
    return round(value, 2)


def _longest_run(days: set[date]) -> int:
    best = 0
    for day in days:
        if day - timedelta(days=1) in days:
            continue  # não é início de sequência
        length = 1
        while day + timedelta(days=length) in days:
            length += 1
        best = max(best, length)
    return best


def _current_streak(active: set[date], today: date) -> int:
    """Dias seguidos com registro até hoje, ou até ontem se hoje ainda está vazio."""
    cursor = today if today in active else today - timedelta(days=1)
    streak = 0
    while cursor in active and streak < STREAK_LOOKBACK_DAYS:
        streak += 1
        cursor -= timedelta(days=1)
    return streak


def life_stats(
    db_path: Path | str,
    kind: str | None = None,
    name: str | None = None,
    days: int = 7,
    tz: ZoneInfo = DEFAULT_TZ,
    base_now: datetime | None = None,
) -> dict[str, Any]:
    """Estatísticas dos registros de vida na janela de 7, 30 ou 90 dias.

    Simplificação: uma sessão de foco conta inteira na faixa de horário em que começou
    (90 min a partir de 11:30 somam 90 na "manha").
    """
    days = _check_period(days)
    start, now = _window(days, tz, base_now)
    entries = _fetch_entries(db_path, kind, name, start, now, tz)

    by_weekday = {wd: {"count": 0, "total": 0.0} for wd in WEEKDAYS}
    by_band = {band: {"count": 0, "total": 0.0} for band, _, _ in HOUR_BANDS}
    groups: dict[tuple[str, str], dict[str, Any]] = {}
    values: list[float] = []
    units: set[str] = set()
    active: set[date] = set()
    for e in entries:
        dt: datetime = e["_dt"]
        val = float(e["value"]) if e["value"] is not None else None
        amount = val if val is not None else 0.0
        if val is not None:
            values.append(val)
        if e["unit"]:
            units.add(e["unit"])
        active.add(dt.date())
        slot_w = by_weekday[WEEKDAYS[dt.weekday()]]
        slot_w["count"] += 1
        slot_w["total"] += amount
        slot_b = by_band[_band_of(dt.hour)]
        slot_b["count"] += 1
        slot_b["total"] += amount
        group = groups.setdefault(
            (e["kind"], e["name_norm"]), {"name": e["name"], "kind": e["kind"], "count": 0, "total": 0.0}
        )
        group["name"] = e["name"]  # grafia mais recente
        group["count"] += 1
        group["total"] += amount

    for slot in (*by_weekday.values(), *by_band.values()):
        slot["total"] = _round(slot["total"])
    by_name = sorted(groups.values(), key=lambda g: (-g["count"], -g["total"], g["name"].lower()))
    for group in by_name:
        group["total"] = _round(group["total"])

    best_band = None
    if entries:
        # Empate: o maior número de registros; persistindo, a primeira faixa do dia
        best_band = max(
            (band for band, _, _ in HOUR_BANDS),
            key=lambda b: (by_band[b]["total"], by_band[b]["count"], -_band_index(b)),
        )

    streak_entries = _fetch_entries(
        db_path,
        kind,
        name,
        datetime.combine(now.date() - timedelta(days=STREAK_LOOKBACK_DAYS), time(0, 0), tzinfo=tz),
        now,
        tz,
    )
    streak_days = {e["_dt"].date() for e in streak_entries}

    return {
        "period": _period(days, start, now),
        "filters": {"kind": kind.strip().lower() if kind else None, "name": name or None},
        "count": len(entries),
        "total_value": _round(sum(values)),
        "avg_value": _round(sum(values) / len(values)) if values else None,
        "units": sorted(units),
        "days_active": len(active),
        "current_streak": _current_streak(streak_days, now.date()),
        "best_streak": _longest_run(active),
        "by_weekday": by_weekday,
        "by_hour_band": by_band,
        "best_band": best_band,
        "empty_bands": [band for band, _, _ in HOUR_BANDS if by_band[band]["count"] == 0],
        "by_name": by_name[:10],
        "enough_data": len(entries) >= ENOUGH_DATA,
    }


def _band_index(band: str) -> int:
    return [b for b, _, _ in HOUR_BANDS].index(band)


def _in_window(raw: Any, start: datetime, end: datetime, tz: ZoneInfo) -> datetime | None:
    dt = _parse_stored(raw, tz)
    return dt if dt is not None and start <= dt <= end else None


def productivity_stats(
    db_path: Path | str,
    days: int = 7,
    tz: ZoneInfo = DEFAULT_TZ,
    base_now: datetime | None = None,
) -> dict[str, Any]:
    """Tarefas, lembretes, alertas e foco na janela (somente leitura).

    completion_rate = concluídas no período / criadas no período; pode passar de 1.0
    quando se concluem tarefas criadas antes da janela.
    """
    days = _check_period(days)
    start, now = _window(days, tz, base_now)
    since = _prefilter(start)
    today_iso = now.date().isoformat()
    with db_session(db_path) as conn:
        tasks = conn.execute(
            "SELECT created_at, completed_at, status FROM tasks "
            "WHERE created_at >= ? OR completed_at >= ?",
            (since, since),
        ).fetchall()
        pending_now, overdue_now = conn.execute(
            "SELECT COUNT(*), COALESCE(SUM(CASE WHEN due_date IS NOT NULL AND due_date < ? "
            "THEN 1 ELSE 0 END), 0) FROM tasks WHERE status = 'pending'",
            (today_iso,),
        ).fetchone()
        reminders = conn.execute(
            "SELECT remind_at, status FROM reminders WHERE remind_at >= ? OR status = 'pending'",
            (since,),
        ).fetchall()
        alerts = conn.execute(
            "SELECT status, created_at FROM alerts WHERE rule = 'reminder_due' "
            "AND status IN ('snoozed', 'acked') AND created_at >= ?",
            (since,),
        ).fetchall()
    focus = _fetch_entries(db_path, "focus", None, start, now, tz)

    created = sum(1 for t in tasks if _in_window(t["created_at"], start, now, tz))
    lead_hours: list[float] = []
    completed = 0
    for t in tasks:
        done_at = _in_window(t["completed_at"], start, now, tz) if t["status"] == "done" else None
        if done_at is None:
            continue
        completed += 1
        created_at = _parse_stored(t["created_at"], tz)
        if created_at is not None:
            lead_hours.append(max(0.0, (done_at - created_at).total_seconds() / 3600))

    due_in_period = [r for r in reminders if _in_window(r["remind_at"], start, now, tz)]
    pending_past_due = 0
    for r in reminders:
        at = _parse_stored(r["remind_at"], tz)
        if r["status"] == "pending" and at is not None and at < now:
            pending_past_due += 1

    alert_counts = Counter(
        a["status"] for a in alerts if _in_window(a["created_at"], start, now, tz)
    )
    return {
        "period": _period(days, start, now),
        "tasks": {
            "created": created,
            "completed": completed,
            "completion_rate": _round(completed / created) if created else None,
            "pending_now": int(pending_now),
            "overdue_now": int(overdue_now),
            "avg_lead_time_hours": (
                round(sum(lead_hours) / len(lead_hours), 1) if lead_hours else None
            ),
        },
        "reminders": {
            "due_in_period": len(due_in_period),
            "done": sum(1 for r in due_in_period if r["status"] == "done"),
            "pending_past_due": pending_past_due,
        },
        "alerts": {
            "reminders_snoozed": alert_counts.get("snoozed", 0),
            "reminders_acked": alert_counts.get("acked", 0),
        },
        "focus": {
            "minutes": _round(sum(float(e["value"] or 0) for e in focus)),
            "sessions": len(focus),
        },
    }


def _fmt_number(value: Any) -> str:
    if value is None:
        return ""
    number = float(value)
    text = f"{int(number)}" if number.is_integer() else f"{number:.2f}".rstrip("0")
    return text.replace(".", ",")


def _short(text: str, size: int = 120) -> str:
    clean = re.sub(r"\s+", " ", text or "").strip()
    return clean if len(clean) <= size else clean[: size - 1].rstrip() + "…"


def _life_event(e: dict[str, Any]) -> dict[str, Any]:
    kind, name = e["kind"], e["name"]
    amount = _fmt_number(e["value"])
    unit = f" {e['unit']}" if e["unit"] else ""
    if kind == "focus":
        title = f"Foco: {name} ({amount} min)"
    elif kind == "metric":
        title = f"Métrica: {name} = {amount}{unit}"
    elif kind == "habit":
        title = f"Hábito: {name}" + (f" ({amount}{unit})" if float(e["value"] or 1) != 1 else "")
    else:
        title = f"Nota: {name}"
    detail = _short(e["note"]) if e["note"] and e["note"] != name else ""
    return {"at": _iso(e["_dt"]), "type": f"life_{kind}", "title": title, "detail": detail}


def activity_timeline(
    db_path: Path | str,
    days: int = 7,
    limit: int = 100,
    tz: ZoneInfo = DEFAULT_TZ,
    base_now: datetime | None = None,
) -> dict[str, Any]:
    """Linha do tempo da janela (1–90 dias) em ordem cronológica.

    Passando de limit (1–500), ficam os eventos MAIS RECENTES e truncated=True.
    """
    if isinstance(days, bool) or not isinstance(days, int) or not 1 <= days <= TIMELINE_MAX_DAYS:
        raise ValueError(f"Período inválido. Use de 1 a {TIMELINE_MAX_DAYS} dias.")
    limit = max(1, min(TIMELINE_MAX_LIMIT, int(limit)))
    start, now = _window(days, tz, base_now)
    since = _prefilter(start)
    with db_session(db_path) as conn:
        tasks = conn.execute(
            "SELECT title, due_date, status, created_at, completed_at FROM tasks "
            "WHERE created_at >= ? OR completed_at >= ?",
            (since, since),
        ).fetchall()
        alerts = conn.execute(
            "SELECT status, message, closed_at FROM alerts WHERE rule = 'reminder_due' "
            "AND status IN ('acked', 'snoozed') AND closed_at >= ?",
            (since,),
        ).fetchall()
        memories = conn.execute(
            "SELECT topic, fact, created_at FROM memories WHERE created_at >= ?", (since,)
        ).fetchall()

    events: list[tuple[datetime, int, dict[str, Any]]] = []

    def push(dt: datetime | None, event: dict[str, Any]) -> None:
        if dt is not None:
            events.append((dt, len(events), {"at": _iso(dt), **event}))

    for t in tasks:
        due = f"prazo {t['due_date'][8:10]}/{t['due_date'][5:7]}" if t["due_date"] else ""
        push(
            _in_window(t["created_at"], start, now, tz),
            {"type": "task_created", "title": f"Criou: {_short(t['title'], 80)}", "detail": due},
        )
        if t["status"] == "done":
            push(
                _in_window(t["completed_at"], start, now, tz),
                {"type": "task_completed", "title": f"Concluiu: {_short(t['title'], 80)}", "detail": ""},
            )
    for a in alerts:
        done = a["status"] == "acked"
        push(
            _in_window(a["closed_at"], start, now, tz),
            {
                "type": "reminder_done" if done else "reminder_snoozed",
                "title": f"{'Lembrete feito' if done else 'Adiou'}: {_short(a['message'], 80)}",
                "detail": "",
            },
        )
    for m in memories:
        push(
            _in_window(m["created_at"], start, now, tz),
            {"type": "memory_saved", "title": f"Memória: {_short(m['topic'], 80)}", "detail": _short(m["fact"])},
        )
    for e in _fetch_entries(db_path, None, None, start, now, tz):
        event = _life_event(e)
        push(e["_dt"], {k: v for k, v in event.items() if k != "at"})

    events.sort(key=lambda item: (item[0], item[1]))
    truncated = len(events) > limit
    kept = events[-limit:] if truncated else events
    return {
        "period": _period(days, start, now),
        "events": [item[2] for item in kept],
        "truncated": truncated,
    }


def life_rules(db_path: Path | str, limit: int = 10) -> list[str]:
    """Fatos das memórias cujo tópico normalizado começa com "regra" (recentes primeiro)."""
    limit = max(1, int(limit))
    with db_session(db_path) as conn:
        rows = conn.execute(
            "SELECT topic, fact FROM memories WHERE search_text LIKE 'regra%' ORDER BY id DESC"
        ).fetchall()
    facts = [r["fact"] for r in rows if normalize_text(r["topic"]).startswith("regra")]
    return facts[:limit]


def today_snapshot(
    db_path: Path | str,
    tz: ZoneInfo = DEFAULT_TZ,
    base_now: datetime | None = None,
) -> dict[str, Any]:
    """Resumo de hoje: foco, hábitos feitos, última métrica de cada nome e notas."""
    start, now = _window(1, tz, base_now)
    entries = _fetch_entries(db_path, None, None, start, now, tz)
    focus = [e for e in entries if e["kind"] == "focus"]
    last_focus_end = None
    if focus:
        last = focus[-1]
        last_focus_end = _iso(last["_dt"] + timedelta(minutes=float(last["value"] or 0)))
    habits: dict[str, str] = {}
    metrics: dict[str, dict[str, Any]] = {}
    for e in entries:
        if e["kind"] == "habit":
            habits.setdefault(e["name_norm"], e["name"])
        elif e["kind"] == "metric":
            metrics.pop(e["name_norm"], None)  # reinsere para ficar na ordem do mais recente
            metrics[e["name_norm"]] = {"name": e["name"], "value": e["value"], "unit": e["unit"]}
    return {
        "date": now.date().isoformat(),
        "focus_minutes": _round(sum(float(e["value"] or 0) for e in focus)),
        "focus_sessions": len(focus),
        "last_focus_end": last_focus_end,
        "habits_done": list(habits.values()),
        "metrics": list(metrics.values()),
        "notes": sum(1 for e in entries if e["kind"] == "note"),
    }


# --- Importação ---
def default_import_key(kind: str, name_norm: str, value: float | None, occurred_at: str) -> str:
    """Chave estável de uma linha importada: sha1 de "kind|name_norm|value|occurred_at"."""
    raw = f"{kind}|{name_norm}|{value}|{occurred_at}"
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()


def import_entries(
    db_path: Path | str,
    rows: Iterable[Mapping[str, Any]],
    dry_run: bool = False,
    tz: ZoneInfo = DEFAULT_TZ,
    base_now: datetime | None = None,
) -> dict[str, Any]:
    """Importa registros (source='import') de forma idempotente.

    Cada linha precisa de kind, name e occurred_at (value, unit, note e import_key
    opcionais). Sem import_key, usa default_import_key com o valor já normalizado
    (ex.: hábito sem valor vira 1.0). Linhas com chave já gravada, ou repetida no
    próprio lote, contam como "skipped". Uma linha inválida vira erro (row = posição
    1-based) e não impede as outras. dry_run valida e conta sem gravar.
    """
    inserted = skipped = 0
    errors: list[dict[str, Any]] = []
    created_at = _iso(_now(tz, base_now))
    seen: set[str] = set()
    with db_session(db_path) as conn:
        for index, row in enumerate(rows, start=1):
            try:
                if not isinstance(row, Mapping):
                    raise ValueError("Linha não é um objeto com campos.")
                raw_when = row.get("occurred_at")
                if raw_when is None or not str(raw_when).strip():
                    raise ValueError("occurred_at é obrigatório na importação.")
                fields = _validate_entry(
                    row.get("kind"),
                    row.get("name"),
                    row.get("value"),
                    row.get("unit"),
                    row.get("note"),
                    "import",
                    row.get("import_key"),
                )
                fields["occurred_at"] = parse_occurred_at(str(raw_when), tz=tz, base_now=base_now)
                if fields["import_key"] is None:
                    fields["import_key"] = default_import_key(
                        fields["kind"], fields["name_norm"], fields["value"], fields["occurred_at"]
                    )
            except ValueError as exc:
                errors.append({"row": index, "error": str(exc)})
                continue

            key = fields["import_key"]
            if key in seen:
                skipped += 1
                continue
            seen.add(key)
            if dry_run:
                exists = conn.execute(
                    "SELECT 1 FROM life_log WHERE import_key = ?", (key,)
                ).fetchone()
                if exists:
                    skipped += 1
                else:
                    inserted += 1
                continue
            try:
                new_id = _insert(conn, fields, created_at)
            except sqlite3.Error as exc:
                errors.append({"row": index, "error": f"Falha ao gravar: {exc}"})
                continue
            if new_id is None:
                skipped += 1
            else:
                inserted += 1
        if dry_run:
            conn.rollback()
    return {"inserted": inserted, "skipped": skipped, "errors": errors}
