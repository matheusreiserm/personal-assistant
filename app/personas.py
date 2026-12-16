"""Personas declarativas (TOML), resolução dinâmica de avatares e parsing de chamados.

As personas vêm de um arquivo TOML validado na importação do módulo (veja
`resolve_personas_file` para a ordem de busca e config/personas.toml para o formato).
O arquivo versionado tem as personas do projeto; um personas.local.toml opcional as substitui.
"""

from __future__ import annotations

import os
import re
import tomllib
import unicodedata
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from dotenv import dotenv_values

from app.config import BASE_DIR

AVATARS_DIR = BASE_DIR / "static" / "avatars"
AVATAR_EXTENSIONS = (".png", ".webp", ".jpg", ".jpeg")
PERSONAS_FILE_ENV = "PERSONAS_FILE"
DEFAULT_PERSONAS_FILE = Path("config") / "personas.toml"
LOCAL_PERSONAS_FILE = Path("config") / "personas.local.toml"

PERSONA_ID_RE = re.compile(r"^[a-z0-9_]{1,40}$")
VOICE_ENV_RE = re.compile(r"^[A-Z][A-Z0-9_]*$")
_AVATAR_STEM_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,79}$")

# Valores neutros usados quando o bloco [persona.voice] omite uma chave
DEFAULT_VOICE_PRESET: dict[str, Any] = {
    "rate": 1.0,
    "pitch": 1.0,
    "sapi_rate": 0,
    "sapi_pitch": "+0%",
    "edge_voice": "pt-BR-FranciscaNeural",
    "edge_rate": "+0%",
    "edge_pitch": "+0Hz",
}
_VOICE_FLOAT_KEYS = frozenset({"rate", "pitch"})
_VOICE_INT_KEYS = frozenset({"sapi_rate"})
_TOP_LEVEL_KEYS = frozenset({"default", "persona"})
_PERSONA_KEYS = frozenset(
    {"id", "name", "label", "aliases", "avatar", "initials", "style", "voice", "reader"}
)
_READER_KEYS = frozenset({"label", "voice_env", "voice_id"})


class PersonaConfigError(ValueError):
    """Arquivo de personas ausente ou inválido (a mensagem cita o caminho)."""


@dataclass(frozen=True, slots=True)
class ReaderVoice:
    """Voz da persona na aba Leitor (Fish Audio)."""

    label: str
    voice_env: str
    voice_id: str = ""

    def resolve_voice_id(self) -> str:
        """ID da voz: a variável de ambiente `voice_env` ou, se vazia, `voice_id`."""
        return os.getenv(self.voice_env, "").strip() or self.voice_id.strip()


@dataclass(frozen=True, slots=True)
class PersonaConfig:
    """Metadados de uma persona selecionável no assistente."""

    id: str
    name: str
    aliases: tuple[str, ...]
    file_stem: str
    fallback_initials: str
    voice_preset: dict[str, Any]
    label: str = ""
    style: str = ""
    reader: ReaderVoice | None = None


@dataclass(frozen=True, slots=True)
class _CommandPatterns:
    """Expressões de chamado compiladas a partir dos aliases (maior primeiro)."""

    switch_verb: re.Pattern[str]
    greeting_only: re.Pattern[str]
    prefix: re.Pattern[str]


@dataclass(frozen=True, slots=True)
class PersonaRegistry:
    """Personas validadas de um arquivo, na ordem em que aparecem nele."""

    path: Path
    personas: dict[str, PersonaConfig]
    default_id: str
    alias_to_persona: dict[str, str]
    _patterns: _CommandPatterns | None = field(default=None, repr=False, compare=False)


@dataclass(frozen=True, slots=True)
class PersonaCommandResult:
    """Resultado do parsing de chamado/troca no início de uma mensagem."""

    switched_to: str | None
    switch_only: bool
    cleaned_message: str


def _strip_accents_lower(text: str) -> str:
    decomposed = unicodedata.normalize("NFKD", text or "")
    stripped = "".join(ch for ch in decomposed if not unicodedata.combining(ch))
    return re.sub(r"\s+", " ", stripped).strip().lower()


def normalize_alias(text: str) -> str:
    """Forma canônica de um alias: minúsculas, sem acento e com espaços simples."""
    return _strip_accents_lower(text)


def _fold_char(ch: str) -> str:
    """Tira o acento de um caractere mantendo o tamanho do texto (1 para 1)."""
    base = "".join(c for c in unicodedata.normalize("NFKD", ch) if not unicodedata.combining(c))
    return base if len(base) == 1 else ch


