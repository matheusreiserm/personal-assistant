"""Autenticação por PIN/Token com bypass local estrito e proteção anti-força-bruta."""

from __future__ import annotations

import hashlib
import hmac
import time
from collections import defaultdict, deque
from dataclasses import dataclass, field

from fastapi import Depends, HTTPException, Request, status

from app.config import Settings

SESSION_COOKIE_NAME = "assistant_session"
LOCAL_HOSTS = {"127.0.0.1", "::1", "localhost", "testclient"}
LOCAL_HEADER_HOSTS = {"127.0.0.1", "localhost", "[::1]", "::1", "testserver"}
PROXY_HEADERS = ("cf-connecting-ip", "x-forwarded-for", "forwarded", "x-real-ip")


@dataclass
class RateLimiter:
    """Limitador simples em memória para tentativas de login por IP."""

    max_attempts: int = 10
    window_seconds: int = 300
    _failures: dict[str, deque[float]] = field(default_factory=lambda: defaultdict(deque))

    def _prune(self, key: str, now: float) -> deque[float]:
        bucket = self._failures[key]
        cutoff = now - self.window_seconds
        while bucket and bucket[0] < cutoff:
            bucket.popleft()
        return bucket

    def is_blocked(self, key: str) -> bool:
        bucket = self._prune(key, time.monotonic())
        return len(bucket) >= self.max_attempts

    def record_failure(self, key: str) -> None:
        now = time.monotonic()
        bucket = self._prune(key, now)
        bucket.append(now)

    def reset(self, key: str) -> None:
        self._failures.pop(key, None)


def client_identifier(request: Request) -> str:
    """Identifica o IP de origem considerando proxy Cloudflare ou fallback direto."""
    cf_ip = request.headers.get("cf-connecting-ip", "").strip()
    if cf_ip:
        return cf_ip
    xff = request.headers.get("x-forwarded-for", "").strip()
    if xff:
        return xff.split(",")[0].strip()
    if request.client and request.client.host:
        return request.client.host
    return "unknown"


def is_local_request(request: Request) -> bool:
    """Retorna True somente se a requisição for estritamente local (sem proxy/HTTPS)."""
    client_host = request.client.host if request.client else ""
    if client_host not in LOCAL_HOSTS:
        return False

    headers = request.headers
    if any(headers.get(h) for h in PROXY_HEADERS):
        return False

    forwarded_proto = headers.get("x-forwarded-proto", "").strip().lower()
    if forwarded_proto == "https" or request.url.scheme == "https":
        return False

    raw_host = headers.get("host", "").strip().lower()
    if raw_host:
        # Remove porta preservando IPv6 entre colchetes ([::1]:8000 -> [::1])
        if raw_host.startswith("["):
            host_only = raw_host.split("]")[0] + "]"
        else:
            host_only = raw_host.split(":")[0]
        if host_only not in LOCAL_HEADER_HOSTS:
            return False

    return True


def is_https_request(request: Request) -> bool:
    """Verifica se a requisição chegou via HTTPS (direto ou via túnel)."""
    return (
        request.url.scheme == "https"
        or request.headers.get("x-forwarded-proto", "").strip().lower() == "https"
    )


def sign_session_token(settings: Settings) -> str:
    """Gera token de sessão assinado via HMAC-SHA256."""
    pin = settings.ensure_runtime_pin()
    digest = hmac.new(
        settings.session_secret.encode("utf-8"),
        f"session:{pin}".encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()
    return digest


def verify_pin(settings: Settings, candidate: str) -> bool:
    """Compara o PIN informado em tempo constante."""
    expected = settings.ensure_runtime_pin()
    return bool(candidate) and hmac.compare_digest(candidate.strip(), expected)


def verify_token_or_cookie(request: Request, settings: Settings) -> bool:
    """Valida cookie de sessão assinado ou cabeçalho X-Access-Token / Bearer."""
    expected_session = sign_session_token(settings)
    cookie_val = request.cookies.get(SESSION_COOKIE_NAME, "")
    if cookie_val and hmac.compare_digest(cookie_val, expected_session):
        return True

    token = request.headers.get("x-access-token", "").strip()
    if not token:
        auth_header = request.headers.get("authorization", "").strip()
        if auth_header.lower().startswith("bearer "):
            token = auth_header[7:].strip()

    if not token:
        return False

    return hmac.compare_digest(token, expected_session) or verify_pin(settings, token)


def auth_required_for_request(request: Request, settings: Settings) -> bool:
    """Define se a requisição atual precisa de autenticação."""
    if settings.require_auth_local:
        return True
    return not is_local_request(request)


def get_settings(request: Request) -> Settings:
    return request.app.state.settings


def require_auth(
    request: Request,
    settings: Settings = Depends(get_settings),
) -> None:
    """Dependência FastAPI que exige sessão válida quando fora de localhost."""
    if not auth_required_for_request(request, settings):
        return
    if verify_token_or_cookie(request, settings):
        return
    raise HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Autenticação necessária. Informe o PIN de acesso.",
    )
