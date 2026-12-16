"""Voz de entrada da janela flutuante: lógica testada sem áudio real e sem as deps de voz."""

from __future__ import annotations

import json
import math
import struct
import subprocess
import sys
import threading
import time
import wave
from pathlib import Path

import pytest

from app import voice_input as vi
from app.config import BASE_DIR
from app.personas import detect_persona_command, load_personas
from app.voice import DesktopVoiceSpeaker

PROJECT_PERSONAS = BASE_DIR / "config" / "personas.toml"
# Apelidos do projeto (config/personas.toml), sem depender do arquivo da fixture
ALIASES = {
    "zico pelado": "zico_pelado",
    "zico": "zico_pelado",
    "painho": "lule",
    "lule": "lule",
    "lula": "lule",
}
# Vocabulário parecido com o do vosk-model-small-pt-0.3: sem "painho" e sem "lule"
VOCAB = {"ei", "oi", "zico", "pelado", "lula", "pai", "ninho", "lu", "le"}

SILENCE = b"\x00\x00" * vi.FRAME_SAMPLES


def tone_frame(amplitude: int = 6000, freq: float = 220.0) -> bytes:
    samples = [
        int(amplitude * math.sin(2 * math.pi * freq * i / vi.SAMPLE_RATE))
        for i in range(vi.FRAME_SAMPLES)
    ]
    return struct.pack(f"<{len(samples)}h", *samples)


def frames(frame: bytes, seconds: float) -> list[bytes]:
    return [frame] * round(seconds * 1000 / vi.FRAME_MS)


def speech(seconds: float) -> list[bytes]:
    """Fala sintética: tom com uma pausa curta a cada 4 quadros (como entre sílabas)."""
    n = round(seconds * 1000 / vi.FRAME_MS)
    return [SILENCE if i % 4 == 0 else tone_frame() for i in range(n)]


