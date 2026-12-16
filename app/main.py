"""Factory da aplicação FastAPI servindo API REST e PWA estática em uma porta."""

from __future__ import annotations

import asyncio
import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from app import telemetry, watchdog
from app.agents.specs import validate_agents
from app.auth import RateLimiter
from app.config import BASE_DIR, Settings
from app.db import init_db
from app.llm import FakeLLMProvider, GeminiProvider, LLMProvider, OllamaProvider
from app.routes.api import router as api_router
from app.routes.reader import router as reader_router
from app.tools import ToolExecutor

STATIC_DIR = BASE_DIR / "static"


def _select_default_provider(settings: Settings) -> LLMProvider:
    provider = os.getenv("ASSISTANT_LLM_PROVIDER", "").strip().lower()
    if provider == "fake":
        return FakeLLMProvider()
    if provider == "ollama":
        return OllamaProvider(settings)
    return GeminiProvider(settings)


def create_app(
    settings: Settings | None = None,
    llm_provider: LLMProvider | None = None,
) -> FastAPI:
    """Cria e inicializa a aplicação FastAPI + SQLite + PWA."""
    resolved_settings = settings or Settings.from_env()
    resolved_settings.ensure_runtime_pin()
    applied = init_db(resolved_settings.db_path)
    telemetry.setup_logging(resolved_settings.log_dir)
    if applied:
        telemetry.logger.info("migrações aplicadas: %s", applied)

    @asynccontextmanager
    async def lifespan(app_: FastAPI) -> AsyncIterator[None]:
        task: asyncio.Task[None] | None = None
        if resolved_settings.watchdog_enabled:
            task = asyncio.create_task(
                watchdog.run_forever(resolved_settings, app_.state.llm_provider)
            )
        try:
            yield
        finally:
            if task is not None:
                task.cancel()
                with suppress(asyncio.CancelledError):
                    await task

    app = FastAPI(title="Assistente Pessoal MVP", version="1.0.0", lifespan=lifespan)
    app.state.settings = resolved_settings
    app.state.rate_limiter = RateLimiter()
    app.state.tool_executor = ToolExecutor(resolved_settings)
    # Agente com tool ou prompt inexistente impede a subida com mensagem clara
    validate_agents(app.state.tool_executor.registry)
    app.state.llm_provider = llm_provider or _select_default_provider(resolved_settings)

    app.include_router(api_router)
    app.include_router(reader_router)

    @app.get("/", include_in_schema=False)
    def serve_index() -> FileResponse:
        return FileResponse(STATIC_DIR / "index.html", media_type="text/html; charset=utf-8")

    @app.get("/manifest.webmanifest", include_in_schema=False)
    def serve_manifest() -> FileResponse:
        return FileResponse(
            STATIC_DIR / "manifest.webmanifest",
            media_type="application/manifest+json; charset=utf-8",
        )

    @app.get("/sw.js", include_in_schema=False)
    def serve_sw() -> FileResponse:
        return FileResponse(
            STATIC_DIR / "sw.js",
            media_type="application/javascript; charset=utf-8",
            headers={"Cache-Control": "no-cache"},
        )

    def _serve_avatar_file(filename: str) -> FileResponse:
        avatars_root = (STATIC_DIR / "avatars").resolve()
        candidate = (avatars_root / filename).resolve()
        if not candidate.is_relative_to(avatars_root) or not candidate.is_file():
            raise HTTPException(status_code=404, detail="Avatar não encontrado.")
        return FileResponse(candidate, headers={"Cache-Control": "no-cache, must-revalidate"})

    @app.get("/avatars/{filename:path}", include_in_schema=False)
    def serve_avatar(filename: str) -> FileResponse:
        return _serve_avatar_file(filename)

    @app.get("/static/avatars/{filename:path}", include_in_schema=False)
    def serve_avatar_static_alias(filename: str) -> FileResponse:
        return _serve_avatar_file(filename)

    if STATIC_DIR.exists():
        app.mount("/", StaticFiles(directory=str(STATIC_DIR), html=True), name="static")

    return app


def get_uvicorn_app() -> FastAPI:
    """Entrypoint padrão para `uvicorn app.main:get_uvicorn_app --factory`."""
    return create_app()
