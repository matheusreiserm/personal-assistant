"""Confirmação de ações sensíveis decidida pelo servidor, nunca pelo modelo.

Uma tool com needs_confirmation, chamada pelo modelo, vira uma pendência
(pending_actions) com prazo curto. Ela só executa quando o usuário confirma pelo botão
ou responde algo curto como "sim"; qualquer outra mensagem a cancela.
"""

from __future__ import annotations

import re
import time
from dataclasses import dataclass, field
from typing import Any

from app import services, telemetry
from app.config import Settings
from app.tools import ToolExecutor

# Primeira palavra de uma resposta curta (até MAX_REPLY_WORDS palavras)
CONFIRM_WORDS = frozenset(
    {"sim", "s", "confirmo", "confirma", "confirmado", "confirmar", "pode", "ok", "okay",
     "isso", "claro", "beleza", "fechado", "manda", "bora", "positivo"}
)
REFUSAL_WORDS = frozenset(
    {"nao", "n", "cancela", "cancelar", "cancele", "deixa", "esquece", "negativo"}
)
# Palavras que, depois de um "sim"/"pode", indicam ressalva e anulam a confirmação
CONFIRM_BLOCKERS = frozenset({"nao", "mas", "espera", "antes", "cancela", "deixar"})
MAX_REPLY_WORDS = 4


def _tokens(text: str) -> list[str]:
    return re.findall(r"[a-z0-9]+", services.normalize_text(text))


def is_confirmation(text: str) -> bool:
    """Resposta curta e sem ressalvas que confirma a pendência ("sim", "pode limpar")."""
    toks = _tokens(text)
    return (
        0 < len(toks) <= MAX_REPLY_WORDS
        and toks[0] in CONFIRM_WORDS
        and not (set(toks[1:]) & CONFIRM_BLOCKERS)
    )


def is_refusal(text: str) -> bool:
    """Resposta curta que recusa a pendência ("não", "cancela", "deixa pra lá")."""
    toks = _tokens(text)
    return 0 < len(toks) <= MAX_REPLY_WORDS and toks[0] in REFUSAL_WORDS


def public_view(pending: dict[str, Any] | None) -> dict[str, Any] | None:
    """Campos de uma pendência que a interface recebe (sem os argumentos internos)."""
    if not pending:
        return None
    return {k: pending[k] for k in ("id", "tool", "summary", "status", "expires_at")}


@dataclass(slots=True)
class ConfirmationResult:
    # confirmed | cancelled | expired | not_pending | not_found
    status: str
    pending: dict[str, Any] | None
    reply: str = ""
    actions: list[dict[str, Any]] = field(default_factory=list)
    run_id: int | None = None


def _unavailable(settings: Settings, action_id: int) -> ConfirmationResult:
    current = services.get_pending_action(settings.db_path, action_id)
    if current is None:
        return ConfirmationResult("not_found", None)
    status = "expired" if current["status"] == "expired" else "not_pending"
    return ConfirmationResult(status, current)


def confirm_pending_action(
    settings: Settings,
    executor: ToolExecutor,
    action_id: int,
    *,
    via: str,
    persona_id: str,
    agent_id: str,
    user_message_id: int | None = None,
) -> ConfirmationResult:
    """Executa a ação guardada, uma única vez, e registra o turno (mensagem + execução)."""
    db_path, tz = settings.db_path, settings.tzinfo
    services.expire_pending_actions(db_path, tz=tz)
    claimed = services.resolve_pending_action(db_path, action_id, "confirmed", via, tz=tz)
    if claimed is None:
        return _unavailable(settings, action_id)

    run_id = telemetry.start_run(
        db_path,
        trigger="chat",
        persona_id=persona_id,
        agent_id=agent_id,
        route_reason=f"confirmação ({via})",
        user_message_id=user_message_id,
        tz=tz,
    )
    turn_executor = (
        telemetry.InstrumentedExecutor(executor, run_id) if run_id is not None else executor
    )
    started = time.perf_counter()
    try:
        outcome = turn_executor.execute(claimed["tool"], claimed["args"], trusted=True)
    except Exception as exc:
        services.set_pending_action_result(db_path, action_id, f"Exceção: {type(exc).__name__}")
        telemetry.finish_run(
            db_path, run_id, status="error",
            latency_ms=int((time.perf_counter() - started) * 1000),
            error=f"{type(exc).__name__}: {str(exc)[:400]}", tz=tz,
        )
        raise
    elapsed = int((time.perf_counter() - started) * 1000)

    ok = bool(outcome.get("ok"))
    summary = str(outcome.get("summary", ""))
    services.set_pending_action_result(db_path, action_id, summary)
    action = {
        "tool": claimed["tool"],
        "ok": ok,
        "summary": summary,
        "data": dict(outcome.get("data") or {}),
        "requires_confirmation": False,
    }
    reply = f"Feito: {summary}" if ok else f"Não consegui concluir: {summary}"
    msg = services.save_chat_message(
        db_path, "assistant", reply, actions=[action],
        persona_id=persona_id, agent_id=agent_id, tz=tz,
    )
    telemetry.finish_run(
        db_path, run_id, status="ok", latency_ms=elapsed,
        assistant_message_id=msg["id"], tz=tz,
    )
    telemetry.logger.info(
        "run=%s pendência=%s confirmada via=%s tool=%s ok=%s",
        run_id, action_id, via, claimed["tool"], ok,
    )
    return ConfirmationResult(
        "confirmed", services.get_pending_action(db_path, action_id), reply, [action], run_id
    )


def cancel_pending_action(
    settings: Settings,
    action_id: int,
    *,
    via: str,
    persona_id: str,
    agent_id: str,
    announce: bool = True,
) -> ConfirmationResult:
    """Cancela a pendência; com announce, registra no chat que a ação não será feita."""
    db_path, tz = settings.db_path, settings.tzinfo
    services.expire_pending_actions(db_path, tz=tz)
    cancelled = services.resolve_pending_action(db_path, action_id, "cancelled", via, tz=tz)
    if cancelled is None:
        return _unavailable(settings, action_id)
    telemetry.logger.info("pendência=%s cancelada via=%s", action_id, via)
    reply = f"Ok, não vou {cancelled['summary']}."
    if announce:
        services.save_chat_message(
            db_path, "assistant", reply, persona_id=persona_id, agent_id=agent_id, tz=tz
        )
    return ConfirmationResult("cancelled", cancelled, reply)
