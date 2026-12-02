"""Fase 1: validar captura push-to-talk y niveles de audio.

Uso (desde la raíz del proyecto, con el venv):
  .venv/bin/python scripts/dev/phase1_capture.py --list-devices
  .venv/bin/python scripts/dev/phase1_capture.py --seconds 3   # prueba sin hotkey
  .venv/bin/python scripts/dev/phase1_capture.py               # modo hotkey (interactivo)

En modo hotkey: mantén presionada la tecla configurada (Right Option por
defecto), habla, suelta. Guarda WAV en recordings/ e imprime niveles.
Ctrl+C para salir.
"""

from __future__ import annotations

import argparse
import queue
import sys
import threading
import time
from datetime import datetime
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from dictado.audio import Recorder, dbfs, save_wav, trim_silence
from dictado.config import PROJECT_ROOT, load_config

RECORDINGS_DIR = PROJECT_ROOT / "recordings"


def report(audio: np.ndarray, cfg) -> None:
    sr = cfg.audio.sample_rate
    dur = len(audio) / sr
    if dur < cfg.audio.min_duration_s:
        print(f"  descartado: {dur:.2f}s < min_duration_s ({cfg.audio.min_duration_s}s)")
        return

    peak = float(np.max(np.abs(audio))) if len(audio) else 0.0
    peak_db = 20 * np.log10(peak) if peak > 1e-10 else -120.0
    rms_db = dbfs(audio)

    trimmed = audio
    if cfg.audio.trim_silence:
        trimmed = trim_silence(
            audio, sr, cfg.audio.silence_threshold_db, cfg.audio.silence_padding_ms
        )

    ts = datetime.now().strftime("%Y%m%d-%H%M%S")
    RECORDINGS_DIR.mkdir(exist_ok=True)
    raw_path = RECORDINGS_DIR / f"{ts}-raw.wav"
    save_wav(raw_path, audio, sr)

    print(f"  duración: {dur:.2f}s  |  pico: {peak_db:+.1f} dBFS  |  RMS: {rms_db:+.1f} dBFS")
    print(f"  tras recorte de silencio: {len(trimmed) / sr:.2f}s")
    print(f"  guardado: {raw_path.relative_to(PROJECT_ROOT)}")

    if peak_db < -30:
        print("  ⚠ señal muy baja: revisa el micrófono o el volumen de entrada")
    elif peak_db > -1:
        print("  ⚠ posible clipping: baja el volumen de entrada")


def run_fixed(seconds: float, cfg) -> None:
    rec = Recorder(cfg.audio)
    rec.prepare()
    print(f"Grabando {seconds:.0f}s... habla ahora.")
    rec.start()
    time.sleep(seconds)
    audio = rec.stop()
    rec.close()
    report(audio, cfg)


def run_hotkey(cfg) -> None:
    from dictado.hotkey import HotkeyListener

    rec = Recorder(cfg.audio)
    rec.prepare()
    results: queue.Queue[np.ndarray] = queue.Queue()
    t_release = {"t": 0.0}

    def on_start():
        rec.start()
        print("\n● grabando... (suelta para terminar)")

    def on_stop():
        t_release["t"] = time.perf_counter()
        results.put(rec.stop())

    # Medidor en vivo: muestra el nivel mientras se graba.
    def meter():
        while True:
            time.sleep(0.15)
            if rec._recording:
                level = rec.last_level_db
                bars = "▁▂▃▄▅▆▇█"
                n = int(np.clip((level + 60) / 60 * len(bars), 0, len(bars) - 1))
                print(f"\r  nivel: {level:+6.1f} dBFS {bars[n] * 3}   ", end="", flush=True)

    threading.Thread(target=meter, daemon=True).start()

    listener = HotkeyListener(cfg.hotkey, on_start, on_stop)
    listener.start()
    print(f"Listo. Mantén presionada [{cfg.hotkey.key}] para dictar (modo {cfg.hotkey.mode}).")
    print("Si la tecla no responde: falta permiso de Input Monitoring para tu terminal.")
    print("Ctrl+C para salir.")

    try:
        while True:
            audio = results.get()
            elapsed_ms = (time.perf_counter() - t_release["t"]) * 1000
            print(f"\n○ detenido (stop→audio listo: {elapsed_ms:.0f} ms)")
            report(audio, cfg)
    except KeyboardInterrupt:
        print("\nSaliendo.")
        listener.stop()
        rec.close()


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--list-devices", action="store_true")
    ap.add_argument("--seconds", type=float, help="grabar N segundos sin hotkey")
    args = ap.parse_args()

    if args.list_devices:
        import sounddevice as sd

        print(sd.query_devices())
        default_in = sd.query_devices(kind="input")
        print(f"\nEntrada por defecto: {default_in['name']}")
        return

    cfg = load_config()
    if args.seconds:
        run_fixed(args.seconds, cfg)
    else:
        run_hotkey(cfg)


if __name__ == "__main__":
    main()
