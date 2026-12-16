"""Validação ponta a ponta real com processo Uvicorn, 8 comandos, auth e restart."""

from __future__ import annotations

import argparse
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import unicodedata
from pathlib import Path

import httpx

ROOT_DIR = Path(__file__).resolve().parent.parent


def _norm(text: str) -> str:
    decomposed = unicodedata.normalize("NFKD", text or "")
    return "".join(ch for ch in decomposed if not unicodedata.combining(ch)).strip().lower()

COMMANDS = [
    "Adiciona café e leite à lista de compras.",
    "O que preciso comprar?",
    "Registra que tenho dois pacotes de arroz no armário.",
    "Tenho arroz no armário?",
    "Me lembra amanhã às oito de tirar o frango do freezer.",
    "O que tenho para fazer amanhã?",
    "Guarda que a saída para a praia X é a saída 12.",
    "Qual era a saída que eu te falei?",
]
LIFE_COMMAND = "Registra 25 min de foco em leitura."


def _remove_tree(path: Path, attempts: int = 40) -> None:
    """Apaga a pasta temporária tolerando arquivos ainda presos.

    No Windows, o python.exe do venv é um lançador: wait() volta quando ele sai, mas o
    interpretador filho ainda pode segurar o data/logs/assistant.log por alguns instantes.
    """
    for _ in range(attempts):
        try:
            shutil.rmtree(path)
            return
        except FileNotFoundError:
            return
        except PermissionError:
            time.sleep(0.25)
    shutil.rmtree(path)


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _start_server(port: int, db_path: Path, pin: str, live_gemini: bool) -> subprocess.Popen[str]:
    env = os.environ.copy()
    env["DB_PATH"] = str(db_path)
    env["APP_PIN"] = pin
    env["PORT"] = str(port)
    env["HOST"] = "127.0.0.1"
    if not live_gemini:
        env["ASSISTANT_LLM_PROVIDER"] = "fake"
    else:
        env.pop("ASSISTANT_LLM_PROVIDER", None)

    proc = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "uvicorn",
            "app.main:get_uvicorn_app",
            "--factory",
            "--host",
            "127.0.0.1",
            "--port",
            str(port),
        ],
        cwd=str(ROOT_DIR),
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )

    deadline = time.monotonic() + 15.0
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            out = proc.stdout.read() if proc.stdout else ""
            raise RuntimeError(f"Uvicorn encerrou prematuramente:\n{out}")
        try:
            r = httpx.get(f"http://127.0.0.1:{port}/api/health", timeout=1.0)
            if r.status_code == 200 and r.json().get("status") == "ok":
                return proc
        except Exception:
            pass
        time.sleep(0.25)
    proc.terminate()
    raise RuntimeError("Timeout aguardando /api/health do Uvicorn.")


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")

    parser = argparse.ArgumentParser()
    parser.add_argument("--live-gemini", action="store_true")
    args = parser.parse_args()

    pin = "456789"
    tmp_dir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
    with tmp_dir as tmp:
        db_path = Path(tmp) / "e2e_real.db"
        port1 = _free_port()
        print(f"[1/4] Subindo Uvicorn real na porta {port1} (banco: {db_path.name})...")
        proc1 = _start_server(port1, db_path, pin, args.live_gemini)
        try:
            base1 = f"http://127.0.0.1:{port1}"
            with httpx.Client(base_url=base1, timeout=30.0) as client:
                # Testa bloqueio externo (simulando túnel Cloudflare) + login
                cf_headers = {
                    "CF-Connecting-IP": "203.0.113.10",
                    "X-Forwarded-Proto": "https",
                    "Host": "demo.trycloudflare.com",
                }
                assert client.get("/api/shopping", headers=cf_headers).status_code == 401
                login_res = client.post("/api/auth/login", json={"pin": pin}, headers=cf_headers)
                assert login_res.status_code == 200
                session_cookie = login_res.cookies.get("assistant_session")
                assert session_cookie, "Cookie assistant_session não emitido"
                assert (
                    client.get(
                        "/api/shopping",
                        headers=cf_headers,
                        cookies={"assistant_session": session_cookie},
                    ).status_code
                    == 200
                )
                print("  PASS: Protecao por PIN via cabecalhos externos/HTTPS")

                # Executa os 8 comandos obrigatorios
                for idx, cmd in enumerate(COMMANDS, start=1):
                    r = client.post("/api/chat", json={"message": cmd})
                    assert r.status_code == 200, f"Falha no comando {idx}: {r.text}"
                    data = r.json()
                    if args.live_gemini and data["reply"].startswith("Não consegui consultar o Gemini agora"):
                        raise RuntimeError(f"Erro da API Gemini no comando {idx}: {data['reply']}")
                    print(f"  PASS [{idx}/8]: {cmd} -> {data['reply']}")
                    if args.live_gemini:
                        time.sleep(1.0)

                # Agente "vida": registro de foco pelo chat vai para o especialista
                r = client.post("/api/chat", json={"message": LIFE_COMMAND})
                assert r.status_code == 200, f"Falha no registro de vida: {r.text}"
                assert r.json()["agent_id"] == "vida", f"Agente inesperado: {r.json()}"
                print(f"  PASS [vida]: {LIFE_COMMAND} -> {r.json()['reply']}")
        finally:
            proc1.terminate()
            proc1.wait(timeout=10)

        print("[2/4] Processo Uvicorn 1 encerrado. Reiniciando processo 2 no mesmo SQLite...")
        port2 = _free_port()
        proc2 = _start_server(port2, db_path, pin, args.live_gemini)
        try:
            base2 = f"http://127.0.0.1:{port2}"
            with httpx.Client(base_url=base2, timeout=15.0) as client2:
                shopping = [_norm(i["name"]) for i in client2.get("/api/shopping").json()["items"]]
                assert any("cafe" in s for s in shopping) and any("leite" in s for s in shopping), (
                    f"Compras inesperadas: {shopping}"
                )

                inv = client2.get("/api/inventory?location=armario").json()["items"]
                assert any("arroz" in _norm(i["name"]) and i["quantity"] == 2 for i in inv), (
                    f"Estoque inesperado: {inv}"
                )

                rems = client2.get("/api/reminders").json()["reminders"]
                assert any("frango" in _norm(r["message"]) and "-03:00" in r["remind_at"] for r in rems), (
                    f"Lembretes inesperados: {rems}"
                )

                mems = client2.get("/api/memory").json()["memories"]
                assert any("12" in m["fact"] for m in mems), f"Memórias inesperadas: {mems}"

                entries = client2.get("/api/lifelog?kind=focus").json()["entries"]
                assert any(
                    "leitura" in _norm(e["name"]) and e["value"] == 25 and e["source"] == "chat"
                    for e in entries
                ), f"Registros de vida inesperados: {entries}"

                print(
                    "[3/4] PASS: Persistencia real apos reinicio confirmada "
                    "(Compras, Estoque, Lembretes, Memoria, Registros de vida)"
                )

                # Verifica estaticos da PWA
                for path in [
                    "/",
                    "/styles.css",
                    "/manifest.webmanifest",
                    "/sw.js",
                    "/icon.svg",
                    "/icon-192.png",
                    "/icon-512.png",
                    "/js/app.js",
                    "/js/api.js",
                    "/js/chat.js",
                    "/js/tabs.js",
                    "/js/state.js",
                    "/js/alerts.js",
                ]:
                    sr = client2.get(path)
                    assert sr.status_code == 200, f"Static {path} retornou {sr.status_code}"
                print("[4/4] PASS: Todos os ativos PWA retornam HTTP 200")
        finally:
            proc2.terminate()
            proc2.wait(timeout=10)
    _remove_tree(Path(tmp_dir.name))

    print("E2E REAL COMPLETO: SUCESSO")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
