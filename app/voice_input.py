"""Voz de entrada da janela flutuante: palavra de ativação, gravação e transcrição.

A lógica fica aqui, separada do Tk, para ser testada sem áudio real. As dependências
de voz são opcionais (requirements-voz.txt) e só são importadas quando usadas:

- sounddevice + numpy: microfone (PCM 16 kHz mono, int16) e conversão para o Whisper;
- vosk: palavra de ativação contínua com gramática restrita ("ei painho", "oi zico"…);
- faster-whisper: transcrição do pedido (modelo VOICE_STT_MODEL, padrão "base", int8);
- webrtcvad-wheels: detector de fala para o corte por silêncio (sem ele, energia RMS).

Fluxo: gatilho (botão, atalho ou palavra) → OUVINDO (grava até ~0,8 s de silêncio,
máx. 15 s) → TRANSCREVENDO → RESPONDENDO (a janela envia ao /api/chat e fala) → OCIOSO.
Nenhuma função daqui roda na thread do Tk.
"""

from __future__ import annotations

import ctypes
import importlib.util
import json
import math
import os
import queue
import re
import struct
import sys
import tempfile
import threading
import time
import unicodedata
import wave
from array import array
from collections import deque
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Any, Protocol

from app.config import BASE_DIR

SAMPLE_RATE = 16_000
FRAME_MS = 30  # o webrtcvad aceita quadros de 10, 20 ou 30 ms
FRAME_SAMPLES = SAMPLE_RATE * FRAME_MS // 1000
FRAME_BYTES = FRAME_SAMPLES * 2
BLOCK_FRAMES = 8  # 240 ms por bloco do microfone: poucas chamadas por segundo em espera

MODELS_DIR = BASE_DIR / "data" / "models"
WHISPER_DIR = MODELS_DIR / "whisper"
VOSK_MODEL_NAME = "vosk-model-small-pt-0.3"
VOSK_MODEL_URL = f"https://alphacephei.com/vosk/models/{VOSK_MODEL_NAME}.zip"
STT_MODEL_ENV = "VOICE_STT_MODEL"
DEFAULT_STT_MODEL = "base"  # ~1,4 s por pedido curto no i5-1235U; "small" ~4,9 s

WAKE_PREFIXES = ("ei", "oi")
UNKNOWN_TOKEN = "[unk]"
INSTALL_HINT = (
    "Voz de entrada desligada. Para ligar: pip install -r requirements-voz.txt "
    "e python scripts/baixar_modelos_voz.py"
)

# Módulos exigidos por cada parte (nome de importação, nome do pacote no pip)
INPUT_MODULES: tuple[tuple[str, str], ...] = (
    ("numpy", "numpy"),
    ("sounddevice", "sounddevice"),
    ("faster_whisper", "faster-whisper"),
)
WAKE_MODULES: tuple[tuple[str, str], ...] = (("vosk", "vosk"),)

# Frases que o Whisper inventa sobre silêncio ou ruído (comparadas sem acento e pontuação)
STT_HALLUCINATIONS = frozenset(
    {
        "legendas pela comunidade amara org",
        "legendas pela comunidade amaraorg",
        "obrigado por assistir",
        "obrigada por assistir",
        "inscreva se no canal",
        "legenda adriana zanotto",
        "e ai",
    }
)


class VoiceUnavailableError(RuntimeError):
    """Dependência ou modelo de voz ausente (a mensagem diz como instalar)."""


# --- Disponibilidade -------------------------------------------------------------
def _has_module(name: str) -> bool:
    """Confere se um módulo existe sem importá-lo (rápido, seguro na thread do Tk)."""
    if name in sys.modules:
        return sys.modules[name] is not None
    try:
        return importlib.util.find_spec(name) is not None
    except (ImportError, ValueError):
        return False


def find_vosk_model(models_dir: Path = MODELS_DIR) -> Path | None:
    """Pasta do modelo Vosk pt-BR já descompactado, se houver."""
    candidate = models_dir / VOSK_MODEL_NAME
    if (candidate / "final.mdl").is_file() or (candidate / "am" / "final.mdl").is_file():
        return candidate
    return None


@dataclass(frozen=True, slots=True)
class VoiceSupport:
    """O que a máquina tem para a voz de entrada."""

    missing_input: tuple[str, ...]
    missing_wake: tuple[str, ...]
    vosk_model: Path | None

    @property
    def input_ok(self) -> bool:
        return not self.missing_input

    @property
    def wake_ok(self) -> bool:
        return self.input_ok and not self.missing_wake and self.vosk_model is not None

    @property
    def hint(self) -> str:
        if not self.input_ok:
            return f"{INSTALL_HINT} (faltam: {', '.join(self.missing_input)})."
        if self.missing_wake:
            return f"Palavra de ativação desligada: falta {', '.join(self.missing_wake)}."
        if self.vosk_model is None:
            return (
                "Palavra de ativação desligada: rode python scripts/baixar_modelos_voz.py "
                f"para baixar o {VOSK_MODEL_NAME}."
            )
        return ""


def check_voice_support(
    models_dir: Path = MODELS_DIR, has_module: Callable[[str], bool] = _has_module
) -> VoiceSupport:
    """Lista dependências e modelos ausentes, sem importar nada pesado."""
    missing_input = tuple(pkg for mod, pkg in INPUT_MODULES if not has_module(mod))
    missing_wake = tuple(pkg for mod, pkg in WAKE_MODULES if not has_module(mod))
    return VoiceSupport(
        missing_input=missing_input,
        missing_wake=missing_wake,
        vosk_model=find_vosk_model(models_dir),
    )


def stt_model_name(environ: Mapping[str, str] | None = None) -> str:
    """Modelo do Whisper: VOICE_STT_MODEL do ambiente, depois do .env, senão "base"."""
    env = os.environ if environ is None else environ
    value = (env.get(STT_MODEL_ENV) or "").strip()
    if not value and environ is None:
        dotenv_file = BASE_DIR / ".env"
        if dotenv_file.is_file():
            try:
                from dotenv import dotenv_values

                value = (dotenv_values(dotenv_file).get(STT_MODEL_ENV) or "").strip()
            except Exception:
                value = ""
    return value or DEFAULT_STT_MODEL


