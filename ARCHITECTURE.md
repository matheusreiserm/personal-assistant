# Arquitetura — Assistente Pessoal (MVP 24h)

## 1. Visão Geral e Princípio de Simplicidade
Aplicação web progressiva (PWA) servida por um único processo Python (`FastAPI` + `Uvicorn`), sem etapa de build frontend, sem Node.js/npm e sem Docker.

- **Backend + Static Server**: `FastAPI` + `Uvicorn` (`127.0.0.1:8000`).
- **Frontend PWA**: HTML5 + CSS3 mobile-first + JavaScript vanilla (ES Modules) em `static/`, com `manifest.webmanifest`, ícones SVG/PNG e `sw.js`.
- **Banco de Dados**: SQLite local (`data/assistant.db`) com `WAL`, `foreign_keys=ON`, consultas 100% parametrizadas e banco isolado para testes.
- **IA Desacoplada**: Interface `LLMProvider` (`app/llm/base.py`), com `GeminiProvider` (`google-genai`, modelo configurável via `GEMINI_MODEL`) para chat em linguagem natural e `FakeLLMProvider` para testes determinísticos offline.
- **Ações 100% Locais nas Abas**: As abas `Hoje`, `Tarefas`, `Compras`, `Estoque` e `Memória` consomem rotas REST diretas sem acionar a API de IA.

## 2. Estrutura de Arquivos
```text
personal-assistant/
├── app/
│   ├── __init__.py
│   ├── config.py          # Configurações via .env e variáveis de ambiente
│   ├── db.py              # Conexão SQLite e schema versionado (v2)
│   ├── auth.py            # Autenticação PIN/Token, sessão HMAC, rate-limit e detecção de proxy
│   ├── personas.py        # Personas (zico_pelado, lule), avatares dinâmicos e parsing de chamados
│   ├── voice.py           # Vozes sintéticas originais Windows (SSML / System.Speech)
│   ├── desktop_widget.py  # Janela flutuante always-on-top no Windows (Tkinter + Pillow)
│   ├── schemas.py         # Modelos Pydantic v2 (API + Tool contracts)
│   ├── services.py        # Regras de negócio, parsing de datas America/Sao_Paulo e SQL parametrizado
│   ├── tools.py           # Whitelist de 19 tools tipadas + confirmação de exclusão em massa
│   ├── main.py            # Factory create_app() e serving dos estáticos da PWA
│   ├── routes/
│   │   ├── __init__.py
│   │   └── api.py         # Endpoints REST (/api/*)
│   └── llm/
│       ├── __init__.py
│       ├── base.py        # Interface abstrata LLMProvider
│       ├── gemini.py      # Implementação google-genai com function calling manual
│       └── fake.py        # Provedor determinístico para testes offline
├── static/
│   ├── index.html
│   ├── styles.css
│   ├── manifest.webmanifest
│   ├── sw.js
│   ├── icon.svg
│   ├── icon-192.png
│   ├── icon-512.png
│   └── js/
│       ├── api.js
│       ├── state.js
│       ├── chat.js
│       ├── tabs.js
│       └── app.js
├── scripts/
│   ├── qr_helper.py       # QR Code UTF-8 no terminal com segno
│   └── verify_e2e.py      # Validação real com Uvicorn em subprocesso + restart
├── tests/
│   ├── conftest.py
│   ├── test_shopping.py
│   ├── test_tasks_reminders.py
│   ├── test_inventory_memory.py
│   ├── test_acceptance_8.py
│   └── test_security_auth.py
├── tools/                 # Binário portátil cloudflared.exe (ignorado no Git)
├── data/                  # Banco SQLite (ignorado no Git)
├── .env.example
├── .gitignore
├── requirements.txt
├── iniciar.ps1
├── rodar.bat
├── ARCHITECTURE.md
├── TASKS.yaml
└── README.md
```

## 3. Schema SQLite (Versão 2)
Tabela de controle `schema_migrations (version INTEGER PRIMARY KEY, applied_at TEXT NOT NULL)`:

