"""Modelos Pydantic v2 para API REST e contratos tipados das ferramentas."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field

InventoryLocation = Literal["geladeira", "freezer", "armario", "despensa"]
TaskStatusFilter = Literal["pending", "done", "all"]
SummaryDay = Literal["hoje", "amanha", "ambos"]


# --- Auth & Chat ---
class LoginRequest(BaseModel):
    pin: str = Field(..., min_length=1, max_length=64)


class ChatRequest(BaseModel):
    message: str = Field(..., min_length=1, max_length=2000)


class ActionRecordOut(BaseModel):
    tool: str
    ok: bool
    summary: str
    data: dict[str, Any] = Field(default_factory=dict)
    requires_confirmation: bool = False


class PersonaOut(BaseModel):
    id: str
    name: str
    label: str = ""
    aliases: list[str]
    avatar_url: str | None = None
    fallback_initials: str
    voice_preset: dict[str, Any] = Field(default_factory=dict)
    reader_label: str | None = None


class PersonaSwitchRequest(BaseModel):
    persona_id: str = Field(..., min_length=1, max_length=40)


class TTSRequest(BaseModel):
    text: str = Field(..., min_length=1, max_length=1000)
    persona_id: str | None = Field(default=None, max_length=40)


class PendingActionOut(BaseModel):
    id: int
    tool: str
    summary: str
    status: str
    expires_at: str


class ChatResponse(BaseModel):
    reply: str
    configured: bool = True
    actions: list[ActionRecordOut] = Field(default_factory=list)
    persona: PersonaOut | None = None
    pending_action: PendingActionOut | None = None
    agent_id: str = ""


class AlertSnoozeRequest(BaseModel):
    preset: Literal["10min", "1h", "amanha_9h"]


# --- Lista de Compras ---
class ShoppingAddInput(BaseModel):
    items: list[str] = Field(..., min_length=1, max_length=30, description="Itens a adicionar")
    quantity: str = Field(default="1", max_length=40, description="Quantidade padrão")


class ShoppingItemCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=120)
    quantity: str = Field(default="1", max_length=40)


class ShoppingItemPatch(BaseModel):
    checked: bool | None = None
    quantity: str | None = Field(default=None, max_length=40)
    name: str | None = Field(default=None, min_length=1, max_length=120)


class ShoppingListInput(BaseModel):
    include_checked: bool = Field(default=True, description="Incluir itens já marcados")


class ShoppingToggleInput(BaseModel):
    name_or_id: str = Field(..., min_length=1, max_length=120, description="Nome ou ID do item")
    checked: bool = Field(default=True, description="True para marcar como comprado")


class ShoppingRemoveInput(BaseModel):
    name_or_id: str = Field(..., min_length=1, max_length=120, description="Nome ou ID do item")


class ShoppingClearInput(BaseModel):
    only_checked: bool = Field(default=True, description="Remover apenas marcados")
    confirmed: bool = Field(
        default=False,
        description="Ignorado quando enviado pelo assistente: a confirmação é feita pelo usuário no app",
    )


# --- Tarefas ---
class TaskCreateInput(BaseModel):
    title: str = Field(..., min_length=1, max_length=200, description="Título da tarefa")
    due_date: str | None = Field(
        default=None,
        max_length=40,
        description="Data prevista (ex: hoje, amanhã ou YYYY-MM-DD)",
    )
    notes: str = Field(default="", max_length=500, description="Observações opcionais")


class TaskPatch(BaseModel):
    status: Literal["pending", "done"] | None = None
    title: str | None = Field(default=None, min_length=1, max_length=200)
    due_date: str | None = Field(default=None, max_length=40)
    notes: str | None = Field(default=None, max_length=500)


class TaskListInput(BaseModel):
    status: TaskStatusFilter = Field(default="pending")
    due_date: str | None = Field(default=None, max_length=40)


class TaskRefInput(BaseModel):
    task_id_or_title: str = Field(..., min_length=1, max_length=200, description="ID ou título")


# --- Lembretes ---
class ReminderCreateInput(BaseModel):
    message: str = Field(..., min_length=1, max_length=250, description="Texto do lembrete")
    remind_at: str = Field(
        ...,
        min_length=1,
        max_length=80,
        description="Data e hora em America/Sao_Paulo (ex: 'amanhã às 08:00' ou ISO-8601)",
    )


class ReminderPatch(BaseModel):
    status: Literal["pending", "done"] | None = None
    message: str | None = Field(default=None, min_length=1, max_length=250)
    remind_at: str | None = Field(default=None, max_length=80)


class ReminderListInput(BaseModel):
    status: TaskStatusFilter = Field(default="pending")
    day: Literal["hoje", "amanha", "todos"] = Field(default="todos")


class ReminderRefInput(BaseModel):
    reminder_id_or_text: str = Field(..., min_length=1, max_length=250, description="ID ou texto")


class ReminderRescheduleInput(BaseModel):
    reminder_id_or_text: str = Field(..., min_length=1, max_length=250, description="ID ou texto")
    remind_at: str = Field(
        ...,
        min_length=1,
        max_length=80,
        description="Nova data e hora em America/Sao_Paulo (ex: 'amanhã às 09:00' ou ISO-8601)",
    )


class DailySummaryInput(BaseModel):
    day: SummaryDay = Field(default="ambos")


# --- Estoque Doméstico ---
class InventoryUpsertInput(BaseModel):
    name: str = Field(..., min_length=1, max_length=120, description="Nome do alimento")
    location: str = Field(
        ...,
        min_length=1,
        max_length=40,
        description="Local: geladeira, freezer, armario ou despensa",
    )
    quantity: float = Field(default=1.0, ge=0.0, le=10000.0)
    unit: str = Field(default="unidade", min_length=1, max_length=40)
    mode: Literal["set", "delta"] = Field(
        default="set",
        description="'set' define a quantidade exata; 'delta' soma/subtrai",
    )


class InventoryPatch(BaseModel):
    quantity: float | None = Field(default=None, ge=0.0, le=10000.0)
    unit: str | None = Field(default=None, min_length=1, max_length=40)
    location: str | None = Field(default=None, max_length=40)
    name: str | None = Field(default=None, min_length=1, max_length=120)


class InventoryQueryInput(BaseModel):
    name: str | None = Field(default=None, max_length=120)
    location: str | None = Field(default=None, max_length=40)


class InventoryDeleteInput(BaseModel):
    item_id_or_name: str = Field(..., min_length=1, max_length=120)
    location: str | None = Field(default=None, max_length=40)


# --- Memória Factual ---
class MemorySaveInput(BaseModel):
    topic: str = Field(..., min_length=1, max_length=120, description="Assunto ou rótulo curto")
    fact: str = Field(..., min_length=1, max_length=1000, description="Fato ou referência")


class MemoryPatch(BaseModel):
    topic: str | None = Field(default=None, min_length=1, max_length=120)
    fact: str | None = Field(default=None, min_length=1, max_length=1000)


class MemorySearchInput(BaseModel):
    query: str = Field(..., min_length=1, max_length=200)


class MemoryUpdateInput(BaseModel):
    memory_id: int = Field(..., ge=1)
    topic: str | None = Field(default=None, min_length=1, max_length=120)
    fact: str | None = Field(default=None, min_length=1, max_length=1000)


class MemoryDeleteInput(BaseModel):
    memory_id: int = Field(..., ge=1)


# --- Registros de vida (agente "vida") ---
LifeKind = Literal["habit", "focus", "metric", "note"]
LifePeriod = Literal[7, 30, 90]


class LifeEntryCreate(BaseModel):
    """Corpo do POST /api/lifelog; tipos e limites finos são validados em app.lifelog (400)."""

    kind: str = Field(..., max_length=40)
    name: str = Field(..., max_length=500)
    value: float | str | None = None
    unit: str | None = Field(default=None, max_length=100)
    note: str | None = Field(default=None, max_length=5000)
    occurred_at: str | None = Field(default=None, max_length=80)


class LifeLogInput(BaseModel):
    kind: LifeKind = Field(
        ...,
        description=(
            "habit = hábito feito (ex.: meditação, academia); focus = sessão de foco, "
            "value em minutos; metric = medida numérica (ex.: sono 7 h, humor 4); "
            "note = anotação livre"
        ),
    )
    name: str = Field(
        ..., min_length=1, max_length=120, description="O quê: 'leitura', 'academia', 'sono'..."
    )
    value: float | None = Field(
        default=None,
        description="Número: minutos de foco (1 a 720) ou valor da métrica; hábito sem valor conta 1",
    )
    unit: str = Field(default="", max_length=20, description="Unidade da métrica (ex.: h, kg)")
    note: str = Field(default="", max_length=2000, description="Observação opcional")
    occurred_at: str | None = Field(
        default=None,
        max_length=80,
        description="Quando foi: vazio = agora; 'hoje às 14h', 'ontem à noite', DD/MM ou ISO-8601",
    )


class LifeListInput(BaseModel):
    kind: LifeKind | None = Field(default=None, description="Filtra pelo tipo")
    name: str | None = Field(default=None, max_length=120, description="Filtra pelo nome exato")
    days: int = Field(default=7, ge=1, le=365, description="Janela em dias, contando hoje")
    limit: int = Field(default=20, ge=1, le=100)


class LifeDeleteInput(BaseModel):
    entry_id: int = Field(..., ge=1, description="ID do registro (veja list_life_entries)")


class LifeStatsInput(BaseModel):
    kind: LifeKind | None = Field(default=None, description="Filtra pelo tipo")
    name: str | None = Field(default=None, max_length=120, description="Filtra pelo nome exato")
    days: LifePeriod = Field(default=7, description="Período: 7, 30 ou 90 dias")


class ProductivityStatsInput(BaseModel):
    days: LifePeriod = Field(default=7, description="Período: 7, 30 ou 90 dias")


class ActivityTimelineInput(BaseModel):
    days: int = Field(default=7, ge=1, le=90, description="Janela em dias, contando hoje")
    limit: int = Field(default=40, ge=1, le=100, description="Máximo de eventos (os mais recentes)")
