# Assistente Pessoal (MVP Ultra-Simples)

Assistente pessoal doméstico com **Chat em português brasileiro**, **Lista de Compras**, **Tarefas**, **Lembretes (`America/Sao_Paulo`)**, **Resumo Diário (Hoje/Amanhã)**, **Estoque Doméstico** e **Memória Factual** — rodando em um único processo Python (`FastAPI` + `Uvicorn` + `SQLite`) e servindo uma **PWA instalável no iPhone**.

## Uso Rápido em 3 Passos

### 1. Instalar / Configurar (primeira vez)
Se o `.venv` ainda não existir, o script `iniciar.ps1` cria tudo automaticamente.
Para habilitar o chat com linguagem natural usando o **Gemini API (tier gratuito)**:
1. Copie `.env.example` para `.env` (ou deixe `rodar.bat` criar na primeira execução).
2. Crie uma chave gratuita no Google AI Studio e preencha no `.env`:
   ```env
   GEMINI_API_KEY=sua_chave_aqui
   GEMINI_MODEL=gemini-3.5-flash-lite
   ```
> **Sem custo / sem chave?** O app sobe normalmente mesmo sem `GEMINI_API_KEY`: todas as abas rápidas (**Hoje**, **Tarefas**, **Compras**, **Estoque** e **Memória**) funcionam 100% localmente sem chamadas de IA.

### 2. Ligar no PC (1 clique ou 1 comando)
- **Clique duplo** em `rodar.bat` na pasta do projeto e escolha:
  - `1`: **PC (navegador)** em `http://127.0.0.1:8000`
  - `2`: **PC + iPhone via HTTPS** (Túnel Cloudflare + QR Code)
  - `3`: **PC + Janela Flutuante no Windows** (avatar recortado *always-on-top* + chat compacto + voz sintética)
- **Ou via PowerShell**:
  ```powershell
  .\iniciar.ps1 -Modo local       # ou -Modo iphone | -Modo flutuante
  ```

### Personas, Voz e Avatares (`Zico pelado` e `Lule / Painho`)
- Alterne no seletor do topo da PWA (ou tocando no avatar circular), na janela flutuante ou chamando no chat (ex.: `"Painho, adiciona café na lista"`, `"chama o Zico pelado"`).
- **No app PWA (PC e iPhone)**: use `🎤` para ditar comandos em português (requer HTTPS no iPhone), `🔊` para ativar leitura automática com vozes neurais masculinas originais (`POST /api/tts`), e `▶ Ouvir` em qualquer resposta.
- **Na janela flutuante do Windows**: arraste o avatar para mover, use a roda do mouse (ou botão direito / `A−` `A+`) para ajustar o tamanho.
- As imagens ficam em `static/avatars/` (`zico_pelado.png|jpg|webp` e `painho.png|jpg|webp`). Basta substituir os arquivos na pasta e atualizar — o service worker usa *network-first* com versionamento automático.

### 3. Abrir no iPhone via HTTPS (PWA na Tela de Início)
1. Execute com opção de túnel HTTPS (ou escolha a opção `2` ao abrir `rodar.bat`):
   ```powershell
   .\iniciar.ps1 -Modo iphone
   ```
   *(Comando manual equivalente do túnel: `.\tools\cloudflared.exe tunnel --url http://127.0.0.1:8000`)*
2. Escaneie o **QR Code** exibido no terminal com a câmera do iPhone para abrir a URL `https://*.trycloudflare.com`.
3. Digite o **PIN de acesso** mostrado no terminal (salvo em `APP_PIN` no `.env`).
4. No Safari do iPhone, toque em **Compartilhar** → **Adicionar à Tela de Início**.

