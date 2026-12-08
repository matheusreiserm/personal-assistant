"""Vigia: regras fixas (sem IA) que geram alertas proativos em segundo plano.

As regras são funções puras: recebem dados e o relógio e devolvem rascunhos de alerta.
tick() faz a leitura e a gravação. A dedupe_key única torna o tick idempotente: rodar
de novo, ou reiniciar o servidor, nunca duplica um alerta.
"""

from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Callable

from app import services, telemetry
from app.config import Settings
from app.db import db_session

logger = logging.getLogger("assistant.watchdog")

WATCHDOG_AGENT_ID = "vigia"
LAST_TICK_KEY = "watchdog_last_tick"
LATE_AFTER = timedelta(minutes=15)
STUCK_RUN_AFTER = timedelta(minutes=10)
LLM_ERROR_MIN_RUNS = 3
LLM_ERROR_RATIO = 0.5
DIGEST_ITEMS_PER_SECTION = 5


@dataclass(frozen=True, slots=True)
class AlertDraft:
    rule: str
    dedupe_key: str
    title: str
    message: str
    ref_type: str | None = None
    ref_id: int | None = None


@dataclass(frozen=True, slots=True)
class HealthFinding:
    code: str
    message: str
    alert: bool = True  # False: aparece só no resumo do dia e no Diagnóstico


def _fmt_day(iso_date: str) -> str:
    return f"{date.fromisoformat(iso_date[:10]):%d/%m}"


def _join_capped(items: list[str], limit: int = DIGEST_ITEMS_PER_SECTION) -> str:
    shown = "; ".join(items[:limit])
    extra = len(items) - limit
    return shown + (f" (+{extra})" if extra > 0 else "")


def _overdue(tasks: list[dict[str, Any]], today_iso: str) -> list[dict[str, Any]]:
    late = [
        t for t in tasks
        if t.get("status") == "pending" and t.get("due_date") and t["due_date"] < today_iso
    ]
    return sorted(late, key=lambda t: (t["due_date"], t["id"]))


# --- Regras puras ---
def reminder_due_alerts(reminders: list[dict[str, Any]], now: datetime) -> list[AlertDraft]:
    """Um alerta por lembrete pendente cujo horário chegou (inclui os perdidos)."""
    drafts: list[AlertDraft] = []
    for rem in reminders:
        if rem.get("status") != "pending":
            continue
        at = datetime.fromisoformat(rem["remind_at"])
        if at > now:
            continue
        message = rem["message"]
        if now - at > LATE_AFTER:
            when = f"{at:%H:%M}" if at.date() == now.date() else f"{at:%d/%m} às {at:%H:%M}"
            message += f" (era para {when})"
        drafts.append(
            AlertDraft(
                "reminder_due",
                f"reminder:{rem['id']}:{rem['remind_at']}",
                "Lembrete",
                message,
                "reminder",
                rem["id"],
            )
        )
    return drafts


def tasks_overdue_alerts(
    tasks: list[dict[str, Any]], now: datetime, overdue_hour: int
) -> list[AlertDraft]:
    """Um alerta por dia, a partir de overdue_hour, reunindo as tarefas atrasadas."""
    if now.hour < overdue_hour:
        return []
    today_iso = now.date().isoformat()
    overdue = _overdue(tasks, today_iso)
    if not overdue:
        return []
    items = [f"{t['title']} (venceu {_fmt_day(t['due_date'])})" for t in overdue]
    return [
        AlertDraft(
            "tasks_overdue",
            f"tasks_overdue:{today_iso}",
            "Tarefas atrasadas",
            f"{len(overdue)} tarefa(s) atrasada(s): {_join_capped(items)}",
        )
    ]


def health_line(findings: list[HealthFinding]) -> str:
    if not findings:
        return "Sistema: ok."
    return "Sistema: " + "; ".join(f.message for f in findings) + "."


