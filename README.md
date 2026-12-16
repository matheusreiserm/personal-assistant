# personal-assistant

Assistente pessoal doméstico em **português do Brasil**, que roda no seu computador. Um
único processo Python (FastAPI + Uvicorn + SQLite) serve uma API REST e uma PWA
instalável no navegador do PC e no iPhone. Você conversa com ele no chat, e ele cuida da
lista de compras, das tarefas, dos lembretes, do estoque de alimentos, da memória de
fatos pessoais e dos registros de vida (hábitos, sessões de foco, métricas e notas).

O modelo de linguagem (Google Gemini) só pode acionar **ferramentas tipadas** (28 do núcleo, mais as das integrações); nunca
executa SQL nem comandos de shell. Sem chave de API o chat fica desligado, mas todas as
outras abas funcionam localmente.

## Capturas de tela

Em breve. Os arquivos previstos são `docs/screenshots/chat.png`,
`docs/screenshots/today.png`, `docs/screenshots/diagnostics.png` e
`docs/screenshots/floating-window.png`.

## Funcionalidades

- **Chat** em pt-BR com Gemini e chamada de funções. Cada ação aparece como uma pílula
  embaixo da resposta. O histórico enviado ao modelo leva linhas `[registro]` com os IDs
  das ações anteriores, para que "tira o segundo" aponte para o item certo.
- **Dois agentes e um roteador por regras.** O `geral` cuida dos pedidos domésticos, com
  todas as ferramentas. O `vida` cuida de produtividade e hábitos, com um subconjunto de
  ferramentas, o modelo de nível "deep" e um bloco de contexto com as suas regras
  pessoais e os registros de hoje. Os prefixos `/vida`, `@vida` ou `vida:` forçam o
  agente.
- **Abas:** Chat, Hoje (com o **Registro rápido**: cronômetro de foco, hábitos, métricas
  e notas), Tarefas, Compras, Estoque (geladeira, freezer, armário, despensa), Memória e
  Leitor. O botão 🩺 abre o painel de **Diagnóstico**, somente leitura.
