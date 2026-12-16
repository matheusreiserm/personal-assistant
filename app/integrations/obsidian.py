"""Integração local com o Obsidian: busca, leitura e criação de notas em um cofre.

Sem credenciais: o cofre vem de OBSIDIAN_VAULT ou, vazio, é autodetectado em
%APPDATA%\\obsidian\\obsidian.json. As tools nunca saem da pasta do cofre, só tocam
em arquivos .md e nunca sobrescrevem uma nota existente (exceto a diária, que só
recebe linhas novas ao final).
"""

from __future__ import annotations

import json
import os
import re
import tempfile
from datetime import datetime
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field

from app import services
from app.config import Settings
from app.tools import ToolSpec, _tool_result

MAX_READ_CHARS = 8000
MAX_SCAN_BYTES = 1_000_000  # arquivos maiores que isso não entram na busca por conteúdo
IGNORED_DIRS = {".obsidian", ".trash", ".git"}
_NO_VAULT_MSG = (
    "Nenhum cofre do Obsidian encontrado. Defina OBSIDIAN_VAULT no .env com o caminho "
    "da pasta do cofre (ou abra um cofre no Obsidian para autodetecção)."
)
_ILLEGAL_NAME_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
_RESERVED_NAMES = {
    "con", "prn", "aux", "nul",
    *(f"com{i}" for i in range(1, 10)),
    *(f"lpt{i}" for i in range(1, 10)),
}


# --- Modelos de entrada ---


class ObsidianSearchInput(BaseModel):
    query: str = Field(min_length=1, max_length=200)
    limit: int = Field(default=10, ge=1, le=50)


class ObsidianReadInput(BaseModel):
    path: str = Field(min_length=1, max_length=500)


class ObsidianCreateInput(BaseModel):
    title: str = Field(min_length=1, max_length=150)
    content: str = Field(default="", max_length=50_000)
    folder: str = Field(default="Assistente", max_length=200)


class ObsidianDailyInput(BaseModel):
    text: str = Field(min_length=1, max_length=2000)


# --- Cofre ---


def detect_vault() -> Path | None:
    """Cofre aberto em obsidian.json (open=true), senão o primeiro; None se não houver."""
    appdata = os.environ.get("APPDATA", "").strip()
    if not appdata:
        return None
    config = Path(appdata) / "obsidian" / "obsidian.json"
    try:
        data = json.loads(config.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    vaults = data.get("vaults") if isinstance(data, dict) else None
    if not isinstance(vaults, dict):
        return None
    entries = [v for v in vaults.values() if isinstance(v, dict) and v.get("path")]
    ordered = [v for v in entries if v.get("open")] + entries
    for entry in ordered:
        path = Path(str(entry["path"]))
        if path.is_dir():
            return path
    return None


def resolve_vault(settings: Settings) -> Path | None:
    """Raiz do cofre configurado ou autodetectado (precisa existir como pasta)."""
    raw = (settings.obsidian_vault or "").strip()
    vault = Path(raw).expanduser() if raw else detect_vault()
    if vault is None or not vault.is_dir():
        return None
    return vault.resolve()


def _safe_inside(vault: Path, candidate: Path) -> Path | None:
    """Caminho resolvido se estiver dentro do cofre; None se tentar sair dele."""
    try:
        resolved = candidate.resolve()
        resolved.relative_to(vault)
    except (ValueError, OSError):
        return None
    return resolved


def _is_ignored(vault: Path, path: Path) -> bool:
    rel = path.relative_to(vault)
    return any(part in IGNORED_DIRS for part in rel.parts[:-1])


def _clean_name(name: str, fallback: str = "Nota") -> str:
    cleaned = _ILLEGAL_NAME_CHARS.sub(" ", name)
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" .")[:100].strip(" .")
    if not cleaned or cleaned.lower() in _RESERVED_NAMES:
        return fallback
    return cleaned


