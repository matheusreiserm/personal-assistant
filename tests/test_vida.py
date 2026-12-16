"""Testes da integração da F4: tools de registros de vida, API REST e agente "vida"."""

from __future__ import annotations

from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient

from app import lifelog, services
from app.agents import router, specs
from app.agents.vida import CONTEXT_HEADER, vida_context
from app.config import Settings
from app.db import init_db
from app.llm.base import ChatTurnResult, LLMProvider, TurnContext
from app.main import create_app
from app.tools import ToolExecutor, build_default_registry

TZ = ZoneInfo("America/Sao_Paulo")
NOW = datetime(2026, 12, 16, 15, 0, tzinfo=TZ)
CF_HEADERS = {
    "CF-Connecting-IP": "198.51.100.42",
    "X-Forwarded-Proto": "https",
    "Host": "meu-tunel.trycloudflare.com",
}
LIFE_TOOLS = (
    "log_life_entry",
    "list_life_entries",
    "delete_life_entry",
    "get_life_stats",
    "get_productivity_stats",
    "get_activity_timeline",
)
VIDA_TOOLS = sorted(
    (*LIFE_TOOLS, "list_tasks", "get_daily_summary", "list_reminders", "search_memory", "save_memory")
)


class SpyProvider(LLMProvider):
    """Guarda contexto e tools recebidos; responde sem chamar nada."""

    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    def is_configured(self) -> bool:
        return True

    def respond(
        self,
        user_message: str,
        history: list[dict[str, Any]],
        executor: ToolExecutor,
        *,
        context: TurnContext | None = None,
    ) -> ChatTurnResult:
        self.calls.append(
            {
                "message": user_message,
                "context": context,
                "executor": executor,
                "tools": sorted(spec.name for spec in executor.list_specs()),
            }
        )
        return ChatTurnResult(reply="ok", model_used="modelo-x", rounds=1)


@pytest.fixture()
def clock(monkeypatch: pytest.MonkeyPatch) -> datetime:
    """Relógio fixo para lifelog (sem base_now) e para services.now_sp."""
    monkeypatch.setattr(services, "now_sp", lambda _tz=None: NOW)
    monkeypatch.setattr(lifelog, "_now", lambda tz, base_now: (base_now or NOW).astimezone(tz))
    return NOW


@pytest.fixture()
def executor(test_settings: Settings, clock: datetime) -> ToolExecutor:
    init_db(test_settings.db_path)
    return ToolExecutor(test_settings)


# --- Tools ---
def test_life_tools_are_in_the_default_registry_and_geral_keeps_all() -> None:
    registry = build_default_registry()
    assert set(LIFE_TOOLS) <= set(registry)
    # 28 tools do núcleo; as integrações (app/integrations) somam as delas
    from app.integrations import integration_tools

    assert len(registry) == 28 + len(integration_tools())
    assert specs.AGENTS["geral"].tool_names is None  # todas, inclusive as novas


def test_log_life_entry_valid(executor: ToolExecutor) -> None:
    focus = executor.execute(
        "log_life_entry",
        {"kind": "focus", "name": "leitura", "value": 30, "occurred_at": "hoje às 14h"},
    )
    assert focus["ok"] is True
    assert focus["summary"] == "Registrado: foco em leitura (30 min) em 16/12 14:00"
    entry = focus["data"]["entry"]
    assert entry == {
        "id": 1,
        "kind": "focus",
        "name": "leitura",
        "value": 30.0,
        "unit": "min",
        "note": "",
        "occurred_at": "2026-12-16T14:00:00-03:00",
        "source": "chat",
    }

    habit = executor.execute("log_life_entry", {"kind": "habit", "name": "meditação"})
    assert habit["summary"] == "Registrado: hábito meditação em 16/12 15:00"
    metric = executor.execute(
        "log_life_entry",
        {"kind": "metric", "name": "sono", "value": 7.5, "unit": "h", "occurred_at": "ontem"},
    )
    assert metric["summary"] == "Registrado: sono = 7,5 h em 15/12 12:00"
    note = executor.execute("log_life_entry", {"kind": "note", "name": "dia corrido"})
    assert note["summary"] == "Registrado: nota: dia corrido em 16/12 15:00"
    assert [e["source"] for e in lifelog.list_entries(executor.settings.db_path)] == ["chat"] * 4


