"""Endpoints REST (/api/*) do Assistente Pessoal."""

from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, status

from app import lifelog, personas, schemas, services, telemetry, voice, watchdog
from app.agents import confirmations, specs
from app.agents.orchestrator import DEFAULT_AGENT_ID, run_chat_turn
from app.auth import (
    SESSION_COOKIE_NAME,
    auth_required_for_request,
    client_identifier,
    is_https_request,
    is_local_request,
    require_auth,
    sign_session_token,
    verify_pin,
    verify_token_or_cookie,
)
from app.config import Settings

router = APIRouter(prefix="/api", tags=["api"])


def _settings(request: Request) -> Settings:
    return request.app.state.settings


@router.get("/health")
def health(request: Request) -> dict[str, object]:
    settings = _settings(request)
    return {
        "status": "ok",
        "timezone": settings.timezone,
        "gemini_configured": request.app.state.llm_provider.is_configured(),
        "gemini_model": settings.gemini_model,
    }


@router.get("/auth/status")
def auth_status(request: Request) -> dict[str, object]:
    settings = _settings(request)
    required = auth_required_for_request(request, settings)
    authenticated = (not required) or verify_token_or_cookie(request, settings)
    return {
        "auth_required": required,
        "authenticated": authenticated,
        "is_local": is_local_request(request),
        "gemini_configured": request.app.state.llm_provider.is_configured(),
    }


@router.post("/auth/login")
def auth_login(
    payload: schemas.LoginRequest,
    request: Request,
    response: Response,
) -> dict[str, object]:
    settings = _settings(request)
    limiter = request.app.state.rate_limiter
    key = client_identifier(request)

    if limiter.is_blocked(key):
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Muitas tentativas inválidas. Aguarde alguns minutos.",
        )

    if not verify_pin(settings, payload.pin):
        limiter.record_failure(key)
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="PIN inválido.",
        )

    limiter.reset(key)
    token = sign_session_token(settings)
    response.set_cookie(
        key=SESSION_COOKIE_NAME,
        value=token,
        httponly=True,
        samesite="lax",
        secure=is_https_request(request),
        max_age=60 * 60 * 24 * 7,
        path="/",
    )
    return {"authenticated": True}


@router.post("/auth/logout")
def auth_logout(response: Response) -> dict[str, object]:
    response.delete_cookie(key=SESSION_COOKIE_NAME, path="/")
    return {"authenticated": False}


# --- Personas ---
@router.get("/personas", dependencies=[Depends(require_auth)])
def personas_list(request: Request) -> dict[str, object]:
    settings = _settings(request)
    active_id = services.get_active_persona_id(settings.db_path)
    return {
        "active_persona": personas.serialize_persona(active_id),
        "personas": personas.list_personas(),
    }


