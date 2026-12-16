# Arquitetura — personal-assistant

Este documento descreve o código da versão 0.1.0. Quando mudar um comportamento descrito
aqui, atualize a seção correspondente no mesmo commit.

## 1. Visão geral

Um único processo Python serve a API e a PWA, sem etapa de build no frontend, sem
Node.js e sem Docker.

- **Servidor:** FastAPI + Uvicorn (`app.main:get_uvicorn_app --factory`), por padrão em
  `127.0.0.1:8000`.
- **Frontend:** PWA em HTML, CSS e JavaScript puro (ES Modules) em `static/`, com
  `manifest.webmanifest`, ícones e `sw.js` (network-first).
- **Banco:** SQLite local (`data/assistant.db`), com `journal_mode=WAL`,
  `foreign_keys=ON`, consultas sempre parametrizadas e migrações numeradas.
- **IA desacoplada:** interface `LLMProvider` (`app/llm/base.py`), com `GeminiProvider`
  (`google-genai`, chamada de funções manual, até 5 rodadas de tools por turno) e
  `FakeLLMProvider` (determinístico, usado nos testes e com
  `ASSISTANT_LLM_PROVIDER=fake`).
- **Abas locais:** Hoje, Tarefas, Compras, Estoque, Memória e o Registro rápido usam
  rotas REST diretas, sem chamar a IA.
- **Vigia:** tarefa em segundo plano dentro do servidor que gera alertas por regras
  fixas; só a revisão semanal chama o modelo.
- **Voz:** `POST /api/tts` sintetiza MP3 com edge-tts; a aba Leitor usa o Fish Audio
  (`app/routes/reader.py`); a janela flutuante do Windows fala com edge-tts e, na
  falha, com a voz offline do Windows (SAPI).

## 2. Estrutura de arquivos

```text
personal-assistant/
├── app/
│   ├── config.py           # Settings: .env + ambiente, limites de cada variável
│   ├── db.py               # Conexão SQLite, SCHEMA_SQL_V1 e MIGRATIONS (2–6)
│   ├── auth.py             # PIN, cookie HMAC, bypass local estrito e RateLimiter
│   ├── personas.py         # Carga e validação do TOML de personas, avatares e chamados
│   ├── voice.py            # edge-tts (MP3) e fala da janela flutuante (winmm/SAPI)
│   ├── voice_input.py      # Voz de entrada opcional: Vosk (ativação), webrtcvad, faster-whisper
│   ├── desktop_widget.py   # Janela flutuante always-on-top (Tkinter + Pillow), só Windows
│   ├── schemas.py          # Modelos Pydantic v2 da API e das tools
│   ├── services.py         # Regras de negócio e SQL de compras, tarefas, lembretes,
│   │                       # estoque, memória, chat, preferências e pendências
│   ├── lifelog.py          # Registros de vida, estatísticas, linha do tempo e importação
│   ├── tools.py            # Registro das tools (28 do núcleo + integrações) e ToolExecutor (trava de confirmação)
│   ├── telemetry.py        # agent_runs, tool_calls, InstrumentedExecutor e log rotativo
│   ├── watchdog.py         # Vigia: regras, revisão semanal, retenção e laço do lifespan
│   ├── main.py             # create_app(), lifespan, estáticos e avatares
│   ├── integrations/       # Um módulo por serviço (obsidian, waze, spotify, google) + _google_auth.py
│   ├── agents/
│   │   ├── orchestrator.py   # Turno: persona -> pendência -> roteador -> agente -> provedor
│   │   ├── router.py         # Roteador por regras (sem modelo)
│   │   ├── specs.py          # AgentSpec, AGENTS, composição do prompt e validação
│   │   ├── vida.py           # Contexto extra do agente "vida" (regras e resumo de hoje)
│   │   ├── confirmations.py  # Confirmar/cancelar pendências sem chamar o modelo
│   │   └── prompts/          # geral.md, vida.md, revisao_semanal.md
│   ├── routes/
│   │   ├── api.py          # Rotas /api/*
│   │   └── reader.py       # /api/reader/speech (Fish Audio)
│   └── llm/
│       ├── base.py         # LLMProvider, TurnContext, ChatTurnResult
│       ├── gemini.py       # GeminiProvider com cadeia de modelos e fallback
│       ├── ollama.py       # OllamaProvider: modelo local opcional (ASSISTANT_LLM_PROVIDER=ollama)
│       └── fake.py         # Provedor determinístico offline
├── config/
│   └── personas.toml       # Personas Zico pelado e Lule/Painho (um personas.local.toml opcional fica fora do Git)
├── static/
│   ├── index.html, styles.css, manifest.webmanifest, sw.js, ícones
│   ├── avatars/            # zico_pelado.png e painho.png
│   └── js/                 # api, state, chat, tabs, alerts, reader, app
├── scripts/
│   ├── conectar_google.py    # Login OAuth único (Agenda, Tasks, Gmail)
│   ├── conectar_spotify.py   # Login PKCE único do Spotify
│   ├── iniciar_fundo.py      # Servidor oculto + janela flutuante, instância única
│   ├── inicio_automatico.ps1 # Atalho na pasta Inicializar (-Remover desliga)
│   ├── importar_life_log.py  # Importação de registros de vida (CSV/JSON)
│   ├── qr_helper.py          # QR Code no terminal (segno)
│   └── verify_e2e.py         # Validação com Uvicorn real, auth e reinício
├── tests/                  # 17 arquivos test_*.py, conftest.py e fixtures/personas.toml
├── .github/                # CI, modelos de issue e de pull request
├── tools/                  # cloudflared (ignorada pelo Git)
├── data/                   # Banco e logs/assistant.log (ignorada pelo Git)
├── iniciar.ps1, rodar.bat  # Lançador do Windows (local, iphone, flutuante)
├── iniciar.sh              # Lançador do macOS/Linux (local, iphone)
├── requirements.txt        # Dependências de execução
├── requirements-dev.txt    # + pytest e ruff
└── pyproject.toml          # Metadados, ruff e pytest
```