@pytest.mark.parametrize(
    ("args", "message"),
    [
        ({"kind": "focus", "name": "leitura"}, "Informe a duração do foco"),
        ({"kind": "focus", "name": "leitura", "value": 900}, "Informe a duração do foco"),
        ({"kind": "metric", "name": "peso"}, "Informe o valor da métrica"),
        ({"kind": "habit", "name": "leitura", "occurred_at": "amanhã"}, "Não entendi quando foi"),
        ({"kind": "habit", "name": "leitura", "occurred_at": "2027-01-10"}, "futuro"),
        ({"kind": "sleep", "name": "x"}, "Parâmetros inválidos para log_life_entry"),
        ({"kind": "habit", "name": ""}, "Parâmetros inválidos para log_life_entry"),
    ],
)
def test_log_life_entry_invalid(executor: ToolExecutor, args: dict[str, Any], message: str) -> None:
    out = executor.execute("log_life_entry", args)
    assert out["ok"] is False and message in out["summary"]
    assert lifelog.list_entries(executor.settings.db_path) == []


def test_list_and_delete_life_entries(executor: ToolExecutor) -> None:
    db = executor.settings.db_path
    old = lifelog.add_entry(db, "habit", "leitura", occurred_at="01/12")
    recent = lifelog.add_entry(db, "focus", "inglês", value=20, occurred_at="ontem às 9h")
    newest = lifelog.add_entry(db, "habit", "leitura")

    listed = executor.execute("list_life_entries", {})
    assert listed["summary"] == "2 registro(s) nos últimos 7 dia(s)"
    assert [e["id"] for e in listed["data"]["entries"]] == [newest["id"], recent["id"]]
    assert "name_norm" not in listed["data"]["entries"][0]
    by_name = executor.execute("list_life_entries", {"name": "Leitura", "days": 30})
    assert [e["id"] for e in by_name["data"]["entries"]] == [newest["id"], old["id"]]
    assert executor.execute("list_life_entries", {"kind": "focus"})["data"]["entries"][0]["id"] == (
        recent["id"]
    )
    assert executor.execute("list_life_entries", {"kind": "sono"})["ok"] is False
    assert executor.execute("list_life_entries", {"limit": 101})["ok"] is False
    assert executor.execute("list_life_entries", {"days": 0})["ok"] is False

    removed = executor.execute("delete_life_entry", {"entry_id": recent["id"]})
    assert removed["ok"] is True
    assert removed["summary"] == "Registro excluído: foco em inglês (20 min) de 15/12 09:00"
    assert removed["data"]["entry"]["id"] == recent["id"]
    missing = executor.execute("delete_life_entry", {"entry_id": recent["id"]})
    assert missing["ok"] is False and "não encontrado" in missing["summary"]
    assert executor.execute("delete_life_entry", {"entry_id": 0})["ok"] is False


def test_life_and_productivity_stats_tools(executor: ToolExecutor) -> None:
    db = executor.settings.db_path
    lifelog.add_entry(db, "focus", "leitura", value=25, occurred_at="hoje às 9h")
    lifelog.add_entry(db, "focus", "leitura", value=50, occurred_at="ontem às 20h")
    services.create_task(db, "Pagar conta", tz=TZ)

    stats = executor.execute("get_life_stats", {"kind": "focus"})
    assert stats["ok"] is True
    assert stats["summary"] == (
        "2 registro(s) em 7 dias (10/12 a 16/12), 2 dia(s) com registro; "
        "poucos dados para tirar conclusões"
    )
    assert (stats["data"]["count"], stats["data"]["total_value"]) == (2, 75.0)
    assert stats["data"]["enough_data"] is False
    assert executor.execute("get_life_stats", {"days": 15})["ok"] is False

    prod = executor.execute("get_productivity_stats", {"days": 30})
    assert prod["ok"] is True
    assert prod["summary"] == (
        "Em 30 dias (17/11 a 16/12): 0 tarefa(s) concluída(s), 1 criada(s), 1 pendente(s) agora; "
        "75 min de foco em 2 sessão(ões)"
    )
    assert prod["data"]["focus"] == {"minutes": 75.0, "sessions": 2}
    assert executor.execute("get_productivity_stats", {"days": 8})["ok"] is False


