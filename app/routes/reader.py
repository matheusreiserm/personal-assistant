"""Síntese por trecho para o leitor da PWA."""
import os
import re
import subprocess
from typing import Literal

import httpx
from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel, Field

from app.auth import require_auth

router = APIRouter(prefix="/api/reader", dependencies=[Depends(require_auth)])
LULA = "f11f946e4c164457be383253a87174e7"
ERRORS = {
    400: "O Fish recusou a solicitação. Confira o ID e a disponibilidade da voz.",
    401: "Chave Fish inválida. Confira FISH_API_KEY no servidor.",
    402: "Saldo insuficiente no Fish Audio.",
    429: "Limite de requisições do Fish atingido. Aguarde antes de tentar novamente.",
}


class Passage(BaseModel):
    text: str = Field(min_length=1, max_length=500)
    voice: Literal["lula", "zico"]
    speed: float = Field(default=1, ge=0.5, le=2)
    format: Literal["mp3", "wav"] = "mp3"


@router.post("/speech")
def speech(passage: Passage):
    text = passage.text.strip()
    if not text:
        raise HTTPException(400, "Digite o texto para leitura.")
    voice = os.getenv("FISH_" + passage.voice.upper() + "_ID", LULA if passage.voice == "lula" else "").strip()
    if not re.fullmatch(r"[0-9a-fA-F]{32}", voice):
        raise HTTPException(400, f"Configure FISH_{passage.voice.upper()}_ID com o ID da voz no .env.")
    key = os.getenv("FISH_API_KEY", "").strip()
    model = os.getenv("FISH_MODEL", "s2.1-pro-free").strip()
    if not key or model not in {"s2.1-pro", "s2.1-pro-free"}:
        raise HTTPException(503, "Confira FISH_API_KEY e FISH_MODEL no .env e reinicie o assistente.")
    encoder = None
    if passage.format == "mp3":
        try:
            from imageio_ffmpeg import get_ffmpeg_exe
            encoder = get_ffmpeg_exe()
        except (ImportError, RuntimeError):
            raise HTTPException(503, "Atualize as dependências do projeto para gerar MP3.")
    try:
        r = httpx.post("https://api.fish.audio/v1/tts", timeout=75,
                       headers={"Authorization": f"Bearer {key}", "model": model},
                       json={"text": text, "reference_id": voice, "format": "pcm",
                             "sample_rate": 24000, "prosody": {"speed": passage.speed}})
    except httpx.RequestError:
        raise HTTPException(502, "Falha de conexão com o Fish Audio. Tente novamente.")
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
    except (OSError, subprocess.SubprocessError):
        raise HTTPException(500, "Não foi possível codificar o MP3 neste computador.")
    return Response(mp3, media_type="audio/mpeg")
