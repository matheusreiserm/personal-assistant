"""Conta Google pessoal: Google Agenda, Google Tasks e resumo do Gmail (só leitura).

Sem token (scripts/conectar_google.py nunca rodou) as tools respondem ok=False com a
instrução de conexão. Os serviços vêm de _google_auth.build_service, que os testes
trocam por serviços falsos. Horários sempre no fuso configurado (America/Sao_Paulo).
"""

from __future__ import annotations

import html
import logging
import re
from collections.abc import Callable
from datetime import date, datetime, time, timedelta
from email.utils import parseaddr
from typing import Any, TypeVar
from zoneinfo import ZoneInfo

from pydantic import BaseModel, Field

from app import services
from app.config import Settings
from app.integrations import _google_auth
from app.integrations._google_auth import CONNECT_HINT, GoogleNotConnected
from app.tools import ToolSpec, _tool_result

logger = logging.getLogger("assistant.google")

CALENDAR_ID = "primary"
DEFAULT_TASKLIST = "@default"
SUMMARY_ITEMS = 5
SNIPPET_MAX_CHARS = 200
# IDs de evento: base32hex minúsculo (instâncias recorrentes ganham "_20261216T…")
_EVENT_ID_RE = re.compile(r"[a-z0-9_]{5,1024}")

ArgsT = TypeVar("ArgsT", bound=BaseModel)


# --- Modelos de entrada ---
class CalendarListInput(BaseModel):
    days: int = Field(
        default=2, ge=1, le=30, description="Dias a partir de hoje (1 = só hoje; 2 = hoje e amanhã)"
    )


class CalendarCreateInput(BaseModel):
    title: str = Field(min_length=1, max_length=300, description="Título do evento")
    start: str = Field(
        min_length=1,
        description="Início em português ('amanhã às 14h', '20/12 9h30') ou ISO-8601",
    )
    duration_min: int = Field(
        default=60, ge=5, le=1440, description="Duração em minutos (ignorada se end vier)"
    )
    end: str | None = Field(default=None, description="Fim, no mesmo formato de start (opcional)")
    location: str = Field(default="", max_length=300, description="Local (opcional)")
    description: str = Field(default="", max_length=2000, description="Descrição (opcional)")


class CalendarDeleteInput(BaseModel):
    event_id_or_title: str = Field(
        min_length=1, description="ID do evento (de google_calendar_list) ou título"
    )
    confirmed: bool = Field(
        default=False,
        description="Ignorado quando enviado pelo assistente: a confirmação é feita pelo usuário no app",
    )


class TasksListInput(BaseModel):
    list_name: str | None = Field(default=None, description="Nome da lista; vazio = lista padrão")


class TasksAddInput(BaseModel):
    title: str = Field(min_length=1, max_length=1024, description="Título da tarefa")
    due: str | None = Field(default=None, description="Data: hoje, amanhã, DD/MM ou YYYY-MM-DD")
    list_name: str | None = Field(default=None, description="Nome da lista; vazio = lista padrão")


class TasksCompleteInput(BaseModel):
    task_id_or_title: str = Field(min_length=1, description="ID da tarefa ou título")
    list_name: str | None = Field(default=None, description="Nome da lista; vazio = lista padrão")


class GmailSummaryInput(BaseModel):
    query: str = Field(
        default="is:unread newer_than:2d",
        min_length=1,
        max_length=500,
        description="Busca no formato do Gmail (ex.: 'is:unread newer_than:2d', 'from:banco')",
    )
    max_results: int = Field(default=10, ge=1, le=25, description="Máximo de e-mails")


# --- Auxiliares ---
def _service(settings: Settings, api: str) -> Any:
    return _google_auth.build_service(settings, api)


def _now(settings: Settings) -> datetime:
    return services.now_sp(settings.tzinfo).astimezone(settings.tzinfo)


def _error_text(exc: Exception) -> str:
    status = getattr(exc, "status_code", None) or getattr(getattr(exc, "resp", None), "status", None)
    return f"erro {status}" if status else type(exc).__name__