## 3. Schema SQLite (versão 6) e migrações

`init_db()` roda `SCHEMA_SQL_V1` (idempotente, `CREATE ... IF NOT EXISTS`) e depois
`apply_migrations()`, que aplica em ordem as entradas de `MIGRATIONS` com número maior
que `MAX(version)` em `schema_migrations`.

- Não edite `SCHEMA_SQL_V1` para mudar o schema; acrescente a migração seguinte (`7`, …).
- Cada migração roda numa transação própria (`BEGIN` explícito) junto com o registro da
  versão; se falhar, nada fica gravado. Use `conn.execute`, nunca `executescript` (ele
  faz `COMMIT` implícito).
- `SCHEMA_VERSION = max(MIGRATIONS)`. Migrações: **2** acrescenta
  `chat_messages.persona_id` a bancos antigos; **3** cria `agent_runs` e `tool_calls` e
  as colunas `agent_id` e `is_error` de `chat_messages`; **4** cria `alerts` e
  `pending_actions`; **5** cria `life_log`; **6** reconstrói `alerts` sem o `CHECK` de
  `rule` (cópia, troca de tabela e preservação do contador do `AUTOINCREMENT`).

Tabelas (todas as datas em ISO-8601; as locais com offset do fuso configurado):

1. `schema_migrations`: `version` (PK), `applied_at`.
2. `tasks`: `id`, `title`, `due_date` (`YYYY-MM-DD` ou NULL), `status` (`pending` |
   `done`), `notes`, `created_at`, `updated_at`, `completed_at`.
3. `reminders`: `id`, `message`, `remind_at`, `status` (`pending` | `done`),
   `created_at`, `updated_at`.
4. `shopping_items`: `id`, `name`, `name_norm`, `quantity` (texto), `checked` (`0` |
   `1`), `created_at`, `updated_at`.
5. `inventory_items`: `id`, `name`, `name_norm`, `location` (`geladeira` | `freezer` |
   `armario` | `despensa`), `quantity` (REAL), `unit`, `updated_at`,
   `UNIQUE(name_norm, location)`.
6. `memories`: `id`, `topic`, `fact`, `search_text` (normalizado), `created_at`,
   `updated_at`.
