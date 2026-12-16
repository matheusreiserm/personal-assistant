"""Provedor determinístico offline que aciona o ToolExecutor real para testes."""

from __future__ import annotations

import re
from typing import Any

from app import services
from app.llm.base import ChatTurnResult, LLMProvider, ToolActionRecord, TurnContext
from app.tools import ToolExecutor


PT_NUM_WORDS: dict[str, float] = {
    "um": 1.0,
    "uma": 1.0,
    "dois": 2.0,
    "duas": 2.0,
    "tres": 3.0,
    "quatro": 4.0,
    "cinco": 5.0,
    "seis": 6.0,
    "sete": 7.0,
    "oito": 8.0,
    "nove": 9.0,
    "dez": 10.0,
}


def _parse_qty_unit_name(raw_expr: str) -> tuple[float, str, str]:
    cleaned = raw_expr.strip()
    m = re.match(
        r"^(\d+(?:[.,]\d+)?|um|uma|dois|duas|tr[eê]s|quatro|cinco|seis|sete|oito|nove|dez)\s+"
        r"(pacotes?|caixas?|kg|quilos?|litros?|unidades?|latas?|garrafas?|potes?)\s+de\s+(.+)$",
        cleaned,
        flags=re.IGNORECASE,
    )
    if m:
        q_raw = services.normalize_text(m.group(1)).replace(",", ".")
        qty = PT_NUM_WORDS.get(q_raw) or float(q_raw)
        unit = m.group(2).lower()
        name = m.group(3).strip()
        return qty, unit, name
    m_simple = re.match(
        r"^(\d+(?:[.,]\d+)?|um|uma|dois|duas|tr[eê]s|quatro|cinco|seis|sete|oito|nove|dez)\s+(.+)$",
        cleaned,
        flags=re.IGNORECASE,
    )
    if m_simple:
        q_raw = services.normalize_text(m_simple.group(1)).replace(",", ".")
        qty = PT_NUM_WORDS.get(q_raw) or float(q_raw)
        return qty, "unidade", m_simple.group(2).strip()
    return 1.0, "unidade", cleaned


def _record_from_outcome(tool_name: str, outcome: dict[str, Any]) -> ToolActionRecord:
    return ToolActionRecord(
        tool=tool_name,
        ok=bool(outcome.get("ok")),
        summary=str(outcome.get("summary", "")),
        data=dict(outcome.get("data") or {}),
        requires_confirmation=bool(outcome.get("requires_confirmation")),
    )


def _split_items_pt(raw: str) -> list[str]:
    cleaned = re.sub(r"[.!?]+$", "", raw).strip()
    parts = re.split(r"\s*,\s*|\s+e\s+", cleaned)
    return [p.strip() for p in parts if p.strip()]


_FOCUS_RE = re.compile(
    r"\b(?:registra|anota|loga)\s+(\d+(?:[.,]\d+)?)\s*(min|mins|minutos?|h|hs|horas?)\s+de\s+"
    r"(?:foco\s+(?:em|no|na|de)\s+)?(.+)",
    flags=re.IGNORECASE,
)
_HABIT_RE = re.compile(
    r"\bregistra\s+(?:o\s+)?h[áa]bito\s+(?:de\s+)?(.+)|\bregistra\s+que\s+(?:eu\s+)?fiz\s+(.+)",
    flags=re.IGNORECASE,
)
_WEEK_RE = re.compile(r"\bcomo foi (?:a |o )?(?:minha|meu) (semana|mes|dia)\b")
_DID_RE = re.compile(
    r"\bo que (?:eu )?fiz\b(?:.*?\bultim[oa]s?\s+(\d+)\s+dias\b|.*?\b(semana)\b|.*?\b(hoje)\b)?"
)


def _clean_tail(raw: str) -> str:
    return re.sub(r"[.!?]+$", "", raw).strip()