# --- Resolução e carga do arquivo ---
def _absolute(raw: str, base_dir: Path) -> Path:
    path = Path(raw).expanduser()
    return path if path.is_absolute() else base_dir / path


def resolve_personas_file(
    environ: Mapping[str, str] | None = None, base_dir: Path | None = None
) -> Path:
    """Escolhe o arquivo de personas.

    Ordem: (1) variável de ambiente PERSONAS_FILE; (2) chave PERSONAS_FILE do .env da
    raiz (lida só essa chave, sem alterar o ambiente); (3) config/personas.local.toml, se
    existir; (4) config/personas.toml. Caminhos relativos partem da raiz do projeto.
    """
    env = os.environ if environ is None else environ
    root = base_dir or BASE_DIR
    from_env = (env.get(PERSONAS_FILE_ENV) or "").strip()
    if from_env:
        return _absolute(from_env, root)
    dotenv_file = root / ".env"
    if dotenv_file.is_file():
        from_dotenv = (dotenv_values(dotenv_file).get(PERSONAS_FILE_ENV) or "").strip()
        if from_dotenv:
            return _absolute(from_dotenv, root)
    local = root / LOCAL_PERSONAS_FILE
    if local.is_file():
        return local
    return root / DEFAULT_PERSONAS_FILE


def _fail(path: Path, message: str) -> PersonaConfigError:
    return PersonaConfigError(f"Arquivo de personas {path}: {message}")


def _check_keys(path: Path, where: str, table: Mapping[str, Any], allowed: frozenset[str]) -> None:
    unknown = sorted(set(table) - allowed)
    if unknown:
        raise _fail(path, f"{where}: chave desconhecida {', '.join(repr(k) for k in unknown)}.")


def _opt_str(path: Path, where: str, table: Mapping[str, Any], key: str, default: str) -> str:
    value = table.get(key, default)
    if not isinstance(value, str):
        raise _fail(path, f"{where}: '{key}' deve ser texto.")
    return value.strip()


def _parse_voice(path: Path, where: str, raw: Any) -> dict[str, Any]:
    if raw is None:
        return dict(DEFAULT_VOICE_PRESET)
    if not isinstance(raw, dict):
        raise _fail(path, f"{where}: [persona.voice] deve ser uma tabela.")
    _check_keys(path, f"{where}.voice", raw, frozenset(DEFAULT_VOICE_PRESET))
    preset = dict(DEFAULT_VOICE_PRESET)
    for key, value in raw.items():
        if key in _VOICE_FLOAT_KEYS:
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                raise _fail(path, f"{where}.voice: '{key}' deve ser número.")
            preset[key] = float(value)
        elif key in _VOICE_INT_KEYS:
            if isinstance(value, bool) or not isinstance(value, int):
                raise _fail(path, f"{where}.voice: '{key}' deve ser número inteiro.")
            preset[key] = value
        else:
            if not isinstance(value, str) or not value.strip():
                raise _fail(path, f"{where}.voice: '{key}' deve ser texto não vazio.")
            preset[key] = value.strip()
    return preset


def _parse_reader(path: Path, where: str, raw: Any, persona_label: str) -> ReaderVoice | None:
    if raw is None:
        return None
    if not isinstance(raw, dict):
        raise _fail(path, f"{where}: [persona.reader] deve ser uma tabela.")
    _check_keys(path, f"{where}.reader", raw, _READER_KEYS)
    voice_env = raw.get("voice_env")
    if not isinstance(voice_env, str) or not VOICE_ENV_RE.fullmatch(voice_env.strip()):
        raise _fail(
            path,
            f"{where}.reader: 'voice_env' é obrigatório e deve ser um nome de variável "
            "de ambiente como FISH_VOICE_ID (maiúsculas, números e _).",
        )
    label = _opt_str(path, f"{where}.reader", raw, "label", persona_label) or persona_label
    voice_id = _opt_str(path, f"{where}.reader", raw, "voice_id", "")
    return ReaderVoice(label=label, voice_env=voice_env.strip(), voice_id=voice_id)