7. `chat_messages`: `id`, `role` (`user` | `assistant`), `content`, `actions_json`,
   `persona_id`, `agent_id` (vazio em trocas de persona), `is_error` (`1` = resposta que
   não veio do modelo), `created_at`.
8. `app_preferences`: `key` (PK), `value`, `updated_at`. Guarda `active_persona_id`,
   `watchdog_last_tick`, `weekly_review_attempts` e `retention_last_run`.
9. `agent_runs`: uma linha por turno que chega ao modelo, por tick do vigia com alerta
   novo ou falha, e por revisão semanal. `started_at`, `finished_at`, `trigger` (`chat` |
   `watchdog`), `persona_id`, `agent_id`, `route_reason`, `model_requested` (vazio =
   padrão do provedor), `model_used`, `status` (`running` | `ok` | `error` |
   `not_configured`), `rounds`, `latency_ms`, `error`, `user_message_id`,
   `assistant_message_id`.
10. `tool_calls`: `run_id` (FK, `ON DELETE CASCADE`), `tool`, `args_json` (até 2000
    caracteres), `ok`, `summary`, `latency_ms`, `created_at`.
11. `alerts`: `rule`, `dedupe_key` (**única**), `title`, `message`, `ref_type`/`ref_id`
    (lembrete), `status` (`pending` | `acked` | `dismissed` | `snoozed`), `created_at`,
    `closed_at`. Desde a migração 6, `rule` é validada em Python
    (`watchdog.ALERT_RULES`: `reminder_due`, `tasks_overdue`, `daily_digest`, `health`,
    `weekly_review`); `insert_alerts` recusa regra desconhecida antes de gravar. Chaves:
    `reminder:{id}:{remind_at}`, `tasks_overdue:{data}`, `daily_digest:{data}`,
    `health:{problema}:{data}`, `weekly_review:{ano}-W{semana}`. Ao reagendar um
    lembrete, as chaves dos alertas dele ganham o sufixo `:fechado:{id}`, para que o
    mesmo horário possa tocar de novo.
12. `pending_actions`: `tool`, `args_json` (já com `confirmed=true`), `summary`,
    `status` (`pending` | `confirmed` | `cancelled` | `expired`), `resolution`
    (`mensagem`, `botão`, `recusa`, `nova mensagem`, `substituída`, `prazo`),
    `result_summary`, `run_id`, `created_at`, `expires_at`, `resolved_at`.
13. `life_log`: `kind` (`habit` | `focus` | `metric` | `note`), `name`, `name_norm`,
    `value` (REAL), `unit`, `note`, `occurred_at`, `source` (`chat` | `tab` | `import`),
    `import_key` (UNIQUE, NULL fora da importação), `created_at`.

## 4. Ferramentas tipadas (28 do núcleo + 18 das integrações)

O modelo **nunca** executa SQL ou shell: só aciona tools do `ToolExecutor`, com
argumentos validados por Pydantic. Toda tool devolve
`{ok, action, summary, data, requires_confirmation?}`, que a interface mostra como
pílulas. Chamada fora do registro volta com `ok=false`.

- **Compras (5):** `add_shopping_items`, `list_shopping_items`, `toggle_shopping_item`,
  `remove_shopping_item`, `clear_shopping_list` (`needs_confirmation`, seção 9).
- **Tarefas (4):** `create_task`, `list_tasks`, `complete_task`, `delete_task`.
- **Lembretes (5):** `create_reminder`, `list_reminders`, `complete_reminder`,
  `delete_reminder`, `reschedule_reminder` (a mesma função de serviço do botão de adiar).
- **Resumo (1):** `get_daily_summary` (`hoje` | `amanha` | `ambos`).
- **Estoque (3):** `upsert_inventory_item`, `query_inventory`, `delete_inventory_item`.
- **Memória (4):** `save_memory`, `search_memory`, `update_memory`, `delete_memory`
  (as duas últimas por `memory_id`).
- **Registros de vida (6):** `log_life_entry`, `list_life_entries`, `delete_life_entry`,
  `get_life_stats`, `get_productivity_stats`, `get_activity_timeline`.