def wait_for(cond, timeout: float = 3.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if cond():
            return True
        time.sleep(0.01)
    return cond()


# --- Gramática e chamado -----------------------------------------------------------
def test_grammar_comes_from_persona_aliases_and_vocabulary() -> None:
    phrases = vi.wake_phrase_map(ALIASES, has_word=VOCAB.__contains__)
    assert "ei painho" not in phrases  # fora do vocabulário: o Vosk ignoraria a palavra
    assert phrases["ei pai ninho"].persona_id == "lule"
    assert phrases["ei pai ninho"].alias == "painho"
    assert phrases["oi lu le"].alias == "lule"
    assert phrases["oi zico pelado"].persona_id == "zico_pelado"
    assert {p.split(" ", 1)[0] for p in phrases} == {"ei", "oi"}

    grammar = json.loads(vi.build_wake_grammar(phrases))
    assert grammar[-1] == "[unk]"
    assert sorted(grammar[:-1]) == sorted(phrases)
    assert len(grammar) == len(set(grammar))


def test_grammar_from_project_personas_file() -> None:
    registry = load_personas(PROJECT_PERSONAS)
    phrases = vi.wake_phrase_map(registry.alias_to_persona)
    assert phrases["ei painho"].persona_id == "lule"
    assert phrases["oi zico"].persona_id == "zico_pelado"
    # Sem filtro de vocabulário, a grafia alternativa também entra
    assert phrases["ei pai ninho"].alias == "painho"


def test_parse_wake_text_needs_whole_phrase() -> None:
    phrases = vi.wake_phrase_map(ALIASES, has_word=VOCAB.__contains__)
    hit = vi.parse_wake_text("ei pai ninho", phrases)
    assert hit is not None and hit.persona_id == "lule" and hit.alias == "painho"
    hit = vi.parse_wake_text("[unk] oi zico [unk]", phrases)
    assert hit is not None and hit.persona_id == "zico_pelado"
    assert vi.parse_wake_text("Oi, Lula!", phrases).persona_id == "lule"  # type: ignore[union-attr]
    for text in ("", "[unk]", "ei", "oi [unk]", "ei tudo bem", "lula"):
        assert vi.parse_wake_text(text, phrases) is None, text
    # Apelido sozinho só com allow_bare e sem "[unk]" (fala inteira)
    bare = vi.parse_wake_text("zico", phrases, allow_bare=True)
    assert bare is not None and bare.persona_id == "zico_pelado"
    assert vi.parse_wake_text("[unk] zico", phrases, allow_bare=True) is None


def test_phrase_end_time_and_confidence_skip_unknown_words() -> None:
    words = [
        {"word": "oi", "start": 0.6, "end": 0.9, "conf": 1.0},
        {"word": "pai", "start": 0.9, "end": 1.2, "conf": 0.8},
        {"word": "ninho", "start": 1.2, "end": 1.6, "conf": 0.7},
        {"word": "[unk]", "start": 1.7, "end": 2.4, "conf": 0.9},
    ]
    assert vi.phrase_end_time(words, "oi pai ninho") == 1.6
    assert vi.phrase_confidence(words, "oi pai ninho") == 0.7
    assert vi.phrase_end_time(words, "ei lula") is None


def test_compose_request_prefixes_alias_for_server_persona_switch() -> None:
    registry = load_personas(PROJECT_PERSONAS)
    hit = vi.WakeHit(persona_id="lule", alias="painho", phrase="ei pai ninho", spoken="pai ninho")
    text = vi.compose_request("Adiciona café na lista de compras.", hit, registry.alias_to_persona)
    assert text == "painho, Adiciona café na lista de compras."
    cmd = detect_persona_command(text, registry=registry)
    assert cmd.switched_to == "lule"
    assert cmd.cleaned_message == "Adiciona café na lista de compras."
    assert not cmd.switch_only

    # O Whisper transcreveu o chamado de novo: não duplica
    again = vi.compose_request("Ei, Painho, adiciona café.", hit, registry.alias_to_persona)
    assert again == "painho, adiciona café."
    # Outro apelido da mesma persona também sai
    lula = vi.compose_request("Lula: que horas são?", hit, registry.alias_to_persona)
    assert lula == "painho, que horas são?"
    # "oi zico" disparou antes do "pelado": o resto do apelido não vai para o pedido
    zico = vi.WakeHit(persona_id="zico_pelado", alias="zico", phrase="oi zico", spoken="zico")
    assert vi.compose_request("Pelado, liga a luz", zico, ALIASES) == "zico, liga a luz"
    # Sem palavra de ativação o texto vai como foi dito
    assert vi.compose_request("  que horas  são? ", None) == "que horas são?"
    # Só o chamado, ou alucinação do Whisper sobre silêncio, não vira pedido
    assert vi.compose_request("Painho.", hit, ALIASES) == ""
    assert vi.compose_request("Legendas pela comunidade Amara.org", None) == ""
    assert vi.compose_request("...", None) == ""


# --- Máquina de estados ------------------------------------------------------------
def test_state_machine_happy_path_and_invalid_transitions() -> None:
    seen: list[tuple[vi.VoiceState, vi.VoiceState]] = []
    machine = vi.VoiceStateMachine(on_change=lambda old, new: seen.append((old, new)))
    S = vi.VoiceState
    assert machine.state == S.IDLE
    assert not machine.to(S.TRANSCRIBING)  # não pula a escuta
    assert not machine.to(S.RESPONDING)
    assert machine.to(S.LISTENING)
    assert not machine.to(S.RESPONDING)  # precisa transcrever antes
    assert machine.to(S.TRANSCRIBING)
    assert machine.to(S.RESPONDING)
    # finish_response de um pedido antigo não derruba um estado que já mudou
    assert not machine.to(S.IDLE, expected=S.LISTENING)
    assert machine.to(S.IDLE, expected=S.RESPONDING)
    assert machine.history == [S.IDLE, S.LISTENING, S.TRANSCRIBING, S.RESPONDING, S.IDLE]
    assert seen[0] == (S.IDLE, S.LISTENING)
    # Novo gatilho durante a resposta volta a ouvir; desistir na escuta volta a ocioso
    machine.to(S.LISTENING)
    machine.to(S.TRANSCRIBING)
    machine.to(S.RESPONDING)
    assert machine.to(S.LISTENING)
    assert machine.to(S.IDLE)


# --- Detecção de fala e corte por silêncio ------------------------------------------
def test_energy_detector_separates_tone_from_silence() -> None:
    det = vi.EnergyDetector()
    assert not det.is_speech(SILENCE)
    assert det.is_speech(tone_frame())
    assert vi.frame_rms(tone_frame(1000)) == pytest.approx(1000 / math.sqrt(2), rel=0.02)


def test_recorder_ends_after_silence_and_trims_tail() -> None:
    rec = vi.UtteranceRecorder(vi.EnergyDetector())
    stream = frames(SILENCE, 0.3) + speech(1.2) + frames(SILENCE, 2.0)
    reason = None
    fed = 0
    for frame in stream:
        fed += 1
        reason = rec.feed_frame(frame)
        if reason:
            break
    assert reason == vi.EndReason.SILENCE
    # Fecha com ~0,8 s de silêncio depois da fala (não espera os 2 s)
    assert fed == round(0.3 / 0.03) + round(1.2 / 0.03) + round(0.8 / 0.03)
    # Áudio enviado ao Whisper guarda só ~0,2 s do silêncio final
    sent_s = len(rec.audio()) / 2 / vi.SAMPLE_RATE
    assert sent_s == pytest.approx(0.3 + 1.2 + 0.2, abs=0.031)


def test_recorder_accepts_blocks_of_any_size() -> None:
    rec = vi.UtteranceRecorder(vi.EnergyDetector())
    data = b"".join(speech(0.6) + frames(SILENCE, 1.0))
    for start in range(0, len(data), 1000):  # blocos que não fecham quadro
        if rec.feed(data[start : start + 1000]):
            break
    assert rec.end_reason == vi.EndReason.SILENCE


def test_recorder_max_length_no_speech_and_beep() -> None:
    cfg = vi.RecorderConfig(max_s=2.0, start_timeout_s=1.0)
    long_speech = vi.UtteranceRecorder(vi.EnergyDetector(), cfg)
    for frame in speech(3.0):
        if long_speech.feed_frame(frame):
            break
    assert long_speech.end_reason == vi.EndReason.MAX_LENGTH
    assert long_speech.duration_s == pytest.approx(2.0, abs=0.031)

    quiet = vi.UtteranceRecorder(vi.EnergyDetector(), cfg)
    for frame in frames(SILENCE, 3.0):
        if quiet.feed_frame(frame):
            break
    assert quiet.end_reason == vi.EndReason.NO_SPEECH

    # O bipe de aviso (~120 ms) não conta como fala nem fecha a gravação por silêncio
    beep = vi.UtteranceRecorder(vi.EnergyDetector(), cfg)
    for frame in frames(tone_frame(9000, 1320), 0.12) + frames(SILENCE, 3.0):
        if beep.feed_frame(frame):
            break
    assert beep.end_reason == vi.EndReason.NO_SPEECH

    manual = vi.UtteranceRecorder(vi.EnergyDetector())
    for frame in speech(0.5):
        manual.feed_frame(frame)
    assert manual.stop() == vi.EndReason.MANUAL


# --- Palavra de ativação com reconhecedor falso -------------------------------------
class FakeRecognizer:
    """Imita o KaldiRecognizer: devolve o roteiro conforme o áudio recebido."""

    def __init__(
        self, script: list[tuple[float, str]], final: dict, accept_at: float | None = None
    ) -> None:
        self.script = script  # (segundos recebidos, parcial)
        self.final = final
        self.accept_at = accept_at
        self.received = 0

    @property
    def seconds(self) -> float:
        return self.received / 2 / vi.SAMPLE_RATE

    def AcceptWaveform(self, data: bytes) -> bool:  # noqa: N802
        self.received += len(data)
        return self.accept_at is not None and self.seconds >= self.accept_at

    def Result(self) -> str:  # noqa: N802
        return json.dumps(self.final)

    def PartialResult(self) -> str:  # noqa: N802
        partial = ""
        for at, text in self.script:
            if self.seconds >= at:
                partial = text
        return json.dumps({"partial": partial})

    def FinalResult(self) -> str:  # noqa: N802
        return json.dumps(self.final)


def _words(*items: tuple[str, float, float, float]) -> list[dict]:
    return [{"word": w, "start": s, "end": e, "conf": c} for w, s, e, c in items]


BLOCK = vi.FRAME_BYTES * vi.BLOCK_FRAMES


def _block(spoken: bool, marker: int = 0) -> bytes:
    """Bloco de 240 ms; com fala, o 1º quadro é tom (marcado) e há pausas curtas."""
    if not spoken:
        return SILENCE * vi.BLOCK_FRAMES
    parts = speech(vi.BLOCK_FRAMES * vi.FRAME_MS / 1000)
    parts[0] = tone_frame()
    if marker:
        parts[0] = struct.pack("<h", marker) + parts[0][2:]
    return b"".join(parts)


def test_wake_detector_confirms_partial_and_keeps_the_request_audio() -> None:
    phrases = vi.wake_phrase_map(ALIASES, has_word=VOCAB.__contains__)
    final = {
        "text": "oi pai ninho [unk]",
        "result": _words(
            ("oi", 0.2, 0.4, 1.0), ("pai", 0.4, 0.6, 0.9), ("ninho", 0.6, 0.72, 0.9),
            ("[unk]", 0.8, 0.96, 0.8),
        ),
    }
    rec = FakeRecognizer([(0.72, "oi pai"), (0.96, "oi pai ninho")], final)
    det = vi.WakeWordDetector(lambda: rec, phrases, detector=vi.EnergyDetector(), clock=lambda: 9.0)
    found = None
    for i in range(6):
        found = det.feed(_block(True, marker=i + 1))
        if found:
            break
    assert found is not None
    assert found.hit.persona_id == "lule" and found.hit.alias == "painho"
    assert found.detected_at == 9.0
    # Recorta a partir de 0,72 s: o resto do 3º bloco (0,48–0,72 s) fica de fora
    assert len(found.tail) == round((0.96 - 0.72) * vi.SAMPLE_RATE) * 2
    assert found.tail[:2] == struct.pack("<h", 4)  # começa no 4º bloco


def test_wake_detector_skips_silence_and_rejects_false_alarm() -> None:
    phrases = vi.wake_phrase_map(ALIASES, has_word=VOCAB.__contains__)
    created: list[FakeRecognizer] = []

    def factory() -> FakeRecognizer:
        rec = FakeRecognizer([(0.2, "ei lula")], {"text": "[unk]", "result": []})
        created.append(rec)
        return rec

    det = vi.WakeWordDetector(factory, phrases, detector=vi.EnergyDetector())
    for _ in range(10):
        assert det.feed(_block(False)) is None
    assert det.blocks_skipped == 10 and det.blocks_fed == 0  # em silêncio nem chama o Vosk
    # Parcial bate, mas o resultado final não confirma: nada dispara
    assert det.feed(_block(True)) is None
    assert len(created) == 2  # reconhecedor recomeçado depois do alarme falso


def test_wake_detector_waits_for_longer_alias_and_ends_on_silence() -> None:
    phrases = vi.wake_phrase_map(ALIASES, has_word=VOCAB.__contains__)
    final = {
        "text": "oi zico pelado",
        "result": _words(
            ("oi", 0.0, 0.2, 1.0), ("zico", 0.2, 0.4, 1.0), ("pelado", 0.4, 0.7, 1.0)
        ),
    }
    rec = FakeRecognizer([(0.24, "oi zico"), (0.48, "oi zico"), (0.72, "oi zico pelado")], final)
    det = vi.WakeWordDetector(lambda: rec, phrases)
    results = [det.feed(_block(True)) for _ in range(3)]
    assert results[:2] == [None, None]  # "oi zico" espera: pode virar "oi zico pelado"
    assert results[2] is not None and results[2].hit.phrase == "oi zico pelado"

    # Apelido sozinho: só no fim da fala (silêncio) e com confiança alta
    for conf, expected in ((0.6, None), (0.95, "zico_pelado")):
        final = {"text": "zico", "result": _words(("zico", 0.3, 0.6, conf))}
        rec = FakeRecognizer([], final)
        det = vi.WakeWordDetector(lambda r=rec: r, phrases, detector=vi.EnergyDetector())
        out = [det.feed(b) for b in (_block(True), _block(True), _block(False), _block(False))]
        hit = next((o for o in out if o), None)
        assert (hit.hit.persona_id if hit else None) == expected


# --- Motor completo com microfone e Whisper falsos ----------------------------------
class FakeAudio:
    def __init__(self, blocks: list[bytes]) -> None:
        self.blocks = list(blocks)
        self.is_open = False
        self.opened = 0

    def open(self) -> None:
        self.is_open = True
        self.opened += 1

    def close(self) -> None:
        self.is_open = False

    def read(self, timeout: float) -> bytes | None:
        if self.blocks:
            return self.blocks.pop(0)
        return SILENCE * vi.BLOCK_FRAMES

    def drain(self) -> None:
        pass


class FakeTranscriber:
    def __init__(self, text: str) -> None:
        self.text = text
        self.calls: list[int] = []

    def transcribe(self, pcm: bytes) -> str:
        self.calls.append(len(pcm))
        return self.text


def _engine(blocks: list[bytes], text: str = "adiciona café na lista"):
    states: list[vi.VoiceState] = []
    requests: list[vi.VoiceRequest] = []
    notices: list[str] = []
    got = threading.Event()
    audio = FakeAudio(blocks)
    stt = FakeTranscriber(text)
    beeps: list[int] = []

    def on_request(req: vi.VoiceRequest) -> None:
        requests.append(req)
        got.set()

    def on_notice(msg: str) -> None:
        notices.append(msg)
        got.set()

    engine = vi.VoiceEngine(
        alias_to_persona=ALIASES,
        on_state=lambda state, _d: states.append(state),
        on_request=on_request,
        on_notice=on_notice,
        transcriber=stt,
        audio_source=audio,
        detector_factory=vi.EnergyDetector,
        beep=lambda: beeps.append(1),
    )
    return engine, states, requests, notices, got, audio, stt, beeps


def test_engine_flow_idle_listening_transcribing_responding() -> None:
    speech = [_block(True)] * 4 + [_block(False)] * 5
    engine, states, requests, notices, got, audio, stt, beeps = _engine(speech)
    engine.start()
    try:
        assert engine.trigger("atalho")
        assert got.wait(5), "o pedido não chegou"
        S = vi.VoiceState
        assert engine.state == S.RESPONDING
        assert states == [S.LISTENING, S.TRANSCRIBING, S.RESPONDING]
        assert beeps == [1]  # sinal imediato
        req = requests[0]
        assert req.text == "adiciona café na lista" and req.source == "atalho"
        assert req.wake is None and "transcricao_s" in req.timings
        assert stt.calls and stt.calls[0] > 0
        assert not audio.is_open  # sem palavra de ativação, solta o microfone
        engine.finish_response(req.request_id + 99)  # pedido antigo: ignora
        assert engine.state == S.RESPONDING
        engine.finish_response(req.request_id)
        assert engine.state == S.IDLE
    finally:
        engine.shutdown()


def test_engine_reports_no_speech_and_returns_to_idle() -> None:
    engine, states, requests, notices, got, *_ = _engine([])
    engine.recorder_config = vi.RecorderConfig(start_timeout_s=0.5)
    engine.start()
    try:
        engine.trigger("botão")
        assert got.wait(5)
        assert notices == ["Não ouvi nada."] and not requests
        assert wait_for(lambda: engine.state == vi.VoiceState.IDLE)
        assert states == [vi.VoiceState.LISTENING, vi.VoiceState.IDLE]
    finally:
        engine.shutdown()


def test_engine_wake_word_prefixes_alias_and_switch_only() -> None:
    phrases = vi.wake_phrase_map(ALIASES, has_word=VOCAB.__contains__)
    final = {"text": "ei lula", "result": _words(("ei", 0.0, 0.1, 1.0), ("lula", 0.1, 0.3, 1.0))}

    def wake_factory() -> vi.WakeWordDetector:
        return vi.WakeWordDetector(
            lambda: FakeRecognizer([(0.24, "ei lula")], final),
            phrases,
            detector=vi.EnergyDetector(),
        )

    speech = [_block(True)] * 4 + [_block(False)] * 5
    engine, states, requests, notices, got, *_ = _engine(speech, text="Lula, liga a luz.")
    engine._wake_factory = wake_factory
    engine.set_wake_enabled(True)
    engine.start()
    try:
        assert got.wait(5)
        req = requests[0]
        assert req.source == "palavra" and req.wake is not None
        assert req.wake.persona_id == "lule"
        assert req.text == "lula, liga a luz."
        assert req.transcript == "Lula, liga a luz."
    finally:
        engine.shutdown()

    # "Ei Lula" e nada mais: pedido vazio que só troca a persona, e volta a ocioso
    engine, states, requests, notices, got, *_ = _engine([_block(True)] * 2)
    engine._wake_factory = wake_factory
    engine.recorder_config = vi.RecorderConfig(start_timeout_s=0.5)
    engine.set_wake_enabled(True)
    engine.start()
    try:
        assert got.wait(5)
        assert requests[0].text == "" and requests[0].wake is not None
        assert wait_for(lambda: engine.state == vi.VoiceState.IDLE)
    finally:
        engine.shutdown()


# --- Sem dependências --------------------------------------------------------------
def test_missing_dependencies_are_reported_with_install_hint(tmp_path: Path) -> None:
    none = vi.check_voice_support(models_dir=tmp_path, has_module=lambda _name: False)
    assert not none.input_ok and not none.wake_ok
    assert "requirements-voz.txt" in none.hint
    assert "faster-whisper" in none.missing_input

    no_model = vi.check_voice_support(models_dir=tmp_path, has_module=lambda _name: True)
    assert no_model.input_ok and not no_model.wake_ok
    assert "baixar_modelos_voz.py" in no_model.hint

    (tmp_path / vi.VOSK_MODEL_NAME).mkdir()
    (tmp_path / vi.VOSK_MODEL_NAME / "final.mdl").write_bytes(b"")
    full = vi.check_voice_support(models_dir=tmp_path, has_module=lambda _name: True)
    assert full.wake_ok and full.hint == ""


def test_components_fail_gracefully_without_packages(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("faster_whisper", "sounddevice", "vosk", "webrtcvad"):
        monkeypatch.setitem(sys.modules, name, None)  # import falha como se não existisse
    assert not vi._has_module("faster_whisper")
    with pytest.raises(vi.VoiceUnavailableError, match="requirements-voz"):
        vi.WhisperTranscriber(model_name="small").load()
    with pytest.raises(vi.VoiceUnavailableError):
        vi.MicrophoneStream().open()
    with pytest.raises(vi.VoiceUnavailableError):
        vi.vosk_recognizer_factory(Path("."), ALIASES)
    assert isinstance(vi.make_speech_detector(), vi.EnergyDetector)


def test_module_import_does_not_load_voice_packages() -> None:
    code = (
        "import sys, app.voice_input; "
        "print(sorted(m for m in ('numpy','sounddevice','vosk','faster_whisper','webrtcvad') "
        "if m in sys.modules))"
    )
    out = subprocess.run(
        [sys.executable, "-c", code], cwd=BASE_DIR, capture_output=True, text=True, timeout=60
    )
    assert out.returncode == 0, out.stderr
    assert out.stdout.strip() == "[]"


def test_hotkey_off_windows_and_stt_model_setting(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "platform", "linux")
    hotkey = vi.GlobalHotkey(lambda: None)
    assert hotkey.start() is False and "Windows" in hotkey.error
    hotkey.stop()
    assert vi.stt_model_name({"VOICE_STT_MODEL": " base "}) == "base"
    assert vi.stt_model_name({}) == "small"


def test_beep_wav_and_speaker_done_callback(tmp_path: Path) -> None:
    path = vi.make_beep_wav(tmp_path / "bipe.wav")
    with wave.open(str(path)) as wav:
        assert wav.getnchannels() == 1
        assert 0.1 < wav.getnframes() / wav.getframerate() < 0.2
    called: list[int] = []
    DesktopVoiceSpeaker().speak("", on_done=lambda: called.append(1))
    assert called == [1]  # nada a falar: avisa na hora (a janela libera o estado)


# --- Com as dependências instaladas (pulados na CI) ---------------------------------
def test_webrtc_detector_with_package() -> None:
    pytest.importorskip("webrtcvad")
    det = vi.WebRtcDetector()
    assert not det.is_speech(SILENCE)
    assert not det.is_speech(b"\x00" * 10)  # quadro de tamanho errado


def test_vosk_grammar_with_real_model() -> None:
    pytest.importorskip("vosk")
    model_dir = vi.find_vosk_model()
    if model_dir is None:
        pytest.skip("modelo Vosk não baixado (python scripts/baixar_modelos_voz.py)")
    factory, phrases = vi.vosk_recognizer_factory(model_dir, ALIASES)
    assert "ei pai ninho" in phrases and "ei painho" not in phrases
    det = vi.WakeWordDetector(factory, phrases, detector=vi.EnergyDetector())
    assert all(det.feed(SILENCE * vi.BLOCK_FRAMES) is None for _ in range(5))
