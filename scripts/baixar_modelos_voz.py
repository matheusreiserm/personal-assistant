"""Baixa os modelos da voz de entrada da janela flutuante para data/models/.

Uso:
    python scripts/baixar_modelos_voz.py [--stt-model base|small] [--sem-vosk] [--sem-whisper]

- Vosk pt-BR pequeno (vosk-model-small-pt-0.3, ~31 MB): palavra de ativação ("Ei Painho").
  O zip é baixado, conferido e descompactado em data/models/vosk-model-small-pt-0.3/.
- faster-whisper (padrão: VOICE_STT_MODEL ou "base", ~142 MB; "small" ~464 MB): transcrição do pedido.
  Fica no cache do Hugging Face em data/models/whisper/ e é carregado uma vez em int8
  para confirmar que funciona.

Antes, instale as dependências: pip install -r requirements-voz.txt
"""

from __future__ import annotations

import argparse
import shutil
import sys
import tempfile
import time
import zipfile
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

import httpx  # noqa: E402

from app.voice_input import (  # noqa: E402
    MODELS_DIR,
    VOSK_MODEL_NAME,
    VOSK_MODEL_URL,
    WHISPER_DIR,
    VoiceUnavailableError,
    WhisperTranscriber,
    find_vosk_model,
    stt_model_name,
)


def _safe_extract(archive: zipfile.ZipFile, dest: Path) -> None:
    """Descompacta recusando caminhos que saiam da pasta de destino."""
    root = dest.resolve()
    for member in archive.infolist():
        target = (dest / member.filename).resolve()
        if target != root and root not in target.parents:
            raise RuntimeError(f"Caminho suspeito no zip: {member.filename}")
    archive.extractall(dest)


def baixar_vosk(models_dir: Path = MODELS_DIR) -> Path:
    existing = find_vosk_model(models_dir)
    if existing:
        print(f"Vosk: já instalado em {existing}")
        return existing
    models_dir.mkdir(parents=True, exist_ok=True)
    print(f"Vosk: baixando {VOSK_MODEL_URL}")
    started = time.perf_counter()
    with tempfile.TemporaryDirectory(dir=models_dir) as tmp:
        zip_path = Path(tmp) / f"{VOSK_MODEL_NAME}.zip"
        with httpx.stream("GET", VOSK_MODEL_URL, follow_redirects=True, timeout=60.0) as resp:
            resp.raise_for_status()
            total = int(resp.headers.get("content-length") or 0)
            done = 0
            last = 0.0
            with zip_path.open("wb") as fh:
                for chunk in resp.iter_bytes(1 << 16):
                    fh.write(chunk)
                    done += len(chunk)
                    now = time.perf_counter()
                    if now - last > 1.0:
                        last = now
                        pct = f" ({done * 100 // total}%)" if total else ""
                        print(f"  {done / 1e6:.1f} MB{pct}", flush=True)
        if not zipfile.is_zipfile(zip_path):
            raise RuntimeError("O arquivo baixado não é um zip válido.")
        extract_dir = Path(tmp) / "extraido"
        with zipfile.ZipFile(zip_path) as archive:
            _safe_extract(archive, extract_dir)
        src = extract_dir / VOSK_MODEL_NAME
        if not src.is_dir():
            raise RuntimeError(f"O zip não contém a pasta {VOSK_MODEL_NAME}.")
        dest = models_dir / VOSK_MODEL_NAME
        if dest.exists():
            shutil.rmtree(dest)
        shutil.move(str(src), str(dest))
    print(f"Vosk: pronto em {dest} ({time.perf_counter() - started:.0f} s)")
    return dest


def baixar_whisper(model_name: str, models_dir: Path = WHISPER_DIR) -> None:
    print(f"Whisper: baixando/carregando '{model_name}' em {models_dir} (int8, CPU)")
    started = time.perf_counter()
    transcriber = WhisperTranscriber(model_name=model_name, models_dir=models_dir)
    transcriber.load()
    print(f"Whisper: pronto ({time.perf_counter() - started:.0f} s)")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Baixa os modelos da voz de entrada.")
    parser.add_argument(
        "--stt-model", default=None, help="Modelo do Whisper (padrão: VOICE_STT_MODEL ou base)"
    )
    parser.add_argument("--sem-vosk", action="store_true", help="Não baixa o modelo Vosk")
    parser.add_argument("--sem-whisper", action="store_true", help="Não baixa o Whisper")
    args = parser.parse_args(argv)
    try:
        if not args.sem_vosk:
            baixar_vosk()
        if not args.sem_whisper:
            baixar_whisper(args.stt_model or stt_model_name())
    except VoiceUnavailableError as exc:
        print(f"Erro: {exc}", file=sys.stderr)
        return 2
    except (httpx.HTTPError, RuntimeError, OSError) as exc:
        print(f"Erro: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
