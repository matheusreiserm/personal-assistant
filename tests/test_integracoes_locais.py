"""Integrações locais: Obsidian (cofre temporário) e Waze."""

from __future__ import annotations

import json
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import pytest
from fastapi.testclient import TestClient

from app import services
from app.config import Settings
from app.integrations import obsidian
from app.tools import ToolExecutor


@pytest.fixture()
def vault(tmp_path: Path) -> Path:
    root = tmp_path / "cofre"
    (root / ".obsidian").mkdir(parents=True)
    (root / ".trash").mkdir()
    (root / "Ideias").mkdir()
    (root / "Ideias" / "Reunião de Planejamento.md").write_text(
        "# Plano\nDiscutir orçamento do próximo trimestre.\n", encoding="utf-8"
    )
    (root / "Diario.md").write_text("Café com açúcar\n", encoding="utf-8")
    (root / ".trash" / "Lixo.md").write_text("orçamento secreto", encoding="utf-8")
    (root / ".obsidian" / "x.md").write_text("orçamento config", encoding="utf-8")
    return root


@pytest.fixture()
def ex(test_settings: Settings, vault: Path) -> ToolExecutor:
    test_settings.obsidian_vault = str(vault)
    return ToolExecutor(test_settings)


def test_busca_sem_acento_ignora_lixeira(ex: ToolExecutor) -> None:
    out = ex.execute("obsidian_search", {"query": "ORCAMENTO"})
    assert out["ok"]
    paths = [r["path"] for r in out["data"]["results"]]
    assert paths == ["Ideias/Reunião de Planejamento.md"]
    assert "orçamento" in out["data"]["results"][0]["snippet"]
    by_name = ex.execute("obsidian_search", {"query": "reuniao"})
    assert by_name["data"]["total"] == 1


def test_leitura_e_traversal(ex: ToolExecutor, tmp_path: Path) -> None:
    (tmp_path / "fora.md").write_text("segredo", encoding="utf-8")
    ok = ex.execute("obsidian_read", {"path": "Diario.md"})
    assert ok["ok"] and "açúcar" in ok["data"]["content"]
    assert not ex.execute("obsidian_read", {"path": "../fora.md"})["ok"]
    assert not ex.execute("obsidian_read", {"path": "Ideias/../../fora.md"})["ok"]
    assert not ex.execute("obsidian_read", {"path": ".trash/Lixo.md"})["ok"]
    assert not ex.execute("obsidian_read", {"path": ".obsidian/daily-notes.json"})["ok"]


def test_leitura_trunca(ex: ToolExecutor, vault: Path) -> None:
    (vault / "Grande.md").write_text("a" * 9000, encoding="utf-8")
    out = ex.execute("obsidian_read", {"path": "Grande.md"})
    assert out["data"]["truncated"] and len(out["data"]["content"]) == 8000


def test_criar_nota_nunca_sobrescreve(ex: ToolExecutor, vault: Path) -> None:
    a = ex.execute("obsidian_create_note", {"title": "Ideia: x/y?", "content": "um"})
    b = ex.execute("obsidian_create_note", {"title": "Ideia: x/y?", "content": "dois"})
    assert a["data"]["path"] == "Assistente/Ideia x y.md"
    assert b["data"]["path"] == "Assistente/Ideia x y 2.md"
    assert (vault / "Assistente" / "Ideia x y.md").read_text(encoding="utf-8") == "um"
    assert not list((vault / "Assistente").glob(".tmp-*"))
    esc = ex.execute("obsidian_create_note", {"title": "T", "folder": "../../fora"})
    assert esc["ok"] and esc["data"]["path"] == "fora/T.md"
    assert (vault / esc["data"]["path"]).resolve().is_relative_to(vault.resolve())


