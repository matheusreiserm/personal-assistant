"""Telemetria local: execuções de agentes (agent_runs), chamadas de tools e log rotativo.

O log em arquivo guarda só metadados (agente, tool, status, tempos); o conteúdo das
mensagens fica apenas no SQLite. Falhas de telemetria são registradas no log e nunca
interrompem o turno do usuário.
"""

from __future__ import annotations

import json
import logging
import time
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from app.db import db_session
from app.services import DEFAULT_TZ, now_sp_iso
from app.tools import ToolExecutor

logger = logging.getLogger("assistant")

LOG_FILE_NAME = "assistant.log"
LOG_MAX_BYTES = 1_000_000
LOG_BACKUP_COUNT = 3
ARGS_JSON_MAX_CHARS = 2000


def setup_logging(log_dir: Path, level: int = logging.INFO) -> Path:
    """Aponta o logger 'assistant' para data/logs/assistant.log (rotativo, 1 MB x 3).

    Substitui o arquivo configurado antes, para que vários create_app (testes) não
    acumulem handlers abertos.
    """
    log_dir.mkdir(parents=True, exist_ok=True)
    target = (log_dir / LOG_FILE_NAME).resolve()
    for handler in list(logger.handlers):
        if getattr(handler, "_assistant_file", False):
            if Path(handler.baseFilename) == target:
                return target
            logger.removeHandler(handler)
            handler.close()
    handler = RotatingFileHandler(
        target, maxBytes=LOG_MAX_BYTES, backupCount=LOG_BACKUP_COUNT, encoding="utf-8"
    )
    handler._assistant_file = True  # type: ignore[attr-defined]
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    logger.addHandler(handler)
    logger.setLevel(level)
    return target


def start_run(
    db_path: Path | str,
    *,
    trigger: str,
    persona_id: str,
    agent_id: str,
    route_reason: str = "",
    model_requested: str = "",
    user_message_id: int | None = None,
    tz: ZoneInfo = DEFAULT_TZ,
) -> int | None:
    """Abre uma execução com status 'running'; retorna o id ou None se falhar."""
    try:
        with db_session(db_path) as conn:
            cur = conn.execute(
                """
                INSERT INTO agent_runs (started_at, trigger, persona_id, agent_id,
                    route_reason, model_requested, user_message_id)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (now_sp_iso(tz), trigger, persona_id, agent_id, route_reason,
                 model_requested, user_message_id),
            )
            return int(cur.lastrowid)
    except Exception:
        logger.exception("telemetria: falha ao abrir execução (agente=%s)", agent_id)
        return None


def finish_run(
    db_path: Path | str,
    run_id: int | None,
    *,
    status: str,
    model_used: str = "",
    rounds: int = 0,
    latency_ms: int | None = None,
    error: str = "",
    assistant_message_id: int | None = None,
    tz: ZoneInfo = DEFAULT_TZ,
) -> None:
    """Fecha a execução com o resultado do turno."""
    if run_id is None:
        return
    try:
        with db_session(db_path) as conn:
            conn.execute(
                """
                UPDATE agent_runs
                SET finished_at = ?, status = ?, model_used = ?, rounds = ?,
                    latency_ms = ?, error = ?, assistant_message_id = ?
                WHERE id = ?
                """,
                (now_sp_iso(tz), status, model_used, rounds, latency_ms, error,
                 assistant_message_id, run_id),
            )
    except Exception:
        logger.exception("telemetria: falha ao fechar execução run=%s", run_id)


def record_tool_call(
    db_path: Path | str,
    run_id: int,
    *,
    tool: str,
    args: dict[str, Any] | None,
    ok: bool,
    summary: str,
    latency_ms: int,
    tz: ZoneInfo = DEFAULT_TZ,
) -> None:
    """Grava uma chamada de tool feita durante a execução run_id."""
    args_json = json.dumps(args or {}, ensure_ascii=False, default=str)
    if len(args_json) > ARGS_JSON_MAX_CHARS:
        args_json = args_json[: ARGS_JSON_MAX_CHARS - 1] + "…"
    try:
        with db_session(db_path) as conn:
            conn.execute(
                """
                INSERT INTO tool_calls (run_id, tool, args_json, ok, summary, latency_ms, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (run_id, tool, args_json, int(ok), summary, latency_ms, now_sp_iso(tz)),
            )
    except Exception:
        logger.exception("telemetria: falha ao gravar tool=%s run=%s", tool, run_id)


def close_stale_runs(db_path: Path | str, started_before: str, tz: ZoneInfo = DEFAULT_TZ) -> int:
    """Fecha como erro as execuções 'running' abertas antes de started_before (ISO)."""
    with db_session(db_path) as conn:
        return conn.execute(
            "UPDATE agent_runs SET status = 'error', finished_at = ?, "
            "error = 'turno interrompido (sem conclusão)' "
            "WHERE status = 'running' AND started_at < ?",
            (now_sp_iso(tz), started_before),
        ).rowcount


def list_runs(db_path: Path | str, limit: int = 50) -> list[dict[str, Any]]:
    """Últimas execuções (mais recentes primeiro), cada uma com suas chamadas de tools."""
    with db_session(db_path) as conn:
        runs = [
            dict(r)
            for r in conn.execute(
                "SELECT * FROM agent_runs ORDER BY id DESC LIMIT ?", (limit,)
            ).fetchall()
        ]
        if not runs:
            return []
        ids = [r["id"] for r in runs]
        placeholders = ",".join("?" for _ in ids)
        calls = conn.execute(
            f"SELECT * FROM tool_calls WHERE run_id IN ({placeholders}) ORDER BY id ASC",
            ids,
        ).fetchall()
    by_run: dict[int, list[dict[str, Any]]] = {rid: [] for rid in ids}
    for row in calls:
        call = dict(row)
        try:
            call["args"] = json.loads(call.pop("args_json"))
        except (TypeError, ValueError):
            call["args"] = {}
        call["ok"] = bool(call["ok"])
        by_run[call["run_id"]].append(call)
    for run in runs:
        run["tool_calls"] = by_run[run["id"]]
    return runs


class InstrumentedExecutor(ToolExecutor):
    """ToolExecutor que grava cada chamada em tool_calls e no log, sem mudar o resultado."""

    def __init__(self, base: ToolExecutor, run_id: int):
        super().__init__(base.settings, registry=base.registry)
        self.run_id = run_id

    def execute(
        self,
        tool_name: str,
        raw_args: dict[str, Any] | None = None,
        *,
        trusted: bool = False,
    ) -> dict[str, Any]:
        started = time.perf_counter()
        try:
            outcome = super().execute(tool_name, raw_args, trusted=trusted)
        except Exception as exc:
            elapsed = int((time.perf_counter() - started) * 1000)
            self._record(tool_name, raw_args, False, f"Exceção: {type(exc).__name__}", elapsed)
            raise
        elapsed = int((time.perf_counter() - started) * 1000)
        self._record(
            tool_name, raw_args, bool(outcome.get("ok")), str(outcome.get("summary", "")), elapsed
        )
        return outcome

    def _record(
        self, tool: str, args: dict[str, Any] | None, ok: bool, summary: str, latency_ms: int
    ) -> None:
        record_tool_call(
            self.settings.db_path,
            self.run_id,
            tool=tool,
            args=args,
            ok=ok,
            summary=summary,
            latency_ms=latency_ms,
            tz=self.settings.tzinfo,
        )
        logger.info("run=%s tool=%s ok=%s %dms", self.run_id, tool, ok, latency_ms)
