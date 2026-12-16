#!/usr/bin/env bash
# Lançador do Assistente Pessoal para macOS e Linux (equivalente ao iniciar.ps1).
#
# Uso: ./iniciar.sh [local|iphone|flutuante]
#   local      servidor só no computador
#   iphone     servidor + túnel HTTPS (cloudflared) + QR Code para o iPhone
#   flutuante  só existe no Windows (use rodar.bat / iniciar.ps1)
# Sem modo, mostra um menu.
#
# Variáveis opcionais:
#   ASSISTANT_PYTHON  Python já pronto (com requirements.txt instalado); pula o .venv
#   HOST, PORT, APP_PIN  têm prioridade sobre o .env
#
# Compatível com o bash 3.2 do macOS (sem wait -n, mapfile ou sed -i).

set -euo pipefail

PROJECT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$PROJECT_DIR"

REQ_FILE="requirements.txt"
ENV_EXAMPLE=".env.example"
ENV_FILE=".env"
MIN_PYTHON="3.11"

MODO="${1:-}"

uso() {
    echo "Uso: $0 [local|iphone|flutuante]" >&2
}

flutuante_indisponivel() {
    echo "A janela flutuante só funciona no Windows: usa Tkinter com -transparentcolor" >&2
    echo "(fundo recortado) e toca a voz pelo winmm, que não existem no macOS/Linux." >&2
    echo "Use '$0 local' e abra http://${APP_HOST:-127.0.0.1}:${APP_PORT:-8000} no navegador." >&2
    exit 2
}

case "$MODO" in
    local | iphone | "") ;;
    flutuante) flutuante_indisponivel ;;
    -h | --help)
        uso
        exit 0
        ;;
    *)
        uso
        exit 64
        ;;
esac

# --- Python ---------------------------------------------------------------

venv_python() {
    if [[ -x ".venv/bin/python" ]]; then
        echo ".venv/bin/python"
    elif [[ -f ".venv/Scripts/python.exe" ]]; then
        # Git Bash no Windows
        echo ".venv/Scripts/python.exe"
    fi
}

python_ok() {
    "$1" -c "import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)" 2>/dev/null
}

if [[ -n "${ASSISTANT_PYTHON:-}" ]]; then
    PY="$ASSISTANT_PYTHON"
    if ! command -v "$PY" >/dev/null 2>&1; then
        echo "ASSISTANT_PYTHON não encontrado: $PY" >&2
        exit 1
    fi
else
    PY="$(venv_python)"
    if [[ -z "$PY" ]]; then
        echo "[1/3] Criando ambiente virtual isolado (.venv)..."
        if command -v uv >/dev/null 2>&1; then
            # uv respeita o requires-python do pyproject.toml
            uv venv .venv
            PY="$(venv_python)"
            uv pip install --python "$PY" -r "$REQ_FILE"
        else
            if ! command -v python3 >/dev/null 2>&1 || ! python_ok python3; then
                echo "É preciso Python $MIN_PYTHON ou mais novo (python3) ou o uv instalado." >&2
                exit 1
            fi
            python3 -m venv .venv
            PY="$(venv_python)"
            "$PY" -m pip install -r "$REQ_FILE"
        fi
    fi
fi

if ! python_ok "$PY"; then
    echo "O Python em uso ($PY) é anterior ao $MIN_PYTHON." >&2
    exit 1
fi

# --- .env e PIN -----------------------------------------------------------

# Primeiro valor de CHAVE= no .env, sem espaços nas pontas e sem \r
read_env() {
    [[ -f "$ENV_FILE" ]] || return 0
    awk -v k="$1" '
        index($0, k "=") == 1 {
            v = substr($0, length(k) + 2)
            sub(/\r$/, "", v)
            gsub(/^[ \t]+|[ \t]+$/, "", v)
            print v
            exit
        }
    ' "$ENV_FILE"
}

# Troca (ou acrescenta) APP_PIN= no .env; awk + temporário + mv funciona em GNU e BSD
write_env_pin() {
    local pin="$1" tmp
    tmp="$(mktemp "${ENV_FILE}.XXXXXX")"
    awk -v pin="$pin" '
        /^APP_PIN=/ && !feito { print "APP_PIN=" pin; feito = 1; next }
        { print }
        END { if (!feito) print "APP_PIN=" pin }
    ' "$ENV_FILE" >"$tmp"
    mv "$tmp" "$ENV_FILE"
}

if [[ ! -f "$ENV_FILE" && -f "$ENV_EXAMPLE" ]]; then
    cp "$ENV_EXAMPLE" "$ENV_FILE"
    echo "[Config] Arquivo .env criado a partir de .env.example."
fi

if [[ -z "${APP_PIN:-}" && -f "$ENV_FILE" && -z "$(read_env APP_PIN)" ]]; then
    rand="$(od -An -N4 -tu4 /dev/urandom | tr -d ' \n')"
    new_pin="$((rand % 900000 + 100000))"
    write_env_pin "$new_pin"
    echo "[Segurança] PIN de acesso gerado no .env: $new_pin"
fi

# Ambiente primeiro, depois .env, depois o padrão
APP_HOST="${HOST:-$(read_env HOST)}"
APP_HOST="${APP_HOST:-127.0.0.1}"
APP_PORT="${PORT:-$(read_env PORT)}"
APP_PORT="${APP_PORT:-8000}"
APP_PIN_VALUE="${APP_PIN:-$(read_env APP_PIN)}"