def test_activity_timeline_tool(executor: ToolExecutor) -> None:
    db = executor.settings.db_path
    lifelog.add_entry(db, "focus", "leitura", value=25, occurred_at="hoje às 9h")
    lifelog.add_entry(db, "habit", "academia", occurred_at="ontem às 7h")
    out = executor.execute("get_activity_timeline", {"days": 1})
    assert out["ok"] is True
    assert out["summary"] == "1 evento(s) em 1 dia (16/12 a 16/12)"
    assert [e["title"] for e in out["data"]["events"]] == ["Foco: leitura (25 min)"]
    capped = executor.execute("get_activity_timeline", {"days": 7, "limit": 1})
    assert capped["summary"].endswith("(só os mais recentes)") and capped["data"]["truncated"]
    for bad in ({"days": 0}, {"days": 91}, {"limit": 101}):
        assert executor.execute("get_activity_timeline", bad)["ok"] is False


def test_action_log_cites_life_entry_ids(executor: ToolExecutor) -> None:
    out = executor.execute("log_life_entry", {"kind": "habit", "name": "leitura"})
    listed = executor.execute("list_life_entries", {})
    actions = [
        {"tool": "log_life_entry", "ok": out["ok"], "data": out["data"]},
        {"tool": "list_life_entries", "ok": True, "data": listed["data"]},
    ]
    assert services.format_action_log(actions) == (
        "[registro] log_life_entry ok: registro#1; list_life_entries ok: registro#1"
    )


# --- API REST ---
def test_lifelog_api_crud(client: TestClient, clock: datetime) -> None:
    created = client.post(
        "/api/lifelog",
        json={"kind": "focus", "name": "leitura", "value": 30, "occurred_at": "hoje às 14h"},
    )
    assert created.status_code == 201
    entry = created.json()["entry"]
    assert entry["source"] == "tab" and entry["kind"] == "focus" and entry["value"] == 30.0
    assert entry["occurred_at"] == "2026-12-16T14:00:00-03:00"
    assert {"id", "name", "unit", "note", "created_at", "name_norm"} <= set(entry)

    habit = client.post("/api/lifelog", json={"kind": "habit", "name": "Academia", "value": "1"})
    assert habit.status_code == 201
    client.post("/api/lifelog", json={"kind": "habit", "name": "leitura", "occurred_at": "01/11"})

    all_entries = client.get("/api/lifelog").json()["entries"]
    assert [e["name"] for e in all_entries] == ["Academia", "leitura", "leitura"]
    assert [e["name"] for e in client.get("/api/lifelog?days=7").json()["entries"]] == [
        "Academia",
        "leitura",
    ]
    assert len(client.get("/api/lifelog?kind=&name=&days=&limit=100").json()["entries"]) == 3
    assert len(client.get("/api/lifelog?kind=habit&name=leitura").json()["entries"]) == 1
    assert len(client.get("/api/lifelog?limit=1").json()["entries"]) == 1

    removed = client.delete(f"/api/lifelog/{entry['id']}")
    assert removed.status_code == 200 and removed.json()["removed"]["id"] == entry["id"]
    assert client.delete(f"/api/lifelog/{entry['id']}").status_code == 404


@pytest.mark.parametrize(
    ("body", "detail"),
    [
        ({"kind": "sono", "name": "x"}, "Tipo inválido"),
        ({"kind": "focus", "name": "leitura"}, "Informe a duração do foco"),
        ({"kind": "habit", "name": "  "}, "O nome do registro é obrigatório."),
        ({"kind": "metric", "name": "peso", "value": "abc"}, "Valor numérico inválido"),
        ({"kind": "habit", "name": "x", "occurred_at": "2027-01-01"}, "futuro"),
    ],
)
def test_lifelog_api_create_errors(
    client: TestClient, clock: datetime, body: dict[str, Any], detail: str
) -> None:
    res = client.post("/api/lifelog", json=body)
    assert res.status_code == 400 and detail in res.json()["detail"]


def test_lifelog_api_list_errors(client: TestClient, clock: datetime) -> None:
    assert client.get("/api/lifelog?kind=sono").status_code == 400
    assert client.get("/api/lifelog?days=abc").status_code == 400
    assert client.get("/api/lifelog?days=0").status_code == 400


