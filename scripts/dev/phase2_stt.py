"""Fase 2: STT local con medición de latencia real.

Uso:
  .venv/bin/python scripts/dev/phase2_stt.py --file recordings/XXXX-raw.wav
  .venv/bin/python scripts/dev/phase2_stt.py            # hotkey: dictar → ver texto
  .venv/bin/python scripts/dev/phase2_stt.py --engine whisper --file ...

La primera ejecución descarga el modelo desde HuggingFace (~2.5 GB parakeet).
"""

from __future__ import annotations

import argparse
import queue
import sys
import time
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from dictado.audio import Recorder, load_wav, normalize_rms, trim_silence
from dictado.config import load_config
from dictado.stt import create_engine


def prepare_audio(audio: np.ndarray, cfg) -> np.ndarray:
    if cfg.audio.trim_silence:
        audio = trim_silence(
            audio,
            cfg.audio.sample_rate,
            cfg.audio.silence_threshold_db,
            cfg.audio.silence_padding_ms,
        )
    return normalize_rms(audio)


def load_engine(cfg, engine_name: str | None):
    if engine_name:
        cfg.stt.engine = engine_name
    engine = create_engine(cfg.stt)
    print(f"Cargando modelo [{cfg.stt.engine}] (primera vez descarga de HF)...")
    t0 = time.perf_counter()
    engine.load()
    print(f"Modelo cargado y warm en {time.perf_counter() - t0:.1f}s")
    return engine


def transcribe_and_report(engine, audio: np.ndarray, cfg, t_release: float | None = None):
    sr = cfg.audio.sample_rate
    t0 = time.perf_counter()
    prepared = prepare_audio(audio, cfg)
    t_prep = time.perf_counter()
    text = engine.transcribe(prepared, sr)
    t_stt = time.perf_counter()

    print(f"  audio: {len(audio) / sr:.2f}s → {len(prepared) / sr:.2f}s tras trim")
    print(
        f"  prep: {(t_prep - t0) * 1000:.0f} ms | stt: {(t_stt - t_prep) * 1000:.0f} ms",
        end="",
    )
    if t_release is not None:
        print(f" | TOTAL soltar→texto: {(t_stt - t_release) * 1000:.0f} ms")
    else:
        rtf = (t_stt - t_prep) / max(len(prepared) / sr, 1e-6)
        print(f" | RTF: {rtf:.3f}")
    print(f"  ▶ {text!r}")
    return text


def run_file(path: str, cfg, engine_name: str | None):
    audio, sr = load_wav(path)
    if sr != cfg.audio.sample_rate:
        raise SystemExit(f"El WAV es de {sr} Hz; se esperaba {cfg.audio.sample_rate}")
    engine = load_engine(cfg, engine_name)
    print(f"\nTranscribiendo {path}:")
    transcribe_and_report(engine, audio, cfg)


def run_hotkey(cfg, engine_name: str | None):
    from dictado.hotkey import HotkeyListener

    engine = load_engine(cfg, engine_name)
    rec = Recorder(cfg.audio)
    rec.prepare()
    jobs: queue.Queue[tuple[np.ndarray, float]] = queue.Queue()

    def on_start():
        rec.start()
        print("\n● grabando...")

    def on_stop():
        jobs.put((rec.stop(), time.perf_counter()))

    listener = HotkeyListener(cfg.hotkey, on_start, on_stop)
    listener.start()
    print(f"Listo. Mantén [{cfg.hotkey.key}], habla, suelta. Ctrl+C para salir.")

    try:
        while True:
            audio, t_release = jobs.get()
            if len(audio) / cfg.audio.sample_rate < cfg.audio.min_duration_s:
                print("  (descartado: muy corto)")
                continue
            transcribe_and_report(engine, audio, cfg, t_release)
    except KeyboardInterrupt:
        print("\nSaliendo.")
        listener.stop()
        rec.close()


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--file", help="transcribir un WAV existente (16 kHz mono)")
    ap.add_argument("--engine", choices=["parakeet", "whisper"], default=None)
    args = ap.parse_args()

    cfg = load_config()
    if args.file:
        run_file(args.file, cfg, args.engine)
    else:
        run_hotkey(cfg, args.engine)


if __name__ == "__main__":
    main()