def daily_digest_alerts(
    tasks: list[dict[str, Any]],
    reminders: list[dict[str, Any]],
    findings: list[HealthFinding],
    now: datetime,
    digest_hour: int,
) -> list[AlertDraft]:
    """Resumo do dia, uma vez por dia a partir de digest_hour, em ordem fixa:
    atrasadas -> para hoje -> lembretes de hoje -> linha de saúde."""
    if now.hour < digest_hour:
        return []
    today_iso = now.date().isoformat()
    overdue = _overdue(tasks, today_iso)
    due_today = [
        t for t in tasks if t.get("status") == "pending" and t.get("due_date") == today_iso
    ]
    rem_today = sorted(
        (r for r in reminders if r.get("status") == "pending" and r["remind_at"][:10] == today_iso),
        key=lambda r: r["remind_at"],
    )
    overdue_txt = _join_capped([f"{t['title']} (venceu {_fmt_day(t['due_date'])})" for t in overdue])
    today_txt = _join_capped([t["title"] for t in due_today])
    rem_txt = _join_capped([f"{r['remind_at'][11:16]} {r['message']}" for r in rem_today])
    lines = [
        f"Prioridades de hoje ({_fmt_day(today_iso)}):",
        f"1. Atrasadas: {overdue_txt or 'nenhuma'}",
        f"2. Para hoje: {today_txt or 'nenhuma'}",
        f"3. Lembretes: {rem_txt or 'nenhum'}",
        health_line(findings),
    ]
    return [AlertDraft("daily_digest", f"daily_digest:{today_iso}", "Resumo do dia", "\n".join(lines))]


def health_findings(snapshot: dict[str, Any]) -> list[HealthFinding]:
    findings: list[HealthFinding] = []
    if not snapshot.get("llm_configured", True):
        # Uso sem chave é legítimo: entra no resumo, mas não vira alerta diário
        findings.append(
            HealthFinding("llm_not_configured", "IA desligada (sem GEMINI_API_KEY)", alert=False)
        )
    runs = int(snapshot.get("chat_runs_last_hour", 0))
    errors = int(snapshot.get("chat_errors_last_hour", 0))
    if runs >= LLM_ERROR_MIN_RUNS and errors / runs >= LLM_ERROR_RATIO:
        findings.append(
            HealthFinding("llm_errors", f"{errors} de {runs} turnos com erro na última hora")
        )
    stuck = int(snapshot.get("stuck_runs", 0))
    if stuck:
        findings.append(HealthFinding("stuck_runs", f"{stuck} turno(s) interrompido(s) sem conclusão"))
    return findings


def health_alerts(findings: list[HealthFinding], now: datetime) -> list[AlertDraft]:
    """No máximo um alerta por problema por dia."""
    day = now.date().isoformat()
    return [
        AlertDraft("health", f"health:{f.code}:{day}", "Saúde do sistema", f.message)
        for f in findings
        if f.alert
    ]


# --- Leitura e gravação ---
def health_snapshot(settings: Settings, now: datetime, *, llm_configured: bool) -> dict[str, Any]:
    """Números de saúde usados pelas regras e pelo painel Diagnóstico."""
    hour_ago = (now - timedelta(hours=1)).isoformat(timespec="seconds")
    day_ago = (now - timedelta(days=1)).isoformat(timespec="seconds")
    stuck_before = (now - STUCK_RUN_AFTER).isoformat(timespec="seconds")
    with db_session(settings.db_path) as conn:
        runs_hour = conn.execute(
            "SELECT status FROM agent_runs WHERE trigger = 'chat' AND started_at >= ?",
            (hour_ago,),
        ).fetchall()
        errors_day = conn.execute(
            "SELECT COUNT(*) FROM agent_runs "
            "WHERE trigger = 'chat' AND status = 'error' AND started_at >= ?",
            (day_ago,),
        ).fetchone()[0]
        stuck = conn.execute(
            "SELECT COUNT(*) FROM agent_runs WHERE status = 'running' AND started_at < ?",
            (stuck_before,),
        ).fetchone()[0]
        pending_alerts = conn.execute(
            "SELECT COUNT(*) FROM alerts WHERE status = 'pending'"
        ).fetchone()[0]
        pending_actions = conn.execute(
            "SELECT COUNT(*) FROM pending_actions WHERE status = 'pending'"
        ).fetchone()[0]
    return {
        "checked_at": now.isoformat(timespec="seconds"),
        "llm_configured": llm_configured,
        "watchdog_enabled": settings.watchdog_enabled,
        "watchdog_last_tick": services.get_preference(settings.db_path, LAST_TICK_KEY) or None,
        "chat_runs_last_hour": len(runs_hour),
        "chat_errors_last_hour": sum(1 for r in runs_hour if r["status"] == "error"),
        "chat_errors_24h": int(errors_day),
        "stuck_runs": int(stuck),
        "pending_alerts": int(pending_alerts),
        "pending_actions": int(pending_actions),
    }