@router.put("/personas/active", dependencies=[Depends(require_auth)])
def personas_set_active(
    payload: schemas.PersonaSwitchRequest, request: Request
) -> dict[str, object]:
    settings = _settings(request)
    try:
        active_id = services.set_active_persona_id(
            settings.db_path, payload.persona_id.strip(), tz=settings.tzinfo
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {
        "active_persona": personas.serialize_persona(active_id),
        "personas": personas.list_personas(),
    }


@router.post("/tts", dependencies=[Depends(require_auth)])
def text_to_speech(payload: schemas.TTSRequest, request: Request) -> Response:
    settings = _settings(request)
    pid = payload.persona_id or services.get_active_persona_id(settings.db_path)
    try:
        mp3_bytes = voice.synthesize_neural_mp3(payload.text, persona_id=pid)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(
            status_code=503,
            detail=f"Síntese neural indisponível no momento: {str(exc)[:100]}",
        ) from exc
    return Response(content=mp3_bytes, media_type="audio/mpeg")


# --- Chat ---
@router.get("/chat", dependencies=[Depends(require_auth)])
def chat_history(
    request: Request,
    limit: int = Query(default=30, ge=1, le=100),
) -> dict[str, object]:
    settings = _settings(request)
    messages = services.get_chat_history(settings.db_path, limit=limit)
    active_id = services.get_active_persona_id(settings.db_path)
    pending = services.get_active_pending_action(settings.db_path, tz=settings.tzinfo)
    return {
        "messages": messages,
        "gemini_configured": request.app.state.llm_provider.is_configured(),
        "active_persona": personas.serialize_persona(active_id),
        "personas": personas.list_personas(),
        "pending_action": confirmations.public_view(pending),
    }


@router.post("/chat", response_model=schemas.ChatResponse, dependencies=[Depends(require_auth)])
def chat_send(payload: schemas.ChatRequest, request: Request) -> schemas.ChatResponse:
    outcome = run_chat_turn(
        _settings(request),
        request.app.state.llm_provider,
        request.app.state.tool_executor,
        payload.message,
    )
    pending = outcome.pending_action
    return schemas.ChatResponse(
        reply=outcome.reply,
        configured=outcome.configured,
        actions=[schemas.ActionRecordOut(**a) for a in outcome.actions],
        persona=schemas.PersonaOut(**outcome.persona),
        pending_action=schemas.PendingActionOut(**pending) if pending else None,
        agent_id=outcome.agent_id,
    )


# --- Agentes ---
@router.get("/agents", dependencies=[Depends(require_auth)])
def agents_list() -> dict[str, object]:
    """Agentes registrados (o roteador escolhe um por turno)."""
    return {
        "agents": [
            {
                "id": spec.id,
                "name": spec.name,
                "description": spec.description,
                "model_tier": spec.model_tier,
            }
            for spec in specs.AGENTS.values()
        ]
    }


# --- Confirmação de ações pendentes ---
def _confirmation_error(result: confirmations.ConfirmationResult) -> HTTPException:
    if result.status == "not_found":
        return HTTPException(status_code=404, detail="Pendência não encontrada.")
    if result.status == "expired":
        return HTTPException(status_code=409, detail="Essa confirmação expirou. Peça a ação de novo.")
    return HTTPException(status_code=409, detail="Essa pendência já foi resolvida.")


@router.post("/pending-actions/{action_id}/confirm", dependencies=[Depends(require_auth)])
def pending_confirm(action_id: int, request: Request) -> dict[str, object]:
    settings = _settings(request)
    result = confirmations.confirm_pending_action(
        settings,
        request.app.state.tool_executor,
        action_id,
        via="botão",
        persona_id=services.get_active_persona_id(settings.db_path),
        agent_id=DEFAULT_AGENT_ID,
    )
    if result.status != "confirmed":
        raise _confirmation_error(result)
    return {
        "pending_action": confirmations.public_view(result.pending),
        "reply": result.reply,
        "actions": result.actions,
    }


@router.post("/pending-actions/{action_id}/cancel", dependencies=[Depends(require_auth)])
def pending_cancel(action_id: int, request: Request) -> dict[str, object]:
    settings = _settings(request)
    result = confirmations.cancel_pending_action(
        settings,
        action_id,
        via="botão",
        persona_id=services.get_active_persona_id(settings.db_path),
        agent_id=DEFAULT_AGENT_ID,
    )
    if result.status != "cancelled":
        raise _confirmation_error(result)
    return {"pending_action": confirmations.public_view(result.pending), "reply": result.reply}


# --- Alertas do vigia ---
def _pending_alert(settings: Settings, alert_id: int) -> dict[str, object]:
    alert = watchdog.get_alert(settings.db_path, alert_id)
    if not alert:
        raise HTTPException(status_code=404, detail="Alerta não encontrado.")
    if alert["status"] != "pending":
        raise HTTPException(status_code=409, detail="Este alerta já foi resolvido.")
    return alert


@router.get("/alerts", dependencies=[Depends(require_auth)])
def alerts_list(
    request: Request,
    status_filter: Literal["pending", "all"] = Query(default="pending", alias="status"),
    limit: int = Query(default=50, ge=1, le=200),
) -> dict[str, object]:
    settings = _settings(request)
    return {"alerts": watchdog.list_alerts(settings.db_path, status=status_filter, limit=limit)}


@router.post("/alerts/{alert_id}/ack", dependencies=[Depends(require_auth)])
def alert_ack(alert_id: int, request: Request) -> dict[str, object]:
    settings = _settings(request)
    _pending_alert(settings, alert_id)
    closed = watchdog.ack_alert(settings, alert_id)
    if not closed:
        raise HTTPException(status_code=409, detail="Este alerta já foi resolvido.")
    return {"alert": closed}


@router.post("/alerts/{alert_id}/dismiss", dependencies=[Depends(require_auth)])
def alert_dismiss(alert_id: int, request: Request) -> dict[str, object]:
    settings = _settings(request)
    _pending_alert(settings, alert_id)
    closed = watchdog.close_alert(settings, alert_id, "dismissed")
    if not closed:
        raise HTTPException(status_code=409, detail="Este alerta já foi resolvido.")
    return {"alert": closed}


@router.post("/alerts/{alert_id}/snooze", dependencies=[Depends(require_auth)])
def alert_snooze(
    alert_id: int, payload: schemas.AlertSnoozeRequest, request: Request
) -> dict[str, object]:
    settings = _settings(request)
    alert = _pending_alert(settings, alert_id)
    if alert["rule"] != "reminder_due" or not alert["ref_id"]:
        raise HTTPException(status_code=400, detail="Só lembretes podem ser adiados.")
    target = services.snooze_target(payload.preset, services.now_sp(settings.tzinfo))
    reminder = services.reschedule_reminder(
        settings.db_path, int(alert["ref_id"]), target, tz=settings.tzinfo
    )
    if reminder is None:
        watchdog.close_alert(settings, alert_id, "dismissed")
        raise HTTPException(status_code=404, detail="Lembrete não encontrado; o alerta foi fechado.")
    return {"alert": watchdog.get_alert(settings.db_path, alert_id), "reminder": reminder}


# --- Observabilidade ---
@router.get("/runs", dependencies=[Depends(require_auth)])
def runs_list(
    request: Request,
    limit: int = Query(default=50, ge=1, le=200),
) -> dict[str, object]:
    settings = _settings(request)
    return {"runs": telemetry.list_runs(settings.db_path, limit=limit)}


@router.get("/diagnostics", dependencies=[Depends(require_auth)])
def diagnostics(request: Request) -> dict[str, object]:
    """Painel somente leitura: saúde, alertas pendentes e últimos 20 turnos."""
    settings = _settings(request)
    snapshot = watchdog.health_snapshot(
        settings,
        services.now_sp(settings.tzinfo),
        llm_configured=request.app.state.llm_provider.is_configured(),
    )
    problems = [f.message for f in watchdog.health_findings(snapshot)]
    return {
        "health": {**snapshot, "problems": problems},
        "alerts": watchdog.list_alerts(settings.db_path, status="pending"),
        "runs": telemetry.list_runs(settings.db_path, limit=20),
    }


# --- Lista de Compras (100% local, sem IA) ---
@router.get("/shopping", dependencies=[Depends(require_auth)])
def shopping_list(
    request: Request,
    include_checked: bool = Query(default=True),
) -> dict[str, object]:
    settings = _settings(request)
    items = services.list_shopping_items(settings.db_path, include_checked=include_checked)
    return {"items": items}


@router.post("/shopping", status_code=status.HTTP_201_CREATED, dependencies=[Depends(require_auth)])
def shopping_add(payload: schemas.ShoppingItemCreate, request: Request) -> dict[str, object]:
    settings = _settings(request)
    saved = services.add_shopping_items(
        settings.db_path, [payload.name], quantity=payload.quantity, tz=settings.tzinfo
    )
    if not saved:
        raise HTTPException(status_code=400, detail="Nome do item inválido.")
    return {"item": saved[0]}


@router.patch("/shopping/{item_id}", dependencies=[Depends(require_auth)])
def shopping_patch(
    item_id: int, payload: schemas.ShoppingItemPatch, request: Request
) -> dict[str, object]:
    settings = _settings(request)
    updated = services.patch_shopping_item(
        settings.db_path,
        item_id,
        checked=payload.checked,
        quantity=payload.quantity,
        name=payload.name,
        tz=settings.tzinfo,
    )
    if not updated:
        raise HTTPException(status_code=404, detail="Item não encontrado.")
    return {"item": updated}


@router.delete("/shopping/{item_id}", dependencies=[Depends(require_auth)])
def shopping_delete(item_id: int, request: Request) -> dict[str, object]:
    settings = _settings(request)
    removed = services.remove_shopping_item(settings.db_path, str(item_id))
    if not removed:
        raise HTTPException(status_code=404, detail="Item não encontrado.")
    return {"removed": removed}


@router.post("/shopping/clear", dependencies=[Depends(require_auth)])
def shopping_clear(payload: schemas.ShoppingClearInput, request: Request) -> dict[str, object]:
    settings = _settings(request)
    if not payload.confirmed:
        raise HTTPException(
            status_code=400,
            detail="Confirmação obrigatória para exclusão em lote.",
        )
    deleted_count = services.clear_shopping_items(
        settings.db_path, only_checked=payload.only_checked
    )
    return {"deleted_count": deleted_count}


# --- Resumo Diário, Tarefas e Lembretes (100% local, sem IA) ---
@router.get("/today", dependencies=[Depends(require_auth)])
def today_summary(
    request: Request,
    day: schemas.SummaryDay = Query(default="ambos"),
) -> dict[str, object]:
    settings = _settings(request)
    return services.get_daily_summary(settings.db_path, day=day, tz=settings.tzinfo)


@router.get("/tasks", dependencies=[Depends(require_auth)])
def tasks_list(
    request: Request,
    status_filter: schemas.TaskStatusFilter = Query(default="all", alias="status"),
    due_date: str | None = Query(default=None),
) -> dict[str, object]:
    settings = _settings(request)
    try:
        items = services.list_tasks(
            settings.db_path, status=status_filter, due_date=due_date, tz=settings.tzinfo
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"tasks": items}


@router.post("/tasks", status_code=status.HTTP_201_CREATED, dependencies=[Depends(require_auth)])
def tasks_create(payload: schemas.TaskCreateInput, request: Request) -> dict[str, object]:
    settings = _settings(request)
    try:
        task = services.create_task(
            settings.db_path,
            payload.title,
            due_date=payload.due_date,
            notes=payload.notes,
            tz=settings.tzinfo,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"task": task}


@router.patch("/tasks/{task_id}", dependencies=[Depends(require_auth)])
def tasks_patch(task_id: int, payload: schemas.TaskPatch, request: Request) -> dict[str, object]:
    settings = _settings(request)
    try:
        task = services.patch_task(
            settings.db_path,
            task_id,
            status=payload.status,
            title=payload.title,
            due_date=payload.due_date,
            notes=payload.notes,
            tz=settings.tzinfo,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if not task:
        raise HTTPException(status_code=404, detail="Tarefa não encontrada.")
    return {"task": task}


@router.delete("/tasks/{task_id}", dependencies=[Depends(require_auth)])
def tasks_delete(task_id: int, request: Request) -> dict[str, object]:
    settings = _settings(request)
    removed = services.delete_task(settings.db_path, str(task_id))
    if not removed:
        raise HTTPException(status_code=404, detail="Tarefa não encontrada.")
    return {"removed": removed}


@router.get("/reminders", dependencies=[Depends(require_auth)])
def reminders_list(
    request: Request,
    status_filter: schemas.TaskStatusFilter = Query(default="all", alias="status"),
    day: str = Query(default="todos"),
) -> dict[str, object]:
    settings = _settings(request)
    items = services.list_reminders(
        settings.db_path, status=status_filter, day=day, tz=settings.tzinfo
    )
    return {"reminders": items}


@router.post("/reminders", status_code=status.HTTP_201_CREATED, dependencies=[Depends(require_auth)])
def reminders_create(
    payload: schemas.ReminderCreateInput, request: Request
) -> dict[str, object]:
    settings = _settings(request)
    try:
        rem = services.create_reminder(
            settings.db_path, payload.message, payload.remind_at, tz=settings.tzinfo
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"reminder": rem}


@router.patch("/reminders/{reminder_id}", dependencies=[Depends(require_auth)])
def reminders_patch(
    reminder_id: int, payload: schemas.ReminderPatch, request: Request
) -> dict[str, object]:
    settings = _settings(request)
    try:
        rem = services.patch_reminder(
            settings.db_path,
            reminder_id,
            status=payload.status,
            message=payload.message,
            remind_at=payload.remind_at,
            tz=settings.tzinfo,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if not rem:
        raise HTTPException(status_code=404, detail="Lembrete não encontrado.")
    return {"reminder": rem}


@router.delete("/reminders/{reminder_id}", dependencies=[Depends(require_auth)])
def reminders_delete(reminder_id: int, request: Request) -> dict[str, object]:
    settings = _settings(request)
    removed = services.delete_reminder(settings.db_path, str(reminder_id))
    if not removed:
        raise HTTPException(status_code=404, detail="Lembrete não encontrado.")
    return {"removed": removed}


# --- Estoque Doméstico e Memória Factual (100% local, sem IA) ---
@router.get("/inventory", dependencies=[Depends(require_auth)])
def inventory_list(
    request: Request,
    name: str | None = Query(default=None),
    location: str | None = Query(default=None),
) -> dict[str, object]:
    settings = _settings(request)
    try:
        items = services.query_inventory(settings.db_path, name=name, location=location)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"items": items}


@router.post("/inventory", status_code=status.HTTP_201_CREATED, dependencies=[Depends(require_auth)])
def inventory_upsert(payload: schemas.InventoryUpsertInput, request: Request) -> dict[str, object]:
    settings = _settings(request)
    try:
        item = services.upsert_inventory_item(
            settings.db_path,
            name=payload.name,
            location=payload.location,
            quantity=payload.quantity,
            unit=payload.unit,
            mode=payload.mode,
            tz=settings.tzinfo,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"item": item}


@router.patch("/inventory/{item_id}", dependencies=[Depends(require_auth)])
def inventory_patch(
    item_id: int, payload: schemas.InventoryPatch, request: Request
) -> dict[str, object]:
    settings = _settings(request)
    try:
        item = services.patch_inventory_item(
            settings.db_path,
            item_id,
            quantity=payload.quantity,
            unit=payload.unit,
            location=payload.location,
            name=payload.name,
            tz=settings.tzinfo,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if not item:
        raise HTTPException(status_code=404, detail="Item de estoque não encontrado.")
    return {"item": item}


@router.delete("/inventory/{item_id}", dependencies=[Depends(require_auth)])
def inventory_delete(item_id: int, request: Request) -> dict[str, object]:
    settings = _settings(request)
    removed = services.delete_inventory_item(settings.db_path, str(item_id))
    if not removed:
        raise HTTPException(status_code=404, detail="Item de estoque não encontrado.")
    return {"removed": removed}


@router.get("/memory", dependencies=[Depends(require_auth)])
def memory_list(
    request: Request,
    q: str | None = Query(default=None),
) -> dict[str, object]:
    settings = _settings(request)
    memories = (
        services.search_memory(settings.db_path, q)
        if q and q.strip()
        else services.list_memories(settings.db_path)
    )
    return {"memories": memories}


@router.post("/memory", status_code=status.HTTP_201_CREATED, dependencies=[Depends(require_auth)])
def memory_create(payload: schemas.MemorySaveInput, request: Request) -> dict[str, object]:
    settings = _settings(request)
    try:
        mem = services.save_memory(
            settings.db_path, payload.topic, payload.fact, tz=settings.tzinfo
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"memory": mem}


@router.patch("/memory/{memory_id}", dependencies=[Depends(require_auth)])
def memory_patch(
    memory_id: int, payload: schemas.MemoryPatch, request: Request
) -> dict[str, object]:
    settings = _settings(request)
    mem = services.update_memory(
        settings.db_path,
        memory_id,
        topic=payload.topic,
        fact=payload.fact,
        tz=settings.tzinfo,
    )
    if not mem:
        raise HTTPException(status_code=404, detail="Memória não encontrada.")
    return {"memory": mem}


@router.delete("/memory/{memory_id}", dependencies=[Depends(require_auth)])
def memory_delete(memory_id: int, request: Request) -> dict[str, object]:
    settings = _settings(request)
    removed = services.delete_memory(settings.db_path, memory_id)
    if not removed:
        raise HTTPException(status_code=404, detail="Memória não encontrada.")
    return {"removed": removed}


# --- Registros de vida (100% local, sem IA) ---
def _optional_days(raw: str | None) -> int | None:
    """days opcional da listagem: vazio = sem janela; não numérico = 400."""
    if raw is None or not raw.strip():
        return None
    try:
        return int(raw.strip())
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="O número de dias deve ser inteiro.") from exc


@router.get("/lifelog", dependencies=[Depends(require_auth)])
def lifelog_list(
    request: Request,
    kind: str | None = Query(default=None),
    name: str | None = Query(default=None),
    days: str | None = Query(default=None),
    limit: int = Query(default=100, ge=1, le=lifelog.LIST_MAX_LIMIT),
) -> dict[str, object]:
    settings = _settings(request)
    try:
        entries = lifelog.list_entries(
            settings.db_path,
            kind=kind,
            name=name,
            days=_optional_days(days),
            limit=limit,
            tz=settings.tzinfo,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"entries": entries}


@router.post("/lifelog", status_code=status.HTTP_201_CREATED, dependencies=[Depends(require_auth)])
def lifelog_create(payload: schemas.LifeEntryCreate, request: Request) -> dict[str, object]:
    settings = _settings(request)
    try:
        entry = lifelog.add_entry(
            settings.db_path,
            payload.kind,
            payload.name,
            value=payload.value,
            unit=payload.unit or "",
            note=payload.note or "",
            occurred_at=payload.occurred_at,
            source="tab",
            tz=settings.tzinfo,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if entry is None:  # só com import_key repetida, que a aba não envia
        raise HTTPException(status_code=409, detail="Registro repetido.")
    return {"entry": entry}


@router.get("/lifelog/stats", dependencies=[Depends(require_auth)])
def lifelog_stats(
    request: Request,
    kind: str | None = Query(default=None),
    name: str | None = Query(default=None),
    days: int = Query(default=7),
) -> dict[str, object]:
    settings = _settings(request)
    try:
        return lifelog.life_stats(
            settings.db_path, kind=kind, name=name, days=days, tz=settings.tzinfo
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/lifelog/productivity", dependencies=[Depends(require_auth)])
def lifelog_productivity(request: Request, days: int = Query(default=7)) -> dict[str, object]:
    settings = _settings(request)
    try:
        return lifelog.productivity_stats(settings.db_path, days=days, tz=settings.tzinfo)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/lifelog/timeline", dependencies=[Depends(require_auth)])
def lifelog_timeline(
    request: Request,
    days: int = Query(default=7),
    limit: int = Query(default=100, ge=1, le=lifelog.TIMELINE_MAX_LIMIT),
) -> dict[str, object]:
    settings = _settings(request)
    try:
        return lifelog.activity_timeline(
            settings.db_path, days=days, limit=limit, tz=settings.tzinfo
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/lifelog/today", dependencies=[Depends(require_auth)])
def lifelog_today(request: Request) -> dict[str, object]:
    settings = _settings(request)
    return lifelog.today_snapshot(settings.db_path, tz=settings.tzinfo)


@router.delete("/lifelog/{entry_id}", dependencies=[Depends(require_auth)])
def lifelog_delete(entry_id: int, request: Request) -> dict[str, object]:
    settings = _settings(request)
    removed = lifelog.delete_entry(settings.db_path, entry_id)
    if not removed:
        raise HTTPException(status_code=404, detail="Registro não encontrado.")
    return {"removed": removed}