## Alertas e Confirmações
- **Lembretes tocam de verdade**: enquanto o servidor estiver ligado, o vigia confere a cada minuto e avisa na faixa do topo da PWA (com marcador na aba **Hoje**) e no cartão da janela flutuante, falando com a voz da persona se a voz estiver ligada. Em cada alerta de lembrete: **10 min**, **1 h**, **Amanhã 9h** ou **Feito**. Pelo chat também funciona: *"adia o lembrete do frango para as 20h"*.
- **Resumo do dia** às 8h (atrasadas → para hoje → lembretes + estado do sistema) e aviso de **tarefas atrasadas** às 17h. Ajuste no `.env` com `DIGEST_HOUR` e `OVERDUE_HOUR`; desligue tudo com `WATCHDOG_ENABLED=false`.
- **Ações em massa pedem seu OK**: se você pedir para limpar a lista de compras, o assistente mostra **Confirmar / Cancelar** e só executa com o botão ou com uma resposta curta como *"sim"*. Qualquer outra mensagem cancela; sem resposta, a pendência expira em 10 min (`PENDING_ACTION_TTL_MIN`).
- **Diagnóstico**: o botão 🩺 no topo mostra a saúde do sistema, os alertas pendentes e os últimos 20 turnos.

## Segurança por Padrão
- Em `http://127.0.0.1:8000` (localhost), o acesso é direto quando `REQUIRE_AUTH_LOCAL=false`.
- Quando acessado via túnel HTTPS (`CF-Connecting-IP` / `X-Forwarded-Proto: https`), a autenticação por **PIN (`APP_PIN`)** é obrigatória com cookie `HttpOnly` + `Secure` e proteção contra força bruta.
- A IA só pode invocar ferramentas tipadas (Pydantic) registradas em `app/tools.py` — nunca SQL livre ou shell.

## Testes e Validação
```powershell
# Suíte completa (unitários, aceitação dos 8 comandos, segurança e restart)
.\.venv\Scripts\pytest.exe -v

# Teste ponta a ponta em servidor Uvicorn real (modo offline determinístico)
.\.venv\Scripts\python.exe scripts\verify_e2e.py

# Teste ponta a ponta usando Gemini real (após configurar GEMINI_API_KEY no .env)
.\.venv\Scripts\python.exe scripts\verify_e2e.py --live-gemini
```

## Leitor Fish Audio no PC e iPhone

Na pasta do projeto, execute `rodar.bat` para a primeira instalação. Para atualizar uma instalação existente, feche o servidor, atualize o repositório e execute no PowerShell:

```powershell
if (Get-Command uv -ErrorAction SilentlyContinue) {
    uv pip install --python .\.venv\Scripts\python.exe -r requirements.txt
} else {
    .\.venv\Scripts\python.exe -m ensurepip --upgrade
    if ($LASTEXITCODE -eq 0) { .\.venv\Scripts\python.exe -m pip install -r requirements.txt }
}
```

Abra o mesmo `.env` local que contém `GEMINI_API_KEY` e acrescente as linhas `FISH_*` de `.env.example`. Para testar com Lula, basta preencher `FISH_API_KEY` com a chave completa, sem o prefixo `Bearer`. Gere a chave no [painel do Fish Audio](https://fish.audio/app/api-keys/) e preencha `FISH_API_KEY` somente no servidor. O padrão `FISH_MODEL=s2.1-pro-free` usa o modelo gratuito. Para usar saldo pago, escolha `s2.1-pro`.

Para trocar uma voz, abra seu perfil na [biblioteca do Fish Audio](https://fish.audio/discovery/), copie o identificador de 32 caracteres hexadecimais da URL do perfil e preencha `FISH_LULA_ID` ou `FISH_ZICO_ID`. O perfil Lula já tem ID padrão. Zico depende de um ID válido. Reinicie o assistente após editar o arquivo.

Abra **Leitor**, cole o texto em pt-BR, escolha voz, velocidade (0,5 a 2) e formato, e toque em **Gerar áudio**. A API infere o idioma pelo texto e pela voz. O servidor envia cada trecho ao Fish Audio e o navegador reúne os trechos em um único MP3 ou WAV para ouvir e baixar. O texto vai ao provedor externo quando você aciona a geração. Mantenha a aba aberta até o player aparecer.
