"""Integração local com o Waze: monta um link de navegação (sem credenciais)."""

from __future__ import annotations

import sqlite3
from typing import Any
from urllib.parse import quote

from pydantic import BaseModel, Field

from app import services
from app.config import Settings
from app.tools import ToolSpec, _tool_result


class WazeNavigateInput(BaseModel):
    destination: str = Field(min_length=1, max_length=300)


def _saved_address(settings: Settings, alias: str) -> str | None:
    """Fato da memória com tópico "endereço <apelido>" (comparação sem acento), se houver."""
    wanted = f"endereco {services.normalize_text(alias)}"
    try:
        memories = services.list_memories(settings.db_path)  # mais recentes primeiro
    except sqlite3.Error:
        return None
    for mem in memories:
        if services.normalize_text(str(mem.get("topic", ""))) == wanted:
            fact = str(mem.get("fact", "")).strip()
            if fact:
                return fact
    return None


def _h_navigate(settings: Settings, args: WazeNavigateInput) -> dict[str, Any]:
    destination = " ".join(args.destination.split())
    if not destination:
        return _tool_result(False, "waze_navigate", "Informe o destino.")
    address = destination
    if len(destination.split()) <= 3:  # só apelidos curtos ("casa", "trabalho", "casa da mãe")
        address = _saved_address(settings, destination) or destination
    url = f"https://waze.com/ul?q={quote(address, safe='')}&navigate=yes"
    return _tool_result(
        True,
        "waze_navigate",
        f"Abrir no Waze: {url}",
        {"url": url, "destination": address},
    )


TOOLS: list[ToolSpec] = [
    ToolSpec(
        name="waze_navigate",
        description=(
            "Gera o link para navegar no Waze até um destino (endereço ou apelido como "
            "'casa'/'trabalho', usando o endereço salvo na memória)."
        ),
        input_model=WazeNavigateInput,
        handler=_h_navigate,
    ),
]
