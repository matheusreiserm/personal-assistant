"""Autenticação OAuth ("app instalado") da conta Google pessoal e fábrica de serviços.

O cliente OAuth (tipo Desktop) baixado do Google Cloud Console fica em
Settings.google_credentials_path; o token, com refresh, em Settings.google_token_path.
scripts/conectar_google.py faz o consentimento uma vez. As bibliotecas do Google só são
importadas dentro das funções: o app sobe sem elas.
"""

from __future__ import annotations

import contextlib
import logging
import os
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from app.config import Settings

logger = logging.getLogger("assistant.google")

# Agenda (eventos, leitura e escrita), Tasks e Gmail somente leitura
SCOPES = [
    "https://www.googleapis.com/auth/calendar.events",
    "https://www.googleapis.com/auth/tasks",
    "https://www.googleapis.com/auth/gmail.readonly",
]
# Nome da API -> versão
APIS = {"calendar": "v3", "tasks": "v1", "gmail": "v1"}
HTTP_TIMEOUT_S = 15

CONNECT_HINT = "Conecte a conta Google: rode python scripts/conectar_google.py"


class GoogleNotConnected(Exception):
    """Sem token válido (ou sem as bibliotecas): o usuário precisa rodar o script."""

    def __init__(self, detail: str = "") -> None:
        super().__init__(f"{CONNECT_HINT}{f' ({detail})' if detail else ''}")


def is_connected(settings: Settings) -> bool:
    """Há um token salvo (o token guarda o client_id/secret necessários ao refresh)."""
    return settings.google_token_path.is_file()


def save_token(path: Path, token_json: str) -> None:
    """Grava o token com permissão restrita ao dono (0600 onde o sistema respeita)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(token_json)
    os.replace(tmp, path)
    with contextlib.suppress(OSError):
        os.chmod(path, 0o600)


def load_credentials(settings: Settings) -> Any:
    """Lê o token, renova se vencido e devolve as credenciais; senão GoogleNotConnected."""
    token_path = settings.google_token_path
    if not token_path.is_file():
        raise GoogleNotConnected()
    try:
        from google.auth.exceptions import RefreshError
        from google.auth.transport.requests import Request
        from google.oauth2.credentials import Credentials
    except ImportError as exc:
        raise GoogleNotConnected("faltam as bibliotecas: pip install -r requirements.txt") from exc
    try:
        creds = Credentials.from_authorized_user_file(str(token_path), SCOPES)
    except (ValueError, OSError) as exc:
        raise GoogleNotConnected("token ilegível") from exc
    if creds.valid:
        return creds
    if not creds.refresh_token:
        raise GoogleNotConnected("token sem refresh")
    try:
        creds.refresh(Request())
    except RefreshError as exc:
        # Revogado ou vencido (app em "Teste" expira o refresh em 7 dias)
        raise GoogleNotConnected("autorização vencida ou revogada") from exc
    save_token(token_path, creds.to_json())
    return creds


def build_service(settings: Settings, api: str) -> Any:
    """Cliente da API ("calendar", "tasks" ou "gmail"), com timeout de rede.

    Os testes trocam esta função por uma fábrica de serviços falsos.
    """
    creds = load_credentials(settings)
    try:
        import google_auth_httplib2
        import httplib2
        from googleapiclient.discovery import build
    except ImportError as exc:
        raise GoogleNotConnected("faltam as bibliotecas: pip install -r requirements.txt") from exc
    http = google_auth_httplib2.AuthorizedHttp(creds, http=httplib2.Http(timeout=HTTP_TIMEOUT_S))
    return build(api, APIS[api], http=http, cache_discovery=False)


def run_consent_flow(settings: Settings) -> Any:
    """Abre o navegador para o consentimento e grava o token. Só para o script."""
    secrets_path = settings.google_credentials_path
    if not secrets_path.is_file():
        raise FileNotFoundError(
            f"Arquivo do cliente OAuth não encontrado: {secrets_path}. Baixe o JSON do "
            "cliente (tipo Desktop) no Google Cloud Console e salve nesse caminho."
        )
    from google_auth_oauthlib.flow import InstalledAppFlow

    flow = InstalledAppFlow.from_client_secrets_file(str(secrets_path), SCOPES)
    creds = flow.run_local_server(
        port=0,
        open_browser=True,
        authorization_prompt_message="Abra este endereço para autorizar: {url}",
        success_message="Conta Google conectada. Pode fechar esta janela.",
        access_type="offline",
        prompt="consent",
    )
    save_token(settings.google_token_path, creds.to_json())
    return creds
