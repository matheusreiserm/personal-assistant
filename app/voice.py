"""Vozes sintéticas originais em pt-BR (neural masculina via edge-tts + fallback SAPI)."""

from __future__ import annotations

import asyncio
import base64
import ctypes
import os
import re
import subprocess
import sys
import tempfile
import threading
from collections.abc import Callable
from pathlib import Path
from xml.sax.saxutils import escape

import edge_tts

from app.personas import DEFAULT_PERSONA_ID, PERSONAS

_MCI_ALIAS = "assistant_tts"


def _clean_text_for_speech(text: str, max_chars: int = 450) -> str:
    cleaned = re.sub(r"[`*_#•✓!]+", " ", text or "")
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    if len(cleaned) > max_chars:
        cleaned = cleaned[:max_chars].rsplit(" ", 1)[0] + "."
    return cleaned


def build_ssml(text: str, persona_id: str = DEFAULT_PERSONA_ID) -> str:
    """Gera SSML pt-BR com prosódia sintética original distinta por persona."""
    pid = persona_id if persona_id in PERSONAS else DEFAULT_PERSONA_ID
    preset = PERSONAS[pid].voice_preset
    rate_val = preset.get("sapi_rate", 0)
    rate_str = f"{rate_val:+d}" if isinstance(rate_val, int) and rate_val != 0 else "0"
    pitch_str = str(preset.get("sapi_pitch", "+0%"))
    safe_text = escape(_clean_text_for_speech(text))
    return (
        "<speak version='1.0' xmlns='http://www.w3.org/2001/10/synthesis' xml:lang='pt-BR'>"
        f"<prosody rate='{escape(rate_str)}' pitch='{escape(pitch_str)}'>{safe_text}</prosody>"
        "</speak>"
    )


async def _synthesize_async(text: str, persona_id: str) -> bytes:
    pid = persona_id if persona_id in PERSONAS else DEFAULT_PERSONA_ID
    preset = PERSONAS[pid].voice_preset
    voice_name = str(preset.get("edge_voice", "pt-BR-AntonioNeural"))
    rate = str(preset.get("edge_rate", "+0%"))
    pitch = str(preset.get("edge_pitch", "+0Hz"))

    communicate = edge_tts.Communicate(text=text, voice=voice_name, rate=rate, pitch=pitch)
    chunks: list[bytes] = []
    async for chunk in communicate.stream():
        if chunk.get("type") == "audio":
            chunks.append(chunk["data"])
    data = b"".join(chunks)
    if not data:
        raise RuntimeError("Áudio vazio retornado pela síntese neural.")
    return data


def synthesize_neural_mp3(text: str, persona_id: str = DEFAULT_PERSONA_ID) -> bytes:
    """Sintetiza áudio MP3 pt-BR com voz neural masculina original distinta por persona."""
    clean = _clean_text_for_speech(text)
    if not clean:
        raise ValueError("Texto vazio para síntese.")
    return asyncio.run(_synthesize_async(clean, persona_id))


def _mci_send(cmd: str) -> int:
    if sys.platform != "win32":
        return 0
    return int(ctypes.windll.winmm.mciSendStringW(cmd, None, 0, None))


class DesktopVoiceSpeaker:
    """Reprodutor não-bloqueante de voz neural (winmm MCI) com fallback SAPI offline."""

    def __init__(self) -> None:
        self._proc: subprocess.Popen[str] | None = None
        self._lock = threading.Lock()
        self._generation = 0
        self._temp_file: Path | None = None

    def stop(self) -> None:
        with self._lock:
            self._generation += 1
            if sys.platform == "win32":
                try:
                    _mci_send(f"stop {_MCI_ALIAS}")
                    _mci_send(f"close {_MCI_ALIAS}")
                except Exception:
                    pass
            if self._proc and self._proc.poll() is None:
                try:
                    self._proc.terminate()
                except Exception:
                    pass
            self._proc = None
            if self._temp_file and self._temp_file.exists():
                try:
                    self._temp_file.unlink()
                except Exception:
                    pass
            self._temp_file = None

    def _speak_sapi_fallback(self, text: str, persona_id: str) -> None:
        if sys.platform != "win32":
            return
        ssml = build_ssml(text, persona_id=persona_id)
        b64 = base64.b64encode(ssml.encode("utf-8")).decode("ascii")
        ps_script = (
            "Add-Type -AssemblyName System.Speech; "
            "$s = New-Object System.Speech.Synthesis.SpeechSynthesizer; "
            f"$ssml = [System.Text.Encoding]::UTF8.GetString([System.Convert]::FromBase64String('{b64}')); "
            "$s.SpeakSsml($ssml)"
        )
        creation_flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        try:
            self._proc = subprocess.Popen(
                ["powershell", "-NoProfile", "-Command", ps_script],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=creation_flags,
            )
        except Exception:
            self._proc = None

    def speak(
        self,
        text: str,
        persona_id: str = DEFAULT_PERSONA_ID,
        on_done: Callable[[], None] | None = None,
    ) -> None:
        """Fala sem bloquear; `on_done` é chamado (em outra thread) quando a fala acaba,
        falha ou é interrompida, e também quando não há nada a falar."""

        def done() -> None:
            if on_done is not None:
                try:
                    on_done()
                except Exception:
                    pass

        if sys.platform != "win32":
            done()
            return
        clean = _clean_text_for_speech(text)
        if not clean:
            done()
            return
        self.stop()
        with self._lock:
            my_gen = self._generation

        def worker() -> None:
            try:
                play()
            finally:
                done()

        def play() -> None:
            tmp_path: Path | None = None
            fallback: subprocess.Popen[str] | None = None
            try:
                mp3_bytes = synthesize_neural_mp3(clean, persona_id=persona_id)
                with self._lock:
                    if my_gen != self._generation:
                        return
                fd, raw_path = tempfile.mkstemp(prefix="assistant_tts_", suffix=".mp3")
                os.close(fd)
                tmp_path = Path(raw_path)
                tmp_path.write_bytes(mp3_bytes)
                with self._lock:
                    if my_gen != self._generation:
                        tmp_path.unlink(missing_ok=True)
                        return
                    self._temp_file = tmp_path

                _mci_send(f"close {_MCI_ALIAS}")
                err = _mci_send(f'open "{tmp_path}" type mpegvideo alias {_MCI_ALIAS}')
                if err != 0:
                    raise RuntimeError(f"MCI open falhou: {err}")
                _mci_send(f"play {_MCI_ALIAS} wait")
                _mci_send(f"close {_MCI_ALIAS}")
            except Exception:
                with self._lock:
                    if my_gen == self._generation:
                        self._speak_sapi_fallback(clean, persona_id)
                        fallback = self._proc
            finally:
                if tmp_path and tmp_path.exists():
                    try:
                        tmp_path.unlink()
                    except Exception:
                        pass
            if fallback is not None:
                try:
                    fallback.wait(timeout=120)
                except Exception:
                    pass

        threading.Thread(target=worker, daemon=True).start()
