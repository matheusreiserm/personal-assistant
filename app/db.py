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


def _v3_telemetry(conn: sqlite3.Connection) -> None:
    # status 'running' marca execuções interrompidas antes de terminar (ex.: queda do processo)
    conn.execute(
        """
        CREATE TABLE agent_runs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            started_at TEXT NOT NULL,
            finished_at TEXT,
            trigger TEXT NOT NULL CHECK (trigger IN ('chat', 'watchdog')),
            persona_id TEXT NOT NULL DEFAULT '',
            agent_id TEXT NOT NULL DEFAULT '',
            route_reason TEXT NOT NULL DEFAULT '',
            model_requested TEXT NOT NULL DEFAULT '',
            model_used TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT 'running'
                CHECK (status IN ('running', 'ok', 'error', 'not_configured')),
            rounds INTEGER NOT NULL DEFAULT 0,
            latency_ms INTEGER,
            error TEXT NOT NULL DEFAULT '',
            user_message_id INTEGER REFERENCES chat_messages(id) ON DELETE SET NULL,
            assistant_message_id INTEGER REFERENCES chat_messages(id) ON DELETE SET NULL
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE tool_calls (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            run_id INTEGER NOT NULL REFERENCES agent_runs(id) ON DELETE CASCADE,
            tool TEXT NOT NULL,
            args_json TEXT NOT NULL DEFAULT '{}',
            ok INTEGER NOT NULL CHECK (ok IN (0, 1)),
            summary TEXT NOT NULL DEFAULT '',
            latency_ms INTEGER,
            created_at TEXT NOT NULL
        )
        """
    )
    conn.execute("CREATE INDEX idx_agent_runs_started ON agent_runs(started_at)")
    conn.execute("CREATE INDEX idx_tool_calls_run ON tool_calls(run_id)")
    conn.execute("ALTER TABLE chat_messages ADD COLUMN agent_id TEXT NOT NULL DEFAULT ''")
    conn.execute(
        "ALTER TABLE chat_messages ADD COLUMN is_error INTEGER NOT NULL DEFAULT 0 "
        "CHECK (is_error IN (0, 1))"
    )


def _v4_alerts_and_confirmations(conn: sqlite3.Connection) -> None:
    # dedupe_key única torna o vigia idempotente (ex.: reminder:{id}:{remind_at}).
    # Ao reagendar, o alerta fechado recebe sufixo na chave para liberá-la.
    conn.execute(
        """
        CREATE TABLE alerts (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            rule TEXT NOT NULL
                CHECK (rule IN ('reminder_due', 'tasks_overdue', 'daily_digest', 'health')),
            dedupe_key TEXT NOT NULL UNIQUE,
            title TEXT NOT NULL,
            message TEXT NOT NULL,
            ref_type TEXT,
            ref_id INTEGER,
            status TEXT NOT NULL DEFAULT 'pending'
                CHECK (status IN ('pending', 'acked', 'dismissed', 'snoozed')),
            created_at TEXT NOT NULL,
            closed_at TEXT
        )
        """
    )
    conn.execute("CREATE INDEX idx_alerts_status ON alerts(status, id)")
    conn.execute("CREATE INDEX idx_alerts_ref ON alerts(ref_type, ref_id, status)")
    # Ações que só o usuário pode confirmar; o modelo apenas as propõe
    conn.execute(
        """
        CREATE TABLE pending_actions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            tool TEXT NOT NULL,
            args_json TEXT NOT NULL DEFAULT '{}',
            summary TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'pending'
                CHECK (status IN ('pending', 'confirmed', 'cancelled', 'expired')),
            resolution TEXT NOT NULL DEFAULT '',
            result_summary TEXT NOT NULL DEFAULT '',
            run_id INTEGER REFERENCES agent_runs(id) ON DELETE SET NULL,
            created_at TEXT NOT NULL,
            expires_at TEXT NOT NULL,
            resolved_at TEXT
        )
        """
    )
    conn.execute("CREATE INDEX idx_pending_actions_status ON pending_actions(status, id)")