- **Integrações (18):** Obsidian (`obsidian_search`, `obsidian_read`, `obsidian_create_note`,
  `obsidian_append_daily`), Waze (`waze_navigate`), Spotify (`spotify_play`, `spotify_pause`,
  `spotify_next`, `spotify_previous`, `spotify_now_playing`, `spotify_volume`) e Google
  (`google_calendar_list`, `google_calendar_create`, `google_calendar_delete`,
  `google_tasks_list`, `google_tasks_add`, `google_tasks_complete`, `gmail_summary`).

**Descoberta automática.** Cada módulo de `app/integrations/` expõe `TOOLS: list[ToolSpec]`;
`build_default_registry()` soma essas listas às 28 do núcleo, sem lista central a editar
(46 tools no total). A tool de uma integração sem credencial continua registrada e
devolve `ok=false` explicando o que configurar (variável do `.env` ou script
`scripts/conectar_*.py`), em vez de sumir do registro.

Toda tool nova do núcleo é tipada em `app/schemas.py`, registrada em
`build_default_registry()` e listada aqui; uma integração nova só precisa de um módulo em
`app/integrations/`.

## 5. Datas e fuso

Datas e horários usam `ZoneInfo(TIMEZONE)` (padrão `America/Sao_Paulo`, com `tzdata`).
Termos como "hoje", "amanhã", "às oito", "ontem à noite" e `DD/MM` são convertidos em
ISO-8601 com offset local (`services.parse_pt_date`, `parse_pt_remind_at` e
`lifelog.parse_occurred_at`). Registros de vida não aceitam data futura (tolerância de
5 minutos).

## 6. Segurança e autenticação

- **Sem PIN só no localhost estrito:** `REQUIRE_AUTH_LOCAL=false` **e** cliente
  loopback (`127.0.0.1`, `::1`, `localhost`, `testclient`) **e** nenhum cabeçalho de
  proxy (`CF-Connecting-IP`, `X-Forwarded-For`, `Forwarded`, `X-Real-IP`) **e** esquema
  não HTTPS **e** `Host` local.
- **Demais acessos (túnel do iPhone):** cookie `assistant_session` (HMAC-SHA256 com
  `SESSION_SECRET`, `HttpOnly`, `SameSite=Lax`, `Secure` em HTTPS, 7 dias) obtido em
  `POST /api/auth/login` com o `APP_PIN`, ou cabeçalho `X-Access-Token` /
  `Authorization: Bearer`.
- **Força bruta:** 10 tentativas inválidas por IP em 5 minutos bloqueiam o login com
  HTTP 429 (`RateLimiter` em memória; o IP vem de `CF-Connecting-IP`, depois
  `X-Forwarded-For`, depois o cliente).
- **Segredos:** `GEMINI_API_KEY`, `FISH_API_KEY` e `APP_PIN` nunca aparecem em respostas,
  em `/api/health` nem no log.
- Avatares são servidos só de dentro de `static/avatars/` (caminho resolvido e conferido).

## 7. Contrato do provedor de LLM

`LLMProvider.respond(user_message, history, executor, *, context=None) -> ChatTurnResult`

- **Tools:** o modelo recebe exatamente as tools do `executor`. Um
  `ToolExecutor(settings, registry=subconjunto)` limita o que pode ser declarado e
  executado; a revisão semanal usa `registry={}`.
- **`TurnContext`:** `system_instruction` substitui o prompt padrão e `model` entra como
  primeiro modelo da cadeia (os `GEMINI_FALLBACK_MODELS` continuam valendo). Campos
  `None` mantêm o padrão.
- **`ChatTurnResult`:** `reply`, `configured`, `actions` e, para a telemetria,
  `model_used`, `rounds` e `error` (mensagem técnica com a chave mascarada). Com
  `error` preenchido, `reply` traz o aviso amigável.
- **Fallback:** erros 503/404/429 (ou `UNAVAILABLE`, `NOT_FOUND`, `RESOURCE_EXHAUSTED`)
  passam para o próximo modelo da cadeia.
- **Histórico:** mensagens seguidas do mesmo papel são unidas num único `Content`.

