"""Conecta a conta Google pessoal (Agenda, Tasks e Gmail só leitura) ao assistente.

Uso (da raiz do projeto, com o .venv ativo):
    python scripts/conectar_google.py

Antes, salve o JSON do cliente OAuth (tipo "App para computador") em
data/google/credentials.json, ou aponte GOOGLE_CREDENTIALS_FILE para ele. O navegador
abre para o consentimento; o token fica em data/google/token.json (ou GOOGLE_TOKEN_FILE).
Nenhum token é impresso.
"""

from __future__ import annotations

import sys
from datetime import timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app import services  # noqa: E402
from app.config import Settings  # noqa: E402
from app.integrations import _google_auth  # noqa: E402


def main() -> int:
    settings = Settings.from_env()
    secrets_path = settings.google_credentials_path
    if not secrets_path.is_file():
        print(f"Não encontrei o cliente OAuth em: {secrets_path}")
        print("Baixe o JSON do cliente (tipo Desktop) no Google Cloud Console e salve nesse caminho.")
        return 1
    try:
        import google_auth_oauthlib  # noqa: F401
        import googleapiclient  # noqa: F401
    except ImportError:
        print("Faltam as bibliotecas do Google. Rode: pip install -r requirements.txt")
        return 1

    print("Abrindo o navegador para autorizar a conta Google...")
    _google_auth.run_consent_flow(settings)
    print(f"Autorização salva em: {settings.google_token_path}")

    service = _google_auth.build_service(settings, "calendar")
    now = services.now_sp(settings.tzinfo)
    response = (
        service.events()
        .list(
            calendarId="primary",
            timeMin=now.isoformat(),
            timeMax=(now + timedelta(days=7)).isoformat(),
            singleEvents=True,
            orderBy="startTime",
            maxResults=5,
            timeZone=settings.timezone,
        )
        .execute()
    )
    items = response.get("items", [])
    print(f"Agenda principal ({response.get('summary', 'primary')}): {len(items)} evento(s) nos próximos 7 dias.")
    for event in items:
        start = event.get("start", {})
        when = start.get("dateTime", start.get("date", ""))[:16].replace("T", " ")
        print(f"  {when}  {event.get('summary', '(sem título)')}")
    print("Pronto: a conta Google está conectada ao assistente.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
