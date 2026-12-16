"""Regras de negócio e persistência SQLite parametrizada."""

from __future__ import annotations

import json
import re
import sqlite3
import unicodedata
from datetime import date, datetime, time, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from app.db import db_session

DEFAULT_TZ = ZoneInfo("America/Sao_Paulo")

PT_HOUR_WORDS: dict[str, int] = {
    "meia-noite": 0,
    "meia noite": 0,
    "zero": 0,
    "uma": 1,
    "um": 1,
    "duas": 2,
    "dois": 2,
    "tres": 3,
    "quatro": 4,
    "cinco": 5,
    "seis": 6,
    "sete": 7,
    "oito": 8,
    "nove": 9,
    "dez": 10,
    "onze": 11,
    "doze": 12,
    "meio-dia": 12,
    "meio dia": 12,
    "treze": 13,
    "quatorze": 14,
    "catorze": 14,
    "quinze": 15,
    "dezesseis": 16,
    "dezessete": 17,
    "dezoito": 18,
    "dezenove": 19,
    "vinte": 20,
    "vinte e uma": 21,
    "vinte e um": 21,
    "vinte e duas": 22,
    "vinte e dois": 22,
    "vinte e tres": 23,
}


def normalize_text(text: str) -> str:
    """Remove acentos, converte para minúsculas e normaliza espaços."""
    decomposed = unicodedata.normalize("NFKD", text or "")
    stripped = "".join(ch for ch in decomposed if not unicodedata.combining(ch))
    return re.sub(r"\s+", " ", stripped).strip().lower()


def now_sp(tz: ZoneInfo = DEFAULT_TZ) -> datetime:
    """Retorna o instante atual no fuso configurado (America/Sao_Paulo)."""
    return datetime.now(tz)


def now_sp_iso(tz: ZoneInfo = DEFAULT_TZ) -> str:
    """Retorna timestamp ISO-8601 com offset de America/Sao_Paulo."""
    return now_sp(tz).isoformat(timespec="seconds")


def _row_to_dict(row: sqlite3.Row) -> dict[str, Any]:
    return dict(row)


# --- Preferências & Persona Ativa ---
def get_preference(db_path: Path | str, key: str, default: str = "") -> str:
    """Lê uma preferência persistida no SQLite."""
    with db_session(db_path) as conn:
        row = conn.execute(
            "SELECT value FROM app_preferences WHERE key = ?",
            (key,),
        ).fetchone()
    return str(row["value"]) if row else default


def set_preference(
    db_path: Path | str,
    key: str,
    value: str,
    tz: ZoneInfo = DEFAULT_TZ,
) -> str:
    """Salva ou atualiza uma preferência persistida no SQLite."""
    ts = now_sp_iso(tz)
    with db_session(db_path) as conn:
        conn.execute(
            """
            INSERT INTO app_preferences (key, value, updated_at)
            VALUES (?, ?, ?)
            ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at
            """,
            (key, value, ts),
        )
    return value


def get_active_persona_id(db_path: Path | str, default: str | None = None) -> str:
    """Retorna o ID da persona ativa persistida no SQLite (padrão: a persona inicial)."""
    from app.personas import DEFAULT_PERSONA_ID, is_valid_persona_id

    val = get_preference(db_path, "active_persona_id", default or DEFAULT_PERSONA_ID)
    return val if is_valid_persona_id(val) else DEFAULT_PERSONA_ID


def set_active_persona_id(
    db_path: Path | str,
    persona_id: str,
    tz: ZoneInfo = DEFAULT_TZ,
) -> str:
    """Persiste a persona ativa no SQLite após validação."""
    from app.personas import is_valid_persona_id

    if not is_valid_persona_id(persona_id):
        raise ValueError(f"Persona desconhecida: {persona_id}")
    return set_preference(db_path, "active_persona_id", persona_id, tz=tz)