## 8. Personas, agentes e roteador

**Personas** (`app/personas.py`) decidem quem fala e com que tom. As do projeto são
`zico_pelado` (padrão) e `lule` ("Painho"), definidas em `config/personas.toml`, com os
avatares em `static/avatars/` e a voz Lula do Leitor (`FISH_LULA_ID`, com o ID do perfil
gravado como reserva). O arquivo é escolhido
nesta ordem: variável de ambiente `PERSONAS_FILE` → chave `PERSONAS_FILE` do `.env` →
`config/personas.local.toml` → `config/personas.toml`. Campos: `id`, `name`, `label`,
`aliases`, `avatar`, `initials`, `style`, `[persona.voice]` (`rate`, `pitch`,
`sapi_rate`, `sapi_pitch`, `edge_voice`, `edge_rate`, `edge_pitch`) e
`[persona.reader]` (`label`, `voice_env`, `voice_id`). Chave desconhecida, id inválido
ou apelido repetido impedem a subida com mensagem que cita o arquivo. Os chamados no
chat ("chama a …", "oi …", "…, adiciona café") são casados sem acento sobre os
apelidos; uma mensagem que só troca a persona é respondida localmente.

**Agentes** (`app/agents/specs.py`) decidem prompt, tools e nível de modelo:

| Agente | Tools | Modelo | Contexto extra |
| --- | --- | --- | --- |
| `geral` (padrão) | todas (28 do núcleo + 18 das integrações) | `fast` (`GEMINI_MODEL`) | — |
| `vida` | 11: as 6 de registros de vida, `list_tasks`, `get_daily_summary`, `list_reminders`, `search_memory`, `save_memory` | `deep` (`GEMINI_DEEP_MODEL`, se houver) | `vida_context`: regras pessoais (memórias com tópico "regra…") e resumo de hoje, marcados como dados |

O prompt do turno segue sempre a ordem: regras base → prompt do agente
(`prompts/<agente>.md`) → contexto extra → estilo da persona (com o aviso de que o
estilo muda só o tom). `validate_agents()` roda na subida e falha se um agente citar
tool ou prompt inexistente.

**Roteador** (`app/agents/router.py`), sem chamar o modelo: (1) prefixo explícito
`/id texto`, `@id texto` ou `id: texto`; (2) primeira regra de `ROUTE_RULES` que casar no
texto normalizado (registro de duração ou hábito, balanço do período, "o que fiz",
produtividade e hábitos, estatísticas, decisão na hora, período recente, regra pessoal);
(3) `geral`. Pedidos domésticos claros (lista de compras, "me lembra", criar tarefa,
geladeira/estoque) ficam no `geral` mesmo quando citam palavras do `vida`. O motivo vai
para `agent_runs.route_reason`. `GET /api/agents` lista os agentes; a PWA mostra o selo
do agente em cada resposta.

## 9. Fluxo de um turno e confirmação no servidor

`POST /api/chat` chama `run_chat_turn()` (`app/agents/orchestrator.py`):

1. Detecta troca de persona ou chamado e grava a persona ativa.
2. Se houver pendência ativa: "sim"/"não" curtos a resolvem sem chamar o modelo; outra
   mensagem a cancela (`nova mensagem`) e o turno segue.
3. Mensagem que só troca a persona: resposta local, sem modelo e sem execução.
4. Roteador escolhe o agente; monta o `TurnContext`; lê o histórico (últimas 12
   mensagens) com `for_llm=True`; salva a mensagem do usuário; abre a execução em
   `agent_runs`.
5. Chama o provedor com um `InstrumentedExecutor`, que grava cada chamada em
   `tool_calls`.
6. Salva a resposta (`is_error=1` quando o status não é `ok`), fecha a execução e
   devolve `reply`, `actions`, `persona`, `agent_id` e `pending_action`.

**Histórico para o modelo:** omite respostas com `is_error=1` e acrescenta a cada
resposta uma linha `[registro]` com as tools do turno e os IDs devolvidos (até 5 IDs por
ação, 300 caracteres por linha). As regras base proíbem o modelo de escrever essas
linhas e o orquestrador remove qualquer `[registro]` da resposta. `GET /api/chat`
devolve o texto sem elas.

