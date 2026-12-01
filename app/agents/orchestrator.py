"""Orquestração de um turno de chat: persona -> agente -> provedor de LLM -> telemetria.

Por enquanto há um único agente ("geral") com todas as tools, o mesmo comportamento
de antes da orquestração. Cada turno que chega ao modelo vira uma linha em agent_runs.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any

from app import personas, services, telemetry
from app.config import Settings
from app.llm.base import LLMProvider
from app.tools import ToolExecutor

DEFAULT_AGENT_ID = "geral"
EMPTY_REPLY_FALLBACK = "Ação concluída."


@dataclass(slots=True)
class ChatTurnOutcome:
    """O que a rota de chat devolve à interface."""

    reply: str
    configured: bool
    persona: dict[str, Any]
    actions: list[dict[str, Any]] = field(default_factory=list)
    agent_id: str = ""
    run_id: int | None = None


def run_chat_turn(
    settings: Settings,
    provider: LLMProvider,
    executor: ToolExecutor,
    message: str,
    *,
    trigger: str = "chat",
) -> ChatTurnOutcome:
    """Processa uma mensagem do usuário e persiste o turno (mensagens + telemetria)."""
    db_path, tz = settings.db_path, settings.tzinfo

    parsed = personas.detect_persona_command(message)
    if parsed.switched_to:
        active_id = services.set_active_persona_id(db_path, parsed.switched_to, tz=tz)
    else:
        active_id = services.get_active_persona_id(db_path)
    active_persona = personas.serialize_persona(active_id)

    if parsed.switch_only:
        # Troca de persona é resolvida localmente: não chama o modelo nem abre execução
        reply = f"Pronto! Agora quem responde por aqui é {active_persona['name']}."
        services.save_chat_message(db_path, "user", message, persona_id=active_id, tz=tz)
        services.save_chat_message(
            db_path, "assistant", reply, actions=[], persona_id=active_id, tz=tz
        )
        return ChatTurnOutcome(
            reply=reply, configured=provider.is_configured(), persona=active_persona
        )

    agent_id = DEFAULT_AGENT_ID
    # Histórico lido antes de salvar a mensagem atual, que vai separada ao provedor
    history = services.get_chat_history(db_path, limit=settings.chat_history_limit, for_llm=True)
    user_msg = services.save_chat_message(
        db_path, "user", message, persona_id=active_id, agent_id=agent_id, tz=tz
    )
    run_id = telemetry.start_run(
        db_path,
        trigger=trigger,
        persona_id=active_id,
        agent_id=agent_id,
        route_reason="padrão",
        user_message_id=user_msg["id"],
        tz=tz,
    )
    turn_executor = (
        telemetry.InstrumentedExecutor(executor, run_id) if run_id is not None else executor
    )

    started = time.perf_counter()
    try:
        result = provider.respond(parsed.cleaned_message or message, history, turn_executor)
    except Exception as exc:
        elapsed = int((time.perf_counter() - started) * 1000)
        telemetry.finish_run(
            db_path, run_id, status="error", latency_ms=elapsed,
            error=f"{type(exc).__name__}: {str(exc)[:400]}", tz=tz,
        )
        telemetry.logger.exception("run=%s agente=%s exceção no provedor", run_id, agent_id)
        raise
    elapsed = int((time.perf_counter() - started) * 1000)

    if not result.configured:
        status = "not_configured"
    elif result.error:
        status = "error"
    else:
        status = "ok"
    reply = services.strip_action_log(result.reply) or EMPTY_REPLY_FALLBACK
    actions = [a.to_dict() for a in result.actions]
    assistant_msg = services.save_chat_message(
        db_path,
        "assistant",
        reply,
        actions=actions,
        persona_id=active_id,
        agent_id=agent_id,
        is_error=status != "ok",
        tz=tz,
    )
    telemetry.finish_run(
        db_path,
        run_id,
        status=status,
        model_used=result.model_used,
        rounds=result.rounds,
        latency_ms=elapsed,
        error=result.error,
        assistant_message_id=assistant_msg["id"],
        tz=tz,
    )
    log = telemetry.logger.info if status == "ok" else telemetry.logger.warning
    log(
        "run=%s agente=%s persona=%s status=%s modelo=%s rodadas=%d tools=%d %dms",
        run_id, agent_id, active_id, status, result.model_used or "-",
        result.rounds, len(actions), elapsed,
    )
    return ChatTurnOutcome(
        reply=reply,
        configured=result.configured,
        persona=active_persona,
        actions=actions,
        agent_id=agent_id,
        run_id=run_id,
    )
