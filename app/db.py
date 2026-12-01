"""Gerenciamento de conexão SQLite e schema versionado.

O schema nasce de SCHEMA_SQL_V1 (idempotente, roda em toda inicialização) e evolui
apenas por migrações numeradas em MIGRATIONS. Não edite SCHEMA_SQL_V1 para mudar o
schema: acrescente uma migração com o próximo número.
"""

from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Iterator

Migration = Callable[[sqlite3.Connection], None]

SCHEMA_SQL_V1 = """
CREATE TABLE IF NOT EXISTS schema_migrations (
    version INTEGER PRIMARY KEY,
    applied_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS tasks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    title TEXT NOT NULL,
    due_date TEXT,
    status TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'done')),
    notes TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    completed_at TEXT
);

CREATE TABLE IF NOT EXISTS reminders (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    message TEXT NOT NULL,
    remind_at TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'done')),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS shopping_items (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    name_norm TEXT NOT NULL,
    quantity TEXT NOT NULL DEFAULT '1',
    checked INTEGER NOT NULL DEFAULT 0 CHECK (checked IN (0, 1)),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS inventory_items (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    name_norm TEXT NOT NULL,
    location TEXT NOT NULL CHECK (location IN ('geladeira', 'freezer', 'armario', 'despensa')),
    quantity REAL NOT NULL DEFAULT 1,
    unit TEXT NOT NULL DEFAULT 'unidade',
    updated_at TEXT NOT NULL,
    UNIQUE(name_norm, location)
);

CREATE TABLE IF NOT EXISTS memories (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    topic TEXT NOT NULL,
    fact TEXT NOT NULL,
    search_text TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS chat_messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    role TEXT NOT NULL CHECK (role IN ('user', 'assistant')),
    content TEXT NOT NULL,
    actions_json TEXT NOT NULL DEFAULT '[]',
    persona_id TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS app_preferences (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_tasks_due ON tasks(due_date, status);
CREATE INDEX IF NOT EXISTS idx_reminders_at ON reminders(remind_at, status);
CREATE INDEX IF NOT EXISTS idx_shopping_norm ON shopping_items(name_norm, checked);
CREATE INDEX IF NOT EXISTS idx_inventory_loc ON inventory_items(location, name_norm);
CREATE INDEX IF NOT EXISTS idx_memories_search ON memories(search_text);
"""


def get_connection(db_path: Path | str) -> sqlite3.Connection:
    """Abre conexão SQLite configurada com WAL e foreign keys."""
    path = Path(db_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), check_same_thread=False, timeout=15.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA foreign_keys=ON;")
    return conn


@contextmanager
def db_session(db_path: Path | str) -> Iterator[sqlite3.Connection]:
    """Context manager transacional que realiza commit ou rollback automaticamente."""
    conn = get_connection(db_path)
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def _has_column(conn: sqlite3.Connection, table: str, column: str) -> bool:
    return any(row[1] == column for row in conn.execute(f"PRAGMA table_info({table})"))


def _v2_chat_persona(conn: sqlite3.Connection) -> None:
    # Bancos criados antes das personas não têm a coluna; nos novos ela já vem no V1.
    if not _has_column(conn, "chat_messages", "persona_id"):
        conn.execute("ALTER TABLE chat_messages ADD COLUMN persona_id TEXT NOT NULL DEFAULT ''")


# Cada migração roda numa transação própria junto com o registro da versão.
# Use conn.execute: executescript faz COMMIT implícito e quebraria a atomicidade.
MIGRATIONS: dict[int, Migration] = {
    2: _v2_chat_persona,
}

SCHEMA_VERSION = max(MIGRATIONS)


def current_schema_version(conn: sqlite3.Connection) -> int:
    """Maior versão registrada em schema_migrations (0 se nenhuma)."""
    row = conn.execute("SELECT COALESCE(MAX(version), 0) FROM schema_migrations").fetchone()
    return int(row[0])


def apply_migrations(
    conn: sqlite3.Connection,
    migrations: dict[int, Migration] | None = None,
) -> list[int]:
    """Aplica, em ordem, as migrações acima da versão atual e retorna as aplicadas."""
    steps = MIGRATIONS if migrations is None else migrations
    if conn.in_transaction:
        conn.commit()
    applied: list[int] = []
    for version in sorted(steps):
        if version <= current_schema_version(conn):
            continue
        conn.execute("BEGIN")
        try:
            steps[version](conn)
            conn.execute(
                "INSERT INTO schema_migrations (version, applied_at) VALUES (?, ?)",
                (version, datetime.now(timezone.utc).isoformat()),
            )
        except Exception:
            conn.rollback()
            raise
        conn.commit()
        applied.append(version)
    return applied


def init_db(db_path: Path | str) -> list[int]:
    """Cria o schema base de forma idempotente e aplica as migrações pendentes."""
    with db_session(db_path) as conn:
        conn.executescript(SCHEMA_SQL_V1)
        return apply_migrations(conn)