def test_lifelog_api_stats_productivity_timeline_today(client: TestClient, clock: datetime) -> None:
    client.post("/api/lifelog", json={"kind": "focus", "name": "leitura", "value": 25})
    client.post(
        "/api/lifelog", json={"kind": "metric", "name": "sono", "value": 7, "unit": "h"}
    )

    stats = client.get("/api/lifelog/stats").json()
    assert stats["count"] == 2 and stats["period"]["days"] == 7
    focus_stats = client.get("/api/lifelog/stats?kind=focus&name=leitura&days=30").json()
    assert (focus_stats["count"], focus_stats["period"]["days"]) == (1, 30)
    assert client.get("/api/lifelog/stats?days=15").status_code == 400
    assert client.get("/api/lifelog/stats?kind=sono").status_code == 400

    prod = client.get("/api/lifelog/productivity?days=90").json()
    assert prod["focus"] == {"minutes": 25.0, "sessions": 1} and prod["period"]["days"] == 90
    assert client.get("/api/lifelog/productivity?days=10").status_code == 400

    timeline = client.get("/api/lifelog/timeline?days=1&limit=100").json()
    assert [e["type"] for e in timeline["events"]] == ["life_focus", "life_metric"]
    assert client.get("/api/lifelog/timeline").json()["period"]["days"] == 7
    assert client.get("/api/lifelog/timeline?days=0").status_code == 400
    assert client.get("/api/lifelog/timeline?days=91").status_code == 400

    today = client.get("/api/lifelog/today").json()
    assert today["date"] == "2026-12-16"
    assert (today["focus_minutes"], today["focus_sessions"]) == (25.0, 1)
    assert today["metrics"] == [{"name": "sono", "value": 7.0, "unit": "h"}]


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("get", "/api/lifelog"),
        ("post", "/api/lifelog"),
        ("delete", "/api/lifelog/1"),
        ("get", "/api/lifelog/stats"),
        ("get", "/api/lifelog/productivity"),
        ("get", "/api/lifelog/timeline"),
        ("get", "/api/lifelog/today"),
    ],
)
def test_lifelog_api_requires_auth_from_tunnel(client: TestClient, method: str, path: str) -> None:
    kwargs: dict[str, Any] = {"headers": CF_HEADERS}
    if method == "post":
        kwargs["json"] = {"kind": "habit", "name": "leitura"}
    assert getattr(client, method)(path, **kwargs).status_code == 401
    assert client.get("/api/lifelog").json()["entries"] == []


# --- Roteador ---
@pytest.mark.parametrize(
    ("text", "reason"),
    [
        ("Como foi minha semana?", "balanço do período"),
        ("como foi o meu mês", "balanço do período"),
        ("Faz um balanço do dia", "balanço do período"),
        ("me dá um resumo da semana", "balanço do período"),
        ("O que eu fiz nos últimos 3 dias?", "o que fiz"),
        ("o que fiz essa semana", "o que fiz"),
        ("Estou procrastinando muito", "produtividade e hábitos"),
        ("como está minha produtividade?", "balanço do período"),
        ("quero montar uma rotina melhor", "produtividade e hábitos"),
        ("Quais hábitos eu mantive?", "produtividade e hábitos"),
        ("vou fazer um pomodoro", "produtividade e hábitos"),
        ("não consigo me concentrar", "produtividade e hábitos"),
        ("qual a tendência do meu sono?", "estatísticas"),
        ("mostra as estatísticas de leitura", "estatísticas"),
        ("Estou cansado, paro ou continuo?", "decisão na hora"),
        ("acho que preciso fazer uma pausa", "decisão na hora"),
        ("nos últimos 30 dias, quanto eu estudei?", "período recente"),
        ("como fui no último mês", "período recente"),
        ("registra 30 min de foco em leitura", "registro de vida"),
        ("Anota 2 horas de estudo", "registro de vida"),
        ("loga 45min de inglês", "registro de vida"),
        ("registra que dormi 7 horas", "registro de vida"),
        ("registra hábito meditação", "registro de vida"),
        ("Registra que fiz academia", "registro de vida"),
        ("minha pausa ideal é de 10 min", "regra pessoal"),
    ],
)
def test_router_sends_life_requests_to_vida(text: str, reason: str) -> None:
    decision = router.route(text)
    assert (decision.agent_id, decision.reason, decision.text) == ("vida", reason, text)


