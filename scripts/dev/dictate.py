"""MVP de dictado end-to-end en terminal (sin barra de menú).

  .venv/bin/python scripts/dev/dictate.py

Usa el MISMO Pipeline que la app de menú (STT + diccionario + limpieza LLM +
pegado), útil para debug con logs visibles. Para uso normal: ./run.sh
"""

from __future__ import annotations

import queue
import sys
import time
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from dictado import cleanup as cleanup_mod
from dictado.audio import Recorder
from dictado.config import PROJECT_ROOT, load_config
from dictado.hotkey import HotkeyListener
from dictado.pipeline import Pipeline
from dictado.stt import create_engine
from dictado.vocab import Vocabulary


def main():
    cfg = load_config()
    vocab = Vocabulary.load(PROJECT_ROOT / cfg.vocabulary.path)

    print(f"Cargando modelo [{cfg.stt.engine}]...")
    t0 = time.perf_counter()
    engine = create_engine(cfg.stt, vocab.boost_terms)
    engine.load()
    print(f"Modelo listo en {time.perf_counter() - t0:.1f}s")
    cleanup_mod.warmup(cfg.cleanup)

    def on_state(s):
        if s != "idle":
            print(f"  [{s}]", flush=True)

    pipeline = Pipeline(cfg, engine, vocab, on_state=on_state, debug=True)
    rec = Recorder(cfg.audio)
    rec.prepare()
    jobs: queue.Queue[tuple[np.ndarray, float]] = queue.Queue()

    def on_start():
        rec.start()
        print("\n● grabando...", flush=True)

    def on_stop():
        jobs.put((rec.stop(), time.perf_counter()))

    listener = HotkeyListener(cfg.hotkey, on_start, on_stop)
    listener.start()
    limpieza = "on" if cfg.cleanup.enabled else "off"
    print(f"Listo. Mantén [{cfg.hotkey.key}] (limpieza LLM: {limpieza}). Ctrl+C para salir.")

    try:
        while True:
            audio, t_release = jobs.get()
            try:
                if pipeline.process(audio, t_release) is None:
                    print("  (descartado)")
            except Exception as e:
                print(f"  ✗ error: {e}")
    except KeyboardInterrupt:
        print("\nSaliendo.")
        listener.stop()
        rec.close()


if __name__ == "__main__":
    main()