def _guarded(
    action: str, fn: Callable[[Settings, ArgsT], dict[str, Any]]
) -> Callable[[Settings, ArgsT], dict[str, Any]]:
    """Sem conexão -> instrução; erro de entrada -> mensagem; falha do Google -> ok=False."""

    def handler(settings: Settings, args: ArgsT) -> dict[str, Any]:
        if not _google_auth.is_connected(settings):
            return _tool_result(False, action, CONNECT_HINT)
        try:
            return fn(settings, args)
        except GoogleNotConnected as exc:
            return _tool_result(False, action, str(exc))
        except ValueError as exc:
            return _tool_result(False, action, str(exc))
        except Exception as exc:
            logger.warning("google: %s falhou (%s)", action, _error_text(exc))
            return _tool_result(False, action, f"O Google não respondeu ({_error_text(exc)}).")

    return handler


def _join(items: list[str], limit: int = SUMMARY_ITEMS) -> str:
    extra = len(items) - limit
    return "; ".join(items[:limit]) + (f" (+{extra})" if extra > 0 else "")


def _parse_dt(raw: str, tz: ZoneInfo) -> datetime:
    return datetime.fromisoformat(raw.replace("Z", "+00:00")).astimezone(tz)


def _compact_event(event: dict[str, Any], tz: ZoneInfo) -> dict[str, Any]:
    start, end = event.get("start") or {}, event.get("end") or {}
    all_day = "dateTime" not in start
    if all_day:
        start_v, end_v = start.get("date", ""), end.get("date", "")
    else:
        start_v = _parse_dt(start["dateTime"], tz).isoformat(timespec="minutes")
        end_v = _parse_dt(end["dateTime"], tz).isoformat(timespec="minutes") if end.get("dateTime") else ""
    return {
        "id": event.get("id", ""),
        "title": event.get("summary") or "(sem título)",
        "start": start_v,
        "end": end_v,
        "all_day": all_day,
        "location": event.get("location", ""),
    }


def _when(ev: dict[str, Any], *, with_day: bool = True) -> str:
    """'16/12 14:00–15:00', '16/12 dia todo' ou, sem o dia, '14:00'."""
    start = ev["start"]
    day = f"{start[8:10]}/{start[5:7]} " if with_day else ""
    if ev["all_day"]:
        return f"{day}dia todo"
    if not with_day:
        return start[11:16]
    end = ev["end"]
    span = f"{start[11:16]}–{end[11:16]}" if end and end[:10] == start[:10] else start[11:16]
    return f"{day}{span}"


def _event_label(ev: dict[str, Any]) -> str:
    place = f" ({ev['location']})" if ev.get("location") else ""
    return f"{_when(ev)} {ev['title']}{place}"


def _period_label(days: int) -> str:
    return {1: "hoje", 2: "hoje e amanhã"}.get(days, f"nos próximos {days} dias")


def _list_events(service: Any, start: datetime, end: datetime, tz_name: str, **extra: Any) -> list[dict]:
    response = (
        service.events()
        .list(
            calendarId=CALENDAR_ID,
            timeMin=start.isoformat(),
            timeMax=end.isoformat(),
            singleEvents=True,
            orderBy="startTime",
            maxResults=100,
            timeZone=tz_name,
            **extra,
        )
        .execute()
    )
    return [e for e in response.get("items", []) if e.get("status") != "cancelled"]


def events_for_day(settings: Settings, day: date) -> list[dict[str, Any]]:
    """Eventos (compactos) da agenda principal num dia local."""
    tz = settings.tzinfo
    start = datetime.combine(day, time(0, 0), tzinfo=tz)
    items = _list_events(_service(settings, "calendar"), start, start + timedelta(days=1), settings.timezone)
    return [_compact_event(e, tz) for e in items]


def digest_agenda(settings: Settings, now: datetime) -> list[str] | None:
    """Itens da Agenda de hoje para o resumo do vigia; None se a conta não está conectada."""
    if not _google_auth.is_connected(settings):
        return None
    events = events_for_day(settings, now.astimezone(settings.tzinfo).date())
    return [f"{_when(ev, with_day=False)} {ev['title']}" for ev in events]


