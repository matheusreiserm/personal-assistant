"""Roteador por regras: escolhe o agente de cada turno sem chamar o modelo.

Ordem: (1) prefixo explícito ("/id texto", "@id texto" ou "id: texto") de um agente
registrado; (2) primeira regra de ROUTE_RULES de agente registrado que casar no texto
normalizado (minúsculas, sem acento); (3) agente padrão.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass

from app import services
from app.agents.specs import AGENTS, DEFAULT_AGENT_ID, AgentSpec

DEFAULT_REASON = "padrão"
PREFIX_REASON = "prefixo explícito"


@dataclass(frozen=True, slots=True)
class RouteDecision:
    """Agente escolhido, motivo (gravado em agent_runs.route_reason) e texto para o modelo."""

    agent_id: str
    reason: str
    text: str


@dataclass(frozen=True, slots=True)
class RouteRule:
    """Regra de roteamento: `pattern` é buscado no texto já normalizado (sem acentos)."""

    agent_id: str
    pattern: re.Pattern[str]
    reason: str


# Regras avaliadas em ordem; a primeira que casar (de agente registrado) vence
ROUTE_RULES: list[RouteRule] = []

_SLASH_AT_RE = re.compile(r"^[/@](?P<id>[A-Za-z0-9_]{1,40})(?:[\s,:]+(?P<rest>.*))?$", re.DOTALL)
_COLON_RE = re.compile(r"^(?P<id>[A-Za-z0-9_]{1,40})\s*:\s*(?P<rest>.*)$", re.DOTALL)


def _explicit_prefix(text: str, agents: Mapping[str, AgentSpec]) -> RouteDecision | None:
    stripped = text.strip()
    for regex in (_SLASH_AT_RE, _COLON_RE):
        match = regex.match(stripped)
        if not match:
            continue
        agent_id = match.group("id").lower()
        rest = (match.group("rest") or "").strip()
        # Só o prefixo, sem pedido: segue para as regras com o texto inteiro
        if agent_id in agents and rest:
            return RouteDecision(agent_id, PREFIX_REASON, rest)
    return None


def route(text: str, agents: Mapping[str, AgentSpec] | None = None) -> RouteDecision:
    """Decide o agente do turno; regras de agentes não registrados são ignoradas."""
    table = AGENTS if agents is None else agents
    explicit = _explicit_prefix(text, table)
    if explicit is not None:
        return explicit
    norm = services.normalize_text(text)
    for rule in ROUTE_RULES:
        if rule.agent_id in table and rule.pattern.search(norm):
            return RouteDecision(rule.agent_id, rule.reason, text)
    return RouteDecision(DEFAULT_AGENT_ID, DEFAULT_REASON, text)
