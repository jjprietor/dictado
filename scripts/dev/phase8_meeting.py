"""Fase 8: probar el grabador de reuniones sin la app de menú.

  .venv/bin/python scripts/dev/phase8_meeting.py --mode presencial --seconds 20
  .venv/bin/python scripts/dev/phase8_meeting.py --mode online --seconds 30

Graba N segundos (habla al micrófono y/o reproduce audio si es online),
transcribe en vivo, y al detener genera transcript.md + acta.md.
"""

from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from dictado.config import PROJECT_ROOT, load_config
from dictado.meeting import MeetingRecorder
from dictado.stt import create_engine
from dictado.vocab import Vocabulary


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--mode", choices=["online", "presencial"], default="presencial")
    ap.add_argument("--seconds", type=float, default=20)
    args = ap.parse_args()

    cfg = load_config()
    vocab = Vocabulary.load(PROJECT_ROOT / cfg.vocabulary.path)
    print(f"Cargando modelo [{cfg.stt.engine}]...")
    engine = create_engine(cfg.stt, vocab.boost_terms)
    engine.load()

    rec = MeetingRecorder(cfg, engine, vocab, on_status=lambda m: print(f"  [status] {m}"))
    out = rec.start(args.mode)
    print(f"⏺ Grabando ({args.mode}) → {out}")
    print(f"  Habla ahora ({args.seconds:.0f}s)...")
    try:
        time.sleep(args.seconds)
    except KeyboardInterrupt:
        pass
    print("Deteniendo (transcribe pendiente + acta)...")
    rec.stop()

    print(f"\n--- transcript.md ---")
    print((out / "transcript.md").read_text())
    acta = out / "acta.md"
    if acta.exists():
        print(f"--- acta.md ---")
        print(acta.read_text())


if __name__ == "__main__":
    main()
