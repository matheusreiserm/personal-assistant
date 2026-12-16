"""Síntese por trecho para o leitor da PWA.

A voz é a de uma persona com bloco [persona.reader] no arquivo de personas: o pedido
traz o id da persona (ou um alias dela) e o ID da voz vem da variável `voice_env`.
"""
import os
import re
import subprocess
from typing import Literal

import httpx
from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel, Field

from app import personas
from app.auth import require_auth

router = APIRouter(prefix="/api/reader", dependencies=[Depends(require_auth)])
ERRORS = {
    400: "O Fish recusou a solicitação. Confira o ID e a disponibilidade da voz.",
    401: "Chave Fish inválida. Confira FISH_API_KEY no servidor.",
    402: "Saldo insuficiente no Fish Audio.",
    429: "Limite de requisições do Fish atingido. Aguarde antes de tentar novamente.",
}


class Passage(BaseModel):
    text: str = Field(min_length=1, max_length=500)
    voice: str = Field(min_length=1, max_length=80, description="id da persona ou um alias dela")
    speed: float = Field(default=1, ge=0.5, le=2)
    format: Literal["mp3", "wav"] = "mp3"


def _reader_voice(voice: str) -> personas.ReaderVoice:
    """Voz do Leitor da persona pedida (id ou alias); 400 se ela não tiver leitor."""
    key = voice.strip()
    persona = personas.PERSONAS.get(key)
    if persona is None:
        pid = personas.ALIAS_TO_PERSONA.get(personas.normalize_alias(key))
        persona = personas.PERSONAS.get(pid) if pid else None
    if persona is None or persona.reader is None:
        raise HTTPException(400, "Essa voz não está configurada no Leitor.")
    return persona.reader


@router.post("/speech")
def speech(passage: Passage):
    text = passage.text.strip()
    if not text:
        raise HTTPException(400, "Digite o texto para leitura.")
    reader_voice = _reader_voice(passage.voice)
    # A chave vem antes do ID da voz: sem ela nada funciona, e é o primeiro passo a configurar
    key = os.getenv("FISH_API_KEY", "").strip()
    model = os.getenv("FISH_MODEL", "s2.1-pro-free").strip()
    if not key or model not in {"s2.1-pro", "s2.1-pro-free"}:
        raise HTTPException(503, "Confira FISH_API_KEY e FISH_MODEL no .env e reinicie o assistente.")
    voice = reader_voice.resolve_voice_id()
    if not re.fullmatch(r"[0-9a-fA-F]{32}", voice):
        raise HTTPException(400, f"Configure {reader_voice.voice_env} com o ID da voz no .env.")
    encoder = None
    if passage.format == "mp3":
        try:
            from imageio_ffmpeg import get_ffmpeg_exe
            encoder = get_ffmpeg_exe()
        except (ImportError, RuntimeError) as exc:
            raise HTTPException(503, "Atualize as dependências do projeto para gerar MP3.") from exc
    try:
        r = httpx.post("https://api.fish.audio/v1/tts", timeout=75,
                       headers={"Authorization": f"Bearer {key}", "model": model},
                       json={"text": text, "reference_id": voice, "format": "pcm",
                             "sample_rate": 24000, "prosody": {"speed": passage.speed}})
    except httpx.RequestError as exc:
        raise HTTPException(502, "Falha de conexão com o Fish Audio. Tente novamente.") from exc
    if r.status_code in ERRORS:
        raise HTTPException(r.status_code, ERRORS[r.status_code])
    if not r.is_success or not r.content or len(r.content) % 2:
        raise HTTPException(502, "O Fish Audio não retornou áudio válido.")
    if encoder is None:
        return Response(r.content, media_type="application/octet-stream")
    # CBR, sem etiquetas ou cabeçalho de duração por trecho: quadros concatenáveis.
    try:
        mp3 = subprocess.run([encoder, "-v", "error", "-f", "s16le", "-ar", "24000",
                              "-ac", "1", "-i", "pipe:0", "-c:a", "libmp3lame",
                              "-b:a", "96k", "-write_xing", "0", "-id3v2_version", "0",
                              "-f", "mp3", "pipe:1"], input=r.content, capture_output=True,
                             check=True, timeout=30).stdout
    except (OSError, subprocess.SubprocessError) as exc:
        raise HTTPException(500, "Não foi possível codificar o MP3 neste computador.") from exc
    return Response(mp3, media_type="audio/mpeg")
