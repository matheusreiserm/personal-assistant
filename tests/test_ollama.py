"""OllamaProvider com httpx.MockTransport (sem rede)."""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx
import pytest

from app.config import Settings
from app.db import init_db
from app.llm.base import TurnContext
from app.llm.ollama import OllamaProvider
from app.main import _select_default_provider
from app.tools import ToolExecutor


@pytest.fixture()
def settings(tmp_path: Path) -> Settings:
    db_path = tmp_path / "a.db"
    init_db(db_path)
    return Settings(db_path=db_path, ollama_model="qwen3:4b", ollama_num_ctx=4096)


def _provider(
    settings: Settings, chat: Callable[[dict[str, Any]], httpx.Response]
) -> tuple[OllamaProvider, list[dict[str, Any]], list[str]]:
    bodies: list[dict[str, Any]] = []
    paths: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        paths.append(request.url.path)
        if request.url.path == "/api/tags":
            return httpx.Response(200, json={"models": []})
        body = json.loads(request.content)
        bodies.append(body)
        return chat(body)

    return OllamaProvider(settings, transport=httpx.MockTransport(handler)), bodies, paths


def _msg(content: str = "", tool_calls: list[dict[str, Any]] | None = None) -> httpx.Response:
    message: dict[str, Any] = {"role": "assistant", "content": content}
    if tool_calls:
        message["tool_calls"] = tool_calls
    return httpx.Response(200, json={"message": message, "done": True})


def _call(name: str, arguments: Any) -> dict[str, Any]:
    return {"function": {"name": name, "arguments": arguments}}


def test_direct_reply(settings: Settings) -> None:
    provider, bodies, _ = _provider(settings, lambda _b: _msg("Olá!"))
    result = provider.respond(
        "oi",
        [{"role": "user", "content": "a"}, {"role": "user", "content": "b"},
         {"role": "assistant", "content": "c"}],
        ToolExecutor(settings),
    )
    assert result.reply == "Olá!" and result.rounds == 1 and not result.error
    assert result.model_used == "qwen3:4b"
    body = bodies[0]
    assert body["stream"] is False and body["options"]["num_ctx"] == 4096
    assert body["messages"][0]["role"] == "system"
    # papéis seguidos unidos: user(a+b) / assistant(c) / user(oi)
    assert [m["role"] for m in body["messages"][1:]] == ["user", "assistant", "user"]
    assert body["messages"][1]["content"] == "a\nb"
    tool = next(t for t in body["tools"] if t["function"]["name"] == "add_shopping_items")
    assert tool["type"] == "function" and tool["function"]["parameters"]["type"] == "object"
    assert "title" not in tool["function"]["parameters"]


def test_one_tool_round(settings: Settings) -> None:
    def chat(body: dict[str, Any]) -> httpx.Response:
        if body["messages"][-1]["role"] == "tool":
            return _msg("Pronto, anotei o leite.")
        return _msg(tool_calls=[_call("add_shopping_items", {"items": ["leite"]})])

    provider, bodies, _ = _provider(settings, chat)
    result = provider.respond("anota leite", [], ToolExecutor(settings))
    assert result.reply == "Pronto, anotei o leite." and result.rounds == 2
    assert [a.tool for a in result.actions] == ["add_shopping_items"] and result.actions[0].ok
    last = bodies[1]["messages"]
    assert last[-2]["tool_calls"] and last[-1]["tool_name"] == "add_shopping_items"
    assert "leite" in last[-1]["content"]


def test_arguments_as_json_string(settings: Settings) -> None:
    def chat(body: dict[str, Any]) -> httpx.Response:
        if body["messages"][-1]["role"] == "tool":
            return _msg("ok")
        return _msg(tool_calls=[_call("add_shopping_items", '{"items": ["pão"]}')])

    provider, _, _ = _provider(settings, chat)
    result = provider.respond("x", [], ToolExecutor(settings))
    assert result.actions[0].ok


def test_unknown_tool(settings: Settings) -> None:
    def chat(body: dict[str, Any]) -> httpx.Response:
        if body["messages"][-1]["role"] == "tool":
            return _msg("Não consegui.")
        return _msg(tool_calls=[_call("apagar_tudo", {})])

    provider, _, _ = _provider(settings, chat)
    result = provider.respond("x", [], ToolExecutor(settings))
    assert result.actions[0].ok is False and "desconhecida" in result.actions[0].summary
    assert result.reply == "Não consegui."


def test_round_limit(settings: Settings) -> None:
    provider, bodies, _ = _provider(
        settings, lambda _b: _msg(tool_calls=[_call("list_shopping_items", {})])
    )
    result = provider.respond("x", [], ToolExecutor(settings))
    assert result.rounds == 5 and len(bodies) == 5 and len(result.actions) == 5
    assert result.reply.startswith("•")


def test_connection_error(settings: Settings) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/tags":
            return httpx.Response(200, json={})
        raise httpx.ConnectError("recusado", request=request)

    provider = OllamaProvider(settings, transport=httpx.MockTransport(handler))
    result = provider.respond("oi", [], ToolExecutor(settings))
    assert result.error and "ConnectError" in result.error
    assert "Ollama" in result.reply and result.configured


def test_server_down_is_not_configured(settings: Settings) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("recusado", request=request)

    provider = OllamaProvider(settings, transport=httpx.MockTransport(handler))
    assert provider.is_configured() is False
    result = provider.respond("oi", [], ToolExecutor(settings))
    assert result.configured is False and "ollama pull" in result.reply


def test_model_missing(settings: Settings) -> None:
    provider, _, _ = _provider(settings, lambda _b: httpx.Response(404, json={"error": "x"}))
    result = provider.respond("oi", [], ToolExecutor(settings))
    assert "ollama pull qwen3:4b" in result.reply and result.error


def test_context_model_and_system(settings: Settings) -> None:
    provider, bodies, _ = _provider(settings, lambda _b: _msg("ok"))
    ctx = TurnContext(system_instruction="Seja breve.", model="llama3.2:3b")
    result = provider.respond("oi", [], ToolExecutor(settings), context=ctx)
    assert bodies[0]["model"] == "llama3.2:3b" == result.model_used
    assert bodies[0]["messages"][0] == {"role": "system", "content": "Seja breve."}


def test_gemini_model_name_ignored(settings: Settings) -> None:
    provider, bodies, _ = _provider(settings, lambda _b: _msg("ok"))
    provider.respond("oi", [], ToolExecutor(settings), context=TurnContext(model="gemini-3.8-flash"))
    assert bodies[0]["model"] == "qwen3:4b"


def test_think_block_stripped(settings: Settings) -> None:
    provider, _, _ = _provider(settings, lambda _b: _msg("<think>hmm</think>Resposta."))
    assert provider.respond("oi", [], ToolExecutor(settings)).reply == "Resposta."


def test_is_configured_cached(settings: Settings) -> None:
    provider, _, paths = _provider(settings, lambda _b: _msg("ok"))
    assert provider.is_configured() and provider.is_configured()
    assert paths == ["/api/tags"]


def test_select_provider_ollama(monkeypatch: pytest.MonkeyPatch, settings: Settings) -> None:
    monkeypatch.setenv("ASSISTANT_LLM_PROVIDER", "ollama")
    assert isinstance(_select_default_provider(settings), OllamaProvider)
