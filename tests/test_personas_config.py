"""Testes do arquivo de personas: validação, ordem de resolução e padrão versionado."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from app import personas
from app.config import BASE_DIR

VERSIONED_FILE = BASE_DIR / "config" / "personas.toml"
MINIMAL = '[[persona]]\nid = "assistente"\nname = "Assistente"\n'


def _write(path: Path, body: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body, encoding="utf-8")
    return path


# --- Validação ---
@pytest.mark.parametrize(
    ("body", "expected"),
    [
        ('default = "assistente"\n', "ao menos uma persona"),
        ("persona = []\n", "ao menos uma persona"),
        ('[[persona]]\nid = "Assistente"\nname = "A"\n', "'id' é obrigatório"),
        ('[[persona]]\nname = "Sem id"\n', "'id' é obrigatório"),
        ('[[persona]]\nid = "a"\n', "'name' é obrigatório"),
        (MINIMAL + MINIMAL, "id de persona repetido: 'assistente'"),
        ('default = "outra"\n' + MINIMAL, "'default' aponta para 'outra'"),
        (
            MINIMAL + '[[persona]]\nid = "b"\nname = "B"\naliases = ["Assistente"]\n',
            "alias 'assistente' aparece nas personas 'assistente' e 'b'",
        ),
        (MINIMAL + 'aliases = "assistente"\n', "'aliases' deve ser uma lista"),
        (MINIMAL + "style = 3\n", "'style' deve ser texto"),
        (MINIMAL + 'avatar = "../segredo"\n', "'avatar' deve ser só o nome-base"),
        (MINIMAL + 'apelido = "x"\n', "chave desconhecida 'apelido'"),
        (MINIMAL + '[persona.voice]\nrate = "rápido"\n', "'rate' deve ser número"),
        (MINIMAL + "[persona.voice]\nsapi_rate = 1.5\n", "'sapi_rate' deve ser número inteiro"),
        (MINIMAL + "[persona.voice]\ntimbre = 1\n", "chave desconhecida 'timbre'"),
        (MINIMAL + '[persona.reader]\nlabel = "Voz"\n', "'voice_env' é obrigatório"),
        (MINIMAL + '[persona.reader]\nvoice_env = "fish_id"\n', "'voice_env' é obrigatório"),
        (MINIMAL + "[persona.reader]\nvoice_env = 1\n", "'voice_env' é obrigatório"),
        ('personas = 1\n' + MINIMAL, "chave desconhecida 'personas'"),
        ("[[persona]\nid=", "TOML inválido"),
    ],
)
def test_invalid_files_raise_clear_error(tmp_path: Path, body: str, expected: str) -> None:
    path = _write(tmp_path / "personas.toml", body)
    with pytest.raises(personas.PersonaConfigError) as info:
        personas.load_personas(path)
    message = str(info.value)
    assert expected in message
    assert str(path) in message


def test_missing_file_names_the_path(tmp_path: Path) -> None:
    missing = tmp_path / "nao_existe.toml"
    with pytest.raises(personas.PersonaConfigError, match="arquivo não encontrado") as info:
        personas.load_personas(missing)
    assert str(missing) in str(info.value)


def test_defaults_are_filled_from_name_and_id(tmp_path: Path) -> None:
    reg = personas.load_personas(
        _write(
            tmp_path / "p.toml",
            '[[persona]]\nid = "vo_lurdes"\nname = "Vó Lurdes"\n'
            '[persona.voice]\nrate = 1\n'
            '[persona.reader]\nvoice_env = "FISH_VO_ID"\nvoice_id = "ab"\n',
        )
    )
    assert reg.default_id == "vo_lurdes"  # sem 'default': a primeira persona
    p = reg.personas["vo_lurdes"]
    assert (p.label, p.aliases, p.file_stem, p.fallback_initials, p.style) == (
        "Vó Lurdes", ("vo lurdes",), "vo_lurdes", "VÓ", "",
    )
    assert p.voice_preset == {**personas.DEFAULT_VOICE_PRESET, "rate": 1.0}
    assert isinstance(p.voice_preset["rate"], float)
    assert p.reader == personas.ReaderVoice(label="Vó Lurdes", voice_env="FISH_VO_ID", voice_id="ab")


def test_reader_voice_prefers_env_then_file(monkeypatch: pytest.MonkeyPatch) -> None:
    voice = personas.ReaderVoice(label="X", voice_env="FISH_TESTE_ID", voice_id="do-arquivo")
    monkeypatch.delenv("FISH_TESTE_ID", raising=False)
    assert voice.resolve_voice_id() == "do-arquivo"
    monkeypatch.setenv("FISH_TESTE_ID", "  do-ambiente ")
    assert voice.resolve_voice_id() == "do-ambiente"


# --- Ordem de resolução: ambiente > .env > local > padrão ---
def test_resolution_order(tmp_path: Path) -> None:
    root = tmp_path / "projeto"
    default = _write(root / "config" / "personas.toml", MINIMAL)
    assert personas.resolve_personas_file({}, root) == default

    local = _write(root / "config" / "personas.local.toml", MINIMAL)
    assert personas.resolve_personas_file({}, root) == local

    _write(root / ".env", "GEMINI_MODEL=x\nPERSONAS_FILE=\n")
    assert personas.resolve_personas_file({}, root) == local  # chave vazia não conta

    _write(root / ".env", "GEMINI_MODEL=x\nPERSONAS_FILE=outras/da_env_file.toml\n")
    assert personas.resolve_personas_file({}, root) == root / "outras" / "da_env_file.toml"

    absolute = tmp_path / "fora" / "absoluto.toml"
    assert personas.resolve_personas_file({"PERSONAS_FILE": str(absolute)}, root) == absolute
    assert personas.resolve_personas_file({"PERSONAS_FILE": "rel.toml"}, root) == root / "rel.toml"
    assert personas.resolve_personas_file({"PERSONAS_FILE": "  "}, root) == (
        root / "outras" / "da_env_file.toml"
    )


def test_resolution_uses_process_environment_by_default(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = _write(tmp_path / "escolhido.toml", MINIMAL)
    monkeypatch.setenv("PERSONAS_FILE", str(target))
    assert personas.resolve_personas_file(base_dir=tmp_path / "vazio") == target


def test_dotenv_lookup_does_not_touch_environment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write(tmp_path / ".env", "PERSONAS_FILE=x.toml\nOUTRA_CHAVE_DO_TESTE=1\n")
    monkeypatch.delenv("OUTRA_CHAVE_DO_TESTE", raising=False)
    assert personas.resolve_personas_file({}, tmp_path) == tmp_path / "x.toml"
    assert "OUTRA_CHAVE_DO_TESTE" not in os.environ


# --- Personas versionadas ---
def test_versioned_config_has_the_two_personas() -> None:
    reg = personas.load_personas(VERSIONED_FILE)
    assert list(reg.personas) == ["zico_pelado", "lule"]
    assert reg.default_id == "zico_pelado"
    zico, lule = reg.personas["zico_pelado"], reg.personas["lule"]
    assert (zico.label, zico.aliases, zico.file_stem) == (
        "Zico pelado", ("zico pelado", "zico"), "zico_pelado"
    )
    assert (lule.label, lule.aliases, lule.file_stem) == ("Painho", ("painho", "lule", "lula"), "painho")
    assert zico.reader == personas.ReaderVoice(label="Zico", voice_env="FISH_ZICO_ID")
    assert lule.reader == personas.ReaderVoice(
        label="Lula", voice_env="FISH_LULA_ID", voice_id="f11f946e4c164457be383253a87174e7"
    )
    assert zico.voice_preset["edge_pitch"] == "+12Hz"
    assert lule.voice_preset["edge_pitch"] == "-24Hz"


def test_versioned_avatars_exist() -> None:
    reg = personas.load_personas(VERSIONED_FILE)
    for p in reg.personas.values():
        assert personas.resolve_avatar_url(p) is not None, f"falta o avatar de {p.id}"