# --- Texto: gramática, chamado e pedido -----------------------------------------
def _fold(text: str) -> str:
    """Sem acento e em minúsculas, caractere a caractere (mantém o tamanho do texto)."""
    out = []
    for ch in text:
        base = "".join(c for c in unicodedata.normalize("NFKD", ch) if not unicodedata.combining(c))
        out.append((base if len(base) == 1 else ch).lower())
    return "".join(out)


def normalize_phrase(text: str) -> str:
    """Minúsculas, sem acento, sem pontuação e com espaços simples."""
    folded = _fold(text or "")
    folded = re.sub(r"[^\w\s]", " ", folded)
    return re.sub(r"\s+", " ", folded).strip()


@dataclass(frozen=True, slots=True)
class WakeHit:
    """Chamado reconhecido: a persona, o apelido (como no TOML) e a frase da gramática."""

    persona_id: str
    alias: str
    phrase: str  # "ei pai ninho"
    spoken: str = ""  # o apelido como o modelo o reconhece ("pai ninho")


# Apelidos fora do vocabulário do vosk-model-small-pt-0.3 e a grafia que soa igual e
# existe nele. Medido com edge-tts (3 vozes): "painho" sai como "pai ninho" e "lule"
# como "lu le". "lulu" ficou de fora: "Ei, tudo bem" virava "ei lulu".
WAKE_SOUNDALIKES: dict[str, tuple[str, ...]] = {
    "painho": ("pai ninho",),
    "lule": ("lu le",),
}


def wake_phrase_map(
    alias_to_persona: Mapping[str, str],
    has_word: Callable[[str], bool] | None = None,
    prefixes: Iterable[str] = WAKE_PREFIXES,
    soundalikes: Mapping[str, Iterable[str]] = WAKE_SOUNDALIKES,
) -> dict[str, WakeHit]:
    """Frases de ativação ("ei <alias>", "oi <alias>") a partir dos apelidos das personas.

    `has_word` filtra frases com palavras fora do vocabulário do modelo (o Vosk as
    ignoraria e "ei painho" viraria só "ei", disparando com qualquer "ei"); nesse caso
    vale a grafia de `soundalikes`, se houver.
    """
    phrases: dict[str, WakeHit] = {}
    prefix_list = [normalize_phrase(p) for p in prefixes]
    for raw_alias, persona_id in alias_to_persona.items():
        alias = normalize_phrase(raw_alias)
        if not alias:
            continue
        spoken_forms = [alias, *(normalize_phrase(s) for s in soundalikes.get(alias, ()))]
        for spoken in spoken_forms:
            if not spoken:
                continue
            for prefix in prefix_list:
                phrase = f"{prefix} {spoken}"
                if has_word is not None and not all(has_word(w) for w in phrase.split()):
                    continue
                phrases.setdefault(
                    phrase,
                    WakeHit(persona_id=persona_id, alias=alias, phrase=phrase, spoken=spoken),
                )
    return phrases


def build_wake_grammar(phrases: Iterable[str]) -> str:
    """Gramática do Vosk (lista JSON) com as frases e o "[unk]" para todo o resto."""
    ordered = sorted(set(phrases))
    return json.dumps([*ordered, UNKNOWN_TOKEN], ensure_ascii=False)


def parse_wake_text(
    text: str, phrase_map: Mapping[str, WakeHit], *, allow_bare: bool = False
) -> WakeHit | None:
    """Persona chamada pela frase reconhecida.

    O Vosk recombina as palavras da gramática ("ei pai ninho [unk]" quando o pedido vem
    colado no chamado); o "[unk]" é descartado e o resto precisa ser uma frase inteira.
    Com `allow_bare`, o apelido sozinho também vale, mas só se for a fala inteira (sem
    "[unk]"): o modelo pequeno às vezes perde o "ei" curto do começo.
    """
    raw = text or ""
    norm = normalize_phrase(raw.replace(UNKNOWN_TOKEN, " "))
    if not norm:
        return None
    hit = phrase_map.get(norm)
    if hit is not None or not allow_bare or UNKNOWN_TOKEN in raw:
        return hit
    for candidate in phrase_map.values():
        if candidate.spoken == norm:
            return WakeHit(
                persona_id=candidate.persona_id,
                alias=candidate.alias,
                phrase=candidate.spoken,
                spoken=candidate.spoken,
            )
    return None


def _phrase_words(words: Iterable[Any], phrase: str) -> list[dict[str, Any]]:
    target = phrase.split()
    items = [w for w in words if isinstance(w, dict) and "end" in w and "word" in w]
    tokens = [normalize_phrase(str(w["word"])) for w in items]
    for start in range(len(tokens) - len(target) + 1):
        if tokens[start : start + len(target)] == target:
            return items[start : start + len(target)]
    return []


def phrase_end_time(words: Iterable[Any], phrase: str) -> float | None:
    """Fim (s) da última palavra da frase na lista de palavras com tempo do Vosk."""
    found = _phrase_words(words, phrase)
    return float(found[-1]["end"]) if found else None


def phrase_confidence(words: Iterable[Any], phrase: str) -> float | None:
    """Menor confiança entre as palavras da frase (None se o Vosk não informou)."""
    found = _phrase_words(words, phrase)
    confs = [float(w["conf"]) for w in found if "conf" in w]
    return min(confs) if confs else None


def clean_transcript(text: str) -> str:
    """Tira espaços extras e as frases que o Whisper inventa sobre silêncio."""
    cleaned = re.sub(r"\s+", " ", text or "").strip()
    if not normalize_phrase(cleaned):
        return ""
    if normalize_phrase(cleaned) in STT_HALLUCINATIONS:
        return ""
    return cleaned