def _v5_life_log(conn: sqlite3.Connection) -> None:
    # Registros de vida (hábitos, foco, métricas, notas) consultados pelo agente "vida".
    # import_key UNIQUE aceita vários NULL: só as linhas importadas têm chave.
    conn.execute(
        """
        CREATE TABLE life_log (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            kind TEXT NOT NULL CHECK (kind IN ('habit', 'focus', 'metric', 'note')),
            name TEXT NOT NULL,
            name_norm TEXT NOT NULL,
            value REAL,
            unit TEXT NOT NULL DEFAULT '',
            note TEXT NOT NULL DEFAULT '',
            occurred_at TEXT NOT NULL,
            source TEXT NOT NULL DEFAULT 'chat' CHECK (source IN ('chat', 'tab', 'import')),
            import_key TEXT UNIQUE,
            created_at TEXT NOT NULL
        )
        """
    )
    conn.execute(
        "CREATE INDEX idx_life_log_kind_name_time ON life_log(kind, name_norm, occurred_at)"
    )
    conn.execute("CREATE INDEX idx_life_log_time ON life_log(occurred_at)")


def _v6_alerts_open_rules(conn: sqlite3.Connection) -> None:
    # Reconstrói alerts sem o CHECK de rule (regras novas, como weekly_review); a regra
    # passa a ser validada em Python (watchdog.ALERT_RULES). Status e dedupe_key mantêm
    # as restrições. O SQLite não altera CHECK no lugar: tabela nova, cópia, troca.
    conn.execute(
        """
        CREATE TABLE alerts_v6 (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            rule TEXT NOT NULL,
            dedupe_key TEXT NOT NULL UNIQUE,
            title TEXT NOT NULL,
            message TEXT NOT NULL,
            ref_type TEXT,
            ref_id INTEGER,
            status TEXT NOT NULL DEFAULT 'pending'
                CHECK (status IN ('pending', 'acked', 'dismissed', 'snoozed')),
            created_at TEXT NOT NULL,
            closed_at TEXT
        )
        """
    )
    old_seq = None
    has_alerts = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'alerts'"
    ).fetchone()
    if has_alerts:  # sempre, salvo em bancos montados à mão nos testes
        columns = (
            "id, rule, dedupe_key, title, message, ref_type, ref_id, status, created_at, closed_at"
        )
        conn.execute(f"INSERT INTO alerts_v6 ({columns}) SELECT {columns} FROM alerts")
        # Preserva o contador do AUTOINCREMENT: ids de alertas apagados não voltam a ser
        # usados (a PWA guarda os ids já anunciados).
        old_seq = conn.execute("SELECT seq FROM sqlite_sequence WHERE name = 'alerts'").fetchone()
        conn.execute("DROP TABLE alerts")
    conn.execute("ALTER TABLE alerts_v6 RENAME TO alerts")
    if old_seq is not None:
        updated = conn.execute(
            "UPDATE sqlite_sequence SET seq = MAX(seq, ?) WHERE name = 'alerts'", (old_seq[0],)
        ).rowcount
        if not updated:
            conn.execute(
                "INSERT INTO sqlite_sequence (name, seq) VALUES ('alerts', ?)", (old_seq[0],)
            )
    conn.execute("CREATE INDEX idx_alerts_status ON alerts(status, id)")
    conn.execute("CREATE INDEX idx_alerts_ref ON alerts(ref_type, ref_id, status)")


# Cada migração roda numa transação própria junto com o registro da versão.
# Use conn.execute: executescript faz COMMIT implícito e quebraria a atomicidade.
MIGRATIONS: dict[int, Migration] = {
    2: _v2_chat_persona,
    3: _v3_telemetry,
    4: _v4_alerts_and_confirmations,
    5: _v5_life_log,
    6: _v6_alerts_open_rules,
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
