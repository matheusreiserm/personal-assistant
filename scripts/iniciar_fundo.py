"""Inicia o assistente em segundo plano: servidor oculto + janela flutuante.

Feito para o atalho da inicialização do Windows (scripts/inicio_automatico.ps1), rodando
com o pythonw.exe do .venv, sem janela de terminal. Se o servidor já estiver no ar, só
abre a janela. Fechar a janela encerra o servidor que este script subiu. Uma segunda
cópia do script sai sem fazer nada.

Uso: .venv\\Scripts\\pythonw.exe scripts\\iniciar_fundo.py [--smoke-test]
"""

from __future__ import annotations

import os
import secrets
import subprocess
import sys
import time
from pathlib import Path

import httpx

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from app.config import Settings  # noqa: E402

MUTEX_NAME = "Local\\AssistentePessoalJanelaFlutuante"
HEALTH_TIMEOUT_S = 30.0


def _single_instance() -> object | None:
    """Mutex nomeado do Windows; None se outra cópia já está aberta."""
    if sys.platform != "win32":
        return object()
    import ctypes

    kernel32 = ctypes.windll.kernel32
    handle = kernel32.CreateMutexW(None, False, MUTEX_NAME)
    if kernel32.GetLastError() == 183:  # ERROR_ALREADY_EXISTS
        return None
    return handle


def _health_ok(base_url: str) -> bool:
    try:
        return httpx.get(f"{base_url}/api/health", timeout=1.5).status_code == 200
    except httpx.HTTPError:
        return False


def _start_server(settings: Settings, pin: str) -> subprocess.Popen[bytes]:
    log_dir = settings.log_dir
    log_dir.mkdir(parents=True, exist_ok=True)
    log = open(log_dir / "servidor.log", "ab")  # noqa: SIM115 - fica aberto com o processo
    env = dict(os.environ, APP_PIN=pin)
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    return subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "app.main:get_uvicorn_app", "--factory",
         "--host", settings.host, "--port", str(settings.port)],
        cwd=ROOT_DIR, env=env, stdout=log, stderr=subprocess.STDOUT, creationflags=flags,
    )


def main() -> int:
    smoke = "--smoke-test" in sys.argv
    guard = _single_instance()
    if guard is None:
        return 0

    settings = Settings.from_env()
    # PIN do .env; vazio = um PIN só desta execução, igual para servidor e janela
    pin = settings.app_pin or f"{secrets.randbelow(900000) + 100000}"
    host = "127.0.0.1" if settings.host in {"0.0.0.0", "::"} else settings.host
    base_url = f"http://{host}:{settings.port}"

    server: subprocess.Popen[bytes] | None = None
    if not _health_ok(base_url):
        server = _start_server(settings, pin)
        deadline = time.monotonic() + HEALTH_TIMEOUT_S
        while time.monotonic() < deadline and not _health_ok(base_url):
            if server.poll() is not None:
                return 1  # o servidor caiu na subida; detalhes em data/logs/servidor.log
            time.sleep(0.3)

    from app.desktop_widget import FloatingAssistantApp

    try:
        app = FloatingAssistantApp(base_url=base_url, access_token=pin, smoke_test=smoke)
        app.run()
        return 1 if app.smoke_error else 0
    finally:
        if server is not None and server.poll() is None:
            server.terminate()
            try:
                server.wait(timeout=10)
            except subprocess.TimeoutExpired:
                server.kill()


if __name__ == "__main__":
    raise SystemExit(main())