if ! [[ "$APP_PORT" =~ ^[0-9]+$ ]]; then
    echo "PORT inválida: $APP_PORT" >&2
    exit 1
fi

# --- Menu -----------------------------------------------------------------

if [[ -z "$MODO" ]]; then
    if [[ -t 0 ]]; then
        echo
        echo "=== Assistente Pessoal ==="
        echo "1) Apenas no computador (http://${APP_HOST}:${APP_PORT})"
        echo "2) Computador + iPhone via HTTPS (Cloudflare Tunnel + QR Code)"
        echo "3) Janela flutuante (só no Windows)"
        read -r -p "Escolha [1, 2 ou 3, padrão=1]: " choice || choice=""
    else
        choice=""
    fi
    case "$choice" in
        2) MODO="iphone" ;;
        3) flutuante_indisponivel ;;
        *) MODO="local" ;;
    esac
fi

UVICORN_ARGS="app.main:get_uvicorn_app --factory --host $APP_HOST --port $APP_PORT"
BASE_URL="http://${APP_HOST}:${APP_PORT}"

if [[ "$MODO" == "local" ]]; then
    echo
    echo "Servidor iniciando em $BASE_URL"
    echo "Pressione Ctrl+C para encerrar."
    # shellcheck disable=SC2086 # UVICORN_ARGS não tem espaços dentro dos argumentos
    exec "$PY" -m uvicorn $UVICORN_ARGS
fi

# --- iPhone: servidor + túnel ---------------------------------------------

find_cloudflared() {
    if command -v cloudflared >/dev/null 2>&1; then
        command -v cloudflared
    elif [[ -x "tools/cloudflared" ]]; then
        echo "$PROJECT_DIR/tools/cloudflared"
    fi
}

CLOUDFLARED="$(find_cloudflared)"
if [[ -z "$CLOUDFLARED" ]]; then
    echo "cloudflared não encontrado no PATH nem em tools/cloudflared." >&2
    echo "macOS: brew install cloudflared" >&2
    echo "Linux: baixe em https://github.com/cloudflare/cloudflared/releases/latest" >&2
    echo "       (ex.: cloudflared-linux-amd64), salve como tools/cloudflared e rode chmod +x." >&2
    exit 1
fi

if ! command -v curl >/dev/null 2>&1; then
    echo "curl não encontrado; ele é usado para esperar o servidor subir." >&2
    exit 1
fi

mkdir -p data
CF_OUT_LOG="data/cloudflared-out.log"
CF_ERR_LOG="data/cloudflared-err.log"
rm -f "$CF_OUT_LOG" "$CF_ERR_LOG"

UV_PID=""
CF_PID=""

cleanup() {
    local pid
    for pid in "$CF_PID" "$UV_PID"; do
        if [[ -n "$pid" ]] && kill -0 "$pid" 2>/dev/null; then
            kill "$pid" 2>/dev/null || true
            wait "$pid" 2>/dev/null || true
        fi
    done
    echo "Servidor e túnel encerrados."
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

echo "[1/2] Iniciando servidor local na porta $APP_PORT..."
# shellcheck disable=SC2086
"$PY" -m uvicorn $UVICORN_ARGS &
UV_PID=$!

ready=0
for _ in $(seq 1 30); do
    sleep 0.3
    if ! kill -0 "$UV_PID" 2>/dev/null; then
        break
    fi
    health="$(curl -fsS --max-time 2 "$BASE_URL/api/health" 2>/dev/null || true)"
    if [[ "$health" =~ \"status\"\ *:\ *\"ok\" ]]; then
        ready=1
        break
    fi
done
if [[ "$ready" != 1 ]]; then
    echo "Servidor local não respondeu em $BASE_URL/api/health" >&2
    exit 1
fi

echo "[2/2] Abrindo túnel HTTPS para o iPhone (cloudflared)..."
"$CLOUDFLARED" tunnel --url "$BASE_URL" --no-autoupdate >"$CF_OUT_LOG" 2>"$CF_ERR_LOG" &
CF_PID=$!

public_url=""
for _ in $(seq 1 40); do
    sleep 0.5
    public_url="$(cat "$CF_ERR_LOG" "$CF_OUT_LOG" 2>/dev/null |
        grep -Eo 'https://[a-zA-Z0-9-]+\.trycloudflare\.com' | head -n 1 || true)"
    if [[ -n "$public_url" ]] || ! kill -0 "$CF_PID" 2>/dev/null; then
        break
    fi
done

if [[ -z "$public_url" ]]; then
    echo "Não foi possível obter a URL HTTPS do cloudflared. Veja $CF_ERR_LOG." >&2
    exit 1
fi

echo
echo "================================================="
echo "  PC (local):    $BASE_URL"
echo "  iPhone HTTPS:  $public_url"
echo "  PIN de acesso: $APP_PIN_VALUE"
echo "================================================="
echo
"$PY" scripts/qr_helper.py "$public_url" || true
echo
echo "No Safari do iPhone: abra a URL acima e toque em Compartilhar -> Adicionar à Tela de Início."
echo "Mantenha este terminal aberto. Pressione Ctrl+C para encerrar tudo."

while kill -0 "$UV_PID" 2>/dev/null && kill -0 "$CF_PID" 2>/dev/null; do
    sleep 1
done