@pytest.mark.parametrize(
    "text",
    [
        "anota que a senha do wifi é X",
        "me lembra amanhã às 8 de tomar o remédio",
        "adiciona café na lista de compras",
        "Adiciona café e leite à lista de compras.",
        "O que preciso comprar?",
        "Registra que tenho dois pacotes de arroz no armário.",
        "Tenho arroz no armário?",
        "Me lembra amanhã às oito de tirar o frango do freezer.",
        "O que tenho para fazer amanhã?",
        "Guarda que a saída para a praia X é a saída 12.",
        "Qual era a saída que eu te falei?",
        "anota que a reunião é às 14h",
        "anota que o bolo fica 40 minutos no forno",
        "cria tarefa revisar a rotina do backup",
        "me lembra às 15h de fazer um pomodoro",
        "quais lembretes tenho hoje?",
        "resumo de amanhã",
        "oi, tudo bem?",
    ],
)
def test_router_keeps_household_requests_on_geral(text: str) -> None:
    assert router.route(text).agent_id == "geral"


# --- Agente "vida" ---
def test_vida_spec_and_executor(test_settings: Settings) -> None:
    init_db(test_settings.db_path)
    spec = specs.AGENTS["vida"]
    assert (spec.name, spec.prompt_file, spec.model_tier) == ("Vida", "vida.md", "deep")
    assert spec.description == "Produtividade e hábitos com base nos seus registros"
    restricted = specs.executor_for(spec, ToolExecutor(test_settings))
    assert sorted(s.name for s in restricted.list_specs()) == VIDA_TOOLS
    services.add_shopping_items(test_settings.db_path, ["pão"], tz=TZ)
    refused = restricted.execute("clear_shopping_list", {"only_checked": False, "confirmed": True})
    assert refused["ok"] is False and "não permitida" in refused["summary"]
    assert len(services.list_shopping_items(test_settings.db_path)) == 1
    assert services.get_active_pending_action(test_settings.db_path, tz=TZ) is None
    prompt = specs.agent_prompt(spec)
    assert "enough_data" in prompt and "completion_rate" in prompt and '"regra' in prompt


def test_vida_context_without_and_with_data(test_settings: Settings, clock: datetime) -> None:
    init_db(test_settings.db_path)
    assert vida_context(test_settings) == (
        f"{CONTEXT_HEADER}\nRegras pessoais salvas pelo usuário: nenhuma.\n"
        "Hoje (16/12): nenhum registro ainda."
    )
    db = test_settings.db_path
    services.save_memory(db, "Regra: pausa ideal", "Minha pausa ideal é de 10 min", tz=TZ)
    services.save_memory(db, "wifi", "senha X", tz=TZ)
    lifelog.add_entry(db, "focus", "leitura", value=50, occurred_at="hoje às 13h")
    lifelog.add_entry(db, "habit", "meditação", occurred_at="hoje às 7h")
    lifelog.add_entry(db, "metric", "humor", value=4, occurred_at="hoje às 8h")
    assert vida_context(test_settings) == (
        f"{CONTEXT_HEADER}\nRegras pessoais salvas pelo usuário:\n"
        "- Minha pausa ideal é de 10 min\n"
        "Hoje (16/12): foco 50 min em 1 sessão(ões), a última terminou às 13:50; "
        "hábitos feitos: meditação; métricas: humor 4."
    )
    assert specs.CONTEXT_PROVIDERS["vida"] is vida_context


