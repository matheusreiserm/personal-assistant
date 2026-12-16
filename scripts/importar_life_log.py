"""Importa registros de vida (life_log) de um arquivo CSV ou JSON.

Uso:
    python scripts/importar_life_log.py ARQUIVO [--db CAMINHO] [--dry-run]

Formatos aceitos (escolhidos pela extensão; .json = JSON, o resto = CSV):

- CSV em UTF-8 (com ou sem BOM), separado por ";" ou ",", com cabeçalho
  ``kind,name,value,unit,note,occurred_at`` e, opcionalmente, ``import_key``.
  Exemplo::

      kind;name;value;unit;note;occurred_at
      habit;Meditar;;;;2026-12-15T07:30:00-03:00
      focus;Leitura;45;min;capítulo 3;2026-12-15 20:00
      metric;Peso;81,4;kg;;ontem às 8h
      note;Humor;;;Dia produtivo;15/12/2026

- JSON: uma lista de objetos com as mesmas chaves (``value`` pode ser número).

Campos: ``kind`` = habit | focus | metric | note; ``name`` até 120 caracteres;
``value`` aceita vírgula decimal (hábito sem valor = 1; foco = minutos de 1 a 720,
unidade sempre "min"; métrica exige valor; nota ignora valor); ``occurred_at`` é
obrigatório (ISO com ou sem offset, "ontem às 14h", "DD/MM[/AAAA]"…; sem offset vale
America/Sao_Paulo). Sem ``import_key``, a chave é o sha1 de
"kind|nome normalizado|valor|occurred_at", então reimportar o mesmo arquivo não duplica.

--db: banco a usar (padrão: DB_PATH da configuração). O banco é inicializado e migrado
antes da importação. --dry-run valida e conta sem gravar.

Saída: resumo com inseridos, ignorados (chave já existente) e erros com o número da
linha de dados (1 = primeira linha depois do cabeçalho). Código 1 se houver erros.
"""

from __future__ import annotations

import argparse
import csv
import io
import json
import sys
from pathlib import Path
from typing import Any

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from app import lifelog  # noqa: E402
from app.db import init_db  # noqa: E402
from app.services import DEFAULT_TZ  # noqa: E402

CSV_FIELDS = ("kind", "name", "value", "unit", "note", "occurred_at", "import_key")


def read_rows(path: Path) -> list[dict[str, Any]]:
    """Lê as linhas do arquivo como dicts; ValueError se o formato não servir."""
    text = path.read_text(encoding="utf-8-sig")
    if path.suffix.lower() == ".json":
        data = json.loads(text)
        if not isinstance(data, list):
            raise ValueError("O JSON deve ser uma lista de objetos.")
        return data
    first_line = text.splitlines()[0] if text.strip() else ""
    delimiter = ";" if first_line.count(";") > first_line.count(",") else ","
    reader = csv.DictReader(io.StringIO(text), delimiter=delimiter)
    header = [(h or "").strip().lower() for h in (reader.fieldnames or [])]
    missing = {"kind", "name", "occurred_at"} - set(header)
    if missing:
        raise ValueError(f"Cabeçalho sem as colunas: {', '.join(sorted(missing))}.")
    reader.fieldnames = header
    rows: list[dict[str, Any]] = []
    for raw in reader:
        rows.append({k: (raw.get(k) or "").strip() for k in CSV_FIELDS if k in header})
    return rows


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser(description="Importa registros de vida (CSV ou JSON).")
    parser.add_argument("arquivo", type=Path, help="arquivo .csv ou .json")
    parser.add_argument("--db", type=Path, default=None, help="caminho do banco SQLite")
    parser.add_argument("--dry-run", action="store_true", help="valida sem gravar")
    args = parser.parse_args(argv)

    tz = DEFAULT_TZ
    db_path = args.db
    if db_path is None:
        from app.config import Settings

        settings = Settings.from_env()
        db_path, tz = settings.db_path, settings.tzinfo

    try:
        rows = read_rows(args.arquivo)
    except (OSError, ValueError, csv.Error) as exc:
        print(f"Não foi possível ler {args.arquivo}: {exc}")
        return 1

    init_db(db_path)
    result = lifelog.import_entries(db_path, rows, dry_run=args.dry_run, tz=tz)
    prefix = "[simulação] " if args.dry_run else ""
    print(
        f"{prefix}Linhas: {len(rows)} | inseridos: {result['inserted']} | "
        f"ignorados: {result['skipped']} | erros: {len(result['errors'])}"
    )
    for err in result["errors"]:
        print(f"  linha {err['row']}: {err['error']}")
    return 1 if result["errors"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