def _life_command(text: str, norm: str, executor: ToolExecutor) -> ChatTurnResult | None:
    """Comandos do agente "vida"; None quando a mensagem não é um deles."""
    m_focus = _FOCUS_RE.search(text)
    if m_focus:
        amount = float(m_focus.group(1).replace(",", "."))
        if services.normalize_text(m_focus.group(2)).startswith("h"):
            amount *= 60
        out = executor.execute(
            "log_life_entry",
            {"kind": "focus", "name": _clean_tail(m_focus.group(3)), "value": amount},
        )
        rec = _record_from_outcome("log_life_entry", out)
        return ChatTurnResult(reply=f"{rec.summary}.", actions=[rec])

    m_habit = _HABIT_RE.search(text)
    if m_habit:
        name = _clean_tail(m_habit.group(1) or m_habit.group(2) or "")
        out = executor.execute("log_life_entry", {"kind": "habit", "name": name})
        rec = _record_from_outcome("log_life_entry", out)
        return ChatTurnResult(reply=f"{rec.summary}.", actions=[rec])

    m_week = _WEEK_RE.search(norm)
    if m_week:
        days = 30 if m_week.group(1) == "mes" else 7
        out_life = executor.execute("get_life_stats", {"days": days})
        out_prod = executor.execute("get_productivity_stats", {"days": days})
        recs = [
            _record_from_outcome("get_life_stats", out_life),
            _record_from_outcome("get_productivity_stats", out_prod),
        ]
        if not (out_life.get("ok") and out_prod.get("ok")):
            return ChatTurnResult(reply="Não consegui consultar seus registros agora.", actions=recs)
        life, prod = out_life["data"], out_prod["data"]
        tasks, focus = prod["tasks"], prod["focus"]
        reply = (
            f"Nos últimos {days} dias: {life['count']} registro(s) em {life['days_active']} "
            f"dia(s) ativo(s); {focus['minutes']:g} min de foco em {focus['sessions']} "
            f"sessão(ões); {tasks['completed']} tarefa(s) concluída(s) de {tasks['created']} "
            "criada(s)."
        )
        if not life["enough_data"]:
            reply += " Ainda são poucos dados: registre mais para eu ver padrões."
        return ChatTurnResult(reply=reply, actions=recs)

    m_did = _DID_RE.search(norm)
    if m_did:
        if m_did.group(1):
            days = max(1, min(90, int(m_did.group(1))))
        elif m_did.group(3):
            days = 1
        else:
            days = 7
        out = executor.execute("get_activity_timeline", {"days": days})
        rec = _record_from_outcome("get_activity_timeline", out)
        events = out.get("data", {}).get("events", []) if out.get("ok") else []
        if not events:
            return ChatTurnResult(
                reply=f"Não encontrei atividades nos últimos {days} dia(s).", actions=[rec]
            )
        recent = "\n• ".join(e["title"] for e in events[-5:])
        return ChatTurnResult(
            reply=f"Nos últimos {days} dia(s), {len(events)} atividade(s). As mais recentes:\n• {recent}",
            actions=[rec],
        )
    return None