def _parse_persona(path: Path, index: int, raw: Any) -> PersonaConfig:
    where = f"persona nº {index}"
    if not isinstance(raw, dict):
        raise _fail(path, f"{where}: cada [[persona]] deve ser uma tabela.")
    pid = raw.get("id")
    if not isinstance(pid, str) or not PERSONA_ID_RE.fullmatch(pid):
        raise _fail(
            path,
            f"{where}: 'id' é obrigatório e deve ter de 1 a 40 caracteres entre "
            f"letras minúsculas, números e _ (recebido: {pid!r}).",
        )
    where = f"persona '{pid}'"
    _check_keys(path, where, raw, _PERSONA_KEYS)
    name = raw.get("name")
    if not isinstance(name, str) or not name.strip():
        raise _fail(path, f"{where}: 'name' é obrigatório e deve ser texto não vazio.")
    name = name.strip()
    label = _opt_str(path, where, raw, "label", name) or name

    raw_aliases = raw.get("aliases")
    if raw_aliases is None:
        raw_aliases = [name]
    if not isinstance(raw_aliases, list) or not all(isinstance(a, str) for a in raw_aliases):
        raise _fail(path, f"{where}: 'aliases' deve ser uma lista de textos.")
    aliases: list[str] = []
    for alias in raw_aliases:
        norm = normalize_alias(alias)
        if not norm:
            raise _fail(path, f"{where}: alias vazio em 'aliases'.")
        if norm not in aliases:
            aliases.append(norm)

    avatar = _opt_str(path, where, raw, "avatar", pid) or pid
    if not _AVATAR_STEM_RE.fullmatch(avatar):
        raise _fail(
            path,
            f"{where}: 'avatar' deve ser só o nome-base do arquivo em static/avatars "
            "(letras, números, _, - ou .), sem pastas nem extensão.",
        )
    default_initials = "".join(ch for ch in name if ch.isalnum())[:2].upper() or pid[:2].upper()
    initials = _opt_str(path, where, raw, "initials", default_initials) or default_initials
    style = _opt_str(path, where, raw, "style", "")
    voice_preset = _parse_voice(path, where, raw.get("voice"))
    reader = _parse_reader(path, where, raw.get("reader"), label)
    return PersonaConfig(
        id=pid,
        name=name,
        aliases=tuple(aliases),
        file_stem=avatar,
        fallback_initials=initials,
        voice_preset=voice_preset,
        label=label,
        style=style,
        reader=reader,
    )


def _alias_regex(alias: str) -> str:
    return r"\s+".join(re.escape(word) for word in alias.split(" "))


def _compile_patterns(aliases: list[str]) -> _CommandPatterns | None:
    if not aliases:
        return None
    # Do maior para o menor: "dona ana" casa antes de "ana" (e "ana maria" antes de "ana")
    ordered = sorted(aliases, key=len, reverse=True)
    alias_pattern = "|".join(_alias_regex(a) for a in ordered)
    return _CommandPatterns(
        switch_verb=re.compile(
            r"^(?:chama|chame|muda|mude|troca|troque|altera|altere|ativa|ative|usa|use|fala|fale|passa|passe)"
            r"(?:\s+(?:o|a|pro|pra|para\s+o|para\s+a|para|com\s+o|com\s+a|com))?\s+"
            rf"(?P<alias>{alias_pattern})[.!?]*$",
            flags=re.IGNORECASE,
        ),
        greeting_only=re.compile(
            rf"^(?:(?:oi|ola|e\s+ai|fala|ei)\s*[,!]?\s*)?(?P<alias>{alias_pattern})[.!?]*$",
            flags=re.IGNORECASE,
        ),
        prefix=re.compile(
            r"^(?:(?:oi|ola|e\s+ai|fala|ei)\s*[,!]?\s*)?"
            rf"(?P<alias>{alias_pattern})"
            r"(?:\s*[,:\-!?]+\s*|\s+)(?P<rest>.+)$",
            flags=re.IGNORECASE | re.DOTALL,
        ),
    )


def load_personas(path: Path | str) -> PersonaRegistry:
    """Lê e valida um arquivo de personas; erros viram PersonaConfigError com o caminho."""
    file_path = Path(path)
    try:
        with file_path.open("rb") as fh:
            data = tomllib.load(fh)
    except FileNotFoundError as exc:
        raise _fail(file_path, "arquivo não encontrado.") from exc
    except OSError as exc:
        raise _fail(file_path, f"não foi possível ler ({exc}).") from exc
    except tomllib.TOMLDecodeError as exc:
        raise _fail(file_path, f"TOML inválido ({exc}).") from exc

    _check_keys(file_path, "topo do arquivo", data, _TOP_LEVEL_KEYS)
    raw_list = data.get("persona")
    if not isinstance(raw_list, list) or not raw_list:
        raise _fail(file_path, "declare ao menos uma persona com [[persona]].")

    personas: dict[str, PersonaConfig] = {}
    alias_to_persona: dict[str, str] = {}
    for index, raw in enumerate(raw_list, start=1):
        persona = _parse_persona(file_path, index, raw)
        if persona.id in personas:
            raise _fail(file_path, f"id de persona repetido: '{persona.id}'.")
        for alias in persona.aliases:
            owner = alias_to_persona.get(alias)
            if owner is not None:
                raise _fail(
                    file_path,
                    f"alias '{alias}' aparece nas personas '{owner}' e '{persona.id}'; "
                    "cada alias deve ser único.",
                )
            alias_to_persona[alias] = persona.id
        personas[persona.id] = persona

    default_id = data.get("default", next(iter(personas)))
    if not isinstance(default_id, str):
        raise _fail(file_path, "'default' deve ser o id de uma persona (texto).")
    if default_id not in personas:
        raise _fail(
            file_path,
            f"'default' aponta para '{default_id}', que não existe "
            f"(personas: {', '.join(personas)}).",
        )
    return PersonaRegistry(
        path=file_path,
        personas=personas,
        default_id=default_id,
        alias_to_persona=alias_to_persona,
        _patterns=_compile_patterns(list(alias_to_persona)),
    )