def compose_request(
    transcript: str, wake: WakeHit | None, alias_to_persona: Mapping[str, str] | None = None
) -> str:
    """Texto enviado ao /api/chat.

    Com palavra de ativação de uma persona, o pedido ganha o apelido na frente
    ("painho, adiciona café"), que o servidor usa para trocar a persona. Se o próprio
    Whisper já transcreveu o chamado ("Ei, Painho, adiciona…"), ele sai antes.
    """
    text = clean_transcript(transcript)
    if not text or wake is None:
        return text
    aliases = {wake.alias}
    for alias, pid in (alias_to_persona or {}).items():
        if pid == wake.persona_id:
            aliases.add(normalize_phrase(alias))
    # Chamado curto ("oi zico") de um apelido longo ("zico pelado"): o resto ("pelado")
    # pode ter ficado no começo do áudio do pedido
    aliases |= {a[len(wake.alias) + 1 :] for a in list(aliases) if a.startswith(wake.alias + " ")}
    alias_re = "|".join(
        r"\s+".join(re.escape(w) for w in a.split()) for a in sorted(aliases, key=len, reverse=True)
    )
    prefix_re = "|".join(re.escape(p) for p in WAKE_PREFIXES)
    pattern = re.compile(
        rf"^\W*(?:(?:{prefix_re})\W+)?(?:{alias_re})(?:\W+|$)", flags=re.IGNORECASE
    )
    match = pattern.match(_fold(text))
    if match:
        text = text[match.end() :].strip()
    text = text.lstrip(",.;:!?- ").strip()
    if not normalize_phrase(text):
        return ""
    return f"{wake.alias}, {text}"


# --- Detecção de fala e corte por silêncio ---------------------------------------
class SpeechDetector(Protocol):
    def is_speech(self, frame: bytes) -> bool: ...


def frame_rms(frame: bytes) -> float:
    """Energia RMS de um quadro PCM int16 little-endian."""
    samples = array("h")
    samples.frombytes(frame[: len(frame) - (len(frame) % 2)])
    if sys.byteorder != "little":
        samples.byteswap()
    if not samples:
        return 0.0
    return math.sqrt(sum(s * s for s in samples) / len(samples))