class FakeLLMProvider(LLMProvider):
    """Interpreta comandos em português brasileiro e chama as tools reais no SQLite."""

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
        text = user_message.strip()
        norm = services.normalize_text(text)

        # 1. Limpar lista de compras (teste de confirmação em massa). Simula um modelo
        # que tenta confirmar sozinho: o executor ignora e guarda a ação como pendência.
        if "limpa" in norm and "compra" in norm:
            confirmed = "confirmo" in norm or "pode limpar" in norm
            out = executor.execute(
                "clear_shopping_list", {"only_checked": False, "confirmed": confirmed}
            )
            rec = _record_from_outcome("clear_shopping_list", out)
            return ChatTurnResult(reply=rec.summary, actions=[rec])

        # 1b. Registros de vida e balanços (agente "vida")
        life = _life_command(text, norm, executor)
        if life is not None:
            return life

        # 2. Adicionar à lista de compras
        m_add_shop = re.search(
            r"(?:adiciona|coloca|bota|poe|inclui)\s+(.+?)\s+(?:a|na|para a)\s+lista\s+de\s+compras",
            norm,
        )
        if m_add_shop:
            # Preservar acentuação original fatiando pelos índices aproximados via regex case-insensitive
            m_orig = re.search(
                r"(?:adiciona|coloca|bota|p[oõ]e|inclui)\s+(.+?)\s+(?:[àa]|na|para\s+a)\s+lista\s+de\s+compras",
                text,
                flags=re.IGNORECASE,
            )
            raw_items = m_orig.group(1) if m_orig else m_add_shop.group(1)
            items = _split_items_pt(raw_items)
            out = executor.execute("add_shopping_items", {"items": items})
            rec = _record_from_outcome("add_shopping_items", out)
            names = ", ".join(i["name"] for i in out.get("data", {}).get("items", []))
            return ChatTurnResult(
                reply=f"Pronto! Adicionei {names} à sua lista de compras.",
                actions=[rec],
            )

        # 3. Consultar lista de compras
        if ("preciso comprar" in norm) or ("lista de compras" in norm and ("o que" in norm or "mostra" in norm or "quais" in norm)):
            out = executor.execute("list_shopping_items", {"include_checked": False})
            rec = _record_from_outcome("list_shopping_items", out)
            items = out.get("data", {}).get("items", [])
            if not items:
                return ChatTurnResult(reply="Sua lista de compras está vazia.", actions=[rec])
            joined = ", ".join(i["name"] for i in items)
            return ChatTurnResult(
                reply=f"Você precisa comprar: {joined}.",
                actions=[rec],
            )

        # 4. Criar lembrete ("Me lembra amanhã às oito de tirar o frango do freezer.")
        m_rem = re.search(
            r"lembr[ae]\s+(.+?)\s+de\s+(.+)",
            text,
            flags=re.IGNORECASE,
        )
        if m_rem:
            when_raw = m_rem.group(1).strip()
            msg_raw = re.sub(r"[.!?]+$", "", m_rem.group(2)).strip()
            if msg_raw:
                msg_raw = msg_raw[0].upper() + msg_raw[1:]
            out = executor.execute(
                "create_reminder", {"message": msg_raw, "remind_at": when_raw}
            )
            rec = _record_from_outcome("create_reminder", out)
            rem = out.get("data", {}).get("reminder", {})
            return ChatTurnResult(
                reply=f"Combinado! Lembrete salvo para {rem.get('remind_at', when_raw)}: {rem.get('message', msg_raw)}.",
                actions=[rec],
            )

        # 5. Resumo de amanhã ou hoje ("O que tenho para fazer amanhã?")
        if ("para fazer" in norm or "tenho" in norm or "resumo" in norm) and (
            "amanha" in norm or "hoje" in norm
        ):
            day = "amanha" if "amanha" in norm else "hoje"
            out = executor.execute("get_daily_summary", {"day": day})
            rec = _record_from_outcome("get_daily_summary", out)
            bucket = out.get("data", {}).get("tomorrow" if day == "amanha" else "today", {})
            tasks = bucket.get("tasks", [])
            reminders = bucket.get("reminders", [])
            lines: list[str] = []
            for r in reminders:
                hhmm = r["remind_at"][11:16]
                lines.append(f"Lembrete ({hhmm}): {r['message']}")
            for t in tasks:
                lines.append(f"Tarefa: {t['title']}")
            if not lines:
                return ChatTurnResult(
                    reply=f"Você não tem tarefas ou lembretes agendados para {'amanhã' if day == 'amanha' else 'hoje'}.",
                    actions=[rec],
                )
            label = "amanhã" if day == "amanha" else "hoje"
            return ChatTurnResult(
                reply=f"Para {label} ({bucket.get('date', '')}):\n• " + "\n• ".join(lines),
                actions=[rec],
            )

        # 6. Criar tarefa simples
        m_task = re.search(r"(?:adiciona|cria)\s+tarefa\s*:?\s*(.+)", text, flags=re.IGNORECASE)
        if m_task:
            title_raw = re.sub(r"[.!?]+$", "", m_task.group(1)).strip()
            due = "amanha" if "amanha" in norm else ("hoje" if "hoje" in norm else None)
            out = executor.execute("create_task", {"title": title_raw, "due_date": due})
            rec = _record_from_outcome("create_task", out)
            return ChatTurnResult(reply=f"Tarefa criada: {title_raw}.", actions=[rec])

        # 7. Registrar item no estoque doméstico ("Registra que tenho dois pacotes de arroz no armário.")
        m_inv_add = re.search(
            r"(?:registra|anota|coloca)\s+(?:que\s+)?(?:tenho\s+)?(.+?)\s+(?:no|na|em)\s+(geladeira|freezer|arm[aá]rio|despensa)",
            text,
            flags=re.IGNORECASE,
        )
        if m_inv_add:
            qty, unit, name = _parse_qty_unit_name(m_inv_add.group(1))
            loc = m_inv_add.group(2)
            out = executor.execute(
                "upsert_inventory_item",
                {"name": name, "location": loc, "quantity": qty, "unit": unit, "mode": "set"},
            )
            rec = _record_from_outcome("upsert_inventory_item", out)
            item = out.get("data", {}).get("item", {})
            return ChatTurnResult(
                reply=(
                    f"Registrado no estoque ({item.get('location', loc)}): "
                    f"{item.get('quantity', qty)} {item.get('unit', unit)} de {item.get('name', name)}."
                ),
                actions=[rec],
            )

        # 8. Consultar item no estoque ("Tenho arroz no armário?")
        m_inv_q = re.search(
            r"(?:tenho|tem|h[aá])\s+(.+?)\s+(?:no|na|em)\s+(geladeira|freezer|arm[aá]rio|despensa)",
            text,
            flags=re.IGNORECASE,
        )
        if m_inv_q:
            name = re.sub(r"[?!.]+$", "", m_inv_q.group(1)).strip()
            loc = re.sub(r"[?!.]+$", "", m_inv_q.group(2)).strip()
            out = executor.execute("query_inventory", {"name": name, "location": loc})
            rec = _record_from_outcome("query_inventory", out)
            items = out.get("data", {}).get("items", [])
            if not items:
                return ChatTurnResult(
                    reply=f"Não encontrei {name} registrado em {services.normalize_location(loc)}.",
                    actions=[rec],
                )
            item = items[0]
            return ChatTurnResult(
                reply=f"Sim, você tem {item['quantity']} {item['unit']} de {item['name']} em {item['location']}.",
                actions=[rec],
            )

        # 9. Salvar memória factual ("Guarda que a saída para a praia X é a saída 12.")
        m_mem_save = re.search(
            r"(?:guarda|lembra|anota|salva)\s+(?:que\s+)?(.+)",
            text,
            flags=re.IGNORECASE,
        )
        if m_mem_save:
            fact = m_mem_save.group(1).strip()
            topic = re.split(r"\s+(?:é|eh|:)\s+", fact, maxsplit=1)[0][:60].strip()
            out = executor.execute("save_memory", {"topic": topic or "nota", "fact": fact})
            rec = _record_from_outcome("save_memory", out)
            return ChatTurnResult(reply=f"Anotado! Guardei: {fact}", actions=[rec])

        # 10. Consultar memória factual ("Qual era a saída que eu te falei?")
        if any(
            kw in norm
            for kw in ("qual era", "que eu te falei", "o que eu guardei", "lembra qual", "qual a saida")
        ) or ("?" in text and ("saida" in norm or "falei" in norm or "guardei" in norm)):
            out = executor.execute("search_memory", {"query": text})
            rec = _record_from_outcome("search_memory", out)
            memories = out.get("data", {}).get("memories", [])
            if not memories:
                return ChatTurnResult(
                    reply="Não encontrei nenhuma informação salva sobre isso.",
                    actions=[rec],
                )
            top = memories[0]
            return ChatTurnResult(reply=f"Você me disse: {top['fact']}", actions=[rec])

        return ChatTurnResult(
            reply="Comando recebido. Posso ajudar com lista de compras, tarefas, lembretes, estoque e memória.",
            actions=[],
        )