def _pick(matches: list[dict[str, Any]], what: str, ref: str, label: Callable[[dict], str]) -> dict:
    if not matches:
        raise ValueError(f"{what} não encontrado(a): {ref}")
    if len(matches) > 1:
        options = _join([f"{label(m)} [id {m.get('id', '')}]" for m in matches])
        raise ValueError(f"Mais de um(a) {what.lower()} com \"{ref}\": {options}. Diga qual pelo ID.")
    return matches[0]


def _match_by_title(items: list[dict[str, Any]], ref: str, key: str) -> list[dict[str, Any]]:
    norm = services.normalize_text(ref)
    exact = [i for i in items if services.normalize_text(i.get(key) or "") == norm]
    return exact or [i for i in items if norm and norm in services.normalize_text(i.get(key) or "")]


def _find_event(settings: Settings, service: Any, ref: str) -> dict[str, Any]:
    ref = ref.strip()
    if _EVENT_ID_RE.fullmatch(ref):
        try:
            event = service.events().get(calendarId=CALENDAR_ID, eventId=ref).execute()
        except Exception:
            event = None  # não era um ID: procura pelo título
        if event and event.get("status") != "cancelled":
            return event
    now = _now(settings)
    items = _list_events(
        service, now - timedelta(days=1), now + timedelta(days=90), settings.timezone, q=ref
    )
    tz = settings.tzinfo
    return _pick(
        _match_by_title(items, ref, "summary"),
        "Evento",
        ref,
        lambda e: _event_label(_compact_event(e, tz)),
    )


# --- Handlers: Agenda ---
def _calendar_list(settings: Settings, args: CalendarListInput) -> dict[str, Any]:
    tz = settings.tzinfo
    start = datetime.combine(_now(settings).date(), time(0, 0), tzinfo=tz)
    items = _list_events(
        _service(settings, "calendar"), start, start + timedelta(days=args.days), settings.timezone
    )
    events = [_compact_event(e, tz) for e in items]
    period = _period_label(args.days)
    summary = f"{len(events)} evento(s) na Google Agenda {period}"
    if events:
        summary += ": " + _join([_event_label(ev) for ev in events])
    return _tool_result(
        True, "google_calendar_list", summary, {"events": events, "timezone": settings.timezone}
    )


def _calendar_create(settings: Settings, args: CalendarCreateInput) -> dict[str, Any]:
    tz = settings.tzinfo
    start = datetime.fromisoformat(services.parse_pt_remind_at(args.start, tz=tz))
    if args.end:
        end = datetime.fromisoformat(services.parse_pt_remind_at(args.end, tz=tz))
        if end <= start:
            raise ValueError("O fim do evento precisa ser depois do início.")
    else:
        end = start + timedelta(minutes=args.duration_min)
    body: dict[str, Any] = {
        "summary": args.title.strip(),
        "start": {"dateTime": start.isoformat(), "timeZone": settings.timezone},
        "end": {"dateTime": end.isoformat(), "timeZone": settings.timezone},
    }
    if args.location.strip():
        body["location"] = args.location.strip()
    if args.description.strip():
        body["description"] = args.description.strip()
    created = _service(settings, "calendar").events().insert(calendarId=CALENDAR_ID, body=body).execute()
    event = _compact_event(created, tz)
    return _tool_result(
        True,
        "google_calendar_create",
        f"Evento criado na Google Agenda: {event['title']} em {_when(event)}",
        {"event": event},
    )


def _calendar_delete(settings: Settings, args: CalendarDeleteInput) -> dict[str, Any]:
    service = _service(settings, "calendar")
    event = _compact_event(_find_event(settings, service, args.event_id_or_title), settings.tzinfo)
    label = f"excluir o evento \"{event['title']}\" ({_when(event)}) da Google Agenda"
    if not args.confirmed:
        # A pendência guarda os argumentos depois deste handler: fixa o ID encontrado,
        # para que o "sim" apague exatamente o evento mostrado
        args.event_id_or_title = event["id"]
        return _tool_result(
            False,
            "google_calendar_delete",
            f"Confirmação necessária para {label}. "
            "O usuário confirma respondendo 'sim' ou pelo botão Confirmar.",
            {"event": event, "action_label": label},
            requires_confirmation=True,
        )
    service.events().delete(calendarId=CALENDAR_ID, eventId=event["id"]).execute()
    return _tool_result(
        True,
        "google_calendar_delete",
        f"Evento excluído da Google Agenda: {event['title']} ({_when(event)})",
        {"event": event},
    )