def _clean_folder(folder: str) -> list[str]:
    parts = []
    for raw in re.split(r"[\\/]+", folder or ""):
        if raw.strip() in {"", ".", ".."}:
            continue
        part = _clean_name(raw, fallback="")
        if part and part not in IGNORED_DIRS:
            parts.append(part)
    return parts


def _write_atomic(target: Path, text: str) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=target.parent, prefix=".tmp-", suffix=".md")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as fh:
            fh.write(text)
        os.replace(tmp_name, target)
    except BaseException:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def _no_vault(action: str) -> dict[str, Any]:
    return _tool_result(False, action, _NO_VAULT_MSG)


# --- Handlers ---


def _iter_notes(vault: Path):
    for root, dirs, files in os.walk(vault):
        dirs[:] = [d for d in dirs if d not in IGNORED_DIRS]
        for name in files:
            if name.lower().endswith(".md"):
                yield Path(root) / name


def _snippet(text: str, words: list[str]) -> str:
    for line in text.splitlines():
        norm = services.normalize_text(line)
        if norm and any(w in norm for w in words):
            line = line.strip()
            return line if len(line) <= 200 else line[:197] + "..."
    return ""


def _h_search(settings: Settings, args: ObsidianSearchInput) -> dict[str, Any]:
    vault = resolve_vault(settings)
    if vault is None:
        return _no_vault("obsidian_search")
    words = services.normalize_text(args.query).split()
    if not words:
        return _tool_result(False, "obsidian_search", "Consulta vazia.")
    hits: list[tuple[int, str, dict[str, str]]] = []
    for path in _iter_notes(vault):
        rel = path.relative_to(vault).as_posix()
        title = path.stem
        norm_name = services.normalize_text(title)
        try:
            if path.stat().st_size > MAX_SCAN_BYTES:
                text = ""
            else:
                text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        haystack = f"{norm_name} {services.normalize_text(text)}"
        if not all(w in haystack for w in words):
            continue
        score = sum(2 for w in words if w in norm_name)
        hits.append((-score, rel.lower(), {"path": rel, "title": title, "snippet": _snippet(text, words)}))
    hits.sort(key=lambda h: (h[0], h[1]))
    results = [h[2] for h in hits[: args.limit]]
    return _tool_result(
        True,
        "obsidian_search",
        f"{len(hits)} nota(s) encontrada(s) no Obsidian",
        {"results": results, "total": len(hits)},
    )


def _h_read(settings: Settings, args: ObsidianReadInput) -> dict[str, Any]:
    vault = resolve_vault(settings)
    if vault is None:
        return _no_vault("obsidian_read")
    if not args.path.lower().endswith(".md"):
        return _tool_result(False, "obsidian_read", "Só é possível ler notas .md.")
    target = _safe_inside(vault, vault / args.path)
    if target is None:
        return _tool_result(False, "obsidian_read", "Caminho fora do cofre recusado.")
    if _is_ignored(vault, target):
        return _tool_result(False, "obsidian_read", "Esta pasta do cofre não é acessível.")
    if not target.is_file():
        return _tool_result(False, "obsidian_read", f"Nota não encontrada: {args.path}")
    text = target.read_text(encoding="utf-8", errors="replace")
    truncated = len(text) > MAX_READ_CHARS
    rel = target.relative_to(vault).as_posix()
    return _tool_result(
        True,
        "obsidian_read",
        f"Nota lida: {rel}" + (" (truncada)" if truncated else ""),
        {"path": rel, "content": text[:MAX_READ_CHARS], "truncated": truncated},
    )


def _h_create(settings: Settings, args: ObsidianCreateInput) -> dict[str, Any]:
    vault = resolve_vault(settings)
    if vault is None:
        return _no_vault("obsidian_create_note")
    folder = vault.joinpath(*_clean_folder(args.folder))
    if _safe_inside(vault, folder) is None:
        return _tool_result(False, "obsidian_create_note", "Pasta fora do cofre recusada.")
    base = _clean_name(args.title)
    target = folder / f"{base}.md"
    n = 2
    while target.exists():
        target = folder / f"{base} {n}.md"
        n += 1
    _write_atomic(target, args.content)
    rel = target.relative_to(vault).as_posix()
    return _tool_result(
        True, "obsidian_create_note", f"Nota criada no Obsidian: {rel}", {"path": rel}
    )


