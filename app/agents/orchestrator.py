"""Orquestração de um turno de chat: persona -> pendência -> roteador -> agente -> provedor.

A persona (quem fala, com que tom) e o agente (prompt, tools e nível de modelo) são
escolhidos separadamente: a persona pelo chamado no início da mensagem, o agente pelo
roteador por regras (app/agents/router.py). Cada turno que chega ao modelo vira uma linha
em agent_runs. Se houver uma ação aguardando confirmação, ela é resolvida aqui, antes.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any

from app import personas, services, telemetry
from app.agents import confirmations, router, specs
from app.agents.specs import DEFAULT_AGENT_ID
from app.config import Settings
from app.llm.base import LLMProvider, TurnContext
from app.tools import ToolExecutor

__all__ = ["DEFAULT_AGENT_ID", "ChatTurnOutcome", "build_turn_context", "run_chat_turn"]

EMPTY_REPLY_FALLBACK = "Ação concluída."
STALE_CONFIRMATION_REPLY = "Essa confirmação não está mais válida. Peça a ação de novo."


@dataclass(slots=True)
class ChatTurnOutcome:
    """O que a rota de chat devolve à interface."""

    reply: str
    configured: bool
    persona: dict[str, Any]
    actions: list[dict[str, Any]] = field(default_factory=list)
    agent_id: str = ""
    run_id: int | None = None
    pending_action: dict[str, Any] | None = None


def _resolve_pending_by_message(
    settings: Settings,
    provider: LLMProvider,
    executor: ToolExecutor,
    message: str,
    effective: str,
    switch_only: bool,
    active_id: str,
    active_persona: dict[str, Any],
) -> ChatTurnOutcome | None:
    """Trata a pendência ativa antes do modelo.

    "sim" executa e "não" cancela, ambos sem chamar o modelo; qualquer outra mensagem
    cancela a pendência e devolve None para o turno seguir normalmente.
    """
    db_path, tz = settings.db_path, settings.tzinfo
    pending = services.get_active_pending_action(db_path, tz=tz)
    if pending is None:
        return None
    confirming = not switch_only and confirmations.is_confirmation(effective)
    refusing = not switch_only and confirmations.is_refusal(effective)
    if not (confirming or refusing):
        confirmations.cancel_pending_action(
            settings, pending["id"], via="nova mensagem",
            persona_id=active_id, agent_id=DEFAULT_AGENT_ID, announce=False,
        )
        return None

    user_msg = services.save_chat_message(
        db_path, "user", message, persona_id=active_id, agent_id=DEFAULT_AGENT_ID, tz=tz
    )
    if confirming:
        result = confirmations.confirm_pending_action(
            settings, executor, pending["id"], via="mensagem",
            persona_id=active_id, agent_id=DEFAULT_AGENT_ID, user_message_id=user_msg["id"],
        )
    else:
        result = confirmations.cancel_pending_action(
            settings, pending["id"], via="recusa", persona_id=active_id, agent_id=DEFAULT_AGENT_ID,
        )
    reply = result.reply
    if result.status not in {"confirmed", "cancelled"}:
        # Venceu ou foi resolvida no intervalo entre a leitura e a resolução
        reply = STALE_CONFIRMATION_REPLY
        services.save_chat_message(
            db_path, "assistant", reply, persona_id=active_id, agent_id=DEFAULT_AGENT_ID, tz=tz
        )
    return ChatTurnOutcome(
        reply=reply,
        configured=provider.is_configured(),
        persona=active_persona,
        actions=result.actions,
        agent_id=DEFAULT_AGENT_ID,
        run_id=result.run_id,
    )


def _extra_context(settings: Settings, spec: specs.AgentSpec) -> str:
    """Contexto extra do agente (CONTEXT_PROVIDERS); uma falha não derruba o turno."""
    provider = specs.CONTEXT_PROVIDERS.get(spec.id)
    if provider is None:
        return ""
    try:
        return provider(settings) or ""
    except Exception:
        telemetry.logger.exception("agente=%s falha ao montar o contexto extra", spec.id)
        return ""


def build_turn_context(
    settings: Settings, spec: specs.AgentSpec, persona: personas.PersonaConfig
) -> TurnContext:
    """Prompt composto do agente + estilo da persona e modelo do nível do agente."""
    model = (settings.gemini_deep_model or None) if spec.model_tier == "deep" else None
    return TurnContext(
        system_instruction=specs.compose_system_instruction(
            settings, spec, persona, _extra_context(settings, spec)
        ),
        model=model,
    )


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
    effective = parsed.cleaned_message or message

    resolved = _resolve_pending_by_message(
        settings, provider, executor, message, effective,
        parsed.switch_only, active_id, active_persona,
    )
    if resolved is not None:
        return resolved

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

    decision = router.route(effective)
    spec = specs.get_agent(decision.agent_id)
    agent_id = spec.id
    agent_executor = specs.executor_for(spec, executor)
    context = build_turn_context(settings, spec, personas.PERSONAS[active_id])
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
        route_reason=decision.reason,
        model_requested=context.model or "",
        user_message_id=user_msg["id"],
        tz=tz,
    )
    turn_executor = (
        telemetry.InstrumentedExecutor(agent_executor, run_id)
        if run_id is not None
        else agent_executor
    )

    started = time.perf_counter()
    try:
        result = provider.respond(decision.text, history, turn_executor, context=context)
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
    # Pendências anteriores foram resolvidas acima: uma ativa agora nasceu neste turno
    pending_now = services.get_active_pending_action(db_path, tz=tz)
    return ChatTurnOutcome(
        reply=reply,
        configured=result.configured,
        persona=active_persona,
        actions=actions,
        agent_id=agent_id,
        run_id=run_id,
        pending_action=confirmations.public_view(pending_now),
    )
