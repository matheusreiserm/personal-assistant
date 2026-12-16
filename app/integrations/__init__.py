"""Integrações externas (Obsidian, Google, Spotify, Waze...).

Cada módulo deste pacote expõe `TOOLS: list[ToolSpec]`; elas são descobertas aqui e
entram no registro de tools (o agente "geral" recebe todas). Uma integração sem
credenciais continua registrada: a tool responde ok=False explicando o que configurar.
Módulos começados por "_" são auxiliares e não são varridos.
"""

from __future__ import annotations

import importlib
import pkgutil
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from app.tools import ToolSpec


def integration_tools() -> list[ToolSpec]:
    """Tools de todos os módulos de integração, em ordem alfabética de módulo."""
    found: list[ToolSpec] = []
    for info in sorted(pkgutil.iter_modules(__path__), key=lambda m: m.name):
        if info.name.startswith("_"):
            continue
        module = importlib.import_module(f"{__name__}.{info.name}")
        found.extend(getattr(module, "TOOLS", []))
    return found
