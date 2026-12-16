"""Testes do GeminiProvider com TurnContext, usando um cliente falso (sem rede)."""

from __future__ import annotations

from collections.abc import Callable
from types import SimpleNamespace
from typing import Any

import pytest
from google.genai import types

from app import services
from app.config import Settings
from app.db import init_db
from app.llm import gemini as gemini_module
from app.llm.base import TurnContext
from app.llm.gemini import GeminiProvider
from app.tools import ToolExecutor, build_default_registry

API_KEY = "chave-secreta-de-teste"
Script = Callable[[str, int], Any]


class _FakeModels:
    def __init__(self, script: Script) -> None:
        self.calls: list[dict[str, Any]] = []
        self._script = script

    def generate_content(self, *, model: str, contents: list[Any], config: Any) -> Any:
        self.calls.append({"model": model, "config": config, "contents": list(contents)})
        return self._script(model, len(self.calls))


class _FakeClient:
    def __init__(self, script: Script) -> None:
        self.models = _FakeModels(script)


def _text(text: str) -> SimpleNamespace:
    return SimpleNamespace(function_calls=None, text=text, candidates=[])


def _call(name: str, args: dict[str, Any]) -> SimpleNamespace:
    content = types.Content(role="model", parts=[types.Part.from_function_call(name=name, args=args)])
    return SimpleNamespace(
        function_calls=[SimpleNamespace(name=name, args=args)],
        text=None,
        candidates=[SimpleNamespace(content=content)],
    )


@pytest.fixture()
def settings(test_settings: Settings, monkeypatch: pytest.MonkeyPatch) -> Settings:
    test_settings.gemini_api_key = API_KEY
    test_settings.gemini_fallback_models = ("modelo-reserva-a", "modelo-reserva-b")
    init_db(test_settings.db_path)
    monkeypatch.setattr(gemini_module.time, "sleep", lambda _s: None)
    return test_settings


def _provider(settings: Settings, script: Script) -> tuple[GeminiProvider, _FakeModels]:
    provider = GeminiProvider(settings)
    client = _FakeClient(script)
    provider._client = client  # type: ignore[assignment]
    return provider, client.models


def test_context_sets_system_instruction_and_model(settings: Settings) -> None:
    provider, models = _provider(settings, lambda _m, _n: _text("Pronto."))

    result = provider.respond(
        "oi",
        [],
        ToolExecutor(settings),
        context=TurnContext(system_instruction="REGRAS DO AGENTE", model="modelo-profundo"),
    )

    assert models.calls[0]["model"] == "modelo-profundo"
    assert models.calls[0]["config"].system_instruction == "REGRAS DO AGENTE"
    assert result.reply == "Pronto."
    assert (result.model_used, result.rounds, result.error) == ("modelo-profundo", 1, "")


def test_without_context_keeps_default_prompt_and_model(settings: Settings) -> None:
    provider, models = _provider(settings, lambda _m, _n: _text("Oi!"))

    result = provider.respond("oi", [], ToolExecutor(settings))

    instruction = models.calls[0]["config"].system_instruction
    assert models.calls[0]["model"] == settings.gemini_model
    assert "assistente pessoal doméstico" in instruction
    assert settings.timezone in instruction
    assert services.ACTION_LOG_PREFIX in instruction  # regra de não ecoar o [registro]
    assert result.model_used == settings.gemini_model


def test_consecutive_same_role_messages_are_merged(settings: Settings) -> None:
    provider, models = _provider(settings, lambda _m, _n: _text("ok"))
    history = [
        {"role": "user", "content": "adiciona arroz"},
        {"role": "user", "content": "tenta de novo"},  # a resposta com erro foi omitida
        {"role": "assistant", "content": "Feito."},
    ]

    provider.respond("e feijão?", history, ToolExecutor(settings))

    contents = models.calls[0]["contents"]
    assert [c.role for c in contents] == ["user", "model", "user"]
    assert [p.text for p in contents[0].parts] == ["adiciona arroz", "tenta de novo"]
    assert [p.text for p in contents[2].parts] == ["e feijão?"]


def test_declared_tools_are_exactly_the_executor_registry(settings: Settings) -> None:
    full = build_default_registry()
    subset = {name: full[name] for name in ("add_shopping_items", "list_shopping_items")}

    def script(_model: str, n: int) -> Any:
        if n == 1:
            return _call("add_shopping_items", {"items": ["café"]})
        if n == 2:
            return _call("clear_shopping_list", {"confirmed": True})
        return _text("Café anotado.")

    provider, models = _provider(settings, script)
    result = provider.respond("põe café", [], ToolExecutor(settings, registry=subset))

    declared = [d.name for d in models.calls[0]["config"].tools[0].function_declarations]
    assert sorted(declared) == ["add_shopping_items", "list_shopping_items"]
    assert [(a.tool, a.ok) for a in result.actions] == [
        ("add_shopping_items", True),
        ("clear_shopping_list", False),
    ]
    assert "não permitida" in result.actions[1].summary
    assert [i["name_norm"] for i in services.list_shopping_items(settings.db_path)] == ["cafe"]
    assert result.rounds == 3


def test_fallback_reports_model_that_answered(settings: Settings) -> None:
    def script(model: str, _n: int) -> Any:
        if model == "modelo-profundo":
            raise RuntimeError("503 UNAVAILABLE")
        return _text("Respondi pelo reserva.")

    provider, models = _provider(settings, script)
    result = provider.respond(
        "oi", [], ToolExecutor(settings), context=TurnContext(model="modelo-profundo")
    )

    assert [c["model"] for c in models.calls] == [
        "modelo-profundo",
        "modelo-profundo",
        "modelo-reserva-a",
    ]
    assert result.model_used == "modelo-reserva-a"
    assert result.error == ""


def test_error_is_reported_without_leaking_key(settings: Settings) -> None:
    def script(_model: str, _n: int) -> Any:
        raise RuntimeError(f"400 INVALID_ARGUMENT chave {API_KEY} recusada")

    provider, models = _provider(settings, script)
    result = provider.respond("oi", [], ToolExecutor(settings))

    assert len(models.calls) == 1  # erro não transitório: sem nova tentativa
    assert result.configured is True
    assert result.rounds == 0
    assert "***" in result.error
    assert API_KEY not in result.error
    assert API_KEY not in result.reply


def test_not_configured_does_not_call_client(settings: Settings) -> None:
    settings.gemini_api_key = ""
    provider, models = _provider(settings, lambda _m, _n: _text("não deveria"))

    result = provider.respond("oi", [], ToolExecutor(settings))

    assert result.configured is False
    assert models.calls == []
