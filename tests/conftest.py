"""Fixtures compartilhadas de teste com banco SQLite isolado e FakeLLMProvider."""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

# Antes de qualquer import de app: personas fictícias da fixture, nunca o arquivo
# local do desenvolvedor (app.personas carrega o arquivo na importação)
FIXTURE_PERSONAS = ROOT_DIR / "tests" / "fixtures" / "personas.toml"
os.environ["PERSONAS_FILE"] = str(FIXTURE_PERSONAS)

from app.config import Settings
from app.llm.fake import FakeLLMProvider
from app.main import create_app


@pytest.fixture()
def test_settings(tmp_path: Path) -> Settings:
    return Settings(
        gemini_api_key="",
        gemini_model="gemini-2.5-flash",
        app_pin="123456",
        host="127.0.0.1",
        port=8000,
        timezone="America/Sao_Paulo",
        db_path=tmp_path / "test_assistant.db",
        require_auth_local=False,
        session_secret="test-session-secret-fixed",
    )


@pytest.fixture()
def client(test_settings: Settings) -> TestClient:
    app = create_app(settings=test_settings, llm_provider=FakeLLMProvider())
    with TestClient(app) as c:
        yield c