class EnergyDetector:
    """Detector de fala por energia (sem dependências), com piso de ruído adaptativo.

    O piso é o percentil 10 da energia dos últimos ~2 s: acompanha ventilador ou
    ar-condicionado e não se perde se a gravação já começar no meio da fala.
    """

    def __init__(
        self, threshold: float = 150.0, ratio: float = 2.5, window_frames: int = 66
    ) -> None:
        self.threshold = threshold
        self.ratio = ratio
        self._recent: deque[float] = deque(maxlen=window_frames)

    @property
    def noise_floor(self) -> float:
        if not self._recent:
            return 0.0
        ordered = sorted(self._recent)
        return ordered[len(ordered) // 10]

    def is_speech(self, frame: bytes) -> bool:
        rms = frame_rms(frame)
        speech = rms >= max(self.threshold, self.noise_floor * self.ratio)
        self._recent.append(rms)
        return speech


class WebRtcDetector:
    """WebRTC VAD (webrtcvad-wheels, ~100 KB, em C) combinado com o piso de energia.

    Sozinho, o VAD do WebRTC chama de fala um chiado constante (ruído branco com RMS
    ~90); a energia acima do piso de ruído barra isso.
    """

    def __init__(self, aggressiveness: int = 2) -> None:
        import webrtcvad

        self._vad = webrtcvad.Vad(aggressiveness)
        self._energy = EnergyDetector()

    def is_speech(self, frame: bytes) -> bool:
        if len(frame) != FRAME_BYTES:
            return False
        loud = self._energy.is_speech(frame)
        return loud and bool(self._vad.is_speech(frame, SAMPLE_RATE))


def make_speech_detector() -> SpeechDetector:
    """WebRTC VAD + energia se o webrtcvad estiver instalado; senão, só energia."""
    try:
        return WebRtcDetector()
    except Exception:
        return EnergyDetector()


def iter_frames(data: bytes, frame_bytes: int = FRAME_BYTES) -> Iterable[bytes]:
    for start in range(0, len(data) - frame_bytes + 1, frame_bytes):
        yield data[start : start + frame_bytes]


class EndReason(Enum):
    SILENCE = "silêncio"
    MAX_LENGTH = "limite de tempo"
    NO_SPEECH = "sem fala"
    MANUAL = "parado"


@dataclass(frozen=True, slots=True)
class RecorderConfig:
    silence_s: float = 0.8
    max_s: float = 15.0
    start_timeout_s: float = 6.0
    min_speech_s: float = 0.25  # o bipe de aviso (120 ms) não conta como fala
    keep_tail_s: float = 0.2


class UtteranceRecorder:
    """Acumula quadros até o silêncio depois da fala, o limite de tempo ou nenhuma fala."""

    def __init__(self, detector: SpeechDetector, config: RecorderConfig | None = None) -> None:
        self.detector = detector
        self.config = config or RecorderConfig()
        per_s = 1000 / FRAME_MS
        self._silence_frames = max(1, round(self.config.silence_s * per_s))
        self._max_frames = max(1, round(self.config.max_s * per_s))
        self._start_timeout_frames = max(1, round(self.config.start_timeout_s * per_s))
        self._min_speech_frames = max(1, round(self.config.min_speech_s * per_s))
        self._keep_tail_frames = round(self.config.keep_tail_s * per_s)
        self._frames: list[bytes] = []
        self._pending = b""
        self.speech_frames = 0
        self.silence_run = 0
        self.end_reason: EndReason | None = None

    @property
    def has_speech(self) -> bool:
        return self.speech_frames >= self._min_speech_frames

    @property
    def duration_s(self) -> float:
        return len(self._frames) * FRAME_MS / 1000

    def feed_frame(self, frame: bytes) -> EndReason | None:
        if self.end_reason is not None:
            return self.end_reason
        self._frames.append(frame)
        if self.detector.is_speech(frame):
            self.speech_frames += 1
            self.silence_run = 0
        else:
            self.silence_run += 1
        if self.has_speech and self.silence_run >= self._silence_frames:
            self.end_reason = EndReason.SILENCE
        elif len(self._frames) >= self._max_frames:
            self.end_reason = EndReason.MAX_LENGTH if self.has_speech else EndReason.NO_SPEECH
        elif not self.has_speech and self.silence_run >= self._start_timeout_frames:
            self.end_reason = EndReason.NO_SPEECH
        return self.end_reason

    def feed(self, data: bytes) -> EndReason | None:
        """Aceita um bloco de qualquer tamanho; o resto que não fecha quadro fica guardado."""
        buf = self._pending + data
        usable = len(buf) - (len(buf) % FRAME_BYTES)
        self._pending = buf[usable:]
        for frame in iter_frames(buf[:usable]):
            if self.feed_frame(frame) is not None:
                break
        return self.end_reason

    def stop(self) -> EndReason:
        if self.end_reason is None:
            self.end_reason = EndReason.MANUAL if self.has_speech else EndReason.NO_SPEECH
        return self.end_reason

    def audio(self) -> bytes:
        """PCM gravado, sem o silêncio final além de ~0,2 s."""
        frames = self._frames
        if self.end_reason == EndReason.SILENCE:
            drop = max(0, self.silence_run - self._keep_tail_frames)
            if drop:
                frames = frames[:-drop]
        return b"".join(frames)


# --- Palavra de ativação -----------------------------------------------------------
class Recognizer(Protocol):
    """Parte do vosk.KaldiRecognizer usada aqui (permite um falso nos testes)."""

    def AcceptWaveform(self, data: bytes) -> bool: ...  # noqa: N802 (API do Vosk)
    def Result(self) -> str: ...  # noqa: N802
    def PartialResult(self) -> str: ...  # noqa: N802
    def FinalResult(self) -> str: ...  # noqa: N802


@dataclass(frozen=True, slots=True)
class WakeDetection:
    hit: WakeHit
    tail: bytes  # áudio depois do chamado ("…painho, ADICIONA CAFÉ"), para não perder o começo
    detected_at: float


class WakeWordDetector:
    """Alimenta o reconhecedor com blocos e devolve o chamado reconhecido.

    - Em silêncio o reconhecedor nem é chamado (o detector de fala filtra os blocos), o
      que mantém a CPU baixa em espera; o bloco anterior à fala entra junto, para o
      começo da palavra não se perder.
    - Um resultado parcial com a frase inteira ("oi pai ninho") é confirmado na hora com
      FinalResult(), que traz o tempo de cada palavra (para recortar o pedido que vem
      colado) e descarta alarmes falsos. Isso evita esperar o ~1 s de silêncio que o
      Vosk exige para fechar a frase sozinho.
    - O fim da fala também é decidido pelo detector de fala (`end_blocks` blocos sem
      fala); só nesse resultado final vale o apelido sozinho ("zico"), com confiança alta.
    """

    def __init__(
        self,
        recognizer_factory: Callable[[], Recognizer],
        phrase_map: Mapping[str, WakeHit],
        detector: SpeechDetector | None = None,
        ring_s: float = 4.0,
        end_blocks: int = 2,
        defer_blocks: int = 2,
        clock: Callable[[], float] = time.monotonic,
        allow_bare: bool = True,
        min_conf: float = 0.5,
        bare_min_conf: float = 0.8,
        prefix_window_blocks: int = 6,
    ) -> None:
        self._factory = recognizer_factory
        self.phrase_map = dict(phrase_map)
        self.allow_bare = allow_bare
        self.min_conf = min_conf
        self.bare_min_conf = bare_min_conf
        self.detector = detector
        self._ring_bytes = int(ring_s * SAMPLE_RATE) * 2
        self._end_blocks = max(1, end_blocks)
        self._defer_blocks = defer_blocks
        self._prefix_window_blocks = prefix_window_blocks
        # "Oi," + pausa + "Painho": o "oi" solto abre uma janela curta para o apelido
        self._prefix_window = 0
        self._prefixes = {normalize_phrase(p) for p in WAKE_PREFIXES}
        self._clock = clock
        # Frases que são começo de outra ("oi zico" de "oi zico pelado") esperam um pouco
        self._prefix_phrases = {
            p
            for p in self.phrase_map
            if any(o != p and o.startswith(p + " ") for o in self.phrase_map)
        }
        self.blocks_fed = 0
        self.blocks_skipped = 0
        self.reset()

    def reset(self) -> None:
        """Novo reconhecedor: os tempos das palavras voltam a contar do zero."""
        self._rec = self._factory()
        self._fed_bytes = 0
        self._ring: deque[tuple[int, bytes]] = deque()
        self._ring_size = 0
        self._preroll: bytes | None = None
        self._active = False
        self._silent_blocks = 0
        self._deferred: WakeHit | None = None
        self._deferred_blocks = 0

    def _remember(self, block: bytes) -> None:
        self._ring.append((self._fed_bytes, block))
        self._ring_size += len(block)
        self._fed_bytes += len(block)
        while self._ring and self._ring_size - len(self._ring[0][1]) >= self._ring_bytes:
            _, old = self._ring.popleft()
            self._ring_size -= len(old)

    def _audio_after(self, end_s: float) -> bytes:
        cut = int(end_s * SAMPLE_RATE) * 2
        parts = []
        for start, block in self._ring:
            if start + len(block) <= cut:
                continue
            parts.append(block[max(0, cut - start) :])
        return b"".join(parts)

    def _has_speech(self, block: bytes) -> bool:
        if self.detector is None:
            return True
        return any(self.detector.is_speech(f) for f in iter_frames(block))

    def _load(self, raw: str) -> dict[str, Any]:
        try:
            data = json.loads(raw)
        except (ValueError, TypeError):
            return {}
        return data if isinstance(data, dict) else {}

    def _check_final(self, data: Mapping[str, Any]) -> tuple[WakeHit, float | None] | None:
        """Frase de ativação num resultado final, com a confiança mínima."""
        text = str(data.get("text", ""))
        hit = parse_wake_text(text, self.phrase_map, allow_bare=self.allow_bare)
        if hit is None:
            return None
        words = data.get("result") or []
        conf = phrase_confidence(words, hit.phrase)
        bare = hit.phrase not in self.phrase_map
        bare_minimum = self.min_conf if self._prefix_window > 0 else self.bare_min_conf
        if bare and (conf is None or conf < bare_minimum):
            return None
        if conf is not None and conf < self.min_conf:
            return None
        return hit, phrase_end_time(words, hit.phrase)

    def _finish(self, data: Mapping[str, Any]) -> WakeDetection | None:
        """Fecha a frase atual (resultado final) e recomeça o reconhecedor."""
        text = normalize_phrase(str(data.get("text", "")).replace(UNKNOWN_TOKEN, " "))
        found = self._check_final(data)
        self._prefix_window = self._prefix_window_blocks if text in self._prefixes else 0
        ring_end_s = self._fed_bytes / 2 / SAMPLE_RATE
        detection = None
        if found is not None:
            hit, end_s = found
            # Sem tempos, perde-se o que veio colado: melhor que mandar o chamado ao Whisper
            tail = self._audio_after(end_s) if end_s is not None else b""
            if end_s is not None and end_s > ring_end_s:
                tail = b""
            detection = WakeDetection(hit=hit, tail=tail, detected_at=self._clock())
        self.reset()
        return detection

    def _confirm(self) -> WakeDetection | None:
        return self._finish(self._load(self._rec.FinalResult()))

    def feed(self, block: bytes) -> WakeDetection | None:
        if self._prefix_window > 0:
            self._prefix_window -= 1
        if self._has_speech(block):
            if not self._active and self._preroll is not None:
                self._remember(self._preroll)
                self._rec.AcceptWaveform(self._preroll)
                self.blocks_fed += 1
            self._preroll = None
            self._active = True
            self._silent_blocks = 0
            return self._feed_recognizer(block)
        if self._active:
            self._silent_blocks += 1
            detection = self._feed_recognizer(block)
            if detection is not None or not self._active:
                return detection
            if self._silent_blocks >= self._end_blocks:
                return self._confirm()
            return None
        self._preroll = block
        self.blocks_skipped += 1
        return None

    def _feed_recognizer(self, block: bytes) -> WakeDetection | None:
        self._remember(block)
        self.blocks_fed += 1
        if self._rec.AcceptWaveform(block):
            # O próprio Vosk fechou a frase
            return self._finish(self._load(self._rec.Result()))
        partial = str(self._load(self._rec.PartialResult()).get("partial", ""))
        hit = parse_wake_text(partial, self.phrase_map)
        if hit is None:
            if self._deferred is not None:
                return self._confirm()
            return None
        if hit.phrase in self._prefix_phrases and self._deferred_blocks < self._defer_blocks:
            # "oi zico" pode virar "oi zico pelado" no próximo bloco
            self._deferred = hit
            self._deferred_blocks += 1
            return None
        return self._confirm()


def vosk_recognizer_factory(
    model_dir: Path, alias_to_persona: Mapping[str, str]
) -> tuple[Callable[[], Recognizer], dict[str, WakeHit]]:
    """Carrega o modelo Vosk e devolve a fábrica de reconhecedores e as frases aceitas."""
    try:
        import vosk
    except ImportError as exc:
        raise VoiceUnavailableError(INSTALL_HINT) from exc
    vosk.SetLogLevel(-1)
    model = vosk.Model(str(model_dir))
    phrases = wake_phrase_map(
        alias_to_persona, has_word=lambda w: model.vosk_model_find_word(w) >= 0
    )
    if not phrases:
        raise VoiceUnavailableError(
            "Nenhum apelido das personas está no vocabulário do modelo Vosk."
        )
    grammar = build_wake_grammar(phrases)

    def factory() -> Recognizer:
        rec = vosk.KaldiRecognizer(model, SAMPLE_RATE, grammar)
        # Tempos e confiança só no resultado final: com SetPartialWords(True) e gramática,
        # o Vosk 0.3.45 devolve os parciais vazios (medido)
        rec.SetWords(True)
        return rec

    return factory, phrases


# --- Transcrição -------------------------------------------------------------------
class Transcriber(Protocol):
    def transcribe(self, pcm: bytes) -> str: ...


class WhisperTranscriber:
    """faster-whisper na CPU (int8), carregado uma vez e em segundo plano."""

    def __init__(
        self,
        model_name: str | None = None,
        models_dir: Path = WHISPER_DIR,
        cpu_threads: int | None = None,
        compute_type: str = "int8",
    ) -> None:
        self.model_name = model_name or stt_model_name()
        self.models_dir = models_dir
        # i5-1235U (12 threads): small leva ~7,6 s com 2 threads, ~5,9 s com 4 e ~4,8 s com 8
        self.cpu_threads = cpu_threads or max(1, min(8, os.cpu_count() or 4))
        self.compute_type = compute_type
        self._model: Any = None
        self._lock = threading.Lock()
        self.error: str | None = None
        self.load_seconds: float | None = None

    @property
    def loaded(self) -> bool:
        return self._model is not None

    def load(self) -> None:
        with self._lock:
            if self._model is not None:
                return
            try:
                from faster_whisper import WhisperModel
            except ImportError as exc:
                self.error = INSTALL_HINT
                raise VoiceUnavailableError(INSTALL_HINT) from exc
            started = time.perf_counter()
            self.models_dir.mkdir(parents=True, exist_ok=True)
            try:
                self._model = WhisperModel(
                    self.model_name,
                    device="cpu",
                    compute_type=self.compute_type,
                    cpu_threads=self.cpu_threads,
                    download_root=str(self.models_dir),
                )
            except Exception as exc:
                self.error = f"Não foi possível carregar o Whisper '{self.model_name}': {exc}"
                raise VoiceUnavailableError(self.error) from exc
            self.error = None
            self.load_seconds = time.perf_counter() - started

    def preload_async(self) -> threading.Thread:
        def worker() -> None:
            try:
                self.load()
            except VoiceUnavailableError:
                pass

        thread = threading.Thread(target=worker, name="voz-whisper", daemon=True)
        thread.start()
        return thread

    def transcribe(self, pcm: bytes) -> str:
        self.load()
        import numpy as np

        audio = np.frombuffer(pcm, dtype="<i2").astype(np.float32) / 32768.0
        if audio.size < SAMPLE_RATE // 10:
            return ""
        segments, _info = self._model.transcribe(
            audio,
            language="pt",
            beam_size=1,
            vad_filter=False,
            condition_on_previous_text=False,
            without_timestamps=True,
        )
        return " ".join(s.text.strip() for s in segments if s.text.strip())


# --- Microfone, bipe e atalho ------------------------------------------------------
class AudioSource(Protocol):
    def open(self) -> None: ...
    def close(self) -> None: ...
    def read(self, timeout: float) -> bytes | None: ...
    def drain(self) -> None: ...


class MicrophoneStream:
    """Microfone padrão em PCM 16 kHz mono int16, em blocos de 240 ms numa fila."""

    def __init__(self, block_frames: int = BLOCK_FRAMES, device: int | str | None = None) -> None:
        self.blocksize = FRAME_SAMPLES * block_frames
        self.device = device
        self._queue: queue.Queue[bytes] = queue.Queue(maxsize=64)
        self._stream: Any = None

    @property
    def is_open(self) -> bool:
        return self._stream is not None

    def open(self) -> None:
        if self._stream is not None:
            return
        try:
            import sounddevice as sd
        except (ImportError, OSError) as exc:
            raise VoiceUnavailableError(INSTALL_HINT) from exc

        def callback(indata: Any, _frames: int, _time: Any, _status: Any) -> None:
            try:
                self._queue.put_nowait(bytes(indata))
            except queue.Full:
                pass  # consumidor atrasado: perder um bloco é melhor que acumular atraso

        try:
            stream = sd.RawInputStream(
                samplerate=SAMPLE_RATE,
                blocksize=self.blocksize,
                device=self.device,
                channels=1,
                dtype="int16",
                callback=callback,
            )
            stream.start()
        except Exception as exc:
            raise VoiceUnavailableError(f"Microfone indisponível: {exc}") from exc
        self._stream = stream

    def close(self) -> None:
        stream, self._stream = self._stream, None
        if stream is not None:
            try:
                stream.stop()
                stream.close()
            except Exception:
                pass
        self.drain()

    def read(self, timeout: float) -> bytes | None:
        try:
            return self._queue.get(timeout=timeout)
        except queue.Empty:
            return None

    def drain(self) -> None:
        while True:
            try:
                self._queue.get_nowait()
            except queue.Empty:
                return


def make_beep_wav(path: Path, sample_rate: int = 22_050) -> Path:
    """Bipe curto em dois tons (~130 ms) com envelope suave, gerado sem dependências."""
    samples: list[int] = []
    for freq, dur in ((880.0, 0.06), (1320.0, 0.07)):
        n = int(sample_rate * dur)
        for i in range(n):
            env = min(1.0, i / (0.008 * sample_rate), (n - i) / (0.012 * sample_rate))
            samples.append(int(9000 * env * math.sin(2 * math.pi * freq * i / sample_rate)))
    with wave.open(str(path), "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(sample_rate)
        wav.writeframes(struct.pack(f"<{len(samples)}h", *samples))
    return path


_BEEP_PATH: Path | None = None


def play_ready_sound() -> None:
    """Toca o bipe de "ouvindo" sem bloquear (só no Windows)."""
    global _BEEP_PATH
    if sys.platform != "win32":
        return
    try:
        import winsound

        if _BEEP_PATH is None or not _BEEP_PATH.is_file():
            _BEEP_PATH = make_beep_wav(Path(tempfile.gettempdir()) / "assistente_voz_bipe.wav")
        winsound.PlaySound(
            str(_BEEP_PATH), winsound.SND_FILENAME | winsound.SND_ASYNC | winsound.SND_NODEFAULT
        )
    except Exception:
        pass


MOD_ALT = 0x0001
MOD_CONTROL = 0x0002
MOD_NOREPEAT = 0x4000
VK_SPACE = 0x20
WM_HOTKEY = 0x0312
WM_QUIT = 0x0012
WM_USER = 0x0400
PM_NOREMOVE = 0x0000
HOTKEY_LABEL = "Ctrl+Alt+Espaço"


class GlobalHotkey:
    """Atalho global do Windows (RegisterHotKey via ctypes) numa thread com laço de mensagens.

    Funciona com a janela recolhida ou sem foco. Em outros sistemas, start() devolve False.
    """

    def __init__(
        self,
        callback: Callable[[], None],
        modifiers: int = MOD_CONTROL | MOD_ALT,
        vk: int = VK_SPACE,
        hotkey_id: int = 0xA551,
    ) -> None:
        self.callback = callback
        self.modifiers = modifiers
        self.vk = vk
        self.hotkey_id = hotkey_id
        self.registered = False
        self.error = ""
        self._thread: threading.Thread | None = None
        self._thread_id = 0
        self._ready = threading.Event()

    def start(self, timeout: float = 2.0) -> bool:
        if sys.platform != "win32":
            self.error = "Atalho global só existe no Windows."
            return False
        if self._thread is not None:
            return self.registered
        self._thread = threading.Thread(target=self._run, name="voz-atalho", daemon=True)
        self._thread.start()
        self._ready.wait(timeout)
        return self.registered

    def _run(self) -> None:
        from ctypes import wintypes

        user32 = ctypes.WinDLL("user32", use_last_error=True)
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        user32.RegisterHotKey.argtypes = [wintypes.HWND, ctypes.c_int, wintypes.UINT, wintypes.UINT]
        user32.RegisterHotKey.restype = wintypes.BOOL
        user32.UnregisterHotKey.argtypes = [wintypes.HWND, ctypes.c_int]
        user32.GetMessageW.argtypes = [
            ctypes.POINTER(wintypes.MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT
        ]
        user32.GetMessageW.restype = wintypes.BOOL
        user32.PeekMessageW.argtypes = [
            ctypes.POINTER(wintypes.MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT, wintypes.UINT
        ]
        msg = wintypes.MSG()
        # Cria a fila de mensagens da thread antes de qualquer PostThreadMessage
        user32.PeekMessageW(ctypes.byref(msg), None, WM_USER, WM_USER, PM_NOREMOVE)
        self._thread_id = kernel32.GetCurrentThreadId()
        ok = user32.RegisterHotKey(None, self.hotkey_id, self.modifiers | MOD_NOREPEAT, self.vk)
        if not ok:
            code = ctypes.get_last_error()
            self.error = (
                f"{HOTKEY_LABEL} já está em uso por outro programa (erro {code})."
                if code == 1409
                else f"Não foi possível registrar {HOTKEY_LABEL} (erro {code})."
            )
            self._ready.set()
            return
        self.registered = True
        self._ready.set()
        try:
            while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
                if msg.message == WM_HOTKEY and msg.wParam == self.hotkey_id:
                    try:
                        self.callback()
                    except Exception:
                        pass
        finally:
            user32.UnregisterHotKey(None, self.hotkey_id)
            self.registered = False

    def stop(self) -> None:
        thread = self._thread
        if thread is None:
            return
        if self._thread_id and sys.platform == "win32":
            from ctypes import wintypes

            user32 = ctypes.WinDLL("user32", use_last_error=True)
            user32.PostThreadMessageW.argtypes = [
                wintypes.DWORD, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM
            ]
            user32.PostThreadMessageW(self._thread_id, WM_QUIT, 0, 0)
        thread.join(timeout=1.0)
        self._thread = None


# --- Máquina de estados e motor ----------------------------------------------------
class VoiceState(Enum):
    IDLE = "ocioso"
    LISTENING = "ouvindo"
    TRANSCRIBING = "transcrevendo"
    RESPONDING = "respondendo"


_TRANSITIONS: dict[VoiceState, frozenset[VoiceState]] = {
    VoiceState.IDLE: frozenset({VoiceState.LISTENING}),
    VoiceState.LISTENING: frozenset({VoiceState.TRANSCRIBING, VoiceState.IDLE}),
    VoiceState.TRANSCRIBING: frozenset({VoiceState.RESPONDING, VoiceState.IDLE}),
    # Novo gatilho durante a resposta interrompe a fala e volta a ouvir
    VoiceState.RESPONDING: frozenset({VoiceState.IDLE, VoiceState.LISTENING}),
}


class VoiceStateMachine:
    """ocioso → ouvindo → transcrevendo → respondendo → ocioso (qualquer um volta a ocioso)."""

    def __init__(self, on_change: Callable[[VoiceState, VoiceState], None] | None = None) -> None:
        self._state = VoiceState.IDLE
        self._lock = threading.Lock()
        self._on_change = on_change
        self.history: list[VoiceState] = [VoiceState.IDLE]

    @property
    def state(self) -> VoiceState:
        return self._state

    def can(self, target: VoiceState) -> bool:
        return target in _TRANSITIONS[self._state]

    def to(self, target: VoiceState, expected: VoiceState | None = None) -> bool:
        """Muda de estado se a transição for válida (e se o estado atual for o esperado)."""
        with self._lock:
            current = self._state
            if expected is not None and current != expected:
                return False
            if target not in _TRANSITIONS[current]:
                return False
            self._state = target
            self.history.append(target)
        if self._on_change is not None:
            self._on_change(current, target)
        return True


@dataclass(frozen=True, slots=True)
class VoiceRequest:
    """Pedido falado pronto para o /api/chat."""

    request_id: int
    text: str  # o que vai ao servidor (com o apelido na frente, se veio da palavra)
    transcript: str  # o que o Whisper ouviu
    source: str  # "botão", "atalho" ou "palavra"
    wake: WakeHit | None = None
    timings: dict[str, float] = field(default_factory=dict)


@dataclass(slots=True)
class _Trigger:
    source: str
    wake: WakeHit | None = None
    tail: bytes = b""
    started_at: float = 0.0


class VoiceEngine:
    """Coordena microfone, palavra de ativação, gravação e transcrição numa thread própria.

    Callbacks (chamados fora da thread do Tk; a janela os repassa com root.after):
    on_state(estado, detalhe), on_request(VoiceRequest) e on_notice(texto).
    A janela chama finish_response(request_id) quando terminar de falar a resposta.
    """

    RESPONSE_TIMEOUT_S = 180.0

    def __init__(
        self,
        *,
        alias_to_persona: Mapping[str, str],
        on_state: Callable[[VoiceState, str], None],
        on_request: Callable[[VoiceRequest], None],
        on_notice: Callable[[str], None],
        transcriber: Transcriber | None = None,
        audio_source: AudioSource | None = None,
        detector_factory: Callable[[], SpeechDetector] = make_speech_detector,
        recorder_config: RecorderConfig | None = None,
        wake_model_dir: Path | None = None,
        wake_factory: Callable[[], WakeWordDetector] | None = None,
        beep: Callable[[], None] = play_ready_sound,
    ) -> None:
        self.alias_to_persona = dict(alias_to_persona)
        self._on_state = on_state
        self._on_request = on_request
        self._on_notice = on_notice
        self.transcriber = transcriber or WhisperTranscriber()
        self.audio = audio_source or MicrophoneStream()
        self._detector_factory = detector_factory
        self.recorder_config = recorder_config or RecorderConfig()
        self._wake_model_dir = wake_model_dir
        self._wake_factory = wake_factory
        self._beep = beep
        self.machine = VoiceStateMachine(on_change=self._state_changed)
        self._triggers: queue.Queue[_Trigger] = queue.Queue()
        self._stop_listening = threading.Event()
        self._running = threading.Event()
        self._thread: threading.Thread | None = None
        self._wake_enabled = False
        self._wake: WakeWordDetector | None = None
        self._wake_failed = False
        self._request_seq = 0
        self._current_request = 0
        self._responding_since = 0.0
        self._needs_flush = False
        self.last_timings: dict[str, float] = {}

    # API usada pela janela (qualquer thread)
    @property
    def state(self) -> VoiceState:
        return self.machine.state

    @property
    def wake_enabled(self) -> bool:
        return self._wake_enabled

    def start(self) -> None:
        if self._thread is not None:
            return
        self._running.set()
        self._thread = threading.Thread(target=self._loop, name="voz", daemon=True)
        self._thread.start()

    def shutdown(self) -> None:
        self._running.clear()
        self._stop_listening.set()
        thread, self._thread = self._thread, None
        if thread is not None:
            thread.join(timeout=2.0)
        self.audio.close()

    def set_wake_enabled(self, enabled: bool) -> None:
        self._wake_enabled = bool(enabled)
        self._wake_failed = False

    def trigger(self, source: str) -> bool:
        """Botão ou atalho. Durante a escuta, um segundo toque encerra a gravação."""
        state = self.machine.state
        if state == VoiceState.LISTENING:
            self._stop_listening.set()
            return True
        if state == VoiceState.TRANSCRIBING:
            return False
        self._triggers.put(_Trigger(source=source, started_at=time.perf_counter()))
        return True

    def finish_response(self, request_id: int | None = None) -> None:
        """A janela terminou de mostrar e falar a resposta (ou desistiu)."""
        if request_id is not None and request_id != self._current_request:
            return
        self.machine.to(VoiceState.IDLE, expected=VoiceState.RESPONDING)

    # Interno
    def _state_changed(self, _old: VoiceState, new: VoiceState) -> None:
        if new == VoiceState.RESPONDING:
            self._responding_since = time.monotonic()
        elif new == VoiceState.IDLE:
            self._needs_flush = True
        try:
            self._on_state(new, "")
        except Exception:
            pass

    def _notice(self, text: str) -> None:
        try:
            self._on_notice(text)
        except Exception:
            pass

    def _ensure_wake(self) -> WakeWordDetector | None:
        if self._wake is not None or self._wake_failed:
            return self._wake
        try:
            if self._wake_factory is not None:
                self._wake = self._wake_factory()
            else:
                model_dir = self._wake_model_dir or find_vosk_model()
                if model_dir is None:
                    raise VoiceUnavailableError(
                        f"Modelo {VOSK_MODEL_NAME} ausente: "
                        "rode python scripts/baixar_modelos_voz.py."
                    )
                factory, phrases = vosk_recognizer_factory(model_dir, self.alias_to_persona)
                self._wake = WakeWordDetector(factory, phrases, detector=self._detector_factory())
        except Exception as exc:
            self._wake_failed = True
            self._notice(f"Palavra de ativação indisponível: {exc}")
            return None
        return self._wake

    def _loop(self) -> None:
        while self._running.is_set():
            try:
                self._tick()
            except Exception as exc:  # nunca derruba a thread de voz
                self._notice(f"Erro na voz: {exc}")
                self.machine.to(VoiceState.IDLE)
                time.sleep(0.5)
        self.audio.close()

    def _tick(self) -> None:
        state = self.machine.state
        if state == VoiceState.RESPONDING and (
            time.monotonic() - self._responding_since > self.RESPONSE_TIMEOUT_S
        ):
            self.machine.to(VoiceState.IDLE, expected=VoiceState.RESPONDING)
        try:
            trig = self._triggers.get_nowait()
        except queue.Empty:
            trig = None
        if trig is not None:
            self._capture(trig)
            return
        listening_wake = self._wake_enabled and state == VoiceState.IDLE
        if listening_wake and self._ensure_wake() is not None:
            self._listen_for_wake()
            return
        if self.audio_is_open() and state == VoiceState.IDLE and not self._wake_enabled:
            self.audio.close()
        try:
            trig = self._triggers.get(timeout=0.3)
        except queue.Empty:
            return
        self._capture(trig)

    def audio_is_open(self) -> bool:
        return bool(getattr(self.audio, "is_open", False))

    def _listen_for_wake(self) -> None:
        wake = self._wake
        assert wake is not None
        try:
            self.audio.open()
        except VoiceUnavailableError as exc:
            self._wake_enabled = False
            self._notice(str(exc))
            return
        if self._needs_flush:
            # Ao voltar a ocioso: descarta o que o microfone ouviu durante a resposta
            self._needs_flush = False
            self.audio.drain()
            wake.reset()
        block = self.audio.read(timeout=0.3)
        if block is None or not self._wake_enabled or self.machine.state != VoiceState.IDLE:
            return
        detection = wake.feed(block)
        if detection is not None:
            self._capture(
                _Trigger(
                    source="palavra",
                    wake=detection.hit,
                    tail=detection.tail,
                    started_at=time.perf_counter(),
                )
            )

    def _capture(self, trig: _Trigger) -> None:
        if not self.machine.to(VoiceState.LISTENING):
            return
        self._stop_listening.clear()
        self._beep()
        timings: dict[str, float] = {}
        try:
            self.audio.open()
        except VoiceUnavailableError as exc:
            self._notice(str(exc))
            self.machine.to(VoiceState.IDLE)
            return
        recorder = UtteranceRecorder(self._detector_factory(), self.recorder_config)
        if trig.tail:
            recorder.feed(trig.tail)
        silent_reads = 0
        while recorder.end_reason is None:
            if self._stop_listening.is_set() or not self._running.is_set():
                recorder.stop()
                break
            block = self.audio.read(timeout=0.3)
            if block is None:
                silent_reads += 1
                if silent_reads > 10:  # 3 s sem nenhum bloco: microfone parou
                    self._notice("O microfone parou de enviar áudio.")
                    recorder.stop()
                    break
                continue
            silent_reads = 0
            recorder.feed(block)
        recorded_at = time.perf_counter()
        timings["gravacao_s"] = recorder.duration_s
        if not self._wake_enabled:
            self.audio.close()  # solta o microfone (o Windows deixa de mostrar o ícone)
        if recorder.end_reason == EndReason.NO_SPEECH:
            if trig.wake is not None:
                # "Ei Painho" sem pedido: só troca a persona
                self._emit(trig, "", "", timings, switch_only=True)
            else:
                self._notice("Não ouvi nada.")
                self.machine.to(VoiceState.IDLE)
            self._after_capture()
            return
        self.machine.to(VoiceState.TRANSCRIBING)
        try:
            transcript = self.transcriber.transcribe(recorder.audio())
        except Exception as exc:
            self._notice(f"Falha na transcrição: {exc}")
            self.machine.to(VoiceState.IDLE)
            self._after_capture()
            return
        timings["transcricao_s"] = time.perf_counter() - recorded_at
        text = compose_request(transcript, trig.wake, self.alias_to_persona)
        if not text and trig.wake is None:
            self._notice("Não entendi. Tente de novo.")
            self.machine.to(VoiceState.IDLE)
            self._after_capture()
            return
        self._emit(trig, text, clean_transcript(transcript), timings, switch_only=not text)
        self._after_capture()

    def _emit(
        self,
        trig: _Trigger,
        text: str,
        transcript: str,
        timings: dict[str, float],
        *,
        switch_only: bool,
    ) -> None:
        if self.machine.state == VoiceState.LISTENING:
            self.machine.to(VoiceState.TRANSCRIBING)
        self._request_seq += 1
        self._current_request = self._request_seq
        self.last_timings = dict(timings)
        request = VoiceRequest(
            request_id=self._request_seq,
            text=text,
            transcript=transcript,
            source=trig.source,
            wake=trig.wake,
            timings=dict(timings),
        )
        self.machine.to(VoiceState.RESPONDING)
        try:
            self._on_request(request)
        except Exception as exc:
            self._notice(f"Erro ao enviar o pedido: {exc}")
            self.finish_response(request.request_id)
        if switch_only:
            # Não há resposta para falar: a janela só troca a persona
            self.finish_response(request.request_id)

    def _after_capture(self) -> None:
        # Áudio acumulado durante a gravação/transcrição não deve disparar a palavra de novo
        self.audio.drain()
        if self._wake is not None:
            self._wake.reset()
