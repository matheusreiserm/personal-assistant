"""Configurações da aplicação carregadas de variáveis de ambiente e .env."""

from __future__ import annotations

import os
import secrets
from dataclasses import dataclass, field
from pathlib import Path
from zoneinfo import ZoneInfo

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent


def _parse_bool(value: str | None, default: bool = False) -> bool:
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "sim", "on"}


def _parse_int(value: str | None, default: int, minimum: int, maximum: int) -> int:
    """Inteiro do ambiente limitado a [minimum, maximum]; valor vazio ou inválido vira default."""
    try:
        parsed = int((value or "").strip())
    except ValueError:
        return default
    return max(minimum, min(maximum, parsed))


def _optional_path(value: str | None) -> Path | None:
    """Caminho do ambiente (relativo à raiz do projeto); vazio = None (usa o padrão)."""
    raw = (value or "").strip()
    if not raw:
        return None
    path = Path(raw).expanduser()
    return path if path.is_absolute() else BASE_DIR / path


@dataclass(slots=True)
class Settings:
    """Configurações de execução do Assistente Pessoal."""

    gemini_api_key: str = ""
    gemini_model: str = "gemini-3.5-flash-lite"
    gemini_fallback_models: tuple[str, ...] = ("gemini-3.1-flash-lite", "gemini-3.8-flash")
    # Modelo dos agentes de nível "deep"; vazio = o mesmo de gemini_model
    gemini_deep_model: str = ""
    app_pin: str = ""
    host: str = "127.0.0.1"
    port: int = 8000
    timezone: str = "America/Sao_Paulo"
    db_path: Path = field(default_factory=lambda: BASE_DIR / "data" / "assistant.db")
    require_auth_local: bool = False
    session_secret: str = field(default_factory=lambda: secrets.token_hex(32))
    gemini_timeout_ms: int = 20_000
    chat_history_limit: int = 12
    # Vigia desligado no dataclass (testes determinísticos); from_env liga por padrão
    watchdog_enabled: bool = False
    watchdog_interval_s: int = 60
    digest_hour: int = 8
    overdue_hour: int = 17
    pending_action_ttl_s: int = 600
    # Revisão semanal (IA, dentro do vigia) e retenção: desligadas no dataclass para os
    # testes; from_env liga a revisão e usa 90 dias de retenção por padrão
    review_enabled: bool = False
    review_weekday: int = 6  # 0 = segunda … 6 = domingo
    review_hour: int = 19
    review_model: str = ""  # vazio = modelo padrão do provedor
    review_min_events: int = 5
    retention_days: int = 0  # 0 desliga
    # Cofre do Obsidian; vazio = autodetectar o cofre aberto em %APPDATA%\obsidian
    obsidian_vault: str = ""
    # Spotify (OAuth PKCE, sem client secret); vazio = a integração pede a configuração
    spotify_client_id: str = ""
    # LLM local via Ollama (ASSISTANT_LLM_PROVIDER=ollama)
    ollama_base_url: str = "http://127.0.0.1:11434"
    ollama_model: str = "qwen3:4b"
    ollama_num_ctx: int = 8192
    # Conta Google (OAuth "app instalado"); None = data/google/ ao lado do banco
    google_credentials_file: Path | None = None
    google_token_file: Path | None = None

    @property
    def google_credentials_path(self) -> Path:
        """JSON do cliente OAuth (Desktop) baixado do Google Cloud Console."""
        return self.google_credentials_file or self.db_path.parent / "google" / "credentials.json"

    @property
    def google_token_path(self) -> Path:
        """Token com refresh gravado por scripts/conectar_google.py."""
        return self.google_token_file or self.db_path.parent / "google" / "token.json"

    @property
    def tzinfo(self) -> ZoneInfo:
        """Retorna o ZoneInfo configurado (padrão America/Sao_Paulo)."""
        return ZoneInfo(self.timezone)

    @property
    def log_dir(self) -> Path:
        """Pasta do log rotativo, ao lado do banco (data/logs no uso normal)."""
        return self.db_path.parent / "logs"

    @property
    def spotify_token_path(self) -> Path:
        """Cache do token do Spotify, ao lado do banco (data/spotify/token.json no uso normal)."""
        return self.db_path.parent / "spotify" / "token.json"

    def is_gemini_configured(self) -> bool:
        """Indica se há uma chave Gemini preenchida e não vazia."""
        key = (self.gemini_api_key or "").strip()
        return bool(key) and key.lower() not in {"your_key_here", "sua_chave_aqui"}

    def ensure_runtime_pin(self) -> str:
        """Garante um PIN de acesso em memória caso APP_PIN esteja vazio."""
        if not self.app_pin:
            self.app_pin = f"{secrets.randbelow(900000) + 100000}"
        return self.app_pin

    @classmethod
    def from_env(cls, env_file: Path | str | None = None) -> Settings:
        """Carrega configurações a partir de .env (se existir) e do ambiente."""
        target_env = Path(env_file) if env_file else BASE_DIR / ".env"
        if target_env.exists():
            load_dotenv(target_env, override=False)

        raw_db = os.getenv("DB_PATH", "data/assistant.db").strip() or "data/assistant.db"
        db_path = Path(raw_db)
        if not db_path.is_absolute():
            db_path = BASE_DIR / db_path

        port_raw = os.getenv("PORT", "8000").strip() or "8000"
        pin = os.getenv("APP_PIN", "").strip()
        session_secret = os.getenv("SESSION_SECRET", "").strip()
        if not session_secret:
            # Estável dentro do processo e derivado do segredo efêmero caso não informado
            session_secret = secrets.token_hex(32)

        raw_fallbacks = os.getenv(
            "GEMINI_FALLBACK_MODELS", "gemini-3.1-flash-lite,gemini-3.8-flash"
        ).strip()
        fallback_models = tuple(m.strip() for m in raw_fallbacks.split(",") if m.strip())

        ttl_min = _parse_int(os.getenv("PENDING_ACTION_TTL_MIN"), 10, 1, 60)

        return cls(
            gemini_api_key=os.getenv("GEMINI_API_KEY", "").strip(),
            gemini_model=os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite").strip()
            or "gemini-3.5-flash-lite",
            gemini_fallback_models=fallback_models,
            gemini_deep_model=os.getenv("GEMINI_DEEP_MODEL", "").strip(),
            app_pin=pin,
            host=os.getenv("HOST", "127.0.0.1").strip() or "127.0.0.1",
            port=int(port_raw),
            timezone=os.getenv("TIMEZONE", "America/Sao_Paulo").strip() or "America/Sao_Paulo",
            db_path=db_path,
            require_auth_local=_parse_bool(os.getenv("REQUIRE_AUTH_LOCAL"), default=False),
            session_secret=session_secret,
            watchdog_enabled=_parse_bool(os.getenv("WATCHDOG_ENABLED"), default=True),
            watchdog_interval_s=_parse_int(os.getenv("WATCHDOG_INTERVAL_S"), 60, 15, 3600),
            digest_hour=_parse_int(os.getenv("DIGEST_HOUR"), 8, 0, 23),
            overdue_hour=_parse_int(os.getenv("OVERDUE_HOUR"), 17, 0, 23),
            pending_action_ttl_s=ttl_min * 60,
            review_enabled=_parse_bool(os.getenv("REVIEW_ENABLED"), default=True),
            review_weekday=_parse_int(os.getenv("REVIEW_WEEKDAY"), 6, 0, 6),
            review_hour=_parse_int(os.getenv("REVIEW_HOUR"), 19, 0, 23),
            review_model=os.getenv("REVIEW_MODEL", "").strip(),
            review_min_events=_parse_int(os.getenv("REVIEW_MIN_EVENTS"), 5, 1, 1000),
            retention_days=_parse_int(os.getenv("RETENTION_DAYS"), 90, 0, 3650),
            obsidian_vault=os.getenv("OBSIDIAN_VAULT", "").strip(),
            spotify_client_id=os.getenv("SPOTIFY_CLIENT_ID", "").strip(),
            ollama_base_url=(
                os.getenv("OLLAMA_BASE_URL", "http://127.0.0.1:11434").strip().rstrip("/")
                or "http://127.0.0.1:11434"
            ),
            ollama_model=os.getenv("OLLAMA_MODEL", "qwen3:4b").strip() or "qwen3:4b",
            ollama_num_ctx=_parse_int(os.getenv("OLLAMA_NUM_CTX"), 8192, 512, 131072),
            google_credentials_file=_optional_path(os.getenv("GOOGLE_CREDENTIALS_FILE")),
            google_token_file=_optional_path(os.getenv("GOOGLE_TOKEN_FILE")),
        )