1. `tasks`: `id`, `title`, `due_date` (`YYYY-MM-DD` ou NULL), `status` (`pending` | `done`), `notes`, `created_at`, `updated_at`, `completed_at`.
2. `reminders`: `id`, `message`, `remind_at` (ISO-8601 com offset `-03:00` / `America/Sao_Paulo`), `status` (`pending` | `done`), `created_at`, `updated_at`.
3. `shopping_items`: `id`, `name`, `name_norm`, `quantity`, `checked` (`0` | `1`), `created_at`, `updated_at`.
4. `inventory_items`: `id`, `name`, `name_norm`, `location` (`geladeira` | `freezer` | `armario` | `despensa`), `quantity` (REAL), `unit`, `updated_at`, `UNIQUE(name_norm, location)`.
5. `memories`: `id`, `topic`, `fact`, `search_text`, `created_at`, `updated_at`.
6. `chat_messages`: `id`, `role` (`user` | `assistant`), `content`, `actions_json`, `persona_id`, `created_at`.
7. `app_preferences`: `key`, `value`, `updated_at` (persiste `active_persona_id`).

## 4. Contratos de Ferramentas (Tools Tipadas — 19 Tools)
O modelo de IA **nunca** executa SQL ou shell; ele aciona apenas ferramentas registradas em `ToolRegistry` e validadas via Pydantic:

- **Compras**: `add_shopping_items`, `list_shopping_items`, `toggle_shopping_item`, `remove_shopping_item`, `clear_shopping_list` (exige `confirmed=True` para exclusão em massa).
- **Tarefas**: `create_task`, `list_tasks`, `complete_task`, `delete_task`.
- **Lembretes**: `create_reminder`, `list_reminders`, `complete_reminder`, `delete_reminder`.
- **Resumo Diário**: `get_daily_summary` (`hoje` | `amanha` | `ambos`).
- **Estoque Doméstico**: `upsert_inventory_item`, `query_inventory`, `delete_inventory_item`.
- **Memória Factual**: `save_memory`, `search_memory`, `update_memory`, `delete_memory` (observação: `update_memory` e `delete_memory` operam por `memory_id`, garantindo precisão; se incluídas todas, somam as ferramentas registradas e validadas).

*(Nota de implementação: todas as ações retornam `{ok, action, summary, data, requires_confirmation?}` para exibição transparente de pílulas de ação na UI do chat.)*

## 5. Fuso Horário (`America/Sao_Paulo`)
Todas as datas e horários usam `zoneinfo.ZoneInfo("America/Sao_Paulo")` com `tzdata`. Termos relativos como `"hoje"`, `"amanhã"` e `"às oito"` são normalizados para ISO-8601 com offset local (`-03:00`).

## 6. Segurança e Autenticação por PIN/Token
- **Bypass local estrito**: requisições só dispensam PIN quando `REQUIRE_AUTH_LOCAL=false` **e** `request.client.host` é loopback (`127.0.0.1`, `::1`, `localhost`, `testclient`) **e** não há cabeçalhos de proxy (`CF-Connecting-IP`, `X-Forwarded-For`, `Forwarded`, `X-Real-IP`) **e** esquema não é HTTPS **e** `Host` é local (`localhost`, `127.0.0.1`, `[::1]`, `testserver`).
- **Acesso externo/HTTPS (Cloudflare Tunnel no iPhone)**: exige cookie assinado HMAC-SHA256 (`assistant_session`, `HttpOnly`, `SameSite=Lax`, `Secure` quando HTTPS) obtido via `POST /api/auth/login` com `APP_PIN`, ou header `X-Access-Token` / `Authorization: Bearer`.
- **Proteção contra força bruta**: limite de 10 tentativas inválidas por IP em janela de 5 minutos (HTTP `429`).
- **Zero vazamento de segredos**: `GEMINI_API_KEY` e `APP_PIN` nunca aparecem em respostas HTTP, `/api/health` ou logs.