# Registro carregado na importação: um arquivo inválido impede a subida com erro claro
REGISTRY = load_personas(resolve_personas_file())
PERSONAS: dict[str, PersonaConfig] = REGISTRY.personas
ALIAS_TO_PERSONA: dict[str, str] = REGISTRY.alias_to_persona
DEFAULT_PERSONA_ID: str = REGISTRY.default_id


def is_valid_persona_id(persona_id: str) -> bool:
    return persona_id in PERSONAS


def resolve_avatar_url(
    persona: PersonaConfig, avatars_dir: Path | None = None
) -> str | None:
    """Busca imagem local (.png/.webp/.jpg/.jpeg) e anexa ?v=<mtime> contra cache."""
    directory = avatars_dir or AVATARS_DIR
    if not directory.exists():
        return None
    for ext in AVATAR_EXTENSIONS:
        candidate = directory / f"{persona.file_stem}{ext}"
        if candidate.is_file():
            mtime_ns = candidate.stat().st_mtime_ns
            return f"/avatars/{candidate.name}?v={mtime_ns}"
    return None


def serialize_persona(
    persona_id: str, avatars_dir: Path | None = None
) -> dict[str, Any]:
    """Serializa uma persona para API e UI."""
    pid = persona_id if persona_id in PERSONAS else DEFAULT_PERSONA_ID
    p = PERSONAS[pid]
    return {
        "id": p.id,
        "name": p.name,
        "label": p.label or p.name,
        "aliases": list(p.aliases),
        "avatar_url": resolve_avatar_url(p, avatars_dir=avatars_dir),
        "fallback_initials": p.fallback_initials,
        "voice_preset": dict(p.voice_preset),
        "reader_label": p.reader.label if p.reader else None,
    }


def list_personas(avatars_dir: Path | None = None) -> list[dict[str, Any]]:
    """Lista todas as personas disponíveis com URLs atualizadas."""
    return [serialize_persona(pid, avatars_dir=avatars_dir) for pid in PERSONAS]


def detect_persona_command(
    message: str, *, registry: PersonaRegistry | None = None
) -> PersonaCommandResult:
    """Detecta troca explícita de persona ou prefixo de chamado no início do texto."""
    reg = registry or REGISTRY
    raw = (message or "").strip()
    if not raw:
        return PersonaCommandResult(switched_to=None, switch_only=False, cleaned_message="")
    patterns = reg._patterns
    if patterns is None:
        return PersonaCommandResult(switched_to=None, switch_only=False, cleaned_message=raw)

    norm = _strip_accents_lower(raw)

    m_switch = patterns.switch_verb.match(norm)
    if m_switch:
        pid = reg.alias_to_persona[normalize_alias(m_switch.group("alias"))]
        return PersonaCommandResult(switched_to=pid, switch_only=True, cleaned_message="")

    m_greet = patterns.greeting_only.match(norm)
    if m_greet:
        pid = reg.alias_to_persona[normalize_alias(m_greet.group("alias"))]
        return PersonaCommandResult(switched_to=pid, switch_only=True, cleaned_message="")

    # Casa sobre o texto sem acentos (mesmo tamanho) e recorta o resto do texto original
    folded = "".join(_fold_char(ch) for ch in raw)
    m_prefix = patterns.prefix.match(folded)
    if m_prefix:
        pid = reg.alias_to_persona.get(normalize_alias(m_prefix.group("alias")))
        if pid:
            rest = raw[m_prefix.start("rest") :].strip()
            if not rest or re.fullmatch(r"[.!?,\s]+", rest):
                return PersonaCommandResult(switched_to=pid, switch_only=True, cleaned_message="")
            return PersonaCommandResult(switched_to=pid, switch_only=False, cleaned_message=rest)

    return PersonaCommandResult(switched_to=None, switch_only=False, cleaned_message=raw)