_MOMENT_TOKEN = re.compile(r"\[([^\]]*)\]|YYYY|YY|MM|M|DD|D")


def moment_to_strftime(fmt: str, when: datetime) -> str:
    """Formata `when` com o subconjunto básico do moment.js (YYYY, YY, MM, M, DD, D, [texto])."""

    def repl(m: re.Match[str]) -> str:
        token = m.group(0)
        if m.group(1) is not None:
            return m.group(1)
        return {
            "YYYY": f"{when.year:04d}",
            "YY": f"{when.year % 100:02d}",
            "MM": f"{when.month:02d}",
            "M": str(when.month),
            "DD": f"{when.day:02d}",
            "D": str(when.day),
        }[token]

    return _MOMENT_TOKEN.sub(repl, fmt)


def _daily_config(vault: Path) -> tuple[str, str]:
    folder, fmt = "", "YYYY-MM-DD"
    try:
        data = json.loads((vault / ".obsidian" / "daily-notes.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return folder, fmt
    if isinstance(data, dict):
        folder = str(data.get("folder") or "").strip()
        fmt = str(data.get("format") or "").strip() or fmt
    return folder, fmt


def _h_daily(settings: Settings, args: ObsidianDailyInput) -> dict[str, Any]:
    vault = resolve_vault(settings)
    if vault is None:
        return _no_vault("obsidian_append_daily")
    now = services.now_sp(settings.tzinfo)
    folder, fmt = _daily_config(vault)
    rel_name = moment_to_strftime(fmt, now)
    parts = _clean_folder(folder) + [
        _clean_name(p, fallback="") for p in re.split(r"[\\/]+", rel_name) if p.strip(" .")
    ]
    parts = [p for p in parts if p]
    if not parts:
        return _tool_result(False, "obsidian_append_daily", "Formato da nota diária inválido.")
    target = _safe_inside(vault, vault.joinpath(*parts[:-1], f"{parts[-1]}.md"))
    if target is None:
        return _tool_result(False, "obsidian_append_daily", "Caminho fora do cofre recusado.")
    text = " ".join(args.text.split())
    line = f"- {now:%H:%M} {text}\n"
    created = not target.exists()
    if created:
        new_text = line
    else:
        existing = target.read_text(encoding="utf-8", errors="replace")
        sep = "" if not existing or existing.endswith("\n") else "\n"
        new_text = existing + sep + line
    _write_atomic(target, new_text)
    rel = target.relative_to(vault).as_posix()
    return _tool_result(
        True,
        "obsidian_append_daily",
        f"Anotado na nota diária ({rel})" + (" - nota criada" if created else ""),
        {"path": rel, "created": created},
    )


TOOLS: list[ToolSpec] = [
    ToolSpec(
        name="obsidian_search",
        description=(
            "Busca notas do cofre do Obsidian por nome e conteúdo (sem acento/maiúsculas). "
            "Devolve caminho, título e trecho."
        ),
        input_model=ObsidianSearchInput,
        handler=_h_search,
    ),
    ToolSpec(
        name="obsidian_read",
        description="Lê uma nota .md do cofre do Obsidian pelo caminho relativo (até ~8000 caracteres).",
        input_model=ObsidianReadInput,
        handler=_h_read,
    ),
    ToolSpec(
        name="obsidian_create_note",
        description=(
            "Cria uma nota NOVA no cofre do Obsidian (pasta padrão 'Assistente'); "
            "nunca sobrescreve uma nota existente."
        ),
        input_model=ObsidianCreateInput,
        handler=_h_create,
    ),
    ToolSpec(
        name="obsidian_append_daily",
        description="Acrescenta uma linha com a hora à nota diária de hoje do Obsidian (cria se não existir).",
        input_model=ObsidianDailyInput,
        handler=_h_daily,
    ),
]
