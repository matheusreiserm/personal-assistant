# Melhorias pendentes

Lista de trabalho pessoal, sem datas. Cada item cita o arquivo por onde começar.

## Integrações

Prontas: Obsidian, Waze, Spotify, Google (Agenda, Tasks e Gmail), provedor Ollama e início
automático com o Windows (ver `app/integrations/`, `app/llm/ollama.py` e `scripts/`).

- **Google Keep.** Não há API para conta pessoal; só existe para Workspace. Sem caminho
  hoje.
- **Positivo Casa Inteligente.** Usa a nuvem Tuya; depende de testar o pareamento dos
  aparelhos antes de escrever `app/integrations/` correspondente.

## Pequenas

- **Configuração do Fish no `Settings`.** `app/routes/reader.py` lê `FISH_API_KEY` e
  `FISH_MODEL` com `os.getenv` a cada pedido, enquanto o resto passa por `app/config.py`.
  Levar para o `Settings` e adaptar `tests/test_reader.py`.
- **Extensão do avatar em qualquer caixa.** `AVATAR_EXTENSIONS` em `app/personas.py` só tem
  minúsculas; num sistema de arquivos que diferencia maiúsculas, `painho.PNG` não seria
  encontrado. A janela flutuante (`app/desktop_widget.py`) usa a mesma constante.
- **Adotar o `ruff format`.** Rodar `ruff format .` num commit só de formatação (cerca de 29
  arquivos mudariam hoje) e então ligar o `ruff format --check .` em
  `.github/workflows/ci.yml`.
- **Limite global de tentativas de PIN.** O `RateLimiter` de `app/auth.py` conta falhas por
  IP; um segundo limite global (por exemplo, 50 falhas em 5 minutos) impede que vários
  endereços dividam as tentativas. Ampliar `tests/test_security_auth.py`.
- **Túnel nomeado do Cloudflare.** O túnel rápido de `iniciar.ps1`/`iniciar.sh` muda de URL
  a cada início e quebra o ícone do iPhone. Um túnel nomeado daria endereço fixo.
- **Recuperar revisão semanal perdida.** `run_weekly_review` em `app/watchdog.py` só olha a
  semana ISO corrente; uma semana com o app desligado na hora da revisão fica sem revisão.
- **Dividir a sessão de foco entre faixas do dia.** `life_stats` em `app/lifelog.py` conta a
  sessão inteira na faixa em que começou (90 min a partir das 11h30 vão todos para
  "manha").

## Maiores

- **Dividir `app/services.py` por domínio.** O arquivo tem cerca de 1.300 linhas (compras,
  tarefas, lembretes, estoque, memória, histórico, preferências e pendências).
- **Busca de memória com FTS5.** `search_memory` em `app/services.py` usa `LIKE` numa coluna
  normalizada; uma tabela FTS5, numa migração nova em `app/db.py`, daria ordenação e busca
  por prefixo.
- **Gráficos dos registros de vida.** `api.getLifeStats` existe em `static/js/api.js` e
  `GET /api/lifelog/stats` devolve dados por dia da semana, faixa do dia e sequência, mas
  nenhuma tela usa.
- **Backup do banco pela interface.** Hoje é preciso copiar `data/assistant.db` à mão; uma
  rota autenticada com a API de backup do SQLite e um botão no Diagnóstico resolveriam.
- **Janela flutuante no macOS e no Linux.** `app/desktop_widget.py` depende do
  `-transparentcolor` do Tkinter e do `winmm` para o áudio.
- **Testes automatizados da interface.** Os 386 testes de `tests/` cobrem API, serviços e
  agentes, mas nada exercita `static/js/`; uma suíte de navegador com o provedor falso
  pegaria regressões do frontend.
