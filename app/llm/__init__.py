"""Camada desacoplada de provedores de LLM."""

from app.llm.base import ChatTurnResult, LLMProvider, ToolActionRecord, TurnContext
from app.llm.fake import FakeLLMProvider
from app.llm.gemini import GeminiProvider
from app.llm.ollama import OllamaProvider

__all__ = [
    "ChatTurnResult",
    "LLMProvider",
    "ToolActionRecord",
    "TurnContext",
    "FakeLLMProvider",
    "GeminiProvider",
    "OllamaProvider",
]