# --- Histórico do Chat ---
def save_chat_message(
    db_path: Path | str,
    role: str,
    content: str,
    actions: list[dict[str, Any]] | None = None,
    persona_id: str = "",
    tz: ZoneInfo = DEFAULT_TZ,
    agent_id: str = "",
    is_error: bool = False,
) -> dict[str, Any]:
    """Salva uma mensagem de chat no SQLite.

    is_error marca respostas que não vieram do modelo (falha ou IA não configurada);
    elas aparecem na tela, mas não voltam ao modelo como histórico.
    """
    created_at = now_sp_iso(tz)
    actions_json = json.dumps(actions or [], ensure_ascii=False)
    with db_session(db_path) as conn:
        cur = conn.execute(
            """
            INSERT INTO chat_messages
                (role, content, actions_json, persona_id, agent_id, is_error, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (role, content, actions_json, persona_id, agent_id, int(is_error), created_at),
        )
        msg_id = cur.lastrowid
        row = conn.execute("SELECT * FROM chat_messages WHERE id = ?", (msg_id,)).fetchone()
    data = _row_to_dict(row)
    data["actions"] = json.loads(data.pop("actions_json", "[]"))
    return data


def get_chat_history(
    db_path: Path | str, limit: int = 30, for_llm: bool = False
) -> list[dict[str, Any]]:
    """Retorna as últimas mensagens do chat em ordem cronológica.

    Com for_llm=True, omite as respostas marcadas como erro e acrescenta às respostas
    do assistente uma linha [registro] com os IDs das ações executadas naquele turno.
    """
    where = "WHERE is_error = 0" if for_llm else ""
    with db_session(db_path) as conn:
        rows = conn.execute(
            f"""
            SELECT * FROM (
                SELECT * FROM chat_messages {where} ORDER BY id DESC LIMIT ?
            ) sub ORDER BY id ASC
            """,
            (limit,),
        ).fetchall()
    result: list[dict[str, Any]] = []
    for row in rows:
        item = _row_to_dict(row)
        item["actions"] = json.loads(item.pop("actions_json", "[]"))
        if for_llm and item["role"] == "assistant":
            log_line = format_action_log(item["actions"])
            if log_line:
                item["content"] = f"{item['content']}\n{log_line}"
        result.append(item)
    return result


# --- Linha [registro] do histórico enviado ao modelo ---
ACTION_LOG_PREFIX = "[registro]"
ACTION_LOG_MAX_CHARS = 300
ACTION_LOG_REFS_PER_ACTION = 5

# Chave do payload da tool -> rótulo da referência (task#12, reminder#3, registro#5...)
_REF_LABELS = {
    "tasks": "task",
    "undated_tasks": "task",
    "reminders": "reminder",
    "items": "item",
    "memories": "memory",
    "entry": "registro",
    "entries": "registro",
}


def _collect_refs(data: Any, depth: int = 0) -> list[str]:
    if depth > 2 or not isinstance(data, dict):
        return []
    refs: list[str] = []
    for key, value in data.items():
        label = _REF_LABELS.get(key, key)
        if isinstance(value, dict):
            if "id" in value:
                refs.append(f"{label}#{value['id']}")
            else:
                refs.extend(_collect_refs(value, depth + 1))
        elif isinstance(value, list):
            refs.extend(f"{label}#{v['id']}" for v in value if isinstance(v, dict) and "id" in v)
    return refs


def format_action_log(actions: list[dict[str, Any]]) -> str:
    """Resume as ações de um turno numa linha curta com os IDs retornados pelas tools."""
    parts: list[str] = []
    for action in actions:
        if action.get("requires_confirmation"):
            status = "pede confirmação"
        else:
            status = "ok" if action.get("ok") else "falhou"
        refs = _collect_refs(action.get("data") or {})
        shown = ", ".join(refs[:ACTION_LOG_REFS_PER_ACTION])
        if len(refs) > ACTION_LOG_REFS_PER_ACTION:
            shown += f" (+{len(refs) - ACTION_LOG_REFS_PER_ACTION})"
        parts.append(f"{action.get('tool', '?')} {status}" + (f": {shown}" if shown else ""))
    if not parts:
        return ""
    line = f"{ACTION_LOG_PREFIX} " + "; ".join(parts)
    if len(line) > ACTION_LOG_MAX_CHARS:
        line = line[: ACTION_LOG_MAX_CHARS - 1] + "…"
    return line


def strip_action_log(text: str) -> str:
    """Remove linhas [registro] que o modelo tenha repetido na resposta."""
    kept = [ln for ln in (text or "").splitlines() if not ln.lstrip().startswith(ACTION_LOG_PREFIX)]
    return "\n".join(kept).strip()


# --- Lista de Compras ---
def _serialize_shopping(row: sqlite3.Row) -> dict[str, Any]:
    d = _row_to_dict(row)
    d["checked"] = bool(d["checked"])
    return d


def add_shopping_items(
    db_path: Path | str,
    items: list[str],
    quantity: str = "1",
    tz: ZoneInfo = DEFAULT_TZ,
) -> list[dict[str, Any]]:
    """Adiciona ou reativa itens na lista de compras."""
    ts = now_sp_iso(tz)
    saved: list[dict[str, Any]] = []
    with db_session(db_path) as conn:
        for raw_name in items:
            clean_name = raw_name.strip()
            if not clean_name:
                continue
            name_norm = normalize_text(clean_name)
            existing = conn.execute(
                "SELECT * FROM shopping_items WHERE name_norm = ?",
                (name_norm,),
            ).fetchone()
            if existing:
                conn.execute(
                    """
                    UPDATE shopping_items
                    SET checked = 0, name = ?, quantity = ?, updated_at = ?
                    WHERE id = ?
                    """,
                    (clean_name, quantity.strip() or existing["quantity"], ts, existing["id"]),
                )
                row = conn.execute(
                    "SELECT * FROM shopping_items WHERE id = ?", (existing["id"],)
                ).fetchone()
            else:
                cur = conn.execute(
                    """
                    INSERT INTO shopping_items
                        (name, name_norm, quantity, checked, created_at, updated_at)
                    VALUES (?, ?, ?, 0, ?, ?)
                    """,
                    (clean_name, name_norm, quantity.strip() or "1", ts, ts),
                )
                row = conn.execute(
                    "SELECT * FROM shopping_items WHERE id = ?", (cur.lastrowid,)
                ).fetchone()
            saved.append(_serialize_shopping(row))
    return saved


def list_shopping_items(
    db_path: Path | str, include_checked: bool = True
) -> list[dict[str, Any]]:
    """Lista os itens da lista de compras ordenando pendentes primeiro."""
    with db_session(db_path) as conn:
        if include_checked:
            rows = conn.execute(
                "SELECT * FROM shopping_items ORDER BY checked ASC, id ASC"
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT * FROM shopping_items WHERE checked = 0 ORDER BY id ASC"
            ).fetchall()
    return [_serialize_shopping(r) for r in rows]


def _find_shopping_row(conn: sqlite3.Connection, name_or_id: str) -> sqlite3.Row | None:
    ref = name_or_id.strip()
    if ref.isdigit():
        row = conn.execute("SELECT * FROM shopping_items WHERE id = ?", (int(ref),)).fetchone()
        if row:
            return row
    norm = normalize_text(ref)
    row = conn.execute("SELECT * FROM shopping_items WHERE name_norm = ?", (norm,)).fetchone()
    if row:
        return row
    return conn.execute(
        "SELECT * FROM shopping_items WHERE name_norm LIKE ? ORDER BY id ASC LIMIT 1",
        (f"%{norm}%",),
    ).fetchone()


def patch_shopping_item(
    db_path: Path | str,
    item_id: int,
    checked: bool | None = None,
    quantity: str | None = None,
    name: str | None = None,
    tz: ZoneInfo = DEFAULT_TZ,
) -> dict[str, Any] | None:
    """Atualiza campos de um item da lista de compras por ID."""
    ts = now_sp_iso(tz)
    with db_session(db_path) as conn:
        row = conn.execute("SELECT * FROM shopping_items WHERE id = ?", (item_id,)).fetchone()
        if not row:
            return None
        new_name = name.strip() if name is not None else row["name"]
        new_norm = normalize_text(new_name)
        new_qty = quantity.strip() if quantity is not None else row["quantity"]
        new_checked = int(checked) if checked is not None else row["checked"]
        conn.execute(
            """
            UPDATE shopping_items
            SET name = ?, name_norm = ?, quantity = ?, checked = ?, updated_at = ?
            WHERE id = ?
            """,
            (new_name, new_norm, new_qty, new_checked, ts, item_id),
        )
        updated = conn.execute("SELECT * FROM shopping_items WHERE id = ?", (item_id,)).fetchone()
    return _serialize_shopping(updated)


def toggle_shopping_item(
    db_path: Path | str,
    name_or_id: str,
    checked: bool = True,
    tz: ZoneInfo = DEFAULT_TZ,
) -> dict[str, Any] | None:
    """Marca ou desmarca um item da lista de compras pelo nome ou ID."""
    ts = now_sp_iso(tz)
    with db_session(db_path) as conn:
        row = _find_shopping_row(conn, name_or_id)
        if not row:
            return None
        conn.execute(
            "UPDATE shopping_items SET checked = ?, updated_at = ? WHERE id = ?",
            (int(checked), ts, row["id"]),
        )
        updated = conn.execute(
            "SELECT * FROM shopping_items WHERE id = ?", (row["id"],)
        ).fetchone()
    return _serialize_shopping(updated)


def remove_shopping_item(db_path: Path | str, name_or_id: str) -> dict[str, Any] | None:
    """Remove um único item da lista de compras por nome ou ID."""
    with db_session(db_path) as conn:
        row = _find_shopping_row(conn, name_or_id)
        if not row:
            return None
        removed = _serialize_shopping(row)
        conn.execute("DELETE FROM shopping_items WHERE id = ?", (row["id"],))
    return removed


def clear_shopping_items(db_path: Path | str, only_checked: bool = True) -> int:
    """Remove itens em lote (marcados ou todos) e retorna a contagem removida."""
    with db_session(db_path) as conn:
        if only_checked:
            cur = conn.execute("DELETE FROM shopping_items WHERE checked = 1")
        else:
            cur = conn.execute("DELETE FROM shopping_items")
        return cur.rowcount


# --- Parsing de Datas e Horas em America/Sao_Paulo ---
def parse_pt_date(
    raw: str | None,
    base_now: datetime | None = None,
    tz: ZoneInfo = DEFAULT_TZ,
) -> str | None:
    """Converte 'hoje', 'amanhã', 'DD/MM' ou ISO em YYYY-MM-DD no fuso SP."""
    if raw is None:
        return None
    text = raw.strip()
    if not text:
        return None

    ref = (base_now.astimezone(tz) if base_now else now_sp(tz))
    norm = normalize_text(text)

    if norm in {"hoje", "today"}:
        return ref.date().isoformat()
    if norm in {"amanha", "tomorrow"}:
        return (ref.date() + timedelta(days=1)).isoformat()
    if norm == "depois de amanha":
        return (ref.date() + timedelta(days=2)).isoformat()

    m_iso = re.fullmatch(r"(\d{4}-\d{2}-\d{2})(?:[T\s].*)?", text)
    if m_iso:
        date.fromisoformat(m_iso.group(1))
        return m_iso.group(1)

    m_br = re.fullmatch(r"(\d{1,2})/(\d{1,2})(?:/(\d{2,4}))?", text)
    if m_br:
        day_n, month_n = int(m_br.group(1)), int(m_br.group(2))
        year_n = int(m_br.group(3)) if m_br.group(3) else ref.year
        if year_n < 100:
            year_n += 2000
        return date(year_n, month_n, day_n).isoformat()

    raise ValueError(f"Data inválida: '{raw}'. Use hoje, amanhã ou YYYY-MM-DD.")


def _extract_pt_time(norm: str) -> time:
    m_hm = re.search(r"\b(\d{1,2})\s*:\s*(\d{2})\b", norm)
    if m_hm:
        hour, minute = int(m_hm.group(1)), int(m_hm.group(2))
        if "noite" in norm and 1 <= hour <= 11:
            hour += 12
        elif "tarde" in norm and 1 <= hour <= 11:
            hour += 12
        return time(hour=hour % 24, minute=minute % 60)

    m_h = re.search(r"\b(\d{1,2})\s*h(?:oras?)?(?:\s*(\d{1,2}))?\b", norm)
    if m_h:
        hour = int(m_h.group(1))
        minute = int(m_h.group(2) or 0)
        if ("noite" in norm or "tarde" in norm) and 1 <= hour <= 11:
            hour += 12
        return time(hour=hour % 24, minute=minute % 60)

    m_as = re.search(r"\b(?:as|a)\s+(\d{1,2})\b", norm)
    if m_as:
        hour = int(m_as.group(1))
        if ("noite" in norm or "tarde" in norm) and 1 <= hour <= 11:
            hour += 12
        return time(hour=hour % 24, minute=0)

    for word, hour in sorted(PT_HOUR_WORDS.items(), key=lambda kv: -len(kv[0])):
        if re.search(rf"\b{re.escape(word)}\b", norm):
            adj = hour
            if ("noite" in norm or "tarde" in norm) and 1 <= adj <= 11:
                adj += 12
            return time(hour=adj % 24, minute=0)

    return time(hour=9, minute=0)


def parse_pt_remind_at(
    raw: str,
    base_now: datetime | None = None,
    tz: ZoneInfo = DEFAULT_TZ,
) -> str:
    """Converte data/hora em português ou ISO para ISO-8601 com offset America/Sao_Paulo."""
    text = (raw or "").strip()
    if not text:
        raise ValueError("Data/hora do lembrete é obrigatória.")

    ref = (base_now.astimezone(tz) if base_now else now_sp(tz))

    # Tenta ISO-8601 direto
    iso_candidate = text.replace("Z", "+00:00")
    if re.match(r"^\d{4}-\d{2}-\d{2}[T\s]\d{2}:\d{2}", iso_candidate):
        dt = datetime.fromisoformat(iso_candidate)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=tz)
        else:
            dt = dt.astimezone(tz)
        return dt.isoformat(timespec="seconds")

    norm = normalize_text(text)
    target_date = ref.date()

    if "depois de amanha" in norm:
        target_date = ref.date() + timedelta(days=2)
    elif "amanha" in norm:
        target_date = ref.date() + timedelta(days=1)
    elif "hoje" in norm:
        target_date = ref.date()
    else:
        m_iso_date = re.search(r"\b(\d{4}-\d{2}-\d{2})\b", text)
        m_br_date = re.search(r"\b(\d{1,2})/(\d{1,2})(?:/(\d{2,4}))?\b", text)
        if m_iso_date:
            target_date = date.fromisoformat(m_iso_date.group(1))
        elif m_br_date:
            d_n, m_n = int(m_br_date.group(1)), int(m_br_date.group(2))
            y_n = int(m_br_date.group(3)) if m_br_date.group(3) else ref.year
            if y_n < 100:
                y_n += 2000
            target_date = date(y_n, m_n, d_n)

    parsed_time = _extract_pt_time(norm)
    combined = datetime.combine(target_date, parsed_time, tzinfo=tz)
    if (
        "hoje" not in norm
        and "amanha" not in norm
        and not re.search(r"\d{4}-\d{2}-\d{2}|\d{1,2}/\d{1,2}", text)
        and combined <= ref
    ):
        combined = combined + timedelta(days=1)
    return combined.isoformat(timespec="seconds")


# --- Tarefas ---
def create_task(
    db_path: Path | str,
    title: str,
    due_date: str | None = None,
    notes: str = "",
    tz: ZoneInfo = DEFAULT_TZ,
    base_now: datetime | None = None,
) -> dict[str, Any]:
    """Cria uma nova tarefa com data opcional normalizada."""
    clean_title = title.strip()
    if not clean_title:
        raise ValueError("Título da tarefa é obrigatório.")
    norm_due = parse_pt_date(due_date, base_now=base_now, tz=tz)
    ts = now_sp_iso(tz)
    with db_session(db_path) as conn:
        cur = conn.execute(
            """
            INSERT INTO tasks (title, due_date, status, notes, created_at, updated_at, completed_at)
            VALUES (?, ?, 'pending', ?, ?, ?, NULL)
            """,
            (clean_title, norm_due, notes.strip(), ts, ts),
        )
        row = conn.execute("SELECT * FROM tasks WHERE id = ?", (cur.lastrowid,)).fetchone()
    return _row_to_dict(row)


def list_tasks(
    db_path: Path | str,
    status: str = "pending",
    due_date: str | None = None,
    tz: ZoneInfo = DEFAULT_TZ,
    base_now: datetime | None = None,
) -> list[dict[str, Any]]:
    """Lista tarefas filtrando por status e/ou data prevista."""
    clauses: list[str] = []
    params: list[Any] = []
    if status in {"pending", "done"}:
        clauses.append("status = ?")
        params.append(status)
    if due_date:
        norm_due = parse_pt_date(due_date, base_now=base_now, tz=tz)
        clauses.append("due_date = ?")
        params.append(norm_due)

    where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    sql = (
        f"SELECT * FROM tasks {where_sql} "
        "ORDER BY CASE WHEN status = 'pending' THEN 0 ELSE 1 END, "
        "CASE WHEN due_date IS NULL THEN 1 ELSE 0 END, due_date ASC, id ASC"
    )
    with db_session(db_path) as conn:
        rows = conn.execute(sql, params).fetchall()
    return [_row_to_dict(r) for r in rows]


def _find_task_row(conn: sqlite3.Connection, ref: str) -> sqlite3.Row | None:
    clean = ref.strip()
    if clean.isdigit():
        row = conn.execute("SELECT * FROM tasks WHERE id = ?", (int(clean),)).fetchone()
        if row:
            return row
    norm = normalize_text(clean)
    rows = conn.execute("SELECT * FROM tasks ORDER BY id ASC").fetchall()
    for r in rows:
        if normalize_text(r["title"]) == norm:
            return r
    for r in rows:
        if norm and norm in normalize_text(r["title"]):
            return r
    return None


def patch_task(
    db_path: Path | str,
    task_id: int,
    status: str | None = None,
    title: str | None = None,
    due_date: str | None = None,
    notes: str | None = None,
    tz: ZoneInfo = DEFAULT_TZ,
) -> dict[str, Any] | None:
    """Atualiza uma tarefa por ID."""
    ts = now_sp_iso(tz)
    with db_session(db_path) as conn:
        row = conn.execute("SELECT * FROM tasks WHERE id = ?", (task_id,)).fetchone()
        if not row:
            return None
        new_status = status if status in {"pending", "done"} else row["status"]
        new_title = title.strip() if title is not None else row["title"]
        new_due = parse_pt_date(due_date, tz=tz) if due_date is not None else row["due_date"]
        new_notes = notes.strip() if notes is not None else row["notes"]
        completed_at = ts if new_status == "done" else None
        conn.execute(
            """
            UPDATE tasks
            SET title = ?, due_date = ?, status = ?, notes = ?, updated_at = ?, completed_at = ?
            WHERE id = ?
            """,
            (new_title, new_due, new_status, new_notes, ts, completed_at, task_id),
        )
        updated = conn.execute("SELECT * FROM tasks WHERE id = ?", (task_id,)).fetchone()
    return _row_to_dict(updated)


def complete_task(
    db_path: Path | str, task_id_or_title: str, tz: ZoneInfo = DEFAULT_TZ
) -> dict[str, Any] | None:
    """Marca uma tarefa como concluída por ID ou título."""
    with db_session(db_path) as conn:
        row = _find_task_row(conn, task_id_or_title)
        if not row:
            return None
        target_id = row["id"]
    return patch_task(db_path, target_id, status="done", tz=tz)


def delete_task(db_path: Path | str, task_id_or_title: str) -> dict[str, Any] | None:
    """Exclui uma tarefa por ID ou título."""
    with db_session(db_path) as conn:
        row = _find_task_row(conn, task_id_or_title)
        if not row:
            return None
        removed = _row_to_dict(row)
        conn.execute("DELETE FROM tasks WHERE id = ?", (row["id"],))
    return removed


# --- Lembretes ---
def create_reminder(
    db_path: Path | str,
    message: str,
    remind_at: str,
    tz: ZoneInfo = DEFAULT_TZ,
    base_now: datetime | None = None,
) -> dict[str, Any]:
    """Cria um lembrete respeitando o fuso America/Sao_Paulo."""
    clean_msg = message.strip()
    if not clean_msg:
        raise ValueError("Mensagem do lembrete é obrigatória.")
    norm_dt = parse_pt_remind_at(remind_at, base_now=base_now, tz=tz)
    ts = now_sp_iso(tz)
    with db_session(db_path) as conn:
        cur = conn.execute(
            """
            INSERT INTO reminders (message, remind_at, status, created_at, updated_at)
            VALUES (?, ?, 'pending', ?, ?)
            """,
            (clean_msg, norm_dt, ts, ts),
        )
        row = conn.execute("SELECT * FROM reminders WHERE id = ?", (cur.lastrowid,)).fetchone()
    return _row_to_dict(row)


def list_reminders(
    db_path: Path | str,
    status: str = "pending",
    day: str = "todos",
    tz: ZoneInfo = DEFAULT_TZ,
    base_now: datetime | None = None,
) -> list[dict[str, Any]]:
    """Lista lembretes filtrando por status e/ou dia (hoje, amanha, todos)."""
    clauses: list[str] = []
    params: list[Any] = []
    if status in {"pending", "done"}:
        clauses.append("status = ?")
        params.append(status)

    if day in {"hoje", "amanha"}:
        target_date = parse_pt_date(day, base_now=base_now, tz=tz)
        clauses.append("substr(remind_at, 1, 10) = ?")
        params.append(target_date)

    where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    sql = (
        f"SELECT * FROM reminders {where_sql} "
        "ORDER BY CASE WHEN status = 'pending' THEN 0 ELSE 1 END, remind_at ASC, id ASC"
    )
    with db_session(db_path) as conn:
        rows = conn.execute(sql, params).fetchall()
    return [_row_to_dict(r) for r in rows]


def _find_reminder_row(conn: sqlite3.Connection, ref: str) -> sqlite3.Row | None:
    clean = ref.strip()
    if clean.isdigit():
        row = conn.execute("SELECT * FROM reminders WHERE id = ?", (int(clean),)).fetchone()
        if row:
            return row
    norm = normalize_text(clean)
    rows = conn.execute("SELECT * FROM reminders ORDER BY id ASC").fetchall()
    for r in rows:
        if normalize_text(r["message"]) == norm:
            return r
    for r in rows:
        if norm and norm in normalize_text(r["message"]):
            return r
    return None


def patch_reminder(
    db_path: Path | str,
    reminder_id: int,
    status: str | None = None,
    message: str | None = None,
    remind_at: str | None = None,
    tz: ZoneInfo = DEFAULT_TZ,
) -> dict[str, Any] | None:
    """Atualiza um lembrete por ID."""
    ts = now_sp_iso(tz)
    with db_session(db_path) as conn:
        row = conn.execute("SELECT * FROM reminders WHERE id = ?", (reminder_id,)).fetchone()
        if not row:
            return None
        new_status = status if status in {"pending", "done"} else row["status"]
        new_msg = message.strip() if message is not None else row["message"]
        new_at = parse_pt_remind_at(remind_at, tz=tz) if remind_at is not None else row["remind_at"]
        conn.execute(
            """
            UPDATE reminders
            SET message = ?, remind_at = ?, status = ?, updated_at = ?
            WHERE id = ?
            """,
            (new_msg, new_at, new_status, ts, reminder_id),
        )
        if new_at != row["remind_at"]:
            _release_reminder_alerts(conn, reminder_id, ts)
        elif new_status == "done":
            _close_reminder_alerts(conn, reminder_id, "acked", ts)
        updated = conn.execute("SELECT * FROM reminders WHERE id = ?", (reminder_id,)).fetchone()
    return _row_to_dict(updated)


def _close_reminder_alerts(
    conn: sqlite3.Connection, reminder_id: int, status: str, ts: str
) -> int:
    """Fecha os alertas ainda pendentes de um lembrete (concluído, apagado ou adiado)."""
    cur = conn.execute(
        "UPDATE alerts SET status = ?, closed_at = ? "
        "WHERE ref_type = 'reminder' AND ref_id = ? AND status = 'pending'",
        (status, ts, reminder_id),
    )
    return cur.rowcount


def _release_reminder_alerts(conn: sqlite3.Connection, reminder_id: int, ts: str) -> None:
    """Fecha o alerta em aberto como 'snoozed' e libera as chaves de deduplicação do
    lembrete, para que o novo horário (mesmo que repita um antigo) dispare de novo."""
    _close_reminder_alerts(conn, reminder_id, "snoozed", ts)
    conn.execute(
        "UPDATE alerts SET dedupe_key = dedupe_key || ':fechado:' || id "
        "WHERE ref_type = 'reminder' AND ref_id = ? AND status != 'pending' "
        "AND dedupe_key NOT LIKE '%:fechado:%'",
        (reminder_id,),
    )


SNOOZE_PRESETS = ("10min", "1h", "amanha_9h")


def snooze_target(preset: str, now: datetime) -> datetime:
    """Novo horário de um lembrete adiado a partir de 'now' (com fuso)."""
    if preset == "10min":
        return now + timedelta(minutes=10)
    if preset == "1h":
        return now + timedelta(hours=1)
    if preset == "amanha_9h":
        return datetime.combine(now.date() + timedelta(days=1), time(9, 0), tzinfo=now.tzinfo)
    raise ValueError(f"Opção de adiamento desconhecida: {preset}")


def reschedule_reminder(
    db_path: Path | str,
    reminder_id_or_text: int | str,
    remind_at: str | datetime,
    tz: ZoneInfo = DEFAULT_TZ,
    base_now: datetime | None = None,
) -> dict[str, Any] | None:
    """Reagenda um lembrete; usada pela tool reschedule_reminder e pelo adiamento de alertas.

    O lembrete volta a 'pending' no novo horário e o alerta em aberto é encerrado, de modo
    que o vigia dispare de novo quando o novo horário chegar. Um id inteiro busca só por
    id (sem o casamento por texto que a referência em string permite).
    """
    if isinstance(remind_at, datetime):
        aware = remind_at if remind_at.tzinfo else remind_at.replace(tzinfo=tz)
        new_at = aware.astimezone(tz).isoformat(timespec="seconds")
    else:
        new_at = parse_pt_remind_at(remind_at, base_now=base_now, tz=tz)
    ts = now_sp_iso(tz)
    with db_session(db_path) as conn:
        if isinstance(reminder_id_or_text, int):
            row = conn.execute(
                "SELECT * FROM reminders WHERE id = ?", (reminder_id_or_text,)
            ).fetchone()
        else:
            row = _find_reminder_row(conn, reminder_id_or_text)
        if not row:
            return None
        conn.execute(
            "UPDATE reminders SET remind_at = ?, status = 'pending', updated_at = ? WHERE id = ?",
            (new_at, ts, row["id"]),
        )
        _release_reminder_alerts(conn, row["id"], ts)
        updated = conn.execute("SELECT * FROM reminders WHERE id = ?", (row["id"],)).fetchone()
    return _row_to_dict(updated)


def complete_reminder(
    db_path: Path | str, reminder_id_or_text: str, tz: ZoneInfo = DEFAULT_TZ
) -> dict[str, Any] | None:
    """Conclui um lembrete por ID ou trecho de texto."""
    with db_session(db_path) as conn:
        row = _find_reminder_row(conn, reminder_id_or_text)
        if not row:
            return None
        target_id = row["id"]
    return patch_reminder(db_path, target_id, status="done", tz=tz)


def delete_reminder(db_path: Path | str, reminder_id_or_text: str) -> dict[str, Any] | None:
    """Exclui um lembrete por ID ou trecho de texto."""
    with db_session(db_path) as conn:
        row = _find_reminder_row(conn, reminder_id_or_text)
        if not row:
            return None
        removed = _row_to_dict(row)
        conn.execute("DELETE FROM reminders WHERE id = ?", (row["id"],))
        _close_reminder_alerts(conn, row["id"], "dismissed", now_sp_iso())
    return removed


# --- Resumo Diário (Hoje / Amanhã) ---
def get_daily_summary(
    db_path: Path | str,
    day: str = "ambos",
    tz: ZoneInfo = DEFAULT_TZ,
    base_now: datetime | None = None,
) -> dict[str, Any]:
    """Consolida tarefas e lembretes de hoje e amanhã em America/Sao_Paulo."""
    ref = (base_now.astimezone(tz) if base_now else now_sp(tz))
    today_iso = ref.date().isoformat()
    tomorrow_iso = (ref.date() + timedelta(days=1)).isoformat()

    pending_tasks = list_tasks(db_path, status="pending", tz=tz, base_now=ref)
    pending_reminders = list_reminders(db_path, status="pending", day="todos", tz=tz, base_now=ref)

    def _for_day(target_date: str) -> dict[str, Any]:
        return {
            "date": target_date,
            "tasks": [t for t in pending_tasks if t["due_date"] == target_date],
            "reminders": [
                r for r in pending_reminders if r["remind_at"][:10] == target_date
            ],
        }

    undated_tasks = [t for t in pending_tasks if not t["due_date"]]
    result: dict[str, Any] = {
        "timezone": str(tz),
        "today_date": today_iso,
        "tomorrow_date": tomorrow_iso,
        "undated_tasks": undated_tasks,
    }
    if day in {"hoje", "ambos"}:
        result["today"] = _for_day(today_iso)
    if day in {"amanha", "ambos"}:
        result["tomorrow"] = _for_day(tomorrow_iso)
    return result


# --- Estoque Doméstico ---
VALID_LOCATIONS = {"geladeira", "freezer", "armario", "despensa"}

PT_STOPWORDS = {
    "a", "o", "as", "os", "um", "uma", "uns", "umas", "de", "da", "do", "das", "dos",
    "em", "na", "no", "nas", "nos", "para", "pra", "por", "com", "sem", "e", "ou",
    "que", "qual", "quais", "quem", "onde", "como", "quando", "era", "foi", "eh", "e",
    "eu", "tu", "ele", "ela", "nos", "voce", "me", "te", "se", "lhe", "falei", "disse",
    "contei", "guardei", "salvei", "sobre", "mesmo", "mesma", "isso", "isto", "aquilo",
    "ter", "tenho", "tem", "tinha",
}


def normalize_location(location: str) -> str:
    """Normaliza o local do estoque ('armário' -> 'armario') e valida."""
    loc = normalize_text(location)
    if loc not in VALID_LOCATIONS:
        raise ValueError(
            f"Local inválido: '{location}'. Use geladeira, freezer, armario ou despensa."
        )
    return loc


def _serialize_inventory(row: sqlite3.Row) -> dict[str, Any]:
    d = _row_to_dict(row)
    qty = float(d["quantity"])
    d["quantity"] = int(qty) if qty.is_integer() else qty
    return d


def upsert_inventory_item(
    db_path: Path | str,
    name: str,
    location: str,
    quantity: float = 1.0,
    unit: str = "unidade",
    mode: str = "set",
    tz: ZoneInfo = DEFAULT_TZ,
) -> dict[str, Any]:
    """Cadastra ou atualiza a quantidade de um alimento em um local específico."""
    clean_name = name.strip()
    if not clean_name:
        raise ValueError("Nome do alimento é obrigatório.")
    norm_loc = normalize_location(location)
    norm_name = normalize_text(clean_name)
    clean_unit = unit.strip() or "unidade"
    ts = now_sp_iso(tz)

    with db_session(db_path) as conn:
        existing = conn.execute(
            "SELECT * FROM inventory_items WHERE name_norm = ? AND location = ?",
            (norm_name, norm_loc),
        ).fetchone()
        if existing:
            new_qty = (
                max(0.0, float(existing["quantity"]) + float(quantity))
                if mode == "delta"
                else max(0.0, float(quantity))
            )
            conn.execute(
                """
                UPDATE inventory_items
                SET name = ?, quantity = ?, unit = ?, updated_at = ?
                WHERE id = ?
                """,
                (clean_name, new_qty, clean_unit, ts, existing["id"]),
            )
            row = conn.execute(
                "SELECT * FROM inventory_items WHERE id = ?", (existing["id"],)
            ).fetchone()
        else:
            new_qty = max(0.0, float(quantity))
            cur = conn.execute(
                """
                INSERT INTO inventory_items (name, name_norm, location, quantity, unit, updated_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (clean_name, norm_name, norm_loc, new_qty, clean_unit, ts),
            )
            row = conn.execute(
                "SELECT * FROM inventory_items WHERE id = ?", (cur.lastrowid,)
            ).fetchone()
    return _serialize_inventory(row)


def query_inventory(
    db_path: Path | str,
    name: str | None = None,
    location: str | None = None,
) -> list[dict[str, Any]]:
    """Consulta alimentos no estoque por nome e/ou local."""
    clauses: list[str] = []
    params: list[Any] = []
    if location and location.strip():
        clauses.append("location = ?")
        params.append(normalize_location(location))
    if name and name.strip():
        clauses.append("name_norm LIKE ?")
        params.append(f"%{normalize_text(name)}%")

    where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    sql = f"SELECT * FROM inventory_items {where_sql} ORDER BY location ASC, name_norm ASC"
    with db_session(db_path) as conn:
        rows = conn.execute(sql, params).fetchall()
    return [_serialize_inventory(r) for r in rows]


def patch_inventory_item(
    db_path: Path | str,
    item_id: int,
    quantity: float | None = None,
    unit: str | None = None,
    location: str | None = None,
    name: str | None = None,
    tz: ZoneInfo = DEFAULT_TZ,
) -> dict[str, Any] | None:
    """Atualiza um item do estoque por ID."""
    ts = now_sp_iso(tz)
    with db_session(db_path) as conn:
        row = conn.execute("SELECT * FROM inventory_items WHERE id = ?", (item_id,)).fetchone()
        if not row:
            return None
        new_name = name.strip() if name is not None else row["name"]
        new_norm = normalize_text(new_name)
        new_loc = normalize_location(location) if location is not None else row["location"]
        new_qty = max(0.0, float(quantity)) if quantity is not None else float(row["quantity"])
        new_unit = unit.strip() if unit is not None else row["unit"]
        conn.execute(
            """
            UPDATE inventory_items
            SET name = ?, name_norm = ?, location = ?, quantity = ?, unit = ?, updated_at = ?
            WHERE id = ?
            """,
            (new_name, new_norm, new_loc, new_qty, new_unit, ts, item_id),
        )
        updated = conn.execute("SELECT * FROM inventory_items WHERE id = ?", (item_id,)).fetchone()
    return _serialize_inventory(updated)


def delete_inventory_item(
    db_path: Path | str, item_id_or_name: str, location: str | None = None
) -> dict[str, Any] | None:
    """Remove um item do estoque por ID ou nome."""
    ref = item_id_or_name.strip()
    with db_session(db_path) as conn:
        row: sqlite3.Row | None = None
        if ref.isdigit():
            row = conn.execute("SELECT * FROM inventory_items WHERE id = ?", (int(ref),)).fetchone()
        if row is None:
            norm_name = normalize_text(ref)
            if location and location.strip():
                row = conn.execute(
                    "SELECT * FROM inventory_items WHERE name_norm LIKE ? AND location = ? LIMIT 1",
                    (f"%{norm_name}%", normalize_location(location)),
                ).fetchone()
            else:
                row = conn.execute(
                    "SELECT * FROM inventory_items WHERE name_norm LIKE ? LIMIT 1",
                    (f"%{norm_name}%",),
                ).fetchone()
        if not row:
            return None
        removed = _serialize_inventory(row)
        conn.execute("DELETE FROM inventory_items WHERE id = ?", (row["id"],))
    return removed


# --- Memória Factual Pessoal ---
def save_memory(
    db_path: Path | str,
    topic: str,
    fact: str,
    tz: ZoneInfo = DEFAULT_TZ,
) -> dict[str, Any]:
    """Salva um fato ou referência pessoal no SQLite."""
    clean_topic = topic.strip()
    clean_fact = fact.strip()
    if not clean_topic or not clean_fact:
        raise ValueError("Assunto e fato são obrigatórios.")
    search_text = normalize_text(f"{clean_topic} {clean_fact}")
    ts = now_sp_iso(tz)
    with db_session(db_path) as conn:
        cur = conn.execute(
            """
            INSERT INTO memories (topic, fact, search_text, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?)
            """,
            (clean_topic, clean_fact, search_text, ts, ts),
        )
        row = conn.execute("SELECT * FROM memories WHERE id = ?", (cur.lastrowid,)).fetchone()
    return _row_to_dict(row)


def list_memories(db_path: Path | str) -> list[dict[str, Any]]:
    """Lista todas as memórias factuais salvas (mais recentes primeiro)."""
    with db_session(db_path) as conn:
        rows = conn.execute("SELECT * FROM memories ORDER BY id DESC").fetchall()
    return [_row_to_dict(r) for r in rows]


def search_memory(db_path: Path | str, query: str) -> list[dict[str, Any]]:
    """Busca fatos pessoais por substring normalizada ou sobreposição de tokens."""
    norm_q = normalize_text(query)
    if not norm_q:
        return list_memories(db_path)

    with db_session(db_path) as conn:
        direct = conn.execute(
            "SELECT * FROM memories WHERE search_text LIKE ? ORDER BY id DESC",
            (f"%{norm_q}%",),
        ).fetchall()
        if direct:
            return [_row_to_dict(r) for r in direct]

        tokens = [
            tok
            for tok in re.findall(r"[a-z0-9]+", norm_q)
            if len(tok) >= 2 and tok not in PT_STOPWORDS
        ]
        all_rows = conn.execute("SELECT * FROM memories ORDER BY id DESC").fetchall()

    if not tokens:
        return []

    scored: list[tuple[int, sqlite3.Row]] = []
    for row in all_rows:
        hay = row["search_text"]
        hits = sum(1 for tok in tokens if tok in hay)
        if hits > 0:
            scored.append((hits, row))
    scored.sort(key=lambda pair: (-pair[0], -pair[1]["id"]))
    return [_row_to_dict(r) for _, r in scored]


def update_memory(
    db_path: Path | str,
    memory_id: int,
    topic: str | None = None,
    fact: str | None = None,
    tz: ZoneInfo = DEFAULT_TZ,
) -> dict[str, Any] | None:
    """Atualiza tópico ou fato de uma memória por ID."""
    ts = now_sp_iso(tz)
    with db_session(db_path) as conn:
        row = conn.execute("SELECT * FROM memories WHERE id = ?", (memory_id,)).fetchone()
        if not row:
            return None
        new_topic = topic.strip() if topic is not None else row["topic"]
        new_fact = fact.strip() if fact is not None else row["fact"]
        new_search = normalize_text(f"{new_topic} {new_fact}")
        conn.execute(
            """
            UPDATE memories
            SET topic = ?, fact = ?, search_text = ?, updated_at = ?
            WHERE id = ?
            """,
            (new_topic, new_fact, new_search, ts, memory_id),
        )
        updated = conn.execute("SELECT * FROM memories WHERE id = ?", (memory_id,)).fetchone()
    return _row_to_dict(updated)


def delete_memory(db_path: Path | str, memory_id: int) -> dict[str, Any] | None:
    """Remove uma memória factual por ID."""
    with db_session(db_path) as conn:
        row = conn.execute("SELECT * FROM memories WHERE id = ?", (memory_id,)).fetchone()
        if not row:
            return None
        removed = _row_to_dict(row)
        conn.execute("DELETE FROM memories WHERE id = ?", (memory_id,))
    return removed


# --- Ações pendentes de confirmação do usuário ---
def _serialize_pending(row: sqlite3.Row) -> dict[str, Any]:
    data = _row_to_dict(row)
    data["args"] = json.loads(data.pop("args_json", "{}") or "{}")
    return data


def create_pending_action(
    db_path: Path | str,
    tool: str,
    args: dict[str, Any],
    summary: str,
    ttl_s: int,
    run_id: int | None = None,
    tz: ZoneInfo = DEFAULT_TZ,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Guarda uma ação que só roda com confirmação do usuário.

    Só existe uma pendente por vez: a anterior é cancelada como 'substituída'.
    """
    ref = (now or now_sp(tz)).astimezone(tz)
    ts = ref.isoformat(timespec="seconds")
    expires = (ref + timedelta(seconds=ttl_s)).isoformat(timespec="seconds")
    with db_session(db_path) as conn:
        conn.execute(
            "UPDATE pending_actions SET status = 'cancelled', resolution = 'substituída', "
            "resolved_at = ? WHERE status = 'pending'",
            (ts,),
        )
        cur = conn.execute(
            """
            INSERT INTO pending_actions (tool, args_json, summary, run_id, created_at, expires_at)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (tool, json.dumps(args, ensure_ascii=False), summary, run_id, ts, expires),
        )
        row = conn.execute(
            "SELECT * FROM pending_actions WHERE id = ?", (cur.lastrowid,)
        ).fetchone()
    return _serialize_pending(row)


def get_pending_action(db_path: Path | str, action_id: int) -> dict[str, Any] | None:
    with db_session(db_path) as conn:
        row = conn.execute("SELECT * FROM pending_actions WHERE id = ?", (action_id,)).fetchone()
    return _serialize_pending(row) if row else None


def expire_pending_actions(
    db_path: Path | str, tz: ZoneInfo = DEFAULT_TZ, now: datetime | None = None
) -> int:
    """Marca como 'expired' as pendências cujo prazo passou; retorna quantas."""
    ref = now or now_sp(tz)
    ts = ref.astimezone(tz).isoformat(timespec="seconds")
    expired = 0
    with db_session(db_path) as conn:
        rows = conn.execute(
            "SELECT id, expires_at FROM pending_actions WHERE status = 'pending'"
        ).fetchall()
        for row in rows:
            if datetime.fromisoformat(row["expires_at"]) <= ref:
                expired += conn.execute(
                    "UPDATE pending_actions SET status = 'expired', resolution = 'prazo', "
                    "resolved_at = ? WHERE id = ? AND status = 'pending'",
                    (ts, row["id"]),
                ).rowcount
    return expired


def get_active_pending_action(
    db_path: Path | str, tz: ZoneInfo = DEFAULT_TZ, now: datetime | None = None
) -> dict[str, Any] | None:
    """A pendência ainda válida (no máximo uma), depois de expirar as vencidas."""
    expire_pending_actions(db_path, tz=tz, now=now)
    with db_session(db_path) as conn:
        row = conn.execute(
            "SELECT * FROM pending_actions WHERE status = 'pending' ORDER BY id DESC LIMIT 1"
        ).fetchone()
    return _serialize_pending(row) if row else None


def resolve_pending_action(
    db_path: Path | str,
    action_id: int,
    status: str,
    resolution: str,
    tz: ZoneInfo = DEFAULT_TZ,
) -> dict[str, Any] | None:
    """Tira a pendência de 'pending' para um status final.

    Retorna None se ela já não estava pendente: o UPDATE condicional garante que a mesma
    ação nunca seja confirmada (e executada) duas vezes.
    """
    ts = now_sp_iso(tz)
    with db_session(db_path) as conn:
        cur = conn.execute(
            "UPDATE pending_actions SET status = ?, resolution = ?, resolved_at = ? "
            "WHERE id = ? AND status = 'pending'",
            (status, resolution, ts, action_id),
        )
        if cur.rowcount != 1:
            return None
        row = conn.execute("SELECT * FROM pending_actions WHERE id = ?", (action_id,)).fetchone()
    return _serialize_pending(row)


def set_pending_action_result(db_path: Path | str, action_id: int, result_summary: str) -> None:
    with db_session(db_path) as conn:
        conn.execute(
            "UPDATE pending_actions SET result_summary = ? WHERE id = ?",
            (result_summary, action_id),
        )
