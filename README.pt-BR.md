# personal-assistant

[Read in English](README.md)

Assistente pessoal doméstico em **português do Brasil**, que roda no seu computador. Um
único processo Python (FastAPI + Uvicorn + SQLite) serve uma API REST e uma PWA
instalável no navegador do PC e no iPhone. Você conversa com ele no chat, e ele cuida da
lista de compras, das tarefas, dos lembretes, do estoque de alimentos, da memória de
fatos pessoais e dos registros de vida (hábitos, sessões de foco, métricas e notas).

O modelo de linguagem (Google Gemini) só pode acionar **28 ferramentas tipadas**; nunca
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
  voz do Leitor. O repositório traz uma persona neutra; as suas ficam num arquivo local,
  ignorado pelo Git.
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
| `FISH_VOICE_ID` | vazio | ID de 32 hex da voz Fish da persona padrão no Leitor (o `voice_env` dela). |
| `PERSONAS_FILE` | vazio | Arquivo de personas. Vazio = `config/personas.local.toml`, se existir; senão `config/personas.toml`. |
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
| `ASSISTANT_LLM_PROVIDER` | vazio | `fake` usa o provedor determinístico offline (testes e CI). |

O `iniciar.sh` também lê `ASSISTANT_PYTHON`: um Python já pronto, que dispensa o `.venv`.

## Personas

O `config/personas.toml` é o padrão versionado: tem uma persona neutra, `assistente`, e
documenta todos os campos. Para usar personas próprias sem mexer nele, crie
`config/personas.local.toml`, ignorado pelo Git. O arquivo encontrado substitui o padrão
(eles não se somam), então coloque nele todas as personas que quiser:

```toml
default = "assistente"

[[persona]]
id = "assistente"            # obrigatório: a-z, 0-9 e _, até 40 caracteres
name = "Assistente"          # obrigatório: nome no chat e no topo

[[persona]]
id = "tia_marta"
name = "Tia Marta"
label = "Marta"                    # rótulo curto dos botões de troca
aliases = ["tia marta", "marta"]   # "Marta, adiciona café à lista"
avatar = "tia_marta"               # static/avatars/tia_marta.png|.webp|.jpg|.jpeg
initials = "TM"                    # mostradas quando não há imagem
style = "Fala de um jeito caloroso e paciente, com frases curtas."

[persona.voice]                    # voz sintética (chat e janela flutuante)
edge_voice = "pt-BR-FranciscaNeural"
edge_rate = "-5%"

[persona.reader]                   # opcional: voz na aba Leitor
label = "Tia Marta"
voice_env = "FISH_TIA_MARTA_ID"    # variável do .env com o ID de 32 hex da voz
```

Ordem de busca do arquivo:

1. variável de ambiente `PERSONAS_FILE`;
2. chave `PERSONAS_FILE` do `.env`;
3. `config/personas.local.toml`;
4. `config/personas.toml`.

O arquivo é validado na subida; um erro de formato impede o início, e a mensagem diz o
arquivo e o campo. O `style` muda só o tom, nunca as regras, os dados ou as ferramentas.
Os avatares ficam em `static/avatars/`, ignorada pelo Git.

Troque de persona pelo seletor do topo ou pelo chat ("chama a Marta", ou uma mensagem
que comece pelo apelido). Use no Leitor apenas vozes que você tem direito de usar.

## Testes

```bash
pip install -r requirements-dev.txt
python -m pytest                   # 322 testes, offline, sem chave de API
python scripts/verify_e2e.py       # servidor Uvicorn real com o provedor falso, inclusive reinício
python scripts/verify_e2e.py --live-gemini   # o mesmo fluxo com o Gemini real
ruff check .
```

O CI (`.github/workflows/ci.yml`) roda `ruff check` e depois pytest e `verify_e2e.py` no
Ubuntu e no Windows, com Python 3.11 e 3.14. O `ruff format --check` ainda não é exigido.

## Roadmap

Veja o [ROADMAP.md](ROADMAP.md) (em inglês), com tarefas para começar e itens maiores. As
notas de versão estão no [CHANGELOG.md](CHANGELOG.md), e o desenho do sistema, no
[ARCHITECTURE.md](ARCHITECTURE.md).

## Privacidade

Os seus dados ficam num arquivo SQLite local. Um texto só sai do computador quando você
usa uma função que depende de um provedor externo:

- **Google Gemini:** mensagens do chat, histórico recente, resultados das ferramentas e,
  na revisão semanal, os números calculados da semana, a linha do tempo e as suas regras
  salvas.
- **Fish Audio:** o texto colado no Leitor, quando você toca em **Gerar áudio**.
- **Microsoft, via edge-tts:** o texto das respostas, quando a voz está ligada ou você
  toca em **▶ Ouvir**.
- **Cloudflare:** todo o tráfego entre o celular e o PC, quando você usa o túnel do iPhone.

Valem os termos de cada provedor. Deixe as chaves vazias, ou não use a função, para
manter tudo local.

## Licença e comunidade

- Licença: [MIT](LICENSE)
- Como contribuir: [CONTRIBUTING.md](CONTRIBUTING.md)
- Código de conduta: [CODE_OF_CONDUCT.md](CODE_OF_CONDUCT.md)
- Segurança: [SECURITY.md](SECURITY.md); relate vulnerabilidades em particular, nunca numa issue pública.

Mantenedor: [@matheusreiserm](https://github.com/matheusreiserm)