- **Lembretes que tocam.** Um vigia em segundo plano confere a cada minuto: avisa os
  lembretes vencidos, manda o resumo do dia (padrão 8h) e o aviso de tarefas atrasadas
  (padrão 17h) e aponta problemas de saúde do sistema. O alerta de lembrete pode ser
  adiado (10 min, 1 h, amanhã 9h) ou reagendado pelo chat ("adia o lembrete do frango
  para as 20h").
- **Revisão semanal.** Uma vez por semana (padrão domingo, 19h) o servidor calcula os
  números da semana e faz uma única chamada ao modelo, sem ferramentas, para redigir a
  revisão, que se compara com a revisão anterior.
- **Confirmação no servidor.** Limpar a lista de compras nunca executa só porque o
  modelo pediu. O servidor guarda uma ação pendente e só a executa depois do botão
  **Confirmar** ou de uma resposta curta como "sim". A pendência expira em 10 minutos.
- **Registros de vida:** hábitos, minutos de foco, métricas e notas, com estatísticas
  por faixa do dia, dia da semana e sequência, números de produtividade e linha do
  tempo. O histórico pode ser importado de CSV ou JSON com
  `scripts/importar_life_log.py`.
- **Personas** num arquivo TOML: nome, apelidos, avatar, tom de fala, voz sintética e
  voz do Leitor. São duas: **Zico pelado** (padrão) e **Lule / Painho**.
- **Voz:** ditado pelo reconhecimento de fala do navegador (🎤), leitura das respostas
  com edge-tts (🔊 e **▶ Ouvir**, via `POST /api/tts`) e a aba **Leitor**, que transforma
  um texto colado em MP3 ou WAV com o Fish Audio.
- **Janela flutuante no Windows:** avatar sempre visível, com chat compacto, alertas e
  voz (Tkinter).
- **Acesso pelo iPhone** com túnel rápido do Cloudflare, QR Code no terminal e login por
  PIN.
- **Telemetria local:** cada turno com o modelo vai para `agent_runs` e `tool_calls`; o
  log rotativo `data/logs/assistant.log` guarda só metadados.

## Requisitos

- Python 3.11 ou mais novo (o CI testa 3.11 e 3.14)
- Git
- Opcional: [uv](https://docs.astral.sh/uv/), que os lançadores usam quando está instalado
- Opcional: chave da API do Google Gemini, para o chat e a revisão semanal
- Opcional: chave da API do Fish Audio, para o Leitor
- Opcional, para o iPhone: `cloudflared`

## Instalação

```bash
git clone https://github.com/matheusreiserm/personal-assistant.git
cd personal-assistant
```

### Windows

Clique duas vezes em `rodar.bat` ou rode `.\iniciar.ps1` no PowerShell. Na primeira vez,
o lançador cria o `.venv`, instala o `requirements.txt`, copia `.env.example` para `.env`
e grava nele um `APP_PIN` aleatório de 6 dígitos. Depois pergunta o modo:

| Opção | Comando | O que faz |
| --- | --- | --- |
| 1 | `.\iniciar.ps1 -Modo local` | Só o servidor, em `http://127.0.0.1:8000` |
| 2 | `.\iniciar.ps1 -Modo iphone` | Servidor + túnel HTTPS + QR Code |
| 3 | `.\iniciar.ps1 -Modo flutuante` | Servidor + janela flutuante |

O modo iPhone espera o `tools\cloudflared.exe`:

```powershell
curl.exe -L -o tools\cloudflared.exe https://github.com/cloudflare/cloudflared/releases/latest/download/cloudflared-windows-amd64.exe
```

### macOS / Linux

```bash
./iniciar.sh local     # só o servidor
./iniciar.sh iphone    # servidor + túnel HTTPS + QR Code
```

Sem modo, o script mostra um menu. Ele cria o `.venv` (com `uv`, se houver), copia o
`.env.example` para `.env` e gera o `APP_PIN` do mesmo jeito. A janela flutuante só
existe no Windows. Para o modo iPhone, instale o `cloudflared`
(`brew install cloudflared` no macOS) ou salve o binário como `tools/cloudflared`.

### Instalação manual

```bash
python -m venv .venv
source .venv/bin/activate          # Windows: .venv\Scripts\Activate.ps1
pip install -r requirements.txt    # o requirements-dev.txt acrescenta pytest e ruff
cp .env.example .env
python -m uvicorn app.main:get_uvicorn_app --factory --host 127.0.0.1 --port 8000
```

### iPhone

1. Inicie o modo iPhone e escaneie o QR Code; ele abre uma URL `https://*.trycloudflare.com`.
2. Digite o PIN mostrado no terminal (`APP_PIN` do `.env`).
3. No Safari, toque em **Compartilhar → Adicionar à Tela de Início**.

A URL do túnel rápido muda a cada início.

## Configuração

As configurações vêm do `.env` na raiz do projeto e das variáveis de ambiente; uma
variável já definida no ambiente vale mais que o `.env`. Reinicie o servidor depois de
mudar qualquer valor.

| Variável | Padrão | Descrição |
| --- | --- | --- |
| `GEMINI_API_KEY` | vazio | Chave do Gemini. Vazia desliga o chat e a revisão semanal; as abas continuam funcionando. |
| `GEMINI_MODEL` | `gemini-3.5-flash-lite` | Primeiro modelo da cadeia. |
| `GEMINI_FALLBACK_MODELS` | `gemini-3.1-flash-lite,gemini-3.8-flash` | Modelos, separados por vírgula, tentados após erro 503, 404 ou 429. Não está no `.env.example`. |
| `GEMINI_DEEP_MODEL` | vazio | Modelo dos agentes de nível "deep" (`vida`). Vazio = `GEMINI_MODEL`. |
| `APP_PIN` | vazio | PIN de acesso. Os lançadores gravam um PIN aleatório de 6 dígitos quando está vazio; se continuar vazio, o app gera um em memória na subida. |
| `SESSION_SECRET` | vazio | Chave HMAC do cookie de sessão. Vazio = chave aleatória por processo, e é preciso entrar de novo após reiniciar. Não está no `.env.example`. |
| `HOST` | `127.0.0.1` | Endereço de escuta. |
| `PORT` | `8000` | Porta. |
| `TIMEZONE` | `America/Sao_Paulo` | Fuso das datas, dos lembretes e do vigia. |
| `DB_PATH` | `data/assistant.db` | Arquivo SQLite; caminho relativo parte da raiz do projeto. Os logs ficam em `logs/` ao lado dele. |
| `REQUIRE_AUTH_LOCAL` | `false` | `true` pede o PIN também no localhost. |
| `FISH_API_KEY` | vazio | Chave do Fish Audio para o Leitor, sem o prefixo `Bearer`. |
| `FISH_MODEL` | `s2.1-pro-free` | `s2.1-pro-free` (gratuito) ou `s2.1-pro` (pago). |
| `FISH_LULA_ID` | ID do perfil Lula | Voz Fish do Painho no Leitor (32 hex). Vazio usa o ID gravado em `config/personas.toml`. |
| `FISH_ZICO_ID` | vazio | Voz Fish do Zico no Leitor (32 hex); sem ela o Leitor recusa essa voz. |
| `PERSONAS_FILE` | vazio | Outro arquivo de personas. Vazio = `config/personas.local.toml`, se existir; senão `config/personas.toml`. |
| `WATCHDOG_ENABLED` | `true` | Liga ou desliga o vigia. |
| `WATCHDOG_INTERVAL_S` | `60` | Segundos entre verificações (15 a 3600). |
| `DIGEST_HOUR` | `8` | Hora do resumo do dia (0 a 23). |
| `OVERDUE_HOUR` | `17` | Hora do aviso de tarefas atrasadas (0 a 23). |
| `PENDING_ACTION_TTL_MIN` | `10` | Minutos até uma confirmação pendente expirar (1 a 60). |
| `REVIEW_ENABLED` | `true` | Liga ou desliga a revisão semanal; ela também precisa da chave do Gemini. |
| `REVIEW_WEEKDAY` | `6` | Dia da revisão (0 = segunda, 6 = domingo). |
| `REVIEW_HOUR` | `19` | Hora da revisão (0 a 23). |
| `REVIEW_MODEL` | vazio | Modelo da revisão. Vazio = `GEMINI_DEEP_MODEL`, depois `GEMINI_MODEL`. |
| `REVIEW_MIN_EVENTS` | `5` | Mínimo de registros de vida mais tarefas concluídas na semana; abaixo dele o modelo não é chamado. |
| `RETENTION_DAYS` | `90` | Telemetria e alertas fechados mais antigos que isso são apagados uma vez por dia. `0` desliga. |
| `ASSISTANT_LLM_PROVIDER` | vazio | Vazio = Gemini; `ollama` usa o modelo local; `fake` usa o provedor determinístico offline (testes e CI). |
| `OBSIDIAN_VAULT` | vazio | Pasta do cofre do Obsidian. Vazio = detecta pelo `%APPDATA%\obsidian\obsidian.json`. |
| `SPOTIFY_CLIENT_ID` | vazio | Client ID do app do Spotify (ver Integrações). |
| `GOOGLE_CREDENTIALS_FILE` | `data/google/credentials.json` | JSON do cliente OAuth do Google. |
| `GOOGLE_TOKEN_FILE` | `data/google/token.json` | Token gravado por `scripts/conectar_google.py`. |
| `OLLAMA_BASE_URL` | `http://127.0.0.1:11434` | Endereço do Ollama. |
| `OLLAMA_MODEL` | `qwen3:4b` | Modelo local. |
| `OLLAMA_NUM_CTX` | `8192` | Janela de contexto pedida ao Ollama. |

O `iniciar.sh` também lê `ASSISTANT_PYTHON`: um Python já pronto, que dispensa o `.venv`.

## Integrações

Cada integração fica em `app/integrations/` e soma as próprias tools às do núcleo. Sem a
conexão feita, a tool responde que falta configurar e diz o quê.

- **Obsidian:** busca, lê e cria notas e acrescenta à nota do dia. Defina `OBSIDIAN_VAULT`
  no `.env`; vazio, o app acha o cofre pelo `%APPDATA%\obsidian\obsidian.json`.
- **Waze:** abre a navegação por deep link. "casa" e "trabalho" vêm das memórias com tópico
  `endereço <apelido>`.
- **Spotify:** toca, pausa, passa e volta faixa, ajusta o volume e mostra o que toca.
  Controlar a reprodução exige conta Premium. Crie um app em developer.spotify.com com o
  redirect `http://127.0.0.1:8888/callback`, ponha o Client ID em `SPOTIFY_CLIENT_ID` no
  `.env` e rode uma vez `.venv\Scripts\python.exe scripts\conectar_spotify.py`.
- **Google (Agenda, Tasks e resumo do Gmail):** no Google Cloud Console, crie um cliente
  OAuth do tipo "App para computador" e ative a Calendar API, a Tasks API e a Gmail API.
  Salve o JSON em `data/google/credentials.json` e rode uma vez
  `.venv\Scripts\python.exe scripts\conectar_google.py`. Com a conta conectada, o resumo
  diário do vigia ganha a linha da Agenda. Os caminhos mudam com `GOOGLE_CREDENTIALS_FILE`
  e `GOOGLE_TOKEN_FILE`.
- **Ollama (modelo local, opcional):** instale o Ollama, rode `ollama pull qwen3:4b` e
  ponha `ASSISTANT_LLM_PROVIDER=ollama` no `.env`. `OLLAMA_BASE_URL`, `OLLAMA_MODEL` e
  `OLLAMA_NUM_CTX` ajustam o resto.

Com o Gemini como provedor, o texto que as tools devolvem vai para o Gemini: notas do
Obsidian lidas e e-mails do Gmail resumidos saem do computador. Com o Ollama, ficam locais.

### Abrir junto com o Windows

```powershell
.\scripts\inicio_automatico.ps1             # cria o atalho na pasta Inicializar
.\scripts\inicio_automatico.ps1 -Remover    # desliga
```

No logon, `scripts/iniciar_fundo.py` sobe o servidor oculto e abre a janela flutuante. Só
roda uma instância, e fechar a janela encerra o servidor que ele subiu.

### Falar com a janela flutuante

A voz de entrada é opcional e fica fora do `requirements.txt` (~310 MB de pacotes):

```powershell
.venv\Scripts\pip install -r requirements-voz.txt
.venv\Scripts\python scripts\baixar_modelos_voz.py   # Vosk pt-BR ~31 MB + Whisper base ~142 MB
```

Três jeitos de chamar, todos em pt-BR:

- o botão 🎤 da janela;
- **Ctrl+Alt+Espaço**, de qualquer programa, mesmo com a janela recolhida;
- a palavra de ativação ("Oi Painho", "Ei Zico"…, montada dos apelidos das personas),
  ligada pelo menu da janela (botão direito). Ela troca para a persona chamada.

O pedido vai para o chat e a resposta é falada. A transcrição roda no computador
(faster-whisper); o padrão `VOICE_STT_MODEL=base` leva ~1,4 s por pedido curto, e `small`
acerta mais, mas leva ~5 s. "Painho" não existe no vocabulário do modelo Vosk pequeno:
"Oi Painho" e o atalho são mais confiáveis que "Ei Painho".

## Personas

As personas ficam em `config/personas.toml`, com os avatares em `static/avatars/`
(`zico_pelado.png` e `painho.png`):

| Persona | Apelidos no chat | Botão | Voz do Leitor |
| --- | --- | --- | --- |
| `zico_pelado` (padrão) | "zico pelado", "zico" | Zico pelado | Zico (`FISH_ZICO_ID`) |
| `lule` | "painho", "lule", "lula" | Painho | Lula (`FISH_LULA_ID`, com o ID do perfil gravado como reserva) |

Troque pelo seletor do topo, tocando no avatar ou pelo chat ("chama o Painho", "troca
pro Zico", ou uma mensagem que comece pelo apelido: "Painho, adiciona café à lista").

Para mudar nome, apelidos, tom (`style`), voz sintética (`[persona.voice]`) ou voz do
Leitor (`[persona.reader]`), edite o `config/personas.toml`; os campos estão comentados
no próprio arquivo. Ele é validado na subida: um erro de formato impede o início, e a
mensagem diz o arquivo e o campo. O `style` muda só o tom, nunca as regras, os dados ou
as ferramentas. Para testar outro conjunto sem mexer nele, aponte `PERSONAS_FILE` para
outro arquivo ou crie `config/personas.local.toml` (ignorado pelo Git), que tem
prioridade.

## Testes

```bash
pip install -r requirements-dev.txt
python -m pytest                   # 386 testes, offline, sem chave de API
python scripts/verify_e2e.py       # servidor Uvicorn real com o provedor falso, inclusive reinício
python scripts/verify_e2e.py --live-gemini   # o mesmo fluxo com o Gemini real
ruff check .
```

O CI (`.github/workflows/ci.yml`) roda `ruff check` e depois pytest e `verify_e2e.py` no
Ubuntu e no Windows, com Python 3.11 e 3.14. O `ruff format --check` ainda não é exigido.

## Próximas melhorias

A lista de melhorias pendentes, com o arquivo de cada uma, está no
[ROADMAP.md](ROADMAP.md). As notas de versão estão no [CHANGELOG.md](CHANGELOG.md), e o
desenho do sistema, no [ARCHITECTURE.md](ARCHITECTURE.md).

## Privacidade

Os seus dados ficam num arquivo SQLite local. Um texto só sai do computador quando você
usa uma função que depende de um provedor externo:

- **Google Gemini:** mensagens do chat, histórico recente, resultados das ferramentas e,
  na revisão semanal, os números calculados da semana, a linha do tempo e as suas regras
  salvas.
- **Gemini, também pelas integrações:** notas do Obsidian lidas e e-mails do Gmail
  resumidos entram na conversa e seguem para o Gemini (não com o Ollama).
- **Fish Audio:** o texto colado no Leitor, quando você toca em **Gerar áudio**.
- **Microsoft, via edge-tts:** o texto das respostas, quando a voz está ligada ou você
  toca em **▶ Ouvir**.
- **Cloudflare:** todo o tráfego entre o celular e o PC, quando você usa o túnel do iPhone.

Valem os termos de cada provedor. Deixe as chaves vazias, ou não use a função, para
manter tudo local.

## Uso pessoal

Projeto pessoal de [@matheusreiserm](https://github.com/matheusreiserm), sem licença de
uso para terceiros.