**Confirmação** (tools com `needs_confirmation`; hoje só `clear_shopping_list`):

1. Sem `trusted=True`, o `ToolExecutor` força `confirmed=False`, roda a prévia e grava
   uma `pending_action` com os argumentos prontos e prazo de `PENDING_ACTION_TTL_MIN`.
   Só existe uma pendente por vez; a anterior vira `substituída`.
2. **Botão** (`POST /api/pending-actions/{id}/confirm` ou `/cancel`) ou **resposta
   curta** (até 4 palavras, começando por "sim", "pode", "confirmo", "ok"… sem ressalvas
   como "mas" ou "espera"; recusa com "não", "cancela", "deixa"…). A execução passa pelo
   `InstrumentedExecutor` com `route_reason="confirmação (…)"`.
3. Vencido o prazo, a pendência vira `expired` (conferido a cada leitura e a cada tick).
4. A resolução é um `UPDATE … WHERE status='pending'`: a ação nunca executa duas vezes.

## 10. Vigia

`app/watchdog.py` roda no `lifespan` (`asyncio.to_thread(tick)` a cada
`WATCHDOG_INTERVAL_S`; o primeiro tick é na subida, para recuperar o que venceu com o
app desligado). `Settings.from_env()` liga o vigia por padrão; o dataclass `Settings`
nasce com vigia, revisão e retenção desligados, o que mantém os testes determinísticos.

- **Regras puras** (dados + relógio → rascunhos):
  - `reminder_due`: lembrete pendente cujo horário chegou; acrescenta "(era para HH:MM)"
    se atrasou mais de 15 min.
  - `tasks_overdue`: um alerta por dia a partir de `OVERDUE_HOUR`.
  - `daily_digest`: a partir de `DIGEST_HOUR`, em ordem fixa: atrasadas → para hoje →
    lembretes de hoje → linha "Sistema: …" (até 5 itens por seção).
  - `health`: ≥3 turnos de chat na última hora com ≥50 % de erro, ou turno parado em
    `running` há mais de 10 min (o vigia o fecha como erro). IA sem chave aparece no
    resumo, mas não gera alerta.
- **Idempotência:** `INSERT OR IGNORE` sobre `dedupe_key`. Cada regra roda isolada; um
  tick com alerta novo ou falha vira execução do agente `vigia` (`trigger='watchdog'`).
- **Manutenção no tick:** expira pendências, fecha execuções travadas e grava
  `watchdog_last_tick`.
- **Fechamento:** OK num alerta de lembrete conclui o lembrete; concluir, apagar ou
  reagendar um lembrete (aba, tool ou botão) fecha o alerta dele.
- **Adiar:** `POST /api/alerts/{id}/snooze` com `preset` = `10min` | `1h` | `amanha_9h`
  chama `services.reschedule_reminder`, a mesma função da tool `reschedule_reminder`.
- **Revisão semanal** (`weekly_review`, depois das regras para não atrasar lembretes):
  roda a partir de `REVIEW_WEEKDAY`/`REVIEW_HOUR` da semana ISO, se `REVIEW_ENABLED` e o
  provedor estiver configurado. O servidor monta o pacote (estatísticas de 7 dias,
  foco, hábitos, produtividade, linha do tempo de até 60 eventos, regras do usuário e a
  revisão anterior), corta o JSON em 12 000 caracteres e faz **uma** chamada sem tools
  com `prompts/revisao_semanal.md`. O prompt exige números só do pacote, autoavaliação
  contra a revisão anterior e até 3 recomendações. Modelo: `REVIEW_MODEL`, senão
  `GEMINI_DEEP_MODEL`, senão o padrão. Abaixo de `REVIEW_MIN_EVENTS` (registros de vida
  mais tarefas concluídas) o modelo não é chamado. Até 3 tentativas por semana, com 1 h
  entre elas. A execução fica em `agent_runs` com o agente `vida`. Semana perdida com o
  app desligado não é recuperada.
