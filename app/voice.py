"""Vozes sintéticas originais no Windows via System.Speech (SSML)."""

from __future__ import annotations

import base64
import re
import subprocess
import sys
from xml.sax.saxutils import escape

from app.personas import DEFAULT_PERSONA_ID, PERSONAS


def _clean_text_for_speech(text: str, max_chars: int = 450) -> str:
    cleaned = re.sub(r"[`*_#•]+", " ", text or "")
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


class DesktopVoiceSpeaker:
    """Reprodutor não-bloqueante de voz sintética nativa do Windows (SAPI)."""

    def __init__(self) -> None:
        self._proc: subprocess.Popen[str] | None = None

    def stop(self) -> None:
        if self._proc and self._proc.poll() is None:
            try:
                self._proc.terminate()
            except Exception:
                pass
        self._proc = None

    def speak(self, text: str, persona_id: str = DEFAULT_PERSONA_ID) -> None:
        if sys.platform != "win32":
            return
        clean = _clean_text_for_speech(text)
        if not clean:
            return
        self.stop()
        ssml = build_ssml(clean, persona_id=persona_id)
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