# --- Handlers: Tasks ---
def _resolve_tasklist(service: Any, name: str | None) -> tuple[str, str]:
    """(id, título) da lista; sem nome, a lista padrão."""
    if not name or not name.strip():
        return DEFAULT_TASKLIST, "lista padrão"
    lists = service.tasklists().list(maxResults=100).execute().get("items", [])
    matches = _match_by_title(lists, name, "title")
    if not matches:
        names = ", ".join(tl.get("title", "") for tl in lists) or "nenhuma"
        raise ValueError(f"Lista do Google Tasks não encontrada: {name}. Listas: {names}.")
    return matches[0]["id"], matches[0].get("title", name)


def _compact_task(task: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": task.get("id", ""),
        "title": task.get("title") or "(sem título)",
        "due": (task.get("due") or "")[:10] or None,
        "status": task.get("status", ""),
        "notes": task.get("notes", ""),
    }


def _task_label(task: dict[str, Any]) -> str:
    due = task.get("due")
    return f"{task['title']} (até {due[8:10]}/{due[5:7]})" if due else task["title"]


def _pending_tasks(service: Any, list_id: str) -> list[dict[str, Any]]:
    response = (
        service.tasks().list(tasklist=list_id, showCompleted=False, maxResults=100).execute()
    )
    return [_compact_task(t) for t in response.get("items", []) if t.get("status") != "completed"]


def _tasks_list(settings: Settings, args: TasksListInput) -> dict[str, Any]:
    service = _service(settings, "tasks")
    list_id, list_title = _resolve_tasklist(service, args.list_name)
    tasks = _pending_tasks(service, list_id)
    summary = f"{len(tasks)} tarefa(s) pendente(s) no Google Tasks ({list_title})"
    if tasks:
        summary += ": " + _join([_task_label(t) for t in tasks])
    return _tool_result(True, "google_tasks_list", summary, {"tasks": tasks, "list": list_title})


def _tasks_add(settings: Settings, args: TasksAddInput) -> dict[str, Any]:
    due = services.parse_pt_date(args.due, tz=settings.tzinfo)
    service = _service(settings, "tasks")
    list_id, list_title = _resolve_tasklist(service, args.list_name)
    body: dict[str, Any] = {"title": args.title.strip()}
    if due:
        body["due"] = f"{due}T00:00:00.000Z"  # o Tasks guarda só a data
    task = _compact_task(service.tasks().insert(tasklist=list_id, body=body).execute())
    return _tool_result(
        True,
        "google_tasks_add",
        f"Tarefa criada no Google Tasks ({list_title}): {_task_label(task)}",
        {"task": task, "list": list_title},
    )


def _tasks_complete(settings: Settings, args: TasksCompleteInput) -> dict[str, Any]:
    service = _service(settings, "tasks")
    list_id, list_title = _resolve_tasklist(service, args.list_name)
    tasks = _pending_tasks(service, list_id)
    ref = args.task_id_or_title.strip()
    by_id = [t for t in tasks if t["id"] == ref]
    task = _pick(by_id or _match_by_title(tasks, ref, "title"), "Tarefa", ref, _task_label)
    service.tasks().patch(tasklist=list_id, task=task["id"], body={"status": "completed"}).execute()
    return _tool_result(
        True,
        "google_tasks_complete",
        f"Tarefa concluída no Google Tasks ({list_title}): {task['title']}",
        {"task": {**task, "status": "completed"}, "list": list_title},
    )