- **Retenção** (uma vez por dia, `RETENTION_DAYS` > 0): apaga `agent_runs` mais antigas
  que o limite (com as `tool_calls`, por cascata), alertas fechados mais antigos que o
  limite (menos as revisões semanais) e `pending_actions` resolvidas há mais de 30
  dias. Sem `VACUUM`.
- **Entrega:** `GET /api/alerts` devolve os pendentes com os lembretes vencidos primeiro
  e o resto em ordem de chegada (a faixa e o cartão mostram o primeiro da lista); a PWA
  mostra a faixa no topo e o marcador na aba Hoje; a janela flutuante mostra um cartão e
  o selo "⏰ N alertas". Ambas consultam a cada 30 s (com o tick de 60 s, um alerta pode
  levar até ~1,5 min para aparecer), anunciam cada alerta uma vez e só falam lembretes,
  atrasadas e resumo.

## 11. Registros de vida

`app/lifelog.py` é só camada de dados. Tipos: `habit` (valor padrão 1), `focus`
(minutos, de 1 a 720, unidade "min"), `metric` (valor obrigatório) e `note` (sem valor).
Origens: `chat` (tool), `tab` (Registro rápido da aba Hoje) e `import`.

- **Estatísticas** (`life_stats`, 7/30/90 dias): contagem, total e média, dias ativos,
  sequência atual e melhor, por dia da semana, por faixa do dia (madrugada, manhã,
  tarde, noite), melhor faixa, faixas vazias, os 10 nomes mais frequentes e
  `enough_data` (≥5 registros). Uma sessão de foco conta inteira na faixa em que começou.
- **Produtividade** (`productivity_stats`): tarefas criadas, concluídas (a taxa pode
  passar de 1), pendentes e atrasadas, lembretes, adiamentos e minutos de foco.
- **Linha do tempo** (`activity_timeline`, 1 a 90 dias, até 500 eventos): tarefas,
  lembretes, memórias e registros de vida em ordem cronológica.
- **Hoje** (`today_snapshot`): foco, hábitos feitos, última métrica de cada nome e
  número de notas.
- **Importação** (`import_entries` e `scripts/importar_life_log.py ARQUIVO [--db] [--dry-run]`):
  CSV (`;` ou `,`) ou JSON; sem `import_key`, a chave é o sha1 de
  `kind|nome normalizado|valor|occurred_at`, então reimportar não duplica.

## 12. Telemetria e diagnóstico

- `agent_runs` e `tool_calls` (seção 3); `GET /api/runs?limit=50` (1–200) devolve as
  últimas execuções com suas chamadas.
- `data/logs/assistant.log`: rotativo, 1 MB × 3, ao lado do banco, **só metadados**
  (execução, agente, persona, status, modelo, tools, tempos, migrações, trocas de modelo
  no fallback). Texto das mensagens e argumentos das tools ficam só no SQLite.
- Falha ao gravar telemetria vai para o log e não interrompe o turno.
- `GET /api/diagnostics` (painel 🩺, somente leitura): saúde (`health_snapshot` +
  problemas), alertas pendentes e os últimos 20 turnos.

## 13. Rotas da API

Todas sob `/api` exigem autenticação (seção 6), exceto `health` e `auth/*`.

| Grupo | Rotas |
| --- | --- |
| Sistema | `GET /health`, `GET /auth/status`, `POST /auth/login`, `POST /auth/logout`, `GET /runs`, `GET /diagnostics` |
| Personas e voz | `GET /personas`, `PUT /personas/active`, `POST /tts`, `POST /reader/speech` |
| Chat e agentes | `GET /chat`, `POST /chat`, `GET /agents`, `POST /pending-actions/{id}/confirm`, `POST /pending-actions/{id}/cancel` |
| Alertas | `GET /alerts?status=pending\|all`, `POST /alerts/{id}/ack`, `POST /alerts/{id}/dismiss`, `POST /alerts/{id}/snooze` |
| Compras | `GET /shopping`, `POST /shopping`, `PATCH /shopping/{id}`, `DELETE /shopping/{id}`, `POST /shopping/clear` |
| Hoje e tarefas | `GET /today`, `GET /tasks`, `POST /tasks`, `PATCH /tasks/{id}`, `DELETE /tasks/{id}` |
| Lembretes | `GET /reminders`, `POST /reminders`, `PATCH /reminders/{id}`, `DELETE /reminders/{id}` |
| Estoque | `GET /inventory`, `POST /inventory`, `PATCH /inventory/{id}`, `DELETE /inventory/{id}` |
| Memória | `GET /memory`, `POST /memory`, `PATCH /memory/{id}`, `DELETE /memory/{id}` |
| Registros de vida | `GET /lifelog`, `POST /lifelog`, `GET /lifelog/stats`, `GET /lifelog/productivity`, `GET /lifelog/timeline`, `GET /lifelog/today`, `DELETE /lifelog/{id}` |

