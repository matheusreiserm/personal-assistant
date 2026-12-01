"""Contrato abstrato para provedores de linguagem natural."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any

from app.tools import ToolExecutor


@dataclass(slots=True)
class ToolActionRecord:
    """Registro estruturado de uma ação executada no banco via tool."""

    tool: str
    ok: bool
    summary: str
    data: dict[str, Any] = field(default_factory=dict)
    requires_confirmation: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "tool": self.tool,
            "ok": self.ok,
            "summary": self.summary,
            "data": self.data,
            "requires_confirmation": self.requires_confirmation,
        }


@dataclass(frozen=True, slots=True)
class TurnContext:
    """Parâmetros do turno decididos fora do provedor (agente, persona, nível de modelo).

    Campos None mantêm o padrão do provedor.
    """

    system_instruction: str | None = None
    model: str | None = None


@dataclass(slots=True)
class ChatTurnResult:
    """Resultado de um turno de chat."""

    reply: str
    configured: bool = True
    actions: list[ToolActionRecord] = field(default_factory=list)
    model_used: str = ""
    error: str = ""
    rounds: int = 0


class LLMProvider(ABC):
    """Interface desacoplada para plugar Gemini, Ollama ou provedores de teste."""

    @abstractmethod
    def is_configured(self) -> bool:
        """Retorna True se o provedor está pronto para responder."""

    @abstractmethod
    def respond(
        self,
        user_message: str,
        history: list[dict[str, Any]],
        executor: ToolExecutor,
        *,
        context: TurnContext | None = None,
    ) -> ChatTurnResult:
        """Processa a mensagem do usuário executando tools tipadas quando necessário.

        As tools disponíveis ao modelo são exatamente as do `executor` recebido.
        """