def test_diaria_padrao_e_acrescenta(ex: ToolExecutor, vault: Path) -> None:
    first = ex.execute("obsidian_append_daily", {"text": "primeira"})
    second = ex.execute("obsidian_append_daily", {"text": "segunda"})
    assert first["data"]["created"] and not second["data"]["created"]
    note = vault / first["data"]["path"]
    assert "/" not in first["data"]["path"] and note.suffix == ".md"
    lines = note.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 2 and lines[0].endswith("primeira") and lines[1].endswith("segunda")


def test_diaria_com_daily_notes_json(ex: ToolExecutor, vault: Path) -> None:
    (vault / ".obsidian" / "daily-notes.json").write_text(
        json.dumps({"folder": "Diario/Notas", "format": "YYYY/MM/DD"}), encoding="utf-8"
    )
    out = ex.execute("obsidian_append_daily", {"text": "oi"})
    parts = out["data"]["path"].split("/")
    assert parts[:2] == ["Diario", "Notas"] and len(parts) == 5 and parts[-1].endswith(".md")
    assert len(parts[2]) == 4 and len(parts[3]) == 2


def test_formato_moment() -> None:
    from datetime import datetime

    d = datetime(2026, 3, 5)
    assert obsidian.moment_to_strftime("YYYY-MM-DD", d) == "2026-03-05"
    assert obsidian.moment_to_strftime("D/M/YY [dia]", d) == "5/3/26 dia"


def test_autodeteccao_via_obsidian_json(
    test_settings: Settings, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    v1, v2 = tmp_path / "v1", tmp_path / "v2"
    v1.mkdir()
    v2.mkdir()
    cfg = tmp_path / "appdata" / "obsidian"
    cfg.mkdir(parents=True)
    (cfg / "obsidian.json").write_text(
        json.dumps({"vaults": {"a": {"path": str(v1)}, "b": {"path": str(v2), "open": True}}}),
        encoding="utf-8",
    )
    monkeypatch.setenv("APPDATA", str(tmp_path / "appdata"))
    test_settings.obsidian_vault = ""
    assert obsidian.resolve_vault(test_settings) == v2.resolve()
    (cfg / "obsidian.json").write_text(
        json.dumps({"vaults": {"a": {"path": str(v1)}}}), encoding="utf-8"
    )
    assert obsidian.resolve_vault(test_settings) == v1.resolve()


def test_sem_cofre(test_settings: Settings, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("APPDATA", str(tmp_path / "vazio"))
    test_settings.obsidian_vault = ""
    ex = ToolExecutor(test_settings)
    for name, args in [
        ("obsidian_search", {"query": "x"}),
        ("obsidian_read", {"path": "a.md"}),
        ("obsidian_create_note", {"title": "t"}),
        ("obsidian_append_daily", {"text": "x"}),
    ]:
        out = ex.execute(name, args)
        assert out["ok"] is False and "OBSIDIAN_VAULT" in out["summary"]


def test_waze_link_direto(test_settings: Settings) -> None:
    out = ToolExecutor(test_settings).execute("waze_navigate", {"destination": "Av. Paulista, 1000"})
    assert out["ok"]
    url = out["data"]["url"]
    assert url.startswith("https://waze.com/ul?q=Av.%20Paulista%2C%201000&navigate=yes")
    assert out["summary"] == f"Abrir no Waze: {url}"
    assert parse_qs(urlparse(url).query)["navigate"] == ["yes"]


def test_waze_apelido_usa_memoria(client: TestClient, test_settings: Settings) -> None:
    services.save_memory(
        test_settings.db_path, "Endereço Casa", "Rua das Flores, 10", tz=test_settings.tzinfo
    )
    ex = ToolExecutor(test_settings)
    out = ex.execute("waze_navigate", {"destination": "CASA"})
    assert parse_qs(urlparse(out["data"]["url"]).query)["q"] == ["Rua das Flores, 10"]
    other = ex.execute("waze_navigate", {"destination": "trabalho"})
    assert parse_qs(urlparse(other["data"]["url"]).query)["q"] == ["trabalho"]
