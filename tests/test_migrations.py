"""Testes do executor de migrações numeradas do SQLite."""

from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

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


def test_database_already_at_v2_is_left_untouched(tmp_path: Path) -> None:
    # Estado do banco real: schema completo e apenas a versão 2 registrada
    db_path = tmp_path / "atual.db"
    with _raw(db_path) as conn:
        conn.executescript(db.SCHEMA_SQL_V1)
        conn.execute(
            "INSERT INTO schema_migrations (version, applied_at) VALUES (2, '2026-12-01T01:19:38+00:00')"
        )
        conn.execute(
            "INSERT INTO chat_messages (role, content, persona_id, created_at) "
            "VALUES ('user', 'Painho, oi', 'lule', '2026-11-30T22:00:00-03:00')"
        )

    assert db.init_db(db_path) == []
    assert _versions(db_path) == [2]
    with _raw(db_path) as conn:
        assert conn.execute("SELECT persona_id FROM chat_messages").fetchall() == [("lule",)]


def test_pre_persona_database_gains_column_and_keeps_messages(tmp_path: Path) -> None:
    db_path = tmp_path / "antigo.db"
    with _raw(db_path) as conn:
        conn.executescript(LEGACY_CHAT_SQL)

    assert db.init_db(db_path) == [2]
    assert _versions(db_path) == [1, 2]
    with _raw(db_path) as conn:
        rows = conn.execute("SELECT content, persona_id FROM chat_messages").fetchall()
        assert rows == [("oi", "")]
        assert EXPECTED_TABLES <= _tables(conn)


def test_init_db_is_idempotent(tmp_path: Path) -> None:
    db_path = tmp_path / "repetido.db"
    db.init_db(db_path)
    before = _versions(db_path)

    assert db.init_db(db_path) == []
    assert _versions(db_path) == before


def test_new_migrations_apply_in_order_after_current_version(tmp_path: Path) -> None:
    db_path = tmp_path / "evolucao.db"
    db.init_db(db_path)
    calls: list[int] = []

    def v4(conn: sqlite3.Connection) -> None:
        calls.append(4)
        conn.execute("ALTER TABLE extra ADD COLUMN nota TEXT NOT NULL DEFAULT ''")

    def v3(conn: sqlite3.Connection) -> None:
        calls.append(3)
        conn.execute("CREATE TABLE extra (id INTEGER PRIMARY KEY)")

    steps = {**db.MIGRATIONS, 4: v4, 3: v3}
    with db.db_session(db_path) as conn:
        assert db.apply_migrations(conn, steps) == [3, 4]
        assert db.apply_migrations(conn, steps) == []
        assert db.current_schema_version(conn) == 4
        cols = [r[1] for r in conn.execute("PRAGMA table_info(extra)")]
    assert calls == [3, 4]
    assert cols == ["id", "nota"]


def test_failed_migration_rolls_back_and_is_not_recorded(tmp_path: Path) -> None:
    db_path = tmp_path / "falha.db"
    db.init_db(db_path)

    def v3_quebrada(conn: sqlite3.Connection) -> None:
        conn.execute("CREATE TABLE meio_caminho (id INTEGER PRIMARY KEY)")
        raise RuntimeError("falha simulada")

    with db.db_session(db_path) as conn:
        with pytest.raises(RuntimeError, match="falha simulada"):
            db.apply_migrations(conn, {**db.MIGRATIONS, 3: v3_quebrada})
        assert "meio_caminho" not in _tables(conn)
        assert db.current_schema_version(conn) == db.SCHEMA_VERSION
