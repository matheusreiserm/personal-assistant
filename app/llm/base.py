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


@dataclass(slots=True)
class ChatTurnResult:
    """Resultado de um turno de chat."""

    reply: str
    configured: bool = True
    actions: list[ToolActionRecord] = field(default_factory=list)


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
    ) -> ChatTurnResult:
        """Processa a mensagem do usuário executando tools tipadas quando necessário."""
