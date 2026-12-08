"""Testes de segurança: PIN externo, rate-limit, confirmação em massa e sem vazamento."""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from app.config import Settings
from app.llm.fake import FakeLLMProvider
from app.main import create_app
from app.tools import ToolExecutor


def test_local_vs_external_proxy_auth_and_rate_limit(tmp_path: Path) -> None:
    secret_key = "AIzaSySecretDemoKeyNeverLeak12345"
    pin = "987654"
    settings = Settings(
        gemini_api_key=secret_key,
        app_pin=pin,
        db_path=tmp_path / "sec.db",
        require_auth_local=False,
        session_secret="sec-test-secret",
    )
    app = create_app(settings=settings, llm_provider=FakeLLMProvider())

    with TestClient(app) as c:
        # 1. Localhost sem cabeçalhos de proxy passa sem PIN
        assert c.get("/api/shopping").status_code == 200

        # 2. Requisição vinda de túnel Cloudflare (CF-Connecting-IP / X-Forwarded-Proto: https) é bloqueada (401)
        cf_headers = {
            "CF-Connecting-IP": "198.51.100.42",
            "X-Forwarded-Proto": "https",
            "Host": "meu-tunel.trycloudflare.com",
        }
        assert c.get("/api/shopping", headers=cf_headers).status_code == 401
        assert c.post("/api/chat", json={"message": "Oi"}, headers=cf_headers).status_code == 401

        status_ext = c.get("/api/auth/status", headers=cf_headers).json()
        assert status_ext["auth_required"] is True
        assert status_ext["authenticated"] is False

        # 3. PIN errado retorna 401 e após 10 falhas dispara 429
        for _ in range(10):
            r_bad = c.post("/api/auth/login", json={"pin": "000000"}, headers=cf_headers)
            assert r_bad.status_code == 401
        r_blocked = c.post("/api/auth/login", json={"pin": pin}, headers=cf_headers)
        assert r_blocked.status_code == 429

        # 4. Login válido via origem HTTPS recebe cookie HttpOnly+Secure e libera /api/shopping
        other_ip_headers = {
            "CF-Connecting-IP": "198.51.100.77",
            "X-Forwarded-Proto": "https",
            "Host": "meu-tunel.trycloudflare.com",
        }
        with TestClient(app, base_url="https://meu-tunel.trycloudflare.com") as c_https:
            r_ok = c_https.post("/api/auth/login", json={"pin": pin}, headers=other_ip_headers)
            assert r_ok.status_code == 200
            assert r_ok.json()["authenticated"] is True
            cookie_hdr = r_ok.headers.get("set-cookie", "").lower()
            assert "httponly" in cookie_hdr
            assert "secure" in cookie_hdr
            assert c_https.get("/api/shopping", headers=other_ip_headers).status_code == 200

        # 5. Nenhum segredo vaza em /api/health ou /api/auth/status
        health_raw = c.get("/api/health").text
        auth_raw = c.get("/api/auth/status").text
        assert secret_key not in health_raw and pin not in health_raw
        assert secret_key not in auth_raw and pin not in auth_raw


def test_tool_whitelist_and_mass_delete_confirmation(test_settings: Settings) -> None:
    app = create_app(settings=test_settings, llm_provider=FakeLLMProvider())
    executor: ToolExecutor = app.state.tool_executor

    # Ferramenta desconhecida / SQL / Shell nunca é aceita
    registered = set(executor.registry.keys())
    assert "execute_sql" not in registered
    assert "run_shell" not in registered
    bad_out = executor.execute("run_shell", {"cmd": "dir"})
    assert bad_out["ok"] is False

    # Exclusão em massa só roda confirmada pelo usuário: o confirmed=True do modelo é ignorado
    with TestClient(app) as c:
        c.post("/api/shopping", json={"name": "Item 1", "quantity": "1"})
        c.post("/api/shopping", json={"name": "Item 2", "quantity": "1"})

        for confirmed in (False, True):
            blocked = executor.execute(
                "clear_shopping_list", {"only_checked": False, "confirmed": confirmed}
            )
            assert blocked["ok"] is False
            assert blocked["requires_confirmation"] is True
            assert "pending_action" in blocked["data"]
            assert len(c.get("/api/shopping").json()["items"]) == 2

        # Caminho confiável (botão Confirmar ou "sim" do usuário)
        allowed = executor.execute(
            "clear_shopping_list", {"only_checked": False, "confirmed": True}, trusted=True
        )
        assert allowed["ok"] is True
        assert c.get("/api/shopping").json()["items"] == []