Fora de `/api`: `/` (PWA), `/manifest.webmanifest`, `/sw.js`, `/avatars/{arquivo}` e o
alias `/static/avatars/{arquivo}`.

**Leitor:** `POST /api/reader/speech` recebe um trecho de até 500 caracteres, a persona
(id ou apelido), a velocidade (0,5 a 2) e o formato. O ID da voz vem da variável
`voice_env` da persona (ou de `voice_id`); o servidor pede PCM ao Fish Audio e devolve
PCM ou MP3 (via `imageio-ffmpeg`). O navegador junta os trechos num único arquivo.
Ordem dos erros, sem chamar a rede: persona sem voz do Leitor → 400; `FISH_API_KEY` ou
`FISH_MODEL` ausente/inválido → 503; ID da voz ausente ou fora do formato (32 hex) → 400.

## 14. Configuração

`Settings.from_env()` (`app/config.py`) lê o `.env` da raiz sem sobrescrever o ambiente
e limita os inteiros às faixas válidas (valor inválido vira o padrão). A tabela completa
de variáveis, padrões e faixas está no [README.md](README.md#configuração). Exceção
conhecida: `app/routes/reader.py` lê `FISH_API_KEY` e `FISH_MODEL` direto do ambiente.

## 15. Frontend

Módulos em `static/js/`:

- `api.js`: cliente `fetch` de todas as rotas e `AuthRequiredError` (401 abre o PIN).
- `state.js`: estado compartilhado (aba ativa, personas, voz ligada, nomes dos agentes).
- `chat.js`: chat, pílulas de ação, Confirmar/Cancelar, selo do agente, microfone (Web
  Speech API), fala via `/api/tts` com recurso ao `speechSynthesis` do navegador.
- `tabs.js`: abas Hoje (com Registro rápido e cronômetro de foco), Tarefas, Compras,
  Estoque, Memória e o painel de Diagnóstico.
- `alerts.js`: faixa de alertas, marcador da aba Hoje, adiar e fala sem repetição.
- `reader.js`: aba Leitor (divisão em trechos, geração e junção do áudio).
- `app.js`: inicialização, PIN, seletor de persona e navegação.

`sw.js` usa network-first com versionamento, então trocar um avatar ou um arquivo não
exige limpar o cache.

## 16. Execução e testes

- **Windows:** `rodar.bat` → `iniciar.ps1 [-Modo local|iphone|flutuante]`. Cria o
  `.venv` (com `uv`, se houver), o `.env` e o `APP_PIN`; o modo iPhone usa
  `tools\cloudflared.exe` e mostra o QR Code; o modo flutuante abre
  `python -m app.desktop_widget`.
- **macOS/Linux:** `iniciar.sh [local|iphone]`; `cloudflared` no PATH ou em
  `tools/cloudflared`. A janela flutuante não existe fora do Windows.
- **Testes:** `python -m pytest` (386 testes, offline, sem chave; provedor falso e banco
  temporário) e `python scripts/verify_e2e.py` (Uvicorn real, 8 comandos, auth externo e
  persistência após reinício; `--live-gemini` usa o Gemini real).
- **Lint:** `ruff check .` (regras em `pyproject.toml`). `ruff format` ainda não foi
  aplicado ao código e não é exigido.
- **CI** (`.github/workflows/ci.yml`): job de lint e matriz Ubuntu/Windows × Python
  3.11/3.14 com pytest e `verify_e2e.py`.