# --- Handler: Gmail (só leitura: remetente, assunto e trecho, nunca o corpo) ---
def _gmail_summary(settings: Settings, args: GmailSummaryInput) -> dict[str, Any]:
    service = _service(settings, "gmail")
    listed = (
        service.users()
        .messages()
        .list(userId="me", q=args.query, maxResults=args.max_results)
        .execute()
        .get("messages", [])
    )
    messages: list[dict[str, Any]] = []
    for ref in listed[: args.max_results]:
        msg = (
            service.users()
            .messages()
            .get(userId="me", id=ref["id"], format="metadata", metadataHeaders=["From", "Subject"])
            .execute()
        )
        headers = {
            h.get("name", "").lower(): h.get("value", "")
            for h in (msg.get("payload") or {}).get("headers", [])
        }
        name, address = parseaddr(headers.get("from", ""))
        snippet = html.unescape(msg.get("snippet", "")).strip()
        if len(snippet) > SNIPPET_MAX_CHARS:
            snippet = snippet[: SNIPPET_MAX_CHARS - 1].rstrip() + "…"
        received = ""
        if str(msg.get("internalDate", "")).isdigit():
            ts = datetime.fromtimestamp(int(msg["internalDate"]) / 1000, tz=settings.tzinfo)
            received = ts.isoformat(timespec="minutes")
        messages.append(
            {
                "id": msg.get("id", ref["id"]),
                "from": name or address or "(desconhecido)",
                "subject": headers.get("subject") or "(sem assunto)",
                "snippet": snippet,
                "received_at": received,
            }
        )
    summary = f"{len(messages)} e-mail(s) para \"{args.query}\""
    if messages:
        summary += ": " + _join([f"{m['from']} — {m['subject']}" for m in messages])
    return _tool_result(True, "gmail_summary", summary, {"messages": messages, "query": args.query})


TOOLS: list[ToolSpec] = [
    ToolSpec(
        name="google_calendar_list",
        description=(
            "Lista os eventos da Google Agenda do usuário a partir de hoje (days=1 só hoje; "
            "padrão hoje e amanhã), com horários em America/Sao_Paulo e IDs."
        ),
        input_model=CalendarListInput,
        handler=_guarded("google_calendar_list", _calendar_list),
    ),
    ToolSpec(
        name="google_calendar_create",
        description=(
            "Cria um evento na Google Agenda. start em português ('amanhã às 14h') ou ISO; "
            "duração padrão de 60 min, ou informe end."
        ),
        input_model=CalendarCreateInput,
        handler=_guarded("google_calendar_create", _calendar_create),
    ),
    ToolSpec(
        name="google_calendar_delete",
        description=(
            "Exclui um evento da Google Agenda pelo ID ou título. Nunca executa direto: "
            "devolve requires_confirmation e o usuário confirma pelo app."
        ),
        input_model=CalendarDeleteInput,
        handler=_guarded("google_calendar_delete", _calendar_delete),
        needs_confirmation=True,
    ),
    ToolSpec(
        name="google_tasks_list",
        description="Lista as tarefas pendentes do Google Tasks (lista padrão ou pelo nome).",
        input_model=TasksListInput,
        handler=_guarded("google_tasks_list", _tasks_list),
    ),
    ToolSpec(
        name="google_tasks_add",
        description="Cria uma tarefa no Google Tasks, com data opcional (hoje, amanhã, DD/MM).",
        input_model=TasksAddInput,
        handler=_guarded("google_tasks_add", _tasks_add),
    ),
    ToolSpec(
        name="google_tasks_complete",
        description="Marca como concluída uma tarefa do Google Tasks pelo ID ou título.",
        input_model=TasksCompleteInput,
        handler=_guarded("google_tasks_complete", _tasks_complete),
    ),
    ToolSpec(
        name="gmail_summary",
        description=(
            "Resumo do Gmail (somente leitura): remetente, assunto e um trecho de cada e-mail "
            "que casa com a busca (padrão: não lidos dos últimos 2 dias). Nunca o corpo inteiro."
        ),
        input_model=GmailSummaryInput,
        handler=_guarded("gmail_summary", _gmail_summary),
    ),
]