def insert_alerts(db_path: Path | str, drafts: list[AlertDraft], now: datetime) -> list[dict[str, Any]]:
    """Grava os rascunhos ignorando os que já existem (mesma dedupe_key)."""
    ts = now.isoformat(timespec="seconds")
    created_ids: list[int] = []
    with db_session(db_path) as conn:
        for d in drafts:
            cur = conn.execute(
                """
                INSERT OR IGNORE INTO alerts
                    (rule, dedupe_key, title, message, ref_type, ref_id, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (d.rule, d.dedupe_key, d.title, d.message, d.ref_type, d.ref_id, ts),
            )
            if cur.rowcount == 1:
                created_ids.append(int(cur.lastrowid))
        rows = [
            conn.execute("SELECT * FROM alerts WHERE id = ?", (aid,)).fetchone()
            for aid in created_ids
        ]
    return [dict(r) for r in rows]


def list_alerts(db_path: Path | str, status: str = "pending", limit: int = 50) -> list[dict[str, Any]]:
    """Pendentes em ordem de chegada; com status='all', os mais recentes primeiro."""
    with db_session(db_path) as conn:
        if status == "all":
            rows = conn.execute(
                "SELECT * FROM alerts ORDER BY id DESC LIMIT ?", (limit,)
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT * FROM alerts WHERE status = ? ORDER BY id ASC LIMIT ?", (status, limit)
            ).fetchall()
    return [dict(r) for r in rows]


def get_alert(db_path: Path | str, alert_id: int) -> dict[str, Any] | None:
    with db_session(db_path) as conn:
        row = conn.execute("SELECT * FROM alerts WHERE id = ?", (alert_id,)).fetchone()
    return dict(row) if row else None


def close_alert(settings: Settings, alert_id: int, status: str) -> dict[str, Any] | None:
    """Fecha um alerta pendente; None se ele não estava pendente."""
    with db_session(settings.db_path) as conn:
        cur = conn.execute(
            "UPDATE alerts SET status = ?, closed_at = ? WHERE id = ? AND status = 'pending'",
            (status, services.now_sp_iso(settings.tzinfo), alert_id),
        )
        if cur.rowcount != 1:
            return None
    return get_alert(settings.db_path, alert_id)


def ack_alert(settings: Settings, alert_id: int) -> dict[str, Any] | None:
    """'OK' do usuário: fecha o alerta e, se for de lembrete, conclui o lembrete."""
    closed = close_alert(settings, alert_id, "acked")
    if closed and closed["rule"] == "reminder_due" and closed["ref_id"]:
        services.patch_reminder(settings.db_path, int(closed["ref_id"]), status="done", tz=settings.tzinfo)
    return closed


# --- Ciclo ---
def tick(
    settings: Settings, now: datetime | None = None, *, llm_configured: bool = True
) -> list[dict[str, Any]]:
    """Avalia todas as regras uma vez e grava os alertas novos; retorna os criados.

    Cada regra roda isolada: a falha de uma é registrada e não impede as outras.
    """
    db_path, tz = settings.db_path, settings.tzinfo
    current = (now or services.now_sp(tz)).astimezone(tz)
    started = time.perf_counter()
    errors: list[str] = []
    drafts: list[AlertDraft] = []

    def collect(rule: str, build: Callable[[], list[AlertDraft]]) -> None:
        try:
            drafts.extend(build())
        except Exception as exc:
            errors.append(f"{rule}: {type(exc).__name__}: {exc}"[:300])
            logger.exception("vigia: regra %s falhou", rule)

    findings: list[HealthFinding] = []
    try:
        findings = health_findings(health_snapshot(settings, current, llm_configured=llm_configured))
    except Exception as exc:
        errors.append(f"health_snapshot: {type(exc).__name__}: {exc}"[:300])
        logger.exception("vigia: leitura de saúde falhou")

    def pending_tasks() -> list[dict[str, Any]]:
        return services.list_tasks(db_path, status="pending", tz=tz)

    def pending_reminders() -> list[dict[str, Any]]:
        return services.list_reminders(db_path, status="pending", day="todos", tz=tz)

    collect("reminder_due", lambda: reminder_due_alerts(pending_reminders(), current))
    collect(
        "tasks_overdue",
        lambda: tasks_overdue_alerts(pending_tasks(), current, settings.overdue_hour),
    )
    collect(
        "daily_digest",
        lambda: daily_digest_alerts(
            pending_tasks(), pending_reminders(), findings, current, settings.digest_hour
        ),
    )
    collect("health", lambda: health_alerts(findings, current))

    created: list[dict[str, Any]] = []
    try:
        created = insert_alerts(db_path, drafts, current)
    except Exception as exc:
        errors.append(f"insert_alerts: {type(exc).__name__}: {exc}"[:300])
        logger.exception("vigia: gravação de alertas falhou")

    try:
        services.expire_pending_actions(db_path, tz=tz, now=current)
        telemetry.close_stale_runs(
            db_path, (current - STUCK_RUN_AFTER).isoformat(timespec="seconds"), tz=tz
        )
        services.set_preference(db_path, LAST_TICK_KEY, current.isoformat(timespec="seconds"), tz=tz)
    except Exception as exc:
        errors.append(f"manutenção: {type(exc).__name__}: {exc}"[:300])
        logger.exception("vigia: manutenção falhou")

    if created or errors:
        _record_tick(settings, created, errors, int((time.perf_counter() - started) * 1000))
    return created


def _record_tick(
    settings: Settings, created: list[dict[str, Any]], errors: list[str], latency_ms: int
) -> None:
    """Ticks com alertas novos ou falhas viram execuções do agente 'vigia'."""
    rules = sorted({a["rule"] for a in created})
    run_id = telemetry.start_run(
        settings.db_path,
        trigger="watchdog",
        persona_id="",
        agent_id=WATCHDOG_AGENT_ID,
        route_reason=", ".join(rules) or "falha",
        tz=settings.tzinfo,
    )
    telemetry.finish_run(
        settings.db_path,
        run_id,
        status="error" if errors else "ok",
        latency_ms=latency_ms,
        error="; ".join(errors)[:500],
        tz=settings.tzinfo,
    )
    log = logger.warning if errors else logger.info
    log("vigia run=%s alertas=%d regras=%s falhas=%d", run_id, len(created), rules, len(errors))


async def run_forever(settings: Settings, llm_configured: Callable[[], bool]) -> None:
    """Laço do vigia (iniciado no lifespan). O primeiro tick roda já na subida, para
    recuperar o que venceu com o app desligado; exceções nunca derrubam o servidor."""
    logger.info(
        "vigia ligado: a cada %ss; resumo às %dh; atrasadas às %dh",
        settings.watchdog_interval_s, settings.digest_hour, settings.overdue_hour,
    )
    while True:
        try:
            await asyncio.to_thread(tick, settings, llm_configured=llm_configured())
        except Exception:
            logger.exception("vigia: tick falhou")
        await asyncio.sleep(settings.watchdog_interval_s)
