"""Testes do executor de migrações numeradas do SQLite."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import pytest

from app import db

EXPECTED_TABLES = {
    "schema_migrations",
    "tasks",
    "reminders",
    "shopping_items",
    "inventory_items",
    "memories",
    "chat_messages",
    "app_preferences",
}

# chat_messages como era antes das personas (sem persona_id)
LEGACY_CHAT_SQL = """
CREATE TABLE schema_migrations (version INTEGER PRIMARY KEY, applied_at TEXT NOT NULL);
CREATE TABLE chat_messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    role TEXT NOT NULL CHECK (role IN ('user', 'assistant')),
    content TEXT NOT NULL,
    actions_json TEXT NOT NULL DEFAULT '[]',
    created_at TEXT NOT NULL
);
INSERT INTO schema_migrations (version, applied_at) VALUES (1, '2026-11-01T00:00:00+00:00');
INSERT INTO chat_messages (role, content, created_at) VALUES ('user', 'oi', '2026-11-01T10:00:00-03:00');
"""


@contextmanager
def _raw(db_path: Path) -> Iterator[sqlite3.Connection]:
    """Conexão crua, sem o init_db da aplicação, fechada ao sair."""
    conn = sqlite3.connect(db_path)
    try:
        yield conn
        conn.commit()
    finally:
        conn.close()


def _versions(db_path: Path) -> list[int]:
    with _raw(db_path) as conn:
        return [r[0] for r in conn.execute("SELECT version FROM schema_migrations ORDER BY version")]


def _tables(conn: sqlite3.Connection) -> set[str]:
    rows = conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'").fetchall()
    return {r[0] for r in rows if not r[0].startswith("sqlite_")}


def test_fresh_database_gets_full_schema_and_latest_version(tmp_path: Path) -> None:
    db_path = tmp_path / "novo.db"
    applied = db.init_db(db_path)

    assert applied == sorted(db.MIGRATIONS)
    assert _versions(db_path)[-1] == db.SCHEMA_VERSION
    with _raw(db_path) as conn:
        assert EXPECTED_TABLES <= _tables(conn)


def test_database_at_v2_only_receives_newer_migrations(tmp_path: Path) -> None:
    # Estado do banco real: schema completo e apenas a versão 2 registrada
    db_path = tmp_path / "atual.db"
    with _raw(db_path) as conn:
        conn.executescript(db.SCHEMA_SQL_V1)
        conn.execute(
            "INSERT INTO schema_migrations (version, applied_at) VALUES (2, '2026-12-01T01:19:38+00:00')"
        )
        conn.execute(
            "INSERT INTO chat_messages (role, content, persona_id, created_at) "
            "VALUES ('user', 'Oi, assistente', 'assistente', '2026-11-30T22:00:00-03:00')"
        )

    newer = [v for v in sorted(db.MIGRATIONS) if v > 2]
    assert db.init_db(db_path) == newer
    assert _versions(db_path) == [2, *newer]
    with _raw(db_path) as conn:
        assert conn.execute("SELECT persona_id FROM chat_messages").fetchall() == [("assistente",)]


def test_pre_persona_database_gains_column_and_keeps_messages(tmp_path: Path) -> None:
    db_path = tmp_path / "antigo.db"
    with _raw(db_path) as conn:
        conn.executescript(LEGACY_CHAT_SQL)

    newer = [v for v in sorted(db.MIGRATIONS) if v > 1]
    assert db.init_db(db_path) == newer
    assert _versions(db_path) == [1, *newer]
    with _raw(db_path) as conn:
        rows = conn.execute("SELECT content, persona_id FROM chat_messages").fetchall()
        assert rows == [("oi", "")]
        assert EXPECTED_TABLES <= _tables(conn)


def test_v3_adds_telemetry_tables_and_chat_columns(tmp_path: Path) -> None:
    db_path = tmp_path / "v3.db"
    with _raw(db_path) as conn:
        conn.executescript(db.SCHEMA_SQL_V1)
        conn.execute("INSERT INTO schema_migrations (version, applied_at) VALUES (2, 'x')")
        conn.execute(
            "INSERT INTO chat_messages (role, content, created_at) VALUES ('assistant', 'oi', 'x')"
        )

    db.init_db(db_path)
    with _raw(db_path) as conn:
        conn.execute("PRAGMA foreign_keys=ON")
        assert {"agent_runs", "tool_calls"} <= _tables(conn)
        assert conn.execute("SELECT agent_id, is_error FROM chat_messages").fetchall() == [("", 0)]
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute("UPDATE chat_messages SET is_error = 2")
        run_id = conn.execute(
            "INSERT INTO agent_runs (started_at, trigger) VALUES ('x', 'chat')"
        ).lastrowid
        assert conn.execute("SELECT status FROM agent_runs").fetchone() == ("running",)
        conn.execute(
            "INSERT INTO tool_calls (run_id, tool, ok, created_at) VALUES (?, 't', 1, 'x')",
            (run_id,),
        )
        conn.execute("DELETE FROM agent_runs WHERE id = ?", (run_id,))
        assert conn.execute("SELECT COUNT(*) FROM tool_calls").fetchone() == (0,)


def test_v5_creates_life_log_with_checks_and_nullable_unique_key(tmp_path: Path) -> None:
    db_path = tmp_path / "v5.db"
    with _raw(db_path) as conn:
        conn.executescript(db.SCHEMA_SQL_V1)
        conn.execute("INSERT INTO schema_migrations (version, applied_at) VALUES (4, 'x')")

    assert db.init_db(db_path) == [v for v in sorted(db.MIGRATIONS) if v > 4]
    insert = (
        "INSERT INTO life_log (kind, name, name_norm, value, occurred_at, source, import_key, "
        "created_at) VALUES (?, 'Leitura', 'leitura', 1, '2026-12-16T10:00:00-03:00', ?, ?, 'x')"
    )
    with _raw(db_path) as conn:
        assert "life_log" in _tables(conn)
        indexes = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='index'")}
        assert {"idx_life_log_kind_name_time", "idx_life_log_time"} <= indexes
        # Vários NULL em import_key são permitidos
        conn.execute(insert, ("habit", "chat", None))
        conn.execute(insert, ("habit", "tab", None))
        conn.execute(insert, ("focus", "import", "chave-1"))
        row = conn.execute(
            "SELECT unit, note, source FROM life_log WHERE import_key IS NULL ORDER BY id LIMIT 1"
        ).fetchone()
        assert row == ("", "", "chat")
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(insert, ("metric", "import", "chave-1"))
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(insert, ("sono", "chat", None))
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(insert, ("habit", "api", None))
        assert conn.execute("SELECT COUNT(*) FROM life_log").fetchone() == (3,)


def test_v6_rebuilds_alerts_without_rule_check_and_keeps_data(tmp_path: Path) -> None:
    db_path = tmp_path / "v6.db"
    with db.db_session(db_path) as conn:
        conn.executescript(db.SCHEMA_SQL_V1)
        conn.execute("INSERT INTO schema_migrations (version, applied_at) VALUES (2, 'x')")
        assert db.apply_migrations(conn, {k: v for k, v in db.MIGRATIONS.items() if k <= 5}) == [
            3, 4, 5
        ]
    insert = (
        "INSERT INTO alerts (rule, dedupe_key, title, message, ref_type, ref_id, status, "
        "created_at, closed_at) VALUES (?, ?, 't', 'm', ?, ?, ?, '2026-12-01T08:00:00-03:00', ?)"
    )
    rows = [
        ("reminder_due", "reminder:1:x", "reminder", 1, "acked", "2026-12-01T08:05:00-03:00"),
        ("daily_digest", "daily_digest:2026-12-01", None, None, "pending", None),
        ("health", "health:llm_errors:2026-12-01", None, None, "dismissed", "2026-12-01T09:00:00-03:00"),
    ]
    with _raw(db_path) as conn:
        with pytest.raises(sqlite3.IntegrityError):  # antes da v6: CHECK fixo em rule
            conn.execute(insert, ("weekly_review", "weekly_review:x", None, None, "pending", None))
        conn.executemany(insert, rows)
        conn.execute("DELETE FROM alerts WHERE id = 3")  # o contador fica acima do maior id
        before = conn.execute("SELECT * FROM alerts ORDER BY id").fetchall()

    assert db.init_db(db_path) == [6]
    assert db.init_db(db_path) == []
    with _raw(db_path) as conn:
        assert conn.execute("SELECT * FROM alerts ORDER BY id").fetchall() == before
        sql = conn.execute("SELECT sql FROM sqlite_master WHERE name = 'alerts'").fetchone()[0]
        assert "rule IN" not in sql and "alerts_v6" not in _tables(conn)
        indexes = {
            r[0]
            for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'index' AND tbl_name = 'alerts'"
            )
        }
        assert {"idx_alerts_status", "idx_alerts_ref"} <= indexes
        new_id = conn.execute(
            insert, ("weekly_review", "weekly_review:2026-W49", None, None, "pending", None)
        ).lastrowid
        assert new_id == 4  # id 3 (apagado) não é reaproveitado
        with pytest.raises(sqlite3.IntegrityError):  # dedupe_key continua única
            conn.execute(insert, ("health", "reminder:1:x", None, None, "pending", None))
        with pytest.raises(sqlite3.IntegrityError):  # CHECK de status mantido
            conn.execute(insert, ("health", "health:novo", None, None, "aberto", None))
        assert conn.execute("PRAGMA integrity_check").fetchone() == ("ok",)


def test_init_db_is_idempotent(tmp_path: Path) -> None:
    db_path = tmp_path / "repetido.db"
    db.init_db(db_path)
    before = _versions(db_path)

    assert db.init_db(db_path) == []
    assert _versions(db_path) == before


def test_new_migrations_apply_in_order_after_current_version(tmp_path: Path) -> None:
    db_path = tmp_path / "evolucao.db"
    db.init_db(db_path)
    first, second = db.SCHEMA_VERSION + 1, db.SCHEMA_VERSION + 2
    calls: list[int] = []

    def add_column(conn: sqlite3.Connection) -> None:
        calls.append(second)
        conn.execute("ALTER TABLE extra ADD COLUMN nota TEXT NOT NULL DEFAULT ''")

    def create_table(conn: sqlite3.Connection) -> None:
        calls.append(first)
        conn.execute("CREATE TABLE extra (id INTEGER PRIMARY KEY)")

    # Inseridas fora de ordem de propósito: o executor ordena pelo número
    steps = {**db.MIGRATIONS, second: add_column, first: create_table}
    with db.db_session(db_path) as conn:
        assert db.apply_migrations(conn, steps) == [first, second]
        assert db.apply_migrations(conn, steps) == []
        assert db.current_schema_version(conn) == second
        cols = [r[1] for r in conn.execute("PRAGMA table_info(extra)")]
    assert calls == [first, second]
    assert cols == ["id", "nota"]


def test_failed_migration_rolls_back_and_is_not_recorded(tmp_path: Path) -> None:
    db_path = tmp_path / "falha.db"
    db.init_db(db_path)

    def quebrada(conn: sqlite3.Connection) -> None:
        conn.execute("CREATE TABLE meio_caminho (id INTEGER PRIMARY KEY)")
        raise RuntimeError("falha simulada")

    with db.db_session(db_path) as conn:
        with pytest.raises(RuntimeError, match="falha simulada"):
            db.apply_migrations(conn, {**db.MIGRATIONS, db.SCHEMA_VERSION + 1: quebrada})
        assert "meio_caminho" not in _tables(conn)
        assert db.current_schema_version(conn) == db.SCHEMA_VERSION