def test_vida_turn_uses_deep_model_rules_and_today(test_settings: Settings, clock: datetime) -> None:
    test_settings.gemini_deep_model = "modelo-profundo"
    spy = SpyProvider()
    with TestClient(create_app(settings=test_settings, llm_provider=spy)) as c:
        services.save_memory(
            test_settings.db_path, "regra pausa", "Minha pausa ideal é de 10 min", tz=TZ
        )
        c.post("/api/lifelog", json={"kind": "focus", "name": "leitura", "value": 30})
        body = c.post("/api/chat", json={"message": "Estou cansado, paro ou continuo?"}).json()
        c.post("/api/chat", json={"message": "adiciona café à lista de compras"})
        runs = c.get("/api/runs").json()["runs"]

    assert body["agent_id"] == "vida"
    vida_call, geral_call = spy.calls
    ctx: TurnContext = vida_call["context"]
    assert ctx.model == "modelo-profundo"
    assert vida_call["tools"] == VIDA_TOOLS
    assert "## Agente: Vida\n" in ctx.system_instruction
    assert f"{CONTEXT_HEADER}\nRegras pessoais salvas pelo usuário:\n- Minha pausa ideal é de 10 min" in (
        ctx.system_instruction
    )
    assert "Hoje (16/12): foco 30 min em 1 sessão(ões), a última terminou às 15:30." in (
        ctx.system_instruction
    )
    refused = vida_call["executor"].execute("clear_shopping_list", {"only_checked": False})
    assert refused["ok"] is False and "não permitida" in refused["summary"]
    # O agente geral continua no modelo padrão e sem o contexto do "vida"
    assert geral_call["context"].model is None and CONTEXT_HEADER not in (
        geral_call["context"].system_instruction
    )
    assert [(r["agent_id"], r["route_reason"], r["model_requested"]) for r in runs] == [
        ("geral", "padrão", ""),
        ("vida", "decisão na hora", "modelo-profundo"),
    ]


def test_acceptance_with_fake_provider(client: TestClient, clock: datetime) -> None:
    db = client.app.state.settings.db_path
    services.create_task(db, "Pagar conta", tz=TZ)

    logged = client.post("/api/chat", json={"message": "registra 25 min de foco em leitura"}).json()
    assert logged["agent_id"] == "vida"
    assert logged["reply"] == "Registrado: foco em leitura (25 min) em 16/12 15:00."
    [entry] = lifelog.list_entries(db)
    assert (entry["kind"], entry["name"], entry["value"], entry["source"]) == (
        "focus",
        "leitura",
        25.0,
        "chat",
    )

    hours = client.post("/api/chat", json={"message": "Anota 1 hora de estudo"}).json()
    assert hours["actions"][0]["data"]["entry"]["value"] == 60.0
    habit = client.post("/api/chat", json={"message": "registra hábito meditação"}).json()
    assert habit["actions"][0]["data"]["entry"]["kind"] == "habit"
    did = client.post("/api/chat", json={"message": "registra que fiz academia"}).json()
    assert did["actions"][0]["data"]["entry"]["name"] == "academia"

    week = client.post("/api/chat", json={"message": "Como foi minha semana?"}).json()
    assert week["agent_id"] == "vida"
    assert [a["tool"] for a in week["actions"]] == ["get_life_stats", "get_productivity_stats"]
    assert week["reply"] == (
        "Nos últimos 7 dias: 4 registro(s) em 1 dia(s) ativo(s); 85 min de foco em 2 sessão(ões); "
        "0 tarefa(s) concluída(s) de 1 criada(s). Ainda são poucos dados: registre mais para eu "
        "ver padrões."
    )

    timeline = client.post("/api/chat", json={"message": "o que eu fiz nos últimos 3 dias?"}).json()
    assert [a["tool"] for a in timeline["actions"]] == ["get_activity_timeline"]
    assert "Foco: leitura (25 min)" in timeline["reply"]
    assert timeline["reply"].startswith("Nos últimos 3 dia(s), 5 atividade(s).")

    runs = client.get("/api/runs?limit=10").json()["runs"]
    assert [(r["agent_id"], r["route_reason"]) for r in reversed(runs)] == [
        ("vida", "registro de vida"),
        ("vida", "registro de vida"),
        ("vida", "registro de vida"),
        ("vida", "registro de vida"),
        ("vida", "balanço do período"),
        ("vida", "o que fiz"),
    ]
    history = services.get_chat_history(db, limit=20, for_llm=True)
    assert history[1]["content"].endswith("\n[registro] log_life_entry ok: registro#1")

    # Os comandos domésticos continuam no agente geral
    shop = client.post("/api/chat", json={"message": "Adiciona café e leite à lista de compras."})
    assert shop.json()["agent_id"] == "geral"
