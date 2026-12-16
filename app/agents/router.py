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


# Pedidos domésticos claros ficam no agente padrão (que tem todas as tools) mesmo quando
# citam palavras do "vida" ("me lembra às 15h de fazer um pomodoro", "cria tarefa: revisar
# a rotina"): cada regra do "vida" só casa se este trecho não aparecer no texto.
_HOUSEHOLD_GUARD = (
    r"\blista de compras\b|\bme lembr[ae]\b|\blembrete|"
    r"\b(?:cria|crie|adiciona|adicione|coloca|nova)\s+(?:uma\s+)?tarefa\b|"
    r"\b(?:geladeira|freezer|armario|despensa|estoque)\b"
)

_DURATION = r"\d+(?:[.,]\d+)?\s*(?:min|mins|minutos?|h|hs|horas?)\b"
# registra/registre, anota/anote, loga/logue, marca/marque (não "logo", "março"...)
_LOG_VERB = r"\b(?:registr[ae]r?|anot[ae]r?|log(?:a|ue|ar)|marc(?:a|ar)|marque)\b"


def _vida(pattern: str, reason: str) -> RouteRule:
    return RouteRule(
        "vida", re.compile(rf"^(?!.*(?:{_HOUSEHOLD_GUARD})).*?(?:{pattern})"), reason
    )


# Regras avaliadas em ordem; a primeira que casar (de agente registrado) vence
ROUTE_RULES: list[RouteRule] = [
    # "registra 30 min de foco em leitura", "anota 2 horas de estudo", "loga 45min de inglês";
    # "às 14h"/"até 15h" não contam como duração ("anota que a reunião é às 14h")
    _vida(
        rf"{_LOG_VERB}.*?(?<!\bas )(?<!\bate )\b{_DURATION}(?:\s+(?:de|em)\b|\s*[.!]*$)",
        "registro de vida",
    ),
    # "registra hábito meditação", "registra que fiz academia"
    _vida(
        rf"{_LOG_VERB}\s+(?:o\s+|um\s+)?habitos?\b|"
        rf"{_LOG_VERB}\s+que\s+(?:eu\s+)?(?:fiz|treinei|meditei|corri|estudei|"
        r"li|pratiquei|caminhei|dormi)\b",
        "registro de vida",
    ),
    # "como foi minha semana", "balanço do dia", "resumo do mês"
    _vida(
        r"\bcomo (?:foi|esta|anda|tem sido|vai) (?:a |o )?(?:minha |meu |essa |esta |esse |este )?"
        r"(?:semana|mes|dia|ano|rotina|produtividade|foco)\b|"
        r"\b(?:balanco|retrospectiva)\b|"
        r"\b(?:resumo|relatorio)\b.*\b(?:semana|semanal|mes|mensal)\b",
        "balanço do período",
    ),
    _vida(r"\bo que (?:eu )?(?:fiz|realizei|produzi)\b", "o que fiz"),
    _vida(
        r"\b(?:produtiv\w*|improdutiv\w*|procrastin\w*|rotina|habitos?|pomodoros?|foco|focad[oa]|"
        r"focar|concentra\w*|desconcentr\w*)\b",
        "produtividade e hábitos",
    ),
    _vida(
        r"\b(?:estatisticas?|tendencias?|padroes|(?:meu|qual|algum|que) padrao)\b",
        "estatísticas",
    ),
    _vida(
        r"\b(?:paro ou continuo|continuo ou paro|(?:estou|to|tou|ando) (?:muito )?cansad[oa]|"
        r"(?:fazer|faco|dar|tirar) uma pausa|preciso de uma pausa|hora de parar)\b",
        "decisão na hora",
    ),
    _vida(
        r"\bultim[oa]s?\s+(?:\d+\s+|dois\s+|duas\s+|tres\s+|quatro\s+|cinco\s+|seis\s+|sete\s+|"
        r"quinze\s+|trinta\s+)?(?:dias|semanas?|mes|meses)\b",
        "período recente",
    ),
    # Regras pessoais: o agente "vida" as guarda com save_memory em tópico "regra..."
    _vida(r"\bregra pessoal\b|\bpausa ideal\b|\bminha meta (?:de|diaria|semanal)\b", "regra pessoal"),
]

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
