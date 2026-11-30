"""Definição de personas, resolução dinâmica de avatares e parsing de chamados."""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from app.config import BASE_DIR

AVATARS_DIR = BASE_DIR / "static" / "avatars"
AVATAR_EXTENSIONS = (".png", ".webp", ".jpg", ".jpeg")
DEFAULT_PERSONA_ID = "zico_pelado"


@dataclass(frozen=True, slots=True)
class PersonaConfig:
    """Metadados de uma persona selecionável no assistente."""

    id: str
    name: str
    aliases: tuple[str, ...]
    file_stem: str
    fallback_initials: str
    voice_preset: dict[str, Any]


PERSONAS: dict[str, PersonaConfig] = {
    "zico_pelado": PersonaConfig(
        id="zico_pelado",
        name="Zico pelado",
        aliases=("zico pelado", "zico"),
        file_stem="zico_pelado",
        fallback_initials="ZP",
        voice_preset={
            "rate": 1.10,
            "pitch": 1.14,
            "sapi_rate": 2,
            "sapi_pitch": "+8%",
            "edge_voice": "pt-BR-AntonioNeural",
            "edge_rate": "+10%",
            "edge_pitch": "+12Hz",
        },
    ),
    "lule": PersonaConfig(
        id="lule",
        name="Lule",
        aliases=("painho", "lule", "lula"),
        file_stem="painho",
        fallback_initials="LU",
        voice_preset={
            "rate": 0.88,
            "pitch": 0.74,
            "sapi_rate": -2,
            "sapi_pitch": "-12%",
            "edge_voice": "pt-BR-AntonioNeural",
            "edge_rate": "-10%",
            "edge_pitch": "-24Hz",
        },
    ),
}

ALIAS_TO_PERSONA: dict[str, str] = {
    alias: persona.id
    for persona in PERSONAS.values()
    for alias in persona.aliases
}

# Ordenado do maior para o menor para casar "zico pelado" antes de "zico"
_SORTED_ALIASES = sorted(ALIAS_TO_PERSONA.keys(), key=len, reverse=True)
_ALIAS_PATTERN = "|".join(re.escape(a) for a in _SORTED_ALIASES)

_SWITCH_VERB_RE = re.compile(
    rf"^(?:chama|chame|muda|mude|troca|troque|altera|altere|ativa|ative|usa|use|fala|fale|passa|passe)"
    rf"(?:\s+(?:o|a|pro|pra|para\s+o|para\s+a|para|com\s+o|com\s+a|com))?\s+"
    rf"(?P<alias>{_ALIAS_PATTERN})[.!?]*$",
    flags=re.IGNORECASE,
)

_GREETING_ONLY_RE = re.compile(
    rf"^(?:(?:oi|ola|e\s+ai|fala|ei)\s*[,!]?\s*)?(?P<alias>{_ALIAS_PATTERN})[.!?]*$",
    flags=re.IGNORECASE,
)

_PREFIX_RE = re.compile(
    rf"^(?:(?:oi|ol[aá]|e\s+a[ií]|fala|ei)\s*[,!]?\s*)?"
    rf"(?P<alias>{_ALIAS_PATTERN})"
    rf"(?:\s*[,:\-!?]+\s*|\s+)(?P<rest>.+)$",
    flags=re.IGNORECASE | re.DOTALL,
)


def _strip_accents_lower(text: str) -> str:
    decomposed = unicodedata.normalize("NFKD", text or "")
    stripped = "".join(ch for ch in decomposed if not unicodedata.combining(ch))
    return re.sub(r"\s+", " ", stripped).strip().lower()


@dataclass(frozen=True, slots=True)
class PersonaCommandResult:
    """Resultado do parsing de chamado/troca no início de uma mensagem."""

    switched_to: str | None
    switch_only: bool
    cleaned_message: str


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
        "aliases": list(p.aliases),
        "avatar_url": resolve_avatar_url(p, avatars_dir=avatars_dir),
        "fallback_initials": p.fallback_initials,
        "voice_preset": dict(p.voice_preset),
    }


def list_personas(avatars_dir: Path | None = None) -> list[dict[str, Any]]:
    """Lista todas as personas disponíveis com URLs atualizadas."""
    return [serialize_persona(pid, avatars_dir=avatars_dir) for pid in PERSONAS]


def detect_persona_command(message: str) -> PersonaCommandResult:
    """Detecta troca explícita de persona ou prefixo de chamado no início do texto."""
    raw = (message or "").strip()
    if not raw:
        return PersonaCommandResult(switched_to=None, switch_only=False, cleaned_message="")

    norm = _strip_accents_lower(raw)

    m_switch = _SWITCH_VERB_RE.match(norm)
    if m_switch:
        pid = ALIAS_TO_PERSONA[m_switch.group("alias").lower()]
        return PersonaCommandResult(switched_to=pid, switch_only=True, cleaned_message="")

    m_greet = _GREETING_ONLY_RE.match(norm)
    if m_greet:
        pid = ALIAS_TO_PERSONA[m_greet.group("alias").lower()]
        return PersonaCommandResult(switched_to=pid, switch_only=True, cleaned_message="")

    m_prefix = _PREFIX_RE.match(raw)
    if m_prefix:
        alias_norm = _strip_accents_lower(m_prefix.group("alias"))
        pid = ALIAS_TO_PERSONA.get(alias_norm)
        if pid:
            rest = m_prefix.group("rest").strip()
            if not rest or re.fullmatch(r"[.!?,\s]+", rest):
                return PersonaCommandResult(switched_to=pid, switch_only=True, cleaned_message="")
            return PersonaCommandResult(switched_to=pid, switch_only=False, cleaned_message=rest)

    return PersonaCommandResult(switched_to=None, switch_only=False, cleaned_message=raw)
