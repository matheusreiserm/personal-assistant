"""Registro e executor tipado de ferramentas (sem SQL livre ou shell)."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from pydantic import BaseModel, ValidationError

from app import lifelog, schemas, services
from app.config import Settings


@dataclass(frozen=True, slots=True)
class ToolSpec:
    """Definição tipada de uma ferramenta invocável pelo LLM.

    needs_confirmation: a tool tem um campo `confirmed` que só o usuário pode ligar
    (botão ou "sim"); vindo do modelo, ele é ignorado e a ação vira pendência.
    """

    name: str
    description: str
    input_model: type[BaseModel]
    handler: Callable[[Settings, Any], dict[str, Any]]
    needs_confirmation: bool = False


def _tool_result(
    ok: bool,
    action: str,
    summary: str,
    data: dict[str, Any] | None = None,
    requires_confirmation: bool = False,
) -> dict[str, Any]:
    return {
        "ok": ok,
        "action": action,
        "summary": summary,
        "data": data or {},
        "requires_confirmation": requires_confirmation,
    }


# --- Handlers: Lista de Compras ---
def _h_add_shopping(settings: Settings, args: schemas.ShoppingAddInput) -> dict[str, Any]:
    saved = services.add_shopping_items(
        settings.db_path, args.items, quantity=args.quantity, tz=settings.tzinfo
    )
    names = ", ".join(item["name"] for item in saved)
    return _tool_result(
        True,
        "add_shopping_items",
        f"Adicionado à lista de compras: {names}",
        {"items": saved},
    )


def _h_list_shopping(settings: Settings, args: schemas.ShoppingListInput) -> dict[str, Any]:
    items = services.list_shopping_items(
        settings.db_path, include_checked=args.include_checked
    )
    pending = [i for i in items if not i["checked"]]
    return _tool_result(
        True,
        "list_shopping_items",
        f"{len(pending)} item(ns) pendente(s) na lista de compras",
        {"items": items, "pending_count": len(pending)},
    )


def _h_toggle_shopping(settings: Settings, args: schemas.ShoppingToggleInput) -> dict[str, Any]:
    updated = services.toggle_shopping_item(
        settings.db_path, args.name_or_id, checked=args.checked, tz=settings.tzinfo
    )
    if not updated:
        return _tool_result(
            False,
            "toggle_shopping_item",
            f"Item não encontrado na lista de compras: {args.name_or_id}",
        )
    estado = "comprado" if updated["checked"] else "pendente"
    return _tool_result(
        True,
        "toggle_shopping_item",
        f"{updated['name']} marcado como {estado}",
        {"item": updated},
    )


def _h_remove_shopping(settings: Settings, args: schemas.ShoppingRemoveInput) -> dict[str, Any]:
    removed = services.remove_shopping_item(settings.db_path, args.name_or_id)
    if not removed:
        return _tool_result(
            False,
            "remove_shopping_item",
            f"Item não encontrado na lista de compras: {args.name_or_id}",
        )
    return _tool_result(
        True,
        "remove_shopping_item",
        f"Removido da lista de compras: {removed['name']}",
        {"item": removed},
    )


def _h_clear_shopping(settings: Settings, args: schemas.ShoppingClearInput) -> dict[str, Any]:
    if not args.confirmed:
        items = services.list_shopping_items(settings.db_path, include_checked=True)
        target_count = (
            sum(1 for i in items if i["checked"]) if args.only_checked else len(items)
        )
        if target_count == 0:
            return _tool_result(
                True,
                "clear_shopping_list",
                "Nada para remover da lista de compras.",
                {"deleted_count": 0},
            )
        alvo = "marcado(s) como comprado(s)" if args.only_checked else "da lista de compras"
        label = f"remover {target_count} item(ns) {alvo}"
        return _tool_result(
            False,
            "clear_shopping_list",
            f"Confirmação necessária para {label}. "
            "O usuário confirma respondendo 'sim' ou pelo botão Confirmar.",
            {"target_count": target_count, "only_checked": args.only_checked, "action_label": label},
            requires_confirmation=True,
        )
    deleted_count = services.clear_shopping_items(
        settings.db_path, only_checked=args.only_checked
    )
    return _tool_result(
        True,
        "clear_shopping_list",
        f"{deleted_count} item(ns) removido(s) da lista de compras.",
        {"deleted_count": deleted_count},
    )


# --- Handlers: Tarefas, Lembretes e Resumo Diário ---
def _h_create_task(settings: Settings, args: schemas.TaskCreateInput) -> dict[str, Any]:
    try:
        task = services.create_task(
            settings.db_path,
            args.title,
            due_date=args.due_date,
            notes=args.notes,
            tz=settings.tzinfo,
        )
    except ValueError as exc:
        return _tool_result(False, "create_task", str(exc))
    return _tool_result(
        True,
        "create_task",
        f"Tarefa criada: {task['title']}",
        {"task": task},
    )


def _h_list_tasks(settings: Settings, args: schemas.TaskListInput) -> dict[str, Any]:
    try:
        tasks = services.list_tasks(
            settings.db_path,
            status=args.status,
            due_date=args.due_date,
            tz=settings.tzinfo,
        )
    except ValueError as exc:
        return _tool_result(False, "list_tasks", str(exc))
    return _tool_result(
        True,
        "list_tasks",
        f"{len(tasks)} tarefa(s) encontrada(s)",
        {"tasks": tasks},
    )


def _h_complete_task(settings: Settings, args: schemas.TaskRefInput) -> dict[str, Any]:
    task = services.complete_task(
        settings.db_path, args.task_id_or_title, tz=settings.tzinfo
    )
    if not task:
        return _tool_result(False, "complete_task", f"Tarefa não encontrada: {args.task_id_or_title}")
    return _tool_result(True, "complete_task", f"Tarefa concluída: {task['title']}", {"task": task})


def _h_delete_task(settings: Settings, args: schemas.TaskRefInput) -> dict[str, Any]:
    task = services.delete_task(settings.db_path, args.task_id_or_title)
    if not task:
        return _tool_result(False, "delete_task", f"Tarefa não encontrada: {args.task_id_or_title}")
    return _tool_result(True, "delete_task", f"Tarefa excluída: {task['title']}", {"task": task})


def _h_create_reminder(settings: Settings, args: schemas.ReminderCreateInput) -> dict[str, Any]:
    try:
        rem = services.create_reminder(
            settings.db_path, args.message, args.remind_at, tz=settings.tzinfo
        )
    except ValueError as exc:
        return _tool_result(False, "create_reminder", str(exc))
    return _tool_result(
        True,
        "create_reminder",
        f"Lembrete salvo: {rem['message']} ({rem['remind_at']})",
        {"reminder": rem},
    )


def _h_list_reminders(settings: Settings, args: schemas.ReminderListInput) -> dict[str, Any]:
    reminders = services.list_reminders(
        settings.db_path, status=args.status, day=args.day, tz=settings.tzinfo
    )
    return _tool_result(
        True,
        "list_reminders",
        f"{len(reminders)} lembrete(s) encontrado(s)",
        {"reminders": reminders},
    )


def _h_complete_reminder(settings: Settings, args: schemas.ReminderRefInput) -> dict[str, Any]:
    rem = services.complete_reminder(
        settings.db_path, args.reminder_id_or_text, tz=settings.tzinfo
    )
    if not rem:
        return _tool_result(
            False, "complete_reminder", f"Lembrete não encontrado: {args.reminder_id_or_text}"
        )
    return _tool_result(
        True, "complete_reminder", f"Lembrete concluído: {rem['message']}", {"reminder": rem}
    )


def _h_delete_reminder(settings: Settings, args: schemas.ReminderRefInput) -> dict[str, Any]:
    rem = services.delete_reminder(settings.db_path, args.reminder_id_or_text)
    if not rem:
        return _tool_result(
            False, "delete_reminder", f"Lembrete não encontrado: {args.reminder_id_or_text}"
        )
    return _tool_result(
        True, "delete_reminder", f"Lembrete excluído: {rem['message']}", {"reminder": rem}
    )


def _h_reschedule_reminder(
    settings: Settings, args: schemas.ReminderRescheduleInput
) -> dict[str, Any]:
    try:
        rem = services.reschedule_reminder(
            settings.db_path, args.reminder_id_or_text, args.remind_at, tz=settings.tzinfo
        )
    except ValueError as exc:
        return _tool_result(False, "reschedule_reminder", str(exc))
    if not rem:
        return _tool_result(
            False, "reschedule_reminder", f"Lembrete não encontrado: {args.reminder_id_or_text}"
        )
    return _tool_result(
        True,
        "reschedule_reminder",
        f"Lembrete reagendado: {rem['message']} ({rem['remind_at']})",
        {"reminder": rem},
    )


def _h_daily_summary(settings: Settings, args: schemas.DailySummaryInput) -> dict[str, Any]:
    summary = services.get_daily_summary(
        settings.db_path, day=args.day, tz=settings.tzinfo
    )
    return _tool_result(
        True,
        "get_daily_summary",
        f"Resumo consolidado ({args.day}) em {settings.timezone}",
        summary,
    )


# --- Handlers: Estoque Doméstico e Memória Factual ---
def _h_upsert_inventory(settings: Settings, args: schemas.InventoryUpsertInput) -> dict[str, Any]:
    try:
        item = services.upsert_inventory_item(
            settings.db_path,
            name=args.name,
            location=args.location,
            quantity=args.quantity,
            unit=args.unit,
            mode=args.mode,
            tz=settings.tzinfo,
        )
    except ValueError as exc:
        return _tool_result(False, "upsert_inventory_item", str(exc))
    return _tool_result(
        True,
        "upsert_inventory_item",
        f"Estoque atualizado: {item['name']} ({item['quantity']} {item['unit']}) em {item['location']}",
        {"item": item},
    )


def _h_query_inventory(settings: Settings, args: schemas.InventoryQueryInput) -> dict[str, Any]:
    try:
        items = services.query_inventory(
            settings.db_path, name=args.name, location=args.location
        )
    except ValueError as exc:
        return _tool_result(False, "query_inventory", str(exc))
    return _tool_result(
        True,
        "query_inventory",
        f"{len(items)} item(ns) encontrado(s) no estoque",
        {"items": items},
    )


def _h_delete_inventory(settings: Settings, args: schemas.InventoryDeleteInput) -> dict[str, Any]:
    try:
        removed = services.delete_inventory_item(
            settings.db_path, args.item_id_or_name, location=args.location
        )
    except ValueError as exc:
        return _tool_result(False, "delete_inventory_item", str(exc))
    if not removed:
        return _tool_result(
            False, "delete_inventory_item", f"Item não encontrado no estoque: {args.item_id_or_name}"
        )
    return _tool_result(
        True,
        "delete_inventory_item",
        f"Removido do estoque: {removed['name']} ({removed['location']})",
        {"item": removed},
    )


def _h_save_memory(settings: Settings, args: schemas.MemorySaveInput) -> dict[str, Any]:
    try:
        mem = services.save_memory(
            settings.db_path, args.topic, args.fact, tz=settings.tzinfo
        )
    except ValueError as exc:
        return _tool_result(False, "save_memory", str(exc))
    return _tool_result(
        True,
        "save_memory",
        f"Memória salva ({mem['topic']}): {mem['fact']}",
        {"memory": mem},
    )


def _h_search_memory(settings: Settings, args: schemas.MemorySearchInput) -> dict[str, Any]:
    results = services.search_memory(settings.db_path, args.query)
    return _tool_result(
        True,
        "search_memory",
        f"{len(results)} memória(s) encontrada(s)",
        {"memories": results},
    )


def _h_update_memory(settings: Settings, args: schemas.MemoryUpdateInput) -> dict[str, Any]:
    mem = services.update_memory(
        settings.db_path,
        args.memory_id,
        topic=args.topic,
        fact=args.fact,
        tz=settings.tzinfo,
    )
    if not mem:
        return _tool_result(False, "update_memory", f"Memória não encontrada: {args.memory_id}")
    return _tool_result(
        True, "update_memory", f"Memória atualizada: {mem['topic']}", {"memory": mem}
    )


def _h_delete_memory(settings: Settings, args: schemas.MemoryDeleteInput) -> dict[str, Any]:
    removed = services.delete_memory(settings.db_path, args.memory_id)
    if not removed:
        return _tool_result(False, "delete_memory", f"Memória não encontrada: {args.memory_id}")
    return _tool_result(
        True, "delete_memory", f"Memória removida: {removed['topic']}", {"memory": removed}
    )


# --- Handlers: Registros de vida (agente "vida") ---
_LIFE_FIELDS = ("id", "kind", "name", "value", "unit", "note", "occurred_at", "source")


def _compact_entry(entry: dict[str, Any]) -> dict[str, Any]:
    """Só os campos úteis ao modelo (sem name_norm, import_key, created_at)."""
    return {key: entry.get(key) for key in _LIFE_FIELDS}


def _fmt_num(value: Any) -> str:
    number = float(value)
    return str(int(number)) if number.is_integer() else f"{number:.2f}".rstrip("0").replace(".", ",")


def _fmt_when(raw: str) -> str:
    """'2026-12-16T14:00:00-03:00' -> '16/12 14:00'."""
    return f"{raw[8:10]}/{raw[5:7]} {raw[11:16]}" if raw and len(raw) >= 16 else raw or ""


def _life_label(entry: dict[str, Any]) -> str:
    kind, name, value = entry["kind"], entry["name"], entry.get("value")
    unit = f" {entry['unit']}" if entry.get("unit") else ""
    if kind == "focus":
        return f"foco em {name} ({_fmt_num(value)} min)"
    if kind == "metric":
        return f"{name} = {_fmt_num(value)}{unit}"
    if kind == "habit":
        extra = f" ({_fmt_num(value)}{unit})" if value is not None and float(value) != 1 else ""
        return f"hábito {name}{extra}"
    return f"nota: {name}"


def _period_label(period: dict[str, Any]) -> str:
    start, end, days = period.get("start", ""), period.get("end", ""), period.get("days")
    unit = "dia" if days == 1 else "dias"
    return f"{days} {unit} ({start[8:10]}/{start[5:7]} a {end[8:10]}/{end[5:7]})"


def _h_log_life(settings: Settings, args: schemas.LifeLogInput) -> dict[str, Any]:
    try:
        entry = lifelog.add_entry(
            settings.db_path,
            args.kind,
            args.name,
            value=args.value,
            unit=args.unit,
            note=args.note,
            occurred_at=args.occurred_at,
            source="chat",
            tz=settings.tzinfo,
        )
    except ValueError as exc:
        return _tool_result(False, "log_life_entry", str(exc))
    if entry is None:  # só aconteceria com import_key repetida
        return _tool_result(False, "log_life_entry", "Registro repetido; nada foi gravado.")
    return _tool_result(
        True,
        "log_life_entry",
        f"Registrado: {_life_label(entry)} em {_fmt_when(entry['occurred_at'])}",
        {"entry": _compact_entry(entry)},
    )


def _h_list_life(settings: Settings, args: schemas.LifeListInput) -> dict[str, Any]:
    try:
        entries = lifelog.list_entries(
            settings.db_path,
            kind=args.kind,
            name=args.name,
            days=args.days,
            limit=args.limit,
            tz=settings.tzinfo,
        )
    except ValueError as exc:
        return _tool_result(False, "list_life_entries", str(exc))
    return _tool_result(
        True,
        "list_life_entries",
        f"{len(entries)} registro(s) nos últimos {args.days} dia(s)",
        {"entries": [_compact_entry(e) for e in entries], "days": args.days},
    )


def _h_delete_life(settings: Settings, args: schemas.LifeDeleteInput) -> dict[str, Any]:
    removed = lifelog.delete_entry(settings.db_path, args.entry_id)
    if not removed:
        return _tool_result(
            False, "delete_life_entry", f"Registro não encontrado: {args.entry_id}"
        )
    return _tool_result(
        True,
        "delete_life_entry",
        f"Registro excluído: {_life_label(removed)} de {_fmt_when(removed['occurred_at'])}",
        {"entry": _compact_entry(removed)},
    )


def _h_life_stats(settings: Settings, args: schemas.LifeStatsInput) -> dict[str, Any]:
    try:
        stats = lifelog.life_stats(
            settings.db_path, kind=args.kind, name=args.name, days=args.days, tz=settings.tzinfo
        )
    except ValueError as exc:
        return _tool_result(False, "get_life_stats", str(exc))
    summary = (
        f"{stats['count']} registro(s) em {_period_label(stats['period'])}, "
        f"{stats['days_active']} dia(s) com registro"
    )
    if not stats["enough_data"]:
        summary += "; poucos dados para tirar conclusões"
    return _tool_result(True, "get_life_stats", summary, stats)


def _h_productivity(settings: Settings, args: schemas.ProductivityStatsInput) -> dict[str, Any]:
    try:
        stats = lifelog.productivity_stats(settings.db_path, days=args.days, tz=settings.tzinfo)
    except ValueError as exc:
        return _tool_result(False, "get_productivity_stats", str(exc))
    tasks, focus = stats["tasks"], stats["focus"]
    summary = (
        f"Em {_period_label(stats['period'])}: {tasks['completed']} tarefa(s) concluída(s), "
        f"{tasks['created']} criada(s), {tasks['pending_now']} pendente(s) agora; "
        f"{_fmt_num(focus['minutes'])} min de foco em {focus['sessions']} sessão(ões)"
    )
    return _tool_result(True, "get_productivity_stats", summary, stats)


def _h_timeline(settings: Settings, args: schemas.ActivityTimelineInput) -> dict[str, Any]:
    try:
        timeline = lifelog.activity_timeline(
            settings.db_path, days=args.days, limit=args.limit, tz=settings.tzinfo
        )
    except ValueError as exc:
        return _tool_result(False, "get_activity_timeline", str(exc))
    summary = f"{len(timeline['events'])} evento(s) em {_period_label(timeline['period'])}"
    if timeline["truncated"]:
        summary += " (só os mais recentes)"
    return _tool_result(True, "get_activity_timeline", summary, timeline)


def build_default_registry() -> dict[str, ToolSpec]:
    """Constrói o registro oficial de ferramentas permitidas."""
    specs = [
        ToolSpec(
            name="add_shopping_items",
            description="Adiciona um ou mais itens à lista de compras.",
            input_model=schemas.ShoppingAddInput,
            handler=_h_add_shopping,
        ),
        ToolSpec(
            name="list_shopping_items",
            description="Consulta os itens atuais da lista de compras.",
            input_model=schemas.ShoppingListInput,
            handler=_h_list_shopping,
        ),
        ToolSpec(
            name="toggle_shopping_item",
            description="Marca ou desmarca um item da lista de compras.",
            input_model=schemas.ShoppingToggleInput,
            handler=_h_toggle_shopping,
        ),
        ToolSpec(
            name="remove_shopping_item",
            description="Remove um item específico da lista de compras.",
            input_model=schemas.ShoppingRemoveInput,
            handler=_h_remove_shopping,
        ),
        ToolSpec(
            name="clear_shopping_list",
            description=(
                "Limpa itens comprados ou toda a lista. Nunca executa direto: devolve "
                "requires_confirmation e o usuário confirma pelo app."
            ),
            input_model=schemas.ShoppingClearInput,
            handler=_h_clear_shopping,
            needs_confirmation=True,
        ),
        ToolSpec(
            name="create_task",
            description="Cria uma nova tarefa com data opcional (hoje, amanhã ou YYYY-MM-DD).",
            input_model=schemas.TaskCreateInput,
            handler=_h_create_task,
        ),
        ToolSpec(
            name="list_tasks",
            description="Lista tarefas pendentes, concluídas ou todas.",
            input_model=schemas.TaskListInput,
            handler=_h_list_tasks,
        ),
        ToolSpec(
            name="complete_task",
            description="Marca uma tarefa como concluída pelo ID ou título.",
            input_model=schemas.TaskRefInput,
            handler=_h_complete_task,
        ),
        ToolSpec(
            name="delete_task",
            description="Exclui uma tarefa pelo ID ou título.",
            input_model=schemas.TaskRefInput,
            handler=_h_delete_task,
        ),
        ToolSpec(
            name="create_reminder",
            description="Cria um lembrete com data e hora no fuso America/Sao_Paulo.",
            input_model=schemas.ReminderCreateInput,
            handler=_h_create_reminder,
        ),
        ToolSpec(
            name="list_reminders",
            description="Consulta lembretes pendentes ou concluídos.",
            input_model=schemas.ReminderListInput,
            handler=_h_list_reminders,
        ),
        ToolSpec(
            name="complete_reminder",
            description="Marca um lembrete como concluído pelo ID ou texto.",
            input_model=schemas.ReminderRefInput,
            handler=_h_complete_reminder,
        ),
        ToolSpec(
            name="delete_reminder",
            description="Exclui um lembrete pelo ID ou texto.",
            input_model=schemas.ReminderRefInput,
            handler=_h_delete_reminder,
        ),
        ToolSpec(
            name="reschedule_reminder",
            description=(
                "Reagenda ou adia um lembrete (pelo ID ou texto) para nova data e hora "
                "em America/Sao_Paulo; ele volta a tocar no novo horário."
            ),
            input_model=schemas.ReminderRescheduleInput,
            handler=_h_reschedule_reminder,
        ),
        ToolSpec(
            name="get_daily_summary",
            description="Consolida tarefas e lembretes de hoje, amanhã ou ambos.",
            input_model=schemas.DailySummaryInput,
            handler=_h_daily_summary,
        ),
        ToolSpec(
            name="upsert_inventory_item",
            description="Registra ou atualiza quantidade de alimento no estoque (geladeira, freezer, armario, despensa).",
            input_model=schemas.InventoryUpsertInput,
            handler=_h_upsert_inventory,
        ),
        ToolSpec(
            name="query_inventory",
            description="Consulta alimentos em estoque filtrando por nome e/ou local.",
            input_model=schemas.InventoryQueryInput,
            handler=_h_query_inventory,
        ),
        ToolSpec(
            name="delete_inventory_item",
            description="Remove um alimento do estoque por ID ou nome.",
            input_model=schemas.InventoryDeleteInput,
            handler=_h_delete_inventory,
        ),
        ToolSpec(
            name="save_memory",
            description="Guarda um fato ou referência pessoal na memória de longo prazo.",
            input_model=schemas.MemorySaveInput,
            handler=_h_save_memory,
        ),
        ToolSpec(
            name="search_memory",
            description="Busca fatos e referências pessoais salvos anteriormente.",
            input_model=schemas.MemorySearchInput,
            handler=_h_search_memory,
        ),
        ToolSpec(
            name="update_memory",
            description="Edita uma memória factual existente pelo memory_id.",
            input_model=schemas.MemoryUpdateInput,
            handler=_h_update_memory,
        ),
        ToolSpec(
            name="delete_memory",
            description="Remove uma memória factual existente pelo memory_id.",
            input_model=schemas.MemoryDeleteInput,
            handler=_h_delete_memory,
        ),
        ToolSpec(
            name="log_life_entry",
            description=(
                "Grava um registro de vida no banco: hábito feito (habit), sessão de foco em "
                "minutos (focus), medida numérica (metric) ou anotação (note). Sem occurred_at, "
                "vale agora; aceita 'ontem às 14h', DD/MM ou ISO, nunca no futuro."
            ),
            input_model=schemas.LifeLogInput,
            handler=_h_log_life,
        ),
        ToolSpec(
            name="list_life_entries",
            description=(
                "Lista os registros de vida gravados (mais recentes primeiro), com IDs, "
                "filtrando por tipo, nome e janela de dias."
            ),
            input_model=schemas.LifeListInput,
            handler=_h_list_life,
        ),
        ToolSpec(
            name="delete_life_entry",
            description="Exclui um único registro de vida pelo entry_id.",
            input_model=schemas.LifeDeleteInput,
            handler=_h_delete_life,
        ),
        ToolSpec(
            name="get_life_stats",
            description=(
                "Estatísticas dos registros de vida em 7, 30 ou 90 dias, calculadas no banco: "
                "contagem, total e média, dias ativos, sequência atual e melhor, por dia da "
                "semana, por faixa do dia e por nome. enough_data=false indica poucos registros."
            ),
            input_model=schemas.LifeStatsInput,
            handler=_h_life_stats,
        ),
        ToolSpec(
            name="get_productivity_stats",
            description=(
                "Produtividade em 7, 30 ou 90 dias, calculada no banco: tarefas criadas e "
                "concluídas (completion_rate pode passar de 1 quando se concluem tarefas "
                "antigas), pendentes e atrasadas, lembretes, adiamentos e minutos de foco."
            ),
            input_model=schemas.ProductivityStatsInput,
            handler=_h_productivity,
        ),
        ToolSpec(
            name="get_activity_timeline",
            description=(
                "Linha do tempo do que o usuário fez em 1 a 90 dias, a partir do banco: tarefas "
                "criadas e concluídas, lembretes feitos ou adiados, memórias salvas e registros "
                "de vida, em ordem cronológica."
            ),
            input_model=schemas.ActivityTimelineInput,
            handler=_h_timeline,
        ),
    ]
    # Integrações externas (app/integrations/*.py) acrescentam as próprias tools
    from app.integrations import integration_tools

    specs.extend(integration_tools())
    registry = {spec.name: spec for spec in specs}
    if len(registry) != len(specs):
        raise ValueError("Há tools com nome repetido no registro.")
    return registry


class ToolExecutor:
    """Executor central que valida e executa apenas tools registradas."""

    # Execução de agente em andamento; o InstrumentedExecutor preenche
    run_id: int | None = None

    def __init__(self, settings: Settings, registry: dict[str, ToolSpec] | None = None):
        self.settings = settings
        self.registry = registry if registry is not None else build_default_registry()

    def list_specs(self) -> list[ToolSpec]:
        return list(self.registry.values())

    def execute(
        self,
        tool_name: str,
        raw_args: dict[str, Any] | None = None,
        *,
        trusted: bool = False,
    ) -> dict[str, Any]:
        """Executa uma tool registrada.

        trusted=True só para ações já confirmadas pelo usuário (botão ou "sim"). Sem ele,
        tools com needs_confirmation rodam com confirmed=False e viram uma pendência.
        """
        spec = self.registry.get(tool_name)
        if not spec:
            return _tool_result(
                False,
                tool_name,
                f"Ferramenta não permitida ou desconhecida: {tool_name}",
            )
        args = dict(raw_args or {})
        gated = spec.needs_confirmation and not trusted
        if gated:
            args["confirmed"] = False  # o modelo nunca confirma sozinho
        try:
            validated = spec.input_model.model_validate(args)
        except ValidationError as exc:
            return _tool_result(
                False,
                tool_name,
                f"Parâmetros inválidos para {tool_name}: {exc.errors()[0].get('msg', 'erro')}",
            )
        outcome = spec.handler(self.settings, validated)
        if gated and outcome.get("requires_confirmation"):
            data = outcome.setdefault("data", {})
            pending = services.create_pending_action(
                self.settings.db_path,
                tool=tool_name,
                args={**validated.model_dump(), "confirmed": True},
                summary=str(data.get("action_label") or outcome.get("summary", "")),
                ttl_s=self.settings.pending_action_ttl_s,
                run_id=self.run_id,
                tz=self.settings.tzinfo,
            )
            data["pending_action"] = {"id": pending["id"], "expires_at": pending["expires_at"]}
        return outcome
