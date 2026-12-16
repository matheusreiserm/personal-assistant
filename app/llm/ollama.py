"""Provedor local via Ollama (API nativa /api/chat com tools), sem chave e sem nuvem."""

from __future__ import annotations

import json
import logging
import re
import time
from typing import Any

import httpx

from app.agents.specs import base_rules
from app.config import Settings
from app.llm.base import ChatTurnResult, LLMProvider, ToolActionRecord, TurnContext
from app.tools import ToolExecutor, ToolSpec

logger = logging.getLogger("assistant.llm")

MAX_TOOL_ROUNDS = 5
# Verificação de disponibilidade: curta, e com cache para não pesar nas rotas de status
PROBE_TIMEOUT_S = 1.5
PROBE_TTL_OK_S = 30.0
PROBE_TTL_FAIL_S = 5.0
# Modelo local pode demorar para carregar na primeira resposta
CHAT_TIMEOUT = httpx.Timeout(180.0, connect=5.0)

_THINK_RE = re.compile(r"<think>.*?</think>", re.DOTALL)


def _spec_to_tool(spec: ToolSpec) -> dict[str, Any]:
    """Mesmo JSON Schema que o Gemini recebe, no envelope de função do Ollama."""
    schema = spec.input_model.model_json_schema()
    schema.pop("title", None)
    return {
        "type": "function",
        "function": {"name": spec.name, "description": spec.description, "parameters": schema},
    }


def _parse_arguments(raw: Any) -> dict[str, Any]:
    """Argumentos do tool_call: objeto (normal) ou string JSON (alguns modelos)."""
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except ValueError:
            return {}
    return dict(raw) if isinstance(raw, dict) else {}


class OllamaProvider(LLMProvider):
    """Conversa com um modelo local do Ollama usando tool calling manual."""

    def __init__(self, settings: Settings, *, transport: httpx.BaseTransport | None = None):
        self.settings = settings
        self._transport = transport  # só para testes (httpx.MockTransport)
        self._probe_at = 0.0
        self._probe_ok = False

    def _client(self, timeout: httpx.Timeout | float) -> httpx.Client:
        return httpx.Client(
            base_url=self.settings.ollama_base_url, timeout=timeout, transport=self._transport
        )

    def is_configured(self) -> bool:
        """True se o servidor Ollama responde em /api/tags (resultado em cache curto)."""
        ttl = PROBE_TTL_OK_S if self._probe_ok else PROBE_TTL_FAIL_S
        if self._probe_at and time.monotonic() - self._probe_at < ttl:
            return self._probe_ok
        try:
            with self._client(PROBE_TIMEOUT_S) as client:
                self._probe_ok = client.get("/api/tags").is_success
        except httpx.HTTPError:
            self._probe_ok = False
        self._probe_at = time.monotonic()
        return self._probe_ok

    def respond(
        self,
        user_message: str,
        history: list[dict[str, Any]],
        executor: ToolExecutor,
        *,
        context: TurnContext | None = None,
    ) -> ChatTurnResult:
        if not self.is_configured():
            return ChatTurnResult(
                configured=False,
                reply=(
                    f"Não consegui falar com o Ollama em {self.settings.ollama_base_url}.\n\n"
                    "Instale o Ollama (ollama.com), deixe-o aberto e baixe um modelo, por exemplo "
                    f"`ollama pull {self.settings.ollama_model}`. Enquanto isso, as abas rápidas "
                    "continuam funcionando normalmente."
                ),
            )

        ctx = context or TurnContext()
        # Nomes de modelo do Gemini (ex.: GEMINI_DEEP_MODEL) não existem no Ollama
        requested = (ctx.model or "").strip()
        model = requested if requested and not requested.lower().startswith("gemini") else ""
        model = model or self.settings.ollama_model

        messages: list[dict[str, Any]] = [
            {"role": "system", "content": ctx.system_instruction or base_rules(self.settings)}
        ]

        def _append(role: str, text: str) -> None:
            # Mensagens seguidas do mesmo papel viram uma só, como no Gemini
            if len(messages) > 1 and messages[-1]["role"] == role and "tool_calls" not in messages[-1]:
                messages[-1]["content"] += "\n" + text
            else:
                messages.append({"role": role, "content": text})

        for msg in history[-self.settings.chat_history_limit :]:
            text = (msg.get("content") or "").strip()
            if text:
                _append("user" if msg.get("role") == "user" else "assistant", text)
        _append("user", user_message)

        tools = [_spec_to_tool(spec) for spec in executor.list_specs()]
        actions: list[ToolActionRecord] = []
        rounds = 0

        try:
            with self._client(CHAT_TIMEOUT) as client:
                for _ in range(MAX_TOOL_ROUNDS):
                    payload = {
                        "model": model,
                        "messages": messages,
                        "tools": tools,
                        "stream": False,
                        "options": {"num_ctx": self.settings.ollama_num_ctx, "temperature": 0.2},
                    }
                    response = client.post("/api/chat", json=payload)
                    if response.status_code == 404:
                        return ChatTurnResult(
                            reply=(
                                f"O modelo `{model}` não está instalado no Ollama. "
                                f"Rode `ollama pull {model}` e tente de novo."
                            ),
                            actions=actions,
                            model_used=model,
                            error=f"modelo não encontrado: {model}",
                            rounds=rounds,
                        )
                    response.raise_for_status()
                    rounds += 1
                    message = (response.json() or {}).get("message") or {}
                    tool_calls = message.get("tool_calls") or []
                    content = _THINK_RE.sub("", message.get("content") or "").strip()

                    if not tool_calls:
                        reply_text = content
                        if not reply_text and actions:
                            reply_text = "\n".join(f"• {a.summary}" for a in actions)
                        return ChatTurnResult(
                            reply=reply_text or "Ação concluída.",
                            actions=actions,
                            model_used=model,
                            rounds=rounds,
                        )

                    messages.append(
                        {"role": "assistant", "content": content, "tool_calls": tool_calls}
                    )
                    for call in tool_calls:
                        function = call.get("function") or {}
                        call_name = str(function.get("name") or "")
                        outcome = executor.execute(
                            call_name, _parse_arguments(function.get("arguments"))
                        )
                        actions.append(
                            ToolActionRecord(
                                tool=call_name,
                                ok=bool(outcome.get("ok")),
                                summary=str(outcome.get("summary", "")),
                                data=dict(outcome.get("data") or {}),
                                requires_confirmation=bool(outcome.get("requires_confirmation")),
                            )
                        )
                        messages.append(
                            {
                                "role": "tool",
                                "tool_name": call_name,
                                "content": json.dumps(outcome, ensure_ascii=False, default=str),
                            }
                        )

            summary_lines = "\n".join(f"• {a.summary}" for a in actions)
            return ChatTurnResult(
                reply=summary_lines or "Concluí as operações solicitadas.",
                actions=actions,
                model_used=model,
                rounds=rounds,
            )
        except (httpx.HTTPError, ValueError) as exc:
            # Falha de rede/HTTP/JSON: marca o servidor como fora do ar por um instante
            self._probe_ok = False
            self._probe_at = time.monotonic()
            detail = f"{type(exc).__name__}: {exc}"[:300]
            logger.warning("falha ao consultar o Ollama: %s", detail)
            return ChatTurnResult(
                reply=(
                    "Não consegui consultar o modelo local agora (o Ollama está aberto e com o "
                    f"modelo `{model}` baixado?). Detalhe técnico: {detail[:180]}"
                ),
                actions=actions,
                model_used=model,
                error=detail,
                rounds=rounds,
            )
